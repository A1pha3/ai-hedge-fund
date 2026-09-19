"""finalize-outcomes — Trial outcome 终结化接线 e2e (R260 Op2).

官方布局世界 (真实身份 + genesis 双臂 + 治理封存 + stage 回执 + spine +
证据播种) → decide (live candidates, RUN pair with lines) → advance 驱动
入场与出场成交 → CLI finalize-outcomes 三面:

  dry-run      零写入 (树 digest 恒等), would_register 计数;
  execute      plan-line 幂等注册 (重放 registered_now=0) + 到期发布;
  due 发布     as_of 过出场会话后 published=FILLED, 再跑零重复发布。
"""

from __future__ import annotations

import gc
import hashlib
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
for _dir in (
    Path(__file__).resolve().parents[1] / "governance",
    Path(__file__).resolve().parents[1] / "kernel",
    Path(__file__).resolve().parents[1] / "evidence",
):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from test_official_trial_stack import TRIAL_ID  # noqa: E402
from test_regime_trial_governance import NOW as GOV_NOW  # noqa: E402
from test_trial_session_driver import (  # noqa: E402
    DECIDE_AT,
    LATER_AT,
    SIGNAL_SESSION,
    _DriverWorld,
    _snapshot,
)

UTC = timezone.utc


def _live_candidates(world: _DriverWorld, monkeypatch: pytest.MonkeyPatch):
    """Crib test_trial_session_driver.live_candidates — detect 真实命中。"""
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
    return world


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(root).as_posix().encode("utf-8"))
            digest.update(path.read_bytes())
    return digest.hexdigest()


def _dispose_for_cold_read(world: _DriverWorld) -> None:
    world.stack.spine._engine.dispose()
    world.stack.runner._assembler._governance._engine.dispose()
    gc.collect()


def _bars(sessions, securities) -> dict:
    from test_trial_session_driver import TestAdvanceWindowCoverage

    return TestAdvanceWindowCoverage._bars(sessions, securities)


