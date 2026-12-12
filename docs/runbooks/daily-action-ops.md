# daily-action / BTST 链路运维手册

**适用范围**：每日 BTST 选股→计划→模拟台账（v2 ledger）链路的运行、监控与故障恢复。
**生效日期**：2026-08-14（regime gate 接线 + 台账重置开新档之后）。

## 链路总览

```
launchd 工作日 21:30 (com.a1pha3.ai-hedge-fund.daily-auto)
  └─ ~/.local/bin/run_daily_auto_launcher.sh   ← boot 卷副本 (NS-5 沙箱约束)
       Step 1  src/main.py --auto              数据刷新 + 发布 readiness manifest/snapshot
       Step 2  backfill (tracking_history)     非致命
       Step 3  flywheel 健康检查               非致命
       Step 4  regime winrates 重算            非致命
       Step 5  src/main.py --daily-action      BTST 扫描→次日计划→台账生命周期 (2026-08-14 起接入)
```

- **信号日规则**：17:00（Asia/Shanghai）后当日数据视为就绪；21:30 运行时信号日=当日（交易日）。
- **计划→入场**：当晚创建的计划按**次日开盘价**成交（T+1 open），T+9 标记 / T+10 强制时间退出；无止损执行（2026-08-14 联合网格数据否决，gate 替代止损）。
- **节假日**：信号解析回落到上一交易日，计划幂等去重（`create_plan_if_absent`），重复运行安全。

## 监控

| 检查 | 位置 | 正常状态 |
|---|---|---|
| 上次退出码 | `launchctl list \| grep a1pha3` 首列 | `0`；`11`=--auto 失败，`12`=--daily-action 执行失败，`13`=--daily-action **数据护栏阻断**（需排查：logs/ + readiness attempt）；策略性停手（入场窗口/回撤熔断/regime 全闸）退出码为 `0`，日志标 `HALT-POLICY (rc=14)`——设计内行为，无需处置 |
| 运行日志 | `~/Library/Logs/ai-hedge-fund/daily_auto.out.log`（launchd）<br>`logs/auto_cron_YYYYMMDD.log`（交互运行） | 末尾 `--daily-action OK` + `done` |
| 当日计划 | 每晚日志尾部渲染 / 手动重跑 `--daily-action` | 新计划数 + 阻断原因可读 |
| 数据飞轮 | 日志中 `flywheel: {"status": "healthy" ...}` | `stale: false` |
| regime 标签 | `data/reports/regime_winrates_recomputed_<date>.json` | 当日日期 |

## fail-closed 行为（看到 0 计划时先查这里）

链路在任何数据不可信时**宁可不计划也不瞎计划**：

| 阻断原因 | 含义 | 处置 |
|---|---|---|
| `入场窗口已过` | 运行时刻已过入场日 09:30 | 正常守卫；当晚 21:30 运行不会触发 |
| readiness 阻断 | manifest 缺失/过期/校验失败（含 regime 标签非 canonical） | 先手动 `src/main.py --auto` 刷新，再 `--daily-action` |
| `regime_gate_halt` | 信号日 regime ∈ {crisis, risk_off}，不开新仓 | **预期行为**，无需处置；被挡候选进面板对照组 |
| `触发强度不足` | trigger_strength < 0.50 gate | 预期行为 |
| 行业/资金流条件 miss | 条件 2/3 数据缺失即 miss（2026-08-14 起严格化） | 单日数据事故会表现为当日 0 信号，次日自愈；连续多日 → 查 tushare 缓存 |

**退出码映射**（2026-08-15 起，`dispatcher._daily_action_exit_code`）：
`13` = 数据护栏阻断（就绪清单/快照/日历类，上表前两类 + readiness 发布失败）——launcher
原样透出，`launchctl` 首列可见；`14` = 策略性停手（`入场窗口已过` / `regime_gate_halt` 全闸
/ `组合回撤熔断`）——日志标 `HALT-POLICY`，launcher 退出 `0`；强度不足等日常拦截退出码 `0`。

## 生产循环活性哨兵 (R312)

停机 2026-10-26..12-11（23 个交易会话零产出）期间，系统里没有任何一条命令回答
「生产者跑过没有」：`research_freshness` 只答数据集内容新鲜度，覆盖哨点只在管道
**内部**触发（管道不跑即静默），`logs/.daily_run_status.json` 停在旧日期却无
「多久没更新」判定。R311/R312 起用一条只读命令补上这个面。

### 一条命令

```bash
uv run python scripts/ops_loop_health.py                 # 今日
uv run python scripts/ops_loop_health.py --as-of 20261212 --json
```

八项判定，逐项给 `last_session` / `missing_sessions` / `status`：

