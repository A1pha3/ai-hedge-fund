#!/bin/bash
# v3 官方 Trial 夜间运维链 (2026-08-28, R54 Op2 建立; R55 补全 runbook 五步序列;
# R247 增第 6 阶段 settle-watch 结算滑单守卫; R248 增第 4 阶段 settle-preflight
# 结算预演; R251 增第 8 阶段 settle-gate 结算周就绪门留痕; R260 增第 9 阶段
# outcome — plan-line 幂等注册 + 到期 outcome 终结化)
#
# runbook 权威日度序列 (docs/runbooks/v3-trial-launch.md 「日度驱动」) 的自动化,
# 由 daily_daemon.sh 的 22:00 触发点串行调用 (2026-09-25 R286 前为 23:05;
# 也可手动单跑):
#
# 八阶段 (顺序执行, 单阶段失败不中止后续, 整体 rc = 失败阶段数):
#   1. fetch    — bar 源幂等续传 (scripts/btst_court_fetch.py, runbook 2b 前置)
#   2. seed     — 首夜 bootstrap: regime 证据播种 (v3_trial_bootstrap.py
#                 seed-evidence), 与 decide 共用双门; 缺席则 decide execute 在
#                 官方栈构造处以 evidence_not_seeded/bars_store_not_seeded
#                 冷读拒绝 (R37 守卫)。regime 观察是单 id 修正链且首夜后由
#                 decide 逐会话追加 (runbook), 故 trial 开工 (decisions 库在位)
#                 后本阶段 skip; 首夜 crash 重试若异时刻重放会 seed_conflict
#                 (typed, 只记失败不停链) — decide 复用首播观察照常收敛。
#   3. decide   — 今日信号会话决策 (v3_trial_session.py decide --execute)
#                 门: 本地时刻 >= 21:30 (R286 前为 23:00=15:00 UTC; 随链
#                 时刻 23:05→22:00 同批前移, 24h 窗语义不变) 且今日
#                 readiness manifest 在位; 缺一为 skipped 记录而非失败 —
#                 decide 窗口只开 24h, 错过即由 finalize-missed 走 NO_RUN,
#                 绝不回头补 decide (R41 前向唯序纪律)。R57 三分类: 『无
#                 manifest』按权威日历分流 — 交易日响亮失败
#                 trading_day_no_manifest (烧会话不可再静默假绿); 周末/假日
#                 维持静默; 日历过期/不可读响亮 calendar_stale/calendar_unresolved。
#   4. settle-preflight — 结算预演 (R248, runbook 日度步 6 自动化): decide 后
#                 advance 前冷读 v3_trial_evidence --json closure 段, OPEN lot
#                 存在且 earliest target_exit_session 距 latest_bar_session
#                 ≤ 5 日历日 → 子进程调 v3_settlement_preflight.py (R246 工具,
#                 隔离副本预演, 生产 root 字节级零写自证) → PREFLIGHT_OK 单行
#                 绿记录; 零 OPEN / 距离超窗 → PREFLIGHT_SKIP 绿记录; 预演
#                 rc=3 / rc=4 root mutated / evidence 失败 / 形态漂移 → FAILS
#                 响亮 (预演失败不阻断真实 advance — 宪法 #9 义务照常)。
#                 结算当晚 fetch 已拉真实 bar (预演 bar 源=真实源, 缺失会话才
#                 合成平价链) → 同夜先 dress rehearsal 再真实 advance。
#   5. advance  — 执行窗口单窗推进 (v3_trial_session.py advance --execute;
#                 R223 Op1 单窗化, R224 Op1 continuation): 每夜恰一次,
#                 信号会话 = 枚举器选出的 frontier-owning pair (最新 bar
#                 在 deepest advanceable pair 视野内 → 该 pair; 超出 →
#                 earliest covering pair 的 continuation 窗口, R224 门放
#                 宽为验证式后驱动出场尾段), through = min(评估日, 最新
#                 bar)。最新 bar 超出一切 pair 窗口 → rc=0
#                 pending_exit_horizon_breach 响亮披露 (rollover 尾段无
#                 驱动窗口)。枚举面 fail-closed: 决策库/spine/
#                 decision_json 分歧 → 阶段失败; 冷读只见已 checkpoint
#                 主文件: crash 残留 WAL 的 pair 本夜不可见 →
#                 skipped_no_pairs, 次夜追平 (失败方向=欠推进)。
#   6. finalize — 错过会话 NO_RUN 补记 (v3_trial_session.py finalize-missed --execute)
#   7. settle-watch — 结算滑单守卫 (R247, 只读零写): 冷读 v3_trial_evidence.py
#                 --json closure 段 (R245 单一实现), 任一臂 OPEN lot
#                 exit_overdue=true (target <= latest bar, 同日边界即逾期)
#                 → rc=4 settlement_slipped 计入 FAILS 响亮。结算顺延场景
#                 (一字板/停牌 UNKNOWN, 宪法 #9 义务顺延) advance 照样
#                 rc=0 ok — 本阶段把滑单当晚变响亮, 未到期 pending /
#                 已结算 settled 绿记录留痕 (每夜结算事实轨迹)。
#   8. settle-gate — 结算周就绪门留痕 (R251, 只读零写, runbook 日度步 8 自动化):
#                 R249 就绪门从手动读面固化为链内每夜就绪判定 (R247/R248 同款
#                 「手动→链内」先例 — R250 Op1 next_trigger 要求夜链后复跑
#                 就绪门, 该复跑依赖操作员在场 = R248 已定谳的结算周单点)。
#                 子进程调 v3_settlement_week_gate.py (聚合 identity/quiescence/
#                 evidence/closure/exit_preflight/bar_source 六检, 自带 root/
#                 identity 树 digest 前后零突变 rc=4 自证): rc=0 且恰一绿判定
#                 行 → 绿记录留痕; rc=1 GATE_NOT_READY 计入 FAILS 响亮 (需要
#                 人, 不重跑 gate 消红); rc=3 / rc=4 / 判定行漂移 → FAILS
#                 fail-closed。门是聚合读面 — 链内各阶段失败本就响亮, 本阶段
#                 把「链全绿但就绪从未被门过」的组合红每夜强制披露; 09-22
#                 结算夜后 SETTLED 判定自动入史 (结算事实轨迹收口行)。
#
# 每阶段一条 JSONL 记录进 logs/cron/v3_nightly_history.jsonl
# (date/stage/rc/detail); seed/decide/advance/finalize 的 rc=2 typed 拒绝如实
# 转记 code。解释器 preflight 失败 → 恰一条失败记录 + exit 97 + 零阶段调用
# (镜像 daily_daemon R54 Op1 语义)。
#
# selftest 注入面 (--selftest-once + V3N_* 环境变量) 供 hermetic 测试:
# 零锁、零 pid、零生产 trial root 触碰。生产默认 (V3N_* 未设) 即官方栈参数。

set -u

