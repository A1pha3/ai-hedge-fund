"""BTST court 第二步: 构建不可变事件表 (现行公式重放, 宇宙来自权威面板).

正确性契约 (预注册, 先于数据):
1. detect 通过 import 生产类复用, 绝不复制公式代码; 公式指纹 = 源文件 sha256 记入 manifest.
2. 宇宙 = 当日全市场快照过 pct≥9.5 宽松预筛 (剔除北交所, 与生产扫描空间一致),
   逐日与 limit_list_d(U) 对账, 权威涨停票整日缺行 >5% 即中止.
3. PIT 输入: ST 用当日涨停名单 name; 行业用申万成员史 in_date/out_date 区间;
   regime 用 regime_history (Window A 全覆盖断言, 缺日中止).
4. 前视纪律: ratchet 逐字复用 exit_policy.evaluate_shadow_exit — 收盘判定,
   次日开盘执行; ATR 用生产同款 compute_atr(period=14, at_idx=index+1);
   入场前需 ≥14 个因果 TR (与生产影子路径同门槁).
5. 双锚点: 合约腿 open→open (主, gross); open→close (panel 对照列) 并存不混.
6. 停牌: T+1 缺 bar → 不可成交; 退出日缺 bar → 顺延至 T+15 内下一可用开盘,
   超限记 None 并由 views 计数 (不编造价格).

写入: 仅 data/research/btst_court/event_tables/ (event_table_v1 + manifest);
build 成功后默认机械刷新胜率/赔率触发器判定 (诊断面, 写 data/reports/
分解报告 + threshold_trigger_ledger.jsonl, 失败 fail-open 不影响 build;
--no-decomposition-refresh 退出)。
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import subprocess
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import NamedTuple

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _btst_court_common import (  # noqa: E402
    FORWARD_SESSIONS,
    RAW_DIR,
    REGIME_GATE_BLOCK,
    TABLE_DIR,
    WINDOW_A_START,
    load_regime_history,
    load_sessions,
    regime_window_fingerprint,
    regime_window_labels,
)

from src.screening.offensive.atr_utils import compute_atr  # noqa: E402
from src.screening.offensive.data.fund_flow_store import FundFlowStore  # noqa: E402
from src.screening.offensive.exit_policy import (  # noqa: E402
    ExitObservation,
    ExitPolicyState,
    evaluate_shadow_exit,
)
from src.screening.offensive.setups.btst_breakout import BtstBreakoutSetup  # noqa: E402
from src.tools.ashare_board_utils import (  # noqa: E402
    is_beijing_exchange_ts_code,
    is_excluded_ticker,
    limit_up_cap_pct_for_ticker,
)

_PRICE_COLS = {"open", "high", "low", "close", "pct_chg", "vol"}


def _git_sha() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def _file_sha256(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_panel(raw_dir: Path | str | None = None) -> pd.DataFrame:
    base = Path(raw_dir) if raw_dir is not None else RAW_DIR
    frames = [pd.read_csv(p, dtype={"trade_date": str}) for p in sorted((base / "daily").glob("daily_*.csv"))]
    if not frames:
        raise SystemExit("panel empty — 先跑 scripts/btst_court_fetch.py")
    df = pd.concat(frames, ignore_index=True)
    for col in _PRICE_COLS:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["close", "open"]).sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    return df


def load_limit_up_index(raw_dir: Path | str | None = None) -> dict[str, pd.DataFrame]:
    base = Path(raw_dir) if raw_dir is not None else RAW_DIR
    out: dict[str, pd.DataFrame] = {}
    for p in sorted((base / "limit_up").glob("lu_*.csv")):
        d = p.stem.split("_")[1]
        try:
            df = pd.read_csv(p, dtype=str)
        except (pd.errors.EmptyDataError, pd.errors.ParserError) as exc:
            # R93 Op3: 空涨停日 fetch 也落仅表头 CSV — 0 字节/垃圾字节只能是
            # 外部损坏或预置; 静默当空日会把假『当日无涨停』写进 universe
            # 审计。修复必须先删损坏文件再续传 (fetch 幂等跳过已存在文件)。
            raise SystemExit(
                f"limit_up 原料损坏 (空文件/不可解析): {p} — 删除该文件后重跑 "
                "scripts/btst_court_fetch.py 续传"
            ) from exc
        out[d] = df if not df.empty else pd.DataFrame(columns=["ts_code", "name"])
    return out


def missing_limit_up_days(
    sessions: list[str], raw_dir: Path | str | None = None
) -> list[str]:
    """有效窗口内缺权威涨停原料 lu_YYYYMMDD.csv 的会话 (升序, R89 Op2).

    缺文件 = 原料缺口 (fetch_limit_lists API 失败不落盘); 空涨停日经 loader
    归一化为空 DataFrame, 合法存在不算缺。与 regime 缺标签同族: 静默跳过会让
    面板完备性防线 (>5% gap 中止) 对缺口日失效, 且 9.5% prefilter 系统性漏
    5%-涨停 ST 票 — 显式中止而非静默零审计。盘上存在性判定与 loader 同目录
    同命名 (limit_up/lu_YYYYMMDD.csv), loader 解析失败仍由 read_csv fail-closed。
    """
    base = Path(raw_dir) if raw_dir is not None else RAW_DIR
    return sorted(s for s in sessions if not (base / "limit_up" / f"lu_{s}.csv").exists())


def load_sw_industry(raw_dir: Path | str | None = None) -> "pd.Series":
    """→ DataFrame(symbol, l1_name, in, out) 行列表 (PIT 成员区间).

    raw_dir (R88): 早期窗口等研究用途的隔离原料目录; 缺省生产 raw/.
    """
    base = Path(raw_dir) if raw_dir is not None else RAW_DIR
    sw = pd.read_csv(base / "sw_members.csv", dtype=str)
    codes_map = json.loads(Path("data/industry_index_cache/_industry_codes.json").read_text(encoding="utf-8"))
    norm = {str(k).split(".")[0]: v for k, v in codes_map.items()}
    sw["l1_name"] = sw["l1_code"].map(lambda c: norm.get(str(c or "").split(".")[0], ""))
    sw["symbol"] = sw["ts_code"].str.split(".").str[0]
    sw["in"] = sw["in_date"].fillna("").str.replace("-", "")
    sw["out"] = sw["out_date"].fillna("").str.replace("-", "")
    unknown_ratio = (sw["l1_name"] == "").mean() if len(sw) else 0
    if unknown_ratio > 0.2:
        raise SystemExit(f"SW 成员 l1_code 与 _industry_codes.json 对不上 (unknown {unknown_ratio:.0%})")
    return sw[["symbol", "l1_name", "in", "out"]]


def industry_of(sw_rows: dict[str, list], symbol: str, yyyymmdd: str) -> str | None:
    for l1_name, d_in, d_out in sw_rows.get(symbol, []):
        if d_in and d_in > yyyymmdd:
            continue
        if d_out and d_out <= yyyymmdd:
            continue
        if l1_name:
            return l1_name
    return None


def ticker_frame(group: pd.DataFrame, upto: str) -> pd.DataFrame:
    """detect 语义的 prices 帧 (date/open/high/low/close/volume/pct_change), 截止 upto."""
    sub = group[group["trade_date"] <= upto]
    return pd.DataFrame(
        {
            "date": pd.to_datetime(sub["trade_date"], format="%Y%m%d").dt.strftime("%Y-%m-%d"),
            "open": sub["open"].astype(float),
            "high": sub["high"].astype(float),
            "low": sub["low"].astype(float),
            "close": sub["close"].astype(float),
            "volume": sub["vol"].astype(float),
            "pct_change": sub["pct_chg"].astype(float),
        }
    ).reset_index(drop=True)


def missing_panel_days(sessions: list[str], panel_dates: set[str]) -> list[str]:
    """R96 Op4: 日历会话中缺 raw 面板日的清单 (升序) — 静默丢弃会空洞化宇宙审计.

    与 _btst_court_common.missing_limit_up_days 同族: 构建前置 fail-loud 的
    判定面; 面板缺日曾是静默过滤 (s in panel_dates), 缺口会话从宇宙里消失
    而无任何披露。
    """
    return sorted(s for s in sessions if s not in panel_dates)


def record_day_outcome(
    day_audit: dict[str, dict[str, int]], day: str, candidates: int, hits: int
) -> None:
    """R138 Op2: 重放循环逐日结局累计 (candidates / hits), 纯累计无判定.

    R138 Op3 对抗审查: int() 强转会把 float 2.7 静默截断为 2 — 审计计数
    被静默腐蚀; 非 int (bool 亦拒) typed TypeError fail-closed。
    """
    for name, value in (("candidates", candidates), ("hits", hits)):
        if not isinstance(value, int) or isinstance(value, bool):
            raise TypeError(f"day audit {name} must be int, got {value!r}")
    row = day_audit.setdefault(day, {"candidates": 0, "hits": 0})
    row["candidates"] += candidates
    row["hits"] += hits


def zero_hit_day_audit(day_audit: dict[str, dict[str, int]]) -> list[dict[str, int]]:
    """R138 Op2: candidates>0 而 hits=0 的整天 (升序) — 事件表该日静默归零的
    build 侧可见性 (0811/0813 整日空洞曾沉默三周, 6 笔生产买入落入, 直至
    realized_vs_court 重放分歧诊断消费侧才显形; 本审计与之互补)。

    candidates=0 是合法空涨停日 (universe_audit.empty_days 会计) 不混入;
    行形状损坏 (非 Mapping 行/负值/bool/缺键) typed ValueError fail-closed
    — 与 loader 纪律同族, 静默跳过会让审计自身变成新的静默面。R138 Op3
    对抗审查补 None/标量行形态 (此前 AttributeError 未类型化)。
    """
    out: list[dict[str, int]] = []
    for day in sorted(day_audit):
        row = day_audit[day]
        if not isinstance(row, dict):
            raise ValueError(f"day audit row malformed for {day}: {row!r}")
        candidates, hits = row.get("candidates"), row.get("hits")
        for name, value in (("candidates", candidates), ("hits", hits)):
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"day audit row malformed for {day}: {name}={value!r}")
        if candidates > 0 and hits == 0:
            out.append({"day": day, "candidates": candidates})
    return out


def ratchet_replay(frame: pd.DataFrame, entry_idx: int, entry_price: float) -> tuple[int, str] | None:
    """逐字复用生产 evaluate_shadow_exit → (exit_row_idx, reason); exit = 该行次日语义由调用方按开盘执行.

    注: 返回的 idx 已是"触发收盘后的下一行" (should_exit_next_open 语义),
    即出场发生在 frame 行 idx 的开盘.
    """
    dates_raw = list(frame["date"])
    closes = frame["close"].astype(float).tolist()
    state = ExitPolicyState.unarmed(entry_price=entry_price)
    for index in range(entry_idx, min(entry_idx + FORWARD_SESSIONS, len(frame))):
        atr = compute_atr(frame, period=14, at_idx=index + 1)
        if atr is None:
            return None
        d = dates_raw[index]
        decision = evaluate_shadow_exit(
            state,
            ExitObservation(
                trade_date=date(int(d[:4]), int(d[5:7]), int(d[8:10])),
                holding_session=index - entry_idx + 1,
                close=closes[index],
                atr=atr,
            ),
        )
        state = decision.state
        if decision.should_exit_next_open:
            return index + 1, decision.reason
    return None


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--end", default=None)
    parser.add_argument(
        "--rebuild-force",
        action="store_true",
        help="公式指纹变化时允许覆盖既有事件表 (同行为重建逃生门; "
        "manifest 记录 formula_change_forced + prior 指纹)",
    )
    parser.add_argument(
        "--no-decomposition-refresh",
        action="store_true",
        help="build 成功后不自动刷新胜率/赔率触发器判定 (默认刷新, fail-open)",
    )
    parser.add_argument("--raw-dir", default=None,
                        help="隔离原料目录 (R88 早期窗口: raw_early/; 缺省生产 raw/)")
    parser.add_argument("--table-dir", default=None,
                        help="隔离输出目录 (R88 早期窗口: event_tables_early/; "
                             "缺省生产 event_tables/ — 非生产目录不触发判定刷新)")
    parser.add_argument("--start", default=None,
                        help="窗口起始 YYYYMMDD (缺省 WINDOW_A_START; 早期窗口 20220104)")
    return parser.parse_args(argv)


def refresh_trigger_decomposition(table_path: Path) -> None:
    """build 成功后机械刷新胜率/赔率分解 + 触发器判定 (R84 Op1).

    判定语义 = court 数据每前进一次判一次 (分解工具 main 走数据前进门:
    manifest/行数与账本最新记录一致则不追加) — 触发器『稳定越零』证据
    就此与数据增长机械耦合, 不再依赖操作员记得手动跑。
    诊断面 fail-open: 刷新失败只 WARNING, 绝不回滚/阻断 build。
    """
    script = Path(__file__).resolve().parent / "winrate_payoff_decomposition.py"
    try:
        result = subprocess.run(
            [sys.executable, str(script), "--court-table", str(table_path)],
            check=False,
            capture_output=True,
            text=True,
            timeout=900,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[warn] 胜率/赔率判定刷新失败 (诊断面 fail-open): {exc}")
        return
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()
        detail = tail[-1][:200] if tail else ""
        print(f"[warn] 胜率/赔率判定刷新失败 (诊断面 fail-open): rc={result.returncode} {detail}")
        return
    lines = (result.stdout or "").strip().splitlines()
    print(f"[6/6+] 触发器判定已刷新: {lines[-1] if lines else 'ok'}")


def refresh_cohort_trigger(table_path: Path) -> None:
    """build 成功后机械刷新日层 cohort 触发器判定 (R126 Op1; 镜像
    refresh_trigger_decomposition)。

    日层 cohort 触发器 (R126 预注册: C1=20+ 桶 CI90 下界>0 ∧ C2=中间桶
    期望<0) 的『稳定越零』证据同样与 court 数据增长机械耦合 — cohort
    工具 main 走同款数据前进门 (court_binding 全历史比对, 同数据重判
    不追加)。诊断面 fail-open: 刷新失败只 WARNING, 绝不回滚/阻断 build。
    """
    script = Path(__file__).resolve().parent / "btst_signal_day_cohort.py"
    try:
        result = subprocess.run(
            [sys.executable, str(script), "--court-table", str(table_path)],
            check=False,
            capture_output=True,
            text=True,
            timeout=900,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[warn] 日层 cohort 触发器刷新失败 (诊断面 fail-open): {exc}")
        return
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()
        detail = tail[-1][:200] if tail else ""
        print(f"[warn] 日层 cohort 触发器刷新失败 (诊断面 fail-open): rc={result.returncode} {detail}")
        return
    lines = (result.stdout or "").strip().splitlines()
    print(f"[6/6+] 日层 cohort 触发器已刷新: {lines[0] if lines else 'ok'}")


def _finalize_build(args: argparse.Namespace, out: Path) -> None:
    """build 收尾接线: 默认机械刷新触发器判定 (强度族 + 日层 cohort 族),
    显式旗标退出。

    表目录守卫 (R88): 判定刷新只服务生产触发器账本 — 非生产 table-dir
    (早期窗口等研究宇宙, 如幸存者偏差子集) 绝不触发, 防研究证据混入
    生产判定面。
    """
    if getattr(args, "no_decomposition_refresh", False):
        return
    if out.parent.resolve() != TABLE_DIR.resolve():
        print(
            f"[6/6+] 非生产表目录 ({out.parent}) — 跳过触发器判定刷新 "
            "(研究宇宙不触生产触发器账本; 早期窗口分解经 --court-table/"
            "--trigger-ledger 显式隔离运行)"
        )
        return
    refresh_trigger_decomposition(out)
    refresh_cohort_trigger(out)


def overwrite_allowed(prior_fp: str | None, new_fp: str, *, force: bool) -> bool:
    """防覆盖护栏判定 (纯函数).

    prior 缺失或同指纹 → 允许 (数据保鲜/bug 修复重建);
    指纹变化 → 仅显式 force 时允许 (行为变化原则上应开新版本文件).
    """
    if not prior_fp or prior_fp == new_fp:
        return True
    return bool(force)


def _manifest_forced_overwrite_fields(prior_fp: str | None, new_fp: str) -> dict:
    """force 覆盖时的 manifest 诚实披露字段 (同指纹/无 prior 为空)."""
    if prior_fp and prior_fp != new_fp:
        return {
            "formula_change_forced": True,
            "prior_formula_fingerprint": prior_fp,
        }
    return {}


# ---- R229 Op1: 行为等价实证重建门 -------------------------------------------
# 文件级 sha256 指纹无法区分「重构」与「行为变化」(R219 Op1 单一实现提取即触发
# 误报, test_btst_court_build_rebuild_flag.py 文档串早已记录纯注释变更同类)。
# mismatch 分支不再无条件拒绝, 而是以既有表的真实事件为 oracle: 候选表在重叠
# 窗口 (prior manifest window) canonical 行级比对逐值相等 → 重构等价实证成立,
# 自动放行并披露; 任何形态分歧类型化拒绝, force 逃生门与现行语义逐字节不变。


EVENT_KEY_COLUMNS = ("ts_code", "signal_date")


@dataclass(frozen=True)
class EquivalenceVerdict:
    """重叠窗口行为等价实证结论 (ok=False 时 reason 类型化归因)."""

    ok: bool
    reason: str | None = None
    overlap_events: int = 0
    overlap_window: dict | None = None
    key_columns: tuple = EVENT_KEY_COLUMNS


def _existing_table_path(table_dir: Path) -> Path | None:
    """既有事件表路径 (与写入侧同优先级: parquet 成功则读 parquet)."""
    for name in ("event_table_v1.parquet", "event_table_v1.csv.gz"):
        candidate = table_dir / name
        if candidate.exists():
            return candidate
    return None


def _load_event_table(path: Path) -> pd.DataFrame:
    if path.suffix == ".parquet":
        return pd.read_parquet(path)
    return pd.read_csv(path)


def _normalize_object_nulls(frame: pd.DataFrame) -> pd.DataFrame:
    """object 列 None→NaN 归一 (csv 往返后 None 已成 NaN, 内存帧未必)."""
    for col in frame.columns:
        if frame[col].dtype == object:
            frame[col] = frame[col].where(frame[col].notna(), np.nan)
    return frame


def _persisted_roundtrip(frame: pd.DataFrame, suffix: str) -> pd.DataFrame:
    """候选帧经与写入侧同一序列化 round-trip 后回读 (R241 Op2).

    canonical 比对形态 = 持久化产物: 内存帧是全精度 float64, 而先表是
    CSV 持久化产物 (to_csv 截断 ~15 位有效数字), 直接逐值比对使任何含
    不可精确表示浮点的表在真实指纹漂移日恒 overlap_mismatch (R229 门
    2026-09-17 early 表重建生产首战误拒, CSV-vs-CSV 全表零差异实证行为
    等价)。parquet 后缀镜像写侧 to_parquet 优先级。
    """
    buffer = io.BytesIO()
    if suffix == ".parquet":
        frame.to_parquet(buffer, index=False)
        buffer.seek(0)
        return pd.read_parquet(buffer)
    # 压缩与否不改 to_csv 的值序列化路径 — 裸文本缓冲让 read_csv 可直接解析
    frame.to_csv(buffer, index=False)
    buffer.seek(0)
    return pd.read_csv(buffer)


def equivalence_verdict(
    prior_table_path: Path | str | None,
    prior_window: dict,
    candidate: pd.DataFrame,
    key_columns: tuple = EVENT_KEY_COLUMNS,
) -> EquivalenceVerdict:
    """候选表与既有表在重叠窗口的行为等价实证 (纯函数; 只读先表).

    ok 仅当: 先表可读、双方 key 无重复、列集一致、候选先过持久化序列化
    round-trip (R241 Op2, canonical = 持久化形态)、dtype 按先表对齐、
    重叠窗口行 key 排序后逐值相等。任何形态分歧带类型化 reason 拒绝 —
    绝不静默去重/静默截断窗口。
    """
    keys = list(key_columns)
    if prior_table_path is None or not Path(prior_table_path).exists():
        return EquivalenceVerdict(False, "prior_table_missing", key_columns=keys)
    prior = _load_event_table(Path(prior_table_path))
    for frame in (prior, candidate):
        if frame.duplicated(subset=keys).any():
            return EquivalenceVerdict(False, "duplicate_event_keys", key_columns=keys)
    if set(prior.columns) != set(candidate.columns):
        return EquivalenceVerdict(False, "schema_mismatch", key_columns=keys)
    try:
        window_start = int(prior_window["start"])
        window_end = int(prior_window["end"])
    except (KeyError, TypeError, ValueError):
        return EquivalenceVerdict(False, "prior_window_invalid", key_columns=keys)
    window = {"start": window_start, "end": window_end}
    cand = _persisted_roundtrip(candidate, Path(prior_table_path).suffix)
    cand = cand.loc[:, list(prior.columns)].copy()
    for col in prior.columns:
        try:
            cand[col] = cand[col].astype(prior[col].dtype)
        except (TypeError, ValueError):
            return EquivalenceVerdict(
                False, "dtype_align_failed", overlap_window=window, key_columns=keys
            )
    prior = _normalize_object_nulls(prior)
    cand = _normalize_object_nulls(cand)
    prior_overlap = prior[
        (prior["signal_date"] >= window_start) & (prior["signal_date"] <= window_end)
    ].sort_values(keys).reset_index(drop=True)
    cand_overlap = cand[
        (cand["signal_date"] >= window_start) & (cand["signal_date"] <= window_end)
    ].sort_values(keys).reset_index(drop=True)
    n = len(prior_overlap)
    if n == 0 and len(cand_overlap) == 0:
        return EquivalenceVerdict(
            False, "empty_overlap", overlap_window=window, key_columns=keys
        )
    if len(cand_overlap) != n or not prior_overlap.equals(cand_overlap):
        return EquivalenceVerdict(
            False, "overlap_mismatch", overlap_events=n, overlap_window=window,
            key_columns=keys,
        )
    return EquivalenceVerdict(True, None, n, window, keys)


def _manifest_equivalence_fields(prior_fp: str, verdict: EquivalenceVerdict) -> dict:
    """等价放行路径的 manifest 诚实披露字段."""
    return {
        "formula_change_equivalence_verified": True,
        "prior_formula_fingerprint": prior_fp,
        "equivalence_proof": {
            "key_columns": list(verdict.key_columns),
            "overlap_events": verdict.overlap_events,
            "overlap_window": dict(verdict.overlap_window or {}),
        },
    }


def _manifest_multi_forced_overwrite_fields(
    prior_fingerprints: dict, drift_keys: list[str]
) -> dict:
    """多键指纹 force 覆盖的 manifest 诚实披露 (全部已记录先验组件 + 漂移组件)."""
    return {
        "formula_change_forced": True,
        "prior_formula_fingerprint": dict(prior_fingerprints),
        "formula_drift_keys": list(drift_keys),
    }


def _manifest_multi_equivalence_fields(
    prior_fingerprints: dict, verdict: EquivalenceVerdict
) -> dict:
    """多键指纹等价放行路径的 manifest 诚实披露 (dict 形态)."""
    return {
        "formula_change_equivalence_verified": True,
        "prior_formula_fingerprint": dict(prior_fingerprints),
        "equivalence_proof": {
            "key_columns": list(verdict.key_columns),
            "overlap_events": verdict.overlap_events,
            "overlap_window": dict(verdict.overlap_window or {}),
        },
    }


def _formula_change_rejection_message(
    reason: str | None, table_label: str = "event_table_v1"
) -> str:
    return (
        f"{table_label} 重叠窗口行为等价实证失败 ({reason}): "
        "公式指纹变化且重叠窗口事件行不一致 = 真实行为/数据变化, "
        "行为变化须写新版本文件, 不覆盖; 如确要覆盖用 --rebuild-force"
    )


class FormulaGateOutcome(NamedTuple):
    """三态门结论: allowed/manifest 披露字段/拒绝原因/等价实证结论."""

    allowed: bool
    manifest_fields: dict
    rejection_reason: str | None
    verdict: EquivalenceVerdict | None


def evaluate_formula_change_gate(
    prior_manifest: dict | None,
    prior_table_path: Path | str | None,
    new_fp: str | dict,
    candidate_table: pd.DataFrame,
    *,
    force: bool,
    fingerprint_keys: tuple = ("btst_breakout_sha256",),
) -> FormulaGateOutcome:
    """公式指纹护栏三态门 (纯函数).

    单键标量形态 (btst): 同指纹/无 prior → 恒放行无披露 (现行语义); 指纹漂移
    + force → 放行 + 既有强制披露 (比对被旁路); 指纹漂移 + 无 force → 重叠
    窗口等价实证裁决。
    多键 dict 形态 (ob_court_build 双指纹复用, R230 Op1): new_fp 为
    {fingerprint_key: sha256} 时, 任一**已记录**组件漂移即触发门 — 先验
    manifest 缺某组件键时该键不参与判定 (「无 prior 恒放行」按已记录组件
    逐键适用, 不对缺失历史假阳性); 披露的 prior_formula_fingerprint 携带
    全部已记录组件 (dict), force 披露另附 formula_drift_keys。
    返回 FormulaGateOutcome。
    """
    prior_fps = (prior_manifest or {}).get("formula_fingerprint") or {}
    prior_window = (prior_manifest or {}).get("window") or {}
    if isinstance(new_fp, dict):
        prior_known = {
            k: prior_fps[k] for k in fingerprint_keys if prior_fps.get(k) is not None
        }
        drift_keys = sorted(k for k, v in prior_known.items() if new_fp.get(k) != v)
        if not prior_known or not drift_keys:
            return FormulaGateOutcome(True, {}, None, None)
        if force:
            return FormulaGateOutcome(
                True,
                _manifest_multi_forced_overwrite_fields(prior_known, drift_keys),
                None,
                None,
            )
        verdict = equivalence_verdict(prior_table_path, prior_window, candidate_table)
        if not verdict.ok:
            return FormulaGateOutcome(False, {}, verdict.reason, verdict)
        return FormulaGateOutcome(
            True, _manifest_multi_equivalence_fields(prior_known, verdict), None, verdict
        )
    prior_fp = prior_fps.get(fingerprint_keys[0])
    if overwrite_allowed(prior_fp, new_fp, force=force):
        fields = _manifest_forced_overwrite_fields(prior_fp, new_fp)
        return FormulaGateOutcome(True, fields, None, None)
    verdict = equivalence_verdict(prior_table_path, prior_window, candidate_table)
    if not verdict.ok:
        return FormulaGateOutcome(False, {}, verdict.reason, verdict)
    return FormulaGateOutcome(True, _manifest_equivalence_fields(prior_fp, verdict), None, verdict)


def main() -> None:
    args = _parse_args()
    end = args.end or date.today().strftime("%Y%m%d")
    raw_dir = Path(args.raw_dir) if args.raw_dir else RAW_DIR
    table_dir = Path(args.table_dir) if args.table_dir else TABLE_DIR
    window_start = args.start or WINDOW_A_START

    sessions_cal = load_sessions(window_start, end)
    regime = load_regime_history()
    # regime_history 已知空窗 (AGENTS.md: 停在 20260707, 2026-07-18 起才有生产写入者):
    # 缺标签日 fail-closed 剔除信号日并披露 — 绝不静默退化 normal (07-14 大亏日正在空窗内).
    regime_missing = [s for s in sessions_cal if s not in regime]
    sessions_cal = [s for s in sessions_cal if s in regime]
    # R73: 构建消费的 regime 输入钉进 manifest (窗内标签+指纹) — regime_history
    # 是可变文件 (最后写者赢), 夜链自动化后历史标签修订会静默重分类 gate_blocked;
    # 指纹让消费面 (bench_status/freshness) 能检测「宇宙在修订下漂移」而非沉默.
    regime_window = regime_window_labels(regime, sessions_cal)
    regime_input_fingerprint = regime_window_fingerprint(regime_window)
    if regime_missing:
        print(f"  [warn] regime 缺标签 {len(regime_missing)} 天, 剔除: {regime_missing}")
        if len(regime_missing) / max(1, len(regime_missing) + len(sessions_cal)) > 0.10:
            raise SystemExit(f"regime 缺口 >10% ({len(regime_missing)} 天) — court 无意义, 中止")

    print(f"[1/6] 加载面板 (raw_dir={raw_dir})…")
    panel = load_panel(raw_dir)
    limit_up = load_limit_up_index(raw_dir)
    sw = load_sw_industry(raw_dir)
    sw_rows: dict[str, list] = {}
    for r in sw.itertuples(index=False):  # "in" 是关键字, pandas 会改字段名 → 用位置索引
        sw_rows.setdefault(r[0], []).append((r[1], r[2], r[3]))
    from scripts.setup_research import load_industry_day_pct

    industry_day_pct = load_industry_day_pct()
    print(f"  panel rows={len(panel):,} tickers={panel['ts_code'].nunique():,}")

    print("[2/6] 建索引…")
    by_day = {d: g for d, g in panel.groupby("trade_date")}
    groups = {c: g for c, g in panel.groupby("ts_code")}
    panel_dates = set(by_day.keys())
    # R96 Op4: 缺面板日 fail-closed — 静默过滤会让宇宙审计对缺口会话空洞化
    # (与下方 missing_lu 守卫同族; 此前 s in panel_dates 是无声丢弃)。
    missing_panel = missing_panel_days(sessions_cal, panel_dates)
    if missing_panel:
        raise SystemExit(
            f"raw 面板缺 {len(missing_panel)} 天 ({missing_panel[:5]}…) — "
            "court 宇宙不可静默缩窗, 中止; "
            f"先跑 scripts/btst_court_fetch.py --start {sessions_cal[0]} "
            f"--limit-list-start {sessions_cal[0]} 续传"
        )
    sessions = [s for s in sessions_cal if s in panel_dates]
    print(f"  Window A sessions={len(sessions)} ({sessions[0]}..{sessions[-1]})")

    # R89 Op2: 缺 limit_up 原料 fail-closed (重放循环前中止, 不白跑) —
    # 静默零审计会让 universe 完备性语义对缺口会话空洞化。
    missing_lu = missing_limit_up_days(sessions, raw_dir)
    if missing_lu:
        raise SystemExit(
            f"limit_up 原料缺 {len(missing_lu)} 天 ({missing_lu[:5]}…) — "
            "权威涨停宇宙不可审计, 中止; "
            f"先跑 scripts/btst_court_fetch.py --start {sessions[0]} "
            f"--limit-list-start {sessions[0]} 续传"
        )

    flow_store = FundFlowStore(cache_dir="data/fund_flow_cache/")
    ff_cache: dict[str, list] = {}
    setup = BtstBreakoutSetup()

    events: list[dict] = []
    funnel = {"sessions": 0, "prefilter": 0, "history_short": 0, "hits": 0, "misses": 0}
    day_audit: dict[str, dict[str, int]] = {}
    universe_audit = {
        "days_checked": 0,
        "empty_days": 0,
        "auth_total": 0,
        "panel_missing": 0,
        "below_prefilter": 0,
    }

    print("[3/6] 逐日重放 detect (现行公式)…")
    for si, s in enumerate(sessions):
        day = by_day[s]
        funnel["sessions"] += 1
        cand = day[(day["pct_chg"] >= 9.5) & day["ts_code"].notna()]
        cand = cand[~cand["ts_code"].map(is_beijing_exchange_ts_code)]
        funnel["prefilter"] += len(cand)
        day_hits = 0

        auth = limit_up.get(s)
        auth_names: dict[str, str] = {}
        if auth is not None and not auth.empty:
            auth_names = dict(zip(auth["ts_code"], auth["name"].astype(str)))
            auth_sse = auth[~auth["ts_code"].map(is_beijing_exchange_ts_code)]
            need = set(auth_sse["ts_code"])
            universe_audit["days_checked"] += 1
            if need:
                gap = need - set(day["ts_code"])
                if len(gap) / len(need) > 0.05:
                    raise SystemExit(f"universe gap {len(gap)}/{len(need)} on {s} 超 5% — 面板不完备, 中止")
                universe_audit["auth_total"] += len(need)
                universe_audit["panel_missing"] += len(gap)
                universe_audit["below_prefilter"] += len(need - set(cand["ts_code"]))
        else:
            # 缺文件已被上方门阻断 — 此处必为合法空涨停日 (会计闭合:
            # days_checked + empty_days == len(sessions))
            universe_audit["empty_days"] += 1

        for row in cand.itertuples():
            ts_code, symbol = row.ts_code, str(row.ts_code).split(".")[0]
            group = groups.get(ts_code)
            if group is None:
                continue
            frame = ticker_frame(group, s)
            if len(frame) < 25 or frame.iloc[-1]["date"].replace("-", "") != s:
                funnel["history_short"] += 1
                continue

            flows = ff_cache.get(symbol)
            if flows is None:
                # 缓存全历史 (detect 内部自按 r.date ≤ trade_date 过滤, 语义等价).
                # ❌ 不可缓存日期截断结果: 同票后续涨停日会复用陈旧列表 → 条件2 恒 miss
                # (交叉验证 11/11 not_in_replay 即此 bug, 2026-08-15).
                flows = flow_store.get_range(symbol, "20200101", end)
                ff_cache[symbol] = flows
            ind_name = industry_of(sw_rows, symbol, s)
            ind_pct = industry_day_pct.get((ind_name, s)) if ind_name else None
            try:
                result = setup.detect(
                    symbol,
                    s,
                    {
                        "prices": frame,
                        "fund_flow_records": flows,
                        "industry_day_pct": ind_pct,
                        "regime": regime[s],
                    },
                )
            except Exception:  # noqa: BLE001 - 单票异常不拖垮全日, 不计入 hits
                continue
            if not result.hit:
                funnel["misses"] += 1
                continue
            funnel["hits"] += 1
            day_hits += 1
            events.append(
                _build_event(groups, by_day, sessions_cal, symbol, ts_code, s, float(row.close), result, regime[s], auth_names, ind_name, frame)
            )
        record_day_outcome(day_audit, s, len(cand), day_hits)
        if si % 40 == 0:
            print(f"  {s} 累计 hits={funnel['hits']}")

    print(f"[4/6] events={len(events)} funnel={funnel}")
    if not events:
        raise SystemExit("零事件 — 检查面板/资金流覆盖")
    table = pd.DataFrame(events)
    table_dir.mkdir(parents=True, exist_ok=True)
    # 防覆盖护栏 (对抗性审查 2026-08-15): 必须在写入前判定 — 公式指纹变化时拒绝
    # 覆盖既有 v1 (行为变化必须开新版本文件); 同指纹重建 (bug 修复) 允许并记 rebuild_count.
    # R229 Op1: mismatch 分支升级为行为等价实证门 — 重构类指纹漂移 (文件 sha 变而
    # 行为不变) 在重叠窗口 canonical 行级比对逐值相等时自动放行并诚实披露;
    # 真实行为/数据变化必然行值不等 → 仍拒绝; force 逃生门与同指纹语义原样。
    new_fp = _file_sha256("src/screening/offensive/setups/btst_breakout.py")
    prior_manifest = table_dir / "manifest_v1.json"
    rebuild_count = 0
    prior_data: dict | None = None
    if prior_manifest.exists():
        prior_data = json.loads(prior_manifest.read_text(encoding="utf-8"))
        rebuild_count = int(prior_data.get("rebuild_count", 0)) + 1
    gate = evaluate_formula_change_gate(
        prior_data,
        _existing_table_path(table_dir),
        new_fp,
        table,
        force=args.rebuild_force,
    )
    if not gate.allowed:
        raise SystemExit(_formula_change_rejection_message(gate.rejection_reason))
    if gate.verdict is not None and gate.verdict.ok:
        print(
            f"  [guard] 指纹漂移经重叠窗口等价实证放行 "
            f"({gate.verdict.overlap_events} 行, prior manifest window)"
        )
    out = table_dir / "event_table_v1.parquet"
    try:
        table.to_parquet(out, index=False)
    except Exception:  # noqa: BLE001 - 无 pyarrow 退 csv.gz
        out = table_dir / "event_table_v1.csv.gz"
        table.to_csv(out, index=False, compression="gzip")

    print("[5/6] 公式钉住交叉验证 (vs panel 新代)…")
    xcheck = _cross_check_vs_panel(table)

    manifest = {
        "version": 1,
        "built_at": date.today().isoformat(),
        "git_sha": _git_sha(),
        "formula_fingerprint": {
            "btst_breakout_sha256": _file_sha256("src/screening/offensive/setups/btst_breakout.py"),
            "exit_policy_sha256": _file_sha256("src/screening/offensive/exit_policy.py"),
        },
        # R89: start 记录实际窗口起点 — R88 --start 后硬编码 WINDOW_A_START 会让
        # 非 2025-07 起点的表谎报窗口 (早期 manifest 曾记 start>end 的荒谬形态).
        "window": {"start": window_start, "end": end, "sessions": len(sessions)},
        "regime_missing_sessions": regime_missing,
        "regime_window": regime_window,
        "regime_input_fingerprint": regime_input_fingerprint,
        "funnel": funnel,
        "universe_audit": universe_audit,
        "zero_hit_days": zero_hit_day_audit(day_audit),
        "cross_check_vs_panel": xcheck,
        "rebuild_count": rebuild_count,
        **gate.manifest_fields,
        "rows": len(table),
        "artifact": out.name,
    }
    (table_dir / "manifest_v1.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[6/6] manifest 写入完成")
    print(json.dumps({k: manifest[k] for k in ("window", "funnel", "universe_audit", "zero_hit_days", "cross_check_vs_panel", "rows")}, ensure_ascii=False, indent=2))
    _finalize_build(args, out)


def _build_event(groups, by_day, sessions_cal, symbol, ts_code, s, signal_close, result, regime_label, auth_names, ind_name, hist_frame) -> dict:
    """单 hit 事件: 标志 + 前向路径 + 各退出策略 gross 收益 (合约腿 open→open)."""
    md = result.metadata or {}
    fwd = [d for d in sessions_cal if d > s][:FORWARD_SESSIONS]

    bars = []  # (open, close, pre_close) 按持有Session 1..15
    for d in fwd:
        day = by_day.get(d)
        r = None
        if day is not None:
            m = day[day["ts_code"] == ts_code]
            if not m.empty:
                r = m.iloc[0]
        bars.append((float(r["open"]), float(r["close"]), float(r["pre_close"])) if r is not None else (None, None, None))

    t1_open = bars[0][0] if bars else None
    t1_unbuyable = False
    if t1_open is not None and bars[0][2] and bars[0][2] > 0:
        cap = limit_up_cap_pct_for_ticker(symbol)
        limit_price = round(bars[0][2] * (1 + cap / 100), 2)
        t1_unbuyable = t1_open >= limit_price - 0.001
    fillable = t1_open is not None and not t1_unbuyable
    gap = (t1_open / signal_close - 1) if (t1_open and signal_close > 0) else None

    ev = {
        "symbol": symbol,
        "ts_code": ts_code,
        "signal_date": s,
        "regime": regime_label,
        "trigger_strength": float(result.trigger_strength),
        "board_score": md.get("board_score"),
        "low_vol_score": md.get("low_vol_score"),
        "squeeze_score": md.get("squeeze_score"),
        "volume_score": md.get("volume_score"),
        "range_score": md.get("range_score"),
        "energy_bonus": md.get("energy_bonus"),
        "signal_close": signal_close,
        "gap_t1_open": gap,
        "fillable": fillable,
        "t1_unbuyable": t1_unbuyable,
        "t1_missing_bar": t1_open is None,
        "degraded": bool(getattr(result, "degraded", False)),
        "industry_missing": ind_name is None,
        "industry_name": ind_name,
        "st_name": bool("ST" in (auth_names.get(ts_code) or "").upper()),
        "excluded_ticker": bool(is_excluded_ticker(symbol)),
        "price_ge_3": signal_close >= 3.0,
        "gate_blocked": regime_label in REGIME_GATE_BLOCK,
    }

    if not fillable:
        return ev
    entry = t1_open

    def fixed_open(k: int):
        """T+k 开盘; 缺 bar 顺延至 T+15 内下一可用开盘 (窗口末端 bars 可能不足 15)."""
        for j in range(k - 1, min(FORWARD_SESSIONS, len(bars))):
            if bars[j][0] is not None:
                return bars[j][0], j + 1
        return None

    for k in (3, 5, 8, 10):
        ex = fixed_open(k)
        ev[f"exit_open_t{k}"] = ex[0] if ex else None
        ev[f"exit_session_t{k}"] = ex[1] if ex else None
        ev[f"gross_ret_t{k}"] = (ex[0] / entry - 1) if ex else None
        close_k = bars[k - 1][1] if k - 1 < len(bars) else None
        ev[f"ret_close_anchor_t{k}"] = (close_k / entry - 1) if close_k else None

    # ratchet: 历史帧 + 前向 bar 拼成持仓评估帧 (生产同源: 全历史, entry 前 ≥14 TR)
    ext = ticker_frame(groups[ts_code], fwd[-1] if fwd else s)
    entry_idx = int((ext["date"].str.replace("-", "") <= s).sum())  # T+1 的 0-based 行号
    if entry_idx >= 14:
        rat = ratchet_replay(ext, entry_idx, entry)
        if rat is not None:
            idx, reason = rat
            opens = ext["open"].astype(float).tolist()
            ex_open = next((o for o in opens[idx : idx + FORWARD_SESSIONS] if o == o), None)
            if ex_open is not None and idx - entry_idx < FORWARD_SESSIONS:
                ev["ratchet_reason"] = reason
                ev["ratchet_exit_session"] = idx - entry_idx + 1
                ev["ratchet_gross_ret"] = ex_open / entry - 1
    return ev


def _cross_check_vs_panel(table: pd.DataFrame) -> dict:
    """公式代际交叉验证: 重放强度 vs panel 新代 (2026-08-09 后) 记录."""
    panel_path = Path("data/reports/setup_output_panel.jsonl")
    if not panel_path.exists():
        return {"status": "panel_missing"}
    recs = [json.loads(line) for line in panel_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    new_gen = [r for r in recs if str(r.get("logged_at", ""))[:10] >= "2026-08-09"]
    # R88 零重叠降级: 早期窗口表 (2022-24) 与生产 panel (2025+) 无任何重叠
    # 记录时, 全部记录会被误报 not_in_replay — 诚实降级 no_overlap。
    # 有重叠时 (生产常态) 分类行为与旧实现逐值一致 — 生产 panel 领先 raw
    # fetch 数日的更新记录仍按旧语义计 absent (表滞后 ≠ 重放分歧, 但该口径
    # 是冻结诊断语义, 本层不改判)。
    if len(table) and new_gen:
        t_min, t_max = str(table["signal_date"].min()), str(table["signal_date"].max())
        overlaps = any(
            t_min <= str(r.get("signal_date"))[:10].replace("-", "") <= t_max
            for r in new_gen
        )
        if not overlaps:
            return {"status": "no_overlap", "new_gen_records": len(new_gen),
                    "matched": 0, "mismatched": 0, "absent": 0, "details": []}
    matched = mismatched = absent = 0
    details = []
    for r in new_gen:
        key = (str(r.get("ticker")), str(r.get("signal_date"))[:10].replace("-", ""))
        m = table[(table["symbol"] == key[0]) & (table["signal_date"] == key[1])]
        if m.empty:
            absent += 1
            details.append({"ticker": key[0], "date": key[1], "status": "not_in_replay"})
            continue
        replay_ts = float(m.iloc[0]["trigger_strength"])
        panel_ts = float(r.get("trigger_strength") or 0)
        if abs(replay_ts - panel_ts) < 1e-6:
            matched += 1
        else:
            mismatched += 1
            details.append({"ticker": key[0], "date": key[1], "replay": replay_ts, "panel": panel_ts})
    return {"new_gen_records": len(new_gen), "matched": matched, "mismatched": mismatched, "absent": absent, "details": details[:12]}


if __name__ == "__main__":
    main()
