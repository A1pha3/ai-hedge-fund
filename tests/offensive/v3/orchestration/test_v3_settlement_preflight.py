"""Settlement-day rehearsal tool tests (R246 Op1).

`scripts/v3_settlement_preflight.py` 在生产 trial root 的隔离副本上预演
退出结算链 (官方 CLI ``v3_trial_session.py advance --execute`` 子进程,
注入排练时钟与排练 bar 源), 把 2026-09-22 首次真实退出结算的执行风险
前移到人眼可拦截窗。证据线 append-only, 结算日爆雷不可回填 (R243 同款
理由); 退出结算代码路径此前只有 fixture 级覆盖
(``test_trial_session_driver`` R216 continuation 用例), 从未在真实形态
数据上执行过。契约:

- 预演成功: settlements 读数 verbatim 报告 (双臂 CLOSED 对称, proceeds/
  fees/realized proxy), 生产 root + identity 目录字节级零写 (前后树
  digest 相等, rc=4 最响亮失败), 副本默认清理 (``--keep`` 保留);
- 排练 bar 源: 窗口内已有 ``daily_*.csv`` 逐字节复制, 缺失会话以最新
  真实 CSV 为模板合成平价链 (pre_close=模板收盘, OHLC=模板收盘,
  pct_chg=0 — 非一字板形态, 确定性逐字节), 只写排练目录;
- 守卫 (先于复制): 生产 root 含非空 ``-wal`` / symlink / 退出会话不可
  派生 (零 OPEN obligation 或多退出会话歧义) 一律类型化拒绝;
- 结算核验: advance 后冷读副本 — settlements 双臂对称 + OPEN obligation
  归零; 任一不满足 = rc=3 (预演失败, 副本保留)。

fixture 复用 ``test_trial_session_driver`` 的官方栈世界 (live_candidates
 crib); 入场先行经官方 advance CLI 子进程预结算 (与生产夜链同参数面)。

Provenance (R246 Op2 对抗收口, 2026-09-18): 13 变异探针隔离 worktree 实跑
定谳 (基线 18 先绿在先) — 13/13 TEETH 零 SURVIVOR: P1 结算核验接线摘除
(读数钉)/P2 零写自证摘除 (rc=4 钉)/P3 WAL 守卫摘除 (冷态钉)/P4 symlink
守卫摘除 (Op2 补钉 test_symlink_component_rejected — 静态自检发现 Op1
「已实现未钉」缺口)/P5 平价链 pre_close 规则漂移 (合成钉)/P6 模板最新性
摘除 (模板钉)/P7 逐字节复制摘除 (合成钉)/P8 多退出会话歧义摘除 (歧义钉)/
P9 零义务拒绝摘除 (零义务钉)/P10 --execute 摘除 (argv 钉)/P11 排练
bar 源错指真实源 (argv 钉)/P12 双臂对称检查摘除 (Op2 补钉
test_asymmetric_settlements_typed_failure — e2e 只喂 ok 形态, 独立钉
必须专门喂 asymmetric)/P13 退出费会话作用域检查摘除 (费用钉)。已知限界
如实入册: 零写 rc=4 钉的杀伤面是工具自身写生产面的未来回归 (探针以真实
突变 production root 取证), 纯读路径变异无致写形态。
"""

from __future__ import annotations

import gc
import json
import sqlite3
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import pytest

from test_official_trial_stack import TRIAL_ID  # noqa: E402
from test_trial_session_driver import (  # noqa: E402
    DECIDE_AT,
    SIGNAL_SESSION,
    TICKERS,
    _DriverWorld,
    _snapshot,
    _tree_digest,
)

SESSION_CLI = (
    Path(__file__).resolve().parents[4] / "scripts" / "v3_trial_session.py"
)

#: 10 个交易日 (全日历连续) 后的出场会话 (世界日历 = 信号日起 16 个连续日)
EXIT_SESSION = SIGNAL_SESSION + timedelta(days=10)

CSV_COLUMNS = (
    "ts_code,trade_date,open,high,low,close,pre_close,pct_chg,vol,amount"
)


def _csv_row(ts_code: str, trade_date: str, *, pre_close: float, o: float,
             h: float, low: float, c: float) -> str:
    pct = round((c - pre_close) / pre_close * 100, 4)
    return f"{ts_code},{trade_date},{o},{h},{low},{c},{pre_close},{pct},100000,1000000"


