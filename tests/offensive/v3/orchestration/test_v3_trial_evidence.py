"""v3_trial_evidence 官方 Trial 证据消费面的 fixture 世界测试 (R225 Op1)。

全 hermetic: tmp trial root (governance/decisions/bars-evidence 三库 + 双臂
nav_observations/positions), 零宿主 data/ 读取 (R120b 家族纪律)。冻结统计
只经 ``src...evidence.paired_statistics`` 单一实现, 本工具零公式 fork;
密封 SAP ``block_rule='monthly'`` 与冻结评估器数字块长语法的结构性不相容
(2026-11-26 固定评估日会 invalid_block_rule 砖死) 是本消费面的类型化响亮
披露对象——真实 trial root 必现。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from scripts.v3_trial_evidence import (
    TrialEvidenceError,
    build_paired_points,
    collect_evidence,
    main as evidence_main,
    render_human,
    render_json,
)


TRIAL_ID = "trial-evidence-t1"
PROGRAM = "research.btst.regime"

NAV_COLUMNS = (
    "nav_observation_id, portfolio_id, observation_kind,"
    " supersedes_observation_id, as_of, recorded_at, capital_version,"
    " created_by_event_id, nav_cents, issued_unit_quanta, live_unit_quanta,"
    " unit_price_numerator, unit_price_denominator, log_growth_kind,"
    " log_growth_nav_numerator, log_growth_nav_denominator"
)


def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)


def _make_arm_ledger(root: Path, arm: str, ratios: list[tuple[str, int | None, int | None]],
                     positions: list[tuple[str, str, int]]) -> None:
    """ratios: (as_of, num, den); genesis 行 num/den 为 None。"""
    path = root / "arms" / arm / "capital.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS nav_observations ({NAV_COLUMNS})"
    )
    for index, (as_of, num, den) in enumerate(ratios):
        kind = "NO_PRIOR_OBSERVATION" if num is None else "FINITE"
        conn.execute(
            "INSERT INTO nav_observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                f"nav-{arm}-{index}", f"pf-{TRIAL_ID}", "AS_OBSERVED", None,
                f"{as_of}T07:00:00+00:00", f"{as_of}T07:00:00+00:00", index,
                None, 10000000 + index, 10000000, 10000000, 1, 1, kind,
                num, den,
            ),
        )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS positions (
            position_lineage_id TEXT, economic_lot_id TEXT, security_id TEXT,
            state TEXT, settled_quantity_units INTEGER,
            tradable_quantity_units INTEGER,
            share_receivable_quantity_units INTEGER, cost_basis_cents INTEGER,
            producer_namespace TEXT, research_program_id TEXT,
            economic_lineage_id TEXT, stage_id TEXT,
            opened_by_event_id TEXT, updated_by_event_id TEXT, updated_at TEXT
        )
        """
    )
    for lineage, security, state in positions:
        conn.execute(
            "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (lineage, lineage + "-lot", security, state, 300, 300, 0, 165000,
             "btst", PROGRAM, "eline-t1", "stage-t1", "e1", "e1",
             "2026-09-09T07:00:00+00:00"),
        )
    conn.commit()
    conn.close()


def _make_governance(
    root: Path,
    *,
    block_rule: str = "monthly",
    bootstrap_method: str = "wild",
    seed: int = 42,
    confidence: str = "0.95",
    repetitions: int = 10000,
) -> None:
    path = root / "governance.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE sealed_trials (
            trial_id TEXT, research_program_id TEXT, economic_lineage_id TEXT,
            role TEXT, trial_manifest_hash TEXT, trial_manifest_json TEXT,
            sap_manifest_hash TEXT, sap_manifest_json TEXT,
            attempt_budget_reservation_id TEXT, sealed_at TEXT
        )
        """
    )
    trial_manifest = {
        "trial_id": TRIAL_ID,
        "research_program_id": PROGRAM,
        "minimum_economic_effect": 0.001,
        "fixed_assessment_date": "2026-11-26T04:00:00+00:00",
    }
    sap_manifest = {
        "sap_id": TRIAL_ID,
        "primary_metric": "PORTFOLIO_LOG_GROWTH",
        "execution_mode": "daily_bar_proxy",
        "bootstrap_method": bootstrap_method,
        "repetitions": repetitions,
        "seed": seed,
        "one_sided_confidence_level": confidence,
        "block_rule": block_rule,
    }
    conn.execute(
        "INSERT INTO sealed_trials VALUES (?,?,?,?,?,?,?,?,?,?)",
        (TRIAL_ID, PROGRAM, "eline-t1", "REGIME_TRIAL", "h1",
         json.dumps(trial_manifest), "h2", json.dumps(sap_manifest),
         "res-1", "2026-08-28T03:55:00Z"),
    )
    conn.commit()
    conn.close()


def _make_decisions(root: Path, rows: list[tuple[str, str, dict | str]]) -> None:
    path = root / "decisions.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS trial_arm_decisions (
            trial_id TEXT, signal_session TEXT, decision_cycle_id TEXT,
            arm TEXT, shared_input_hash TEXT, arm_policy_fingerprint TEXT,
            arm_capital_checkpoint_hash TEXT, regime_observation_hash TEXT,
            decision_json TEXT, created_at TEXT, artifact_hash TEXT
        )
        """
    )
    for session, arm, decision in rows:
        payload = decision if isinstance(decision, str) else json.dumps(decision)
        conn.execute(
            "INSERT INTO trial_arm_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (TRIAL_ID, session, f"cyc-{session}", arm, "h", "h", "h", "h",
             payload, "2026-09-01T00:00:00Z", "ah"),
        )
    conn.commit()
    conn.close()


def _run_decision(session: str, security: str, exit_session: str) -> dict:
    return {
        "artifact_kind": "shadow_decision",
        "schema_major": 4,
        "portfolio_id": f"pf-{TRIAL_ID}",
        "signal_session": session,
        "target_entry_session": session,
        "counterfactual_lines": [
            {
                "shadow_line_id": f"shadow-line-{session}",
                "security_id": security,
                "target_quantity_units": 300,
                "target_exit_session": exit_session,
                "limit_price_cents": 550,
            }
        ],
    }


NO_TRADE = {"reason": "NO_SIGNAL", "signal_session": "x"}