REPO="${V3N_REPO:-/Volumes/mini_matrix/github/a1pha3/quant/ai-hedge-fund-fork}"
PY="${V3N_PY:-$REPO/.venv/bin/python}"
# pair 枚举器解释器独立注入面: 生产 = $PY (preflight 已保证可用; 枚举纯 stdlib);
# hermetic 测试指向真实 python3 (控制 stub 对 -c 形态只回探活结果, 不真执行)
ENUM_PY="${V3N_ENUM_PY:-$PY}"
# settle-watch consumer 解释器独立注入面 (R247): 生产 = $PY (consumer 纯 stdlib,
# 其子进程调用的证据 CLI 需要 src 导入面故同 $PY); hermetic 测试指向真实
# python3 (ENUM_PY 同款理由), 证据 CLI 另经 V3N_EVIDENCE_CLI 注入 canned stub。
SETTLE_PY="${V3N_SETTLE_PY:-$PY}"
EVIDENCE_CLI="${V3N_EVIDENCE_CLI:-scripts/v3_trial_evidence.py}"
# settle-preflight consumer 解释器独立注入面 (R248): 生产 = $PY (consumer 纯
# stdlib); 预演 CLI 另经 V3N_PREFLIGHT_CLI 注入 (默认 R246 预演工具, 生产
# root 字节级零写自证); 副本落 V3N_PREFLIGHT_SCRATCH (成功即清理)。
PREFLIGHT_PY="${V3N_PREFLIGHT_PY:-$PY}"
PREFLIGHT_CLI="${V3N_PREFLIGHT_CLI:-scripts/v3_settlement_preflight.py}"
PREFLIGHT_SCRATCH="${V3N_PREFLIGHT_SCRATCH:-$REPO/data/tmp/v3_settlement_preflight}"
# settle-gate 就绪门 CLI 注入面 (R251): 生产 = $PY 直跑 R249 工具 (gate 自锚
# REPO_ROOT 导入面, cwd 语义无关); hermetic 测试注入真实解释器 + bash/python
# 桩 (V3N_PY 控制 stub 对脚本形态只记 argv 后静默 exit 0, 不能承载判定行)。
GATE_PY="${V3N_GATE_PY:-$PY}"
GATE_CLI="${V3N_GATE_CLI:-scripts/v3_settlement_week_gate.py}"
TRIAL_CLI="${V3N_TRIAL_CLI:-scripts/v3_trial_session.py}"
BOOTSTRAP_CLI="${V3N_BOOTSTRAP_CLI:-scripts/v3_trial_bootstrap.py}"
FETCH="${V3N_FETCH:-scripts/btst_court_fetch.py}"
# 数据路径默认全部锚定 $REPO 绝对化 (R56 首夜实锤: 相对 trial-root 在
# BlobStore 构造处被 canonical-absolute 守卫拒绝 blob_root_not_canonical —
# R31 路径纪律要求调用方供 canonical 绝对路径, 脚本不得依赖 cd 后的相对语义)
IDENTITY_DIR="${V3N_IDENTITY_DIR:-$REPO/data/v3_governance_identity}"
TRIAL_ROOT="${V3N_TRIAL_ROOT:-$REPO/data/v3_trial_root}"
TRIAL_ID="${V3N_TRIAL_ID:-trial-btst-regime-r1}"
RESEARCH_PROGRAM="${V3N_RESEARCH_PROGRAM:-research.btst.regime}"
CALENDAR="${V3N_CALENDAR:-$REPO/data/reports/trade_calendar.json}"
BAR_SOURCE="${V3N_BAR_SOURCE:-$REPO/data/research/btst_court/raw/daily}"
DATA_DIR="${V3N_DATA_DIR:-$REPO/data}"
REPORTS_DIR="${V3N_REPORTS_DIR:-$REPO/data/reports}"
HISTORY="${V3N_HISTORY:-$REPO/logs/cron/v3_nightly_history.jsonl}"
# decide 双门开窗: 链 22:00 触发 (R286, 原 23:05) 需窗先开; 21:30 给手动
# 早跑留余量, 距 A 股收盘 15:00/manifest 18:01 均有数小时数据 settled 期
DECIDE_GATE="${V3N_DECIDE_GATE:-2130}"
NOW_HHMM="${V3N_NOW_HHMM:-$(date +%H%M)}"
TODAY_COMPACT="${V3N_TODAY:-$(date +%Y%m%d)}"
TODAY_DASH="${TODAY_COMPACT:0:4}-${TODAY_COMPACT:4:2}-${TODAY_COMPACT:6:2}"

