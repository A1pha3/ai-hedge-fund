"""ob_court_build 管道守卫 — R238 Op1 (R237 frontier 候选④收窄, btst 侧 R237 镜像).

零钉面四面 (基线先绿纪律: 全部断言对 2026-09-16 现实现 scratch 实证后落钉;
R51 纪律: drop30_index/ticker_frame/overwrite 门已有钉不重):
- G1 指纹写入面: ob 侧自带 _git_sha / _file_sha256 拷贝语义 (R237 只钉了
  btst_court_build 本体, 本文件钉 ob 拷贝 — 同族镜像, 公式指纹喂 R230 等价
  实证门, 漂移即门失明);
- G2 load_panel 拷贝剥析语义: trade_date 保 str / price 列 coerce→NaN /
  dropna 只看 close+open (坏 pct_chg 行保留 NaN, 不与缺失剔除混淆) / 跨文件
  (ts_code, trade_date) 排序 / 空面板 SystemExit 指路 fetch;
- G3 _cross_check_vs_panel 公式代际交叉验证判定面: panel_missing / matched
  (<1e-6) / mismatched (含 replay/panel 值披露) / absent 计数 / 非 OB setup
  忽略 / trigger_strength None→0 / details 截断 [:12] / signal_date 归一化
  精确语义 (R239 Op1 修复后: replace('-') 在前、[:8] 截断在后 — R238 钉
  如实入册的 [:8] 切片在前怪点 (ISO 带连字符形态归一 6 位必然 absent,
  对 ISO 形态失明) 已修; ISO 形态归一紧凑 8 位正确匹配, 紧凑形态
  (生产唯一形态) 逐字节透传不变, R236 M14「修复须显式更新本钉」闭环);
- G4 常量 golden + 生产镜像同步: 五常量硬编码 golden (R234 M11 教训: 写面
  统一到常量后随常量漂移全盲) + import 生产 oversold_bounce 同源逐一相等
  (「研究侧声明; 改生产须同步」契约的执行面) + ob_court_report 消费
  PRIMARY_HORIZON/REF_HORIZONS 单一来源 (is 同一对象)。

R238 Op1 纯 tests 零 src 改动 (宪法 #2; R239 Op1 起本钉面覆盖 scripts/
一行修复, 见尾部 provenance)。

R238 Op2 对抗收口 (R234-R237 Op2 同构; 探针驱动器过程证据 /tmp 不入库):
21 变异探针隔离 worktree 实跑定谳 (基线 33 先绿在先; 逐探针仅变异
scripts/ob_court_build.py 单文件 + 精确串替换恰一次 + 定向 pytest 退出码
判定 + sha256 逐字节还原断言 + 树状态断言 + PYTHONDONTWRITEBYTECODE=1 +
跑前清 __pycache__) — round1 17 探针 (M1-M17: unknown 降级摘除/sha1 弱化/
dtype 摘除/dropna 扩列/dropna 收窄/排序摘除/SystemExit 指路弱化/SystemExit
摘除/容差放宽/setup 过滤摘除/None→0 摘除/截断摘除/[:8] 摘除/replace 摘除/
PRIMARY_HORIZON 漂移/_DROP_THRESHOLD 漂移/指纹键收窄) + round2 4 盲区狩猎
(M18-M22: _PRICE_COLS 收窄/glob 收窄/REF_HORIZONS 漂移/指纹键序翻转) —
**21/21 TEETH, 零 SURVIVOR**, 每探针恰 ≥1 failed。已知等价限界 (如实):
匹配容差 `< 1e-6` 的恰边界 `<=` 翻转因 IEEE754 下 1e-6 差值不可精确表示
而结构上不可钉 (容差钉刻意取 5e-7/2e-6 侧翼值, 不做浮点脆弱边界钉)。

R239 Op1 修复 (R238 frontier 候选④收窄; 测试先行 RED→GREEN): G3 归一化
怪点钉显式更新为修复后语义并对修复前实现 RED (改写后 exact 1 failed),
scripts/ob_court_build.py 一行顺序对调 (replace 在前 [:8] 在后) 转 GREEN;
紧凑形态行为逐字节不变, 其余 32 钉/测零改动通过; src/ 生产代码零改动。

R239 Op2 对抗收口 (R234-R238 Op2 同构; 探针驱动器过程证据 /tmp 不入库):
14 变异探针隔离 worktree 实跑定谳 (基线 33 先绿在先; 逐探针仅变异
scripts/ob_court_build.py 单文件 + 精确串替换恰一次 + 定向 pytest 退出码
判定 + worktree 逐次新建销毁 + sha256 逐字节还原断言 + 树状态断言 +
PYTHONDONTWRITEBYTECODE=1 + 跑前清 __pycache__) — M1 顺序回退 (重引怪点,
恰被本文件 R239 改写钉单独捕获 = 唯一杀手实证) / M2 replace 摘除 /
M4 [:6] 截断漂移 / M5 归一化空转 / M6 分隔符错置换 / M7 setup 过滤摘除 /
M8 容差放宽 / M9 details 截断摘除 / M10 None→0 摘除 / M11 absent details
键去归一化 / M12 ticker 键错字段 / M13 matched 计数漂移 / M14 absent 计数
漂移, 各恰 ≥1 failed — **13/14 TEETH**; **1 已知等价限界如实入册**: M3
[:8] 截断摘除在可达域等价 (R238 M13 曾被怪点钉捕获, 其锚正是被本修复
有意移除的旧行为钉; 归一化后 ISO/紧凑均恰 8 位, 生产 panel 由管道生成
恒 8 位紧凑 %Y%m%d, >8 位输入不可达, [:8] 属防御深度) — 同 R238 容差
恰边界先例, 不为不可达域补钉不虚报覆盖。测试逻辑零改动, scripts/src
生产代码零改动 (宪法 #2)。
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

import ob_court_build as ob  # noqa: E402
from ob_court_build import (  # noqa: E402
    _file_sha256,
    _git_sha,
    _cross_check_vs_panel,
    load_panel,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------- G1: 指纹写入面 (ob 侧拷贝) ----------


def test_file_sha256_known_bytes_sensitivity_and_determinism(tmp_path: Path):
    p = tmp_path / "src.py"
    p.write_bytes(b"r238 ob probe bytes")
    assert _file_sha256(str(p)) == hashlib.sha256(b"r238 ob probe bytes").hexdigest()
    q = tmp_path / "other.py"
    q.write_bytes(b"different bytes")
    assert _file_sha256(str(p)) != _file_sha256(str(q))
    assert _file_sha256(str(p)) == _file_sha256(str(p))  # 确定性


def test_git_sha_returns_current_head_and_40_hex():
    head = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert _git_sha() == head
    assert len(_git_sha()) == 40


def test_git_sha_degrades_to_unknown_on_git_failure(monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError("git unavailable")

    monkeypatch.setattr(ob.subprocess, "run", _boom)
    assert _git_sha() == "unknown"


# ---------- G2: load_panel 剥析语义 (ob 侧拷贝) ----------


def _write_raw_csv(daily: Path, name: str, text: str) -> None:
    daily.mkdir(parents=True, exist_ok=True)
    (daily / name).write_text(text, encoding="utf-8")


def test_load_panel_preserves_trade_date_as_str_and_coerces_price(tmp_path: Path):
    _write_raw_csv(
        tmp_path / "daily",
        "daily_20260102.csv",
        "ts_code,trade_date,open,high,low,close,pct_chg,vol\n"
        "600000.SH,20260102,10.0,10.2,9.8,10.1,x,1000\n",  # 坏 pct_chg
    )
    df = load_panel(tmp_path)
    assert len(df) == 1
    row = df.iloc[0]
    assert type(row["trade_date"]) is str and row["trade_date"] == "20260102"
    assert pd.isna(row["pct_chg"])  # coerce→NaN 但行保留 (dropna 只看 close+open)
    assert row["close"] == pytest.approx(10.1)


def test_load_panel_dropna_only_close_open(tmp_path: Path):
    _write_raw_csv(
        tmp_path / "daily",
        "daily_20260102.csv",
        "ts_code,trade_date,open,high,low,close,pct_chg,vol\n"
        "600000.SH,20260102,10.0,10.2,9.8,10.1,-1.0,1000\n"
        "600000.SH,20260103,10.0,10.2,9.8,,-1.0,1000\n"  # close 空 → 剔
        "600000.SH,20260104,,10.2,9.8,10.0,-1.0,1000\n",  # open 空 → 剔
    )
    df = load_panel(tmp_path)
    assert list(df["trade_date"]) == ["20260102"]


def test_load_panel_cross_file_lexical_sort_and_index_reset(tmp_path: Path):
    # 文件名序 (20260102 先) 与排序键序 (000001.SH 字典序在前) 相反 → 粘 concat
    # 不排序即暴露
    _write_raw_csv(
        tmp_path / "daily",
        "daily_20260102.csv",
        "ts_code,trade_date,open,high,low,close,pct_chg,vol\n"
        "600000.SH,20260102,10.0,10.2,9.8,10.1,-1.0,1000\n",
    )
    _write_raw_csv(
        tmp_path / "daily",
        "daily_20260103.csv",
        "ts_code,trade_date,open,high,low,close,pct_chg,vol\n"
        "000001.SZ,20260101,9.0,9.2,8.8,9.1,-1.0,900\n",
    )
    df = load_panel(tmp_path)
    assert list(df["ts_code"]) == ["000001.SZ", "600000.SH"]
    assert list(df["trade_date"]) == ["20260101", "20260102"]
    assert list(df.index) == [0, 1]


def test_load_panel_empty_dir_systemexit_with_fetch_hint(tmp_path: Path):
    with pytest.raises(SystemExit) as excinfo:
        load_panel(tmp_path)
    assert "btst_court_fetch" in str(excinfo.value)


# ---------- G3: _cross_check_vs_panel 判定面 ----------


def _table(rows: list[tuple[str, str, float]]) -> pd.DataFrame:
    return pd.DataFrame(
        rows, columns=["symbol", "signal_date", "trigger_strength"]
    )


def test_cross_check_panel_missing(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert _cross_check_vs_panel(_table([])) == {"status": "panel_missing"}


def _write_panel(tmp_path: Path, records: list[dict]) -> None:
    path = tmp_path / "data" / "reports" / "setup_output_panel.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for r in records:
            handle.write(json.dumps(r) + "\n")


def test_cross_check_matched_mismatched_absent_and_setup_filter(
    tmp_path: Path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    _write_panel(
        tmp_path,
        [
            # 紧凑日期 + 强度逐位一致 → matched
            {"setup": "oversold_bounce", "ticker": "600000",
             "signal_date": "20260825", "trigger_strength": 0.61},
            # 强度差 > 1e-6 → mismatched, details 披露两侧值
            {"setup": "oversold_bounce", "ticker": "600000",
             "signal_date": "20260826", "trigger_strength": 0.44},
            # 表中无此键 → absent + not_in_replay 披露
            {"setup": "oversold_bounce", "ticker": "300999",
             "signal_date": "20260828", "trigger_strength": 0.51},
            # 非 OB setup → 不入 new_gen
            {"setup": "btst_breakout", "ticker": "600000",
             "signal_date": "20260825", "trigger_strength": 0.9},
        ],
    )
    x = _cross_check_vs_panel(
        _table(
            [
                ("600000", "20260825", 0.61),
                ("600000", "20260826", 0.55),
            ]
        )
    )
    assert x["new_gen_records"] == 3
    assert x["matched"] == 1
    assert x["mismatched"] == 1
    assert x["absent"] == 1
    assert x["details"][0] == {
        "ticker": "600000", "date": "20260826",
        "replay": 0.55, "panel": 0.44,
    }
    assert x["details"][1] == {
        "ticker": "300999", "date": "20260828", "status": "not_in_replay"
    }


def test_cross_check_tolerance_semantics_1e_6(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_panel(
        tmp_path,
        [
            {"setup": "oversold_bounce", "ticker": "600000",
             "signal_date": "20260825", "trigger_strength": 0.5 + 5e-7},
            {"setup": "oversold_bounce", "ticker": "000001",
             "signal_date": "20260825", "trigger_strength": 0.5 + 2e-6},
        ],
    )
    x = _cross_check_vs_panel(
        _table([("600000", "20260825", 0.5), ("000001", "20260825", 0.5)])
    )
    assert x["matched"] == 1  # 5e-7 < 1e-6 → matched
    assert x["mismatched"] == 1  # 2e-6 ≥ 1e-6 → mismatched


def test_cross_check_none_strength_defaults_to_zero(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_panel(
        tmp_path,
        [
            {"setup": "oversold_bounce", "ticker": "600000",
             "signal_date": "20260825", "trigger_strength": None},
        ],
    )
    x = _cross_check_vs_panel(_table([("600000", "20260825", 0.0)]))
    assert x["matched"] == 1  # None or 0 → 0.0, 与表内 0.0 matched (不崩)


def test_cross_check_details_truncated_to_12(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_panel(
        tmp_path,
        [
            {"setup": "oversold_bounce", "ticker": f"9999{i:02d}",
             "signal_date": "20260901", "trigger_strength": 0.5}
            for i in range(15)
        ],
    )
    x = _cross_check_vs_panel(_table([("600000", "20260825", 0.61)]))
    assert x["absent"] == 15
    assert len(x["details"]) == 12


def test_cross_check_signal_date_normalization_exact_semantics(
    tmp_path: Path, monkeypatch
):
    """归一化 = replace('-') 在前、str[:8] 截断在后 (R239 Op1 修复后语义).

    R238 钉记录的怪点 ([:8] 切片在前 → ISO "2026-08-25" 归一 6 位
    "202608" 必然 absent, 交叉验证对 ISO 形态失明) 已由 R239 Op1 修复,
    本钉按 R236 M14「修复须显式更新本钉」纪律显式更新: ISO 带连字符形态
    归一为紧凑 8 位与表内 matched; 紧凑形态透传不变; absent 的 ISO 记录
    details 披露归一化后的紧凑 key。
    """
    monkeypatch.chdir(tmp_path)
    _write_panel(
        tmp_path,
        [
            # ISO 带连字符形态 → 归一 "20260825" 与表内 matched
            {"setup": "oversold_bounce", "ticker": "600000",
             "signal_date": "2026-08-25", "trigger_strength": 0.61},
            # 紧凑形态 (生产唯一形态) → 逐字节透传 matched
            {"setup": "oversold_bounce", "ticker": "000001",
             "signal_date": "20260826", "trigger_strength": 0.44},
            # ISO 形态但表内无此键 → absent, details 披露归一化紧凑 key
            {"setup": "oversold_bounce", "ticker": "300999",
             "signal_date": "2026-08-28", "trigger_strength": 0.51},
        ],
    )
    x = _cross_check_vs_panel(
        _table([("600000", "20260825", 0.61), ("000001", "20260826", 0.44)])
    )
    assert x["new_gen_records"] == 3
    assert x["matched"] == 2  # ISO 归一 matched + 紧凑透传 matched
    assert x["absent"] == 1
    assert x["details"][0] == {
        "ticker": "300999", "date": "20260828", "status": "not_in_replay"
    }  # details 披露归一化后的紧凑 key


# ---------- G4: 常量 golden + 生产镜像同步 + 消费单一来源 ----------


def test_ob_constants_hardcoded_golden():
    # R234 M11 教训: 硬编码 golden, 与实现各自漂移互证
    assert ob.OB_FINGERPRINT_KEYS == (
        "oversold_bounce_sha256",
        "price_returns_sha256",
    )
    assert ob._DROP_THRESHOLD == -20.0
    assert type(ob._DROP_THRESHOLD) is float
    assert ob._LOOKBACK_DROP_ROWS == 30
    assert ob.PRIMARY_HORIZON == 5
    assert ob.REF_HORIZONS == (3, 10)


def test_ob_constants_mirror_production_oversold_bounce():
    """「与生产 OversoldBounceSetup 同源 (研究侧声明; 改生产须同步)」执行面."""
    import src.screening.offensive.setups.oversold_bounce as prod
    from src.screening.offensive.setups.oversold_bounce import OversoldBounceSetup

    assert ob._DROP_THRESHOLD == prod._DROP_THRESHOLD
    assert ob._LOOKBACK_DROP_ROWS == prod._LOOKBACK_DROP_DAYS
    assert ob.PRIMARY_HORIZON == OversoldBounceSetup().natural_horizon


def test_ob_court_report_consumes_single_source_constants():
    """ob_court_report 的视野常数必须来自 ob_court_build 单一来源 (is 同一对象)."""
    import ob_court_report as report

    assert report.PRIMARY_HORIZON is ob.PRIMARY_HORIZON
    assert report.REF_HORIZONS is ob.REF_HORIZONS