def _make_bars(root: Path, sessions: list[str]) -> None:
    path = root / "bars-evidence.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE evidence_records (
            issuer_namespace TEXT, evidence_id TEXT, revision INTEGER,
            evidence_kind TEXT, record_json TEXT, payload_content_hash TEXT,
            ingested_at TEXT, activated_at TEXT, commit_sequence INTEGER,
            supersedes_revision INTEGER, dependency_root TEXT
        )
        """
    )
    for index, session in enumerate(sessions):
        raw = session.replace("-", "")
        conn.execute(
            "INSERT INTO evidence_records VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("btst", f"market:bars:{raw}", 1, "snapshot", "{}", "h",
             f"2026-09-0{index + 1}T07:00:00+00:00", None, index + 1, None,
             None),
        )
    conn.commit()
    conn.close()


_RATIOS_A = [
    ("2026-09-01", None, None),
    ("2026-09-01", 1, 1),
    ("2026-09-02", 9990000, 10000000),
    ("2026-09-03", 9980000, 9990000),
    ("2026-09-04", 9990000, 9980000),
]


def _world(
    tmp_path: Path, *, block_rule: str = "monthly", bootstrap_method: str = "wild"
) -> Path:
    root = tmp_path / "trial-root"
    root.mkdir(parents=True)
    _make_governance(root, block_rule=block_rule, bootstrap_method=bootstrap_method)
    _make_decisions(root, [
        ("2026-09-01", "CHAMPION", NO_TRADE),
        ("2026-09-02", "CHAMPION", NO_TRADE),
        ("2026-09-03", "CHAMPION", _run_decision("2026-09-03", "600162.SH", "2026-09-17")),
        ("2026-09-03", "CHALLENGER", _run_decision("2026-09-03", "600162.SH", "2026-09-17")),
    ])
    _make_arm_ledger(root, "champion", _RATIOS_A,
                     [("lot-open-1", "600162.SH", "OPEN"),
                      ("lot-closed-1", "002815.SZ", "CLOSED")])
    _make_arm_ledger(root, "challenger", _RATIOS_A,
                     [("lot-open-2", "600162.SH", "OPEN")])
    _make_bars(root, ["2026-09-03", "2026-09-04"])
    return root


def test_ladder_skips_no_prior_and_keeps_ratio_points(tmp_path) -> None:
    root = _world(tmp_path)
    points = build_paired_points(root)
    # genesis 无前值行被跳过 (与评估器 _points_for 同语义), 4 个比率点
    assert [p.session.isoformat() for p in points] == [
        "2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04",
    ]
    assert points[0].champion_nav_numerator == 1
    assert points[2].challenger_nav_denominator == 9990000


def test_ladder_arm_misalignment_typed(tmp_path) -> None:
    root = _world(tmp_path)
    # challenger 重写为少一个比率会话 (同根双臂不对齐)
    ledger = root / "arms" / "challenger" / "capital.sqlite3"
    ledger.unlink()
    _make_arm_ledger(root, "challenger", _RATIOS_A[:-1], [])
    with pytest.raises(TrialEvidenceError) as excinfo:
        build_paired_points(root)
    assert excinfo.value.code == "session_alignment"


def test_unsupported_observation_kind_typed(tmp_path) -> None:
    root = _world(tmp_path)
    conn = sqlite3.connect(root / "arms" / "champion" / "capital.sqlite3")
    conn.execute(
        "UPDATE nav_observations SET observation_kind='RESTATED_FINAL'"
        " WHERE as_of LIKE '2026-09-04%'"
    )
    conn.commit()
    conn.close()
    with pytest.raises(TrialEvidenceError) as excinfo:
        build_paired_points(root)
    assert excinfo.value.code == "unsupported_observation_kind"


def test_frozen_evaluation_blocked_on_sealed_monthly_block_rule(tmp_path) -> None:
    """密封 SAP block_rule='monthly' (真实 trial 的 owner 批准值) 与冻结
    评估器数字块长语法结构性不相容 —— 消费面必须类型化响亮披露。"""
    root = _world(tmp_path, block_rule="monthly")
    payload = collect_evidence(root, TRIAL_ID)
    frozen = payload["frozen_evaluation"]
    assert frozen["status"] == "blocked"
    assert frozen["code"] == "invalid_block_rule"
    assert frozen["sap_block_rule"] == "monthly"


def test_component_bounds_ok_when_numeric_block_rule(tmp_path) -> None:
    root = _world(tmp_path, block_rule="2", bootstrap_method="stationary")
    payload = collect_evidence(root, TRIAL_ID)
    frozen = payload["frozen_evaluation"]
    assert frozen["status"] == "ok"
    assert frozen["n_deltas"] == 4
    # 双臂有理数逐点相同 → 配对 delta 恒 0, 均值 0
    assert frozen["mean_delta"] == 0.0
    assert frozen["bootstrap_lcb"] == 0.0
    assert frozen["hac_lcb"] == 0.0
    assert "official_assembly_not_replicated" in frozen


def test_frozen_evaluation_deterministic(tmp_path) -> None:
    root = _world(tmp_path, block_rule="2")
    first = collect_evidence(root, TRIAL_ID)["frozen_evaluation"]
    second = collect_evidence(root, TRIAL_ID)["frozen_evaluation"]
    assert first == second


def test_coverage_proxy_counts_and_official_predicates_none(tmp_path) -> None:
    root = _world(tmp_path)
    payload = collect_evidence(root, TRIAL_ID)
    coverage = payload["coverage"]
    assert coverage["proxies"]["sessions_with_pairs_any"] == 3
    assert coverage["proxies"]["sessions_with_run_pairs"] == 1
    assert coverage["proxies"]["mature_outcome_proxy_champion"] == 1
    assert coverage["proxies"]["mature_outcome_proxy_challenger"] == 0
    assert coverage["proxies"]["distinct_tickers_champion"] == 2
    # 官方谓词不可推导 (Outcome Finalizer 未接 live trial), 显式 None
    assert coverage["official_mature_outcomes"] is None
    assert coverage["official_decision_days"] is None
    assert coverage["official_effective_sample_size"] is None


def test_pending_exits_disclosure(tmp_path) -> None:
    root = _world(tmp_path)
    payload = collect_evidence(root, TRIAL_ID)
    pending = payload["pending_exits"]
    champion = pending["champion"]
    assert champion["open_positions"] == 1
    assert champion["positions"][0]["security_id"] == "600162.SH"
    assert champion["positions"][0]["target_exit_session"] == "2026-09-17"


def test_freshness_latest_bar_vs_latest_nav(tmp_path) -> None:
    root = _world(tmp_path)
    payload = collect_evidence(root, TRIAL_ID)
    freshness = payload["freshness"]
    assert freshness["latest_bar_session"] == "2026-09-04"
    assert freshness["latest_nav_as_of"] == "2026-09-04"


def test_zero_write_guarantee(tmp_path) -> None:
    root = _world(tmp_path)

    def tree_digest() -> dict[str, str]:
        out: dict[str, str] = {}
        for path in sorted(root.rglob("*")):
            if path.is_file():
                out[str(path.relative_to(root))] = hashlib.sha256(
                    path.read_bytes()
                ).hexdigest()
        return out

    before = tree_digest()
    collect_evidence(root, TRIAL_ID)
    assert tree_digest() == before


def test_missing_databases_is_legal_startup(tmp_path) -> None:
    root = tmp_path / "empty-root"
    root.mkdir()
    payload = collect_evidence(root, TRIAL_ID)
    assert payload["status"] == "not_seeded"
    assert payload["paired_points"] == 0


def test_corrupt_decision_json_typed(tmp_path) -> None:
    root = _world(tmp_path)
    _make_decisions(root, [("2026-09-04", "CHAMPION", "{not-json")])
    with pytest.raises(TrialEvidenceError) as excinfo:
        collect_evidence(root, TRIAL_ID)
    assert excinfo.value.code == "decision_json_corrupt"


def test_unknown_decision_shape_typed(tmp_path) -> None:
    root = _world(tmp_path)
    _make_decisions(root, [("2026-09-04", "CHAMPION", {"weird": "shape"})])
    with pytest.raises(TrialEvidenceError) as excinfo:
        collect_evidence(root, TRIAL_ID)
    assert excinfo.value.code == "decision_shape_unknown"


def test_schema_drift_typed(tmp_path) -> None:
    root = _world(tmp_path)
    conn = sqlite3.connect(root / "arms" / "champion" / "capital.sqlite3")
    conn.execute("ALTER TABLE nav_observations DROP COLUMN log_growth_kind")
    conn.commit()
    conn.close()
    with pytest.raises(TrialEvidenceError) as excinfo:
        collect_evidence(root, TRIAL_ID)
    assert excinfo.value.code == "schema_drift"


def test_json_render_reproducible_and_cli_exit_zero(tmp_path, capsys) -> None:
    root = _world(tmp_path)
    rc = evidence_main([
        "--trial-root", str(root), "--trial-id", TRIAL_ID, "--json",
    ])
    assert rc == 0
    first = capsys.readouterr().out
    rc = evidence_main([
        "--trial-root", str(root), "--trial-id", TRIAL_ID, "--json",
    ])
    assert rc == 0
    second = capsys.readouterr().out
    assert first == second
    payload = json.loads(first)
    assert payload["sap"]["block_rule"] == "monthly"
    assert payload["trial"]["minimum_economic_effect"] == 0.001


def test_corrupt_store_exit_three(tmp_path, capsys) -> None:
    root = _world(tmp_path)
    _make_decisions(root, [("2026-09-04", "CHAMPION", "{not-json")])
    rc = evidence_main([
        "--trial-root", str(root), "--trial-id", TRIAL_ID, "--json",
    ])
    assert rc == 3
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["errors"] == ["decision_json_corrupt"]


def test_frozen_evaluation_blocked_on_unregistered_wild_method(tmp_path) -> None:
    """密封 SAP bootstrap_method='wild' (真实 trial 值) 不在冻结评估器
    预注册方法表 {moving, stationary, circular} —— 第二处终评估砖点,
    消费面同样类型化披露 (块长语法修好后 method 缺陷独立显形)。"""
    root = _world(tmp_path, block_rule="2", bootstrap_method="wild")
    payload = collect_evidence(root, TRIAL_ID)
    frozen = payload["frozen_evaluation"]
    assert frozen["status"] == "blocked"
    assert frozen["code"] == "unregistered_method"


# ---------------------------------------------------------------------------
# R225 Op2 变异钉 (16 探针定谳的 6 个 SURVIVOR: P01/P07/P08/P09/P10/P11)
# ---------------------------------------------------------------------------


def _world_c(
    tmp_path: Path,
    *,
    block_rule: str = "3",
    bootstrap_method: str = "stationary",
    seed: int = 7,
    confidence: str = "0.95",
    repetitions: int = 3000,
) -> Path:
    """12 会话跨月长梯: 非零 delta + seed 可判别 + 跨 9→10 月 (对抗钉)。"""
    root = tmp_path / "trial-root-c"
    root.mkdir(parents=True)
    _make_governance(
        root,
        block_rule=block_rule,
        bootstrap_method=bootstrap_method,
        seed=seed,
        confidence=confidence,
        repetitions=repetitions,
    )
    _make_decisions(root, [
        ("2026-09-17", "CHAMPION", _run_decision("2026-09-17", "600162.SH", "2026-10-05")),
        ("2026-09-18", "CHAMPION", _run_decision("2026-09-18", "600162.SH", "2026-10-06")),
        ("2026-09-17", "CHALLENGER", _run_decision("2026-09-17", "600162.SH", "2026-10-05")),
        ("2026-09-18", "CHALLENGER", _run_decision("2026-09-18", "600162.SH", "2026-10-06")),
    ])
    _champ = [
        (1, 1), (9983805, 10000000), (9996108, 10000000), (10023685, 10000000),
        (10048739, 10000000), (10027874, 10000000), (10019590, 10000000),
        (10002317, 10000000), (10009785, 10000000), (10034655, 10000000),
        (10039112, 10000000), (10045061, 10000000),
    ]
    _chal = [
        (1, 1), (9978706, 10000000), (9959708, 10000000), (9940270, 10000000),
        (9938932, 10000000), (9968687, 10000000), (9954768, 10000000),
        (9978000, 10000000), (10006016, 10000000), (10024907, 10000000),
        (10020101, 10000000), (10011588, 10000000),
    ]
    _days = [
        "2026-09-17", "2026-09-18", "2026-09-21", "2026-09-22", "2026-09-23",
        "2026-09-24", "2026-09-25", "2026-09-28", "2026-09-29", "2026-09-30",
        "2026-10-01", "2026-10-02",
    ]
    _make_arm_ledger(
        root, "champion",
        [(d, n, q) for d, (n, q) in zip(_days, _champ)],
        [("lot-c-open", "600162.SH", "OPEN")],
    )
    _make_arm_ledger(
        root, "challenger",
        [(d, n, q) for d, (n, q) in zip(_days, _chal)],
        [("lot-c-open2", "600162.SH", "OPEN")],
    )
    _make_bars(root, _days)
    return root


def test_frozen_bounds_match_single_implementation_crosscheck(tmp_path) -> None:
    """P07/P08/P09 钉: 非零 delta 世界里 seed/confidence/mean 必须逐值跟随
    SAP 冻结参数走 (工具值 == 直接调用冻结纯函数), 硬编码/漂移当场红。"""
    from src.screening.offensive.v3.evidence.paired_statistics import (
        block_bootstrap_lcb as direct_bootstrap,
        paired_daily_log_growth,
    )

    root = _world_c(tmp_path)
    payload = collect_evidence(root, TRIAL_ID)
    frozen = payload["frozen_evaluation"]
    points = build_paired_points(root)
    deltas = paired_daily_log_growth(points)
    assert any(d != 0.0 for d in deltas), "世界必须非零 delta (否则钉无牙)"
    assert frozen["status"] == "ok"
    assert frozen["mean_delta"] == sum(deltas) / len(deltas)
    assert frozen["n_deltas"] == len(deltas) == 12
    # 钉的判别力前置: 本世界的下界必须真的随 seed 变化 (否则钉是假牙)
    assert direct_bootstrap(
        deltas, method="stationary", block_length=3, repetitions=3000,
        seed=7, confidence=0.95,
    ) != direct_bootstrap(
        deltas, method="stationary", block_length=3, repetitions=3000,
        seed=42, confidence=0.95,
    )
    expected = direct_bootstrap(
        deltas,
        method="stationary",
        block_length=3,
        repetitions=3000,
        seed=7,
        confidence=0.95,
    )
    assert frozen["bootstrap_lcb"] == expected


def test_months_spanned_disclosure_across_month_boundary(tmp_path) -> None:
    """P10 钉: 月跨度披露必须真实计算, 跨 9→10 月世界恒 1 当场红。"""
    root = _world_c(tmp_path)
    payload = collect_evidence(root, TRIAL_ID)
    assert payload["coverage"]["proxies"]["months_spanned_ladder"] == 2


def test_noprior_only_date_excluded_from_ladder(tmp_path) -> None:
    """P01 钉: 只有 NO_PRIOR 行 (无当日 FINITE) 的日期不得入梯 —
    跳过守卫摘除后该日期进 reference 而 lookup 缺失, 未类型化 KeyError。"""
    root = tmp_path / "trial-root-d"
    root.mkdir(parents=True)
    _make_governance(root, block_rule="2", bootstrap_method="stationary")
    _make_decisions(root, [("2026-09-01", "CHAMPION", NO_TRADE)])
    ratios = [
        ("2026-08-31", None, None),
        ("2026-09-01", 1, 1),
        ("2026-09-02", 9990000, 10000000),
        ("2026-09-03", 9980000, 9990000),
        ("2026-09-04", 9990000, 9980000),
    ]
    _make_arm_ledger(root, "champion", ratios, [])
    _make_arm_ledger(root, "challenger", ratios, [])
    points = build_paired_points(root)
    assert [p.session.isoformat() for p in points] == [
        "2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04",
    ]


def test_pending_exit_first_declared_exit_wins(tmp_path) -> None:
    """P11 钉: 多 pair 同票首次声明的评估日确定性胜出 (setdefault 语义),
    漂移为 last-wins 当场红。"""
    root = _world_c(tmp_path)
    payload = collect_evidence(root, TRIAL_ID)
    champion = payload["pending_exits"]["champion"]
    assert champion["positions"][0]["target_exit_session"] == "2026-10-05"


# ---------------------------------------------------------------------------
# TestExitPreflight (R243 Op1): 首次退出结算只读预检面
#
# R226 条款⑤ derive_exit_obligations 的首个真实数据消费面; 退出会话从权威
# 日历经 derive_trading_schedule 单一实现派生 (零 T+10 算术 fork); 决策行
# LineExpectation 建议性交叉核对; 双臂对称核对; bar 就绪披露 (未发布=预期,
# 不判失败); 零写纪律 (immutable 冷读, root 树 digest 前后一致)。
# ---------------------------------------------------------------------------

_PREFLIGHT_CAL = {date(2026, 9, day) for day in range(1, 31)}


def _preflight_run_decision(
    qty: int = 300,
    exit_session: str = "2026-09-13",
    security: str = "600162.SH",
    line_id: str = "shadow-line-pf",
) -> dict:
    return {
        "artifact_kind": "shadow_decision",
        "target_entry_session": "2026-09-03",
        "counterfactual_lines": [
            {
                "shadow_line_id": line_id,
                "security_id": security,
                "target_quantity_units": qty,
                "target_exit_session": exit_session,
                "limit_price_cents": 550,
            }
        ],
    }


def _make_preflight_arm(
    root: Path,
    arm: str,
    *,
    lineage: str,
    lot: str,
    security: str = "600162.SH",
    qty: int = 300,
    opening_event_id: str = "eco-pf-1",
    opening_kind: str = "TRADE_EXECUTED",
    opening_at: str = "2026-09-04T07:00:00+00:00",
    with_event: bool = True,
    state: str = "OPEN",
) -> None:
    path = root / "arms" / arm / "capital.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS nav_observations ({NAV_COLUMNS})"
    )
    conn.execute(
        "INSERT INTO nav_observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            f"nav-{arm}-0", f"pf-{TRIAL_ID}", "AS_OBSERVED", None,
            "2026-09-03T07:00:00+00:00", "2026-09-03T07:00:00+00:00", 0,
            None, 10000000, 10000000, 10000000, 1, 1, "NO_PRIOR_OBSERVATION",
            None, None,
        ),
    )
    conn.execute(
        "INSERT INTO nav_observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            f"nav-{arm}-1", f"pf-{TRIAL_ID}", "AS_OBSERVED", None,
            "2026-09-04T07:00:00+00:00", "2026-09-04T07:00:00+00:00", 1,
            None, 10000000, 10000000, 10000000, 1, 1, "FINITE",
            9999999, 10000000,
        ),
    )
    conn.execute(
        "INSERT INTO nav_observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            f"nav-{arm}-2", f"pf-{TRIAL_ID}", "AS_OBSERVED", None,
            "2026-09-07T07:00:00+00:00", "2026-09-07T07:00:00+00:00", 2,
            None, 10000000, 10000000, 10000000, 1, 1, "FINITE",
            9995000, 10000000,
        ),
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS positions (
            position_lineage_id TEXT, economic_lot_id TEXT, security_id TEXT,
            state TEXT, settled_quantity_units INTEGER,
            tradable_quantity_units INTEGER,
            share_receivable_quantity_units INTEGER, cost_basis_cents INTEGER,
            producer_namespace TEXT, research_program_id TEXT,
            economic_lineage_id TEXT, stage_id TEXT,
            opened_by_event_id TEXT, updated_by_event_id TEXT, updated_at TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (lineage, lot, security, state, qty, qty, 0, 165000,
         "btst", PROGRAM, "eline-t1", "stage-t1", opening_event_id,
         opening_event_id, opening_at),
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS economic_events ("
        "economic_event_id TEXT, event_kind TEXT, effective_at TEXT,"
        " idempotency_key TEXT, stream_version INTEGER, portfolio_id TEXT,"
        " position_lineage_id TEXT, economic_lot_id TEXT,"
        " execution_mode TEXT, source_authority TEXT, recorded_at TEXT,"
        " correction_of_event_id TEXT, payload_json TEXT,"
        " payload_content_hash TEXT, canonical_event_json TEXT)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS economic_event_legs ("
        "leg_id TEXT, economic_event_id TEXT, sequence INTEGER,"
        " asset_kind TEXT, direction TEXT, cash_amount_cents INTEGER,"
        " security_id TEXT, quantity_units INTEGER)"
    )
    if with_event:
        conn.execute(
            "INSERT INTO economic_events (economic_event_id, idempotency_key,"
            " stream_version, event_kind, portfolio_id, position_lineage_id,"
            " economic_lot_id, execution_mode, source_authority, effective_at,"
            " recorded_at, correction_of_event_id, payload_json,"
            " payload_content_hash, canonical_event_json)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                opening_event_id, f"ik-{opening_event_id}", 1, opening_kind,
                f"pf-{TRIAL_ID}", lineage, lot, "daily_bar_proxy",
                "daily-bar-proxy.trial", opening_at, opening_at, None,
                json.dumps({"event_kind": opening_kind, "legs": []}),
                "h", "{}",
            ),
        )
    conn.commit()
    conn.close()


def _preflight_world(
    tmp_path: Path,
    *,
    decisions: list | None = None,
    champion_kwargs: dict | None = None,
    challenger_kwargs: dict | None = None,
    bars: list | None = None,
) -> Path:
    root = tmp_path / "trial-root"
    root.mkdir(parents=True)
    _make_governance(root)
    _make_decisions(
        root,
        decisions
        if decisions is not None
        else [
            ("2026-09-03", "CHAMPION", _preflight_run_decision()),
            ("2026-09-03", "CHALLENGER", _preflight_run_decision()),
        ],
    )
    _make_preflight_arm(
        root, "champion",
        lineage="shadow:shadow-line-pf", lot="lot:shadow-line-pf",
        **(champion_kwargs or {}),
    )
    _make_preflight_arm(
        root, "challenger",
        lineage="shadow:shadow-line-pf", lot="lot:shadow-line-pf",
        **(challenger_kwargs or {}),
    )
    _make_bars(root, bars if bars is not None else ["2026-09-04"])
    return root


class TestExitPreflight:
    """首次退出结算只读预检钉族 (R243 Op1, 对抗收口 R243 Op2)。

    provenance: 10 变异探针隔离 worktree 实跑 10/10 TEETH 零 SURVIVOR
    (基线 33 先绿; R240-R242 探针纪律)。杀伤面: M1 接线摘除→就绪/缺席/
    零写族 11 钉; M2 信号会话派生 <= 错位→派生窗口真话族 7 钉 (typed
    entry_session_mismatch); M3 交叉核对恒 ok→breach 三钉恰正中; M4 对称
    恒 ok→不对称钉恰正中; M5 bar 恒 published→pending 披露两钉; M6 日期
    解析日截断→expectation 漂移 breach 族 6 钉; M7 缺席 skip→raise→legacy
    additive 形状族 13 钉; M8 前缀 LOT:→drift-guard 钉正中 session_driver
    派生 + 交叉核对 lot mismatch 双杀; M9 渲染摘除→CLI 钉恰正中; M10
    守卫摘除→typed 码漂移钉恰正中 (insufficient_forward_sessions ≠ 守卫
    码)。已知限界: 零写钉的杀伤面是未来重构引入写副作用 (如 repository
    构造落 WAL/DDL), 纯读路径单文件串变异无致写形态 (如实入册)。
    """

    def test_ready_world_full_derivation(self, tmp_path) -> None:
        root = _preflight_world(tmp_path)
        payload = collect_evidence(root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL)
        section = payload["exit_preflight"]
        assert section["status"] == "ready"
        assert section["paired_symmetry"]["status"] == "ok"
        champion = section["arms"]["champion"]
        assert champion["status"] == "ok"
        assert champion["cross_check"] == {"status": "ok", "expected_lines": 1}
        assert champion["obligations"] == [
            {
                "security_id": "600162.SH",
                "quantity_units": 300,
                "signal_session": "2026-09-03",
                "entry_settlement_session": "2026-09-04",
                "target_exit_session": "2026-09-13",
                "exit_limit_price_cents": 1,
                "bar_status": "pending",
            }
        ]
        assert section["arms"]["challenger"]["obligations"] == champion["obligations"]

    def test_zero_write_with_calendar_active(self, tmp_path) -> None:
        root = _preflight_world(tmp_path)

        def tree_digest() -> dict[str, str]:
            out: dict[str, str] = {}
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    out[str(path.relative_to(root))] = hashlib.sha256(
                        path.read_bytes()
                    ).hexdigest()
            return out

        before = tree_digest()
        payload = collect_evidence(root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL)
        assert payload["exit_preflight"]["status"] == "ready"
        assert tree_digest() == before

    def test_cross_check_quantity_breach_typed(self, tmp_path) -> None:
        root = _preflight_world(
            tmp_path,
            decisions=[
                ("2026-09-03", "CHAMPION", _preflight_run_decision(qty=999)),
                ("2026-09-03", "CHALLENGER", _preflight_run_decision(qty=999)),
            ],
        )
        section = collect_evidence(root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL)[
            "exit_preflight"
        ]
        assert section["status"] == "findings"
        cross = section["arms"]["champion"]["cross_check"]
        assert cross["status"] == "breach"
        assert cross["code"] == "exit_obligation_identity_breach"
        assert list(cross["details"]["divergences"]) == ["quantity_units"]

    def test_open_lot_without_expectation_disclosed(self, tmp_path) -> None:
        root = _preflight_world(tmp_path, decisions=[])
        section = collect_evidence(root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL)[
            "exit_preflight"
        ]
        cross = section["arms"]["champion"]["cross_check"]
        assert cross["status"] == "breach"
        assert cross["code"] == "exit_obligation_expectation_missing"
        assert section["status"] == "findings"

    def test_opening_event_absent_typed(self, tmp_path) -> None:
        root = _preflight_world(tmp_path, champion_kwargs={"with_event": False})
        section = collect_evidence(root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL)[
            "exit_preflight"
        ]
        arm = section["arms"]["champion"]
        assert arm["status"] == "derivation_error"
        assert arm["code"] == "exit_obligation_opening_event_missing"
        assert section["status"] == "findings"

    def test_opening_event_wrong_kind_typed(self, tmp_path) -> None:
        root = _preflight_world(
            tmp_path, champion_kwargs={"opening_kind": "MARK_TO_MARKET"}
        )
        arm = collect_evidence(root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL)[
            "exit_preflight"
        ]["arms"]["champion"]
        assert arm["status"] == "derivation_error"
        assert arm["code"] == "exit_obligation_opening_event_invalid"

    def test_paired_symmetry_asymmetric_disclosed(self, tmp_path) -> None:
        root = _preflight_world(tmp_path, challenger_kwargs={"qty": 400})
        section = collect_evidence(root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL)[
            "exit_preflight"
        ]
        assert section["status"] == "findings"
        assert section["paired_symmetry"]["status"] == "asymmetric"
        assert section["arms"]["challenger"]["cross_check"]["status"] == "breach"

    def test_calendar_unavailable_additive_legacy_shape(self, tmp_path) -> None:
        root = _preflight_world(tmp_path)
        payload = collect_evidence(root, TRIAL_ID)
        assert payload["exit_preflight"]["status"] == "calendar_unavailable"
        assert payload["pending_exits"]["champion"]["positions"]
        rendered = render_human(payload)
        assert "退出预检" not in rendered

    def test_entry_session_not_in_calendar_typed(self, tmp_path) -> None:
        root = _preflight_world(
            tmp_path,
            champion_kwargs={"opening_at": "2026-10-31T07:00:00+00:00"},
        )
        arm = collect_evidence(root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL)[
            "exit_preflight"
        ]["arms"]["champion"]
        assert arm["status"] == "derivation_error"
        assert arm["code"] == "exit_preflight_entry_session_not_in_calendar"

    def test_bar_status_published_vs_pending(self, tmp_path) -> None:
        root = _preflight_world(tmp_path, bars=["2026-09-13"])
        obligations = collect_evidence(
            root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL
        )["exit_preflight"]["arms"]["champion"]["obligations"]
        assert obligations[0]["bar_status"] == "published"

    def test_prefix_drift_guard_with_session_driver(self, tmp_path) -> None:
        from types import SimpleNamespace

        from src.screening.offensive.v3.orchestration.session_driver import (
            open_line_from_shadow_line,
        )
        from scripts.v3_trial_evidence import _LINEAGE_PREFIX, _LOT_PREFIX

        line = SimpleNamespace(
            shadow_line_id="sl-x",
            security_id="000001.SZ",
            target_quantity_units=1,
            limit_price_cents=100,
            target_exit_session=date(2026, 9, 13),
        )
        derived = open_line_from_shadow_line(line, entry_session=date(2026, 9, 4))
        assert derived.position_lineage_id == _LINEAGE_PREFIX + "sl-x"
        assert derived.economic_lot_id == _LOT_PREFIX + "sl-x"

    def test_cli_human_render_preflight_lines(self, tmp_path, capsys) -> None:
        root = _preflight_world(tmp_path)
        calendar_file = tmp_path / "calendar.json"
        calendar_file.write_text(
            json.dumps(sorted(d.strftime("%Y%m%d") for d in _PREFLIGHT_CAL)),
            encoding="utf-8",
        )
        rc = evidence_main(
            [
                "--trial-root", str(root),
                "--trial-id", TRIAL_ID,
                "--calendar", str(calendar_file),
            ]
        )
        assert rc == 0
        out = capsys.readouterr().out
        assert "退出预检 [champion]: 600162.SH ×300 → 信号 2026-09-03" in out
        assert "退出 2026-09-13 (限价下限 1 分) · bar 待发布(预期)" in out
        assert "退出预检双臂对称: ok" in out


# ---------------------------------------------------------------------------
# TestSettlementReadout (R244 Op1): 结算事后核对面
#
# CLOSED lot 的退出成交事实从臂台账冷读披露: 平仓 TRADE_EXECUTED (非
# opened_by_event_id) 的会话/CASH CREDIT 总价/SECURITY DEBIT 数量; 退出费用
# 以平仓会话作用域 FEE_CHARGED 关联 (台账列级 lot 关联为 null, 多 lot 同
# 会话 typed 歧义); 已实现净额 = proceeds − cost_basis − exit_fees 显式
# proxy (宪法 #2: 诊断非官方 outcome); 顺延披露 (成交会话 vs 决策目标);
# 双臂对称; 零结算 none_yet; 零写纪律。
# ---------------------------------------------------------------------------


def _settle_lot(
    root: Path,
    arm: str,
    lineage: str,
    lot: str,
    *,
    session: str = "2026-09-13",
    proceeds_cents: int = 171000,
    qty: int = 300,
    fee_cents: int = 52,
    cost_basis_cents: int = 165000,
) -> None:
    """把 OPEN lot 平仓: 追加平仓 TRADE_EXECUTED (+可选 FEE_CHARGED) 并置 CLOSED。"""
    path = root / "arms" / arm / "capital.sqlite3"
    conn = sqlite3.connect(path)
    event_id = f"eco-exit-{arm}-{session}"
    conn.execute(
        "INSERT INTO economic_events (economic_event_id, idempotency_key,"
        " stream_version, event_kind, portfolio_id, position_lineage_id,"
        " economic_lot_id, execution_mode, source_authority, effective_at,"
        " recorded_at, correction_of_event_id, payload_json,"
        " payload_content_hash, canonical_event_json)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            event_id, f"ik-{event_id}", 2, "TRADE_EXECUTED", f"pf-{TRIAL_ID}",
            lineage, lot, "daily_bar_proxy", "daily-bar-proxy.trial",
            f"{session}T07:00:00Z", f"{session}T07:00:00Z", None,
            json.dumps({"event_kind": "TRADE_EXECUTED", "legs": []}),
            "h", "{}",
        ),
    )
    conn.execute(
        "INSERT INTO economic_event_legs (leg_id, economic_event_id, sequence,"
        " asset_kind, direction, cash_amount_cents, security_id,"
        " quantity_units) VALUES (?,?,?,?,?,?,?,?)",
        (f"{event_id}:cash", event_id, 0, "CASH", "CREDIT", proceeds_cents,
         None, None),
    )
    conn.execute(
        "INSERT INTO economic_event_legs (leg_id, economic_event_id, sequence,"
        " asset_kind, direction, cash_amount_cents, security_id,"
        " quantity_units) VALUES (?,?,?,?,?,?,?,?)",
        (f"{event_id}:sec", event_id, 1, "SECURITY", "DEBIT", None,
         "600162.SH", qty),
    )
    if fee_cents:
        fee_id = f"eco-fee-{arm}-{session}"
        conn.execute(
            "INSERT INTO economic_events (economic_event_id, idempotency_key,"
            " stream_version, event_kind, portfolio_id, position_lineage_id,"
            " economic_lot_id, execution_mode, source_authority, effective_at,"
            " recorded_at, correction_of_event_id, payload_json,"
            " payload_content_hash, canonical_event_json)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                fee_id, f"ik-{fee_id}", 3, "FEE_CHARGED", f"pf-{TRIAL_ID}",
                None, None, "daily_bar_proxy", "daily-bar-proxy.trial",
                f"{session}T07:00:00Z", f"{session}T07:00:00Z", None,
                json.dumps({"event_kind": "FEE_CHARGED", "legs": []}),
                "h", "{}",
            ),
        )
        conn.execute(
            "INSERT INTO economic_event_legs (leg_id, economic_event_id,"
            " sequence, asset_kind, direction, cash_amount_cents,"
            " security_id, quantity_units) VALUES (?,?,?,?,?,?,?,?)",
            (f"{fee_id}:fee", fee_id, 0, "CASH", "DEBIT", fee_cents, None, None),
        )
    conn.execute(
        "UPDATE positions SET state='CLOSED', settled_quantity_units=0,"
        " cost_basis_cents=? WHERE position_lineage_id=?",
        (cost_basis_cents, lineage),
    )
    conn.commit()
    conn.close()


def _settled_world(
    tmp_path: Path,
    *,
    champion_settle: dict | None = None,
    challenger_settle: dict | None = None,
) -> Path:
    """预检世界 + 双臂平仓 (默认对称: 同会话同价格)。"""
    root = _preflight_world(tmp_path)
    _settle_lot(root, "champion", "shadow:shadow-line-pf", "lot:shadow-line-pf",
                **(champion_settle if champion_settle is not None else {}))
    _settle_lot(root, "challenger", "shadow:shadow-line-pf", "lot:shadow-line-pf",
                **(challenger_settle if challenger_settle is not None else {}))
    return root


class TestSettlementReadout:
    """结算事后核对面钉族 (R244 Op1, 对抗收口 R244 Op2)。

    provenance: 9 变异探针隔离 worktree 实跑 9/9 TEETH 零 SURVIVOR
    (基线 41 先绿; R240-R243 探针纪律)。杀伤面: S1 接线摘除→settlements
    族 7 钉; S2 平仓事件判定摘除→multiple_exit_fills typed 族 7 钉;
    S3 费用关联摘除→读数/渲染 2 钉; S4 歧义检测摘除→ambiguous 钉恰正中;
    S5 顺延恒 None→顺延钉恰正中; S6 对称恒 ok→asymmetric 钉恰正中;
    S7 proceeds 错侧 (CREDIT→DEBIT)→shape typed + 金额族 5 钉; S8 渲染
    摘除→2 钉; S9 none_yet 短路摘除→OPEN 世界钉恰正中。探针构造过程
    如实入册: S5/S7 首版为 `None or X`/`0 or X` 无操作恒等 (等价变异,
    与 R242 M7 同族教训), 补跑真变异 S5/S7 后恰正中。已知限界: zero-write
    钉实现前 vacuous-pass (纯读路径无致写面), 只在实现后承重。
    """

    def test_none_yet_when_all_open(self, tmp_path) -> None:
        root = _preflight_world(tmp_path)
        payload = collect_evidence(root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL)
        assert payload["settlements"]["status"] == "none_yet"
        assert "暂无已平仓" in render_human(payload)

    def test_settled_lot_full_readout_and_symmetry(self, tmp_path) -> None:
        root = _settled_world(tmp_path)
        section = collect_evidence(root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL)[
            "settlements"
        ]
        assert section["status"] == "ok"
        assert section["paired_symmetry"]["status"] == "ok"
        item = section["arms"]["champion"]["settlements"][0]
        assert item == {
            "security_id": "600162.SH",
            "quantity_units": 300,
            "exit_session": "2026-09-13",
            "proceeds_cents": 171000,
            "exit_fees_cents": 52,
            "cost_basis_cents": 165000,
            "realized_net_proxy_cents": 5948,
            "realized_note": "proxy (诊断非官方 outcome)",
            "deferral": None,
        }

    def test_settled_zero_write(self, tmp_path) -> None:
        root = _settled_world(tmp_path)

        def tree_digest() -> dict[str, str]:
            out: dict[str, str] = {}
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    out[str(path.relative_to(root))] = hashlib.sha256(
                        path.read_bytes()
                    ).hexdigest()
            return out

        before = tree_digest()
        collect_evidence(root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL)
        assert tree_digest() == before

    def test_exit_deferral_disclosed(self, tmp_path) -> None:
        root = _settled_world(
            tmp_path, champion_settle={"session": "2026-09-23"}
        )
        item = collect_evidence(root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL)[
            "settlements"
        ]["arms"]["champion"]["settlements"][0]
        assert item["deferral"] == {
            "target_exit_session": "2026-09-13",
            "actual_exit_session": "2026-09-23",
        }

    def test_multi_lot_same_session_fee_ambiguous(self, tmp_path) -> None:
        root = _preflight_world(tmp_path)
        _settle_lot(root, "champion", "shadow:shadow-line-pf",
                    "lot:shadow-line-pf")
        second = _make_preflight_arm
        _make_preflight_arm(
            root, "champion",
            lineage="shadow:shadow-line-pf-2", lot="lot:shadow-line-pf-2",
            opening_event_id="eco-pf-2",
        )
        _settle_lot(root, "champion", "shadow:shadow-line-pf-2",
                    "lot:shadow-line-pf-2")
        arm = collect_evidence(root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL)[
            "settlements"
        ]["arms"]["champion"]
        assert arm["fee_association"]["status"] == "ambiguous"

    def test_closed_without_exit_fill_typed(self, tmp_path) -> None:
        root = _preflight_world(tmp_path)
        conn = sqlite3.connect(root / "arms" / "champion" / "capital.sqlite3")
        conn.execute(
            "UPDATE positions SET state='CLOSED', settled_quantity_units=0"
            " WHERE position_lineage_id='shadow:shadow-line-pf'"
        )
        conn.commit()
        conn.close()
        arm = collect_evidence(root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL)[
            "settlements"
        ]["arms"]["champion"]
        assert arm["status"] == "closed_without_exit_fill"

    def test_settlement_symmetry_asymmetric(self, tmp_path) -> None:
        root = _settled_world(
            tmp_path, challenger_settle={"proceeds_cents": 160000}
        )
        section = collect_evidence(root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL)[
            "settlements"
        ]
        assert section["status"] == "findings"
        assert section["paired_symmetry"]["status"] == "asymmetric"

    def test_proxy_label_in_render(self, tmp_path) -> None:
        root = _settled_world(tmp_path)
        out = render_human(
            collect_evidence(root, TRIAL_ID, calendar_dates=_PREFLIGHT_CAL)
        )
        assert "结算 [champion]: 600162.SH ×300 → 退出 2026-09-13" in out
        assert "已实现净额 proxy 5948 分" in out
        assert "退出预检" in out


# ---------------------------------------------------------------------------
# closure (R245 Op1): 完局判定与结案读数面
#
# 完局谓词 = mechanical: 全部 enrolled 会话 terminal (双臂 decision 行覆盖
# 或 spine 最新 revision NO_RUN) + 双臂零 OPEN lot + 窗口 elapsed (最新
# bar 会话 >= 最晚 assessment 会话)。blocked = 真实分歧 (undecided 会话
# assessment <= 最新 bar, 或 OPEN lot target_exit_session <= 最新 bar)。
# spine 缺库 = typed skip (R37 缺库=合法启动形态); schema 漂移 propagate
# (P2-1: 只吞 store_missing)。零写纪律同零写族既有钉。
# ---------------------------------------------------------------------------

_CLOSURE_ENROLLED = [
    ("2026-09-01", "2026-09-14"),
    ("2026-09-02", "2026-09-15"),
    ("2026-09-03", "2026-09-16"),
    ("2026-09-04", "2026-09-17"),
    ("2026-09-05", "2026-09-18"),
]


def _make_spine(root: Path, enrolled=_CLOSURE_ENROLLED, revisions=(), program=PROGRAM):
    """spine 两表镜像 read_spine 必需列; 缺库形态由不调用本 helper 构造。"""
    path = root / "spine.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE expected_sessions ("
        "research_program_id TEXT, signal_session TEXT,"
        " assessment_date TEXT, enrolled_at TEXT)"
    )
    for session, assessment in enrolled:
        conn.execute(
            "INSERT INTO expected_sessions VALUES (?,?,?,?)",
            (program, session, assessment, "2026-08-28T00:00:00Z"),
        )
    conn.execute(
        "CREATE TABLE session_status_revisions ("
        "signal_session TEXT, revision INTEGER, status TEXT, recorded_at TEXT)"
    )
    for session, revision, status in revisions:
        conn.execute(
            "INSERT INTO session_status_revisions VALUES (?,?,?,?)",
            (session, revision, status, "2026-08-28T00:00:01Z"),
        )
    conn.commit()
    conn.close()


def _world_closure(
    tmp_path: Path,
    *,
    decided=("2026-09-01", "2026-09-02", "2026-09-03"),
    no_run=("2026-09-05",),
    run_exit="2026-09-17",
    drop_challenger_session=None,
    revisions=(),
    enrolled=_CLOSURE_ENROLLED,
    bars=("2026-09-03", "2026-09-04"),
    champion_positions=None,
    challenger_positions=None,
) -> Path:
    """closure 基准世界: 3 decided 双臂 + 1 NO_RUN + 1 undecided; 双臂
    600162.SH OPEN (exit 由 run_exit 驱动)。"""
    root = _world(tmp_path)
    (root / "decisions.sqlite3").unlink()
    rows = []
    for session in decided:
        if session == "2026-09-03":
            shape = _run_decision(session, "600162.SH", run_exit)
        else:
            shape = NO_TRADE
        rows.append((session, "CHAMPION", shape))
        if not (drop_challenger_session == session):
            rows.append((session, "CHALLENGER", shape))
    _make_decisions(root, rows)
    _make_spine(
        root,
        enrolled=enrolled,
        revisions=(
            *((("2026-09-05", 1, "NO_RUN"),) if no_run else ()),
            *revisions,
        ),
    )
    (root / "bars-evidence.sqlite3").unlink()
    _make_bars(root, bars)
    if champion_positions is not None:
        conn = sqlite3.connect(root / "arms" / "champion" / "capital.sqlite3")
        conn.execute("DELETE FROM positions")
        for lineage, security, state in champion_positions:
            conn.execute(
                "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (lineage, lineage + "-lot", security, state, 300, 300, 0, 165000,
                 "btst", PROGRAM, "eline-t1", "stage-t1", "e1", "e1",
                 "2026-09-09T07:00:00+00:00"),
            )
        conn.commit()
        conn.close()
    if challenger_positions is not None:
        conn = sqlite3.connect(root / "arms" / "challenger" / "capital.sqlite3")
        conn.execute("DELETE FROM positions")
        for lineage, security, state in challenger_positions:
            conn.execute(
                "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (lineage, lineage + "-lot", security, state, 300, 300, 0, 165000,
                 "btst", PROGRAM, "eline-t1", "stage-t1", "e1", "e1",
                 "2026-09-09T07:00:00+00:00"),
            )
        conn.commit()
        conn.close()
    return root


class TestClosure:
    """closure 段钉族 (R245 Op1)。

    provenance (R245 Op2 对抗收口, commit 9372c4f7 被审查面): 13 变异探针
    隔离 worktree 实跑定谳 (R240-R244 纪律同构: 逐探针 worktree 逐次新建
    销毁 + 仅变异 scripts/v3_trial_evidence.py 单文件 + 精确串替换恰一次 +
    定向 pytest 退出码判定 + 主仓树状态断言 + PYTHONDONTWRITEBYTECODE=1 +
    跑前清 __pycache__), 基线 55 先绿在先, 13/13 TEETH 零 SURVIVOR:
    M1 接线摘除 (KeyError 族)/M2 谓词恒 complete/M4 blocked-exit_overdue
    判定摘除/M5 window_elapsed 恒 True/M6a past_due <= → < /M7 spine 缺席
    skip→raise/M8 drift propagate→吞掉/M9 OPEN 计数恒 0/M10 program 过滤
    摘除/M11 非 NO_RUN revision 冒充终态/M12 渲染完局节摘除 — 各自恰正中。
    两枚独立钉为对抗收口补钉 (各经一次 pre-commit stop→补钉→re-declare,
    如实消耗 attempt): test_closure_blocked_exit_overdue_same_day —
    attempt 1 静态自检发现 target == latest bar 当日边界无钉可观察 (<
    变异等价存活); test_closure_blocked_undecided_past_due_without_open_lots
    — attempt 2 实跑 M3 (past_due→blocked 分支摘除) SURVIVOR, 分支被
    exit_overdue 通路遮蔽 (原钉世界 OPEN lot 恰同日逾期), 无 OPEN lot
    世界中该分支唯一通路。过程事实如实入册: 探针的等价变异审查不能只看
    字段断言 — status 分支可多通路到达时每条通路需独立世界钉; 静态审查
    抓住 M6b 却漏 M3, 实跑定谳不可被静态审查替代 (R244 S5/S7 同族第三次
    实证)。已知限界: 零写钉实现前 vacuous-pass (纯读路径无致写面)。
    """

    def test_closure_in_progress_baseline(self, tmp_path) -> None:
        root = _world_closure(tmp_path)
        closure = collect_evidence(root, TRIAL_ID)["closure"]
        assert closure["status"] == "in_progress"
        assert closure["window_elapsed"] is False
        assert closure["latest_bar_session"] == "2026-09-04"
        assert closure["last_assessment_session"] == "2026-09-18"
        assert closure["counts"] == {
            "enrolled": 5, "decided": 3, "no_run_terminal": 1, "undecided": 1,
        }
        assert closure["undecided_sessions"] == [{
            "signal_session": "2026-09-04",
            "assessment_date": "2026-09-17",
            "past_due": False,
            "spine_status": None,
        }]
        for arm in ("champion", "challenger"):
            state = closure["arms"][arm]
            assert state["open_positions"] == 1
            lot = state["open_lots"][0]
            assert lot["security_id"] == "600162.SH"
            assert lot["settled_quantity_units"] == 300
            assert lot["target_exit_session"] == "2026-09-17"
            assert lot["exit_overdue"] is False

    def test_closure_complete_all_terminal_window_elapsed(self, tmp_path) -> None:
        root = _world_closure(
            tmp_path,
            decided=("2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04", "2026-09-05"),
            bars=("2026-09-04", "2026-09-18"),
            champion_positions=[("lot-closed-1", "600162.SH", "CLOSED")],
            challenger_positions=[("lot-closed-2", "600162.SH", "CLOSED")],
        )
        closure = collect_evidence(root, TRIAL_ID)["closure"]
        assert closure["status"] == "complete"
        assert closure["window_elapsed"] is True
        assert closure["counts"]["undecided"] == 0
        for arm in ("champion", "challenger"):
            assert closure["arms"][arm]["open_positions"] == 0

    def test_closure_blocked_undecided_past_due(self, tmp_path) -> None:
        root = _world_closure(tmp_path, bars=("2026-09-03", "2026-09-17"))
        closure = collect_evidence(root, TRIAL_ID)["closure"]
        assert closure["status"] == "blocked"
        entry = closure["undecided_sessions"][0]
        assert entry["signal_session"] == "2026-09-04"
        assert entry["past_due"] is True

    def test_closure_blocked_exit_overdue(self, tmp_path) -> None:
        root = _world_closure(tmp_path, run_exit="2026-09-03")
        closure = collect_evidence(root, TRIAL_ID)["closure"]
        assert closure["status"] == "blocked"
        for arm in ("champion", "challenger"):
            assert closure["arms"][arm]["open_lots"][0]["exit_overdue"] is True

    def test_closure_blocked_exit_overdue_same_day(self, tmp_path) -> None:
        """当日边界: 目标退出会话 == 最新 bar 会话 (bar 已发布而 lot 未结算)
        即为逾期分歧 — exit_overdue 判定必须取 <=, 严格 < 会漏同日未平仓。"""
        root = _world_closure(tmp_path, run_exit="2026-09-04")
        closure = collect_evidence(root, TRIAL_ID)["closure"]
        assert closure["status"] == "blocked"
        assert closure["latest_bar_session"] == "2026-09-04"
        for arm in ("champion", "challenger"):
            lot = closure["arms"][arm]["open_lots"][0]
            assert lot["target_exit_session"] == "2026-09-04"
            assert lot["exit_overdue"] is True

    def test_closure_blocked_undecided_past_due_without_open_lots(self, tmp_path) -> None:
        """M3 独立钉: past_due→blocked 分支不得被 exit_overdue 通路遮蔽 —
        双臂零 OPEN lot 世界中, undecided 会话 assessment <= 最新 bar 仍必须
        blocked (decide/finalize 双缺的真实分歧形态)。"""
        root = _world_closure(
            tmp_path,
            bars=("2026-09-03", "2026-09-17"),
            champion_positions=[("lot-closed-1", "600162.SH", "CLOSED")],
            challenger_positions=[("lot-closed-2", "600162.SH", "CLOSED")],
        )
        closure = collect_evidence(root, TRIAL_ID)["closure"]
        assert closure["status"] == "blocked"
        assert closure["undecided_sessions"][0]["past_due"] is True
        assert all(
            state["open_positions"] == 0 for state in closure["arms"].values()
        )

    def test_closure_spine_unavailable_typed_skip(self, tmp_path) -> None:
        root = _world(tmp_path)
        payload = collect_evidence(root, TRIAL_ID)
        assert payload["closure"]["status"] == "spine_unavailable"
        assert "note" in payload["closure"]
        assert payload["settlements"] is not None

    def test_closure_non_finalize_spine_status_stays_undecided(self, tmp_path) -> None:
        root = _world_closure(
            tmp_path, revisions=(("2026-09-04", 1, "NO_SIGNAL"),)
        )
        closure = collect_evidence(root, TRIAL_ID)["closure"]
        assert closure["counts"]["undecided"] == 1
        assert closure["undecided_sessions"][0]["spine_status"] == "NO_SIGNAL"
        assert closure["status"] == "in_progress"

    def test_closure_foreign_program_rows_ignored(self, tmp_path) -> None:
        root = _world_closure(tmp_path)
        conn = sqlite3.connect(root / "spine.sqlite3")
        conn.execute(
            "INSERT INTO expected_sessions VALUES (?,?,?,?)",
            ("research.other", "2026-09-30", "2026-10-20", "2026-08-28T00:00:00Z"),
        )
        conn.commit()
        conn.close()
        closure = collect_evidence(root, TRIAL_ID)["closure"]
        assert closure["counts"]["enrolled"] == 5
        assert closure["research_program_id"] == PROGRAM
        assert all(
            e["signal_session"] != "2026-09-30"
            for e in closure["undecided_sessions"]
        )

    def test_closure_partial_arm_rows_not_decided(self, tmp_path) -> None:
        root = _world_closure(tmp_path, drop_challenger_session="2026-09-03")
        closure = collect_evidence(root, TRIAL_ID)["closure"]
        assert closure["counts"]["decided"] == 2
        sessions = {e["signal_session"] for e in closure["undecided_sessions"]}
        assert "2026-09-03" in sessions

    def test_closure_window_elapsed_requires_last_assessment_bar(self, tmp_path) -> None:
        root = _world_closure(
            tmp_path,
            decided=("2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04", "2026-09-05"),
            bars=("2026-09-04", "2026-09-17"),
            champion_positions=[("lot-closed-1", "600162.SH", "CLOSED")],
            challenger_positions=[("lot-closed-2", "600162.SH", "CLOSED")],
        )
        closure = collect_evidence(root, TRIAL_ID)["closure"]
        assert closure["window_elapsed"] is False
        assert closure["status"] == "in_progress"

    def test_closure_zero_write(self, tmp_path) -> None:
        root = _world_closure(tmp_path)

        def tree_digest() -> dict[str, str]:
            out: dict[str, str] = {}
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    out[str(path.relative_to(root))] = hashlib.sha256(
                        path.read_bytes()
                    ).hexdigest()
            return out

        before = tree_digest()
        collect_evidence(root, TRIAL_ID)
        assert tree_digest() == before

    def test_closure_spine_schema_drift_propagates(self, tmp_path) -> None:
        root = _world_closure(tmp_path)
        path = root / "spine.sqlite3"
        conn = sqlite3.connect(path)
        conn.execute("DROP TABLE session_status_revisions")
        conn.commit()
        conn.close()
        with pytest.raises(TrialEvidenceError) as excinfo:
            collect_evidence(root, TRIAL_ID)
        assert excinfo.value.code == "schema_drift"

    def test_closure_render_human_section(self, tmp_path) -> None:
        root = _world_closure(tmp_path)
        payload = collect_evidence(root, TRIAL_ID)
        out = render_human(payload)
        assert "完局" in out
        assert "in_progress" in out
        out_json = render_json(payload)
        assert '"closure"' in out_json
