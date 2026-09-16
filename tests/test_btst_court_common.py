"""_btst_court_common 共享面守卫钉 (R236 Op1) — 12+ 夜链脚本的日历/形态/常量权威.

钉面 (R235 frontier 候选④收窄落地; 行为冻结类, 基线先绿纪律 — 全部断言经
scratch 对现实现实证):
- G1 load_sessions: 日历权威的 fail-closed 语义与窗口算术 (全库此前仅被
  mock, 函数体零直测);
- G2 load_regime_history: 键归一化 + 坏 JSON fail-loud — 与
  load_manifest_mapping 的 None 静默构成有意不对称 (regime 是构建必需
  输入, manifest 是可选披露), 钉住 ValueError 防 fail-loud 退化为吞异常;
- G3 load_manifest_mapping: R73 单一实现 (freshness 降级披露与 bench typed
  拒绝共用读取) 的形态契约;
- G4 常量: 窗口/成本/预注册 horizon golden 硬编码钉 (R234 M11 教训: 写面
  统一到常量后与常量一起漂移即全盲) + 生产镜像常量与 src 真源的双源同步
  钉 (模块 docstring 契约「与 src 同源; 改生产须同步」的执行面)。

零重复 (R51): regime 指纹三件套已在 test_btst_court_build_core (R73),
forward_open_returns 已在 tests/offensive/test_theme_momentum_common。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import _btst_court_common as common  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.screening.offensive.daily_action import (  # noqa: E402
    _MIN_ENTRY_PRICE as SRC_MIN_ENTRY_PRICE,
    _MIN_TRIGGER_STRENGTH as SRC_MIN_TRIGGER_STRENGTH,
    _REGIME_GATE_BLOCK_REGIMES as SRC_REGIME_GATE_BLOCK_REGIMES,
)


# ---- G1: load_sessions — 日历权威 fail-closed 与窗口算术 ----


@pytest.fixture()
def calendar_path(tmp_path, monkeypatch):
    """写日历 JSON 并把模块权威路径钉到 tmp (生产路径 data/reports/ 不触碰)."""

    def _write(payload) -> Path:
        path = tmp_path / "trade_calendar.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        monkeypatch.setattr(common, "_TRADE_CAL_PATH", path)
        return path

    return _write


def test_load_sessions_missing_calendar_fails_loud(calendar_path):
    path = calendar_path([])  # 先建立路径再移除文件 — 权威路径悬空形态
    path.unlink()
    with pytest.raises(SystemExit, match=r"trade calendar missing.*先跑 --auto"):
        common.load_sessions("20250101", "20251231")


def test_load_sessions_window_inclusive_normalized_sorted_dedup(calendar_path):
    in_window = [f"2025-01-{d:02d}" for d in range(2, 32)]  # 20250102..20250131 共 30 天
    in_window.append("2025-01-15")  # 重复条目 — 去重
    in_window.append("2025-02-01")  # 窗口端点
    payload = ["2024-12-31", "2025-03-01"] + in_window  # 窗口外两条
    calendar_path(payload)
    out = common.load_sessions("20250101", "20250228")
    assert out == sorted(set(out))
    assert len(out) == 31
    assert out.count("20250115") == 1  # 去重
    assert out[0] == "20250102" and out[-1] == "20250201"
    assert "20241231" not in out and "20250301" not in out  # 闭区间窗口过滤
    assert "20250105" in out  # 连字符日期已归一化


def test_load_sessions_short_coverage_fails_closed(calendar_path):
    calendar_path([f"2025-01-{d:02d}" for d in range(1, 11)])  # 10 会话 < 30
    with pytest.raises(SystemExit, match=r"calendar coverage too short.*: 10 sessions"):
        common.load_sessions("20250101", "20251231")


def test_load_sessions_dict_payload_fails_closed(calendar_path):
    # 畸形形态 (顶层 dict) — 迭代 keys, keys 非 isdigit → 覆盖过短 fail-closed,
    # 绝不把 {"sessions": [...]} 的结构键当成会话静默放行
    calendar_path({"sessions": [f"2025-01-{d:02d}" for d in range(1, 32)]})
    with pytest.raises(SystemExit, match=r"calendar coverage too short.*: 0 sessions"):
        common.load_sessions("20250101", "20251231")


def test_load_sessions_filters_non_digit_members_and_truncates_long_digits(calendar_path):
    # None 与域内非数字成员被 isdigit 过滤 (R236 Op2 M4 补钉: "202501xx"
    # 词法上落在窗口内, 摘除过滤即混入); 整数数字成员按 str 归一化容忍;
    # 超 8 位数字成员被 [:8] 截断 (R236 Op2 M12 补钉: 截断放宽 [:9] 即以
    # 9 位原串入窗)
    payload = [None, "202501xx", 20250401, 20250402, 202501011] + [
        f"2025-03-{d:02d}" for d in range(1, 29)
    ]
    calendar_path(payload)
    out = common.load_sessions("20250101", "20250430")
    assert len(out) == 31
    assert "20250401" in out and "20250402" in out  # int 成员归一化入窗
    assert "20250101" in out  # 9 位成员截断为 8 位归一化
    assert "None" not in out and "202501xx" not in out  # 非数字成员过滤


# ---- G2: load_regime_history — 归一化 + fail-loud 不对称 ----


@pytest.fixture()
def regime_path(tmp_path, monkeypatch):
    def _write(payload) -> Path:
        path = tmp_path / "regime_history.json"
        path.write_text(payload if isinstance(payload, str) else json.dumps(payload),
                        encoding="utf-8")
        monkeypatch.setattr(common, "_REGIME_PATH", path)
        return path

    return _write


def test_load_regime_history_normalizes_keys_and_values(regime_path):
    regime_path({"2025-01-06": "normal", 20250107: "crisis"})
    out = common.load_regime_history()
    assert out == {"20250106": "normal", "20250107": "crisis"}


def test_load_regime_history_bad_json_fails_loud(regime_path):
    # fail-loud 是本函数的本质 (构建必需输入): 坏 JSON 绝不静默成 None —
    # 与 load_manifest_mapping 的 None 语义构成有意不对称, 此钉防退化
    regime_path("{bad json")
    with pytest.raises(ValueError):  # JSONDecodeError ⊂ ValueError
        common.load_regime_history()


# ---- G3: load_manifest_mapping — R73 单一实现形态契约 ----


def test_load_manifest_mapping_missing_file_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "_TRADE_CAL_PATH", tmp_path / "absent.json")
    assert common.load_manifest_mapping(tmp_path / "absent.json") is None


def test_load_manifest_mapping_bad_json_returns_none(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text("{oops", encoding="utf-8")
    assert common.load_manifest_mapping(path) is None


def test_load_manifest_mapping_non_dict_returns_none(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text("[1, 2]", encoding="utf-8")
    assert common.load_manifest_mapping(path) is None


def test_load_manifest_mapping_dict_passthrough(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"rows": 1976, "regime_window": {}}), encoding="utf-8")
    assert common.load_manifest_mapping(path) == {"rows": 1976, "regime_window": {}}


def test_load_manifest_mapping_read_error_returns_none(tmp_path, monkeypatch):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"ok": True}), encoding="utf-8")

    def _raise(self, *args, **kwargs):
        raise OSError("permission denied")

    monkeypatch.setattr(Path, "read_text", _raise)
    assert common.load_manifest_mapping(path) is None


# ---- G4: 常量 golden + 生产镜像双源同步 ----


def test_window_cost_and_horizon_constants_golden():
    # golden 硬编码 (R234 M11 教训): 写面统一到常量后与常量一起漂移即全盲 —
    # 任何窗口/成本/预注册 horizon 漂移必须在此显式改值 = 新证据世代纪律
    assert common.PANEL_START == "20250101"
    assert common.WINDOW_A_START == "20250701"
    assert common.FORWARD_SESSIONS == 15
    assert common.SLIPPAGE_BPS == 30.0
    assert common.SELL_STAMP_BPS == 5.0
    assert common.SLIPPAGE_STRESS_BPS == 60.0
    assert common.PRIMARY_HORIZON_PAIR == (8, 10)
    assert common.EXPLORATORY_HORIZONS == (3, 5)
    assert common.UNIVERSE_GAP_ABORT_RATIO == 0.05


def test_production_mirror_constants_in_sync_with_src():
    # 模块 docstring 契约「与 src 同源; 改生产须同步」的执行面 — 双源钉住,
    # 研究侧镜像或生产真源任一侧漂移即红
    assert common.MIN_ENTRY_PRICE == SRC_MIN_ENTRY_PRICE == 3.0
    assert common.MIN_TRIGGER_STRENGTH == SRC_MIN_TRIGGER_STRENGTH == 0.50
    assert common.REGIME_GATE_BLOCK == frozenset(SRC_REGIME_GATE_BLOCK_REGIMES)
    assert common.REGIME_GATE_BLOCK == frozenset({"crisis", "risk_off"})