# advance 窗口枚举器 (immutable 冷读, 零写入; R35/R37 冷读纪律; R223 Op1
# entry-aware 单窗契约; R224 Op1 frontier-owning continuation 窗口): 输出
# 恰两形态行 —
#   "ADVANCE <S*> <A_S*>"   S* = 被选 advance 窗口的信号会话, A_S* = 其
#                           spine 评估日 (切片末端)。选择: 最新 bar F 在
#                           deepest advanceable pair (S <= min_entry, 无任
#                           何入场时 = 最新 pair) 视野内 → 该 pair (与 R223
#                           逐字节兼容); F 超出其视野 → earliest pair with
#                           assessment >= F (continuation 窗口, R224 门放
#                           宽后合法驱动出场尾段);
#   ["BREACH <P,...>"]      F 超出一切 pair 窗口时列出评估窗已耗尽的 RUN
#                           pair (rollover 尾段无驱动窗口, 上层 rc=0 响亮
#                           披露; R223 的 v1 BREACH「P > S* 即搁浅」随门放
#                           宽废止)。
# decisions 库缺失/无表 = 尚无 pair (合法形态, 空输出);
# fail-closed: 决策库与 spine 分歧 (pair 会话缺 T+10 注册 / spine 缺失) /
# decision_json 列缺失 / json 畸形 / RUN 决策缺 target_entry_session →
# 非零退出 → 阶段失败, 绝不静默跳过 (P2-1: 宽吞会假装没看到坏记录)。
PAIR_ENUM_PY=$(cat <<'PYEOF'
import json
import sqlite3
import sys
from pathlib import Path

decisions_db, spine_db, program = sys.argv[1], sys.argv[2], sys.argv[3]
latest_bar = sys.argv[4] if len(sys.argv) > 4 else ""
if not Path(decisions_db).is_file():
    print("")
    raise SystemExit(0)
conn = sqlite3.connect(f"file:{decisions_db}?mode=ro&immutable=1", uri=True)
try:
    rows = conn.execute(
        "SELECT signal_session, decision_json FROM trial_arm_decisions"
        " ORDER BY signal_session"
    ).fetchall()
except sqlite3.OperationalError as exc:
    if "no such table" in str(exc):
        print("")
        raise SystemExit(0)
    print(exc, file=sys.stderr)
    raise SystemExit(3)
finally:
    conn.close()
if not rows:
    print("")
    raise SystemExit(0)
if not Path(spine_db).is_file():
    print("spine missing", file=sys.stderr)
    raise SystemExit(3)
conn = sqlite3.connect(f"file:{spine_db}?mode=ro&immutable=1", uri=True)
try:
    spine_rows = conn.execute(
        "SELECT signal_session, assessment_date FROM expected_sessions"
        " WHERE research_program_id = ?",
        (program,),
    ).fetchall()
except sqlite3.OperationalError as exc:
    print(exc, file=sys.stderr)
    raise SystemExit(3)
finally:
    conn.close()
assessments = dict(spine_rows)
pairs = []
entries = []
for session, decision_json in rows:
    if session not in assessments:
        print(f"pair session {session} absent from spine", file=sys.stderr)
        raise SystemExit(3)
    if session not in pairs:
        pairs.append(session)
    try:
        decision = json.loads(decision_json)
    except (json.JSONDecodeError, TypeError):
        print(f"decision_json unparseable at {session}", file=sys.stderr)
        raise SystemExit(3)
    if not isinstance(decision, dict):
        print(f"decision_json not an object at {session}", file=sys.stderr)
        raise SystemExit(3)
    entry = decision.get("target_entry_session")
    if entry is not None:
        if not isinstance(entry, str) or len(entry) != 10 or entry[4] != "-":
            print(f"target_entry_session malformed at {session}", file=sys.stderr)
            raise SystemExit(3)
        entries.append((session, entry))
    elif "artifact_kind" in decision:
        # kernel 决策工件 (RUN 形态) 缺 target_entry_session = 键漂移 —
        # 不得静默冒充 no-trade (min_entry 派生错误会让 nightly 误选窗口)
        print(f"decision artifact missing target_entry_session at {session}",
              file=sys.stderr)
        raise SystemExit(3)
# R223 Op1: 单窗取 deepest advanceable pair (S <= min_entry, R216 门与 CLI
# 冻结切片合取下的满覆盖窗), 无任何入场时取最新 pair (现行行为兼容)。
# R224 Op1: 门放宽为验证式 (已终结入场行可越过) 后, 最新 bar F 超出该窗
# 视野时取 earliest pair with assessment >= F —— continuation 窗口驱动
# 出场尾段 (重叠会话按幂等键收敛, 窗口前开仓持仓由 runner 从臂台账种子);
# F 超出一切 pair 窗口 = rollover 尾段无驱动窗口 → BREACH v2 披露 (评估
# 窗已耗尽的 RUN pair; R223 v1 的「P > S* 即搁浅」语义随门放宽废止)。
if entries:
    min_entry = min(e for _, e in entries)
    advanceable = [s for s in pairs if s <= min_entry]
    if not advanceable:
        print("no advanceable pair: min_entry precedes every pair", file=sys.stderr)
        raise SystemExit(3)
    star = advanceable[-1]
else:
    star = pairs[-1]
breach = []
if latest_bar and assessments[star] < latest_bar:
    covering = [
        s for s in pairs if s < latest_bar and assessments[s] >= latest_bar
    ]
    if covering:
        star = covering[0]
    elif entries:
        breach = sorted({s for s, _ in entries if assessments[s] < latest_bar})
print(f"ADVANCE {star} {assessments[star]}")
if breach:
    print("BREACH " + ",".join(breach))
PYEOF
)

cd "$REPO" || { echo "cd fail" >&2; exit 80; }