def _bar_csv(path: Path, session: date, *, pre_close: float, o: float,
             h: float, low: float, c: float) -> Path:
    lines = [CSV_COLUMNS]
    for ticker in TICKERS:
        # kernel 候选 security_id 带 .SZ 后缀 — bar 查找按键全等匹配
        lines.append(
            _csv_row(
                f"{ticker}.SZ", session.strftime("%Y%m%d"),
                pre_close=pre_close, o=o, h=h, low=low, c=c,
            )
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _quiet_world(tmp_path: Path) -> _DriverWorld:
    """官方栈世界 + R35 冷读纪律 (预演守卫拒绝任何非空 ``-wal``)。"""
    world = _DriverWorld(tmp_path)
    from sqlalchemy.engine import Engine

    for obj in gc.get_objects():
        if isinstance(obj, Engine):
            obj.dispose()
    gc.collect()
    return world


def _run(argv: list[str], capsys) -> tuple[int, dict]:
    from scripts.v3_settlement_preflight import main

    rc = main(argv)
    payload = json.loads(capsys.readouterr().out)
    return rc, payload


def _bar_source(tmp_path: Path) -> Path:
    """真实形态模板源 (信号日突破日快照)。"""
    source = tmp_path / "bars"
    source.mkdir(exist_ok=True)
    _bar_csv(
        source / f"daily_{SIGNAL_SESSION:%Y%m%d}.csv",
        SIGNAL_SESSION, pre_close=10.0, o=10.2, h=11.0, low=10.1, c=11.0,
    )
    return source


def _calendar_file(tmp_path: Path) -> Path:
    """世界同款权威日历 (信号日起 16 个连续交易日)。"""
    path = tmp_path / "cal.json"
    if not path.exists():
        sessions = [SIGNAL_SESSION + timedelta(days=offset) for offset in range(16)]
        path.write_text(
            json.dumps([s.strftime("%Y%m%d") for s in sessions]),
            encoding="utf-8",
        )
    return path


def _base_argv(
    root: Path,
    identity: Path,
    tmp_path: Path,
    *,
    bar_source: Path | None = None,
    scratch: Path | None = None,
    keep: bool = False,
    at: str | None = None,
) -> list[str]:
    argv = [
        "--trial-root", str(root),
        "--identity-dir", str(identity),
        "--trial-id", TRIAL_ID,
        "--calendar", str(_calendar_file(tmp_path)),
        "--bar-source", str(bar_source or tmp_path / "bars"),
        "--scratch-root", str(scratch or tmp_path / "scratch"),
    ]
    if at is not None:
        argv += ["--at", at]
    if keep:
        argv.append("--keep")
    return argv


def _canned_evidence(
    *,
    open_obligations: int = 1,
    exit_session: date = EXIT_SESSION,
    settlements_status: str = "ok",
    per_arm_closed_lots: int = 1,
    quantity_units: int = 300,
    proceeds_cents: int = 327_000,
    exit_fees_cents: int | None = 500,
    paired_symmetry: str = "ok",
    prior_settlements: list[dict] | None = None,
):
    """collect_evidence 的 canned 替身 (预检面 / 结算面两次调用按 root 分派)。"""
    obligation = {
        "security_id": "600162.SH",
        "quantity_units": quantity_units,
        "signal_session": SIGNAL_SESSION.isoformat(),
        "entry_settlement_session": (SIGNAL_SESSION + timedelta(days=1)).isoformat(),
        "target_exit_session": exit_session.isoformat(),
        "exit_limit_price_cents": 1,
        "bar_status": "pending",
    }
    settlement = {
        "security_id": "600162.SH",
        "quantity_units": quantity_units,
        "exit_session": exit_session.isoformat(),
        "proceeds_cents": proceeds_cents,
        "exit_fees_cents": exit_fees_cents,
        "realized_net_proxy_cents": proceeds_cents - 300_000 - (exit_fees_cents or 0),
        "realized_note": "proxy (诊断非官方 outcome)",
    }
    calls: list[Path] = []

    def _fake_collect(root, trial_id, arms=("champion", "challenger"), *,
                      calendar_dates=None):
        calls.append(Path(root))
        del trial_id, arms, calendar_dates
        if len(calls) == 1:
            arms_payload = {
                arm: {
                    "status": "ok",
                    "open_obligations": open_obligations,
                    "obligations": [dict(obligation)] * open_obligations,
                    "cross_check": {"status": "ok", "expected_lines": open_obligations},
                }
                for arm in ("champion", "challenger")
            }
            return {
                "status": "ok",
                "exit_preflight": {
                    "status": "findings" if open_obligations else "ready",
                    "arms": arms_payload,
                    "paired_symmetry": {"status": "ok"},
                },
            }
        prior = [dict(item) for item in (prior_settlements or [])]
        arms_payload = {
            arm: {
                "status": (
                    "ok"
                    if settlements_status == "ok"
                    and (per_arm_closed_lots or prior)
                    else settlements_status
                ),
                "closed_lots": per_arm_closed_lots + len(prior),
                "settlements": [dict(settlement)] * per_arm_closed_lots + prior,
            }
            for arm in ("champion", "challenger")
        }
        symmetry_status = "ok"
        if settlements_status == "findings":
            arms_payload["challenger"]["settlements"][0]["proceeds_cents"] = 1
            symmetry_status = "asymmetric"
        return {
            "status": settlements_status,
            "exit_preflight": {
                # 结算后形态: lot 已 CLOSED → OPEN obligation 归零
                "status": "ready",
                "arms": {
                    arm: {"status": "ok", "open_obligations": 0,
                          "obligations": []}
                    for arm in ("champion", "challenger")
                },
                "paired_symmetry": {"status": "ok"},
            },
            "settlements": {
                "status": settlements_status,
                "arms": arms_payload,
                "paired_symmetry": {"status": paired_symmetry},
            },
        }

    return _fake_collect, calls


# ---------------------------------------------------------------------------
# 守卫族: 先于复制的类型化拒绝 (生产面结构性零写)
# ---------------------------------------------------------------------------

class TestGuards:
    def test_missing_trial_root_typed(self, tmp_path, capsys) -> None:
        rc, payload = _run(
            _base_argv(tmp_path / "no-such-root", tmp_path, tmp_path), capsys
        )
        assert rc == 2
        assert payload["ok"] is False
        assert payload["code"] == "trial_root_missing"
        assert payload["production_root_untouched"] is True

    def test_nonempty_wal_rejected(self, tmp_path, capsys) -> None:
        root = tmp_path / "root"
        root.mkdir()
        (root / "decisions.sqlite3-wal").write_bytes(b"live writer")
        rc, payload = _run(_base_argv(root, tmp_path, tmp_path), capsys)
        assert rc == 2
        assert payload["code"] == "trial_root_not_quiescent"
        assert payload["production_root_untouched"] is True

    def test_symlink_component_rejected(self, tmp_path, capsys) -> None:
        root = tmp_path / "root"
        root.mkdir()
        (root / "decisions.sqlite3").write_bytes(b"cold")
        (root / "link").symlink_to(tmp_path / "elsewhere")
        rc, payload = _run(_base_argv(root, tmp_path, tmp_path), capsys)
        assert rc == 2
        assert payload["code"] == "trial_root_symlink"
        assert payload["production_root_untouched"] is True

    def test_missing_bar_source_typed(self, tmp_path, capsys) -> None:
        root = tmp_path / "root"
        root.mkdir()
        rc, payload = _run(_base_argv(root, tmp_path, tmp_path), capsys)
        assert rc == 2
        assert payload["code"] == "bar_source_missing"
        assert payload["production_root_untouched"] is True

    def test_no_open_obligations_typed(self, tmp_path, capsys, monkeypatch) -> None:
        root = tmp_path / "root"
        root.mkdir()
        source = _bar_source(tmp_path)
        fake, _ = _canned_evidence(open_obligations=0)
        import scripts.v3_settlement_preflight as tool

        monkeypatch.setattr(tool, "collect_evidence", fake)
        rc, payload = _run(
            _base_argv(root, tmp_path, tmp_path, bar_source=source), capsys
        )
        assert rc == 2
        assert payload["code"] == "no_open_exit_obligations"
        assert payload["production_root_untouched"] is True

    def test_ambiguous_exit_sessions_typed(self, tmp_path, capsys, monkeypatch) -> None:
        root = tmp_path / "root"
        root.mkdir()
        source = _bar_source(tmp_path)
        import scripts.v3_settlement_preflight as tool

        obligation = {
            "security_id": "600162.SH",
            "quantity_units": 300,
            "signal_session": SIGNAL_SESSION.isoformat(),
            "entry_settlement_session": (
                SIGNAL_SESSION + timedelta(days=1)
            ).isoformat(),
            "target_exit_session": EXIT_SESSION.isoformat(),
            "exit_limit_price_cents": 1,
            "bar_status": "pending",
        }

        def _fake(root_, trial_id, arms=("champion", "challenger"), *,
                  calendar_dates=None):
            collect_calls.append(1)
            del root_, trial_id, arms, calendar_dates
            obligations = [dict(obligation) for _ in range(2)]
            # 第二条 obligation 指向另一退出会话 → 单窗预演形态歧义
            obligations[1]["target_exit_session"] = (
                EXIT_SESSION + timedelta(days=1)
            ).isoformat()
            return {
                "status": "ok",
                "exit_preflight": {
                    "status": "findings",
                    "arms": {
                        arm: {
                            "status": "ok",
                            "open_obligations": 2,
                            "obligations": obligations,
                            "cross_check": {"status": "ok",
                                            "expected_lines": 2},
                        }
                        for arm in ("champion", "challenger")
                    },
                    "paired_symmetry": {"status": "ok"},
                },
            }

        collect_calls: list = []
        monkeypatch.setattr(tool, "collect_evidence", _fake)
        rc, result = _run(
            _base_argv(root, tmp_path, tmp_path, bar_source=source), capsys
        )
        assert rc == 2
        assert result["code"] == "ambiguous_exit_sessions"


# ---------------------------------------------------------------------------
# 排练 bar 源: 复制逐字节 + 平价链合成确定性
# ---------------------------------------------------------------------------

class TestRehearsalBarSource:
    def _window(self) -> list[date]:
        return [SIGNAL_SESSION + timedelta(days=offset) for offset in range(11)]

    def test_existing_copied_verbatim_missing_synthesized_flat(
        self, tmp_path
    ) -> None:
        from scripts.v3_settlement_preflight import prepare_rehearsal_bar_source

        source = tmp_path / "real-bars"
        source.mkdir()
        real = _bar_csv(
            source / f"daily_{SIGNAL_SESSION:%Y%m%d}.csv",
            SIGNAL_SESSION, pre_close=10.0, o=10.2, h=11.0, low=10.1, c=11.0,
        )
        out_dir = tmp_path / "rehearsal-bars"
        prepared = prepare_rehearsal_bar_source(
            real_source=source,
            out_dir=out_dir,
            window=self._window(),
        )
        assert prepared["copied"] == [SIGNAL_SESSION.isoformat()]
        assert prepared["synthesized"] == [
            session.isoformat() for session in self._window()[1:]
        ]
        # 已有文件逐字节保留
        assert (out_dir / real.name).read_bytes() == real.read_bytes()
        # 合成日: 平价链 — pre_close=最新真实收盘, OHLC=同一价, pct=0
        for session in self._window()[1:]:
            rows = (out_dir / f"daily_{session:%Y%m%d}.csv").read_text().splitlines()
            assert rows[0] == CSV_COLUMNS
            for row in rows[1:]:
                fields = row.split(",")
                assert fields[1] == session.strftime("%Y%m%d")
                assert fields[2] == fields[3] == fields[4] == fields[5] == "11.0"
                assert fields[6] == "11.0"
                assert float(fields[7]) == 0.0

    def test_synthesis_deterministic_across_runs(self, tmp_path) -> None:
        from scripts.v3_settlement_preflight import prepare_rehearsal_bar_source

        source = tmp_path / "real-bars"
        source.mkdir()
        _bar_csv(
            source / f"daily_{SIGNAL_SESSION:%Y%m%d}.csv",
            SIGNAL_SESSION, pre_close=10.0, o=10.2, h=11.0, low=10.1, c=11.0,
        )
        digests = []
        for run in range(2):
            out_dir = tmp_path / f"rehearsal-{run}"
            prepare_rehearsal_bar_source(
                real_source=source, out_dir=out_dir, window=self._window()
            )
            digest = _tree_digest(out_dir)
            digests.append(digest)
        assert digests[0] == digests[1]

    def test_template_is_latest_real_csv(self, tmp_path) -> None:
        """合成模板 = 最新真实 CSV (多文件源时), 平价基准取其收盘。"""
        from scripts.v3_settlement_preflight import prepare_rehearsal_bar_source

        source = tmp_path / "real-bars"
        source.mkdir()
        _bar_csv(
            source / f"daily_{SIGNAL_SESSION:%Y%m%d}.csv",
            SIGNAL_SESSION, pre_close=10.0, o=10.2, h=11.0, low=10.1, c=11.0,
        )
        later = SIGNAL_SESSION + timedelta(days=1)
        _bar_csv(
            source / f"daily_{later:%Y%m%d}.csv",
            later, pre_close=11.0, o=10.9, h=11.0, low=10.8, c=10.95,
        )
        out_dir = tmp_path / "rehearsal-bars"
        window = [SIGNAL_SESSION + timedelta(days=offset) for offset in range(4)]
        prepare_rehearsal_bar_source(
            real_source=source, out_dir=out_dir, window=window,
        )
        # 窗口内已有两日逐字节复制; 之后的日子以 later (最新) 收盘 10.95 平价
        tail = window[2]
        rows = (out_dir / f"daily_{tail:%Y%m%d}.csv").read_text().splitlines()
        for row in rows[1:]:
            fields = row.split(",")
            assert fields[5] == "10.95" and fields[6] == "10.95"


# ---------------------------------------------------------------------------
# advance 子进程: 官方 CLI 同源参数面
# ---------------------------------------------------------------------------

class TestAdvanceInvocation:
    def test_advance_argv_official_shape(self, tmp_path, capsys, monkeypatch) -> None:
        root = tmp_path / "root"
        root.mkdir()
        source = tmp_path / "real-bars"
        source.mkdir()
        _bar_csv(
            source / f"daily_{SIGNAL_SESSION:%Y%m%d}.csv",
            SIGNAL_SESSION, pre_close=10.0, o=10.2, h=11.0, low=10.1, c=11.0,
        )
        fake, calls = _canned_evidence(open_obligations=1)
        import scripts.v3_settlement_preflight as tool

        monkeypatch.setattr(tool, "collect_evidence", fake)
        captured: dict = {}

        def _fake_advance(argv, cwd):
            captured["argv"] = list(argv)
            captured["cwd"] = cwd
            return 0, {"ok": True, "mode": "execute"}, ""

        monkeypatch.setattr(tool, "_run_advance", _fake_advance)
        scratch = tmp_path / "scratch"
        at = "2026-09-22T15:05:00+00:00"
        rc, payload = _run(
            _base_argv(root, tmp_path, tmp_path, bar_source=source,
                       scratch=scratch, at=at),
            capsys,
        )
        assert rc == 0, payload
        argv = captured["argv"]
        assert argv[1].endswith("v3_trial_session.py")
        assert "advance" in argv
        for flag in ("--identity-dir", "--trial-root", "--trial-id", "--calendar",
                     "--signal-session", "--through-session", "--bar-source",
                     "--now", "--execute"):
            assert flag in argv, flag
        # trial-root 指向副本 (scratch 下的 stamped copy, 绝不是生产 root);
        # bar-source 指向排练目录
        trial_root_arg = argv[argv.index("--trial-root") + 1]
        assert trial_root_arg.startswith(str(scratch))
        assert trial_root_arg.endswith("copy")
        assert str(root) not in trial_root_arg
        assert argv[argv.index("--signal-session") + 1] == SIGNAL_SESSION.isoformat()
        assert argv[argv.index("--through-session") + 1] == EXIT_SESSION.isoformat()
        assert argv[argv.index("--bar-source") + 1] == str(
            scratch / "rehearsal-bars"
        )
        # 子进程 cwd ≠ 调用方 cwd: 全部路径参数必须已解析为绝对
        # (A5 宿主冒烟实锤: 相对 identity 路径在子进程视角下失配
        # identity_check_failed)
        for flag in ("--identity-dir", "--trial-root", "--calendar",
                     "--bar-source"):
            assert Path(argv[argv.index(flag) + 1]).is_absolute(), flag
        assert argv[argv.index("--now") + 1] == at
        # 成功默认清理副本
        assert not scratch.exists() or not any(scratch.rglob("*"))


# ---------------------------------------------------------------------------
# 结算核验: settlements 读数断言族
# ---------------------------------------------------------------------------

class TestSettlementVerification:
    def _happy(self, monkeypatch, tmp_path, *, settlements_status="ok",
               per_arm_closed_lots=1, exit_fees_cents=500):
        root = tmp_path / "root"
        root.mkdir()
        _bar_source(tmp_path)
        fake, _ = _canned_evidence(
            settlements_status=settlements_status,
            per_arm_closed_lots=per_arm_closed_lots,
            exit_fees_cents=exit_fees_cents,
        )
        import scripts.v3_settlement_preflight as tool

        monkeypatch.setattr(tool, "collect_evidence", fake)
        monkeypatch.setattr(
            tool, "_run_advance",
            lambda argv, cwd: (0, {"ok": True, "mode": "execute"}, ""),
        )
        return root

    def test_symmetric_closed_settlement_passes(self, tmp_path, capsys,
                                                monkeypatch) -> None:
        root = self._happy(monkeypatch, tmp_path)
        rc, payload = _run(_base_argv(root, tmp_path, tmp_path), capsys)
        assert rc == 0, payload
        assert payload["ok"] is True
        assert payload["exit_session"] == EXIT_SESSION.isoformat()
        assert payload["paired_symmetry"] == "ok"
        for arm in ("champion", "challenger"):
            item = payload["settlements"][arm][0]
            assert item["quantity_units"] == 300
            assert item["proceeds_cents"] > 0
            assert item["realized_note"].startswith("proxy")

    def test_missing_exit_fees_typed_failure(self, tmp_path, capsys,
                                             monkeypatch) -> None:
        root = self._happy(monkeypatch, tmp_path, exit_fees_cents=None)
        rc, payload = _run(_base_argv(root, tmp_path, tmp_path), capsys)
        assert rc == 3
        assert payload["ok"] is False
        assert payload["code"] == "settlement_shape_unexpected"

    def test_asymmetric_settlements_typed_failure(self, tmp_path, capsys,
                                                  monkeypatch) -> None:
        """双臂各自 ok 但配对对称性异常 — 独立可观察 (P12 靶钉)。"""
        root = tmp_path / "root"
        root.mkdir()
        _bar_source(tmp_path)
        fake, _ = _canned_evidence(
            open_obligations=1, paired_symmetry="asymmetric"
        )
        import scripts.v3_settlement_preflight as tool

        monkeypatch.setattr(tool, "collect_evidence", fake)
        monkeypatch.setattr(
            tool, "_run_advance",
            lambda argv, cwd: (0, {"ok": True, "mode": "execute"}, ""),
        )
        rc, payload = _run(_base_argv(root, tmp_path, tmp_path), capsys)
        assert rc == 3
        assert payload["ok"] is False
        assert payload["code"] == "settlement_shape_unexpected"
        assert payload.get("paired_symmetry") == "asymmetric"

    def test_zero_closed_lots_typed_failure(self, tmp_path, capsys,
                                            monkeypatch) -> None:
        root = self._happy(monkeypatch, tmp_path, per_arm_closed_lots=0)
        rc, payload = _run(_base_argv(root, tmp_path, tmp_path), capsys)
        assert rc == 3
        assert payload["ok"] is False
        assert payload["code"] == "settlement_shape_unexpected"

    def test_historical_closed_lots_are_out_of_rehearsal_window(
        self, tmp_path, capsys, monkeypatch
    ) -> None:
        # R307/R322 C1: 历史真实结算 lot (exit_session 早于预演会话) 不得
        # 触发逐项 exit_session 断言; 本次预演 lot 仍被核验并报告。
        prior = {
            "security_id": "600162.SH",
            "quantity_units": 300,
            "exit_session": "2026-09-22",
            "proceeds_cents": 327_000,
            "exit_fees_cents": 500,
            "realized_net_proxy_cents": 26_500,
            "realized_note": "proxy (诊断非官方 outcome)",
        }
        root = tmp_path / "root"
        root.mkdir()
        _bar_source(tmp_path)
        fake, _ = _canned_evidence(prior_settlements=[prior])
        import scripts.v3_settlement_preflight as tool

        monkeypatch.setattr(tool, "collect_evidence", fake)
        monkeypatch.setattr(
            tool, "_run_advance",
            lambda argv, cwd: (0, {"ok": True, "mode": "execute"}, ""),
        )
        rc, payload = _run(_base_argv(root, tmp_path, tmp_path), capsys)
        assert rc == 0, payload
        assert payload["ok"] is True
        for arm in ("champion", "challenger"):
            items = payload["settlements"][arm]
            assert len(items) == 1
            assert items[0]["exit_session"] == EXIT_SESSION.isoformat()

    def test_only_historical_closed_lots_typed_failure(
        self, tmp_path, capsys, monkeypatch
    ) -> None:
        # 历史 lot 不能冒充本次预演结算成功 (过滤后为空 → fail-closed)。
        prior = {
            "security_id": "600162.SH",
            "quantity_units": 300,
            "exit_session": "2026-09-22",
            "proceeds_cents": 327_000,
            "exit_fees_cents": 500,
            "realized_net_proxy_cents": 26_500,
            "realized_note": "proxy (诊断非官方 outcome)",
        }
        root = tmp_path / "root"
        root.mkdir()
        _bar_source(tmp_path)
        fake, _ = _canned_evidence(
            per_arm_closed_lots=0, prior_settlements=[prior]
        )
        import scripts.v3_settlement_preflight as tool

        monkeypatch.setattr(tool, "collect_evidence", fake)
        monkeypatch.setattr(
            tool, "_run_advance",
            lambda argv, cwd: (0, {"ok": True, "mode": "execute"}, ""),
        )
        rc, payload = _run(_base_argv(root, tmp_path, tmp_path), capsys)
        assert rc == 3
        assert payload["ok"] is False
        assert payload["code"] == "settlement_shape_unexpected"
        assert payload["expected"] == EXIT_SESSION.isoformat()
        assert payload["actual_exit_sessions"] == ["2026-09-22"]


# ---------------------------------------------------------------------------
# 零写自证: rc=4 最响亮失败
# ---------------------------------------------------------------------------

class TestZeroWrite:
    def test_production_mutation_is_rc4(self, tmp_path, capsys, monkeypatch) -> None:
        root = tmp_path / "root"
        root.mkdir()
        (root / "decisions.sqlite3").write_bytes(b"cold")
        _bar_source(tmp_path)
        fake, _ = _canned_evidence(open_obligations=1)
        import scripts.v3_settlement_preflight as tool

        monkeypatch.setattr(tool, "collect_evidence", fake)

        def _mutating_advance(argv, cwd):
            (root / "decisions.sqlite3").write_bytes(b"MUTATED")
            return 0, {"ok": True}, ""

        monkeypatch.setattr(tool, "_run_advance", _mutating_advance)
        rc, payload = _run(_base_argv(root, tmp_path, tmp_path), capsys)
        assert rc == 4
        assert payload["ok"] is False
        assert payload["code"] == "production_root_mutated"
        assert payload["production_root_untouched"] is False


# ---------------------------------------------------------------------------
# 副本保留语义
# ---------------------------------------------------------------------------

class TestKeepSemantics:
    def test_keep_retains_copy_on_success(self, tmp_path, capsys, monkeypatch) -> None:
        root = tmp_path / "root"
        root.mkdir()
        _bar_source(tmp_path)
        fake, _ = _canned_evidence(open_obligations=1)
        import scripts.v3_settlement_preflight as tool

        monkeypatch.setattr(tool, "collect_evidence", fake)
        monkeypatch.setattr(
            tool, "_run_advance",
            lambda argv, cwd: (0, {"ok": True, "mode": "execute"}, ""),
        )
        scratch = tmp_path / "scratch"
        rc, payload = _run(
            _base_argv(root, tmp_path, tmp_path, scratch=scratch, keep=True),
            capsys,
        )
        assert rc == 0
        assert payload["copy_root"] is not None
        assert scratch.exists()

    def test_failure_retains_copy_for_diagnosis(self, tmp_path, capsys,
                                                monkeypatch) -> None:
        root = tmp_path / "root"
        root.mkdir()
        _bar_source(tmp_path)
        fake, _ = _canned_evidence(open_obligations=1, per_arm_closed_lots=0)
        import scripts.v3_settlement_preflight as tool

        monkeypatch.setattr(tool, "collect_evidence", fake)
        monkeypatch.setattr(
            tool, "_run_advance",
            lambda argv, cwd: (0, {"ok": True, "mode": "execute"}, ""),
        )
        scratch = tmp_path / "scratch"
        rc, payload = _run(_base_argv(root, tmp_path, tmp_path, scratch=scratch), capsys)
        assert rc == 3
        assert payload["copy_root"] is not None
        assert scratch.exists()


# ---------------------------------------------------------------------------
# 全链 e2e: 官方世界 live_candidates → 预结算入场 → 预演结算出场
# ---------------------------------------------------------------------------

class TestEndToEndWorld:
    def test_rehearsal_settles_exit_on_official_world(
        self, tmp_path: Path, tmp_path_factory, capsys, monkeypatch
    ) -> None:
        from src.screening.offensive.setups.btst_breakout import BtstBreakoutSetup
        from test_trial_session_driver import _hit_result, _miss_result

        def _detect(self, ticker: str, trade_date: str, context: dict):
            prices = context.get("prices")
            if prices is None or len(prices) == 0:
                return _miss_result(ticker, trade_date)
            if float(prices.iloc[-1]["close"]) <= 10.0:
                return _miss_result(ticker, trade_date)
            return _hit_result(ticker)

        monkeypatch.setattr(BtstBreakoutSetup, "detect", _detect)
        world = _quiet_world(tmp_path)
        world.driver.ensure_trial_registration()
        world.driver.decide_session(
            snapshot=_snapshot(), signal_session=SIGNAL_SESSION, now=DECIDE_AT
        )

        # 真实形态 bar 源: 信号日 (突破日) + 入场结算日
        bar_source = tmp_path_factory.mktemp("bars-src")
        _bar_csv(
            bar_source / f"daily_{SIGNAL_SESSION:%Y%m%d}.csv",
            SIGNAL_SESSION, pre_close=10.0, o=10.2, h=11.0, low=10.1, c=11.0,
        )
        entry_day = SIGNAL_SESSION + timedelta(days=1)
        _bar_csv(
            bar_source / f"daily_{entry_day:%Y%m%d}.csv",
            entry_day, pre_close=11.0, o=10.9, h=11.0, low=10.8, c=10.95,
        )

        # 入场先行结算 (官方 advance CLI 子进程, 夜链同款参数面):
        # 窗口 [S..S+1] → lot OPEN (否则预演无从派生退出义务)
        import subprocess

        pre_at = datetime.combine(
            entry_day, time(15, 5), tzinfo=timezone.utc
        ).isoformat()
        pre = subprocess.run(
            [
                sys.executable, str(SESSION_CLI), "advance",
                "--identity-dir", str(world.identity_dir),
                "--trial-root", str(world.root),
                "--trial-id", TRIAL_ID,
                "--calendar", str(world.calendar_path),
                "--signal-session", SIGNAL_SESSION.isoformat(),
                "--through-session", entry_day.isoformat(),
                "--bar-source", str(bar_source),
                "--now", pre_at,
                "--execute",
            ],
            cwd=str(SESSION_CLI.parents[1]),
            capture_output=True, text=True, timeout=600,
        )
        assert pre.returncode == 0, (
            pre.stdout[-2000:] + "\n--- stderr ---\n" + pre.stderr[-2000:]
        )

        # 冷读纪律: 子进程退出后引擎已闭, 但同进程世界仍持池化引擎 —
        # 全量 dispose + gc (R41/R42 手法), 生产 root 恢复静默冷态
        from sqlalchemy.engine import Engine

        for obj in gc.get_objects():
            if isinstance(obj, Engine):
                obj.dispose()
        gc.collect()

        identity_before = _tree_digest(world.identity_dir)
        root_before = _tree_digest(world.root)
        scratch = tmp_path / "scratch"

        exit_at = datetime.combine(
            EXIT_SESSION, time(15, 5), tzinfo=timezone.utc
        ).isoformat()
        rc, payload = _run(
            _base_argv(
                world.root, world.identity_dir, tmp_path,
                bar_source=bar_source, scratch=scratch,
                at=exit_at, keep=True,
            ),
            capsys,
        )

        assert rc == 0, json.dumps(payload, ensure_ascii=False)[:3000]
        assert payload["ok"] is True
        assert payload["exit_session"] == EXIT_SESSION.isoformat()
        assert payload["production_root_untouched"] is True
        assert payload["paired_symmetry"] == "ok"
        for arm in ("champion", "challenger"):
            settlements = payload["settlements"][arm]
            # 世界 kernel 的规划行数是该世界的真值 (本世界恰 1 行/臂);
            # 断言锁定的是结算事实形状, 不是行数先验
            assert len(settlements) >= 1
            for item in settlements:
                assert item["quantity_units"] > 0
                assert item["proceeds_cents"] > 0
                assert item["exit_session"] == EXIT_SESSION.isoformat()
                assert item["exit_fees_cents"] is not None
        # 生产 root + identity 字节级零写 (独立复证)
        assert _tree_digest(world.root) == root_before
        assert _tree_digest(world.identity_dir) == identity_before
        # 副本内 CLOSED lot 落库 (keep 保留, 独立 SQL 复证)
        ledgers = [
            scratch.rglob("arms/champion/capital.sqlite3").__next__(),
            scratch.rglob("arms/challenger/capital.sqlite3").__next__(),
        ]
        closed_states = []
        for ledger in sorted(ledgers):
            with sqlite3.connect(f"file:{ledger}?mode=ro", uri=True) as conn:
                rows = conn.execute(
                    "SELECT state, COUNT(*) FROM positions GROUP BY state"
                ).fetchall()
            closed_states.append(dict(rows))
        for arm_states in closed_states:
            assert arm_states.get("OPEN", 0) == 0, arm_states
            assert arm_states.get("CLOSED", 0) >= 1, arm_states
