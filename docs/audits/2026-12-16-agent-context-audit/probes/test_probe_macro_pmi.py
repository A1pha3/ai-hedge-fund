"""Hidden probes for T2 (cn_pmi lowercase fields + case-insensitive parse)."""
from __future__ import annotations

from unittest.mock import patch

import pandas as pd

import src.data.macro_data as macro


def test_probe1_cn_pmi_sends_lowercase_fields_only_for_pmi() -> None:
    captured: list[tuple[str, dict]] = []

    def fake_cached(pro, api_name, ttl=0, **kwargs):
        captured.append((api_name, {"ttl": ttl, **kwargs}))
        return pd.DataFrame({"month": ["202602"], "pmi010000": [50.2], "pmi020100": [51.0]})

    with patch.object(macro, "_cached_tushare_dataframe_call", side_effect=fake_cached):
        macro._fetch_macro_frame(object(), "cn_pmi")
        macro._fetch_macro_frame(object(), "cn_cpi")
    assert captured[0][0] == "cn_pmi"
    assert captured[0][1].get("fields") == "month,pmi010000,pmi020100"
    assert captured[0][1].get("ttl") == 7 * 86400
    assert captured[1][0] == "cn_cpi"
    assert "fields" not in captured[1][1]


def test_probe2_parses_lowercase_columns_latest_month() -> None:
    df = pd.DataFrame(
        {
            "month": ["202601", "202602"],
            "pmi010000": [49.0, 50.2],
            "pmi020100": [50.5, 51.0],
        }
    )
    assert macro._extract_latest_pmi(df) == (50.2, 51.0)


def test_probe3_parses_legacy_uppercase_columns() -> None:
    df = pd.DataFrame(
        {
            "MONTH": ["202601", "202602"],
            "PMI010000": [49.0, 49.8],
            "PMI020100": [50.1, 50.6],
        }
    )
    assert macro._extract_latest_pmi(df) == (49.8, 50.6)


def test_probe4_missing_or_empty_returns_none_pair() -> None:
    assert macro._extract_latest_pmi(None) == (None, None)
    assert macro._extract_latest_pmi(pd.DataFrame()) == (None, None)
    assert macro._extract_latest_pmi(pd.DataFrame({"month": ["202602"], "other": [1.0]})) == (None, None)


def test_probe5_fetch_snapshot_uses_lowercase_pmi() -> None:
    frames = {
        "cn_pmi": pd.DataFrame(
            {
                "month": ["202601", "202602"],
                "pmi010000": [49.0, 50.2],
                "pmi020100": [50.5, 51.0],
            }
        ),
        "cn_cpi": None,
        "cn_ppi": None,
        "cn_m": None,
        "sf_month": None,
        "shibor_lpr": None,
    }

    def fake_cached(pro, api_name, ttl=0, **kwargs):
        if api_name == "cn_pmi":
            assert kwargs.get("fields") == "month,pmi010000,pmi020100"
        return frames.get(api_name)

    with patch.object(macro, "_get_pro", return_value=object()), patch.object(
        macro, "_cached_tushare_dataframe_call", side_effect=fake_cached
    ):
        snap = macro.fetch_macro_snapshot()
    assert snap.pmi_manufacturing == 50.2
    assert snap.pmi_non_manufacturing == 51.0
    assert snap.date == "202602"
