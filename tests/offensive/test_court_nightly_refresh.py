"""court 夜度保鲜编排器测试 (R93 Op1)。

判定面 (触发器账本/gap 证据/先验对齐) 的机械耦合终点在 btst_court_build 的
R84 判定刷新钩子, 但 build 本身只存在于人工运行 — 数据停更时三类证据静默
冻结在最后覆盖日。本编排器把 fetch→build 接进夜度链 (launcher heredoc,
同 NS-5 run_daily_regime_refresh 先例)。测试钉死:

① 编排契约: fetch 用默认参数 (默认值即前向增长契约: daily 自 PANEL_START,
   limit_list 自 WINDOW_A_START — H1 2025 回填已由 R89 完成), build 的
   --start 从生产 manifest window.start 派生 (表自身是窗口真话, 不二次硬
   编码), cwd=repo_root;
② fail-open: fetch/build 失败、超时 → 结构化 status, 绝不抛 (夜度链的
   生产步骤 --auto/--daily-action 永不被研究面刷新阻断);
③ 窗口真话: manifest 缺失/损坏/window.start 非 str → skip build 并披露
   reason (建立判定面是人为决策, 编排器绝不发明窗口), fetch 照常;
④ 常量 drift-guard: 表目录常量与 btst_court_build.TABLE_DIR 单源。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from screening.offensive.court_nightly_refresh import (  # noqa: E402
    ALIGNMENT_SUMMARY_REL,
    COURT_TABLE_DIR_REL,
    DIAGNOSTIC_SCRIPTS,
    DIAGNOSTIC_TIMEOUT_S,
    RECONCILE_SCRIPT_REL,
    SHADOW_PACK_SCRIPT_REL,
    SHADOW_RECORD_SCRIPT_REL,
    run_court_nightly_refresh,
)


def _write_manifest(root: Path, manifest: object) -> None:
    table_dir = root / COURT_TABLE_DIR_REL
    table_dir.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(manifest, ensure_ascii=False) if not isinstance(manifest, str) else manifest
    (table_dir / "manifest_v1.json").write_text(payload, encoding="utf-8")


class _RecordingRunner:
    """fake _runner: 记录 (args, cwd, timeout), 按脚本名返回预设 (rc, out, err)。"""

    def __init__(self, rc_by_script: dict[str, int] | None = None,
                 exc: Exception | None = None,
                 err_by_script: dict[str, str] | None = None):
        self.calls: list[tuple[list[str], Path, int]] = []
        self.rc_by_script = rc_by_script or {}
        self.err_by_script = err_by_script or {}
        self.exc = exc

    def __call__(self, args: list[str], cwd: Path, timeout_s: int):
        self.calls.append((list(args), cwd, timeout_s))
        if self.exc is not None:
            raise self.exc
        script = args[0]
        return self.rc_by_script.get(script, 0), "out", self.err_by_script.get(script, "")


class TestCourtNightlyRefreshOrchestration:
    def test_fetch_then_build_with_manifest_window_start(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102", "end": "20260901", "sessions": 396}})
        runner = _RecordingRunner()
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert [c[0] for c in runner.calls] == [
            ["scripts/btst_court_fetch.py"],
            ["scripts/btst_court_build.py", "--start", "20250102"],
            [RECONCILE_SCRIPT_REL, "--summary-json", ALIGNMENT_SUMMARY_REL],
            *([[script] for script in DIAGNOSTIC_SCRIPTS]),
            [SHADOW_RECORD_SCRIPT_REL],
            [SHADOW_PACK_SCRIPT_REL],
        ]
        assert all(c[1] == tmp_path for c in runner.calls)
        assert status["ok"] is True
        assert status["build"]["window_start"] == "20250102"
        assert status["build"]["rc"] == 0
        assert status["reconcile"] == {"rc": 0, "error": None}
        assert status["shadow_pack"] == {"rc": 0, "error": None}

    def test_manifest_missing_skips_build_but_fetch_still_runs(self, tmp_path):
        runner = _RecordingRunner()
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert [c[0] for c in runner.calls] == [
            ["scripts/btst_court_fetch.py"],
            [SHADOW_RECORD_SCRIPT_REL],
            [SHADOW_PACK_SCRIPT_REL],
        ]
        assert "skipped" in status["build"]
        assert status["ok"] is True  # skip 不是错误 (判定面未建立的合法稳态)

    def test_manifest_corrupt_or_window_missing_skips_build(self, tmp_path):
        for bad in ("not json at all", {"window": {"start": 5}}, {"window": "bad"}, {}):
            root = tmp_path / str(abs(hash(json.dumps(bad, default=str))))
            root.mkdir()
            _write_manifest(root, bad)
            runner = _RecordingRunner()
            status = run_court_nightly_refresh(repo_root=root, _runner=runner)
            assert [c[0] for c in runner.calls] == [
                ["scripts/btst_court_fetch.py"],
                [SHADOW_RECORD_SCRIPT_REL],
                [SHADOW_PACK_SCRIPT_REL],
            ]
            assert "skipped" in status["build"]

    def test_fetch_failure_skips_build_fail_open(self, tmp_path):
        """fetch 失败 → build 跳过 (绝不在可能撕裂的原料上重建; 跳过自愈
        无损 — 同数据重建本就被前进门 skip, 只损失一夜刷新)。"""
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner(rc_by_script={"scripts/btst_court_fetch.py": 1})
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["fetch"]["rc"] == 1
        # R198 契约更新: 影子包无条件尾步 (生产平面刷新不随研究面失败停摆)
        assert [c[0] for c in runner.calls] == [
            ["scripts/btst_court_fetch.py"],
            [SHADOW_RECORD_SCRIPT_REL],
            [SHADOW_PACK_SCRIPT_REL],
        ]
        assert "skipped" in status["build"]
        assert status["ok"] is False

    def test_runner_timeout_is_fail_open(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner(exc=subprocess.TimeoutExpired(cmd="fetch", timeout=1))
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert "timeout" in str(status["fetch"]["error"]).lower()
        assert [c[0] for c in runner.calls] == [
            ["scripts/btst_court_fetch.py"],
            [SHADOW_RECORD_SCRIPT_REL],
            [SHADOW_PACK_SCRIPT_REL],
        ]
        assert "skipped" in status["build"]
        assert status["ok"] is False

    def test_build_failure_is_fail_open(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner(rc_by_script={"scripts/btst_court_build.py": 2})
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["build"]["rc"] == 2
        assert status["ok"] is False

    def test_never_raises_on_any_step(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner(
            rc_by_script={"scripts/btst_court_fetch.py": 3, "scripts/btst_court_build.py": 4},
            exc=OSError("no interpreter"),
        )
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["ok"] is False
        assert "no interpreter" in str(status["fetch"]["error"])
        assert "skipped" in status["build"]


class TestConstantsDriftGuard:
    def test_table_dir_matches_build_single_source(self):
        """编排器读 manifest 的表目录必须与 btst_court_build.TABLE_DIR 单源 —
        build 换目录而编排器不知 → 派生旧窗口重建错表。"""
        scripts_dir = Path(__file__).resolve().parents[2] / "scripts"
        sys.path.insert(0, str(scripts_dir))
        try:
            import btst_court_build as bcb
        finally:
            sys.path.remove(str(scripts_dir))
        assert bcb.TABLE_DIR == Path(COURT_TABLE_DIR_REL) or bcb.TABLE_DIR.resolve() == Path(
            COURT_TABLE_DIR_REL
        ).resolve()


class TestNightlyDiagnosticsRefresh:
    """R133 Op3: 证据链诊断报告保鲜步 — build 成功后与 reconcile 同门,
    逐脚本独立 fail-open (一个失败不阻断其余, ok 语义不变)。
    """

    def test_diagnostic_scripts_pinned_set(self):
        # R135 Op1 drift-guard: 保鲜链成员显式钉死全集 — R134 Op1 的
        # stock_feature_attribution 提交晚于 R133 Op3 曾静默缺席, 陈旧诊断
        # 面的 split-half 判定会被操作员当现状消费; 未来新增诊断脚本漏接
        # 在此当场暴露 (顺序也是契约: status.diagnostics 键序可读性)。
        # R152 Op1: + strength_component_decomposition (分量级解剖, 同门先例)。
        # R155 Op1: + kelly_prior_conditioning_eval (R15 预注册触发器工具,
        # 唯一仍靠手动运行的成员, 同门接线; bare 可跑/相对 cwd/无必需参数)。
        # R156 Op1: + selection/exit anatomy (最后两个手动面入链, R155 Op2
        # 登记的 frontier 开放项; 宿主实测裸跑 10.9s/16.4s ≪ 600s)。
        # R166 Op1: + regime_proximity_conditioning (邻近度轴 d1/d2_5/d6p,
        # owner 胜率/赔率工作线新维度; 同门接线第 5 次)。
        # R168 Op1: + regime_blocked_run_conditioning (距离 × 前导阻断连跑
        # 长度, d1_blip/d1_run 二维权; 同门接线第 6 次)。
        # R170 Op1: + regime_run_contrast_robustness (d1_run 决定性对比的规格
        # 稳健性审计: placebo/LOO 影响度/定义敏感度; 同门接线第 7 次)。
        # R172 Op1: + regime_excess_return_decomposition (净收益的 beta/selection
        # 恒等分解: 等权全市场 open→open 基准, 窗口逐位自检; 同门接线第 8 次)。
        # R179 Op1: + regime_run_universe_match_validation (R168 时代条件性的
        # 宇宙构成判别: 当前表限制到早期票集后同轴重跑, 机械判别构成伪影
        # vs 行为/幸存者残余; 同门接线第 9 次)。
        # R180 Op1: + regime_run_survivorship_sensitivity_validation (R179
        # 登记开放项第二轴: 幸存者偏差反事实敏感度界 — 隐藏退市票行复制当
        # 前罚分所需差分/均值网格 + 机械不可能旗标; 同门接线第 10 次)。
        # R183 Op1: + regime_run_cross_era_validation (R178 cross-era 外部
        # 验证补接入链: R168 d1 边界时代条件性的当前/早期双表装配, 重入决
        # 策锚证据; 家族第 7 个报告写入者, 出生时漏接 — pinned-set 钉不住
        # 从未入链成员的盲区由下方家族完备性守卫补齐; 同门接线第 11 次)。
        assert DIAGNOSTIC_SCRIPTS == (
            "scripts/winrate_payoff_decomposition.py",
            "scripts/btst_signal_day_cohort.py",
            "scripts/realized_selection_wedge.py",
            "scripts/day_feature_attribution.py",
            "scripts/stock_feature_attribution.py",
            "scripts/zero_hit_day_gate_attribution.py",
            "scripts/strength_component_decomposition.py",
            "scripts/kelly_prior_conditioning_eval.py",
            "scripts/btst_daily_selection_anatomy.py",
            "scripts/btst_exit_anatomy.py",
            "scripts/regime_proximity_conditioning.py",
            "scripts/regime_blocked_run_conditioning.py",
            "scripts/regime_run_contrast_robustness.py",
            "scripts/regime_excess_return_decomposition.py",
            "scripts/regime_run_universe_match_validation.py",
            "scripts/regime_run_survivorship_sensitivity_validation.py",
            "scripts/regime_run_cross_era_validation.py",
        )

    def test_regime_report_writer_family_all_chained(self):
        # R183 Op1 家族完备性守卫: pinned-set 只钉已声明成员, 钉不住从未
        # 入链的新成员 — R178 cross_era (家族第 7 个报告写入者) 正是这样
        # 漏接的: 出生时未接线, R179/R180 各自接线时先例清单恰好跳过它,
        # 报告冻结在手动运行日而其判定的当前侧输入 (当前表) 每夜重建。
        # 家族谓词 = scripts/regime_*.py 引用 REPORT_DIR_DEFAULT (报告写入
        # 者单一定义家: regime_proximity_conditioning 定义, 全家族 import);
        # 有意不入链者必须在 EXEMPT 显式登记理由 (可见决策, 非静默缺席)。
        scripts_dir = Path(__file__).resolve().parents[2] / "scripts"
        family = sorted(
            path.name
            for path in sorted(scripts_dir.glob("regime_*.py"))
            if "REPORT_DIR_DEFAULT" in path.read_text(encoding="utf-8")
        )
        exempt: dict[str, str] = {}
        chained = {
            name.removeprefix("scripts/") for name in DIAGNOSTIC_SCRIPTS
        }
        missing = [
            name for name in family if name not in chained and name not in exempt
        ]
        assert missing == []

    def test_diagnostic_scripts_all_exist_on_disk(self):
        # R183 Op2 存在性守卫: 家族守卫只查「家族 ⊆ 链」方向, 「链 ⊆ 磁盘」
        # 方向此前无人查 — 链条目被磁盘 rename/delete 漂移后 pinned-set 与
        # 家族守卫双绿, 夜刷链对该条目永久 rc!=0 (fail-open 只进 status,
        # 噪声无声永久化)。R156 起成员靠「宿主实测裸跑」人工验证存在性,
        # 无自动守卫; 本测试使漂移在 CI 当场暴露。
        repo_scripts = Path(__file__).resolve().parents[2] / "scripts"
        missing = [
            name
            for name in DIAGNOSTIC_SCRIPTS
            if not (repo_scripts / name.removeprefix("scripts/")).is_file()
        ]
        assert missing == []

    def test_build_success_runs_diagnostics_in_order(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner()
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        # R198/R199: record+pack 是无条件双尾步, 切片先剥掉它们再取诊断段
        diag_calls = runner.calls[-len(DIAGNOSTIC_SCRIPTS) - 2:-2]
        assert [c[0] for c in diag_calls] == [[s] for s in DIAGNOSTIC_SCRIPTS]
        assert all(c[1] == tmp_path for c in diag_calls)
        assert all(c[2] == DIAGNOSTIC_TIMEOUT_S for c in diag_calls)
        assert status["diagnostics"] == {
            s: {"rc": 0, "error": None} for s in DIAGNOSTIC_SCRIPTS
        }
        assert status["ok"] is True

    def test_build_skip_runs_no_diagnostics(self, tmp_path):
        # 与 reconcile 同门: 只在表真正重建后刷新, skip/fetch 失败零诊断调用
        runner = _RecordingRunner()
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert "diagnostics" not in status
        assert len(runner.calls) == 3  # fetch + record/pack 无条件尾步 (R198/R199)

    def test_diagnostics_fail_open_one_failure_does_not_block_rest(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner(
            rc_by_script={
                DIAGNOSTIC_SCRIPTS[0]: 5,
                DIAGNOSTIC_SCRIPTS[-1]: 6,
            },
            err_by_script={DIAGNOSTIC_SCRIPTS[0]: "boom"},
        )
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["diagnostics"][DIAGNOSTIC_SCRIPTS[0]]["rc"] == 5
        assert "boom" in status["diagnostics"][DIAGNOSTIC_SCRIPTS[0]]["error"]
        assert status["diagnostics"][DIAGNOSTIC_SCRIPTS[-1]]["rc"] == 6
        assert status["diagnostics"][DIAGNOSTIC_SCRIPTS[1]] == {"rc": 0, "error": None}
        # 诊断面失败绝不改变 ok 语义 (build 成功即 True), reconcile 照跑
        assert status["ok"] is True
        assert status["reconcile"]["rc"] == 0
        assert len(runner.calls) == 5 + len(DIAGNOSTIC_SCRIPTS)  # +record/pack 双尾步 (R198/R199)

    def test_diagnostics_runner_exception_fail_open_never_raises(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})

        def _flaky_runner(args, cwd, timeout_s):
            if args[0] == DIAGNOSTIC_SCRIPTS[1]:
                raise OSError("interpreter vanished")
            return 0, "out", ""

        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=_flaky_runner)
        assert "vanished" in str(status["diagnostics"][DIAGNOSTIC_SCRIPTS[1]]["error"])
        assert status["diagnostics"][DIAGNOSTIC_SCRIPTS[0]] == {"rc": 0, "error": None}
        assert status["diagnostics"][DIAGNOSTIC_SCRIPTS[2]] == {"rc": 0, "error": None}
        assert status["ok"] is True


class TestFailureDiagnosability:
    """Op1 交付面对抗审查 (R93 Op2): 夜度保鲜是无人值守步骤 — 失败可诊断性
    必须在交付时成立, 而非失败夜现场补。

    ① stderr 丢弃: _default_runner 只取 stdout, proc.stderr 捕获后丢弃 —
    夜跑失败时 status.error 只有 'spawn failed'/'timeout' 笼统串, tushare
    API 报错/缺 token 等真因只存在于被丢弃的 stderr;
    ② rc≠0 无诊断: 非零退出 (脚本自身 SystemExit/traceback rc=1) 连笼统
    error 都没有, status.fetch = {"rc": 1, "error": None};
    ③ SubprocessError 只捕 TimeoutExpired 子类 — 非超时变体外抛, 违反
    模块『绝不抛』fail-open 自述契约。
    """

    def test_rc_failure_error_includes_stderr_tail(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner(
            rc_by_script={"scripts/btst_court_fetch.py": 1},
            err_by_script={"scripts/btst_court_fetch.py":
                           "Traceback ... tushare API Error: token invalid"},
        )
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert "token invalid" in status["fetch"]["error"]
        assert status["fetch"]["rc"] == 1

    def test_error_tail_truncated(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner(
            rc_by_script={"scripts/btst_court_fetch.py": 1},
            err_by_script={"scripts/btst_court_fetch.py": "x" * 10000},
        )
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert len(status["fetch"]["error"]) < 500

    def test_success_steps_have_none_error(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=_RecordingRunner())
        assert status["fetch"]["error"] is None
        assert status["build"]["error"] is None

    def test_non_timeout_subprocess_error_is_fail_open(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner(exc=subprocess.SubprocessError("call failed"))
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert "call failed" in str(status["fetch"]["error"])
        assert "skipped" in status["build"]
        assert status["ok"] is False


class TestCourtNightlyRefreshStatusPersistence:
    """R115 Op2: 结构化 status 原子落盘 — 操作员新鲜度告警行的归因真话来源."""

    def test_status_artifact_written_on_success(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=_RecordingRunner())
        assert status["ok"] is True
        data = json.loads(
            (tmp_path / "data/reports/court_refresh_status.json").read_text(encoding="utf-8")
        )
        assert data["ok"] is True
        assert data["build"]["rc"] == 0

    def test_status_artifact_written_on_fetch_failure(self, tmp_path):
        runner = _RecordingRunner(rc_by_script={"scripts/btst_court_fetch.py": 1})
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["ok"] is False
        data = json.loads(
            (tmp_path / "data/reports/court_refresh_status.json").read_text(encoding="utf-8")
        )
        assert data["ok"] is False
        assert data["build"]["skipped"] == "fetch_failed"

    def test_status_persist_failure_is_advisory(self, tmp_path):
        """data/reports 为文件 → 落盘失败只 WARNING, 返回值形状不变不抛."""
        (tmp_path / "data").write_text("not a dir", encoding="utf-8")
        runner = _RecordingRunner(rc_by_script={"scripts/btst_court_fetch.py": 1})
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["ok"] is False


class TestCourtNightlyReconcileStep:
    """R118 Op1: 宇宙对齐刷新步 — 只在 build 成功后重算, fail-open 不改 ok 语义."""

    def test_reconcile_failure_does_not_flip_ok(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner(rc_by_script={RECONCILE_SCRIPT_REL: 1},
                                  err_by_script={RECONCILE_SCRIPT_REL: "exit rc=1: alignment boom"})
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["ok"] is True  # ok 语义 = fetch+build, reconcile 是诊断面
        assert status["reconcile"]["rc"] == 1
        assert "alignment boom" in status["reconcile"]["error"]

    def test_build_skip_runs_no_reconcile(self, tmp_path):
        # manifest 缺失 → build skip → court 表未重建, 不重算 (fresh install 无表不加噪声)
        runner = _RecordingRunner()
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert "reconcile" not in status
        assert [c[0] for c in runner.calls] == [
            ["scripts/btst_court_fetch.py"],
            [SHADOW_RECORD_SCRIPT_REL],
            [SHADOW_PACK_SCRIPT_REL],
        ]

    def test_fetch_failure_runs_no_reconcile(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner(rc_by_script={"scripts/btst_court_fetch.py": 1})
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["ok"] is False
        assert "reconcile" not in status
        assert [c[0] for c in runner.calls] == [
            ["scripts/btst_court_fetch.py"],
            [SHADOW_RECORD_SCRIPT_REL],
            [SHADOW_PACK_SCRIPT_REL],
        ]

    def test_build_failure_runs_no_reconcile(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner(rc_by_script={"scripts/btst_court_build.py": 2})
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["ok"] is False
        assert "reconcile" not in status


class TestShadowPackRefreshStep:
    """R198 Op1: 影子配对读数包独立常跑步 — 输入是 sidecar+journal 生产真相,
    不依赖 court 表; 无条件运行 (fetch/build 失败照跑), fail-open 不改 ok 语义。
    """

    def test_runs_unconditionally_on_fetch_failure(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner(rc_by_script={"scripts/btst_court_fetch.py": 1})
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["fetch"]["rc"] == 1
        assert status["shadow_pack"] == {"rc": 0, "error": None}
        assert status["ok"] is False  # ok 语义 = fetch+build, 影子包不参与

    def test_runs_unconditionally_on_build_skip(self, tmp_path):
        runner = _RecordingRunner()
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert "skipped" in status["build"]
        assert status["shadow_pack"] == {"rc": 0, "error": None}

    def test_runner_receives_repo_root_and_diagnostic_timeout(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner()
        run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        shadow_calls = [c for c in runner.calls if c[0] == [SHADOW_PACK_SCRIPT_REL]]
        assert len(shadow_calls) == 1
        args, cwd, timeout_s = shadow_calls[0]
        assert cwd == tmp_path
        assert timeout_s == DIAGNOSTIC_TIMEOUT_S

    def test_pack_failure_fail_open_ok_semantics_unchanged(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner(
            rc_by_script={SHADOW_PACK_SCRIPT_REL: 7},
            err_by_script={SHADOW_PACK_SCRIPT_REL: "sidecar unreadable"},
        )
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["shadow_pack"]["rc"] == 7
        assert "sidecar unreadable" in str(status["shadow_pack"]["error"])
        assert status["ok"] is True  # build 成功即 True — 影子包失败绝不改写
        assert status["reconcile"]["rc"] == 0
        assert all(v["rc"] == 0 for v in status["diagnostics"].values())

    def test_shadow_pack_never_in_build_dependent_diagnostics(self):
        # 反耦合钉: 影子包输入 (sidecar+journal) 是生产平面真相, 不依赖 court
        # 表 — 若被误并进 DIAGNOSTIC_SCRIPTS (gate 在 build 后), fetch/build
        # 失败夜生产平面刷新会随研究面停摆, 依赖分域在此防漂移。
        assert SHADOW_PACK_SCRIPT_REL not in DIAGNOSTIC_SCRIPTS


class TestShadowRecordStep:
    """R199 Op1: 影子记录步 — 从生产 v2 台账回填影子事实, 必须无条件且
    前置于 pack (先记录后读数); 同 fail-open 形态, 不改 ok 语义。
    """

    def test_record_runs_before_pack_unconditionally(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner()
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        tails = [c[0] for c in runner.calls][-2:]
        assert tails == [[SHADOW_RECORD_SCRIPT_REL], [SHADOW_PACK_SCRIPT_REL]]
        assert status["shadow_record"] == {"rc": 0, "error": None}

    def test_record_runs_on_fetch_failure(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner(rc_by_script={"scripts/btst_court_fetch.py": 1})
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["shadow_record"] == {"rc": 0, "error": None}
        assert status["ok"] is False  # ok 语义不含影子面

    def test_record_failure_fail_open_not_blocking_pack(self, tmp_path):
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        runner = _RecordingRunner(
            rc_by_script={SHADOW_RECORD_SCRIPT_REL: 3},
            err_by_script={SHADOW_RECORD_SCRIPT_REL: "ledger corrupt"},
        )
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["shadow_record"]["rc"] == 3
        assert "ledger corrupt" in str(status["shadow_record"]["error"])
        assert status["shadow_pack"]["rc"] == 0  # pack 照跑 (读既有记录)
        assert status["ok"] is True


class _EarlyScenarioRunner(_RecordingRunner):
    """early_align 情景 runner: 按 args 元组精确路由 rc/err (early rebuild 与
    生产 build 的 args[0] 同名, 基类脚本名路由不够用), 并在 early rebuild
    成功时把 early manifest 指纹改写为生产指纹 (真实重建写盘行为的等价仿真;
    rc!=0 = 门拒绝, 不改盘 — 真实门拒绝本就不落盘)。"""

    def __init__(self, root: Path, rc_by_args: dict[tuple[str, ...], int] | None = None,
                 err_by_args: dict[tuple[str, ...], str] | None = None,
                 heal: bool = True):
        super().__init__()
        self._root = root
        self._rc_by_args = rc_by_args or {}
        self._err_by_args = err_by_args or {}
        self._heal = heal

    def __call__(self, args: list[str], cwd: Path, timeout_s: int):
        self.calls.append((list(args), cwd, timeout_s))
        key = tuple(args)
        rc = self._rc_by_args.get(key, 0)
        err = self._err_by_args.get(key, "")
        if rc == 0 and self._heal and any("event_tables_early" in a for a in args):
            early_dir = self._root / "data/research/btst_court/event_tables_early"
            prod_dir = self._root / COURT_TABLE_DIR_REL
            early = json.loads((early_dir / "manifest_v1.json").read_text(encoding="utf-8"))
            prod = json.loads((prod_dir / "manifest_v1.json").read_text(encoding="utf-8"))
            early["formula_fingerprint"] = prod["formula_fingerprint"]
            (early_dir / "manifest_v1.json").write_text(
                json.dumps(early, ensure_ascii=False), encoding="utf-8"
            )
        return rc, "out", err


class TestEarlyAlignStep:
    """R242 Op1: early 表指纹自愈对齐步 — build 成功后、reconcile/诊断前;
    指纹漂移 → 经 R229 行为等价门 (R241 修复) 自动重建 early 表, 绝不
    --rebuild-force 绕门; early 表缺席/损坏/窗口缺失/当前指纹不可读 →
    typed skip (判定面建立是人为决策, 编排器绝不擅自发明); 门拒绝 →
    rebuild_failed typed 披露, fail-open 不改 ok 语义。

    provenance (R242 Op2 对抗收口, 2026-09-17): 11 变异探针隔离 worktree
    实跑, 基线 46 先绿在先, 11/11 TEETH 零 SURVIVOR, 主仓树全程零污染 —
    M1 接线摘除 10 failed / M2 漂移条件翻转 7 / M3 force 旗标逃逸 4 / M4
    窗口派生错表 5 / M5 rebuild_failed 披露摘除 2 恰正中双门拒钉 / M6
    不可读披露摘除 1 恰正中 / M8 absent skip 改 fail-closed raise 2 / M9
    重建后指纹复读伪造 1 正中 drift 主钉 / M10 raw_dir 错表 4。如实入册:
    M7 原探针构造退化为接线摘除 (杀伤面与 M1 重叠, 非真步序翻转), 审查后
    以 M7b (early_align 调用真移到诊断后) 补跑 — 恰 1 failed 正中
    test_early_align_runs_between_build_and_reconcile 的精确 index 断言,
    步序位置语义由该钉承重。已知限界: 探针针对本钉族, 不覆盖 fetch/build
    既有步 (其由 R93-R199 既有钉承接)。RED 期自捕: 本类初版 7 处
    `"event_tables_early" in c[0]` 列表成员过滤断言恒 False (vacuous),
    drift 主测试经 healing 仿真端到端击穿后修正为 join 子串检查。
    """

    FP_PROD = {"btst_breakout_sha256": "f" * 64, "exit_policy_sha256": "a" * 64}
    FP_EARLY = {"btst_breakout_sha256": "0" * 64, "exit_policy_sha256": "a" * 64}
    EARLY_BUILD_ARGS = [
        "scripts/btst_court_build.py",
        "--start", "20220104",
        "--raw-dir", "data/research/btst_court/raw_early",
        "--table-dir", "data/research/btst_court/event_tables_early",
    ]

    def _write_early_manifest(self, root: Path, manifest: object) -> None:
        table_dir = root / "data/research/btst_court/event_tables_early"
        table_dir.mkdir(parents=True, exist_ok=True)
        payload = (
            json.dumps(manifest, ensure_ascii=False)
            if not isinstance(manifest, str)
            else manifest
        )
        (table_dir / "manifest_v1.json").write_text(payload, encoding="utf-8")

    def test_drift_triggers_early_rebuild_with_derived_window_and_paths(self, tmp_path):
        _write_manifest(tmp_path, {
            "window": {"start": "20250102"},
            "formula_fingerprint": self.FP_PROD,
        })
        self._write_early_manifest(tmp_path, {
            "window": {"start": "20220104", "end": "20241231"},
            "formula_fingerprint": self.FP_EARLY,
        })
        runner = _EarlyScenarioRunner(tmp_path)
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        early = status["early_align"]
        assert early["action"] == "aligned"
        assert early["window_start"] == "20220104"
        assert early["prior_fingerprint"] == self.FP_EARLY
        assert early["current_fingerprint"] == self.FP_PROD
        assert early["rc"] == 0 and early["error"] is None
        rebuild_calls = [c for c in runner.calls if "event_tables_early" in " ".join(c[0])]
        assert len(rebuild_calls) == 1
        args, cwd, timeout_s = rebuild_calls[0]
        assert args == self.EARLY_BUILD_ARGS
        assert "--rebuild-force" not in args  # 等价门裁决, 编排器绝不绕门
        assert cwd == tmp_path
        assert timeout_s == 1800  # 与生产 build 同级超时
        assert status["ok"] is True

    def test_in_sync_makes_no_extra_call(self, tmp_path):
        _write_manifest(tmp_path, {
            "window": {"start": "20250102"},
            "formula_fingerprint": self.FP_PROD,
        })
        self._write_early_manifest(tmp_path, {
            "window": {"start": "20220104", "end": "20241231"},
            "formula_fingerprint": self.FP_PROD,
        })
        runner = _EarlyScenarioRunner(tmp_path)
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["early_align"] == {"action": "in_sync"}
        assert not any("event_tables_early" in " ".join(c[0]) for c in runner.calls)
        assert status["ok"] is True

    def test_early_table_absent_typed_skip_no_call(self, tmp_path):
        _write_manifest(tmp_path, {
            "window": {"start": "20250102"},
            "formula_fingerprint": self.FP_PROD,
        })
        runner = _EarlyScenarioRunner(tmp_path)
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["early_align"] == {
            "action": "skipped",
            "reason": "early_table_absent_or_unreadable",
        }
        assert not any("event_tables_early" in " ".join(c[0]) for c in runner.calls)

    def test_corrupt_early_manifest_typed_skip(self, tmp_path):
        _write_manifest(tmp_path, {
            "window": {"start": "20250102"},
            "formula_fingerprint": self.FP_PROD,
        })
        self._write_early_manifest(tmp_path, "not json at all")
        runner = _EarlyScenarioRunner(tmp_path)
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["early_align"] == {
            "action": "skipped",
            "reason": "early_table_absent_or_unreadable",
        }

    def test_early_window_start_missing_typed_skip(self, tmp_path):
        _write_manifest(tmp_path, {
            "window": {"start": "20250102"},
            "formula_fingerprint": self.FP_PROD,
        })
        self._write_early_manifest(tmp_path, {"formula_fingerprint": self.FP_EARLY})
        runner = _EarlyScenarioRunner(tmp_path)
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        early = status["early_align"]
        assert early["action"] == "skipped"
        assert early["reason"] == "early_window_start_missing"
        assert not any("event_tables_early" in " ".join(c[0]) for c in runner.calls)

    def test_current_fingerprint_unreadable_typed_skip(self, tmp_path):
        # 既有 fixture 形态 (生产 manifest 无 formula_fingerprint 字段) —
        # 漂移不可知 → typed skip 零调用, 既有 call-序列断言因此零回归。
        _write_manifest(tmp_path, {"window": {"start": "20250102"}})
        self._write_early_manifest(tmp_path, {
            "window": {"start": "20220104", "end": "20241231"},
            "formula_fingerprint": self.FP_EARLY,
        })
        runner = _EarlyScenarioRunner(tmp_path)
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["early_align"] == {
            "action": "skipped",
            "reason": "current_fingerprint_unreadable",
            "early_fingerprint": self.FP_EARLY,
        }
        assert not any("event_tables_early" in " ".join(c[0]) for c in runner.calls)

    def test_gate_rejection_fail_open_ok_unchanged(self, tmp_path):
        # 等价门拒绝 (R241 修复后门仍会拒绝真实行为变化) → rebuild_failed
        # typed 披露, ok 语义不变, reconcile/诊断照跑 (cross-era 如实红)。
        _write_manifest(tmp_path, {
            "window": {"start": "20250102"},
            "formula_fingerprint": self.FP_PROD,
        })
        self._write_early_manifest(tmp_path, {
            "window": {"start": "20220104", "end": "20241231"},
            "formula_fingerprint": self.FP_EARLY,
        })
        runner = _EarlyScenarioRunner(
            tmp_path,
            rc_by_args={tuple(self.EARLY_BUILD_ARGS): 1},
            err_by_args={tuple(self.EARLY_BUILD_ARGS):
                         "equivalence gate: overlap_mismatch (behavior changed)"},
            heal=False,
        )
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        early = status["early_align"]
        assert early["action"] == "rebuild_failed"
        assert early["rc"] == 1
        assert "overlap_mismatch" in early["error"]
        assert early["prior_fingerprint"] == self.FP_EARLY
        assert status["ok"] is True  # ok 语义 = fetch+生产 build, early 步 fail-open
        assert status["reconcile"]["rc"] == 0
        assert all(v["rc"] == 0 for v in status["diagnostics"].values())

    def test_gate_rejection_never_forces_rebuild(self, tmp_path):
        _write_manifest(tmp_path, {
            "window": {"start": "20250102"},
            "formula_fingerprint": self.FP_PROD,
        })
        self._write_early_manifest(tmp_path, {
            "window": {"start": "20220104", "end": "20241231"},
            "formula_fingerprint": self.FP_EARLY,
        })
        runner = _EarlyScenarioRunner(
            tmp_path,
            rc_by_args={tuple(self.EARLY_BUILD_ARGS): 1},
            heal=False,
        )
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["early_align"]["action"] == "rebuild_failed"
        for call in runner.calls:
            assert "--rebuild-force" not in call[0]

    def test_fingerprint_mismatch_after_rebuild_disclosed(self, tmp_path):
        # 重建 rc=0 但指纹未收敛 (异常写盘形态) → 如实披露 mismatch, 不假称
        # aligned; cross-era 诊断承接真实红面。
        _write_manifest(tmp_path, {
            "window": {"start": "20250102"},
            "formula_fingerprint": self.FP_PROD,
        })
        self._write_early_manifest(tmp_path, {
            "window": {"start": "20220104", "end": "20241231"},
            "formula_fingerprint": self.FP_EARLY,
        })
        runner = _EarlyScenarioRunner(tmp_path, heal=False)
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        early = status["early_align"]
        assert early["action"] == "fingerprint_mismatch_after_rebuild"
        assert early["prior_fingerprint"] == self.FP_EARLY
        assert early["fingerprint"] == self.FP_EARLY  # 未被改写
        assert early["current_fingerprint"] == self.FP_PROD
        assert status["ok"] is True

    def test_early_align_runs_between_build_and_reconcile(self, tmp_path):
        _write_manifest(tmp_path, {
            "window": {"start": "20250102"},
            "formula_fingerprint": self.FP_PROD,
        })
        self._write_early_manifest(tmp_path, {
            "window": {"start": "20220104", "end": "20241231"},
            "formula_fingerprint": self.FP_EARLY,
        })
        runner = _EarlyScenarioRunner(tmp_path)
        run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        arg_sets = [c[0] for c in runner.calls]
        assert arg_sets[0] == ["scripts/btst_court_fetch.py"]
        assert arg_sets[1] == ["scripts/btst_court_build.py", "--start", "20250102"]
        assert arg_sets[2] == self.EARLY_BUILD_ARGS  # 先自愈
        assert arg_sets[3][0] == RECONCILE_SCRIPT_REL  # 后对账/诊断

    def test_fetch_failure_runs_no_early_align(self, tmp_path):
        _write_manifest(tmp_path, {
            "window": {"start": "20250102"},
            "formula_fingerprint": self.FP_PROD,
        })
        runner = _EarlyScenarioRunner(
            tmp_path, rc_by_args={("scripts/btst_court_fetch.py",): 1}
        )
        status = run_court_nightly_refresh(repo_root=tmp_path, _runner=runner)
        assert status["ok"] is False
        assert "early_align" not in status
        assert not any("event_tables_early" in " ".join(c[0]) for c in runner.calls)

    def test_early_table_dir_single_source_with_consumer(self):
        # drift-guard: 编排器写 early 表的目录必须与跨窗口消费方
        # (winrate_payoff_decomposition) 读 early manifest/表的路径单源 —
        # 目录漂移会让自愈重建写进消费方不再读的位置, 证据线静默断裂。
        import screening.offensive.court_nightly_refresh as cnr

        scripts_dir = Path(__file__).resolve().parents[2] / "scripts"
        sys.path.insert(0, str(scripts_dir))
        try:
            import winrate_payoff_decomposition as wpd
        finally:
            sys.path.remove(str(scripts_dir))
        assert Path(cnr.EARLY_TABLE_DIR_REL) == wpd.EARLY_MANIFEST_PATH.parent
        assert Path(cnr.EARLY_TABLE_DIR_REL) == wpd.EARLY_COURT_TABLE_PATH.parent
