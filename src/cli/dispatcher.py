"""统一 CLI 分发器 — 集中管理所有早期命令入口。

设计目标:
- 100% 保留现有 CLI 行为 (不破坏任何现有 flag)
- 将 ``src/main.py`` ``__main__`` 块中约 340 行的 ``if "--xxx" in sys.argv`` 重复模式集中管理
- 早期分发 (early dispatch): 这些命令在 ``parse_cli_inputs`` 之前执行, 避免与
  ``argparse`` 的 required 校验冲突 (如 tickers)
- 每个 handler 返回 ``int`` (退出码) 或 ``None`` (不匹配)

使用::

    from src.cli.dispatcher import dispatch
    if __name__ == "__main__":
        rc = dispatch()
        if rc is not None:
            raise SystemExit(rc)
        # ... 走主 parser 流程

新增长期命令: 在 ``COMMAND_REGISTRY`` 注册 flag + handler 即可。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable

# BH-021 family: freshness 子命令此前吞掉所有 reports_dir 解析错误,
# 运维无法区分 "默认 reports/" vs "resolve_report_dir 失败回退默认"。
logger = logging.getLogger(__name__)

# 这些是早期分发的所有命令。每个 flag 在 ``COMMAND_REGISTRY`` 中
# 映射到一个 handler 函数。handler 签名: (argv: list[str]) -> int | None
#
# 返回 ``None`` 表示该 flag 不在 argv 中 (继续下一个候选)
# 返回 ``int`` 表示已执行命令, 直接返回该退出码


def _has_flag(argv: list[str], flag: str) -> bool:
    """检查 ``--flag`` 或 ``--flag=value`` 形式是否在 argv 中。"""
    if flag in argv:
        return True
    prefix = flag + "="
    return any(a.startswith(prefix) for a in argv)


def _get_kv(argv: list[str], prefix: str) -> str | None:
    """从 argv 中提取 ``--key=value`` 形式参数的值。"""
    for a in argv:
        if a.startswith(prefix + "="):
            return a.split("=", 1)[1]
    return None


def _next_arg(argv: list[str], flag: str) -> str | None:
    """获取 ``--flag VALUE`` 紧邻的下一个 argv (VALUE 不以 ``-`` 开头)。"""
    try:
        idx = argv.index(flag)
    except ValueError:
        return None
    if idx + 1 < len(argv) and not argv[idx + 1].startswith("-"):
        return argv[idx + 1]
    return None


def _parse_int(value: str | None, default: int) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except (ValueError, TypeError):
        return default


def _parse_float(value: str | None, default: float) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except (ValueError, TypeError):
        return default


def _normalize_date(value: str | None, default_today: bool = True) -> str:
    """将 ``YYYY-MM-DD`` 标准化为 ``YYYYMMDD``。"""
    if not value:
        return datetime.now().strftime("%Y%m%d") if default_today else ""
    if len(value) == 10 and value[4] == "-":
        return value.replace("-", "")
    return value


# ---- handler imports (延迟导入避免循环依赖) ----
def _resolve_preheat(argv: list[str]) -> int | None:
    from src.main import run_preheat

    if not _has_flag(argv, "--preheat"):
        return None
    trade_date = _get_kv(argv, "--preheat-date")
    tasks_raw = _get_kv(argv, "--preheat-tasks")
    tasks = [t.strip() for t in tasks_raw.split(",") if t.strip()] if tasks_raw else None
    if trade_date:
        trade_date = trade_date.strip().replace("-", "")
    force = "--force" in argv
    list_tasks = "--list-tasks" in argv
    return run_preheat(trade_date=trade_date, tasks=tasks, force=force, list_tasks=list_tasks)


def _resolve_daily_gainers(argv: list[str]) -> int | None:
    from src.main import run_daily_gainers_cli

    if "--daily-gainers" not in argv:
        return None
    return run_daily_gainers_cli()


def _resolve_macro(argv: list[str]) -> int | None:
    if "--macro" not in argv:
        return None
    from src.data.macro_data import run_macro_cli

    return run_macro_cli()


def _resolve_performance_report(argv: list[str]) -> int | None:
    from src.main import run_performance_report_cli

    if "--performance-report" not in argv:
        return None
    period_raw = _get_kv(argv, "--period")
    period = period_raw.strip().lower() if period_raw else "weekly"
    if period not in ("weekly", "monthly"):
        period = "weekly"
    end_date_raw = _get_kv(argv, "--pr-end-date")
    end_date = end_date_raw.strip().replace("-", "") if end_date_raw else None
    return run_performance_report_cli(period=period, end_date=end_date)


def _resolve_market_status(argv: list[str]) -> int | None:
    from src.main import run_market_status

    if "--market-status" not in argv:
        return None
    trade_date = _get_kv(argv, "--market-date") or datetime.now().strftime("%Y%m%d")
    if len(trade_date) == 10 and trade_date[4] == "-":
        trade_date = trade_date.replace("-", "")
    return run_market_status(trade_date)


def _resolve_pipeline(argv: list[str]) -> int | None:
    from src.main import run_pipeline_mode, run_screen_only_mode

    if "--pipeline" not in argv and "--screen-only" not in argv:
        return None
    parser = argparse.ArgumentParser(description="Institutional multi-strategy pipeline runner")
    parser.add_argument("--pipeline", action="store_true", help="运行全流水线模式")
    parser.add_argument("--screen-only", action="store_true", help="仅运行 Layer A + Layer B")
    parser.add_argument("--trade-date", required=True, help="交易日期 YYYYMMDD")
    args = parser.parse_args()
    if args.pipeline:
        return run_pipeline_mode(args.trade_date)
    if args.screen_only:
        return run_screen_only_mode(args.trade_date)
    return 1


def _resolve_industry_rotation(argv: list[str]) -> int | None:
    from src.main import run_industry_rotation

    if "--industry-rotation" not in argv:
        return None
    trade_date = _get_kv(argv, "--ir-date")
    top_n = _parse_int(_get_kv(argv, "--ir-top"), 5)
    bottom_n = _parse_int(_get_kv(argv, "--ir-bottom"), 3)
    return run_industry_rotation(trade_date, top_n=top_n, bottom_n=bottom_n)


def _resolve_tracking_summary(argv: list[str]) -> int | None:
    from src.main import run_tracking_summary

    if "--tracking-summary" not in argv:
        return None
    lookback = _parse_int(_get_kv(argv, "--tracking-lookback"), 30)
    return run_tracking_summary(lookback_days=lookback)


def _resolve_export_pdf(argv: list[str]) -> int | None:
    from src.main import run_export_pdf

    if "--export-pdf" not in argv:
        return None
    trade_date_raw = _get_kv(argv, "--pdf-date")
    trade_date = trade_date_raw.strip().replace("-", "") if trade_date_raw else None
    output = _get_kv(argv, "--pdf-output")
    output = output.strip() if output else None
    return run_export_pdf(trade_date=trade_date, output_path=output)


def _resolve_attribution_daily(argv: list[str]) -> int | None:
    from src.main import run_attribution_daily

    if "--attribution-daily" not in argv:
        return None
    trade_date = _normalize_date(_get_kv(argv, "--date"))
    positions_raw = _get_kv(argv, "--positions")
    positions_path = Path(positions_raw).expanduser() if positions_raw else None
    return run_attribution_daily(trade_date, positions_path=positions_path)


def _resolve_factor_ic(argv: list[str]) -> int | None:
    if "--factor-ic" not in argv:
        return None
    lookback = _parse_int(_get_kv(argv, "--ic-lookback"), 30)
    method_raw = _get_kv(argv, "--ic-method")
    method = method_raw.strip().lower() if method_raw else "spearman"
    from src.research.factor_ic_analysis import run_factor_ic

    return run_factor_ic(lookback_days=lookback, method=method)


def _resolve_rebalance(argv: list[str]) -> int | None:
    from src.main import run_rebalance

    if "--rebalance" not in argv:
        return None
    positions_raw = _get_kv(argv, "--positions-path") or _get_kv(argv, "--positions")
    positions_path = Path(positions_raw).expanduser() if positions_raw else None
    drift = _parse_float(_get_kv(argv, "--drift-threshold"), 0.05)
    return run_rebalance(positions_path=positions_path, drift_threshold=drift)


def _resolve_conditional_orders(argv: list[str]) -> int | None:
    if "--conditional-orders" not in argv:
        return None
    top_n = _parse_int(_get_kv(argv, "--top-n"), 20)
    atr_period = _parse_int(_get_kv(argv, "--atr-period"), 14)
    lookback = _parse_int(_get_kv(argv, "--co-lookback"), 60)
    from src.screening.conditional_order_advisor import run_conditional_orders_cli

    return run_conditional_orders_cli(
        top_n=top_n,
        atr_period=atr_period,
        lookback_sessions=lookback,
    )


def _resolve_push_test(argv: list[str]) -> int | None:
    from src.main import run_push_test

    if "--push-test" not in argv:
        return None
    channel = _get_kv(argv, "--channel")
    if channel:
        channel = channel.strip()
    else:
        channel = _next_arg(argv, "--channel")
    config_raw = _get_kv(argv, "--push-config")
    config_path = Path(config_raw).expanduser() if config_raw else None
    init = "--init" in argv
    return run_push_test(channel=channel, config_path=config_path, init=init)


def _resolve_winrate_dashboard(argv: list[str]) -> int | None:
    from src.main import run_winrate_dashboard

    if "--winrate-dashboard" not in argv:
        return None
    lookback = _parse_int(_get_kv(argv, "--winrate-lookback"), 30)
    return run_winrate_dashboard(lookback_days=lookback)


def _resolve_verify_recommendations(argv: list[str]) -> int | None:
    """P3-1 推荐闭环验证 — 自动回测每日推荐实际收益。

    Args:
        argv: 完整 CLI 参数列表
        支持: --verify-recommendations, --verify-lookback=<N>, --verify-detail
    """
    from src.main import run_verify_recommendations

    if "--verify-recommendations" not in argv:
        return None
    lookback = _parse_int(_get_kv(argv, "--verify-lookback"), 30)
    detail = "--verify-detail" in argv
    return run_verify_recommendations(lookback_days=lookback, include_detail=detail)


def _resolve_industry_cross_picks(argv: list[str]) -> int | None:
    """P3-3 行业 + 个股交叉选择 — 强势行业 Top N + 行业最优个股。"""
    from src.main import run_industry_cross_picks

    if "--cross-picks" not in argv:
        return None
    trade_date = _get_kv(argv, "--cp-date")
    top_ind = _parse_int(_get_kv(argv, "--cp-top-industries"), 5)
    picks = _parse_int(_get_kv(argv, "--cp-picks-per-industry"), 3)
    return run_industry_cross_picks(
        trade_date=trade_date,
        top_industries=top_ind,
        picks_per_industry=picks,
    )


def _resolve_portfolio_builder(argv: list[str]) -> int | None:
    """P3-4 推荐组合构建器 — Top N 推荐 → 优化权重组合。"""
    from src.main import run_portfolio_builder

    if "--build-portfolio" not in argv:
        return None
    trade_date = _get_kv(argv, "--pf-date")
    top_n = _parse_int(_get_kv(argv, "--pf-top-n"), 10)
    pos_cap = _parse_float(_get_kv(argv, "--pf-position-cap"), 0.20)
    ind_cap = _parse_float(_get_kv(argv, "--pf-industry-cap"), 0.30)
    return run_portfolio_builder(
        trade_date=trade_date,
        top_n=top_n,
        position_cap=pos_cap,
        industry_cap=ind_cap,
    )


def _resolve_weight_calibration(argv: list[str]) -> int | None:
    """P3-2 策略动态权重校准 — 基于因子 IC 自动调权。"""
    from src.main import run_weight_calibration

    if "--calibrate-weights" not in argv:
        return None
    lookback = _parse_int(_get_kv(argv, "--calibrate-lookback"), 30)
    return run_weight_calibration(lookback_days=lookback)


def _resolve_stock_detail(argv: list[str]) -> int | None:
    if not _has_flag(argv, "--stock-detail"):
        return None
    # 支持 ``--stock-detail=300750`` 或 ``--stock-detail 300750`` 两种形式
    ticker = _get_kv(argv, "--stock-detail")
    if ticker is None:
        ticker = _next_arg(argv, "--stock-detail")
    if not ticker:
        from colorama import Fore, Style

        print(f"{Fore.RED}[StockDetail] 用法: --stock-detail 300750 [--sd-date YYYYMMDD]" f"{Style.RESET_ALL}")
        return 1
    trade_date = _get_kv(argv, "--sd-date")
    if trade_date:
        trade_date = trade_date.strip()
    from src.screening.stock_detail import run_stock_detail_cli

    return run_stock_detail_cli(ticker, trade_date=trade_date)


def _resolve_custom_weights(argv: list[str]) -> int | None:
    from src.main import run_custom_weights

    if "--custom-weights" not in argv:
        return None
    trend = _parse_float(_get_kv(argv, "--trend"), 0.25)
    mr = _parse_float(_get_kv(argv, "--mean-reversion"), 0.25)
    fund = _parse_float(_get_kv(argv, "--fundamental"), 0.25)
    es = _parse_float(_get_kv(argv, "--event-sentiment"), 0.25)
    top_n = _parse_int(_get_kv(argv, "--top-n"), 10)
    trade_date_raw = _get_kv(argv, "--trade-date")
    trade_date = trade_date_raw.strip() or None if trade_date_raw else None
    return run_custom_weights(
        trend=trend,
        mean_reversion=mr,
        fundamental=fund,
        event_sentiment=es,
        top_n=top_n,
        trade_date=trade_date,
    )


def _resolve_compare(argv: list[str]) -> int | None:
    if not (_has_flag(argv, "--compare")):
        return None
    tickers_arg = _get_kv(argv, "--compare") or _next_arg(argv, "--compare")
    if not tickers_arg:
        from colorama import Fore, Style

        print(f"{Fore.RED}[Compare] 用法: --compare 300750,600519,000001 " f"[--metrics trend_score,score_b] [--no-radar]{Style.RESET_ALL}")
        return 1
    metrics_arg = _get_kv(argv, "--metrics")
    no_radar = "--no-radar" in argv
    from src.screening.compare_tool import run_compare_cli

    return run_compare_cli(
        tickers_arg=tickers_arg,
        metrics_arg=metrics_arg,
        show_radar=not no_radar,
    )


def _resolve_watchlist(argv: list[str]) -> int | None:
    from src.main import (
        run_watchlist_add,
        run_watchlist_list,
        run_watchlist_remove,
        run_watchlist_status,
    )

    flags = ("--watchlist-add", "--watchlist-remove", "--watchlist-list", "--watchlist-status")
    if not any(f in argv for f in flags):
        return None
    parser = argparse.ArgumentParser(description="Watchlist management (P0-5)")
    parser.add_argument("--watchlist-add", type=str, default=None, metavar="TICKER", help="添加标的到自选池")
    parser.add_argument("--watchlist-remove", type=str, default=None, metavar="TICKER", help="从自选池移除标的")
    parser.add_argument("--watchlist-list", action="store_true", help="列出自选池所有标的")
    parser.add_argument("--watchlist-status", action="store_true", help="展示自选池最新评分 + 信号")
    parser.add_argument("--name", type=str, default="", help="标的名称 (与 --watchlist-add 配合)")
    parser.add_argument("--tags", type=str, nargs="*", default=None, help="标签列表 (空格分隔)")
    parser.add_argument("--note", type=str, default="", help="备注 (可选)")
    parser.add_argument("--filter-tag", type=str, default=None, help="--watchlist-list 时按标签过滤")
    args, _ = parser.parse_known_args()

    if args.watchlist_add:
        return run_watchlist_add(
            ticker=args.watchlist_add,
            name=args.name,
            tags=list(args.tags) if args.tags else None,
            note=args.note,
        )
    if args.watchlist_remove:
        return run_watchlist_remove(args.watchlist_remove)
    if args.watchlist_list:
        return run_watchlist_list(tag=args.filter_tag)
    if args.watchlist_status:
        return run_watchlist_status()
    return None


def _resolve_daily_brief(argv: list[str]) -> int | None:
    """``--daily-brief`` — 盘前 5 分钟「今日 Top 3 决策卡」(P0-7)。

    早期分发 — 不走主 parser, 避免 ``--tickers required`` 冲突。
    """
    if "--daily-brief" not in argv:
        return None
    from src.cli.daily_brief import run_daily_brief

    return run_daily_brief()


def _resolve_why_not(argv: list[str]) -> int | None:
    """``--why-not <ticker>`` — 反事实解释 (P0-8)。

    早期分发 — 不走主 parser, 避免 ``--tickers required`` 冲突。
    支持 ``--why-not=000001`` 和 ``--why-not 000001`` 两种形式。
    """
    ticker = _get_kv(argv, "--why-not") or _next_arg(argv, "--why-not")
    if ticker is None:
        return None
    from src.cli.why_not import run_why_not

    return run_why_not(ticker)


def _resolve_explain(argv: list[str]) -> int | None:
    """``--explain <ticker>`` — 单票推荐解释 (R20.14 修复, 避免主 parser ``--tickers required`` 冲突)。

    早期分发 — 不走主 parser。
    """
    ticker = _get_kv(argv, "--explain") or _next_arg(argv, "--explain")
    if ticker is None:
        return None
    from src.main import run_explain

    return run_explain(ticker)


def _resolve_export_conditional_orders(argv: list[str]) -> int | None:
    """``--export-conditional-orders [--broker=huatai|gtja|ths] [--nav=N]`` — 导出券商条件单格式 (P1-13)。

    NS-15(2): ``--nav=N`` 提供总资产 (元) 时, 按等权公式 ``compute_equal_weight_quantities``
    计算每票委托手数 (向下取整到 1 手 = 100 股); 缺省所有票用 ``DEFAULT_QUANTITY=100``。
    """
    if "--export-conditional-orders" not in argv:
        return None
    broker_raw = _get_kv(argv, "--broker")
    broker = broker_raw.strip().lower() if broker_raw else "huatai"
    nav_raw = _get_kv(argv, "--nav")
    nav: float | None = None
    if nav_raw:
        try:
            nav = float(nav_raw)
        except ValueError:
            nav = None
    from src.screening.conditional_order_export import run_export_conditional_orders_cli

    return run_export_conditional_orders_cli(broker=broker, nav=nav)


def _resolve_weekly_report(argv: list[str]) -> int | None:
    """``--weekly-report`` — P2-10 组合体检周报推送。

    支持 ``--start-date`` / ``--end-date`` (缺省本周一/五), ``--channel`` (缺省 wecom)。
    """
    if "--weekly-report" not in argv:
        return None
    from src.notification.weekly_report import push_weekly_report

    start_date = _get_kv(argv, "--start-date")
    end_date = _get_kv(argv, "--end-date")
    channel = _get_kv(argv, "--channel") or "wecom"
    positions_raw = _get_kv(argv, "--positions")
    positions_path = Path(positions_raw).expanduser() if positions_raw else None
    config_raw = _get_kv(argv, "--push-config")
    config_path = Path(config_raw).expanduser() if config_raw else None

    return push_weekly_report(
        start_date=start_date.strip().replace("-", "") if start_date else None,
        end_date=end_date.strip().replace("-", "") if end_date else None,
        channel=channel.strip(),
        positions_path=positions_path,
        config_path=config_path,
    )


def _resolve_data_quality_audit(argv: list[str]) -> int | None:
    """``--data-quality-audit`` — P0-10 推荐标的的数据完整性审计。

    支持 ``--top-n`` (缺省 10) 和 ``--threshold`` (缺省 0.6)。
    """
    if "--data-quality-audit" not in argv:
        return None
    top_n = _parse_int(_get_kv(argv, "--top-n"), 10)
    threshold = _parse_float(_get_kv(argv, "--threshold"), 0.6)
    from src.screening.data_quality_audit import run_data_quality_audit

    return run_data_quality_audit(top_n=top_n, threshold=threshold)


def _resolve_confidence_calibration(argv: list[str]) -> int | None:
    """``--confidence-calibration`` — P0-9 score 校准为历史命中率/预期收益。

    支持 ``--top-n`` (缺省 10) 和 ``--lookback`` (缺省 60)。
    """
    if "--confidence-calibration" not in argv:
        return None
    top_n = _parse_int(_get_kv(argv, "--top-n"), 10)
    lookback = _parse_int(_get_kv(argv, "--lookback"), 60)
    from src.screening.confidence_calibration import run_confidence_calibration

    return run_confidence_calibration(top_n=top_n, lookback_days=lookback)


def _resolve_conviction_ranking(argv: list[str]) -> int | None:
    """``--conviction-ranking`` — P0-11 综合信心排名 (Score + 连续 + 质量 + 校准)。

    支持 ``--top-n`` (缺省 10) 和 ``--lookback`` (缺省 60)。
    可调权重: ``--score-weight`` / ``--consecutive-weight`` / ``--quality-weight`` / ``--calibration-weight``
    (缺省 0.40 / 0.20 / 0.20 / 0.20, 和须为 1.0 ± 0.01)。
    """
    if "--conviction-ranking" not in argv:
        return None
    top_n = _parse_int(_get_kv(argv, "--top-n"), 10)
    lookback = _parse_int(_get_kv(argv, "--lookback"), 60)
    score_w = _parse_float(_get_kv(argv, "--score-weight"), 0.40)
    consec_w = _parse_float(_get_kv(argv, "--consecutive-weight"), 0.20)
    quality_w = _parse_float(_get_kv(argv, "--quality-weight"), 0.20)
    calib_w = _parse_float(_get_kv(argv, "--calibration-weight"), 0.20)

    weights = {
        "score": score_w,
        "consecutive": consec_w,
        "quality": quality_w,
        "calibration": calib_w,
    }
    total = sum(weights.values())
    if not (0.99 <= total <= 1.01):
        print(
            f"Error: weights must sum to 1.0 (got {total:.3f} = " f"{score_w} + {consec_w} + {quality_w} + {calib_w}). " f"Adjust --score-weight / --consecutive-weight / --quality-weight / --calibration-weight.",
            file=sys.stderr,
        )
        return 2  # CLI 错误退出码

    from src.screening.conviction_ranking import run_conviction_ranking

    return run_conviction_ranking(top_n=top_n, lookback_days=lookback, weights=weights)


def _resolve_top(argv: list[str]) -> int | None:
    """``--top [N] [filter flags]`` — 显示最近一次 ``--auto`` 运行的 Top N 推荐 (无需重跑)。

    过滤参数直接追加到 --top 之后:
      --industry=电子        申万行业 (子串匹配)
      --min-score=0.5        最低 score_b
      --max-score=0.8        最高 score_b
      --min-market-cap=100e8 最低市值 (元)
      --max-market-cap=500e8 最高市值 (元)
      --exclude-st           排除 ST/*ST
      --min-consecutive=2    最低连续推荐天数
      --ticker=000001        精确匹配 ticker
      --name-contains=银行    名称包含子串
    """
    if "--top" not in argv:
        return None
    from src.main import run_top

    # Parse optional N: --top 20 or --top=20
    top_n = 10
    idx = argv.index("--top")
    if idx + 1 < len(argv) and argv[idx + 1].isdigit():
        top_n = int(argv[idx + 1])
    else:
        for a in argv:
            if a.startswith("--top="):
                val = a.split("=", 1)[1]
                if val.isdigit():
                    top_n = int(val)
    # ALPHA-R20.9: --top 0 silently returns empty; clamp to 1 with a warning.
    if top_n < 1:
        print(f"[Top] --top N 必须 >= 1, 收到 {top_n}, 已调整为 1")
        top_n = 1

    # Parse filter parameters
    filters: dict = {}
    filter_keys = {
        "--industry": "industry",
        "--min-score": "min_score",
        "--max-score": "max_score",
        "--min-market-cap": "min_market_cap",
        "--max-market-cap": "max_market_cap",
        "--min-consecutive": "min_consecutive",
        "--ticker": "ticker",
        "--name-contains": "name_contains",
    }
    for flag, key in filter_keys.items():
        val = _get_kv(argv, flag)
        if val is not None:
            # Convert numeric filters
            if key in ("min_score", "max_score", "min_market_cap", "max_market_cap"):
                try:
                    filters[key] = float(val)
                except ValueError:
                    pass
            elif key == "min_consecutive":
                try:
                    filters[key] = int(val)
                except ValueError:
                    pass
            else:
                filters[key] = val

    if "--exclude-st" in argv:
        filters["exclude_st"] = True

    # v3 (2026-08-16): --legend 打印 --auto 候选表全量图例后退出 (日常输出只留一行提示)。
    if "--legend" in argv:
        from src.main import _print_table_legend_full

        _print_table_legend_full()
        return 0

    return run_top(top_n=top_n, filters=filters or None)


# 命令注册表: flag -> handler function
# 顺序敏感 — 越靠前越先匹配。``--auto`` 走主 parser (它本来 require_tickers=False)


def _resolve_check_freshness(argv: list[str]) -> int | None:
    """P6-1 data freshness check. Supports --trade-date."""
    if "--check-freshness" not in argv:
        return None
    trade_date = _get_kv(argv, "--trade-date") or ""
    if not trade_date:
        from datetime import date

        trade_date = date.today().strftime("%Y%m%d")
    from src.screening.data_freshness_guard import (
        _render_freshness_summary,
        check_data_freshness,
    )

    reports_dir = None
    try:
        from src.screening.consecutive_recommendation import resolve_report_dir

        reports_dir = resolve_report_dir()
    except Exception as exc:
        # BH-021 family: reports_dir 解析失败时静默回退 None, 运维无法区分
        # "用默认目录" vs "resolve_report_dir 抛异常"。
        logger.debug("dispatcher: resolve_report_dir 失败, 回退默认 reports 目录: %s", exc)
    report = check_data_freshness(trade_date=trade_date, reports_dir=reports_dir)
    print(_render_freshness_summary(report["fresh"], report["warnings"]))
    return 0


def _resolve_daily_delta(argv: list[str]) -> int | None:
    """P6-2 daily recommendation delta. Supports --top-n, --delta-lookback."""
    if "--daily-delta" not in argv:
        return None
    top_n = _parse_int(_get_kv(argv, "--top-n"), 20)
    lookback = _parse_int(_get_kv(argv, "--delta-lookback"), 5)
    from src.screening.daily_delta import compute_daily_delta, render_daily_delta

    delta = compute_daily_delta(top_n=top_n, lookback_days=lookback)
    print(render_daily_delta(delta))
    return 0


def _resolve_signal_consistency(argv: list[str]) -> int | None:
    """P7-1 signal consistency cross-check. Supports --top-n."""
    if "--signal-consistency" not in argv:
        return None
    top_n = _parse_int(_get_kv(argv, "--top-n"), 20)
    from src.screening.signal_consistency import run_consistency_check

    return run_consistency_check(top_n=top_n)


def _resolve_dynamic_threshold(argv: list[str]) -> int | None:
    """P7-2 dynamic recommendation threshold. Supports --lookback, --target-hit-rate."""
    if "--dynamic-threshold" not in argv:
        return None
    from src.screening.dynamic_threshold import run_dynamic_threshold

    return run_dynamic_threshold(argv)


def _resolve_decision_flow(argv: list[str]) -> int | None:
    """P8-1 one-command decision flow. Supports --top-n, --lookback."""
    if "--decision-flow" not in argv:
        return None
    top_n = _parse_int(_get_kv(argv, "--top-n"), 10)
    lookback = _parse_int(_get_kv(argv, "--lookback"), 30)
    from src.screening.decision_flow import run_decision_flow

    run_decision_flow(top_n=top_n, lookback_days=lookback)
    return 0


def _resolve_outlier_detect(argv: list[str]) -> int | None:
    """P8-2 outlier detection. Supports --top-n, --threshold."""
    if "--outlier-detect" not in argv:
        return None
    from src.screening.outlier_detect import run_outlier_detect

    return run_outlier_detect(argv)


def _resolve_expected_returns(argv: list[str]) -> int | None:
    """P9-1 expected return estimation. Uses historical calibration."""
    if "--expected-returns" not in argv:
        return None
    top_n = _parse_int(_get_kv(argv, "--top-n"), 20)
    lookback = _parse_int(_get_kv(argv, "--lookback"), 60)
    from src.screening.consecutive_recommendation import resolve_report_dir
    from src.screening.consecutive_recommendation import load_tracking_history
    from src.screening.data_quality_audit import _find_latest_report
    from src.screening.expected_return import (
        compute_expected_returns,
        render_expected_returns,
    )
    from src.utils.display import Fore, Style

    reports_dir = resolve_report_dir()
    report_path = _find_latest_report(reports_dir)
    if report_path is None:
        print(f"{Fore.RED}No auto_screening report found. Run --auto first.{Style.RESET_ALL}")
        return 1
    import json

    try:
        payload = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        print(f"{Fore.RED}Latest auto_screening report is unreadable.{Style.RESET_ALL}")
        return 1
    recs = list(payload.get("recommendations") or [])[:top_n]
    if not recs:
        print(f"{Fore.RED}No recommendations found.{Style.RESET_ALL}")
        return 1
    trade_date = str(payload.get("date") or "")
    model_version = str(payload.get("model_version") or "")
    history_records = load_tracking_history(reports_dir)
    report = compute_expected_returns(
        recommendations=recs,
        as_of=trade_date,
        model_version=model_version,
        history_records=history_records,
        lookback_days=lookback,
    )
    print(render_expected_returns(report))
    return 0


def _resolve_signal_momentum(argv: list[str]) -> int | None:
    """P10-1 signal momentum scoring. Tracks score_b trajectory over time."""
    if "--signal-momentum" not in argv:
        return None
    from src.screening.signal_momentum import run_signal_momentum

    return run_signal_momentum(argv)


def _resolve_sector_strength(argv: list[str]) -> int | None:
    """P10-2 sector rotation weighting. Shows sector momentum for recommendations."""
    if "--sector-strength" not in argv:
        return None
    from src.screening.sector_strength import run_sector_strength

    return run_sector_strength(argv)


def _resolve_composite_score(argv: list[str]) -> int | None:
    """P11-1 composite confidence score. Unified score combining all signals."""
    if "--composite-score" not in argv:
        return None
    from src.screening.composite_score import run_composite_score

    return run_composite_score(argv)


def _resolve_volume_confirm(argv: list[str]) -> int | None:
    """P11-2 volume-price confirmation. Checks if volume supports price moves."""
    if "--volume-confirm" not in argv:
        return None
    from src.screening.volume_confirmation import run_volume_confirm

    return run_volume_confirm(argv)


def _resolve_trend_resonance(argv: list[str]) -> int | None:
    """P14-1 multi-timeframe trend resonance. Checks 5d/20d/60d alignment."""
    if "--trend-resonance" not in argv:
        return None
    from src.screening.trend_resonance import run_trend_resonance

    return run_trend_resonance(argv)


def _resolve_position_check(argv: list[str]) -> int | None:
    """P15-1 position health check. Monitors held stocks for sell signals."""
    if "--position-check" not in argv:
        return None
    from src.screening.position_health import run_position_check

    return run_position_check(argv)


def _resolve_strategy_report(argv: list[str]) -> int | None:
    """P15-2 strategy performance report. Shows which strategies are working."""
    if "--strategy-report" not in argv:
        return None
    from src.screening.strategy_report import run_strategy_report

    return run_strategy_report(argv)


def _resolve_top_picks(argv: list[str]) -> int | None:
    """P12-2 one-command top picks. Shows today's best buys."""
    if "--top-picks" not in argv:
        return None
    count = _parse_int(_get_kv(argv, "--count"), 5)
    lookback = _parse_int(_get_kv(argv, "--lookback"), 5)
    profit_aware = "--profit-aware" in argv  # C273: opt-in empirical-winrate ranking (backtested 47%→62%)
    from src.screening.top_picks import run_top_picks

    return run_top_picks(count=count, lookback_days=lookback, profit_aware=profit_aware)


def _resolve_top_setups(argv: list[str]) -> int | None:
    """Phase 1 凸性 setup 检测器 (进攻型 alpha, shadow 模式)。
    ⚠ SHADOW: setup 未经验证 (Phase 0 IS/OOS), 仅供观察。
    完整使用需先 backfill 资金流 + 跑 Phase 0 build_distribution。
    """
    if "--top-setups" not in argv:
        return None
    from colorama import Fore, Style

    from src.screening.consecutive_recommendation import resolve_report_dir
    from src.screening.data_quality_audit import _find_latest_report

    # 最新报告
    report_dir = resolve_report_dir()
    latest_path = _find_latest_report(report_dir)
    if latest_path is None:
        print(f"{Fore.RED}[TopSetups] 未找到 auto_screening 报告。请先运行 --auto{Style.RESET_ALL}")
        return 1

    import json

    with open(latest_path, encoding="utf-8") as f:
        report = json.loads(f.read())
    recs = report.get("recommendations", [])
    trade_date = str(report.get("date", ""))
    if not recs:
        print(f"{Fore.YELLOW}[TopSetups] 最新报告无推荐, 跳过 setup 检测{Style.RESET_ALL}")
        return 0

    tickers = [str(r.get("ticker", "")) for r in recs[:30]]  # 扫前 30 (性能)

    # 构造每 ticker 的 context (从报告字段 + 资金流 store 若有)
    from src.screening.offensive.data.fund_flow_store import FundFlowStore

    store = FundFlowStore(cache_dir="data/fund_flow_cache/")
    context_by_ticker: dict[str, dict] = {}
    for rec in recs[:30]:
        t = str(rec.get("ticker", ""))
        if not t:
            continue
        # 资金流历史 (若 backfill 过)
        flow_records = store.get_range(t, "20230101", trade_date) if trade_date else []
        context_by_ticker[t] = {
            "fund_flow_records": flow_records,
            "industry_day_pct": float(rec.get("industry_pct_change", 0.0) or 0.0),
            "industry_2d_pct": float(rec.get("industry_2d_pct", 0.0) or 0.0),
            "industry_net_flow": float(rec.get("industry_net_flow", 0.0) or 0.0),
            "stock_today_pct": float(rec.get("pct_change", 0.0) or 0.0),
        }

    # 分布 lookup: Phase 0 产出前为空 → run_top_setups 会过滤掉无分布的命中
    # (shadow 模式诚实: 没验证过的 setup 不输出 Kelly 仓位)
    from src.screening.offensive.top_setups import run_top_setups, render_top_setups

    distribution_lookup: dict = {}  # TODO Phase 0: 用 evaluate_setup 产出填充

    market_temp_inputs = {
        "n_limit_up": int(report.get("market_state", {}).get("limit_up_count", 0) or 0),
        "n_total": int(report.get("layer_a_count", 3000) or 3000),
        "turnover_ratio": 1.0,
    }

    picks = run_top_setups(
        tickers=tickers,
        trade_date=trade_date,
        context_by_ticker=context_by_ticker,
        distribution_lookup=distribution_lookup,
        market_temp_inputs=market_temp_inputs,
        top_n=10,
        shadow=True,  # 强制 shadow (Phase 0 未跑)
    )
    print(render_top_setups(picks, trade_date or "????????"))

    # 若无 picks (分布未填充), 额外提示下一步
    if not picks:
        print(f"{Fore.CYAN}下一步:{Style.RESET_ALL}")
        print("  1. backfill 资金流: 循环 fetch_individual_fund_flow + store.save")
        print("  2. 跑 Phase 0: scripts/setup_research.py evaluate_setup() 产 distribution_lookup")
        print("  3. 把分布填回本命令的 distribution_lookup → 自动出 Kelly picks")
    return 0


def _cached_daily_action_market_bar(cache, trade_date):
    """Read an exact cached bar, deriving execution-state fields from authority facts.

    price_cache 不持久化 limit_up/limit_down/suspended, 但三者可由权威事实推导:
    - 涨跌停价 = 前收 × (1 ± 板块真实幅度), 按交易所规则四舍五入到 0.01 元
      (Decimal ROUND_HALF_UP); 无前收行 (缓存首行) 时保持 None → fail-closed.
    - suspended=False: 当日存在真实 bar ⇒ 当日有成交 ⇒ 未停牌.
    此前三字段恒为 None → classify_open_fill 一律 UNKNOWN_QUEUE → v2 ledger 自部署
    起 100% 计划被 skip (entry_queue_unknown), 从未成交一笔.
    已知边界: 除权日的真实涨停锚是除权基准价而非原始前收 (~每年 1 天/票), 此时
    推导的涨跌停带偏宽, 一字板可能被误判为可成交 — 概率极低且方向可接受.
    """
    import math
    from decimal import ROUND_HALF_UP, Decimal

    import pandas as pd

    from src.screening.offensive.daily_action_service import MarketBar
    from src.tools.ashare_board_utils import limit_up_cap_pct_for_ticker

    if not cache.exists():
        return None
    frame = pd.read_csv(cache).reset_index(drop=True)
    dates = pd.to_datetime(frame.get("date"), format="mixed", errors="coerce").dt.date
    matched = frame.index[dates == trade_date]
    if len(matched) != 1:
        return None
    pos = int(matched[0])
    row = frame.iloc[pos]

    def positive(name):
        if name not in row or pd.isna(row[name]):
            return None
        value = float(row[name])
        return value if value > 0 else None

    suspended = None
    if "suspended" in row and pd.notna(row["suspended"]):
        raw = row["suspended"]
        if isinstance(raw, bool) or raw in (0, 1):
            suspended = bool(raw)
    if suspended is None:
        suspended = False  # 当日存在真实 bar ⇒ 当日有成交 ⇒ 未停牌

    limit_up = positive("limit_up")
    limit_down = positive("limit_down")
    if (limit_up is None or limit_down is None) and pos > 0:
        try:
            prev_close = float(frame.iloc[pos - 1]["close"])
        except (TypeError, ValueError, KeyError):
            prev_close = float("nan")
        if math.isfinite(prev_close) and prev_close > 0:
            cap = Decimal(str(limit_up_cap_pct_for_ticker(cache.stem) / 100.0))
            base = Decimal(str(prev_close))
            tick = Decimal("0.01")
            limit_up = float(
                (base * (1 + cap)).quantize(tick, rounding=ROUND_HALF_UP)
            )
            limit_down = float(
                (base * (1 - cap)).quantize(tick, rounding=ROUND_HALF_UP)
            )
    return MarketBar(
        positive("open"),
        positive("close"),
        limit_down,
        limit_up,
        suspended,
        positive("high"),
        positive("low"),
    )


def _entry_window_block_reason(signal_date, open_sessions) -> str | None:
    """入场窗口护栏: 计划按入场日开盘价成交, 当前时刻走过入场日 09:30 后,
    再创建的计划会按"现实不可执行"的今日开盘记账 — 返回阻断原因, 否则 None."""

    from datetime import time as _time

    from src.screening.offensive.daily_action import _current_cn_datetime

    later = [s for s in open_sessions if s > signal_date]
    if not later:
        return None  # 前向日历不足由 calendar_unavailable 路径披露
    entry_date = min(later)
    now = _current_cn_datetime()
    if (now.date() > entry_date) or (
        now.date() == entry_date and now.time() >= _time(9, 30)
    ):
        return "entry_window_missed"
    return None


def _latest_daily_action_attempt_reasons(reports_dir, signal_date) -> tuple[str, ...]:
    """Best-effort: reasons recorded by the newest readiness attempt for ``signal_date``.

    When the canonical manifest is missing, the degraded attempt left by the
    last ``--auto`` run is the only operator-visible record of *why* the
    publish failed. Diagnostics must never block rendering: any read/parse
    failure yields an empty tuple.
    """
    import json

    try:
        attempts = sorted(
            Path(reports_dir).glob(
                f"daily_action_readiness_attempt_{signal_date.strftime('%Y%m%d')}_*.json"
            ),
            key=lambda path: path.stat().st_mtime,
        )
        if not attempts:
            return ()
        payload = json.loads(attempts[-1].read_text(encoding="utf-8"))
        reasons = payload.get("reasons")
        if isinstance(reasons, list):
            return tuple(str(reason) for reason in reasons if reason)
    except Exception:  # noqa: BLE001 - 诊断信息不得阻断渲染
        pass
    return ()


def _resolve_daily_action(
    argv: list[str], *, open_sessions=None, ledger_path=None
) -> int | None:
    """Run cached setup scanning through the auditable v2 simulation ledger.

    Flow (Task 8):
    1. Resolve signal_date from the authoritative open-session calendar and the
       shared fixed 17:00 policy. An ``--end-date`` override must be a member of
       that same calendar.
    2. Try to load a verified PIT snapshot. If available, run
       ``scan_from_verified_snapshot`` to produce candidates from the immutable
       snapshot (no cache files reopened by the scanner).
    3. If no verified snapshot exists (readiness manifest missing/unhealthy):
       new entries are BLOCKED. We still open the ledger, advance lifecycle
       (settle due entries/exits, mark to market), and render the output so the
       operator sees existing positions + the block reason. The dispatcher MUST
       NOT return early in this branch.
    4. The legacy ``scan_daily_action_candidates`` + manifest gate path is
       preserved for callers without a verified snapshot (e.g. research/tests).
       When the snapshot path is taken, the legacy candidate tuple is discarded.
    """
    if "--daily-action" not in argv:
        return None
    from pathlib import Path

    from src.paper_trading.btst_trade_calendar import TradingSessionCalendar
    from src.screening.offensive.daily_action import (
        DailyActionScan,
        complete_daily_action_v2,
        render_daily_action_v2,
        render_degraded_only,
        render_no_signal,
        render_readiness_block,
        render_run_block,
        resolve_daily_action_signal,
        scan_from_verified_snapshot,
    )
    from src.screening.offensive.daily_action_service import (
        DailyActionService,
    )
    from src.screening.offensive.daily_action_snapshot import (
        load_verified_daily_action_snapshot,
    )
    from src.screening.offensive.setup_evidence_capture import (
        plan_layer_blocked_candidates,
    )
    from src.screening.offensive.execution_adjuster import ExecutionCosts
    from src.screening.offensive.ledger_repository import LedgerRepository

    # --end-date YYYY-MM-DD (或 YYYYMMDD): 显式信号日仍必须属于权威开市日集合。
    # 支持 `--end-date=VALUE` 和 `--end-date VALUE` 两种形式. 默认 None → 走 17:00 规则.
    end_date_raw = _get_kv(argv, "--end-date") or _next_arg(argv, "--end-date")
    end_date = end_date_raw.strip().replace("-", "") if end_date_raw else None

    if open_sessions is None:
        from src.screening.offensive.daily_action import _load_authoritative_session_dates

        open_sessions = _load_authoritative_session_dates()
    open_sessions = tuple(open_sessions)
    # Task 8: resolve the signal date + regime with the lightweight resolver
    # instead of running the legacy full-market scan (which reopened cache files
    # for up to 30 tickers just to read the resolved date). Candidates now come
    # exclusively from the verified PIT snapshot below.
    signal_date, regime = resolve_daily_action_signal(
        end_date=end_date,
        open_sessions=open_sessions,
    )
    from src.screening.consecutive_recommendation import resolve_report_dir

    reports_dir = resolve_report_dir()
    data_dir = Path("data")

    def cached_prices(ticker, trade_date):
        cache = Path("data/price_cache") / f"{ticker}.csv"
        return _cached_daily_action_market_bar(cache, trade_date)

    def cached_shadow_history(ticker):
        import pandas as pd

        cache = Path("data/price_cache") / f"{ticker}.csv"
        if not cache.exists():
            return None
        return pd.read_csv(cache, dtype={"date": str})

    resolved_ledger_path = Path(ledger_path or "data/paper_trading_v2/ledger.sqlite3")
    # 台账初始资金: 默认 100 万 (原 10 万). 单票上限 10% × 10 万 = 1 万 → 股价
    # >100 元买不起一手 (journal 样本 28~46% 价格带, 含 688 高价龙头), 可成交
    # 宇宙被整手截断, 与回测证据宇宙不符. 100 万时 10% = 10 万, 覆盖 ≤1000 元/股.
    # 可用 DAILY_ACTION_LEDGER_INITIAL_CASH 覆盖 (需与既有 ledger 一致, 否则
    # 归档旧台账重建 — initial_cash 有 mismatch 校验).
    initial_cash = float(os.environ.get("DAILY_ACTION_LEDGER_INITIAL_CASH", "1000000"))
    # 成本口径与 Kelly 先验对齐 (known_distributions/adjust_returns: 30bps/边滑点),
    # 加 5bps 卖出印花税; 此前 v2 全零成本, 实盘 P&L 系统性优于证据 ~0.6pp/笔,
    # 污染 "paper P&L vs 先验" 的 edge 衰减监测. version 随成本语义演进 (provenance 记录).
    execution_costs = ExecutionCosts(
        version="daily-action-v2.1",
        tax_rate=0.0005,
        slippage_bps=30.0,
    )
    with LedgerRepository(
        resolved_ledger_path,
        "daily-action-v2",
        initial_cash,
        execution_costs=execution_costs,
    ) as repository:
        service = DailyActionService(
            repository,
            TradingSessionCalendar(open_sessions),
            cached_prices,
            execution_costs,
            shadow_history=cached_shadow_history,
        )
        context = service.advance_lifecycle(signal_date)
        verified = None
        snapshot_block_reason: str | None = None
        attempt_reasons: tuple[str, ...] = ()
        # 入场窗口护栏 (2026-07-18): 计划按入场日开盘价结算 — 若当前时刻已走过
        # 入场日 09:30, 此时创建的计划会按"现实不可执行"的今日开盘记账 (cron 漏跑
        # 后的盘中补跑场景). 阻断新计划并明示, 生命周期结算 (退出/估值) 不受影响.
        entry_window_reason = _entry_window_block_reason(signal_date, open_sessions)
        if entry_window_reason is not None:
            snapshot_block_reason = entry_window_reason
        else:
            try:
                verified = load_verified_daily_action_snapshot(
                    signal_date,
                    reports_dir=reports_dir,
                    data_dir=data_dir,
                )
            except Exception:
                logger.warning("daily-action readiness snapshot load failed", exc_info=True)
        # 信号覆盖快照 (R217 Op1): 计算一次, 两个 complete 调用点同传 —
        # 覆盖真相进报告面 (9:25 决策面可见), 告警文案走单一实现.
        # advisory, 无论快照是否阻断都跑 (断跑检测独立于当日就绪状态).
        signal_coverage = None
        try:
            from src.screening.offensive.setup_output_log import (
                signal_coverage_snapshot,
            )

            signal_coverage = signal_coverage_snapshot(
                before=signal_date.strftime("%Y%m%d")
            )
        except Exception:  # noqa: BLE001 - advisory, 绝不阻断信号生成
            logger.debug("信号覆盖快照失败 (advisory)", exc_info=True)
        if verified is None or verified.snapshot is None:
            snapshot_block_reason = snapshot_block_reason or (
                verified.global_reason if verified is not None else "readiness_snapshot_load_failed"
            ) or "daily_action_readiness_missing"
            attempt_reasons = _latest_daily_action_attempt_reasons(reports_dir, signal_date)
            scan = DailyActionScan(signal_date, (), (), ())
            v2_run = complete_daily_action_v2(
                service,
                context,
                scan,
                new_entry_block=snapshot_block_reason,
                signal_coverage=signal_coverage,
            )
        else:
            try:
                scan = scan_from_verified_snapshot(verified.snapshot)
                regime = verified.snapshot.regime
                # 证据写入失败 = 运行失败 (2026-08-23 对抗审查 Item 3): 此前
                # `except → debug` 让证据丢失不可见, 计划在无证据行的情况下照建
                # (2026-08-20 事件的第一因). 现在写失败 → 阻断新计划 (生命周期
                # 结算已提交, 照常渲染), 操作员重跑即可 — 绝不让计划脱离证据.
                log_write_failed = False
                try:
                    from src.screening.offensive.setup_output_log import log_setup_outputs

                    # 样本外对照组纯度: candidate_not_plan_eligible 是 detect 前的数据
                    # 契约拒票 (未触发, 0715 量级 263/267), 混入会把 filtered 组从
                    # "触发但被过滤的动量票"稀释成"宇宙普通票", 偏向假 ✅ 结论.
                    # readiness manifest 已记录它们, panel 日志只留触发后的被拒候选.
                    logged_blocked = plan_layer_blocked_candidates(scan)
                    # 台账写守卫 (Item 1): 本信号日已有计划的票, 其 plan_eligible
                    # 行必须在日志中存活 — 晚间重跑的数据抖动不得抹掉证据.
                    session_plan_tickers = {
                        plan.ticker
                        for plan in repository.planned_trades()
                        if plan.signal_date == signal_date
                    }
                    session_plan_tickers |= {
                        trade.ticker
                        for trade in repository.open_trades()
                        if trade.signal_date == signal_date
                    }
                    log_setup_outputs(
                        verified.snapshot.signal_date,
                        scan.candidates,
                        logged_blocked,
                        regime=regime,
                        plan_backed_tickers=session_plan_tickers,
                    )
                except Exception:
                    logger.warning(
                        "daily-action setup output log failed — 新计划创建已阻断",
                        exc_info=True,
                    )
                    log_write_failed = True
                v2_run = complete_daily_action_v2(
                    service,
                    context,
                    scan,
                    verified_snapshot=verified.snapshot,
                    new_entry_block=(
                        "setup_output_log_write_failed" if log_write_failed else None
                    ),
                    signal_coverage=signal_coverage,
                )
            except Exception:
                logger.warning("daily-action readiness snapshot scan failed", exc_info=True)
                snapshot_block_reason = "readiness_scan_failed"
                scan = DailyActionScan(signal_date, (), (), ())
                v2_run = complete_daily_action_v2(
                    service,
                    context,
                    scan,
                    new_entry_block=snapshot_block_reason,
                    signal_coverage=signal_coverage,
                )
        # 容量拦截持久证据 (R79; 2026-08-27 实证 14 只 eligible 全被敞口帽拦截
        # 后零痕迹): 检测行有 setup_output_log 守卫, 容量拦截却是只存在于
        # service_run 的内存对象 — 『为什么当日信号没变成交易』的历史不可重建。
        # 语义分流: 容量拦截是可重推导的派生证据, 写失败 fail-open (WARNING)
        # 不阻断计划创建 — 与主日志的存在性证据 fail-closed (Item 3) 不同。
        try:
            from src.screening.offensive.setup_output_log import log_capacity_skips

            capacity_skips = tuple(
                getattr(getattr(v2_run, "service_run", None), "capacity_skipped", ()) or ()
            )
            if capacity_skips:
                log_capacity_skips(signal_date, capacity_skips)
        except Exception:
            logger.warning(
                "daily-action capacity skip log failed (advisory, 不阻断)",
                exc_info=True,
            )
        # 扫描漏斗持久证据 (R80; 与容量工件同族): 漏斗数字此前只活在当次渲染,
        # snapshot 过期后不可重推导 — 零命中日 (0828: 85 prefilter→0 命中) 的
        # 检测面取证只能手工复现。语义分流: 漏斗是诊断面证据, 写失败 fail-open
        # (WARNING) 不阻断计划创建 — 与主日志的存在性证据 fail-closed (Item 3)
        # 不同; 工件缺失由 load_scan_funnel 显式 None 呈现, 不静默假装没有。
        try:
            from src.screening.offensive.setup_output_log import log_scan_funnel

            funnel = getattr(scan, "funnel", None)
            if funnel is not None:
                log_scan_funnel(signal_date, funnel)
        except Exception:
            logger.warning(
                "daily-action scan funnel log failed (advisory, 不阻断)",
                exc_info=True,
            )
        # 逐刷新扫描快照 (R82; 与漏斗/容量同区): 主日志合并语义折叠逐刷新视图
        # — 跨刷新翻转 (2026-08-20 300009 0.595↔<0.50 型) 不可回溯, admission
        # 的跨刷新并集语义与 court 单快照先验的分歧无测量面。append-only 每运
        # 行一行 (含就绪失败日的空扫描 — "这次刷新跑过且什么都没看到"本身就是
        # 曾被掩埋的取证事实); 诊断面证据 fail-open (WARNING) 不阻断计划创建。
        try:
            from src.screening.offensive.setup_output_log import log_scan_run

            log_scan_run(
                signal_date,
                scan.candidates,
                plan_layer_blocked_candidates(scan),
                regime=getattr(scan, "regime", None) or "unknown",
                funnel=getattr(scan, "funnel", None),
                snapshot_id=getattr(scan, "snapshot_id", None),
            )
        except Exception:
            logger.warning(
                "daily-action scan run log failed (advisory, 不阻断)",
                exc_info=True,
            )
        # 信号覆盖断层哨点 (2026-08-17 BUG-1; R217 Op1 起报告面共用同一快照):
        # 文案走 warn_signal_coverage_gap 单一实现 (与渲染行同一份事实).
        if signal_coverage is not None and signal_coverage.missing:
            try:
                from src.screening.offensive.setup_output_log import (
                    warn_signal_coverage_gap,
                )

                warn_signal_coverage_gap(signal_coverage)
            except Exception:  # noqa: BLE001 - advisory, 绝不阻断信号生成
                logger.debug("信号覆盖断层告警失败 (advisory)", exc_info=True)
        verbose = "--verbose" in argv
        rendered = render_daily_action_v2(v2_run, verbose=verbose)
        # 结论先行: 结论块一律置于正文之前 — 操作员第一眼看到当天最重要的事实.
        # 三级阻断/无信号各有专属结论: 就绪类 (含排查建议) / 运行级护栏 (回撤熔断、
        # 日历不可用等 service 层阻断 — 摘要已被渲染层抑制, 此处必须补结论, 否则
        # 默认视图对"为何无计划"只字不提甚至误报"系统健康") / 拦截与无信号.
        run_blocks = tuple(
            code for code in (v2_run.service_run.block_reasons or ())
            if code != snapshot_block_reason
        )
        if snapshot_block_reason:
            rendered = render_readiness_block(
                snapshot_block_reason, verbose=verbose, attempt_reasons=attempt_reasons
            ) + "\n\n" + rendered
        elif run_blocks:
            rendered = render_run_block(run_blocks) + "\n\n" + rendered
        elif not v2_run.plans:
            # candidate_not_plan_eligible (detect 前契约拒票, 未触发) 不计入拦截
            # 结论 — 渲染层已折叠为一行计数; 结论计数必须与可操作拦截同口径.
            actionable = [
                b for b in v2_run.blocked_candidates if b.reason != "candidate_not_plan_eligible"
            ]
            if actionable:
                rendered = render_degraded_only(len(actionable)) + "\n\n" + rendered
            else:
                # 无新信号但当日可能已执行昨日计划 (填仓) — 如实披露, 避免
                # "今日无信号" 误导为系统无动作。
                from src.screening.offensive.trade_lifecycle import FillSource

                filled_count = sum(
                    1
                    for trade in v2_run.open_positions
                    if trade.fill_source
                    in (
                        FillSource.SYNTHETIC_OPEN,
                        FillSource.MANUAL_CONFIRMATION,
                        FillSource.BROKER_IMPORT,
                    )
                    and trade.entry_date == signal_date
                )
                rendered = render_no_signal(filled_count) + "\n\n" + rendered
        print(rendered)
        # 退出码: 阻断夜必须在 launchctl 可见 (13 数据护栏 / 14 策略性停手),
        # 正常日 (含日常强度门禁拦截) 为 0.
        exit_code = _daily_action_exit_code(
            snapshot_block_reason=snapshot_block_reason,
            run_block_reasons=run_blocks,
            actionable_blocked_reasons=tuple(
                b.reason for b in v2_run.blocked_candidates if b.reason != "candidate_not_plan_eligible"
            ),
            has_plans=bool(v2_run.plans),
        )
        # Plan 05 Task 9: v3 shadow 编排 hook (v2 渲染后; 库层编排 + rc 保护)。
        # signal_date/reports_dir/data_dir/v2_run 均在作用域; with 块不引入新作用域。
        # v2_plans_reader 闭包 v2_run.plans (元素有 .ticker); v2 退出码由本函数
        # return 决定, v3 失败在 run_v3_shadow_daily_action 内被吞, 绝不改写 rc。
        from src.cli.v3_shadow import run_v3_shadow_daily_action

        run_v3_shadow_daily_action(
            signal_date=signal_date,
            reports_dir=reports_dir,
            data_dir=data_dir,
            v2_plans_reader=lambda _date: tuple(v2_run.plans),
        )
    return exit_code


def _resolve_reconcile(argv: list[str]) -> int | None:
    """P-3 实盘对账 — trade log vs 模型预测 (realized-evidence path).

    Usage: ``--reconcile trade_log.csv``
    Trade-log v1 format (CSV): ticker,buy_date,buy_price,sell_date,sell_price
    """
    if "--reconcile" not in argv:
        return None
    from pathlib import Path

    from src.utils.display import Fore, Style

    trade_path_raw = _get_kv(argv, "--reconcile")
    if not trade_path_raw:
        try:
            idx = argv.index("--reconcile")
            trade_path_raw = argv[idx + 1] if idx + 1 < len(argv) else ""
        except (ValueError, IndexError):
            trade_path_raw = ""
    if not trade_path_raw:
        print(f"{Fore.RED}Usage: --reconcile <trade_log.csv>{Style.RESET_ALL}\n" f"  v1 format: ticker,buy_date,buy_price,sell_date,sell_price")
        return 1
    trade_path = Path(trade_path_raw).expanduser()
    if not trade_path.exists():
        print(f"{Fore.RED}交易日志不存在: {trade_path}{Style.RESET_ALL}")
        return 1
    from src.screening.reconciliation import (
        compute_reconciliation,
        render_reconciliation,
    )

    report = compute_reconciliation(trade_log_path=trade_path)
    print(render_reconciliation(report))
    return 0


def _resolve_refresh_regime_winrates(argv: list[str]) -> int | None:
    """NS-5 (C237): ``--refresh-regime-winrates`` — daily scheduling 重算 regime 历史胜率.

    Usage:
        --refresh-regime-winrates                  # 输出 JSON 到 stdout
        --refresh-regime-winrates --output=path    # 写入文件
        --refresh-regime-winrates --min-samples=10 # 覆盖默认阈值
    """
    if "--refresh-regime-winrates" not in argv:
        return None
    from pathlib import Path

    from src.screening.regime_winrate_recompute import run_refresh_cli

    output_raw = _get_kv(argv, "--output")
    output_path = Path(output_raw).expanduser() if output_raw else None
    min_samples = _parse_int(_get_kv(argv, "--min-samples"), 10)
    return run_refresh_cli(output_path=output_path, min_samples=min_samples)


def _resolve_flywheel_health(argv: list[str]) -> int | None:
    """NS-5: on-demand data-flywheel health check.

    Surfaces the silent-stall antidote (:func:`assess_tracking_history`) to the
    CLI so the owner can check whether the daily auto_screening job is actually
    accumulating tracking_history — without reading the boot-volume launchd log.
    The whole point of c256: silent 6-day stalls must become OBSERVABLE.
    """
    if "--flywheel-health" not in argv:
        return None
    import json as _json

    from src.screening.flywheel_health import assess_tracking_history

    result = assess_tracking_history()
    # human-readable + machine-parseable (JSON) so scripts/cron can grep it
    print(_json.dumps(result, ensure_ascii=False))
    return 0


COMMAND_REGISTRY: list[tuple[str, Callable[[list[str]], int | None]]] = [
    ("--preheat", _resolve_preheat),
    ("--daily-gainers", _resolve_daily_gainers),
    ("--macro", _resolve_macro),
    ("--performance-report", _resolve_performance_report),
    ("--market-status", _resolve_market_status),
    ("--pipeline", _resolve_pipeline),
    ("--screen-only", _resolve_pipeline),
    ("--industry-rotation", _resolve_industry_rotation),
    ("--tracking-summary", _resolve_tracking_summary),
    ("--export-pdf", _resolve_export_pdf),
    ("--attribution-daily", _resolve_attribution_daily),
    ("--factor-ic", _resolve_factor_ic),
    ("--rebalance", _resolve_rebalance),
    ("--conditional-orders", _resolve_conditional_orders),
    ("--push-test", _resolve_push_test),
    ("--winrate-dashboard", _resolve_winrate_dashboard),
    ("--verify-recommendations", _resolve_verify_recommendations),
    ("--cross-picks", _resolve_industry_cross_picks),
    ("--build-portfolio", _resolve_portfolio_builder),
    ("--calibrate-weights", _resolve_weight_calibration),
    ("--stock-detail", _resolve_stock_detail),
    ("--custom-weights", _resolve_custom_weights),
    ("--compare", _resolve_compare),
    ("--watchlist-add", _resolve_watchlist),
    ("--watchlist-remove", _resolve_watchlist),
    ("--watchlist-list", _resolve_watchlist),
    ("--watchlist-status", _resolve_watchlist),
    ("--daily-brief", _resolve_daily_brief),
    ("--why-not", _resolve_why_not),
    ("--explain", _resolve_explain),
    ("--daily-action", _resolve_daily_action),
    ("--export-conditional-orders", _resolve_export_conditional_orders),
    ("--weekly-report", _resolve_weekly_report),
    ("--data-quality-audit", _resolve_data_quality_audit),
    ("--confidence-calibration", _resolve_confidence_calibration),
    ("--conviction-ranking", _resolve_conviction_ranking),
    ("--top", _resolve_top),
    ("--check-freshness", _resolve_check_freshness),
    ("--flywheel-health", _resolve_flywheel_health),
    ("--daily-delta", _resolve_daily_delta),
    ("--signal-consistency", _resolve_signal_consistency),
    ("--dynamic-threshold", _resolve_dynamic_threshold),
    ("--decision-flow", _resolve_decision_flow),
    ("--outlier-detect", _resolve_outlier_detect),
    ("--expected-returns", _resolve_expected_returns),
    ("--signal-momentum", _resolve_signal_momentum),
    ("--sector-strength", _resolve_sector_strength),
    ("--composite-score", _resolve_composite_score),
    ("--volume-confirm", _resolve_volume_confirm),
    ("--trend-resonance", _resolve_trend_resonance),
    ("--position-check", _resolve_position_check),
    ("--strategy-report", _resolve_strategy_report),
    ("--top-picks", _resolve_top_picks),
    ("--top-setups", _resolve_top_setups),
    ("--reconcile", _resolve_reconcile),
    ("--refresh-regime-winrates", _resolve_refresh_regime_winrates),
]


# --daily-action 退出码语义 (launchd 监控): 阻断夜此前与正常夜同为 0,
# launchctl 首列不可区分 — readiness 连续发布失败会静默多日 (c256 静默stall家族).
DATA_GUARD_BLOCK_EXIT_CODE = 13  # 数据护栏阻断 (就绪清单/快照/日历) — 需排查
POLICY_HALT_EXIT_CODE = 14  # 策略性停手 (入场窗口/回撤熔断/regime 全闸) — 设计内行为

_TIMING_GUARD_REASONS = frozenset({"entry_window_missed"})
_RUNLEVEL_POLICY_HALT_REASONS = frozenset({"drawdown_circuit_breaker"})


def _daily_action_exit_code(
    *,
    snapshot_block_reason: str | None,
    run_block_reasons: tuple[str, ...],
    actionable_blocked_reasons: tuple[str, ...],
    has_plans: bool,
) -> int:
    """--daily-action 退出码: 0 正常 / 13 数据护栏阻断 / 14 策略性停手.

    策略性停手 = 设计内行为 (时机守卫、回撤熔断、危机日 regime 全闸 — detect 照跑、
    面板继续积累对照组), 无需处置; 数据护栏 = 就绪/快照/日历事故, 需要排查.
    强度门禁等日常拦截返回 0 (健康无信号日, 不算异常).
    """
    if snapshot_block_reason:
        if snapshot_block_reason in _TIMING_GUARD_REASONS:
            return POLICY_HALT_EXIT_CODE
        return DATA_GUARD_BLOCK_EXIT_CODE
    if any(code in _RUNLEVEL_POLICY_HALT_REASONS for code in run_block_reasons):
        return POLICY_HALT_EXIT_CODE
    if run_block_reasons:
        return DATA_GUARD_BLOCK_EXIT_CODE
    if (
        not has_plans
        and actionable_blocked_reasons
        and all(reason == "regime_gate_halt" for reason in actionable_blocked_reasons)
    ):
        return POLICY_HALT_EXIT_CODE
    return 0


def _init_color_for_stream() -> None:
    """非 TTY 场景剥离 ANSI 色码 (launchd/cron 日志可读性), TTY 行为不变.

    colorama.init 在 strip=False 且 convert=False 时不包装流 (字节级零变化);
    strip=True 时给 stdout/stderr 套一层剥离代理. NO_COLOR 显式关色;
    FORCE_COLOR 在管道中强制保留色码 (如 `| less -R`).
    """
    import colorama

    if os.environ.get("FORCE_COLOR"):
        return
    strip = ("NO_COLOR" in os.environ) or not sys.stdout.isatty()
    colorama.init(strip=strip, convert=False)


def dispatch(sys_argv: list[str] | None = None) -> int | None:
    """检查 sys.argv 并分发到对应 early-dispatch handler。

    返回:
    - ``None``: 没有匹配的早期命令, 让主 parser 继续
    - ``int``: 已执行命令的退出码, 调用方应 ``SystemExit(rc)``
    """
    _init_color_for_stream()
    argv = sys_argv if sys_argv is not None else sys.argv[1:]

    command_help = _render_early_command_help(argv)
    if command_help is not None:
        print(command_help)
        return 0

    for _flag, handler in COMMAND_REGISTRY:
        try:
            rc = handler(argv)
        except SystemExit as e:
            code = e.code
            return code if isinstance(code, int) else 1
        except Exception as e:  # noqa: BLE001 — 保持与原行为一致: 错误打印 + 返回 1
            flag = _flag
            print(f"Error in {flag}: {e}", file=sys.stderr)
            return 1
        if rc is not None:
            return rc
    return None


def _render_early_command_help(argv: list[str]) -> str | None:
    """Return a short help page for an early-dispatch command, or ``None``.

    ``--daily-action --help`` must never fall through to the real handler
    (which could scan caches or write the paper ledger).  A plain ``--help``
    with no early-dispatch flag returns ``None`` so the main argparse help
    page (with the full catalog epilog) remains the source of truth.
    """
    if "--help" not in argv and "-h" not in argv:
        return None

    from src.cli.help_catalog import COMMAND_GROUPS

    descriptions: dict[str, tuple[str, str]] = {}
    for _, entries in COMMAND_GROUPS:
        for display, description in entries:
            descriptions.setdefault(display.split()[0], (display, description))

    matched: list[tuple[str, str]] = []
    seen: set[str] = set()
    for flag, _handler in COMMAND_REGISTRY:
        if flag in argv and flag not in seen:
            seen.add(flag)
            matched.append(descriptions.get(flag, (flag, "（暂无说明）")))
    if not matched:
        return None

    lines = ["A 股研究工作台 — 命令帮助", ""]
    for display, description in matched:
        lines.append(f"  {display}")
        lines.append(f"    {description}")
    lines.extend(
        [
            "",
            "完整参数与示例: docs/cn/02-user-manual/cli-reference.md",
            "全部命令目录: python src/main.py --help",
        ]
    )
    return "\n".join(lines)


__all__ = ["COMMAND_REGISTRY", "dispatch"]
