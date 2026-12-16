"""Hidden probes for T1 (price_history eligibility filter). Behavior-level only."""
from __future__ import annotations

import ast
from pathlib import Path

from src.screening.models import CandidateStock
from src.screening.scoring_feature_quality import FEATURE_POLICY_TABLE
import src.screening.strategy_scorer as ss


def _cand(ticker: str) -> CandidateStock:
    return CandidateStock(
        ticker=ticker,
        name=f"票{ticker}",
        industry_sw="测试",
        market_cap=100.0,
        avg_volume_20d=100_000.0,
    )


def _write_csv(path: Path, n_rows: int) -> None:
    rows = "".join(f"2026-01-{i % 28 + 1:02d},1,1,1,1,1\n" for i in range(n_rows))
    path.write_text("date,open,close,high,low,volume\n" + rows, encoding="utf-8")


def test_probe1_drops_missing_and_short_keeps_sufficient(tmp_path: Path) -> None:
    min_rows = FEATURE_POLICY_TABLE["price_history"].min_usable_rows
    assert min_rows > 5
    cache = tmp_path / "price_cache"
    cache.mkdir()
    _write_csv(cache / "600001.csv", 5)
    _write_csv(cache / "600002.csv", 120)
    fn = getattr(ss, "_filter_insufficient_history_candidates", None)
    assert callable(fn), "missing _filter_insufficient_history_candidates"
    candidates = [_cand(t) for t in ("600001", "600002", "600003")]
    kept = fn(candidates, price_cache_dir=cache)
    assert [c.ticker for c in kept] == ["600002"]


def test_probe2_all_missing_fails_open(tmp_path: Path) -> None:
    cache = tmp_path / "empty_cache"
    cache.mkdir()
    fn = getattr(ss, "_filter_insufficient_history_candidates", None)
    assert callable(fn)
    candidates = [_cand(t) for t in ("600001", "600002")]
    kept = fn(candidates, price_cache_dir=cache)
    assert [c.ticker for c in kept] == ["600001", "600002"]


def test_probe3_header_only_and_empty_files_count_as_short(tmp_path: Path) -> None:
    cache = tmp_path / "price_cache"
    cache.mkdir()
    (cache / "600004.csv").write_text("date,open,close,high,low,volume\n", encoding="utf-8")
    (cache / "600005.csv").write_text("", encoding="utf-8")
    _write_csv(cache / "600002.csv", 120)
    fn = getattr(ss, "_filter_insufficient_history_candidates", None)
    assert callable(fn)
    kept = fn([_cand(t) for t in ("600004", "600005", "600002")], price_cache_dir=cache)
    assert [c.ticker for c in kept] == ["600002"]


def test_probe4_filter_runs_before_eligible_declaration() -> None:
    source = Path(ss.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    fn_node = next(
        (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_build_provisional_ranking"),
        None,
    )
    assert fn_node is not None
    filter_lines = []
    note_lines = []
    for node in ast.walk(fn_node):
        if not isinstance(node, ast.Call):
            continue
        name = ""
        if isinstance(node.func, ast.Name):
            name = node.func.id
        elif isinstance(node.func, ast.Attribute):
            name = node.func.attr
        if name == "_filter_insufficient_history_candidates":
            filter_lines.append(node.lineno)
        if name == "note_eligible_tickers":
            note_lines.append(node.lineno)
    assert filter_lines, "filter call missing from _build_provisional_ranking"
    assert note_lines, "note_eligible_tickers call missing"
    assert min(filter_lines) < min(note_lines), "filter must run before note_eligible_tickers"
