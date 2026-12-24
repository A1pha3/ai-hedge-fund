"""可发现性：A 股工作台早期分发命令的中文帮助目录。

``src/cli/dispatcher.py`` 的 early-dispatch 命令在 ``parse_cli_inputs`` 之前
执行，因此不会出现在主 argparse 的 options 列表里。本模块用分组目录补齐
``--help``，让用户从主入口就能发现每日工作流、诊断、数据体检等全部命令。

目录与 ``COMMAND_REGISTRY`` 的一致性由 ``tests/test_cli_help.py`` 机械校验；
新增早期命令时必须同步更新这里，否则测试失败。
"""

from __future__ import annotations

COMMAND_GROUPS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "每日决策（从这里开始）",
        (
            ("--auto", "全市场四策略融合筛选；写 data/reports/auto_screening_YYYYMMDD.json"),
            ("--daily-action", "凸性 setup 扫描 → 次日 BUY（paper v2 台账）"),
            ("--top-picks", "默认前门：代表票 + Buy/Hold/Avoid + 证据"),
            ("--top [N]", "读取最近一次 --auto 的 Top N 推荐（不重跑）"),
            ("--daily-brief", "盘前 Top 3 决策卡 + 市场状态 + 行业轮动"),
            ("--decision-flow", "一键决策流：候选 → 决策"),
            ("--explain TICKER", "单票推荐解释（读最新 auto-screening 报告）"),
            ("--why-not TICKER", "反事实解释：为什么没被推荐"),
            ("--market-status", "市场温度计"),
            ("--position-check", "持仓健康检查（卖出信号）"),
            ("--top-setups", "凸性 setup 检测（shadow / 研究）"),
            ("--preheat", "预热行情等缓存（减少 --auto 的实时请求）"),
        ),
    ),
    (
        "筛选与策略研究",
        (
            ("--pipeline", "机构化多策略全流水线（Layer A + B + 后续）"),
            ("--screen-only", "仅运行 Layer A + Layer B"),
            ("--industry-rotation", "行业轮动信号"),
            ("--macro", "宏观经济面板"),
            ("--daily-gainers", "当日涨幅榜筛选"),
            ("--cross-picks", "强势行业 × 行业最优个股"),
            ("--build-portfolio", "Top N 推荐组合构建"),
            ("--stock-detail", "个股深度详情"),
            ("--compare", "多票对比"),
            ("--custom-weights", "自定义四策略权重重跑"),
            ("--factor-ic", "因子 IC 分析"),
            ("--calibrate-weights", "基于因子 IC 自动调权"),
            ("--attribution-daily", "日内归因分析"),
            ("--confidence-calibration", "分数校准为历史命中率 / 预期收益"),
            ("--conviction-ranking", "综合信心排名"),
            ("--outlier-detect", "异常值检测"),
            ("--expected-returns", "预期收益估算"),
            ("--signal-momentum", "信号动量评分"),
            ("--sector-strength", "板块强度排序"),
            ("--composite-score", "综合信心评分"),
            ("--volume-confirm", "量价确认"),
            ("--trend-resonance", "多周期趋势共振"),
            ("--dynamic-threshold", "动态推荐阈值"),
            ("--winrate-dashboard", "胜率看板"),
            ("--strategy-report", "策略绩效报告"),
        ),
    ),
    (
        "数据体检与复盘",
        (
            ("--check-freshness", "数据新鲜度检查"),
            ("--flywheel-health", "数据飞轮健康检查"),
            ("--data-quality-audit", "数据质量审计"),
            ("--tracking-summary", "历史推荐胜率追踪"),
            ("--daily-delta", "推荐日间变动"),
            ("--signal-consistency", "信号一致性交叉校验"),
            ("--verify-recommendations", "推荐追踪自动回测"),
            ("--reconcile", "实盘对账：trade log vs 模型预测"),
            ("--refresh-regime-winrates", "重算 regime 历史胜率"),
            ("--performance-report", "组合绩效周报 / 月报"),
        ),
    ),
    (
        "执行、导出与自选池",
        (
            ("--rebalance", "组合再平衡建议"),
            ("--conditional-orders", "ATR 条件单建议"),
            ("--export-conditional-orders", "导出券商条件单格式"),
            ("--watchlist-add", "自选池：添加"),
            ("--watchlist-remove", "自选池：移除"),
            ("--watchlist-list", "自选池：列出"),
            ("--watchlist-status", "自选池：最新评分 + 信号"),
            ("--export-pdf", "导出推荐报告 PDF"),
            ("--weekly-report", "组合体检周报推送"),
            ("--push-test", "推送通道测试"),
        ),
    ),
)


def render_command_catalog() -> str:
    """Return the argparse epilog that makes early-dispatch commands discoverable."""
    lines = [
        "A 股研究工作台命令（early-dispatch；放在 `python src/main.py` 之后使用）:",
    ]
    for title, entries in COMMAND_GROUPS:
        lines.append("")
        lines.append(f"{title}:")
        width = max(len(flag) for flag, _ in entries)
        for flag, description in entries:
            lines.append(f"  {flag:<{width}}  {description}")
    lines.extend(
        [
            "",
            "常用示例:",
            "  uv run python src/main.py --auto",
            "  uv run python src/main.py --daily-action",
            "  uv run python src/main.py --top-picks",
            "",
            "完整参考: docs/cn/02-user-manual/cli-reference.md",
        ]
    )
    return "\n".join(lines)