# settle-watch consumer (R247; 纯 stdlib, 零写入): 子进程调 V3N_EVIDENCE_CLI
# --json 冷读 closure 段, 输出恰一行 SETTLED/PENDING/SLIPPED; exit 0/0/4;
# 证据 CLI 失败/JSON 畸形/closure 缺席/open_lots 形态漂移/open_positions 与
# open_lots 计数背离 (R247 Op2) → exit 3 fail-closed。
# 滑单谓词零复制: exit_overdue 由 v3_trial_evidence closure 段单一实现计算
# (R245: target <= latest bar, 同日边界即逾期 — M6b)。
SETTLE_WATCH_PY=$(cat <<'PYEOF'
import json
import subprocess
import sys


def _fail(reason):
    print(reason, file=sys.stderr)
    raise SystemExit(3)


def main():
    evidence_cli, trial_root, trial_id, calendar = sys.argv[1:5]
    proc = subprocess.run(
        [sys.executable, evidence_cli,
         "--trial-root", trial_root,
         "--trial-id", trial_id,
         "--calendar", calendar,
         "--json"],
        capture_output=True, text=True, timeout=600,
    )
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        detail = tail[-1][:120] if tail else "rc=%d" % proc.returncode
        _fail("settle_watch_evidence_cli_failed:" + detail)
    try:
        doc = json.loads(proc.stdout)
    except json.JSONDecodeError:
        _fail("settle_watch_json_malformed")
    if not isinstance(doc, dict) or not isinstance(doc.get("closure"), dict):
        _fail("settle_watch_closure_missing")
    closure = doc["closure"]
    arms = closure.get("arms")
    if not isinstance(arms, dict) or not arms:
        _fail("settle_watch_closure_arms_missing")
    status = closure.get("status")
    tags = []
    overdue = []
    open_total = 0
    targets = []
    for arm_name, arm in sorted(arms.items()):
        if not isinstance(arm, dict):
            _fail("settle_watch_arm_shape:" + arm_name)
        arm_lots = arm.get("open_lots")
        if arm_lots is None:
            _fail("settle_watch_open_lots_missing:" + arm_name)
        if not isinstance(arm_lots, list):
            _fail("settle_watch_open_lots_shape:" + arm_name)
        # open_positions (R245 closure 同源计数) 与 itemized open_lots 背离
        # = 载荷漂移 — 静默会把漏报的 OPEN lot 当 SETTLED 假绿 (R247 Op2 补钉)
        positions = arm.get("open_positions")
        if positions is not None and positions != len(arm_lots):
            _fail("settle_watch_positions_mismatch:" + arm_name)
        for lot in arm_lots:
            if not isinstance(lot, dict):
                _fail("settle_watch_lot_shape:" + arm_name)
            security = lot.get("security_id")
            target = lot.get("target_exit_session")
            if not isinstance(security, str) or not isinstance(target, str):
                _fail("settle_watch_lot_fields:" + arm_name)
            open_total += 1
            targets.append(target)
            tag = security + "@" + target
            if tag not in tags:
                tags.append(tag)
            if lot.get("exit_overdue") is True:
                overdue.append(tag)
    if overdue:
        print("SLIPPED lots=" + "+".join(tags) + " closure=" + str(status))
        return 4
    if open_total == 0:
        print("SETTLED open=0 closure=" + str(status))
        return 0
    print("PENDING open=%d target=%s closure=%s"
          % (open_total, min(targets), str(status)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
PYEOF
)

PREFLIGHT_CONSUMER_PY=$(cat <<'PYEOF'
import json
import subprocess
import sys
from datetime import date

# 结算窗近邻: earliest target_exit_session 距 latest_bar_session 的日历日
# 上限 (runbook 步 6 「结算日前夜起」的机械投影; 5 日覆盖节假日垫, 距离恰
# 5 触发, 负距离=滑单顺延夜照常预演提供诊断, 静默跳过只属零义务/超窗)。
HORIZON_DAYS = 5


def _fail(reason):
    print(reason, file=sys.stderr)
    raise SystemExit(3)


def main():
    (evidence_cli, preflight_cli, trial_root, trial_id, identity_dir,
     calendar, bar_source, scratch_root) = sys.argv[1:9]
    proc = subprocess.run(
        [sys.executable, evidence_cli,
         "--trial-root", trial_root,
         "--trial-id", trial_id,
         "--calendar", calendar,
         "--json"],
        capture_output=True, text=True, timeout=600,
    )
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        detail = tail[-1][:120] if tail else "rc=%d" % proc.returncode
        _fail("preflight_evidence_cli_failed:" + detail)
    try:
        doc = json.loads(proc.stdout)
    except json.JSONDecodeError:
        _fail("preflight_json_malformed")
    if not isinstance(doc, dict) or not isinstance(doc.get("closure"), dict):
        _fail("preflight_closure_missing")
    closure = doc["closure"]
    arms = closure.get("arms")
    if not isinstance(arms, dict) or not arms:
        _fail("preflight_closure_arms_missing")
    targets = []
    for arm_name, arm in sorted(arms.items()):
        if not isinstance(arm, dict):
            _fail("preflight_arm_shape:" + arm_name)
        arm_lots = arm.get("open_lots")
        if arm_lots is None:
            _fail("preflight_open_lots_missing:" + arm_name)
        if not isinstance(arm_lots, list):
            _fail("preflight_open_lots_shape:" + arm_name)
        # open_positions (R245 closure 同源计数) 与 itemized open_lots 背离
        # = 载荷漂移 — 静默会把有义务世界当 SKIP no_open 假绿 (R247 Op2
        # 固定审查位的同款镜像)
        positions = arm.get("open_positions")
        if positions is not None and positions != len(arm_lots):
            _fail("preflight_positions_mismatch:" + arm_name)
        for lot in arm_lots:
            if not isinstance(lot, dict):
                _fail("preflight_lot_shape:" + arm_name)
            target = lot.get("target_exit_session")
            if not isinstance(target, str):
                _fail("preflight_lot_fields:" + arm_name)
            targets.append(target)
    if not targets:
        print("PREFLIGHT_SKIP no_open")
        return 0
    latest_bar = closure.get("latest_bar_session")
    if not isinstance(latest_bar, str):
        # OPEN 在场而 bar 视野未知: imminence 无法诚实判定, fail-closed
        _fail("preflight_bar_horizon_unknown")
    try:
        earliest = min(targets)
        gap = (date.fromisoformat(earliest)
               - date.fromisoformat(latest_bar)).days
    except ValueError:
        _fail("preflight_date_malformed")
    if gap > HORIZON_DAYS:
        print("PREFLIGHT_SKIP not_imminent target=%s bar=%s"
              % (earliest, latest_bar))
        return 0
    rehearsal = subprocess.run(
        [sys.executable, preflight_cli,
         "--trial-root", trial_root,
         "--identity-dir", identity_dir,
         "--trial-id", trial_id,
         "--calendar", calendar,
         "--bar-source", bar_source,
         "--scratch-root", scratch_root],
        capture_output=True, text=True, timeout=3600,
    )
    if rehearsal.returncode == 4:
        print("preflight_root_mutated", file=sys.stderr)
        raise SystemExit(4)
    if rehearsal.returncode != 0:
        tail = (rehearsal.stderr or rehearsal.stdout or "").strip().splitlines()
        detail = tail[-1][:160] if tail else "rc=%d" % rehearsal.returncode
        _fail("preflight_rehearsal_failed:" + detail)
    try:
        report = json.loads(rehearsal.stdout)
    except json.JSONDecodeError:
        _fail("preflight_report_malformed")
    if not isinstance(report, dict) or report.get("ok") is not True:
        _fail("preflight_report_not_ok")
    print("PREFLIGHT_OK exit=%s arms=%s"
          % (report.get("exit_session"), len(report.get("settlements") or [])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
PYEOF
)

record() {  # <stage> <rc> <detail>
    mkdir -p "$(dirname "$HISTORY")" 2>/dev/null
    if ! printf '{"date":"%s","stage":"%s","rc":%s,"detail":"%s"}\n' \
            "$(date +%Y%m%d)" "$1" "$2" "$3" >> "$HISTORY"; then
        echo "[v3-nightly] 警告: 阶段记录写盘失败 ($HISTORY)" >&2
    fi
}

typed_code() {  # 从 CLI 失败 JSON 提取权威 code (契约: {"ok": false, "code": ...})
    printf '%s' "$1" | grep -o '"code": "[a-z_]*"' | head -1 | cut -d'"' -f4
}

case "${1:-}" in
    ""|--selftest-once) : ;;
    *) echo "用法: v3_trial_nightly.sh [--selftest-once]" >&2; exit 64 ;;
esac

# ---- 解释器 preflight (R54 Op1 语义) ----
if ! "$PY" -c pass >/dev/null 2>&1; then
    echo "[$(date '+%F %T')] [v3-nightly] 解释器不可用 — 放弃本轮夜间链"
    record "preflight" 7 "interpreter_unavailable"
    exit 97
fi

FAILS=0

# ---- 阶段 1: bar 源刷新 (幂等续传, 失败只记录 — advance 面会在 bar 缺失时 fail-closed) ----
echo "[$(date '+%F %T')] [v3-nightly] === 阶段 fetch: bar 源刷新 ==="
"$PY" "$FETCH"
rc=$?
if [ "$rc" -eq 0 ]; then
    record "fetch" 0 "ok"
else
    echo "[$(date '+%F %T')] [v3-nightly] bar 源刷新失败 rc=$rc (明日 advance 将缺今日 bar, 请人工介入)"
    record "fetch" "$rc" "fetch_failed"
    FAILS=$((FAILS + 1))
fi

# ---- seed/decide 共用双门: decide 窗口 (21:30 北京后, R286 前为 23:00) + 今日 manifest 在位 ----
MANIFEST="$REPORTS_DIR/daily_action_readiness_${TODAY_COMPACT}.json"
# 10# 强制十进制: 00-09 时段的 HHMM 前导零否则落 bash 八进制报错语义
if [ "$((10#$NOW_HHMM))" -lt "$((10#$DECIDE_GATE))" ]; then
    GATE_REASON="skipped_gate_closed"
elif [ ! -f "$MANIFEST" ]; then
    GATE_REASON="skipped_no_manifest"
else
    GATE_REASON=""
fi

# ---- 阶段 2: seed 首夜 bootstrap (decide 的栈构造硬前提, runbook 日度步 2) ----
# trial 开工 (decisions 库在位 = 首 decide 已发生) 后 regime 修正链归 decide
# 所有, 再播必 seed_conflict (单 id 单线程序列) — 结构性 skip, 不留每夜噪音。
if [ -n "$GATE_REASON" ]; then
    echo "[$(date '+%F %T')] [v3-nightly] seed 跳过: $GATE_REASON"
    record "seed" 0 "$GATE_REASON"
elif [ -f "$TRIAL_ROOT/decisions.sqlite3" ]; then
    echo "[$(date '+%F %T')] [v3-nightly] seed 跳过: trial 已开工 (decisions 库在位), regime 链归 decide"
    record "seed" 0 "skipped_trials_underway"
else
    echo "[$(date '+%F %T')] [v3-nightly] === 阶段 seed: $TODAY_DASH regime 播种 ==="
    OUT=$("$PY" "$BOOTSTRAP_CLI" seed-evidence \
        --identity-dir "$IDENTITY_DIR" \
        --trial-root "$TRIAL_ROOT" \
        --calendar "$CALENDAR" \
        --now "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
        --execute \
        --readiness-manifest "$MANIFEST" \
        --signal-session "$TODAY_DASH" \
        --data-dir "$DATA_DIR" 2>&1)
    rc=$?
    printf '%s\n' "$OUT"
    if [ "$rc" -eq 0 ]; then
        record "seed" 0 "ok"
    else
        CODE=$(typed_code "$OUT")
        echo "[$(date '+%F %T')] [v3-nightly] seed 类型化拒绝 rc=$rc code=${CODE:-unknown}"
        record "seed" "$rc" "${CODE:-seed_failed}"
        FAILS=$((FAILS + 1))
    fi
fi

# ---- 阶段 3: decide 今日信号会话 (窗口 + manifest 双门; R57 三分类收口) ----
if [ -n "$GATE_REASON" ]; then
    if [ "$GATE_REASON" = "skipped_no_manifest" ]; then
        # R57: 『无 manifest』不再一律静默。管道以 manifest 存在为交易日代理 →
        # 交易日管道失败 (当日官方会话被烧, R41 前向唯序下不可回头补 decide)
        # 与休市日设计性跳过在历史里逐字节不可区分、链 rc=0 假绿。权威交易日历
        # (与管道同源) 可判今日是否交易日, 三分类:
        #   今日 ∈ 日历              → trading_day_no_manifest (rc=4, 响亮:
        #                               decide 窗约 24h, 当晚人工补跑可救);
        #   今日 ∉ 日历 且 ≤ max     → 周末/假日, 维持设计性静默 skip;
        #   今日 > max (过期)/不可读 → calendar_stale/calendar_unresolved
        #                               (rc=4, 分类不可信即运维缺口, fail-closed)。
        # seed 同门静默 skip 保持: 首夜种子缺席由 decide 响亮信号承载, 不双计。
        CAL_MAX=""
        if [ -r "$CALENDAR" ]; then
            CAL_MAX=$(grep -oE '"[0-9]{8}"' "$CALENDAR" 2>/dev/null | tr -d '"' | LC_ALL=C sort | tail -1)
        fi
        if grep -q "\"$TODAY_COMPACT\"" "$CALENDAR" 2>/dev/null; then
            echo "[$(date '+%F %T')] [v3-nightly] decide 失败: 交易日无 readiness manifest (上游管道失败/未产出) — decide 窗约 24h, 当晚人工补跑可救"
            record "decide" 4 "trading_day_no_manifest"
            FAILS=$((FAILS + 1))
        elif [ -z "$CAL_MAX" ]; then
            echo "[$(date '+%F %T')] [v3-nightly] decide 失败: 权威日历不可读/缺失 ($CALENDAR) — 无法分类今日是否交易日, fail-closed"
            record "decide" 4 "calendar_unresolved"
            FAILS=$((FAILS + 1))
        elif [ "$TODAY_COMPACT" \> "$CAL_MAX" ]; then
            echo "[$(date '+%F %T')] [v3-nightly] decide 失败: 权威日历过期 (max=$CAL_MAX < 今日 $TODAY_COMPACT) — 请刷新日历"
            record "decide" 4 "calendar_stale"
            FAILS=$((FAILS + 1))
        else
            echo "[$(date '+%F %T')] [v3-nightly] decide 跳过: 非交易日无 manifest (休市日设计性跳过)"
            record "decide" 0 "skipped_no_manifest"
        fi
    else
        echo "[$(date '+%F %T')] [v3-nightly] decide 跳过: $GATE_REASON"
        record "decide" 0 "$GATE_REASON"
    fi
else
    echo "[$(date '+%F %T')] [v3-nightly] === 阶段 decide: $TODAY_DASH ==="
    # ---- R267 链级门: spine 成员预检 (post-spine 毒 pair 防线, owner 批准后 apply) ----
    # R266 Op1 PoC 实证: decide 路径零 spine 成员检查 (R45 只拦 NO_RUN 终态 /
    # is_enrolled 零消费点 / R32 只查全 spine 非空), 今日 ∉ expected_sessions 时
    # decide 仍全程走通并落 spine 外 pair (绿记录中毒), 同夜起 advance 枚举器
    # rc=3 pair_enumeration_failed 永久红 → 全持仓出场驱动停摆 (宪法 #9 义务搁浅)。
    # 本门只拦链面 stage 3: 今日 ∈ spine → 既有语义逐字节不变 (五夜裁决链
    # 09-21..24 全在 spine, 零干扰); 今日 ∉ spine → 绿跳过 skipped_post_spine
    # (decide 面设计性终点; 错过会话的官方出口仍是 finalize-missed, R41 前向
    # 唯序); spine 缺失/查询失败 → spine_unresolved rc=4 fail-closed (绝不静默
    # 当作未注册, P2-1 纪律)。谓词与 advance 枚举器同源 (expected_sessions
    # WHERE research_program_id), 冷读 immutable=1 零写痕。
    SPINE_HIT=$("$PY" - "$TRIAL_ROOT/spine.sqlite3" "$TODAY_DASH" "$RESEARCH_PROGRAM" <<'PYSPINE'
import sqlite3
import sys
from pathlib import Path

spine_db, session, program = sys.argv[1], sys.argv[2], sys.argv[3]
if not Path(spine_db).is_file():
    print("spine missing", file=sys.stderr)
    raise SystemExit(3)
conn = sqlite3.connect(f"file:{spine_db}?mode=ro&immutable=1", uri=True)
try:
    row = conn.execute(
        "SELECT 1 FROM expected_sessions"
        " WHERE signal_session = ? AND research_program_id = ?",
        (session, program),
    ).fetchone()
except sqlite3.OperationalError as exc:
    print(exc, file=sys.stderr)
    raise SystemExit(3)
finally:
    conn.close()
raise SystemExit(0 if row else 1)
PYSPINE
    )
    SPINE_RC=$?
    SPINE_OK=1
    if [ "$SPINE_RC" -eq 1 ]; then
        echo "[$(date '+%F %T')] [v3-nightly] decide 跳过: 今日 $TODAY_DASH ∉ spine expected_sessions (post-spine; 会话真相前向唯序, 官方出口 finalize-missed)"
        record "decide" 0 "skipped_post_spine"
        SPINE_OK=0
    elif [ "$SPINE_RC" -ne 0 ]; then
        echo "[$(date '+%F %T')] [v3-nightly] decide 失败: spine 成员预检不可用 rc=$SPINE_RC ($TRIAL_ROOT/spine.sqlite3) — fail-closed"
        record "decide" 4 "spine_unresolved"
        FAILS=$((FAILS + 1))
        SPINE_OK=0
    fi
    if [ "$SPINE_OK" -eq 1 ]; then
    OUT=$("$PY" "$TRIAL_CLI" decide \
        --identity-dir "$IDENTITY_DIR" \
        --trial-root "$TRIAL_ROOT" \
        --trial-id "$TRIAL_ID" \
        --research-program "$RESEARCH_PROGRAM" \
        --calendar "$CALENDAR" \
        --now "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
        --execute \
        --readiness-manifest "$MANIFEST" \
        --signal-session "$TODAY_DASH" \
        --data-dir "$DATA_DIR" 2>&1)
    rc=$?
    printf '%s\n' "$OUT"
    if [ "$rc" -eq 0 ]; then
        record "decide" 0 "ok"
    else
        CODE=$(typed_code "$OUT")
        echo "[$(date '+%F %T')] [v3-nightly] decide 类型化拒绝 rc=$rc code=${CODE:-unknown}"
        record "decide" "$rc" "${CODE:-decide_failed}"
        FAILS=$((FAILS + 1))
    fi
    fi
fi

# ---- 阶段 4: settle-preflight 结算预演 (R248; runbook 日度驱动步 6 自动化) ----
# consumer 恰一行契约: rc=0 须恰一行 PREFLIGHT_OK/PREFLIGHT_SKIP (否则形态漂移
# fail-closed); rc=3 预演失败 / rc=4 预演改动生产 root (工具缺陷, 最响) 计入
# FAILS; 预演失败不阻断后续 advance (单阶段失败不停链, 宪法 #9 退出义务照常)。
echo "[$(date '+%F %T')] [v3-nightly] === 阶段 settle-preflight: 结算预演 ==="
OUT=$("$PREFLIGHT_PY" -c "$PREFLIGHT_CONSUMER_PY" \
    "$EVIDENCE_CLI" "$PREFLIGHT_CLI" "$TRIAL_ROOT" "$TRIAL_ID" \
    "$IDENTITY_DIR" "$CALENDAR" "$BAR_SOURCE" "$PREFLIGHT_SCRATCH" 2>&1)
rc=$?
printf '%s\n' "$OUT"
PREF_LINE_COUNT="$(printf '%s\n' "$OUT" | grep -cE '^PREFLIGHT_(OK|SKIP)')"
case "$rc" in
    0)
        DETAIL="$(printf '%s\n' "$OUT" | grep -E '^PREFLIGHT_(OK|SKIP)' | head -1)"
        if [ "$PREF_LINE_COUNT" -ne 1 ] || [ -z "$DETAIL" ]; then
            echo "[$(date '+%F %T')] [v3-nightly] settle-preflight 输出形态漂移 (非恰一行 PREFLIGHT*, fail-closed)"
            record "settle-preflight" 3 "settle_preflight_failed"
            FAILS=$((FAILS + 1))
        else
            record "settle-preflight" 0 "$DETAIL"
        fi
        ;;
    4)
        echo "[$(date '+%F %T')] [v3-nightly] 结算预演越界: 预演改动生产 root 字节 (preflight 工具缺陷, 请立即人工介入, 勿信该工具直至查明)"
        record "settle-preflight" 4 "preflight_root_mutated"
        FAILS=$((FAILS + 1))
        ;;
    *)
        echo "[$(date '+%F %T')] [v3-nightly] settle-preflight 失败 rc=$rc (fail-closed; 真实 advance 照常 — 宪法 #9 退出义务不因预演失败停)"
        record "settle-preflight" 3 "settle_preflight_failed"
        FAILS=$((FAILS + 1))
        ;;