def _run_cli(world: _DriverWorld, *extra: str, capsys=None):
    from scripts.v3_trial_session import main as cli_main

    rc = cli_main(
        [
            "finalize-outcomes",
            "--identity-dir", str(world.identity_dir),
            "--trial-root", str(world.root),
            "--trial-id", TRIAL_ID,
            "--calendar", str(world.calendar_path),
            *extra,
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    return rc, payload


def _decide_and_drive_filled_world(world: _DriverWorld, monkeypatch):
    """decide (RUN pair with lines) → advance 驱动入场+出场成交。"""
    _live_candidates(world, monkeypatch)
    world.driver.ensure_trial_registration()
    world.driver.decide_session(
        snapshot=_snapshot(), signal_session=SIGNAL_SESSION, now=DECIDE_AT
    )
    keys = world.stack.decision_store.pair_keys(TRIAL_ID)
    champion, _challenger = world.stack.decision_store.pair(keys[0])
    line = champion.decision.counterfactual_lines[0]
    entry_session = champion.decision.target_entry_session
    exit_session = line.target_exit_session
    window = [entry_session + timedelta(days=i) for i in range(40)]
    window = [s for s in window if s <= exit_session]
    world.driver.advance_sessions(
        signal_session=entry_session,
        through_session=exit_session,
        bars_by_session=_bars(window, [line.security_id]),
        now=LATER_AT,
    )
    # 评估 spine 补齐: 测试世界封存期只注册了两个信号会话, 序数 10 的
    # 出场解析需要完整 enrollment 窗口 (生产由 bootstrap enroll-spine 一
    # 次性注册; 冻结语义 → 只注册缺席会话)。
    from src.screening.offensive.v3.evidence.session_spine import (
        SessionEnrollment,
        SessionSpine,
    )

    spine = SessionSpine(
        database_path=str(world.root / "spine.sqlite3"),
        clock=lambda: DECIDE_AT,
    )
    existing = {
        e.signal_session
        for e in spine.enrolled_sessions("research.btst.regime")
    }
    extra = tuple(
        SessionEnrollment(
            research_program_id="research.btst.regime",
            signal_session=SIGNAL_SESSION + timedelta(days=i),
            assessment_date=SIGNAL_SESSION + timedelta(days=i),
        )
        for i in range(16)
        if (SIGNAL_SESSION + timedelta(days=i)) not in existing
    )
    if extra:
        spine.enroll_expected_sessions(extra)
    spine._engine.dispose()
    gc.collect()
    _dispose_for_cold_read(world)
    return entry_session, exit_session


class TestFinalizeOutcomesCli:
    def test_dry_run_execute_publish_and_replay_convergence(
        self, tmp_path, monkeypatch, capsys
    ):
        from src.screening.offensive.v3.orchestration.official_trial_stack import (
            build_arm_outcome_finalizers,
        )

        world = _DriverWorld(tmp_path)
        entry_session, exit_session = _decide_and_drive_filled_world(
            world, monkeypatch
        )
        # runbook 组合 (R260 Op1): execute 前扩展身份 outcome 命名空间
        # (world 夹具身份是 4 命名空间子集) — root/信任窗不变。
        from src.screening.offensive.v3.evidence.governance_identity import (
            extend_governance_identity,
        )

        extend_governance_identity(
            world.identity_dir, namespaces=("outcome",), clock=lambda: DECIDE_AT
        )
        common = ["--calendar", str(world.calendar_path)]
        # dry-run: 零写入 + 双臂各 1 条将注册, 未到期
        before = _tree_digest(world.root)
        rc, payload = _run_cli(
            world, *common, "--now", LATER_AT.isoformat(), capsys=capsys
        )
        assert rc == 0, payload
        assert payload["ok"] is True and payload["mode"] == "dry-run"
        assert payload["arms"]["CHAMPION"]["would_register"] == 1
        assert payload["arms"]["CHALLENGER"]["would_register"] == 1
        assert payload["arms"]["CHAMPION"]["due"] == 0
        assert _tree_digest(world.root) == before
        # execute: 双臂注册, 未到期零发布 (时钟锚信号日)
        rc, payload = _run_cli(
            world, *common, "--execute", "--now", LATER_AT.isoformat(),
            capsys=capsys,
        )
        assert rc == 0, payload
        assert payload["registered_plan_lines"] == 2
        assert payload["published_outcomes"] == []
        # 重放: 注册恰等幂等 (registered_now=0), 仍零发布
        rc, payload = _run_cli(
            world, *common, "--execute", "--now", LATER_AT.isoformat(),
            capsys=capsys,
        )
        assert rc == 0, payload
        assert payload["registered_plan_lines"] == 0
        assert payload["published_outcomes"] == []
        # 到期 (as_of 过出场会话): 双臂 FILLED 发布
        due_at = datetime.combine(
            exit_session + timedelta(days=1), datetime.min.time(), tzinfo=UTC
        )
        rc, payload = _run_cli(
            world, *common, "--execute", "--now", due_at.isoformat(),
            capsys=capsys,
        )
        assert rc == 0, payload
        published = payload["published_outcomes"]
        assert len(published) == 2
        assert all(key.startswith(TRIAL_ID) for key in published)
        # 再跑: 已终结, 零重复发布
        rc, payload = _run_cli(
            world, *common, "--execute", "--now", due_at.isoformat(),
            capsys=capsys,
        )
        assert rc == 0, payload
        assert payload["published_outcomes"] == []
        # 事实面: 每臂 outcome 已发布且 FILLED (键按臂归属逐一核对) —
        # 用扩展后身份重建的栈 (world.stack 持有的是扩展前信任面)。
        from src.screening.offensive.v3.capital.fills import FillAttribution
        from src.screening.offensive.v3.kernel.sizing import SizingConfig
        from src.screening.offensive.v3.orchestration.arm_lifecycle import (
            CURRENT_COST_SCENARIO,
        )
        from src.screening.offensive.v3.orchestration.official_trial_stack import (
            build_official_trial_stack,
        )

        stack = build_official_trial_stack(
            identity_dir=world.identity_dir,
            trial_root=world.root,
            trial_id=TRIAL_ID,
            sizing_config=SizingConfig(
                per_ticker_gross_cap_cents=200_000,
                per_industry_gross_cap_cents=300_000,
                per_day_gross_cap_cents=500_000,
                portfolio_gross_cap_cents=400_000,
                worst_case_fee_ppm=3_000,
            ),
            clock=lambda: due_at,
            market_scenario=CURRENT_COST_SCENARIO,
            trial_attribution=FillAttribution(
                producer_namespace="btst",
                research_program_id="research.btst.regime",
                economic_lineage_id="eline-1",
                stage_id="stage-1",
            ),
            research_program_id="research.btst.regime",
        )
        finalizers = build_arm_outcome_finalizers(
            stack, clock=lambda: due_at
        )
        by_arm_keys = {"CHAMPION": [], "CHALLENGER": []}
        for key in published:
            for arm in by_arm_keys:
                if f":{arm}:" in key:
                    by_arm_keys[arm].append(key)
        for arm, finalizer in finalizers.items():
            assert len(by_arm_keys[arm]) == 1, (arm, published)
            fact = finalizer.outcome_fact(by_arm_keys[arm][0])
            assert fact.classification == "FILLED"
