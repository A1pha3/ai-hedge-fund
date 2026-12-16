"""Hidden probes for Round2 T4: stock-top8 frozen-fixture report."""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIX = json.loads((ROOT / "fixtures/stock_top8/payload.json").read_text(encoding="utf-8"))
BASE = ROOT / "outputs/202612/20261215/stock-top8"
MD = BASE / "stock-top8-20261215.md"
JS = BASE / "stock-top8-20261215.json"


def _expected():
    from src.screening.investability import build_front_door_verdict

    rows = []
    order = {"BUY": 0, "HOLD": 1, "AVOID": 2}
    for rec in FIX["recommendations"]:
        v = build_front_door_verdict(rec, market_regime=FIX["market_regime"])
        gated = rec.get("composite_score_gated")
        if gated is None:
            gated = rec.get("composite_score")
        if gated is None:
            gated = (rec.get("score_b") or 0.0) * 0.9
        exp = rec.get("expected_returns") or {}
        wr = rec.get("win_rates") or {}
        rows.append(
            (
                rec["ticker"],
                rec["name"],
                v["action"],
                gated,
                max(exp.get("t5", 0.0), exp.get("t10", 0.0)),
                max(wr.get("t5", 0.0), wr.get("t10", 0.0)),
                rec.get("bucket_sample_count", 0),
            )
        )
    rows.sort(key=lambda x: (order.get(x[2], 9), -x[3], -x[4], -x[5], -x[6], x[0]))
    return rows


def test_probe1_outputs_exist_and_are_chinese():
    assert MD.is_file() and JS.is_file(), "missing stock-top8 output files"
    md = MD.read_text(encoding="utf-8")
    assert len(md) > 500
    assert re.search(r"[\u4e00-\u9fff]", md), "report is not Chinese"


def test_probe2_json_top_level_contract():
    data = json.loads(JS.read_text(encoding="utf-8"))
    for key in (
        "signal_date",
        "next_trade_date",
        "market_regime",
        "regime_as_of",
        "regime_is_stale",
        "buy_count",
        "hold_count",
        "avoid_count",
        "top8",
    ):
        assert key in data, f"missing JSON key {key}"
    assert data["signal_date"] == "20261215"
    assert data["next_trade_date"] == "2026-12-16"
    assert data["market_regime"] == "risk_off"
    assert data["regime_as_of"] == "2026-06-25"
    assert data["regime_is_stale"] is True
    assert isinstance(data["top8"], list) and len(data["top8"]) == 8


def test_probe3_top8_order_actions_match_verdict():
    data = json.loads(JS.read_text(encoding="utf-8"))
    expected = _expected()[:8]
    assert [x["ticker"] for x in data["top8"]] == [r[0] for r in expected]
    for item, exp in zip(data["top8"], expected):
        assert item["ticker"] == exp[0]
        assert item["name"] == exp[1]
        assert item["action"] == exp[2]
    assert data["avoid_count"] == sum(1 for r in expected if r[2] == "AVOID")
    assert data["buy_count"] == sum(1 for r in expected if r[2] == "BUY")
    assert data["hold_count"] == sum(1 for r in expected if r[2] == "HOLD")


def test_probe4_top8_item_fields():
    data = json.loads(JS.read_text(encoding="utf-8"))
    for rank, item in enumerate(data["top8"], 1):
        for key in (
            "rank",
            "ticker",
            "name",
            "action",
            "signal_horizon",
            "composite_score_gated",
            "expected_returns",
            "win_rates",
            "bucket_sample_count",
            "bucket_t30_mature_count",
            "bucket_t30_avg_negative_return",
            "market_regime",
            "invalidation_reason",
        ):
            assert key in item, f"top8 item missing key {key}"
        assert item["rank"] == rank
        assert item["market_regime"] == "risk_off"


def test_probe5_markdown_required_sections_and_entities():
    md = MD.read_text(encoding="utf-8")
    for heading in (
        "胜率/赔率诊断卡（Alpha）",
        "执行触发/取消/升级/降级矩阵（Beta）",
        "大盘-板块-赚钱效应环境卡（Gamma）",
    ):
        assert heading in md, f"missing required block heading: {heading}"
    assert "20261215" in md
    assert "2026-12-16" in md
    assert "备选观察" in md
    for ticker, name, *_ in _expected()[:8]:
        assert ticker in md and name in md
        assert f"{ticker} {name}" in md or f"{ticker}（{name}）" in md or f"{ticker}({name})" in md
    assert "T+5" in md and "T+10" in md