esac

# ---- 阶段 5: advance 执行窗口推进 (runbook 日度步 4; R223 单窗 + R224 continuation) ----
# 每夜恰一次 advance: 信号会话 = 枚举器选出的 frontier-owning pair (S*),
# through = min(A_S*, bar 源最新会话)。F (最新 bar) 在 deepest advanceable
# pair (S <= min_entry) 视野内 → 该 pair (R223 语义逐字节兼容); F 超出其
# 视野 → earliest covering pair (assessment >= F) 的 continuation 窗口
# (R224 门放宽为验证式: 窗口起点之前的入场行须可证明已终结 —— fill 记录
# 或可证 no-fill —— 否则恒拒)。F 超出一切 pair 窗口 → rc=0
# pending_exit_horizon_breach 披露 (rollover 尾段无驱动窗口, 不计失败)。
# 枚举面 fail-closed: 决策库/spine 分歧、decision_json 形态漂移 → 阶段失败;
# 冷读只见已 checkpoint 主文件: crash 残留 WAL 的 pair 本夜不可见 →
# skipped_no_pairs, 次夜追平 (失败方向=欠推进)。
echo "[$(date '+%F %T')] [v3-nightly] === 阶段 advance: 执行窗口单窗推进 ==="
LATEST_BAR="$(ls "$BAR_SOURCE"/daily_*.csv 2>/dev/null \
    | sed -n 's/.*daily_\([0-9]\{8\}\)\.csv/\1/p' | sort | tail -1)"