| 项 | 含义 |
|---|---|
| `scheduler` | `logs/.daily_daemon.pid` 的进程是否仍存活（根因面） |
| `v2_pipeline` | `logs/cron/status_history.jsonl` 最后执行会话 |
| `v2_signals` | `data/reports/setup_output_log/<期望会话>.jsonl` 是否落盘 |
| `v2_ledger` | v2 台账 `daily_valuations` 最后交易日 |
| `v3_nightly` | `logs/cron/v3_nightly_history.jsonl` 最后执行会话 |
| `research_refresh` | `logs/cron/research_refresh_history.jsonl` 最后执行会话 |
| `v2_exits` | 未平仓且 T+10 目标日已过仍未平仓（该退未退 = 经济风险） |
| `research_data` | 研究数据新鲜度（复用 `research_freshness.check_freshness`） |

**期望会话 = 权威日历中严格早于 as_of 的最近会话**（T-1 语义）：as_of 当日会话
不判定（盘中不假响），周末/假日与交易日同判。

**rc = 非 ok 项数**（0..8，供任意外部调度器直接消费）；日历缺失/过期 = 类型化
rc=3（分类不可信即运维缺口）。输出含恢复命令，但**哨兵只列不执行** —— 启动
调度是外部职责：

```bash
nohup bash scripts/daily_daemon.sh >> logs/cron/daemon.log 2>&1 &   # 系统 PATH 下执行
```

哨兵纯只读（不写任何文件、不跑管道）；判定只看「执行痕迹是否存在」，不判定执行
质量（后者由各链自己的历史与 `research_freshness` / `v3_trial_status` 承担）。

### daemon 启动自检 (R312)

`scripts/daily_daemon.sh` 在启动横幅后自动跑一次哨兵：PASS 打一行，异常则把逐项
判定缩进打印 —— **重启是唯一必然发生的醒来点**，因此缺口在重启时自报。自检恒不
阻断 daemon（哨兵缺席只打跳过行）。手工验形：

```bash
bash scripts/daily_daemon.sh --selftest-startup
```

### trial 退化读数 (R312)

官方 paired trial 的判定性事实是「两臂到底有没有差异」。若两臂逐点 NAV 阶梯全等
且每个 RUN 会话 `counterfactual_lines` 逐字段相同，则 **官方 Δ 结构性为 0** ——
任何统计都不可能产生功效。两条命令都披露：

```bash
uv run python scripts/v3_trial_evidence.py --trial-id trial-btst-regime-r1   # contrast 段 (权威: Δ/log growth)
uv run python scripts/v3_trial_status.py                                     # 对比摘要行 (日令第一眼)
```

看到 `⚠ 退化` 时，先查 regime 分布（是否所有 RUN 会话都在两臂同判的 regime 内），
再讨论「换策略/重设 trial」——**那是 owner 决策，不是运维动作**。

## 手动操作

```bash
# 手动跑完整夜间链（交互式，绕开 launchd 沙箱）
scripts/run_daily_auto.sh

# 只补跑 daily-action（--auto 已成功、快照已在）
.venv/bin/python src/main.py --daily-action

# 补历史日期（必须是开市日）
scripts/run_daily_auto.sh --trade-date 20260814
```

## launcher 更新流程

launchd 只认 boot 卷副本（/Volumes 路径会被沙箱拦截）。改完 repo 里的
`scripts/run_daily_auto_launcher.sh` 后必须安装：

```bash
cp scripts/run_daily_auto_launcher.sh ~/.local/bin/run_daily_auto_launcher.sh
diff scripts/run_daily_auto_launcher.sh ~/.local/bin/run_daily_auto_launcher.sh   # 须无输出
```

## 新档首次正式复查（2026-08-14 重置后，建议 9 月上旬）

攒够 ~15 个信号日后运行（read-only，可随时提前跑，样本不足会显式声明）：

```bash
.venv/bin/python scripts/review_v2_forward_evidence.py
```

四节输出 + 判据：
1. **前向成交 vs 冻结先验**（仪表消费的冻结先验 = known_distributions
   BTST T+10：n=1464、胜率 46.4%、期望 +0.56%；2026-09-26 对齐修正——
   旧文案 59%/+6.6% 是 2026-08-14 前旧档口径，勿再引用）——
   判定语由仪表自动打印（见下节门定义），人工不再按 CI 目测判读。
2. **被挡候选对照组**——被挡组期望显著为负 = 闸在赚钱（反事实验证）。
3. **⭐双信号子集**——n≥10 且方向一致后才考虑调整展示层的"未达显著"措辞。
4. **台账健康**——NAV/回撤/状态分布。

注意口径差异：台账前向 = T+1 开盘→T+10 开盘（含全部费用）；panel 对照组 =
T+1 开盘→T+10 收盘（无费用）——两组比较时记住这一腿差异。

## n≥30 立案门触发后处置程序（2026-09-26 R294 预注册）

