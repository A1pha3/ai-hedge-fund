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

from scripts.v3_settlement_week_gate import (
    GateEvidenceUnavailable,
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