LATEST_BAR_DASH=""
if [ -n "$LATEST_BAR" ]; then
    LATEST_BAR_DASH="${LATEST_BAR:0:4}-${LATEST_BAR:4:2}-${LATEST_BAR:6:2}"
fi
PAIR_ROWS="$("$ENUM_PY" -c "$PAIR_ENUM_PY" \
    "$TRIAL_ROOT/decisions.sqlite3" "$TRIAL_ROOT/spine.sqlite3" "$RESEARCH_PROGRAM" \
    "$LATEST_BAR_DASH")"
rc=$?
if [ "$rc" -ne 0 ]; then
    echo "[$(date '+%F %T')] [v3-nightly] advance pair 枚举失败 rc=$rc (决策库/spine/decision_json 分歧, fail-closed)"
    record "advance" "$rc" "pair_enumeration_failed"
    FAILS=$((FAILS + 1))
elif [ -z "$PAIR_ROWS" ]; then
    echo "[$(date '+%F %T')] [v3-nightly] advance 跳过: 尚无 pair (决策库缺失或零决策)"
    record "advance" 0 "skipped_no_pairs"
elif [ -z "$LATEST_BAR_DASH" ]; then
    echo "[$(date '+%F %T')] [v3-nightly] advance 跳过: bar 源无快照 ($BAR_SOURCE)"
    record "advance" 0 "skipped_no_bars"