衰减判定是保守单侧机械门（R77 Op1 语义，R294 C2 合成演练三形态验证后
冻结；程序原文 `.git/autodev/tmp-r294/gate_postfire_procedure.md`
sha256 `994d1b4a68bb7c2bc06d077d8ae879a5f9dc2853c2365e9de099d500e9f1a45a`）：

- **仪表**：`.venv/bin/python scripts/review_v2_forward_evidence.py`
  sha256 `ea4526aa48df45f2730ed60afb52d6397668d453432049fb04e96b329633b0d4`
  （不等 = 仪表被改动 = 真红响亮报告不处置）。
- **点火形（唯一立案事实）**：判定语逐字
  `→ ⚠️ 前向 CI90 上界低于先验期望 — 立案复查 edge 衰减`
  （n≥30 且前向聚类 CI90 上界 < +0.56%）。非点火形：`n=<k> < 30` 只披露 /
  `edge 未衰减`；`前向强于先验` 为信息行非判定。
- **触发后响应者程序**（零写痕，只报告不处置）：
  - **S1 复核点火**：真实台账重跑仪表原命令，捕获完整报告含点火行；
    仪表 sha 不等或命令失败 → 真红响亮报告停止。
  - **S2 三源交叉**（只读）：(a) court 同向性——当日
    `winrate_payoff_decomposition_*.md` 阈值触发器状态节 + ≥0.70 桶 CI；
    (b) **结算窗污染标注**——当夜链 settle-watch 行，门可能恰在结算三夜
    （10-08×4 / 10-12×2 / 10-13×2）间点火，点火日 n 是过程值非终值；
    (c) regime 构成。
  - **S3 立案简报**（打印到会话输出，禁止写仓库文件）：n / 胜率 / 期望 /
    CI90 [lo, hi] / 先验 +0.56% / 在途未结算数与出场日 / court 触发器状态 /
    regime 构成 / 仪表 sha + 程序 sha。
  - **S4 owner 决策队列**（预注册，响应者不得自行选择）：①维持现状
    （默认，门为过程监测）；②owner 提前复查会话；③任何阈值/仓位/频率
    动作 = 新证据世代 = owner 决策 + 预注册（宪法 #2，响应者零权限）。
  - **S5 铁律**：不因立案停止夜链、修改管道或跳过注册观测。
- **演练证据**（R294 C2，账本可重验）：点火形 n=30 CI90 [−9.84%,−1.57%]
  逐字点火 / 边界形 n=29 只披露 / 反例形 n=30 混合收益判未衰减——
  门是真谓词非恒开；真实世界零写痕。
- **n 投影基线**：09-24 收 n=16 → 结算映射后 n=24 → 10 月中旬窗 n≥30。

## v2 结算三夜机械裁决（2026-09-26 R297 冻结，op-3a2e5c5d）

R288 注册的出场映射（09-17 批×4→**10-08** / 09-21 批×2→**10-12** /
09-22 批×2→**10-13**，56.5% 权重）此前只是基线、无机械裁决器——结算夜若
21:30 daily-auto 失败/滑单/停牌未结，n 计数照常向 24 推进（n≥30 门不报），
经济劣化静默。裁决器
`.venv/bin/python .git/autodev/tmp-r297/probe_v2_settlement.py`
（sha256 `7b64a62fd87e2fe4acdaecc2bc45864f0d29f39d3b44bd5ac3b9e13ed821abd3`，
不等=武器被改=真红不处置）：

- **触发者**：结算夜（10-08/10-12/10-13）22:30 双小时驱动器班次响应者：
  `--mode tonight --date <当日紧凑日期>`。
- **退出码**：`0`=结算事实裁决全绿（逐笔 state=closed / exit_date 恰等注册
  出场日 / forced_exit_target_date 恰等 / raw_exit_price==court 未复权 open
  交叉核对〔16/16 历史 closed 全 MATCH 验证〕/ closed 计数 16→20/22/24 /
  估值行在场+守恒）；`1`=响亮红逐项点名——先查 21:30 daily-auto 是否仍在飞
  （`tail ~/Library/Logs/ai-hedge-fund/daily_auto.out.log`），在飞等 10 分钟
  重跑一次，仍红=响亮报告待处置；`2`=premature（非注册结算夜或当日 22:00
  前）；`3`=fail-closed 世界形态漂移（最高优先级）。
- **映射漂移守卫**（结算周内可随时跑）：`--mode preflight`——生产单一实现
  （`TradingSessionCalendar.nth_holding_session`）推导逐格恰等冻结映射 /
  8 仓 open 且 exit_* NULL / 未注册 open 仓不撞结算夜 / closed==16 / 权重
  0.5650。
