#!/usr/bin/env python3
"""龙虎榜日更续传 (R58 数据新鲜度工作线).

补齐 data/lhb_cache/ 从最新缓存会话到期望会话的缺口:
``pro.top_inst(trade_date=d)`` → ``YYYYMMDD.csv`` (复用 backtest_phase_b 的
缓存形状: trade_date,ts_code,exalter,buy,buy_rate,sell,sell_rate,net_buy,side,reason)。

与旧写入方 (_ensure_lhb_backfill) 的两点纪律分歧:
- 旧实现 ``except: pass`` 静默吞错 → lhb 自 2026-07-07 静默死亡 53 天无人知。
  本实现任何 API/IO 失败类型化退出 (rc=1, JSON ``{"ok": false, "code": ...}}``),
  绝不静默。
- 空返回日落**表头空文件**标记"已尝试" (恰等 LHB_MARKER_BYTES, 判定单一来源)
  — 追平边界 = 最近**真实数据**日 (R234): frontier marker 逐夜复探直到数据落地
  (发布晚到不再永久缺失), 历史 marker 被更晚真实数据定居后不回访 — 防追平窗
  卡死的原目的由 max(真实数据) 边界保持, marker 退为诚实披露 + 新鲜度仪表
  (数据感知) 的响亮信号。

幂等: 真实数据日文件零 API 调用跳过; frontier marker 每轮恰重探一次。限速:
相邻调用间 rate_sleep 秒。

用法 (uv run, 仓库根):
    uv run python scripts/fetch_lhb_daily.py
注入面: run_fetch() 的 fetch_fn 参数供 hermetic 测试 (零网络)。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CACHE_DIR = REPO_ROOT / "data" / "lhb_cache"
DEFAULT_CALENDAR = REPO_ROOT / "data" / "reports" / "trade_calendar.json"

LHB_COLUMNS = [
    "trade_date", "ts_code", "exalter", "buy", "buy_rate",
    "sell", "sell_rate", "net_buy", "side", "reason",
]

# 空 marker 恰等字节 (run_fetch 对空返回日落盘的『已尝试』标记) — 判定单一来源,
# sentinel 数据感知 (R234) 与复探语义共用, 两面永不分叉
LHB_MARKER_BYTES = (",".join(LHB_COLUMNS) + "\n").encode("utf-8")


def is_lhb_marker_file(path: Path) -> bool:
    """该文件是否为表头空 marker。size 快路径先行 (marker ~75B vs 真实 ~100KB)。"""
    try:
        if path.stat().st_size != len(LHB_MARKER_BYTES):
            return False
        return path.read_bytes() == LHB_MARKER_BYTES
    except OSError:
        return False


class LhbFetchError(RuntimeError):
    """类型化失败: code + 详情, CLI 转成 JSON + rc=1 (绝不静默吞)。"""

    def __init__(self, code: str, details: dict | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.details = details or {}


def load_calendar_sessions(calendar_path: Path) -> list[str]:
    """权威交易日历 → 排序会话列表 (YYYYMMDD 字符串)。缺失/畸形类型化拒绝。"""
    try:
        raw = json.loads(calendar_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise LhbFetchError("calendar_not_found", {"path": str(calendar_path)}) from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise LhbFetchError("calendar_unreadable", {"path": str(calendar_path)}) from exc
    if not isinstance(raw, list) or not raw or not all(
        isinstance(x, str) and len(x) == 8 and x.isdigit() for x in raw
    ):
        raise LhbFetchError("calendar_malformed", {"path": str(calendar_path)})
    return sorted(raw)


def expected_session(
    calendar_path: Path, today: str, *, include_today: bool = False
) -> str:
    """期望会话 = 今日之前的最近已完成交易日 (T-1 语义, 严格 < today)。

    默认 (include_today=False) 供仪表/手动晨间运行: 研究保证是「今晨睁眼有
    T-1 数据」; 续传只碰已完结会话。18:30 研究刷新显式传 include_today=True
    (R323 C1): R64 已实证当日龙虎榜 ~18:00 发布、决策截断 23:00 前合法入窗 —
    当日为交易日时以今日为期望; 当日为非交易日 (周末/假日) 回退最近已完成会话。
    空返回仍落表头空 marker 并被 R234 frontier 次夜复探, 不会永久缺失。
    """
    sessions = load_calendar_sessions(calendar_path)
    if include_today:
        covered = [s for s in sessions if s <= today]
    else:
        covered = [s for s in sessions if s < today]
    if not covered:
        raise LhbFetchError("no_session_before_today", {"today": today})
    expected = covered[-1]
    if sessions[-1] < today:
        # R57 同款语义: 日历过期 = 分类不可信 = 运维缺口, 响亮而非降级
        raise LhbFetchError(
            "calendar_stale", {"calendar_max": sessions[-1], "today": today}
        )
    return expected


def _cached_sessions(cache_dir: Path) -> set[str]:
    return {
        p.stem for p in cache_dir.glob("*.csv")
        if len(p.stem) == 8 and p.stem.isdigit()
    }


def run_fetch(
    *,
    cache_dir: Path,
    calendar_path: Path,
    today: str,
    fetch_fn,
    rate_sleep: float = 0.2,
    start: str | None = None,
    include_today: bool = False,
) -> dict:
    """续传主循环。fetch_fn(trade_date) -> DataFrame | None (hermetic 注入点)。

    start: 有界回补窗起点 (含) — 只补 [start, expected] 的缺口;
    None (默认) = 从最新缓存之后追平 (日更语义)。研究回补历史时用。
    返回摘要 dict; 失败抛 LhbFetchError (类型化, CLI 层转 JSON)。
    """
    if not (len(today) == 8 and today.isdigit()):
        raise LhbFetchError("invalid_today", {"today": today})
    if start is not None and not (len(start) == 8 and start.isdigit()):
        raise LhbFetchError("invalid_start", {"start": start})
    expected = expected_session(
        calendar_path, today, include_today=include_today
    )
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = _cached_sessions(cache_dir)
    # R234: 表头空 marker (已尝试标记) 不算数据 — marker 顶替真数据会让
    # 追平窗与新鲜度仪表两面同时失明。真实数据日才是追平边界与幂等基线。
    real = {s for s in cached
            if not is_lhb_marker_file(cache_dir / f"{s}.csv")}
    sessions = load_calendar_sessions(calendar_path)
    if start is None:
        # 日更追平语义 (R58; R234 修订): 边界 = 最近真实数据日 (非最新文件)。
        # frontier marker 计入缺口逐夜复探直到数据落地 (发布晚到 >22h 不再
        # 永久缺失); 历史 marker 已被更晚真实数据定居, 不回访。
        frontier = max(real, default="")
        missing = [s for s in sessions
                   if expected >= s > frontier and s not in real]
    else:
        # 有界回补窗 (R61): [start, expected] 内所有非真实数据会话 —
        # 缓存最晚位置无关 (回补既有缓存之前的历史正是本语义的存在理由);
        # 窗内 marker 同被复探 (显式回补即修复已知空洞)
        missing = [s for s in sessions
                   if start <= s <= expected and s not in real]
    fetched, empty_days = [], []
    for session in missing:
        try:
            frame = fetch_fn(session)
        except LhbFetchError:
            raise
        except Exception as exc:  # API/网络/限速故障: 类型化, 绝不静默
            raise LhbFetchError(
                "lhb_api_failed", {"session": session, "error": str(exc)[:200]}
            ) from exc
        target = cache_dir / f"{session}.csv"
        if frame is None or len(frame) == 0:
            # 空返回日: 落表头空文件标记已尝试, 续传窗口得以越过它
            pd.DataFrame(columns=LHB_COLUMNS).to_csv(target, index=False)
            empty_days.append(session)
        else:
            frame.to_csv(target, index=False)
            fetched.append(session)
        if rate_sleep > 0:
            time.sleep(rate_sleep)
    return {
        "expected_session": expected,
        "already_cached": max(cached, default="") ,
        "fetched": fetched,
        "empty_days": empty_days,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cache-dir", default=str(DEFAULT_CACHE_DIR))
    parser.add_argument("--calendar", default=str(DEFAULT_CALENDAR))
    parser.add_argument(
        "--today", default=time.strftime("%Y%m%d"),
        help="期望会话锚点 (YYYYMMDD, 默认今天; hermetic 注入)",
    )
    parser.add_argument("--rate-sleep", type=float, default=0.2)
    parser.add_argument("--start", default=None,
                        help="有界回补窗起点 (YYYYMMDD, 含); 默认从最新缓存追平")
    parser.add_argument(
        "--include-today", action="store_true",
        help="期望会话包含今日 (18:30 研究刷新用; 默认严格 T-1)",
    )
    args = parser.parse_args()

    from src.tools.tushare_api import _get_pro

    pro = _get_pro()
    try:
        summary = run_fetch(
            cache_dir=Path(args.cache_dir),
            calendar_path=Path(args.calendar),
            today=args.today,
            fetch_fn=lambda d: pro.top_inst(trade_date=d),
            rate_sleep=args.rate_sleep,
            start=args.start,
            include_today=args.include_today,
        )
    except LhbFetchError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "details": exc.details},
                         ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, **summary}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
