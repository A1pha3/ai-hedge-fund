"""v3_settlement_week_gate 结算周就绪门钉族 (R249 Op1)。

全 hermetic: tmp trial root (``test_v3_trial_evidence`` 夹具世界复用) +
一次性 ephemeral 身份目录 (``generate_governance_identity``) + tmp bar 源
目录, 零宿主 data/ 读取。判定只消费 ``collect_evidence`` payload 既有段
(R245 closure / R243 exit_preflight / R244 settlements) 与既有单一实现
(``verify_identity_directory`` / R246 quiescence helper), 本工具零谓词
fork。verdict 恰一行在前 (R247/R248 consumer 家族契约), NOT_READY 方向
fail-closed (不可读的 check 不能算绿, 无 GATE_READY 行即无人可误读)。

孤立世界纪律 (R245 Op2 先例): closure 的每个 fail 子形态各有独立世界
(spine 缺席 / past_due 无 OPEN / exit_overdue), 不共享可达通路。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest

import scripts.v3_settlement_week_gate as gate_mod
from scripts.v3_settlement_week_gate import (
    GateEvidenceUnavailable,
    _preflight_check,
    evaluate,
    main as gate_main,
)
from src.screening.offensive.v3.evidence.governance_identity import (
    generate_governance_identity,
)
from tests.offensive.v3.orchestration.test_v3_trial_evidence import (
    _make_bars,
    _make_spine,
    _preflight_world,
    _settled_world,
    _world_closure,
)

TRIAL_ID = "trial-evidence-t1"

CHECK_ORDER = (
    "identity",
    "quiescence",
    "evidence",
    "closure",
    "exit_preflight",
    "bar_source",
)


def _identity_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "identity"
    generate_governance_identity(directory)
    return directory


def _bar_source(tmp_path: Path, sessions: list[str]) -> Path:
    directory = tmp_path / "bar-source"
    directory.mkdir()
    for session in sessions:
        (directory / f"daily_{session.replace('-', '')}.csv").write_text(
            "ts_code,close\n600162.SH,10.0\n", encoding="utf-8"
        )
    return directory


def _calendar(tmp_path: Path) -> Path:
    path = tmp_path / "cal.json"
    path.write_text(
        json.dumps([f"202609{day:02d}" for day in range(1, 31)]),
        encoding="utf-8",
    )
    return path


def _gate_args(
    tmp_path: Path,
    root: Path,
    identity: Path,
    bars: Path,
    *,
    extra: list[str] | None = None,
) -> list[str]:
    return [
        "--trial-root", str(root),
        "--trial-id", TRIAL_ID,
        "--identity-dir", str(identity),
        "--calendar", str(_calendar(tmp_path)),
        "--bar-source", str(bars),
        *(extra or []),
    ]


def _ready_world(tmp_path: Path) -> Path:
    root = _preflight_world(tmp_path)
    _make_spine(root, enrolled=[("2026-09-03", "2026-09-16")])
    return root


def _run_gate(tmp_path: Path, root: Path, identity: Path, bars: Path, **kw):
    args = _gate_args(tmp_path, root, identity, bars, **kw)
    rc = gate_main(args)
    return rc


def _lines(capsys) -> list[str]:
    return capsys.readouterr().out.strip().splitlines()


class TestSettlementWeekGate:
    """就绪门钉族: verdict 恰一行 + checks 声明序 + fail-closed 方向。"""

    def test_ready_world_line_shape_and_rc(self, tmp_path, capsys) -> None:
        root = _ready_world(tmp_path)
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-03", "2026-09-04"])
        rc = _run_gate(tmp_path, root, identity, bars)
        lines = _lines(capsys)
        assert rc == 0
        assert lines[0] == "GATE_READY exit=2026-09-13 arms=2"
        assert sum(1 for line in lines if line.startswith("GATE_")) == 1
        ok_lines = [line for line in lines[1:] if line.strip()]
        assert [line.split()[1].rstrip(":") for line in ok_lines] == list(
            CHECK_ORDER
        )
        assert all(line.startswith("  ok ") for line in ok_lines)

    def test_ready_zero_write(self, tmp_path) -> None:
        root = _ready_world(tmp_path)
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-04"])

        def tree_digest() -> dict[str, str]:
            out: dict[str, str] = {}
            for base in (root, identity):
                for path in sorted(base.rglob("*")):
                    if path.is_file():
                        out[str(path.relative_to(base))] = hashlib.sha256(
                            path.read_bytes()
                        ).hexdigest()
            return out

        before = tree_digest()
        payload = evaluate(
            root,
            TRIAL_ID,
            identity_dir=identity,
            calendar_dates={date(2026, 9, day) for day in range(1, 31)},
            bar_source=bars,
        )
        assert payload["verdict"] == "READY"
        assert tree_digest() == before

    def test_json_payload_shape(self, tmp_path, capsys) -> None:
        root = _ready_world(tmp_path)
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-04"])
        rc = _run_gate(tmp_path, root, identity, bars, extra=["--json"])
        out = capsys.readouterr().out
        assert rc == 0
        payload = json.loads(out)
        assert payload["verdict"] == "READY"
        assert payload["earliest_target_exit_session"] == "2026-09-13"
        assert [c["name"] for c in payload["checks"]] == list(CHECK_ORDER)
        assert all(c["status"] == "ok" for c in payload["checks"])

    def test_identity_corrupt_is_not_ready(self, tmp_path, capsys) -> None:
        root = _ready_world(tmp_path)
        identity = _identity_dir(tmp_path)
        (identity / "identity.json").write_text("{garbage", encoding="utf-8")
        bars = _bar_source(tmp_path, ["2026-09-04"])
        rc = _run_gate(tmp_path, root, identity, bars)
        assert rc == 1
        assert _lines(capsys)[0] == "GATE_NOT_READY checks=identity"

    def test_wal_residue_is_not_ready(self, tmp_path, capsys) -> None:
        root = _ready_world(tmp_path)
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-04"])
        (root / "arms" / "champion" / "capital.sqlite3-wal").write_bytes(
            b"residue"
        )
        rc = _run_gate(tmp_path, root, identity, bars)
        assert rc == 1
        assert _lines(capsys)[0] == "GATE_NOT_READY checks=quiescence"

    def test_spine_unavailable_fail_closed(self, tmp_path, capsys) -> None:
        root = _preflight_world(tmp_path)  # 无 spine = 启动未完成形态
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-04"])
        rc = _run_gate(tmp_path, root, identity, bars)
        assert rc == 1
        assert _lines(capsys)[0] == "GATE_NOT_READY checks=closure"

    def test_past_due_without_open_lots_is_closure_fail(
        self, tmp_path, capsys
    ) -> None:
        root = _world_closure(
            tmp_path,
            run_exit="2026-09-30",
            bars=("2026-09-17",),
            champion_positions=[],
            challenger_positions=[],
        )
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-17"])
        rc = _run_gate(tmp_path, root, identity, bars)
        assert rc == 1
        assert _lines(capsys)[0] == "GATE_NOT_READY checks=closure"

    def test_exit_overdue_is_closure_fail(self, tmp_path, capsys) -> None:
        root = _world_closure(tmp_path, run_exit="2026-09-04")
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-03", "2026-09-04"])
        rc = _run_gate(tmp_path, root, identity, bars)
        assert rc == 1
        # 复合红形态 (如实钉): target 09-04 == latest bar → closure
        # exit_overdue 之外, exit_preflight 对同一逾期义务也不再 ready —
        # 两个 check 独立看到同一事实, 声明序串确定性。孤立单红世界由
        # past_due (closure-only) 与 spine 缺席 (closure-only) 世界承接。
        assert _lines(capsys)[0] == (
            "GATE_NOT_READY checks=closure,exit_preflight"
        )

    def test_exit_preflight_asymmetry_is_not_ready(
        self, tmp_path, capsys
    ) -> None:
        root = _preflight_world(tmp_path, challenger_kwargs={"qty": 100})
        _make_spine(root, enrolled=[("2026-09-03", "2026-09-16")])
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-04"])
        rc = _run_gate(tmp_path, root, identity, bars)
        assert rc == 1
        assert _lines(capsys)[0] == "GATE_NOT_READY checks=exit_preflight"

    def test_bar_source_behind_is_not_ready(self, tmp_path, capsys) -> None:
        root = _ready_world(tmp_path)
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-03"])  # < latest_bar 09-04
        rc = _run_gate(tmp_path, root, identity, bars)
        assert rc == 1
        assert _lines(capsys)[0] == "GATE_NOT_READY checks=bar_source"

    def test_bar_source_dir_missing_is_not_ready(
        self, tmp_path, capsys
    ) -> None:
        root = _ready_world(tmp_path)
        identity = _identity_dir(tmp_path)
        bars = tmp_path / "bar-source"  # 不创建
        rc = _run_gate(tmp_path, root, identity, bars)
        assert rc == 1
        assert _lines(capsys)[0] == "GATE_NOT_READY checks=bar_source"

    def test_settled_world_verdict(self, tmp_path, capsys) -> None:
        root = _settled_world(tmp_path)
        _make_spine(root, enrolled=[("2026-09-03", "2026-09-16")])
        (root / "bars-evidence.sqlite3").unlink()
        _make_bars(root, ["2026-09-18"])  # window elapsed → closure complete
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-18"])
        rc = _run_gate(tmp_path, root, identity, bars)
        assert rc == 0
        assert _lines(capsys)[0] == "GATE_SETTLED closed_lots=2"

    def test_not_applicable_no_open_no_settlements(
        self, tmp_path, capsys
    ) -> None:
        root = _ready_world(tmp_path)
        for arm in ("champion", "challenger"):
            conn = sqlite3.connect(root / "arms" / arm / "capital.sqlite3")
            conn.execute("DELETE FROM positions")
            conn.commit()
            conn.close()
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-04"])
        rc = _run_gate(tmp_path, root, identity, bars)
        assert rc == 0
        assert _lines(capsys)[0] == "GATE_NOT_APPLICABLE reason=no_open_obligations"

    def test_not_applicable_between_cohorts(self, tmp_path, capsys) -> None:
        root = _settled_world(tmp_path)
        _make_spine(
            root,
            enrolled=[
                ("2026-09-03", "2026-09-16"),
                ("2026-09-10", "2026-09-24"),
            ],
        )
        (root / "bars-evidence.sqlite3").unlink()
        _make_bars(root, ["2026-09-18"])
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-18"])
        rc = _run_gate(tmp_path, root, identity, bars)
        assert rc == 0
        assert _lines(capsys)[0] == "GATE_NOT_APPLICABLE reason=between_cohorts"

    def test_evidence_unavailable_is_loud_no_verdict(
        self, tmp_path, capsys
    ) -> None:
        root = _ready_world(tmp_path)
        (root / "decisions.sqlite3").write_bytes(b"not a database")
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-04"])
        rc = _run_gate(tmp_path, root, identity, bars)
        out = _lines(capsys)
        assert rc == 3
        assert out[0].startswith("GATE_EVIDENCE_UNAVAILABLE")
        assert not any(line.startswith("GATE_READY") for line in out)

    def test_gate_evidence_unavailable_exception_shape(self) -> None:
        exc = GateEvidenceUnavailable("some_code")
        assert exc.code == "some_code"


def _gate_json(tmp_path, root, identity, bars, capsys):
    rc = _run_gate(tmp_path, root, identity, bars, extra=["--json"])
    payload = json.loads(capsys.readouterr().out)
    return rc, payload


def _codes(payload: dict) -> dict:
    return {c["name"]: c.get("code") for c in payload["checks"]}


class TestSettlementWeekGateAdversarialClosing:
    """对抗收口补钉 (R249 Op2): 首轮 17 探针 11 SURVIVOR 的击杀钉。

    provenance: 17 探针隔离 worktree 实跑定谳 (基线 1c5faed3 先绿在先;
    逐探针 worktree 新建销毁 + 仅变异 scripts/v3_settlement_week_gate.py
    单文件 + 精确串替换恰一次预检 + 定向 pytest 退出码判定 + 主仓树状态
    断言 + PYTHONDONTWRITEBYTECODE=1), 6 TEETH + 11 SURVIVOR, 本类逐枚
    清零: 行级等价存活 (同 check 异子码 → 恰一行断言不敏感) 由 --json
    typed code 精确断言清零 (P4/P5/P6/P8a); 无独立触发世界的防御分支由
    孤立世界/consumer 直测清零 (P7/P8b/P9/P11/P13/P14/P3)。探针执行器
    /tmp 不入库 (宪法 #2: scripts/ 与 src/ 零字节)。
    """

    def test_spine_code_via_json(self, tmp_path, capsys) -> None:
        root = _preflight_world(tmp_path)  # 无 spine
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-04"])
        rc, payload = _gate_json(tmp_path, root, identity, bars, capsys)
        assert rc == 1
        assert payload["verdict_line"] == "GATE_NOT_READY checks=closure"
        assert _codes(payload)["closure"] == "closure_spine_unavailable"

    def test_past_due_code_via_json(self, tmp_path, capsys) -> None:
        root = _world_closure(
            tmp_path,
            run_exit="2026-09-30",
            bars=("2026-09-17",),
            champion_positions=[],
            challenger_positions=[],
        )
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-17"])
        rc, payload = _gate_json(tmp_path, root, identity, bars, capsys)
        assert rc == 1
        assert _codes(payload)["closure"] == "closure_past_due_undecided"

    def test_exit_overdue_codes_via_json(self, tmp_path, capsys) -> None:
        root = _world_closure(tmp_path, run_exit="2026-09-04")
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-03", "2026-09-04"])
        rc, payload = _gate_json(tmp_path, root, identity, bars, capsys)
        assert rc == 1
        codes = _codes(payload)
        assert codes["closure"] == "closure_exit_overdue"
        assert codes["exit_preflight"] == "exit_preflight_not_ready"

    def test_identity_code_via_json(self, tmp_path, capsys) -> None:
        root = _ready_world(tmp_path)
        identity = _identity_dir(tmp_path)
        (identity / "identity.json").write_text("{garbage", encoding="utf-8")
        bars = _bar_source(tmp_path, ["2026-09-04"])
        rc, payload = _gate_json(tmp_path, root, identity, bars, capsys)
        assert rc == 1
        assert _codes(payload)["identity"] == "identity_manifest_corrupt"

    def test_wal_code_via_json(self, tmp_path, capsys) -> None:
        root = _ready_world(tmp_path)
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-04"])
        (root / "arms" / "champion" / "capital.sqlite3-wal").write_bytes(
            b"residue"
        )
        rc, payload = _gate_json(tmp_path, root, identity, bars, capsys)
        assert rc == 1
        assert _codes(payload)["quiescence"] == "trial_root_not_quiescent"

    def test_behind_code_via_json(self, tmp_path, capsys) -> None:
        root = _ready_world(tmp_path)
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-03"])
        rc, payload = _gate_json(tmp_path, root, identity, bars, capsys)
        assert rc == 1
        assert _codes(payload)["bar_source"] == "bar_source_behind"

    def test_latest_bar_missing_with_open_lots(self, tmp_path, capsys) -> None:
        root = _ready_world(tmp_path)
        (root / "bars-evidence.sqlite3").unlink()
        _make_bars(root, [])  # schema 在, 零 bar → latest_bar 缺席而 OPEN 在场
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-04"])
        rc, payload = _gate_json(tmp_path, root, identity, bars, capsys)
        assert rc == 1
        assert payload["verdict_line"] == "GATE_NOT_READY checks=closure"
        assert _codes(payload)["closure"] == "closure_latest_bar_missing"

    def test_not_ready_join_is_declaration_order(
        self, tmp_path, capsys
    ) -> None:
        # 多红世界: past_due (closure 红) + bar behind (bar_source 红) —
        # 声明序 [closure, bar_source]; sorted 序会翻转两名字。
        # spine 缺席世界不可作多红载体 (closure spine_unavailable 时
        # payload 无 latest_bar, bar_source 无比较目标恒 ok — attempt 1
        # 的世界构造缺陷, 如实入册)。
        root = _world_closure(
            tmp_path,
            run_exit="2026-09-30",
            bars=("2026-09-17",),
            champion_positions=[],
            challenger_positions=[],
        )
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-03"])
        rc = _run_gate(tmp_path, root, identity, bars)
        assert rc == 1
        assert _lines(capsys)[0] == "GATE_NOT_READY checks=closure,bar_source"

    def test_not_seeded_empty_root_compound_red(
        self, tmp_path, capsys
    ) -> None:
        root = tmp_path / "trial-root"
        root.mkdir()
        identity = _identity_dir(tmp_path)
        rc = _run_gate(tmp_path, root, identity, tmp_path / "no-bar-dir")
        assert rc == 1
        # 无 OPEN 世界 preflight skip→ok (诚实缺位不是红) → 双红非三红
        assert _lines(capsys)[0] == "GATE_NOT_READY checks=evidence,closure"
        # evidence 子码精确断言 (P3 归绿探针的击杀面)
        rc, payload = _gate_json(tmp_path, root, identity, tmp_path / "no-bar-dir", capsys)
        assert _codes(payload)["evidence"] == "trial_not_seeded"

    def test_bar_stem_shape_guard_ignores_junk_dates(
        self, tmp_path, capsys
    ) -> None:
        # daily_9.csv 纯数字短串: {8} 锚拒绝 (忽略 → behind 红); 锚漂移
        # (\d+ 捕获) → max("9","20260903")="9" ≥ target → 假绿 READY。
        # (attempt 1 首选 99999999 恰为合法 8 位、9junk 被 $\d+ 仍拒 —
        # 两版探针构造等价体, 如实入册后以「纯数字≠8位且排序最高」击杀。)
        root = _ready_world(tmp_path)
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-03", "9"])
        rc, payload = _gate_json(tmp_path, root, identity, bars, capsys)
        assert rc == 1
        assert _codes(payload)["bar_source"] == "bar_source_behind"

    def test_preflight_subcodes_direct(self) -> None:
        # consumer 直测 (R247 Op2 同构): status/symmetry/obligations 三
        # 子码各自独立可达, 不经夹具世界 (world 中 findings 形态使
        # status 先行, symmetry/obligations 分支不可达)。
        open_arm = {"champion": [{"lot": 1}]}
        assert (
            _preflight_check(
                {
                    "status": "fail",
                    "paired_symmetry": {"status": "ok"},
                    "arms": {"champion": {"open_obligations": 1}},
                },
                open_arm,
            )["code"]
            == "exit_preflight_not_ready"
        )
        assert (
            _preflight_check(
                {
                    "status": "ready",
                    "paired_symmetry": {"status": "asymmetric"},
                    "arms": {"champion": {"open_obligations": 1}},
                },
                open_arm,
            )["code"]
            == "exit_preflight_asymmetric"
        )
        assert (
            _preflight_check(
                {
                    "status": "ready",
                    "paired_symmetry": {"status": "ok"},
                    "arms": {"champion": {"open_obligations": 0}},
                },
                open_arm,
            )["code"]
            == "exit_preflight_no_obligations"
        )
        # 无 OPEN 世界 → skip→ok (既有形态守卫)
        assert _preflight_check({}, {})["status"] == "ok"

    def test_root_mutation_guard_wiring(self, tmp_path, monkeypatch, capsys) -> None:
        # 零写自证 wiring 直测: digest 前后不等 → GATE_ROOT_MUTATED rc=4
        # (纯读路径无致写面, 注入 digest 序列是唯一可达形态 — R244
        # vacuous-pass 限界的针对性闭合)。
        root = _ready_world(tmp_path)
        identity = _identity_dir(tmp_path)
        bars = _bar_source(tmp_path, ["2026-09-04"])
        sequence = iter(["A", "A", "A", "B"])
        monkeypatch.setattr(
            gate_mod, "_tree_digest", lambda _p: next(sequence)
        )
        rc = _run_gate(tmp_path, root, identity, bars)
        assert rc == 4
        assert _lines(capsys)[0] == "GATE_ROOT_MUTATED"