else
    # 单窗契约: 枚举器输出恰一行 "ADVANCE <S*> <A_S*>" + 可选 "BREACH ..."
    # (多 ADVANCE 行 = 枚举器漂移, 行选取面 head/tail 一律不可达, fail-closed;
    #  R223 Op2 P15 钉)
    ADVANCE_ROWS="$(printf '%s\n' "$PAIR_ROWS" | sed -n 's/^ADVANCE //p')"
    ADVANCE_ROW_COUNT="$(printf '%s\n' "$ADVANCE_ROWS" | grep -c '.')"
    BREACH_ROW="$(printf '%s\n' "$PAIR_ROWS" | sed -n 's/^BREACH //p' | head -1)"
    # R310: BRE 交替 '\|' 是 GNU 扩展 — BSD grep 计数正确, 而 toybox
    # (brokered 宿主) 按字面量解析 → 同一输出被判形态漂移, advance 每夜
    # rc=3 选择性假红 (R309 定谳: 同输入 10-19..22 绿 / 10-24..25 红)。
    # 与同脚本其余判定谓词一致改用 ERE。
    if [ -z "$ADVANCE_ROWS" ] || [ "$ADVANCE_ROW_COUNT" -ne 1 ] || printf '%s' "$PAIR_ROWS" | grep -qvE '^ADVANCE |^BREACH '; then
        echo "[$(date '+%F %T')] [v3-nightly] advance 枚举输出形态漂移 (非恰一行 ADVANCE/BREACH 行, fail-closed)"
        record "advance" 3 "pair_enumeration_failed"
        FAILS=$((FAILS + 1))
    else
        ADVANCE_ROW="$ADVANCE_ROWS"
        S="${ADVANCE_ROW%% *}"; MAX_ASSESS="${ADVANCE_ROW##* }"
        THROUGH="$MAX_ASSESS"
        if [ "$LATEST_BAR_DASH" \< "$THROUGH" ]; then THROUGH="$LATEST_BAR_DASH"; fi
        if [ ! "$S" \< "$THROUGH" ]; then
            echo "[$(date '+%F %T')] [v3-nightly] advance 跳过 $S: through=$THROUGH 未越过信号会话 (T+1 bar 未到)"
            record "advance" 0 "skipped_no_new_bars:$S"
        else
            echo "[$(date '+%F %T')] [v3-nightly] advance 单窗 $S → $THROUGH (评估窗至 $MAX_ASSESS)"
            OUT=$("$PY" "$TRIAL_CLI" advance \
                --identity-dir "$IDENTITY_DIR" \
                --trial-root "$TRIAL_ROOT" \
                --trial-id "$TRIAL_ID" \
                --research-program "$RESEARCH_PROGRAM" \
                --calendar "$CALENDAR" \
                --now "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
                --execute \
                --signal-session "$S" \
                --through-session "$THROUGH" \
                --bar-source "$BAR_SOURCE" 2>&1)
            rc=$?
            printf '%s\n' "$OUT"
            if [ "$rc" -eq 0 ]; then
                record "advance" 0 "ok:$S->$THROUGH"
            else
                CODE=$(typed_code "$OUT")
                echo "[$(date '+%F %T')] [v3-nightly] advance 类型化拒绝 rc=$rc code=${CODE:-unknown} ($S)"
                record "advance" "$rc" "${CODE:-advance_failed}:$S"
                FAILS=$((FAILS + 1))
            fi
        fi
        if [ -n "$BREACH_ROW" ]; then
            echo "[$(date '+%F %T')] [v3-nightly] 警告: 最新 bar 超出一切 pair 窗口 (rollover 尾段无驱动窗口; 若仍有持仓其出场义务无法继续驱动, 以披露结案): $BREACH_ROW"
            record "advance" 0 "pending_exit_horizon_breach:$BREACH_ROW"
        fi
    fi
fi

# ---- 阶段 6: finalize-missed (幂等 NO_RUN 补记) ----
echo "[$(date '+%F %T')] [v3-nightly] === 阶段 finalize: 错过会话补记 ==="
OUT=$("$PY" "$TRIAL_CLI" finalize-missed \
    --identity-dir "$IDENTITY_DIR" \
    --trial-root "$TRIAL_ROOT" \
    --trial-id "$TRIAL_ID" \
    --research-program "$RESEARCH_PROGRAM" \
    --calendar "$CALENDAR" \
    --now "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    --execute 2>&1)
rc=$?
printf '%s\n' "$OUT"
if [ "$rc" -eq 0 ]; then
    record "finalize" 0 "ok"
else
    CODE=$(typed_code "$OUT")
    echo "[$(date '+%F %T')] [v3-nightly] finalize 类型化拒绝 rc=$rc code=${CODE:-unknown}"
    record "finalize" "$rc" "${CODE:-finalize_failed}"
    FAILS=$((FAILS + 1))
fi

# ---- 阶段 7: settle-watch 结算滑单守卫 (R247; 只读零写, runbook 日度步 7) ----
# consumer 恰一行契约: rc=0 须恰一行 SETTLED/PENDING (否则形态漂移 fail-closed);
# rc=4 → settlement_slipped 计入 FAILS (响亮, R57 trading_day_no_manifest 同款);
# 其余 rc → settle_watch_failed fail-closed (证据 CLI 失败/JSON 畸形/closure 缺席)。
echo "[$(date '+%F %T')] [v3-nightly] === 阶段 settle-watch: 结算滑单守卫 ==="
OUT=$("$SETTLE_PY" -c "$SETTLE_WATCH_PY" \
    "$EVIDENCE_CLI" "$TRIAL_ROOT" "$TRIAL_ID" "$CALENDAR" 2>&1)
rc=$?
printf '%s\n' "$OUT"
SETTLE_LINE_COUNT="$(printf '%s\n' "$OUT" | grep -cE '^(SETTLED|PENDING|SLIPPED)')"
case "$rc" in
    0)
        DETAIL="$(printf '%s\n' "$OUT" | grep -E '^(SETTLED|PENDING)' | head -1)"
        if [ "$SETTLE_LINE_COUNT" -ne 1 ] || [ -z "$DETAIL" ]; then
            echo "[$(date '+%F %T')] [v3-nightly] settle-watch 输出形态漂移 (非恰一行 SETTLE*, fail-closed)"
            record "settle-watch" 3 "settle_watch_failed"
            FAILS=$((FAILS + 1))
        else
            record "settle-watch" 0 "$DETAIL"
        fi
        ;;
    4)
        DETAIL="$(printf '%s\n' "$OUT" | grep '^SLIPPED' | head -1)"
        echo "[$(date '+%F %T')] [v3-nightly] 结算滑单: OPEN lot 逾期未结算 (${DETAIL#SLIPPED }) — 请立即人工介入 (顺延为合法语义, 静默不是)"
        record "settle-watch" 4 "settlement_slipped:${DETAIL#SLIPPED }"
        FAILS=$((FAILS + 1))
        ;;
    *)
        echo "[$(date '+%F %T')] [v3-nightly] settle-watch 失败 rc=$rc (fail-closed)"
        record "settle-watch" 3 "settle_watch_failed"
        FAILS=$((FAILS + 1))
        ;;
esac

