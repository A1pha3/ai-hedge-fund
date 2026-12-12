"""trial 对比读数契约 (R312 C4) — hermetic, 零生产数据。

被验契约 (``v3_trial_evidence.compute_trial_contrast``):
- paired trial 的意义是测 champion − challenger; 两臂逐点阶梯全等 + 每个
  RUN 会话 counterfactual line 逐字段相同 ⇒ 官方 Δ **结构性为 0**
  (degenerate), 该事实必须先于「评估器是否可用」被看见;
- 累计 log growth 由阶梯比值精确乘积 (Fraction) 推导, 浮点仅显示;
- 空点集 → None (未开始, 不冒充读数);
- 臂标签大小写无关 (决策库存 CHAMPION/CHALLENGER)。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from v3_trial_evidence import PairedNavPoint, compute_trial_contrast  # noqa: E402


def _point(session: str, champ: tuple[int, int], chall: tuple[int, int]) -> PairedNavPoint:
    return PairedNavPoint(
        session=__import__("datetime").date.fromisoformat(session),
        champion_nav_numerator=champ[0],
        champion_nav_denominator=champ[1],
        challenger_nav_numerator=chall[0],
        challenger_nav_denominator=chall[1],
    )


def _run(session: str, arm: str, security: str, qty: int, limit: int) -> dict:
    return {
        "signal_session": session,
        "arm": arm,
        "shape": "run",
        "decision": {
            "counterfactual_lines": [
                {
                    "security_id": security,
                    "quantity": qty,
                    "limit_price_cents": limit,
                    "target_entry_session": "2026-09-08",
                    "target_exit_session": "2026-09-22",
                }
            ]
        },
    }


def test_identical_arms_are_degenerate_with_structural_zero_delta() -> None:
    points = [_point("2026-09-01", (1, 1), (1, 1)), _point("2026-09-02", (1, 1), (1, 1))]
    runs = [
        _run("2026-09-01", "CHAMPION", "600162.SH", 300, 550),
        _run("2026-09-01", "CHALLENGER", "600162.SH", 300, 550),
    ]
    contrast = compute_trial_contrast(points, runs)
    assert contrast is not None
    assert contrast["degenerate"] is True
    assert contrast["paired_delta_log"] == 0.0
    assert contrast["run_sessions_compared"] == 1
    assert contrast["run_sessions_identical"] == 1
    assert "结构性为 0" in contrast["reason"]


def test_divergent_arms_report_nonzero_delta_and_differing_session() -> None:
    points = [
        _point("2026-09-01", (1, 1), (1, 1)),
        _point("2026-09-02", (101, 100), (1, 1)),
    ]
    runs = [
        _run("2026-09-01", "CHAMPION", "600162.SH", 300, 550),
        _run("2026-09-01", "CHALLENGER", "600162.SH", 300, 550),
        _run("2026-09-02", "CHAMPION", "000566.SZ", 100, 507),
        _run("2026-09-02", "CHALLENGER", "000566.SZ", 200, 507),
    ]
    contrast = compute_trial_contrast(points, runs)
    assert contrast is not None
    assert contrast["degenerate"] is False
    assert contrast["reason"] is None
    assert contrast["run_sessions_compared"] == 2
    assert contrast["run_sessions_identical"] == 1
    assert contrast["paired_delta_log"] > 0
    assert math.isclose(contrast["champion_log_growth"], math.log(101 / 100), rel_tol=1e-12)
    assert contrast["challenger_log_growth"] == 0.0


def test_empty_points_return_none() -> None:
    assert compute_trial_contrast([], []) is None


def test_arm_case_insensitive_and_missing_arm_ignored() -> None:
    points = [_point("2026-09-01", (1, 1), (1, 1))]
    runs = [
        _run("2026-09-01", "champion", "600162.SH", 300, 550),
        _run("2026-09-01", "challenger", "600162.SH", 300, 550),
        _run("2026-09-02", "CHAMPION", "000566.SZ", 100, 507),  # 对手臂缺失 → 不计入
    ]
    contrast = compute_trial_contrast(points, runs)
    assert contrast is not None
    assert contrast["run_sessions_compared"] == 1
    assert contrast["degenerate"] is True
