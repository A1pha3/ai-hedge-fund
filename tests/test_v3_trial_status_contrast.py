"""v3_trial_status 对比摘要契约 (R312 C5) — 纯函数夹具, 零生产数据。

被验契约:
- 决策经济签名只含 counterfactual line 四字段 (security/quantity/limit/两目标日),
  非经济差异 (id/时间/溯源) 不构成「产生对比」;
- NAV 序列签名 = (as_of, nav_cents) 逐行 sha256;
- 两臂 NAV 序列相同 **且** 全部配对会话决策签名相同 → ``degenerate=True``;
- 任一臂缺失 / 无配对会话 → ``available=False`` (不冒充读数);
- 统计口径 (Δ / log growth) 不在本工具 — 指向 ``v3_trial_evidence.py``。
"""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import v3_trial_status as status  # noqa: E402


def _run_decision(security: str, qty: int, limit: int, *, extra: dict | None = None) -> dict:
    decision = {
        "artifact_kind": "shadow_decision",
        "counterfactual_lines": [
            {
                "security_id": security,
                "quantity": qty,
                "limit_price_cents": limit,
                "target_entry_session": "2026-09-08",
                "target_exit_session": "2026-09-22",
            }
        ],
    }
    decision.update(extra or {})
    return decision


def _arm(digest: str | None) -> dict:
    """镜像生产 `_section_ok` 的真实形状: 只有 status, 没有 ok 键。

    C5 的夹具曾自造 `ok: True`, 掩盖了「生产臂段无 ok 键 → 对比行恒不渲染」
    的真缺陷 (C6 收口) — 夹具形状必须取自生产者。
    """
    return status._section_ok(nav_observation_count=1, nav_series_sha256=digest)


def _decisions(pairs: list[tuple[str, str]]) -> dict:
    sessions = {}
    for index, (champ_sig, chall_sig) in enumerate(pairs):
        sessions[f"2026-09-0{index + 1}"] = {
            "CHAMPION": {"kind": "run", "signature": champ_sig},
            "CHALLENGER": {"kind": "run", "signature": chall_sig},
        }
    return status._section_ok(session_count=len(sessions), sessions=sessions)


def test_identical_arms_are_degenerate() -> None:
    same = status._line_signature_digest(_run_decision("600162.SH", 300, 550))
    contrast = status._contrast_section(
        {"champion": _arm("abc"), "challenger": _arm("abc")},
        _decisions([(same, same), (same, same)]),
    )
    assert contrast["available"] is True
    assert contrast["nav_series_identical"] is True
    assert contrast["identical_decisions"] == 2
    assert contrast["paired_sessions"] == 2
    assert contrast["degenerate"] is True
    assert "v3_trial_evidence" in contrast["authoritative_readout"]


def test_differing_decision_is_not_degenerate() -> None:
    champ = status._line_signature_digest(_run_decision("600162.SH", 300, 550))
    chall = status._line_signature_digest(_run_decision("600162.SH", 200, 550))
    assert champ != chall
    contrast = status._contrast_section(
        {"champion": _arm("abc"), "challenger": _arm("abc")},
        _decisions([(champ, champ), (champ, chall)]),
    )
    assert contrast["degenerate"] is False
    assert contrast["identical_decisions"] == 1
    assert contrast["paired_sessions"] == 2


def test_non_economic_fields_do_not_break_identity() -> None:
    left = status._line_signature_digest(
        _run_decision("600162.SH", 300, 550, extra={"shadow_decision_id": "a", "created": "t1"})
    )
    right = status._line_signature_digest(
        _run_decision("600162.SH", 300, 550, extra={"shadow_decision_id": "b", "created": "t2"})
    )
    assert left == right


def test_missing_arm_or_no_paired_sessions_is_unavailable_or_not_degenerate() -> None:
    unavailable = status._contrast_section(
        {"champion": _arm("abc"), "challenger": {"status": "missing", "ok": False}},
        _decisions([]),
    )
    assert unavailable["available"] is False

    no_pairs = status._contrast_section(
        {"champion": _arm("abc"), "challenger": _arm("abc")}, _decisions([])
    )
    assert no_pairs["available"] is True
    assert no_pairs["paired_sessions"] == 0
    assert no_pairs["degenerate"] is False


def test_no_trade_reason_signature_distinguishes_arms() -> None:
    left = {"kind": "no_trade", "reason": "NO_SIGNAL", "signature": "reason:NO_SIGNAL"}
    right = {"kind": "no_trade", "reason": "CAPACITY_EXHAUSTED",
             "signature": "reason:CAPACITY_EXHAUSTED"}
    contrast = status._contrast_section(
        {"champion": _arm(None) | {"nav_series_sha256": "abc"}, "challenger": _arm("abc")},
        status._section_ok(sessions={"2026-09-01": {"CHAMPION": left, "CHALLENGER": right}}),
    )
    assert contrast["degenerate"] is False


def test_section_ok_shape_has_status_but_no_ok_key() -> None:
    """生产 `_section_ok` 只有 status 键 —— 夹具不得再自造 ok (C6 防漂)。"""
    section = status._section_ok(nav_series_sha256="abc")
    assert section["status"] == "ok"
    assert "ok" not in section
    contrast = status._contrast_section(
        {"champion": section, "challenger": section}, status._section_ok(sessions={})
    )
    assert contrast["available"] is True
    assert contrast["nav_series_identical"] is True