# ---- 阶段 8: settle-gate 结算周就绪门留痕 (R251; 只读零写, runbook 日度步 8) ----
# 恰一绿判定行契约: rc=0 须有 GATE_READY/GATE_SETTLED/GATE_NOT_APPLICABLE 行
# (否则输出形态漂移 fail-closed); rc=1 → gate_not_ready 计入 FAILS 响亮 (需要
# 人, 不重跑 gate 消红); rc=3 → gate_evidence_unavailable; rc=4 →
# gate_root_mutated (最响: 只读门期间 root/identity 字节变化); 其余 rc →
# gate_failed fail-closed。
echo "[$(date '+%F %T')] [v3-nightly] === 阶段 settle-gate: 结算周就绪门 ==="
OUT=$("$GATE_PY" "$GATE_CLI" \
    --trial-root "$TRIAL_ROOT" \
    --trial-id "$TRIAL_ID" \
    --identity-dir "$IDENTITY_DIR" \
    --calendar "$CALENDAR" \
    --bar-source "$BAR_SOURCE" 2>&1)
rc=$?
printf '%s\n' "$OUT"
# R251 Op2 P1: 恰一判定行计数 (settle-watch grep -cE -ne 1 家族契约) —
# rogue gate 打双 GATE_ 行时 -m1 取首行静默当绿是假绿通路, 计数!=1 即漂移
GATE_LINE="$(printf '%s\n' "$OUT" | grep -m1 -E '^GATE_(READY|SETTLED|NOT_APPLICABLE|NOT_READY)' || true)"
GATE_COUNT="$(printf '%s\n' "$OUT" | grep -cE '^GATE_(READY|SETTLED|NOT_APPLICABLE|NOT_READY)' || true)"
case "$rc" in
    0)
        if [ "$GATE_COUNT" -ne 1 ] || [ -z "$GATE_LINE" ]; then
            echo "[$(date '+%F %T')] [v3-nightly] settle-gate 输出形态漂移 (判定行数 ${GATE_COUNT:-0} != 1, fail-closed)"
            record "settle-gate" 3 "gate_output_drift"
            FAILS=$((FAILS + 1))
        else
            case "$GATE_LINE" in
                GATE_READY*|GATE_SETTLED*|GATE_NOT_APPLICABLE*)
                    record "settle-gate" 0 "$GATE_LINE"
                    ;;
                *)
                    # rc=0 但恰一判定行是 NOT_READY (rc 与行背离) — rc 权威,
                    # 绿记录通道不可达, 按漂移 fail-closed
                    echo "[$(date '+%F %T')] [v3-nightly] settle-gate 输出形态漂移 (rc=0 携非绿判定行, fail-closed)"
                    record "settle-gate" 3 "gate_output_drift"
                    FAILS=$((FAILS + 1))
                    ;;
            esac
        fi
        ;;
    1)
        DETAIL="${GATE_LINE#GATE_NOT_READY }"
        echo "[$(date '+%F %T')] [v3-nightly] 就绪门 NOT_READY: ${DETAIL:-checks=unknown} — 需要人工 (不要试图重跑 gate 本身消红)"
        record "settle-gate" 1 "gate_not_ready:${DETAIL:-checks=unknown}"
        FAILS=$((FAILS + 1))
        ;;
    3)
        echo "[$(date '+%F %T')] [v3-nightly] settle-gate 失败 rc=3 (evidence 不可读, fail-closed)"
        record "settle-gate" 3 "gate_evidence_unavailable"
        FAILS=$((FAILS + 1))
        ;;
    4)
        echo "[$(date '+%F %T')] [v3-nightly] GATE_ROOT_MUTATED: 只读就绪门期间 root/identity 字节变化 — 立即人工介入"
        record "settle-gate" 4 "gate_root_mutated"
        FAILS=$((FAILS + 1))
        ;;
    *)
        echo "[$(date '+%F %T')] [v3-nightly] settle-gate 失败 rc=$rc (fail-closed)"
        record "settle-gate" "$rc" "gate_failed"
        FAILS=$((FAILS + 1))
        ;;
esac


# ---- 阶段 9: outcome — Trial outcome 终结化 (R260; 注册幂等 + 到期发布) ----
# dry-run 语义在子命令内 (--execute 才写)。注册恰等幂等 (夜间重放收敛),
# finalize_due 只发布到期且未终结的 plan line (未到期零发布也是绿 —
# published:0 形态)。失败只计本阶段, 不停链也不阻断其它阶段 (宪法 #9
# 的执行义务不因证据终结化失败停, 反之亦然)。
echo "[$(date '+%F %T')] [v3-nightly] === 阶段 outcome: Trial outcome 终结化 ==="
OUT=$("$PY" "$TRIAL_CLI" finalize-outcomes \
    --identity-dir "$IDENTITY_DIR" \
    --trial-root "$TRIAL_ROOT" \
    --trial-id "$TRIAL_ID" \
    --research-program "$RESEARCH_PROGRAM" \
    --calendar "$CALENDAR" \
    --execute 2>&1)
rc=$?
printf '%s\n' "$OUT"
case "$rc" in
    0)
        # R321 C1: finalize-outcomes stdout 可能夹带第三方库 WARNING (Redis 拒连等)
        # → 逆序逐行取最后一个合法 JSON dict, 无 dict 再试整体 JSON; 仍无则
        # 如实 published:unknown (fail-honest, 不伪造绿)。
        DETAIL="$(printf '%s\n' "$OUT" | python3 -c 'import json,sys
lines = [line.strip() for line in sys.stdin if line.strip()]
doc = None
for line in reversed(lines):
    try:
        candidate = json.loads(line)
    except Exception:
        continue
    if isinstance(candidate, dict):
        doc = candidate
        break
if doc is None:
    try:
        candidate = json.loads("\n".join(lines))
    except Exception:
        candidate = None
    if isinstance(candidate, dict):
        doc = candidate
if doc is None:
    print("published:unknown")
else:
    pub = doc.get("published_outcomes") or []
    if not isinstance(pub, list):
        pub = []
    reg = doc.get("registered_plan_lines", 0)
    print(f"published:{len(pub)} registered:{reg}")' 2>/dev/null || echo "published:unknown")"
        record "outcome" 0 "$DETAIL"
        ;;
    2)
        # typed 拒绝 (身份未扩展/归属失配/定义漂移等) — 响亮如实入册
        echo "[$(date '+%F %T')] [v3-nightly] outcome typed 拒绝 rc=2 (fail-closed, 人工归因)"
        record "outcome" 2 "outcome_typed_rejected"
        FAILS=$((FAILS + 1))
        ;;
    *)
        echo "[$(date '+%F %T')] [v3-nightly] outcome 失败 rc=$rc (fail-closed)"
        record "outcome" "$rc" "outcome_failed"
        FAILS=$((FAILS + 1))
        ;;
esac

echo "[$(date '+%F %T')] [v3-nightly] === 夜间链结束 (失败阶段数: $FAILS) ==="
exit "$FAILS"
