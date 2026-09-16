"""btst_court_build 管道本体函数级守卫 — R237 Op1 (R234/R236 frontier 候选⑤收窄).

零钉面四面 (基线先绿纪律: 全部断言对 2026-09-16 现实现 scratch 实证后落钉):
- G1 指纹写入面: _git_sha / _file_sha256 语义 + review_btst_prior_court.
  current_setup_sha 的「与 _file_sha256 同口径」docstring 契约执行面 (双源同步
  钉, R236 G4 生产镜像钉同族 — 公式指纹喂 overwrite 门, 漂移即门失明);
- G2 load_panel 剥析语义: trade_date 保 str / price 列 coerce→NaN / dropna 只看
  close+open (坏 pct_chg 行保留 NaN, 不与缺失剔除混淆) / 跨文件 (ts_code,
  trade_date) 排序 / 空面板 SystemExit 指路 fetch;
- G3 load_sw_industry PIT 归一化: l1_code 拆点映射 / in-out 连字符剥离与缺失→""
  / symbol 拆点 / unknown_ratio>0.2 SystemExit (恰 20% 放行, 25%/40% 拒) /
  空表容忍;
- G4 等价披露面: _normalize_object_nulls 只归一 object 列 None→NaN +
  manifest 等价/多键披露字段整体 golden (R234 M11 教训: 披露字段随实现漂移
  全盲, 整体相等钉死单一事实源)。

纯 tests 零 src 改动 (宪法 #2)。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import btst_court_build as bcb  # noqa: E402
from btst_court_build import (  # noqa: E402
    _file_sha256,
    _git_sha,
    _manifest_equivalence_fields,
    _manifest_multi_equivalence_fields,
    _normalize_object_nulls,
    load_panel,
    load_sw_industry,
)
from review_btst_prior_court import SETUP_REL_PATH, current_setup_sha  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_daily(base: Path, name: str, rows: list[dict]) -> None:
    (base / "daily").mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        rows,
        columns=[
            "ts_code",
            "trade_date",
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "pct_chg",
            "vol",
            "amount",
        ],
    ).to_csv(base / "daily" / name, index=False)


# ---------- G1: 指纹写入面 ----------


def test_file_sha256_known_bytes_and_sensitivity(tmp_path: Path):
    p = tmp_path / "known.bin"
    p.write_bytes(b"hello autodev r237")
    assert _file_sha256(str(p)) == hashlib.sha256(b"hello autodev r237").hexdigest()
    q = tmp_path / "other.bin"
    q.write_bytes(b"other bytes")
    assert _file_sha256(str(p)) != _file_sha256(str(q))


def test_git_sha_returns_current_head():
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert _git_sha() == head
    assert len(_git_sha()) == 40


def test_git_sha_degrades_to_unknown_on_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(
        bcb.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no git"))
    )
    assert _git_sha() == "unknown"


def test_setup_sha_dual_source_sync_with_file_sha256():
    """review_btst_prior_court.current_setup_sha docstring 契约: 与
    btst_court_build._file_sha256 同口径 — 同一文件必须同摘要 (双源同步钉)。"""
    setup_abs = REPO_ROOT / SETUP_REL_PATH
    via_build = _file_sha256(str(setup_abs))
    via_review = current_setup_sha()
    assert via_build == via_review
    assert via_build == hashlib.sha256(setup_abs.read_bytes()).hexdigest()


# ---------- G2: load_panel 剥析语义 ----------


def test_load_panel_coerces_prices_and_drops_only_missing_close_or_open(tmp_path: Path):
    _write_daily(
        tmp_path,
        "daily_20260105.csv",
        [
            {  # 坏 pct_chg 字符串 → coerce NaN 但行保留 (dropna 只看 close+open)
                "ts_code": "600000.SH",
                "trade_date": "20260105",
                "open": 10.0,
                "high": 11.0,
                "low": 9.0,
                "close": 10.5,
                "pre_close": 10.0,
                "pct_chg": "x",
                "vol": 100,
                "amount": 1e3,
            },
            {  # open 不可解析 → NaN → 行剔除
                "ts_code": "000001.SZ",
                "trade_date": "20260105",
                "open": "bad",
                "high": 11.0,
                "low": 9.0,
                "close": 10.1,
                "pre_close": 10.0,
                "pct_chg": 2.0,
                "vol": 200,
                "amount": 2e3,
            },
            {  # close 缺失 → 行剔除 (open 在场也剔除)
                "ts_code": "600000.SH",
                "trade_date": "20260106",
                "open": None,
                "high": 11.0,
                "low": 9.0,
                "close": 10.2,
                "pre_close": 10.0,
                "pct_chg": 1.0,
                "vol": 300,
                "amount": 3e3,
            },
            {  # close 缺失 (空单元) → 行剔除
                "ts_code": "000001.SZ",
                "trade_date": "20260106",
                "open": 9.9,
                "high": 10.4,
                "low": 9.8,
                "close": None,
                "pre_close": 10.1,
                "pct_chg": 2.0,
                "vol": 150,
                "amount": 9e2,
            },
            {  # 全场有效 → 保留
                "ts_code": "000001.SZ",
                "trade_date": "20260107",
                "open": 9.8,
                "high": 10.5,
                "low": 9.7,
                "close": 10.4,
                "pre_close": 10.3,
                "pct_chg": 1.0,
                "vol": 180,
                "amount": 8e2,
            },
        ],
    )
    panel = load_panel(tmp_path)
    kept = list(zip(panel["ts_code"], panel["trade_date"]))
    assert kept == [("000001.SZ", "20260107"), ("600000.SH", "20260105")]
    bad_pct = panel[panel["trade_date"] == "20260105"].iloc[0]
    assert pd.isna(bad_pct["pct_chg"])
    assert bad_pct["close"] == 10.5


def test_load_panel_sorts_by_ticker_and_date_across_files(tmp_path: Path):
    _write_daily(
        tmp_path,
        "daily_20260106.csv",
        [
            {
                "ts_code": "600000.SH",
                "trade_date": "20260106",
                "open": 10.0,
                "high": 11.0,
                "low": 9.0,
                "close": 10.5,
                "pre_close": 10.0,
                "pct_chg": 5.0,
                "vol": 100,
                "amount": 1e3,
            }
        ],
    )
    _write_daily(
        tmp_path,
        "daily_20260105.csv",
        [
            {
                "ts_code": "000001.SZ",
                "trade_date": "20260106",
                "open": 9.9,
                "high": 10.4,
                "low": 9.8,
                "close": 10.3,
                "pre_close": 10.1,
                "pct_chg": 2.0,
                "vol": 150,
                "amount": 9e2,
            },
            {
                "ts_code": "600000.SH",
                "trade_date": "20260105",
                "open": 10.1,
                "high": 11.1,
                "low": 9.1,
                "close": 10.6,
                "pre_close": 10.0,
                "pct_chg": 6.0,
                "vol": 110,
                "amount": 1.1e3,
            },
        ],
    )
    panel = load_panel(tmp_path)
    assert list(zip(panel["ts_code"], panel["trade_date"])) == [
        ("000001.SZ", "20260106"),
        ("600000.SH", "20260105"),
        ("600000.SH", "20260106"),
    ]
    assert list(panel.index) == [0, 1, 2]


def test_load_panel_keeps_trade_date_as_str(tmp_path: Path):
    _write_daily(
        tmp_path,
        "daily_20260105.csv",
        [
            {
                "ts_code": "600000.SH",
                "trade_date": "20260105",
                "open": 10.0,
                "high": 11.0,
                "low": 9.0,
                "close": 10.5,
                "pre_close": 10.0,
                "pct_chg": 5.0,
                "vol": 100,
                "amount": 1e3,
            }
        ],
    )
    panel = load_panel(tmp_path)
    assert all(isinstance(v, str) for v in panel["trade_date"])
    assert panel["trade_date"].iloc[0] == "20260105"


def test_load_panel_empty_raises_systemexit_pointing_to_fetch(tmp_path: Path):
    with pytest.raises(SystemExit) as excinfo:
        load_panel(tmp_path / "nonexistent")
    assert "panel empty" in str(excinfo.value)
    assert "btst_court_fetch" in str(excinfo.value)


# ---------- G3: load_sw_industry PIT 归一化 ----------


def _sw_rows(*rows: dict) -> list[dict]:
    base = {"name": "x", "in_date": "", "out_date": ""}
    return [{**base, **r} for r in rows]


def _real_l1_code() -> str:
    codes = json.loads(
        (REPO_ROOT / "data/industry_index_cache/_industry_codes.json").read_text(encoding="utf-8")
    )
    return "801010.SI" if "801010.SI" in codes else next(iter(codes))


def test_sw_industry_maps_codes_and_normalizes_dates(tmp_path: Path):
    k1 = _real_l1_code()
    pd.DataFrame(
        _sw_rows(
            {"ts_code": "600000.SH", "l1_code": k1, "in_date": "2020-01-05", "out_date": None},
            {"ts_code": "000001.SZ", "l1_code": k1, "in_date": "2019-06-01", "out_date": "2024-05-06"},
            {"ts_code": "600519.SH", "l1_code": k1, "in_date": None, "out_date": None},
        ),
        columns=["ts_code", "name", "l1_code", "in_date", "out_date"],
    ).to_csv(tmp_path / "sw_members.csv", index=False)
    sw = load_sw_industry(tmp_path)
    assert list(sw.columns) == ["symbol", "l1_name", "in", "out"]
    assert sw["symbol"].tolist() == ["600000", "000001", "600519"]
    assert sw["in"].tolist() == ["20200105", "20190601", ""]
    assert sw["out"].tolist() == ["", "20240506", ""]
    # 同一 l1_code 映射确定且非空 (codes map 真值, 非 801010 时取 map 首键映射)
    names = set(sw["l1_name"])
    assert len(names) == 1
    assert "" not in names


def test_sw_industry_unknown_ratio_boundary(tmp_path: Path):
    k1 = _real_l1_code()
    # 恰 20% (1/5) 放行, 未知成员 l1_name 落 ""
    pd.DataFrame(
        _sw_rows(
            {"ts_code": "600000.SH", "l1_code": k1},
            {"ts_code": "000001.SZ", "l1_code": k1},
            {"ts_code": "600519.SH", "l1_code": k1},
            {"ts_code": "601318.SH", "l1_code": k1},
            {"ts_code": "600036.SH", "l1_code": "999999.SI"},
        ),
        columns=["ts_code", "name", "l1_code", "in_date", "out_date"],
    ).to_csv(tmp_path / "sw_members.csv", index=False)
    sw = load_sw_industry(tmp_path)
    assert sw["l1_name"].tolist()[-1] == ""
    assert all(name != "" for name in sw["l1_name"][:-1])

    # 25% (1/4) 拒绝
    pd.DataFrame(
        _sw_rows(
            {"ts_code": "600000.SH", "l1_code": k1},
            {"ts_code": "000001.SZ", "l1_code": k1},
            {"ts_code": "600519.SH", "l1_code": k1},
            {"ts_code": "601318.SH", "l1_code": "888888.SI"},
        ),
        columns=["ts_code", "name", "l1_code", "in_date", "out_date"],
    ).to_csv(tmp_path / "sw_members.csv", index=False)
    with pytest.raises(SystemExit) as exc25:
        load_sw_industry(tmp_path)
    assert "unknown 25%" in str(exc25.value)

    # 40% (2/5) 拒绝, 精确消息
    pd.DataFrame(
        _sw_rows(
            {"ts_code": "600000.SH", "l1_code": k1},
            {"ts_code": "000001.SZ", "l1_code": k1},
            {"ts_code": "600519.SH", "l1_code": "999999.SI"},
            {"ts_code": "601318.SH", "l1_code": "999999.SI"},
            {"ts_code": "600036.SH", "l1_code": k1},
        ),
        columns=["ts_code", "name", "l1_code", "in_date", "out_date"],
    ).to_csv(tmp_path / "sw_members.csv", index=False)
    with pytest.raises(SystemExit) as exc40:
        load_sw_industry(tmp_path)
    assert "SW 成员 l1_code 与 _industry_codes.json 对不上" in str(exc40.value)
    assert "unknown 40%" in str(exc40.value)


def test_sw_industry_empty_table_tolerated(tmp_path: Path):
    pd.DataFrame(
        [], columns=["ts_code", "name", "l1_code", "in_date", "out_date"]
    ).to_csv(tmp_path / "sw_members.csv", index=False)
    sw = load_sw_industry(tmp_path)
    assert len(sw) == 0
    assert list(sw.columns) == ["symbol", "l1_name", "in", "out"]


# ---------- G4: 等价披露面 ----------


def test_normalize_object_nulls_converts_none_only_in_object_columns():
    frame = pd.DataFrame({"a": ["x", None, "y"], "b": [1.0, 2.0, 3.0]}, dtype=object)
    frame["b"] = frame["b"].astype(float)
    # 前置: 输入 object 列确含 None 身份 (防下断言空洞化)
    assert any(v is None for v in frame["a"].tolist())
    out = _normalize_object_nulls(frame.copy())
    assert pd.isna(out["a"]).tolist() == [False, True, False]
    # M14 教训 (R237 Op2 SURVIVOR): pd.isna(None) 恒真, 仅 isna 断言对「归一化
    # 摘除」变异全绿 — None 必须被真正替换为 NaN, None 身份不得残留。
    assert all(v is not None for v in out["a"].tolist())
    assert out["b"].tolist() == [1.0, 2.0, 3.0]
    assert out["b"].dtype == frame["b"].dtype
    all_none = _normalize_object_nulls(pd.DataFrame({"c": [None, None]}, dtype=object))
    assert pd.isna(all_none["c"]).tolist() == [True, True]
    assert all(v is not None for v in all_none["c"].tolist())


def test_manifest_equivalence_fields_structural_golden():
    verdict = bcb.EquivalenceVerdict(
        ok=True,
        reason=None,
        overlap_events=7,
        overlap_window={"start": "20260105", "end": "20260110"},
    )
    single = _manifest_equivalence_fields("sha256:prior-fp", verdict)
    assert single == {
        "formula_change_equivalence_verified": True,
        "prior_formula_fingerprint": "sha256:prior-fp",
        "equivalence_proof": {
            "key_columns": ["ts_code", "signal_date"],
            "overlap_events": 7,
            "overlap_window": {"start": "20260105", "end": "20260110"},
        },
    }
    multi = _manifest_multi_equivalence_fields({"btst": "sha256:a", "exit": "sha256:b"}, verdict)
    assert multi == {
        "formula_change_equivalence_verified": True,
        "prior_formula_fingerprint": {"btst": "sha256:a", "exit": "sha256:b"},
        "equivalence_proof": {
            "key_columns": ["ts_code", "signal_date"],
            "overlap_events": 7,
            "overlap_window": {"start": "20260105", "end": "20260110"},
        },
    }