- **精确日期映射的源级前提**（R297 复核）：16/16 历史 closed
  exit_date==forced_exit_target_date 零例外；`armed_at`/`exit_line` 全库零
  非空；尾随止损（`src/screening/offensive/exit_policy.py`，activation
  +10%/ATR×2.5）为 research/shadow only，生产日链不 import——任何偏离映射
  的出场事实都是真红，响亮不处置。
- **七形态演练证据**（drill_c2.py，/tmp 台账副本，账本可重验）：D1 GREEN
  恰当结算+估值在场守恒；D2 结算缺席（仓仍 open）/ D3 滑单晚出（exit_date
  10-09）/ D4 未注册早退+计数破 / D5 估值守恒破 / D6 估值行缺席 /
  D7 出场价非正——6/6 RED 逐项点名。
- **铁律**：探针只读零写；RED 不处置（响应者零权限，任何动作=新证据世代=
  owner 决策）；n≥30 门经济消费仍以仪表 ea4526aa 为准（本探针只裁结算事实）。

## 假日数据形态注册（2026-09-26 R295 源级定谳，op-8936037b）

`daily_20260925.csv` 缺席**不是缺口**，是假日设计形态——「今晚链 stage-1
幂等续传自愈」的旧表述不成立且无必要（没有缺口就没有自愈）。四条源级链
（23 断言 `R295_C2_HOLIDAY_GAP_RESOLUTION_OK`，探针 `.git/autodev/tmp-r295/
probe_c2.py` sha `b7c42757`）：

- **fetch 会话域**：`btst_court_fetch.load_sessions` 只返回交易日历会话
  （0925/0926/0927 ∉，0924 最大，计数 421 与 0925 实跑日志恰等）——假日
  永不被请求，per-day 文件按设计永不存在；`main()` 完整性只对 sessions
  计缺口。
- **夜链 stage-1 行**：缺日列表空 → fetch rc=0 → 链 record
  `('fetch', 0, 'ok')`（与 09-25 两轮、今晚 09-26 链同形）。
- **09-28 哨兵 G2 判读**：`bar_face` 只查哨兵 `--date` 当日文件——
  **G2 红 = 当日 18:01 v2 管道未产出当日文件（真 v2 侧失败信号），与
  0925「缺口」零关联**；哨兵 docstring「23:05 幂等自愈」双重陈旧
  （时刻 R286 已迁 22:00 + 自愈面不存在），冻结武器 45eeae97 不改，
  以代码行为为准。
- **消费者零命中**：链 `LATEST_BAR`=词法最大（0924，09-28 前各夜不变）；
  spine 20 会话不含假日（advance 窗口=spine 子集）；09-25 刷新五阶段
  全 rc=0（court_build 在无 0925 文件下已实证通过，10-08 窗前 court
  重建不受影响）；`pipeline_20260925.log` 恰等 `[18:01:03] 休市日, 跳过`。

**09-26/09-27 同形预期**：两日 18:01 v2 管道照常「休市日，跳过」（无当日
readiness manifest / daily 文件），周一 09-28 18:01 恢复产出
`daily_20260928.csv`——20:30 哨兵 G2 检查的正是它。

## 已知残留风险（2026-08-14 基线）

1. ~~**2022/2024 跨期未验证**~~ **已闭环（2026-08-15）**：fund_flow 2022-01→2025-07 段已回填
   （`scripts/backfill_fund_flow_history.py`，43 个月 847 交易日零失败日，宇宙覆盖
   2022=100%/2024=99.9%），跨期 court 重跑完毕
   （`data/reports/regime_gate_cross_period_court_20260815.json`）：
   2022 熊市 gated −1.12%/DD−13.2% vs ungated −2.19%/DD−14.8%（gate +1.1pp 且回撤更浅）；
   2024 gated +20.17% vs ungated +21.58%（gate 成本 −1.4pp）；叠加 2025H2（+0.26pp）——
   gate 在熊市显著加分、在强 tape 付小额成本，跨期结论：**保留**（无灾难性区间）。
2. **资金流条件 2 留待 owner 决策**：A/B 显示微弱正向不显著（被挡组 T+10 +0.78% vs
   通过组 +1.26%，CI 重叠），删除与否是真实取舍。重跑 `scripts/run_gate_cond_ab.py`。
3. **样本外面板仍小**：gate 接线后真实前向样本需时间累积；面板（被挡候选对照组）
   随每日运行自动增长。
4. **2026-08-14 台账重置**：`data/paper_trading_v2/archive/ledger-reset-20260814.sqlite3`
   为旧档，新档从 gate 语义下干净累积——新旧档 P&L 不可直接拼接比较。
5. **trend/MR 降权研究已撤销**（`13d7d9ec`，spec RESEARCH_RECONSTRUCTION_REJECTED）：
   审计口径与生产契约不一致，**禁止**再按该审计结果改 `DEFAULT_STRATEGY_WEIGHTS`。
