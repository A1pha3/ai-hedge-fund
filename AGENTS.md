# AGENTS.md — AI 助手项目指令

本文件只保留自动化检查无法覆盖的判断性约束。机械规则见 `tests/agent_contracts/`、领域测试与 `pyproject.toml`；发现新的重复性错误时先加测试/lint，不要扩写本文件。

## 项目与命令

A 股每日选股系统。核心入口 `src/cli/dispatcher.py`，legacy 选股逻辑在 `src/screening/`。

```bash
uv run python src/main.py --auto           # 收盘后全流程
uv run python src/main.py --daily-action   # 读缓存输出次日信号（秒级）
uv run pytest tests/ -q
```

## 不可违反的判断性约束

- 两套生产者永久独立：`--auto` 与 `--daily-action` 不共享分数/准入/仓位（legacy 仅共享缓存数据层）。未经同模式前向证据，`--auto`、OversoldBounce、regime、streak 等不得影响准入/排序/仓位。
- 唯一权威架构见 `docs/superpowers/specs/2026-07-19-evidence-gated-growth-kernel-design.md`；本文件不重述。任何影响宪章语义的改动必须同步更新权威 spec、测试与迁移说明，不得改报告文案掩盖台账/授权/证据冲突。
- 配置、环境变量、CLI 参数和未激活的本地 JSON 都不是权限；权限只来自 Governance Control Plane 签发并激活的产物。
- v3 仍是离线 primitive：无 broker 连接、无真实资本授权、无生产发单；任何 primitive/测试/manifest 都不构成权限。**没有资本授权**。
- 数据完整性 fail-closed：未知、过期、版本不匹配或执行不确定时禁止新增风险；不得用日线高低价或事后价格补造成交；收益必须走 `pct_change` 复权链；`data/paper_trading/`（运行时）与 `data/paper_trading_backtest/`（历史回测）不得混淆。
- 行为变化（策略、过滤、排序、仓位、成本、执行或数据口径）= 新证据世代：需 owner 授权，更新 semver/behavior fingerprint/policy epoch 并预注册；不得复用旧样本、放宽阈值或只改报告让回测好看。
- 测试不得写生产运行时路径（`data/reports/`、ledger sqlite、`data/paper_trading*`）；一律用 pytest `tmp_path` 或临时目录。
- 对资本与分支删除保持谨慎：禁止 `git branch -D` 强删未合并分支；autodev 收尾按官方 CLI 清理并先确认已合并。

## v3 契约边界（control-doc guard 钉死）

Plan 01 Revision 2 Tasks 1–5 implementation is present and the Plan 01 completion gate is closed (2026-08-04): the checked-in snapshot matrix covers all public model schemas. Until Plan 04 lands, production `src` must keep zero static `GrowthKernelPort` references; only `contracts/ports.py` and its top-level `__init__.py` export may define the exact `GrowthKernelPort[KernelInput, NoTradeDecision]` signature. There is no downstream typing or runtime exception. Dynamic or fragmented string construction is outside this static proof; Plan 04 must keep default-deny and use new RED-to-GREEN TDD to allow only an exact consumer module. alias, runtime-check, and star-import exceptions remain forbidden. Witnesses, `Verified*` results and ports are not permission tokens.

## 沟通与工作方式

- 默认中文、简洁、结论先行。命令与数字必须实测；无法验证就写“未知”，禁止编造或夸大。
- 用户偏好直接选最优方案并执行，少给菜单式反问（破坏性/需授权操作除外）。
- 先复现、读代码与相关测试再改；修根因并补回归测试；对抗性审查找隐藏缺陷和反例，不把放宽断言当修复。
- 交付如实披露缺口与降级，不静默缩小范围或用模板脑补。

## 入口

- 架构设计：`docs/superpowers/specs/2026-07-19-evidence-gated-growth-kernel-design.md`
- 运维/启动：`docs/runbooks/`；胜负率方向：`docs/winrate_payoff_optimization_charter.md`
- 机械契约：`tests/agent_contracts/`；v3 边界：`tests/offensive/v3/contracts/`
