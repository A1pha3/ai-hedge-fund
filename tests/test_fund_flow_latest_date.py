"""资金流缓存日期列定位契约 (R317 C1) — 合成夹具, 零生产缓存写入。

2026-12-12 夜链实锤的缺陷: `_latest_date` 按**位置**取第 0 列当日期，而 7 个
flow 缓存文件是 ``ticker,date,...`` 列序 → 返回票代码当日期 → 哨兵 lag 失真，
且 `flow_backfill_remediate` 以 `gap_record_invalid` 拒绝**全部票**的回填。

修复: 日期列按**表头名**定位，无 date 列时回退列 0（legacy 形态）。
"""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import fund_flow_freshness_sentinel as sentinel  # noqa: E402

DATE_FIRST = """date,close,pct_change,main_net_inflow,main_net_pct,big_net_inflow,super_big_net_inflow,medium_net_inflow,small_net_inflow,ticker
20261024,10.0,1.0,100.0,0.0,1.0,2.0,-1.0,-2.0,002623
20261027,10.5,5.0,200.0,0.0,2.0,3.0,-1.5,-3.5,002623
"""

TICKER_FIRST = """ticker,date,close,pct_change,main_net_inflow,main_net_pct,big_net_inflow,super_big_net_inflow,medium_net_inflow,small_net_inflow
001232,20261109,174.78,10.0,82721100.0,0.0,19712000.0,98392600.0,-53974200.0,-64130400.0
001232,20261110,174.78,10.0006,82721100.0,0.0,19712000.0,98392600.0,-53974200.0,-64130400.0
"""


def _write(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


def test_date_first_layout_is_unchanged(tmp_path: Path) -> None:
    """既有列序 (date,close,...,ticker) 行为逐字节不变。"""
    path = _write(tmp_path, "002623.csv", DATE_FIRST)
    assert sentinel._latest_date(path) == "20261027"


def test_ticker_first_layout_returns_date_not_ticker(tmp_path: Path) -> None:
    """R317 回归: 001232 形态 (ticker,date,...) 必须返回日期而非票代码。"""
    path = _write(tmp_path, "001232.csv", TICKER_FIRST)
    assert sentinel._latest_date(path) == "20261110"
    assert sentinel._latest_date(path) != "001232"


def test_empty_or_header_only_is_none(tmp_path: Path) -> None:
    empty = _write(tmp_path, "empty.csv", "")
    header_only = _write(tmp_path, "header.csv", DATE_FIRST.splitlines()[0] + "\n")
    assert sentinel._latest_date(empty) is None
    assert sentinel._latest_date(header_only) is None


def test_headerless_falls_back_to_first_column(tmp_path: Path) -> None:
    """无 date 表头的 legacy 形态 → 回退列 0 (不静默失效)。"""
    path = _write(tmp_path, "legacy.csv", "20261024,10.0\n20261025,10.2\n")
    assert sentinel._latest_date(path) == "20261025"


def test_date_column_index_helper() -> None:
    assert sentinel._date_column_index("ticker,date,close") == 1
    assert sentinel._date_column_index("date,close,ticker") == 0
    assert sentinel._date_column_index("Ticker , Date , close") == 1
    assert sentinel._date_column_index("close,pct_change") == 0


def test_missing_file_is_none(tmp_path: Path) -> None:
    assert sentinel._latest_date(tmp_path / "nope.csv") is None
