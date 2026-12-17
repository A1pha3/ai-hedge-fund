"""v3 官方 Trial 夜间运维链组合契约 (R54 Op2 建立, R55 补全 runbook 五步序列;
R247 增第 6 阶段 settle-watch 结算滑单守卫; R248 增第 4 阶段 settle-preflight
结算预演; R251 增第 8 阶段 settle-gate 结算周就绪门留痕)。

runbook 权威日度序列 (docs/runbooks/v3-trial-launch.md 「日度驱动」) 的自动化:
  fetch (bar 源刷新) → seed (首会话 regime 证据, 与 decide 同门) →
  decide (今日会话, 窗口 23:00 北京后) → settle-preflight (结算预演, R248) →
  advance (pair 执行窗口推进) → finalize-missed (NO_RUN 补记) →
  settle-watch (结算滑单守卫, R247) → settle-gate (结算周就绪门, R251)。

R55 补全的两处断层:
- seed 缺失 → decide execute 在官方栈构造处以 evidence_not_seeded/
  bars_store_not_seeded 冷读拒绝 (R37 守卫; 生产 evidence/bars 库是
  genesis-seed 空占位) — 首个前向证据日会静默丢失。
- advance 缺失 → decide 产出 pair 后 T+1 结算/marks/守恒推进无驱动,
  Trial 静默停滞。

R247 补全的断层: 结算顺延 (一字板/停牌 UNKNOWN, 宪法 #9 义务顺延) 场景
advance 照样 rc=0 ok — 五阶段零报警, 首个真实退出结算 (2026-09-22 双臂
600162.SH ×300) 若顺延将静默至人工查看证据。settle-watch 在 finalize 后
经 V3N_SETTLE_PY (生产 = $PY, hermetic 测试 = 真实解释器, ENUM_PY 同款)
运行内嵌 consumer, 冷读 V3N_EVIDENCE_CLI --json (默认 v3_trial_evidence.py,
只读无 --execute) 的 closure 段: 任一臂 open_lots[].exit_overdue=true
(R245 单一谓词, target <= latest bar 同日边界即逾期) → rc=4
settlement_slipped 计入 FAILS 响亮; 零 OPEN → SETTLED / OPEN 未到期 →
PENDING 绿记录留痕; evidence CLI 失败/JSON 畸形/closure 缺席/输出形态
漂移 → rc=3 fail-closed。滑单谓词零复制, consumer 只消费 JSON。

R248 补全的断层: R246 预演工具 (v3_settlement_preflight.py) 是 runbook 步 6
「推荐人工」(20:30 后冷态) — 操作员在场假设是结算夜单点; settle-watch 只做
事后检测, 真实 advance 前零自动预演。settle-preflight 在 decide 后 advance 前
经 V3N_PREFLIGHT_PY (生产 = $PY) 运行内嵌 consumer: 冷读同一 V3N_EVIDENCE_CLI
closure 段, OPEN lot 存在且 earliest target_exit_session 距
latest_bar_session ≤ 5 日历日 → 子进程调 V3N_PREFLIGHT_CLI (默认 R246 工具,
生产 root 字节级零写自证) 隔离副本全链预演 → PREFLIGHT_OK 单行绿记录;
零 OPEN / 距离超窗 → PREFLIGHT_SKIP 绿记录; 预演 rc=3 / rc=4 root mutated /
evidence 失败 / JSON 畸形 / latest_bar 缺席而 OPEN 在场 / 输出形态漂移 →
FAILS 响亮 fail-closed (预演失败不阻断真实 advance — 宪法 #9 义务照常)。

R251 补全的断层: R249 就绪门 (v3_settlement_week_gate.py) 是 runbook 步 8
「推荐前置」的手动读面 — R250 Op1 next_trigger 要求「夜链首跑后复跑就绪门」,
该复跑依赖操作员在场 (R248 已定谳的单点)。settle-gate 在链尾经 V3N_GATE_PY
(生产 = $PY) 子进程调 V3N_GATE_CLI (默认 R249 工具, 只读零写, 自带 root/
identity 树 digest 前后零突变 rc=4 自证): rc=0 且恰一绿判定行
(GATE_READY/GATE_SETTLED/GATE_NOT_APPLICABLE) → 绿记录每夜留痕 (就绪判定
轨迹; 09-22 结算夜后 SETTLED 判定自动入史); rc=1 GATE_NOT_READY → 计入
FAILS 响亮 (需要人, 不要试图重跑 gate 本身消红); rc=3 →
gate_evidence_unavailable fail-closed; rc=4 → gate_root_mutated 最响;
rc=0 但判定行缺席/漂移 → gate_output_drift fail-closed (settle-watch 恰
一行契约同族)。gate 是聚合读面 — 链内各阶段失败本就响亮, 本阶段把「链全绿
但就绪从未被门过」的组合红 (bar 源边界漂移、exit_preflight 对称分歧) 每夜
强制披露。

组合不变式 (hermetic stub 注入, 零网络、零生产 trial root 触碰):
- 每阶段独立记录 JSONL (v3_nightly_history.jsonl: date/stage/rc/detail);
  单阶段失败不中止后续阶段; 整体 rc = 失败阶段数。
- 解释器 preflight 失败 → 恰一条失败记录 + exit 97 + 零阶段调用
  (镜像 daily_daemon R54 Op1 语义)。
- seed/decide 共用双门: 本地时刻 < 23:00 或今日 readiness manifest 缺失
  → skipped 记录, 绝不调用 CLI (typed 拒绝语义由 CLI 权威, 夜间链只如实转记)。
  R57 收紧: decide 门的「无 manifest」三分性 — 交易日 (今日 ∈ 权威日历)
  响亮失败 trading_day_no_manifest (烧会话不可再静默); 周末/假日维持静默;
  日历过期/不可读响亮 calendar_stale/calendar_unresolved (fail-closed)。
- advance 每夜恰一次 deepest-advanceable-window 推进 (R223 Op1): 信号会话 =
  S* (deepest pair <= min_entry; 无任何入场时 = 最新 pair), through =
  min(A_S*, bar 源最新会话)。约束链 (生产实录): R216 覆盖门要求窗口起点
  <= 全 trial 一切已决策入场会话 (入场结算无 catch-up), CLI 冻结切片限定
  每窗 reach = 信号+10 → 可 advance 窗口恰为 S <= min_entry (冻结于最早
  入场); per-pair 逐窗在首个入场后结构性被拒 (20260914 实录: 3× rc=2
  advance_entry_window_skipped 逐夜累积 = 纯浪费)。枚举面 fail-closed
  (pair 不在 spine / decision_json 列缺失 / json 畸形 / RUN 无 entry →
  阶段失败, 绝不静默跳过); RUN pair P > S* 的出场义务超出可达视野 =
  runner 层缺口, 以 rc=0 pending_exit_horizon_breach 响亮披露 (独立
  operation 修复前的结构性事实, 非已核销类假阳性)。
- selftest 面 (--selftest-once) 零锁、零 pid、零生产状态。
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
NIGHTLY = REPO_ROOT / "scripts" / "v3_trial_nightly.sh"
TIMEOUT_S = 30

STAGES = (
    "fetch", "seed", "decide", "settle-preflight", "advance", "finalize",
    "settle-watch", "settle-gate",
    "outcome",  # R260: 第 9 阶段 Trial outcome 终结化
)
TRIAL_ROOT_REL = "data/v3_trial_root"


@pytest.fixture()
def fake_repo(tmp_path: Path) -> Path:
    (tmp_path / "logs" / "cron").mkdir(parents=True)
    (tmp_path / "data" / "reports").mkdir(parents=True)
    return tmp_path


def _write_stub(path: Path, body: str) -> str:
    path.write_text(body)
    path.chmod(0o755)
    return str(path)


def _control_stub_py(fake_repo: Path) -> str:
    """stub 解释器: 消费 V3N_* 控制变量 (nightly 透传 env)。

    - V3N_PREFLIGHT_FAIL=1 → "-c" 探活形态也失败 (7)
    - 其余 "-c" 调用 (advance pair 枚举器): 直接成功, 不留痕
    - 其余调用: 记录 argv (单行) 进 stub_invocations.jsonl
    - V3N_FAIL_STAGE 命中 argv 中的 stage 令牌 → 打印 V3N_FAIL_STDOUT 后退 V3N_FAIL_RC
    """
    log = fake_repo / "stub_invocations.jsonl"
    return _write_stub(
        fake_repo / "stub_py",
        f'#!/bin/bash\n'
        f'if [ "${{1:-}}" = "-c" ]; then [ "${{V3N_PREFLIGHT_FAIL:-0}}" = "1" ] && exit 7; exit 0; fi\n'
        f'printf \'%s\\n\' "$*" >> "{log}"\n'
        # 只按 脚本 basename + 子命令 分词匹配 (禁全 argv 子串: tmp 路径含测试名)
        f'subject=" ${{1##*/}} ${{2:-}} "\n'
        f'case "$subject" in\n'
        f'  *" ${{V3N_FAIL_STAGE:-__none__}} "*) ;;\n'
        f'  *"btst_court_fetch.py"*) exit 0 ;;\n'
        f'  *" seed-evidence "*) exit 0 ;;\n'
        f'  *" decide "*) [ -n "${{V3N_FAIL_STDOUT:-}}" ] && printf \'%s\\n\' "$V3N_FAIL_STDOUT"; exit 0 ;;\n'
        f'  *" advance "*) [ -n "${{V3N_FAIL_STDOUT:-}}" ] && printf \'%s\\n\' "$V3N_FAIL_STDOUT"; exit 0 ;;\n'
        f'  *" finalize-missed "*) exit 0 ;;\n'
        # R260 第 9 阶段 outcome; R321 C1 支持 V3N_OUTCOME_STDOUT/RC 注入噪声
        f'  *" finalize-outcomes "*)\n'
        f'    if [ -n "${{V3N_OUTCOME_STDOUT:-}}" ]; then printf \'%s\\n\' "$V3N_OUTCOME_STDOUT"; else printf \'%s\\n\' \'{{"ok": true, "mode": "execute", "registered_plan_lines": 0, "published_outcomes": []}}\'; fi\n'
        f'    exit "${{V3N_OUTCOME_RC:-0}}" ;;\n'
        f'  *) exit 0 ;;\n'
        f'esac\n'
        f'[ -n "${{V3N_FAIL_STDOUT:-}}" ] && printf \'%s\\n\' "$V3N_FAIL_STDOUT"\n'
        f'exit "${{V3N_FAIL_RC:-0}}"\n',
    )


def _evidence_stub_py(fake_repo: Path) -> str:
    """stub 证据 CLI (settle-watch/settle-preflight 共用的 V3N_EVIDENCE_CLI):
    消费 V3N_SETTLE_MODE。

    consumer 以 [sys.executable, cli, ...] 调用 → 桩必须是 python 脚本 (生产
    形态 scripts/v3_trial_evidence.py 同为 python 直跑)。
    - settled (默认)  → 双臂 open_lots=[] → settle-watch SETTLED 绿 /
                        settle-preflight SKIP no_open
    - pending         → 双臂 OPEN lot exit_overdue=false (target 2026-09-22,
                        latest_bar 2026-09-18 → 距离 4 日历日, 预演窗内)
    - slipped         → 双臂 OPEN lot exit_overdue=true → settle-watch exit 4
    - notimminent     → OPEN 在场但 latest_bar 2026-09-01 (距离 21 日) →
                        settle-preflight SKIP not_imminent
    - nobar           → OPEN 在场但 latest_bar_session 缺席 → 预演 consumer
                        fail-closed (bar 视野未知不能诚实判定 imminence)
    - clifail         → rc=2 typed JSON (evidence CLI 自身失败)
    - garbage         → 非 JSON stdout
    - noclosure       → 合法 JSON 但无 closure 段
    每次调用把 argv 记入 evidence_invocations.jsonl (只读 --execute 缺席钉)。
    """
    log = fake_repo / "evidence_invocations.jsonl"
    settled = (
        '{"closure": {"status": "in_progress", "arms": '
        '{"champion": {"open_lots": []}, "challenger": {"open_lots": []}}}}'
    )
    body = f'''#!/usr/bin/env python3
import json
import os
import sys

with open({str(log)!r}, "a") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\\n")
mode = os.environ.get("V3N_SETTLE_MODE", "settled")
if mode == "clifail":
    print(json.dumps({{"ok": False, "code": "stub_failure"}}))
    sys.exit(2)
if mode == "garbage":
    print("not-json-at-all")
    sys.exit(0)
if mode == "noclosure":
    print(json.dumps({{"status": "ok"}}))
    sys.exit(0)
if mode in ("pending", "slipped", "notimminent", "nobar"):
    lot = {{"security_id": "600162.SH", "target_exit_session": "2026-09-22",
            "exit_overdue": mode == "slipped"}}
    closure = {{"status": "in_progress", "arms": {{
        "champion": {{"open_lots": [lot]}},
        "challenger": {{"open_lots": [dict(lot)]}}}}}}
    if mode == "notimminent":
        closure["latest_bar_session"] = "2026-09-01"
    elif mode == "nobar":
        closure["latest_bar_session"] = None
    else:
        closure["latest_bar_session"] = "2026-09-18"
    print(json.dumps({{"closure": closure}}))
    sys.exit(0)
print({settled!r})
'''
    return _write_stub(fake_repo / "evidence_cli_stub", body)


def _preflight_stub_py(fake_repo: Path) -> str:
    """stub 预演 CLI (settle-preflight 的 V3N_PREFLIGHT_CLI): 消费
    V3N_PREFLIGHT_MODE。consumer 以 [sys.executable, cli, ...] 调用 → 桩必须
    是 python 脚本 (生产形态 scripts/v3_settlement_preflight.py 同为直跑)。
    - ok (默认)     → rc=0, JSON {"ok": true, exit_session, settlements 双臂}
    - fail          → rc=3, JSON {"ok": false, code: stub_rehearsal_failed}
    - mutate        → rc=4 (production root mutated 形态)
    - notjson       → rc=0 但 stdout 非 JSON (报告形态漂移)
    - notok         → rc=0 但 JSON ok=false (报告语义未就绪)
    每次调用把 argv 记入 preflight_invocations.jsonl (零 --execute 面钉)。
    """
    log = fake_repo / "preflight_invocations.jsonl"
    body = f'''#!/usr/bin/env python3
import json
import os
import sys

with open({str(log)!r}, "a") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\\n")
mode = os.environ.get("V3N_PREFLIGHT_MODE", "ok")
if mode == "fail":
    print(json.dumps({{"ok": False, "code": "stub_rehearsal_failed"}}))
    sys.exit(3)
if mode == "mutate":
    sys.exit(4)
if mode == "notjson":
    print("not-json-report")
    sys.exit(0)
if mode == "notok":
    print(json.dumps({{"ok": False, "code": "stub_not_ok"}}))
    sys.exit(0)
print(json.dumps({{"ok": True, "exit_session": "2026-09-22",
                   "settlements": [{{"arm": "champion"}},
                                   {{"arm": "challenger"}}]}}))
'''
    return _write_stub(fake_repo / "preflight_cli_stub", body)


def _gate_stub_py(fake_repo: Path) -> str:
    """stub 就绪门 CLI (settle-gate 的 V3N_GATE_CLI): 消费 V3N_GATE_MODE。
    生产形态 scripts/v3_settlement_week_gate.py 为 python 直跑 → 桩同为 python。
    - ready (默认)  → rc=0, "GATE_READY exit=2026-09-22 arms=2" + 明细行
    - settled       → rc=0, "GATE_SETTLED closed_lots=2"
    - notapplicable → rc=0, "GATE_NOT_APPLICABLE reason=no_open_obligations"
    - notready      → rc=1, "GATE_NOT_READY checks=bar_source,exit_preflight"
                      + FAIL 明细行
    - evidence      → rc=3, "GATE_EVIDENCE_UNAVAILABLE code=closure_unavailable"
                      (无 verdict 行 — fail-closed 语义)
    - mutated       → rc=4, "GATE_ROOT_MUTATED"
    - drift         → rc=0 但 stdout 无任何 GATE_* 判定行 (形态漂移)
    每次调用把 argv 记入 gate_invocations.jsonl (绝对路径/只读面钉)。
    """
    log = fake_repo / "gate_invocations.jsonl"
    body = f'''#!/usr/bin/env python3
import os
import sys

with open({str(log)!r}, "a") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\\n")
mode = os.environ.get("V3N_GATE_MODE", "ready")
if mode == "notready":
    print("GATE_NOT_READY checks=bar_source,exit_preflight")
    print("  FAIL bar_source: bar_source_behind")
    print("  FAIL exit_preflight: exit_preflight_asymmetric")
    sys.exit(1)
if mode == "evidence":
    print("GATE_EVIDENCE_UNAVAILABLE code=closure_unavailable")
    sys.exit(3)
if mode == "mutated":
    print("GATE_ROOT_MUTATED")
    sys.exit(4)
if mode == "drift":
    print("gate-selftest-noise-line")
    sys.exit(0)
if mode == "settled":
    print("GATE_SETTLED closed_lots=2")
    sys.exit(0)
if mode == "notapplicable":
    print("GATE_NOT_APPLICABLE reason=no_open_obligations")
    sys.exit(0)
# R251 Op2 补钉世界: rc 与判定行背离 / 意外 rc / 双判定行
if mode == "rclinelie":
    print("GATE_NOT_READY checks=bar_source")
    sys.exit(0)
if mode == "silentfail":
    print("gate-selftest-noise-line")
    sys.exit(1)
if mode == "weirdrc":
    print("GATE_READY exit=2026-09-22 arms=2")
    sys.exit(7)
if mode == "twolines":
    print("GATE_READY exit=2026-09-22 arms=2")
    print("GATE_READY exit=2026-09-22 arms=2")
    sys.exit(0)
print("GATE_READY exit=2026-09-22 arms=2")
print("  ok identity")
print("  ok quiescence")
print("  ok closure")
print("  ok exit_preflight")
print("  ok bar_source")
'''
    return _write_stub(fake_repo / "gate_cli_stub", body)


def _run_nightly(fake_repo: Path, *args: str, now_hhmm: str = "2305",
                 manifest: bool = True, timeout: int = TIMEOUT_S,
                 extra_env: dict | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    for key in [k for k in env if k.startswith("V3N_")]:
        env.pop(key)
    env.update(
        {
            "V3N_REPO": str(fake_repo),
            "V3N_PY": _control_stub_py(fake_repo),
            # pair 枚举器/settle-watch/settle-preflight consumer 走真实解释器
            # (纯 stdlib 冷读; 控制 stub 对 -c 只回探活)
            "V3N_ENUM_PY": sys.executable,
            "V3N_SETTLE_PY": sys.executable,
            "V3N_EVIDENCE_CLI": _evidence_stub_py(fake_repo),
            "V3N_PREFLIGHT_PY": sys.executable,
            "V3N_PREFLIGHT_CLI": _preflight_stub_py(fake_repo),
            "V3N_GATE_PY": sys.executable,
            "V3N_GATE_CLI": _gate_stub_py(fake_repo),
            "V3N_PREFLIGHT_SCRATCH": str(fake_repo / "data" / "tmp"
                                         / "v3_settlement_preflight"),
            "V3N_TRIAL_CLI": str(fake_repo / "trial_cli_dummy"),
            "V3N_BOOTSTRAP_CLI": str(fake_repo / "bootstrap_cli_dummy"),
            "V3N_REPORTS_DIR": str(fake_repo / "data" / "reports"),
            "V3N_HISTORY": str(fake_repo / "logs" / "cron" / "v3_nightly_history.jsonl"),
            "V3N_NOW_HHMM": now_hhmm,
            "V3N_TODAY": "20260101",
        }
    )
    if manifest:
        (fake_repo / "data" / "reports" / "daily_action_readiness_20260101.json").write_text("{}")
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(NIGHTLY), *args],
        cwd=str(fake_repo), env=env, capture_output=True, text=True, timeout=timeout,
    )


def _history(fake_repo: Path) -> list[dict]:
    path = fake_repo / "logs" / "cron" / "v3_nightly_history.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _invocations(fake_repo: Path) -> list[str]:
    path = fake_repo / "stub_invocations.jsonl"
    if not path.exists():
        return []
    return path.read_text().splitlines()


def _preflight_invocations(fake_repo: Path) -> list[str]:
    path = fake_repo / "preflight_invocations.jsonl"
    if not path.exists():
        return []
    return path.read_text().splitlines()


_NO_ENTRY_DECISION_JSON = json.dumps(
    {
        "decision_cycle_id": "c",
        "detail": "no candidates",
        "kernel_input_hash": "sha256:x",
        "portfolio_id": "p",
        "reason": "NO_SIGNAL",
        "signal_session": "unused",
    }
)


def _run_decision_json(entry_session: str | None, session: str = "unused") -> str:
    """RUN 决策 = 生产 27 键形态的 minimal 投影 (target_entry_session 在场);
    no-trade 决策 = 生产 6 键形态 (键缺席)。"""
    if entry_session is None:
        return _NO_ENTRY_DECISION_JSON
    return json.dumps(
        {
            "artifact_kind": "ShadowDecision",
            "decision_cycle_id": "c",
            "kernel_input_hash": "sha256:x",
            "portfolio_id": "p",
            "signal_session": session,
            "target_entry_session": entry_session,
        }
    )


def _seed_pair_stores(fake_repo: Path, *, pairs: list[str],
                      spine_rows: list[tuple[str, str]],
                      entries: dict[str, str | None] | None = None,
                      decision_json: dict[str, str] | None = None) -> None:
    """在 fake trial root 里构造 decisions/spine 冷读形态 (hermetic)。

    entries: pair 会话 → target_entry_session (RUN 决策); 缺省键 = no-trade。
    decision_json: pair 会话 → 原始 JSON 覆盖 (畸形注入测试用)。
    """
    entries = entries or {}
    decision_json = decision_json or {}
    root = fake_repo / TRIAL_ROOT_REL
    root.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(root / "decisions.sqlite3")
    conn.execute(
        "CREATE TABLE trial_arm_decisions ("
        "trial_id TEXT NOT NULL, signal_session TEXT NOT NULL,"
        " decision_cycle_id TEXT NOT NULL, arm TEXT NOT NULL,"
        " decision_json TEXT NOT NULL)"
    )
    for session in pairs:
        payload = decision_json.get(
            session, _run_decision_json(entries.get(session), session)
        )
        conn.execute(
            "INSERT INTO trial_arm_decisions VALUES ('t', ?, 'c', 'champion', ?)",
            (session, payload),
        )
    conn.commit()
    conn.close()
    conn = sqlite3.connect(root / "spine.sqlite3")
    conn.execute(
        "CREATE TABLE expected_sessions ("
        "research_program_id TEXT NOT NULL, signal_session TEXT NOT NULL,"
        " assessment_date TEXT NOT NULL)"
    )
    conn.executemany("INSERT INTO expected_sessions VALUES (?, ?, ?)", spine_rows)
    conn.commit()
    conn.close()


def _write_bars(fake_repo: Path, yyyymmdds: list[str]) -> str:
    bar_dir = fake_repo / "bars"
    bar_dir.mkdir(exist_ok=True)
    for day in yyyymmdds:
        (bar_dir / f"daily_{day}.csv").write_text("ts_code,pre_close\n")
    return str(bar_dir)


def test_preflight_broken_interpreter_records_and_skips_all_stages(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_PREFLIGHT_FAIL": "1"})
    assert proc.returncode == 97
    records = _history(fake_repo)
    assert len(records) == 1
    assert records[0]["detail"] == "interpreter_unavailable"
    assert _invocations(fake_repo) == []


def test_all_stages_recorded_in_order_when_gate_open_and_manifest_present(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    invocations = _invocations(fake_repo)
    # fetch / seed / spine 预检 / decide / finalize / outcome 各一次;
    # advance 无 pair 可推进 (零决策库) — R260 增第 9 阶段 outcome;
    # R321 C1 补记决定面 spine 成员预检的 $PY 调用 (此前断言漏计)
    assert len(invocations) == 6
    assert "btst_court_fetch.py" in invocations[0]
    assert " seed-evidence " in f" {invocations[1]} "
    assert invocations[2].startswith("- ")
    assert "spine.sqlite3" in invocations[2]
    assert " decide " in f" {invocations[3]} "
    assert f"--trial-root {fake_repo}/{TRIAL_ROOT_REL} " in f" {invocations[3]} "
    assert " finalize-missed " in f" {invocations[4]} "
    assert " finalize-outcomes " in f" {invocations[5]} "
    records = _history(fake_repo)
    assert [r["stage"] for r in records] == list(STAGES)
    assert all(r["rc"] == 0 for r in records)
    advance = records[4]
    assert advance["detail"] == "skipped_no_pairs"


def test_seed_invocation_carries_session_manifest_and_execute(fake_repo: Path) -> None:
    _run_nightly(fake_repo, "--selftest-once")
    seed_line = next(line for line in _invocations(fake_repo) if " seed-evidence " in f" {line} ")
    assert "--execute" in seed_line
    assert "--signal-session" in seed_line
    assert "2026-01-01" in seed_line
    assert "--readiness-manifest" in seed_line
    assert "--calendar" in seed_line
    assert "--now" in seed_line
    # seed-evidence 子命令不接受 --trial-id (生产 argv 预检实锤: argparse 即败)
    assert "--trial-id" not in seed_line
    # trial-root 必须 canonical 绝对路径 (R56 首夜实锤: 相对路径在 BlobStore
    # 构造处 blob_root_not_canonical traceback, seed 失败 → decide 链式搁浅)
    assert f"--trial-root {fake_repo}/{TRIAL_ROOT_REL} " in f" {seed_line} "


def test_seed_skipped_once_trial_underway(fake_repo: Path) -> None:
    # regime 观察是单 id 修正链且首夜后由 decide 逐会话追加 (runbook):
    # decisions 库在位 = trial 已开工, 再播必 seed_conflict — 结构性 skip。
    _seed_pair_stores(
        fake_repo,
        pairs=["2026-01-01"],
        spine_rows=[("research.btst.regime", "2026-01-01", "2026-01-15")],
    )
    proc = _run_nightly(fake_repo, "--selftest-once")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    records = _history(fake_repo)
    seed = next(r for r in records if r["stage"] == "seed")
    assert seed["rc"] == 0
    assert seed["detail"] == "skipped_trials_underway"
    assert not [line for line in _invocations(fake_repo)
                if " seed-evidence " in f" {line} "]
    # decide 照常 (regime 链归 decide 所有); 前置 spine 预检调用占一位 (R321 C1)
    assert " decide " in f" {_invocations(fake_repo)[2]} "


def test_gate_closed_skips_seed_and_decide_but_runs_other_stages(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once", now_hhmm="1200")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    records = _history(fake_repo)
    seed = next(r for r in records if r["stage"] == "seed")
    decide = next(r for r in records if r["stage"] == "decide")
    assert seed["detail"] == "skipped_gate_closed"
    assert decide["detail"] == "skipped_gate_closed"
    assert [r["stage"] for r in records] == list(STAGES)
    assert len(_invocations(fake_repo)) == 3  # fetch + finalize + outcome (R260), 无 seed/decide


def test_gate_compare_is_octal_safe_for_early_morning_hours(fake_repo: Path) -> None:
    # 00-09 时段 HHMM 前导零: 门比较必须十进制 (无 stderr 八进制报错、语义恒为跳过)
    proc = _run_nightly(fake_repo, "--selftest-once", now_hhmm="0805")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "integer expression" not in proc.stderr
    records = _history(fake_repo)
    for stage in ("seed", "decide"):
        skipped = next(r for r in records if r["stage"] == stage)
        assert skipped["detail"] == "skipped_gate_closed"


def test_manifest_missing_skips_seed_and_decide_but_runs_other_stages(fake_repo: Path) -> None:
    # R57 契约收紧: 静默 skip 仅限「非交易日」(今日 ∉ 日历且 ≤ max); 日历缺失已改为
    # 响亮 calendar_unresolved, 故本回归锚显式供给周末日历 (今日 20260101 介于两会话间)。
    _write_calendar(fake_repo, ["20251231", "20260105"])
    proc = _run_nightly(fake_repo, "--selftest-once", manifest=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    records = _history(fake_repo)
    for stage in ("seed", "decide"):
        skipped = next(r for r in records if r["stage"] == stage)
        assert skipped["detail"] == "skipped_no_manifest"
    assert len(_invocations(fake_repo)) == 3  # fetch + finalize + outcome (R260)


# ---- R57: decide 门交易日烧会话收口 (『无 manifest』三分类) ----
# 管道以 manifest 存在为交易日代理 → 交易日管道失败与休市日跳过在历史里逐字节
# 不可区分, R41 前向唯序下错过夜即烧官方会话。权威日历 (与管道同源) 三分类:
# 交易日 → 响亮; 周末/假日 → 静默; 日历过期/不可读 → 响亮 (分类不可信即缺口)。


def _write_calendar(fake_repo: Path, sessions: list[str]) -> str:
    path = fake_repo / "data" / "reports" / "trade_calendar.json"
    path.write_text(json.dumps(sessions), encoding="utf-8")
    return str(path)


def test_trading_day_without_manifest_fails_loud(fake_repo: Path) -> None:
    _write_calendar(fake_repo, ["20251231", "20260101", "20260105"])
    proc = _run_nightly(fake_repo, "--selftest-once", manifest=False)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    records = _history(fake_repo)
    decide = next(r for r in records if r["stage"] == "decide")
    assert decide["rc"] == 4
    assert decide["detail"] == "trading_day_no_manifest"
    # seed 同门静默 skip 保持 — 首夜种子缺席由 decide 响亮信号承载, 不双计
    seed = next(r for r in records if r["stage"] == "seed")
    assert seed["rc"] == 0
    assert seed["detail"] == "skipped_no_manifest"
    # manifest 是 decide CLI 硬输入: 缺失时绝不调用
    assert not [line for line in _invocations(fake_repo)
                if " decide " in f" {line} "]


def test_non_trading_day_without_manifest_stays_silent(fake_repo: Path) -> None:
    # 周末/假日 (今日 ∉ 日历但 ≤ max): 设计性静默 skip, 链 rc=0 (逐字节回归)
    _write_calendar(fake_repo, ["20251231", "20260105"])
    proc = _run_nightly(fake_repo, "--selftest-once", manifest=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    decide = next(r for r in _history(fake_repo) if r["stage"] == "decide")
    assert decide["rc"] == 0
    assert decide["detail"] == "skipped_no_manifest"


def test_stale_calendar_without_manifest_fails_loud(fake_repo: Path) -> None:
    # 今日 > 日历 max (过期): 无法确认今日是否交易日 → 响亮失败 (fail-closed)
    _write_calendar(fake_repo, ["20251231"])
    proc = _run_nightly(fake_repo, "--selftest-once", manifest=False)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    decide = next(r for r in _history(fake_repo) if r["stage"] == "decide")
    assert decide["rc"] == 4
    assert decide["detail"] == "calendar_stale"


def test_missing_calendar_without_manifest_fails_loud(fake_repo: Path) -> None:
    # 日历文件缺失: 分类不可信 → 响亮失败 (日历缺失本身即运维缺口 —
    # 管道/decide/advance 全部消费同一日历)
    proc = _run_nightly(fake_repo, "--selftest-once", manifest=False)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    decide = next(r for r in _history(fake_repo) if r["stage"] == "decide")
    assert decide["rc"] == 4
    assert decide["detail"] == "calendar_unresolved"


def test_stage_failure_recorded_without_aborting_later_stages(fake_repo: Path) -> None:
    # fetch 失败 (rc 3): seed/decide/advance/finalize 照常; 整体 rc = 失败阶段数 = 1
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_FAIL_STAGE": "btst_court_fetch.py", "V3N_FAIL_RC": "3"})
    assert proc.returncode == 1
    records = _history(fake_repo)
    assert [r["stage"] for r in records] == list(STAGES)
    assert records[0]["rc"] == 3
    assert all(r["rc"] == 0 for r in records[1:])
    # fetch(败) + seed + spine 预检 + decide + finalize + outcome (R260/R321 C1)
    assert len(_invocations(fake_repo)) == 6


def test_seed_typed_refusal_recorded_with_code(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_FAIL_STAGE": "seed-evidence", "V3N_FAIL_RC": "2",
                                   "V3N_FAIL_STDOUT": '{"ok": false, "code": "seed_conflict", "message": "m", "details": {}}'})
    assert proc.returncode == 1
    records = _history(fake_repo)
    seed = next(r for r in records if r["stage"] == "seed")
    assert seed["rc"] == 2
    assert seed["detail"] == "seed_conflict"
    # 单阶段失败不中止后续
    assert next(r for r in records if r["stage"] == "decide")["rc"] == 0
    assert next(r for r in records if r["stage"] == "finalize")["rc"] == 0


def test_advance_invokes_pair_session_with_through_clamped_to_latest_bar(fake_repo: Path) -> None:
    _seed_pair_stores(
        fake_repo,
        pairs=["2026-01-01"],
        spine_rows=[("research.btst.regime", "2026-01-01", "2026-01-15")],
    )
    bar_source = _write_bars(fake_repo, ["20260101", "20260102"])
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_BAR_SOURCE": bar_source})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    advance_line = next(line for line in _invocations(fake_repo)
                        if " advance " in f" {line} ")
    assert "--execute" in advance_line
    assert "--signal-session" in advance_line and "2026-01-01" in advance_line
    # bar 只到 01-02, 未达 T+10 (01-15): through 收敛到最新 bar 会话
    assert "--through-session" in advance_line and "2026-01-02" in advance_line
    assert "--bar-source" in advance_line
    records = _history(fake_repo)
    advance = next(r for r in records if r["stage"] == "advance")
    assert advance["rc"] == 0
    assert advance["detail"] == "ok:2026-01-01->2026-01-02"


def test_advance_through_clamped_to_assessment_when_bars_beyond_window(fake_repo: Path) -> None:
    _seed_pair_stores(
        fake_repo,
        pairs=["2026-01-01"],
        spine_rows=[("research.btst.regime", "2026-01-01", "2026-01-15")],
    )
    bar_source = _write_bars(fake_repo, ["20260120"])
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_BAR_SOURCE": bar_source})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    advance_line = next(line for line in _invocations(fake_repo)
                        if " advance " in f" {line} ")
    # bar 已越过 T+10: through 冻结在评估会话, 绝不越窗 (advance_window_not_in_schedule 防线)
    assert "2026-01-15" in advance_line
    assert "2026-01-20" not in advance_line


def test_advance_skipped_when_no_bars_beyond_signal_session(fake_repo: Path) -> None:
    _seed_pair_stores(
        fake_repo,
        pairs=["2026-01-01"],
        spine_rows=[("research.btst.regime", "2026-01-01", "2026-01-15")],
    )
    bar_source = _write_bars(fake_repo, ["20260101"])
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_BAR_SOURCE": bar_source})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    records = _history(fake_repo)
    advance = next(r for r in records if r["stage"] == "advance")
    assert advance["rc"] == 0
    assert advance["detail"] == "skipped_no_new_bars:2026-01-01"
    assert not [line for line in _invocations(fake_repo) if " advance " in f" {line} "]


def test_advance_typed_refusal_recorded_with_code_and_session(fake_repo: Path) -> None:
    _seed_pair_stores(
        fake_repo,
        pairs=["2026-01-01"],
        spine_rows=[("research.btst.regime", "2026-01-01", "2026-01-15")],
    )
    bar_source = _write_bars(fake_repo, ["20260101", "20260102"])
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_FAIL_STAGE": "advance", "V3N_FAIL_RC": "2",
                                   "V3N_BAR_SOURCE": bar_source,
                                   "V3N_FAIL_STDOUT": '{"ok": false, "code": "bar_sessions_missing", "message": "m", "details": {}}'})
    assert proc.returncode == 1
    records = _history(fake_repo)
    advance = next(r for r in records if r["stage"] == "advance")
    assert advance["rc"] == 2
    assert advance["detail"] == "bar_sessions_missing:2026-01-01"
    assert next(r for r in records if r["stage"] == "finalize")["rc"] == 0


def test_advance_enumeration_failure_is_fail_closed(fake_repo: Path) -> None:
    # pair 会话不在 spine (决策库与 spine 分歧) → 阶段失败, 绝不静默跳过
    _seed_pair_stores(
        fake_repo,
        pairs=["2026-01-01"],
        spine_rows=[("research.btst.regime", "2026-02-02", "2026-02-16")],
    )
    bar_source = _write_bars(fake_repo, ["20260102"])
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_BAR_SOURCE": bar_source})
    assert proc.returncode == 1
    records = _history(fake_repo)
    advance = next(r for r in records if r["stage"] == "advance")
    assert advance["rc"] != 0
    assert advance["detail"] == "pair_enumeration_failed"
    assert not [line for line in _invocations(fake_repo) if " advance " in f" {line} "]
    assert next(r for r in records if r["stage"] == "finalize")["rc"] == 0


# ---- R223 Op1: deepest-advanceable-window advance (v1 单窗全跨度假设被生产
# dry-run 证伪: 窗口被冻结排程切片限定 = 信号+10 会话) ----
# 20260914 实录同构: pair 01-01..01-14, 入场簇 01-08 (pair 01-07)/01-09
# (pair 01-08) → min_entry=01-08, S* = 01-08, 窗口 [01-08..min(01-22, bar)]。
# per-pair 逐窗对 S>min_entry 结构性被 R216 覆盖门拒绝 = 逐夜确定性 rc=2。


def test_advance_deepest_advanceable_window_with_entry_cluster(fake_repo: Path) -> None:
    pairs = ["2026-01-01", "2026-01-02", "2026-01-05", "2026-01-06", "2026-01-07",
             "2026-01-08", "2026-01-09", "2026-01-12", "2026-01-13", "2026-01-14"]
    assessments = {
        "2026-01-01": "2026-01-15", "2026-01-02": "2026-01-16",
        "2026-01-05": "2026-01-19", "2026-01-06": "2026-01-20",
        "2026-01-07": "2026-01-21", "2026-01-08": "2026-01-22",
        "2026-01-09": "2026-01-23", "2026-01-12": "2026-01-26",
        "2026-01-13": "2026-01-27", "2026-01-14": "2026-01-28",
    }
    _seed_pair_stores(
        fake_repo,
        pairs=pairs,
        spine_rows=[("research.btst.regime", s, a) for s, a in assessments.items()],
        entries={"2026-01-07": "2026-01-08", "2026-01-08": "2026-01-09"},
    )
    bar_source = _write_bars(fake_repo, [f"202601{d:02d}" for d in range(1, 16)])
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_BAR_SOURCE": bar_source})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    advance_lines = [line for line in _invocations(fake_repo)
                     if " advance " in f" {line} "]
    # per-pair 形态 (修复前) 会对全部 10 个 pair 各发一次调用 — 单窗契约恰好一次
    assert len(advance_lines) == 1, advance_lines
    line = f" {advance_lines[0]} "
    # S* = deepest pair <= min_entry(01-08) = 01-08 (非最早 pair 01-01, 非最新 01-14)
    assert "--signal-session 2026-01-08" in line
    # through = min(A_S*=01-22, 最新 bar 01-15) = 01-15
    assert "--through-session 2026-01-15" in line
    records = _history(fake_repo)
    advance = next(r for r in records if r["stage"] == "advance")
    assert advance["rc"] == 0
    assert advance["detail"] == "ok:2026-01-08->2026-01-15"
    # 全部 pair 的出场在 S*+10 视野内 (BREACH 空) → 无披露行
    assert not [r for r in records if "pending_exit_horizon_breach" in r["detail"]]


def test_advance_breach_disclosure_recorded_when_frontier_beyond_all_windows(fake_repo: Path) -> None:
    # R224 BREACH v2: 最新 bar (01-30) 超出一切 pair 窗口 (最远 A=01-28) →
    # rollover 尾段无驱动窗口的结构性披露: rc=0 响亮行, 不计入失败;
    # ADVANCE 回退 deepest advanceable (01-08), through 钳回 A_S*=01-22
    pairs = ["2026-01-07", "2026-01-08", "2026-01-14"]
    assessments = {
        "2026-01-07": "2026-01-21", "2026-01-08": "2026-01-22",
        "2026-01-14": "2026-01-28",
    }
    _seed_pair_stores(
        fake_repo,
        pairs=pairs,
        spine_rows=[("research.btst.regime", s, a) for s, a in assessments.items()],
        entries={"2026-01-07": "2026-01-08", "2026-01-08": "2026-01-09",
                 "2026-01-14": "2026-01-15"},
    )
    bar_source = _write_bars(fake_repo, ["20260130"])
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_BAR_SOURCE": bar_source})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    records = _history(fake_repo)
    advance_ok = next(r for r in records if r["stage"] == "advance"
                      and r["detail"].startswith("ok:"))
    assert advance_ok["detail"] == "ok:2026-01-08->2026-01-22"
    breach = next(r for r in records if "pending_exit_horizon_breach" in r["detail"])
    assert breach["rc"] == 0
    # v2 列出全部评估窗已耗尽的 RUN pair (v1 只列 P > S*, 不含 01-07)
    assert "2026-01-14" in breach["detail"]
    assert "2026-01-07" in breach["detail"]
    # 披露行不计入整体失败数
    assert proc.returncode == 0


def test_advance_continuation_window_selected_when_frontier_beyond_star_horizon(fake_repo: Path) -> None:
    # R224 continuation: F=01-24 超出星窗视野 (01-08 的 A=01-22) → covering
    # pair = 01-14 (A=01-28 >= F, earliest) 的 continuation 窗口; 门放宽为
    # 验证式后该窗口合法 (窗口前入场行由 runner 验证已终结)
    pairs = ["2026-01-07", "2026-01-08", "2026-01-14"]
    assessments = {
        "2026-01-07": "2026-01-21", "2026-01-08": "2026-01-22",
        "2026-01-14": "2026-01-28",
    }
    _seed_pair_stores(
        fake_repo,
        pairs=pairs,
        spine_rows=[("research.btst.regime", s, a) for s, a in assessments.items()],
        entries={"2026-01-07": "2026-01-08", "2026-01-08": "2026-01-09",
                 "2026-01-14": "2026-01-15"},
    )
    bar_source = _write_bars(fake_repo, ["20260124"])
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_BAR_SOURCE": bar_source})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    advance_lines = [line for line in _invocations(fake_repo)
                     if " advance " in f" {line} "]
    assert len(advance_lines) == 1, advance_lines
    line = f" {advance_lines[0]} "
    assert "--signal-session 2026-01-14" in line
    assert "--through-session 2026-01-24" in line
    records = _history(fake_repo)
    advance = next(r for r in records if r["stage"] == "advance")
    assert advance["rc"] == 0
    assert advance["detail"] == "ok:2026-01-14->2026-01-24"
    assert not [r for r in records if "pending_exit_horizon_breach" in r["detail"]]


def _read_nightly_enum_body() -> str:
    import re

    script = NIGHTLY.read_text(encoding="utf-8")
    match = re.search(r'PAIR_ENUM_PY=\$\(cat <<\'PYEOF\'\n(.*?)\nPYEOF\n\)', script, re.DOTALL)
    assert match, "PAIR_ENUM_PY heredoc not found in nightly script"
    return match.group(1)


def _run_enum(fake_repo: Path, enum_body: str, *, pairs: list[str],
              spine_rows: list[tuple[str, str]],
              entries: dict[str, str | None] | None = None,
              decision_json: dict[str, str] | None = None,
              with_column: bool = True,
              latest_bar: str = "") -> subprocess.CompletedProcess:
    import shutil

    root = fake_repo / TRIAL_ROOT_REL
    if root.exists():
        shutil.rmtree(root)
    if with_column:
        _seed_pair_stores(fake_repo, pairs=pairs, spine_rows=spine_rows,
                          entries=entries, decision_json=decision_json)
    else:
        root.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(root / "decisions.sqlite3")
        conn.execute(
            "CREATE TABLE trial_arm_decisions ("
            "trial_id TEXT NOT NULL, signal_session TEXT NOT NULL,"
            " decision_cycle_id TEXT NOT NULL, arm TEXT NOT NULL)"
        )
        for session in pairs:
            conn.execute(
                "INSERT INTO trial_arm_decisions VALUES ('t', ?, 'c', 'champion')",
                (session,),
            )
        conn.commit()
        conn.close()
        conn = sqlite3.connect(root / "spine.sqlite3")
        conn.execute(
            "CREATE TABLE expected_sessions ("
            "research_program_id TEXT NOT NULL, signal_session TEXT NOT NULL,"
            " assessment_date TEXT NOT NULL)"
        )
        conn.executemany(
            "INSERT INTO expected_sessions VALUES (?, ?, ?)", spine_rows
        )
        conn.commit()
        conn.close()
    argv = [sys.executable, "-c", enum_body,
            str(root / "decisions.sqlite3"), str(root / "spine.sqlite3"),
            "research.btst.regime"]
    if latest_bar:
        argv.append(latest_bar)
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=TIMEOUT_S,
    )


def test_real_pair_enumerator_deepest_window_and_breach(fake_repo: Path) -> None:
    enum_body = _read_nightly_enum_body()

    # 入场簇 + F 在星窗视野内: ADVANCE 行 = (S*=01-08, A=01-22) —— 与 R223
    # 逐字节兼容; 未来 pair (01-12, 评估窗 01-26 覆盖 F 之后) 不再是 BREACH
    # (R224 门放宽后其出场尾段由自身 continuation 窗口驱动, v1 BREACH 废止)
    proc = _run_enum(
        fake_repo, enum_body,
        pairs=["2026-01-01", "2026-01-07", "2026-01-08", "2026-01-12"],
        spine_rows=[("research.btst.regime", "2026-01-01", "2026-01-15"),
                    ("research.btst.regime", "2026-01-07", "2026-01-21"),
                    ("research.btst.regime", "2026-01-08", "2026-01-22"),
                    ("research.btst.regime", "2026-01-12", "2026-01-26")],
        entries={"2026-01-07": "2026-01-08", "2026-01-08": "2026-01-09"},
        latest_bar="2026-01-10",
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == ["ADVANCE 2026-01-08 2026-01-22"]

    # F 超出星窗视野 (01-10 > 01-08 的 A=01-22? 否 → 换 F=01-24): covering
    # pair = earliest with assessment >= F = 01-12 (A=01-26) → continuation
    proc = _run_enum(
        fake_repo, enum_body,
        pairs=["2026-01-01", "2026-01-07", "2026-01-08", "2026-01-12"],
        spine_rows=[("research.btst.regime", "2026-01-01", "2026-01-15"),
                    ("research.btst.regime", "2026-01-07", "2026-01-21"),
                    ("research.btst.regime", "2026-01-08", "2026-01-22"),
                    ("research.btst.regime", "2026-01-12", "2026-01-26")],
        entries={"2026-01-07": "2026-01-08", "2026-01-08": "2026-01-09",
                 "2026-01-12": "2026-01-13"},
        latest_bar="2026-01-24",
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == ["ADVANCE 2026-01-12 2026-01-26"]

    # 多 covering: F=01-24 时 covering = [01-12(A 01-26), 01-14(A 01-28)]
    # → earliest covering (01-12); [-1] 变异即选 01-14 (P11 钉)
    proc = _run_enum(
        fake_repo, enum_body,
        pairs=["2026-01-07", "2026-01-08", "2026-01-12", "2026-01-14"],
        spine_rows=[("research.btst.regime", "2026-01-07", "2026-01-21"),
                    ("research.btst.regime", "2026-01-08", "2026-01-22"),
                    ("research.btst.regime", "2026-01-12", "2026-01-26"),
                    ("research.btst.regime", "2026-01-14", "2026-01-28")],
        entries={"2026-01-07": "2026-01-08", "2026-01-08": "2026-01-09",
                 "2026-01-12": "2026-01-13", "2026-01-14": "2026-01-15"},
        latest_bar="2026-01-24",
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == ["ADVANCE 2026-01-12 2026-01-26"]

    # F 超出一切 pair 窗口: BREACH v2 = 评估窗已耗尽的 RUN pair 全列,
    # ADVANCE 回退 deepest advanceable (幂等重放, 上层 through 钳制为 A_S*)
    proc = _run_enum(
        fake_repo, enum_body,
        pairs=["2026-01-07", "2026-01-08", "2026-01-12", "2026-01-14"],
        spine_rows=[("research.btst.regime", "2026-01-07", "2026-01-21"),
                    ("research.btst.regime", "2026-01-08", "2026-01-22"),
                    ("research.btst.regime", "2026-01-12", "2026-01-26"),
                    ("research.btst.regime", "2026-01-14", "2026-01-28")],
        entries={"2026-01-07": "2026-01-08", "2026-01-08": "2026-01-09",
                 "2026-01-12": "2026-01-13", "2026-01-14": "2026-01-15"},
        latest_bar="2026-01-30",
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [
        "ADVANCE 2026-01-08 2026-01-22",
        "BREACH 2026-01-07,2026-01-08,2026-01-12,2026-01-14",
    ]

    # 无任何入场: S* = 最新 pair (与无入场 trial 的现行行为兼容), 无 BREACH
    proc = _run_enum(
        fake_repo, enum_body,
        pairs=["2026-01-01", "2026-01-02"],
        spine_rows=[("research.btst.regime", "2026-01-01", "2026-01-15"),
                    ("research.btst.regime", "2026-01-02", "2026-01-16")],
        latest_bar="2026-01-20",
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == ["ADVANCE 2026-01-02 2026-01-16"]

    # 零 pair: 空 stdout rc=0 → 上层 skipped_no_pairs
    proc = _run_enum(fake_repo, enum_body, pairs=[], spine_rows=[])
    assert proc.returncode == 0
    assert proc.stdout.strip() == ""

    # 发散: pair 不在 spine → rc=3, 无 stdout
    proc = _run_enum(
        fake_repo, enum_body,
        pairs=["2026-01-01"],
        spine_rows=[("research.btst.regime", "2026-02-02", "2026-02-16")],
    )
    assert proc.returncode == 3
    assert proc.stdout.strip() == ""
    assert "absent from spine" in proc.stderr


def test_real_pair_enumerator_fail_closed_on_decision_json_shapes(fake_repo: Path) -> None:
    enum_body = _read_nightly_enum_body()

    # decision_json 列缺失 (schema 漂移) → rc=3
    proc = _run_enum(
        fake_repo, enum_body,
        pairs=["2026-01-01"],
        spine_rows=[("research.btst.regime", "2026-01-01", "2026-01-15")],
        with_column=False,
    )
    assert proc.returncode == 3
    assert proc.stdout.strip() == ""

    # decision_json 畸形 (不可解析) → rc=3
    proc = _run_enum(
        fake_repo, enum_body,
        pairs=["2026-01-01"],
        spine_rows=[("research.btst.regime", "2026-01-01", "2026-01-15")],
        decision_json={"2026-01-01": "{not-json"},
    )
    assert proc.returncode == 3
    assert proc.stdout.strip() == ""

    # RUN 决策缺 target_entry_session (json 键漂移) → rc=3, 不冒充无入场
    proc = _run_enum(
        fake_repo, enum_body,
        pairs=["2026-01-01"],
        spine_rows=[("research.btst.regime", "2026-01-01", "2026-01-15")],
        decision_json={"2026-01-01": json.dumps(
            {"artifact_kind": "ShadowDecision", "decision_cycle_id": "c"})},
    )
    assert proc.returncode == 3
    assert proc.stdout.strip() == ""

    # target_entry_session 形状漂移 (恰 10 位但无连字符) → rc=3 (R223 Op2 P12 钉:
    # ISO 形状校验弱化 (仅查长度) 会让 "2026010800" 放行, min_entry 字典序
    # 比较中毒 — 用例必须恰被连字符检查拒绝而非长度检查, 否则是假牙)
    proc = _run_enum(
        fake_repo, enum_body,
        pairs=["2026-01-01"],
        spine_rows=[("research.btst.regime", "2026-01-01", "2026-01-15")],
        entries={"2026-01-01": "2026010800"},
    )
    assert proc.returncode == 3
    assert proc.stdout.strip() == ""
    assert "target_entry_session malformed" in proc.stderr


def test_advance_multi_advance_row_drift_is_fail_closed(fake_repo: Path) -> None:
    # R223 Op2 P15 钉: 枚举器输出多行 ADVANCE = 漂移形态 — 选取面 (head/tail)
    # 必须不可达, 恰一行契约违例 → pair_enumeration_failed (绝不静默选一行)
    _seed_pair_stores(
        fake_repo,
        pairs=["2026-01-01", "2026-01-08"],
        spine_rows=[("research.btst.regime", "2026-01-01", "2026-01-15"),
                    ("research.btst.regime", "2026-01-08", "2026-01-22")],
    )
    bar_source = _write_bars(fake_repo, ["20260115"])
    stub_enum = _write_stub(
        fake_repo / "stub_enum_py",
        '#!/bin/bash\nprintf "ADVANCE 2026-01-01 2026-01-15\\nADVANCE 2026-01-08 2026-01-22\\n"\nexit 0\n',
    )
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_BAR_SOURCE": bar_source,
                                   "V3N_ENUM_PY": stub_enum})
    assert proc.returncode == 1, proc.stdout + proc.stderr
    records = _history(fake_repo)
    advance = next(r for r in records if r["stage"] == "advance"
                   and r["detail"] != "skipped_no_bars")
    assert advance["rc"] == 3
    assert advance["detail"] == "pair_enumeration_failed"
    assert not [line for line in _invocations(fake_repo) if " advance " in f" {line} "]


def test_settle_watch_settled_records_green_by_default(fake_repo: Path) -> None:
    # R251 契约更新: 链尾新增 settle-gate → settle-watch 不再是尾记录,
    # 断言改按 stage 选择 (门绿记录随其后, 阶段序由 STAGES 全序钉独占)
    proc = _run_nightly(fake_repo, "--selftest-once")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    records = _history(fake_repo)
    watch = next(r for r in records if r["stage"] == "settle-watch")
    assert watch["rc"] == 0
    assert watch["detail"] == "SETTLED open=0 closure=in_progress"


def test_settle_watch_pending_records_green_when_target_in_future(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_SETTLE_MODE": "pending"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    records = _history(fake_repo)
    watch = next(r for r in records if r["stage"] == "settle-watch")
    assert watch["rc"] == 0
    assert watch["detail"] == ("PENDING open=2 target=2026-09-22 "
                               "closure=in_progress")


def test_settle_watch_slipped_fails_loud_and_counts_failure(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_SETTLE_MODE": "slipped"})
    assert proc.returncode >= 1
    records = _history(fake_repo)
    watch = next(r for r in records if r["stage"] == "settle-watch")
    assert watch["rc"] == 4
    assert watch["detail"] == ("settlement_slipped:lots=600162.SH@2026-09-22 "
                               "closure=in_progress")
    assert "结算滑单" in proc.stdout


def test_settle_watch_evidence_cli_failure_is_fail_closed(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_SETTLE_MODE": "clifail"})
    assert proc.returncode >= 1
    records = _history(fake_repo)
    watch = next(r for r in records if r["stage"] == "settle-watch")
    assert watch["rc"] == 3
    assert watch["detail"] == "settle_watch_failed"


def test_settle_watch_malformed_json_is_fail_closed(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_SETTLE_MODE": "garbage"})
    assert proc.returncode >= 1
    records = _history(fake_repo)
    watch = next(r for r in records if r["stage"] == "settle-watch")
    assert watch["rc"] == 3
    assert watch["detail"] == "settle_watch_failed"


def test_settle_watch_closure_missing_is_fail_closed(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_SETTLE_MODE": "noclosure"})
    assert proc.returncode >= 1
    records = _history(fake_repo)
    watch = next(r for r in records if r["stage"] == "settle-watch")
    assert watch["rc"] == 3
    assert watch["detail"] == "settle_watch_failed"


def test_settle_watch_invokes_evidence_cli_readonly_after_finalize(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    log_path = fake_repo / "evidence_invocations.jsonl"
    lines = log_path.read_text().splitlines()
    # R248 起每夜恰两次冷读: settle-preflight (advance 前) + settle-watch (链尾)
    assert len(lines) == 2
    for line in lines:
        # 只读: 无 --execute (两个 consumer 永不驱动结算, 只读数报警/预演)
        assert "--execute" not in line
        assert "--json" in line
        assert f"--trial-root {fake_repo}/{TRIAL_ROOT_REL}" in line
        assert "--trial-id trial-btst-regime-r1" in line
    # 顺序: settle-preflight 在 advance 之前 (预防), settle-watch → settle-gate
    # 在链尾 (R251 契约更新: 门留痕随 settle-watch 之后)
    records = _history(fake_repo)
    assert [r["stage"] for r in records][-5:] == [
        "advance", "finalize", "settle-watch", "settle-gate", "outcome",
    ]
    assert records.index(next(r for r in records
                              if r["stage"] == "settle-preflight")) \
        < records.index(next(r for r in records if r["stage"] == "advance"))


# ---- settle-watch consumer 直测 (真实逻辑, 不经 sh; R247) ----

def _consumer_source() -> str:
    text = NIGHTLY.read_text()
    marker = "SETTLE_WATCH_PY=$(cat <<'PYEOF'"
    start = text.index(marker) + len(marker)
    begin = text.index("\n", start) + 1
    end = text.index("\nPYEOF", begin)
    return text[begin:end]


def _canned_evidence_body(doc: dict) -> str:
    # consumer 以 [sys.executable, cli] 调用 → 桩必须是 python 脚本;
    # 直接打印 JSON 文本 (repr 转义, 无二次 dumps)
    return "#!/usr/bin/env python3\nprint(" + repr(json.dumps(doc)) + ")\n"


def _run_consumer(tmp_path: Path, body: str) -> subprocess.CompletedProcess:
    cli = tmp_path / "evidence_stub"
    cli.write_text(body)
    cli.chmod(0o755)
    return subprocess.run(
        [sys.executable, "-c", _consumer_source(), str(cli),
         str(tmp_path / "trial-root"), "trial-x", str(tmp_path / "cal.json")],
        capture_output=True, text=True, timeout=TIMEOUT_S,
    )


def _closure_doc(champion_overdue: bool, challenger_overdue: bool,
                 target: str = "2026-09-22") -> dict:
    def arm(overdue: bool) -> dict:
        return {"open_lots": [{"security_id": "600162.SH",
                               "target_exit_session": target,
                               "exit_overdue": overdue}]}
    return {"closure": {"status": "in_progress", "arms": {
        "champion": arm(champion_overdue), "challenger": arm(challenger_overdue)}}}


def test_consumer_slipped_any_arm_overdue_exit4_single_line(tmp_path: Path) -> None:
    doc = _closure_doc(True, False)
    proc = _run_consumer(tmp_path, _canned_evidence_body(doc))
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert proc.stdout == ("SLIPPED lots=600162.SH@2026-09-22 "
                           "closure=in_progress\n")


def test_consumer_dedupes_tags_and_reports_min_pending_target(tmp_path: Path) -> None:
    doc = {"closure": {"status": "in_progress", "arms": {
        "champion": {"open_lots": [
            {"security_id": "600162.SH", "target_exit_session": "2026-09-22",
             "exit_overdue": False}]},
        "challenger": {"open_lots": [
            {"security_id": "600162.SH", "target_exit_session": "2026-09-22",
             "exit_overdue": False},
            {"security_id": "000001.SZ", "target_exit_session": "2026-09-23",
             "exit_overdue": False}]}}}}
    proc = _run_consumer(tmp_path, _canned_evidence_body(doc))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout == ("PENDING open=3 target=2026-09-22 "
                           "closure=in_progress\n")


def test_consumer_settled_and_failure_shapes(tmp_path: Path) -> None:
    settled = {"closure": {"status": "complete", "arms": {
        "champion": {"open_lots": []}, "challenger": {"open_lots": []}}}}
    proc = _run_consumer(tmp_path, _canned_evidence_body(settled))
    assert (proc.returncode, proc.stdout) == (0, "SETTLED open=0 closure=complete\n")
    # open_lots 键缺席 = 形态漂移 fail-closed (不静默当作零持仓)
    drift = {"closure": {"status": "in_progress", "arms": {"champion": {}}}}
    proc = _run_consumer(tmp_path, _canned_evidence_body(drift))
    assert proc.returncode == 3
    assert "open_lots_missing" in proc.stderr
    # evidence CLI 非零退出 (python 桩: stderr + exit 2)
    proc = _run_consumer(
        tmp_path, "#!/usr/bin/env python3\nimport sys\n"
                  "sys.stderr.write('boom\\n')\nsys.exit(2)\n")
    assert proc.returncode == 3
    assert "evidence_cli_failed" in proc.stderr


def test_consumer_fail_closed_on_garbage_and_missing_closure(tmp_path: Path) -> None:
    proc = _run_consumer(
        tmp_path, "#!/usr/bin/env python3\nprint('not-json')\n")
    assert proc.returncode == 3
    assert "json_malformed" in proc.stderr
    proc = _run_consumer(
        tmp_path, "#!/usr/bin/env python3\nprint('{\"status\": \"ok\"}')\n")
    assert proc.returncode == 3
    assert "closure_missing" in proc.stderr
    # arms 空 dict = closure_arms_missing fail-closed (R247 Op2 补钉:
    # 空 arms 不得静默等价零持仓)
    empty_arms = '{"closure": {"status": "x", "arms": {}}}'
    proc = _run_consumer(
        tmp_path, "#!/usr/bin/env python3\nprint('" + empty_arms + "')\n")
    assert proc.returncode == 3
    assert "closure_arms_missing" in proc.stderr


def test_consumer_positions_lots_mismatch_is_fail_closed(tmp_path: Path) -> None:
    # R247 Op2 补钉: closure.open_positions (同源计数) 与 itemized open_lots
    # 背离 = 载荷漂移 — 静默会把漏报的 OPEN lot 当 SETTLED 假绿 (漏报警通路)
    drift = ('{"closure": {"status": "in_progress", "arms": {"champion": '
             '{"open_positions": 2, "open_lots": [{"security_id": "600162.SH", '
             '"target_exit_session": "2026-09-22", "exit_overdue": false}]}, '
             '"challenger": {"open_positions": 0, "open_lots": []}}}}')
    proc = _run_consumer(
        tmp_path, "#!/usr/bin/env python3\nprint('" + drift + "')\n")
    assert proc.returncode == 3
    assert "positions_mismatch" in proc.stderr
    # open_positions 缺席 (旧形态) 不触发交叉断言 — 兼容不撕裂
    plain = ('{"closure": {"status": "in_progress", "arms": {"champion": '
             '{"open_lots": []}, "challenger": {"open_lots": []}}}}')
    proc = _run_consumer(
        tmp_path, "#!/usr/bin/env python3\nprint('" + plain + "')\n")
    assert proc.returncode == 0
    assert proc.stdout.startswith("SETTLED open=0")


def test_settle_watch_multi_line_output_is_fail_closed(fake_repo: Path) -> None:
    # R247 Op2 补钉: sh 级恰一行契约 (grep -cE '^(SETTLED|PENDING|SLIPPED)'
    # -ne 1 → settle_watch_failed) 的触发世界 — consumer 自身恒单行, 唯一
    # 可达通路 = V3N_SETTLE_PY 注入 rogue consumer 打两行 rc=0 输出
    rogue = _write_stub(
        fake_repo / "rogue_settle_py",
        '#!/bin/bash\nprintf "SETTLED open=0 closure=in_progress\\n'
        'SETTLED open=0 closure=in_progress\\n"\nexit 0\n',
    )
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_SETTLE_PY": rogue})
    assert proc.returncode >= 1
    records = _history(fake_repo)
    watch = next(r for r in records if r["stage"] == "settle-watch")
    assert watch["rc"] == 3
    assert watch["detail"] == "settle_watch_failed"


# ---- R248: settle-preflight 结算预演 (decide 后 advance 前; 预防 + 留痕) ----

def test_settle_preflight_skips_green_when_no_open_lots(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    records = _history(fake_repo)
    stage = next(r for r in records if r["stage"] == "settle-preflight")
    assert stage["rc"] == 0
    assert stage["detail"] == "PREFLIGHT_SKIP no_open"
    # 零 OPEN 时预演 CLI 绝不调用 (副本复制是有成本副作用, 无义务不预演)
    assert _preflight_invocations(fake_repo) == []


def test_settle_preflight_skips_when_target_beyond_horizon(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_SETTLE_MODE": "notimminent"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    stage = next(r for r in _history(fake_repo)
                 if r["stage"] == "settle-preflight")
    assert stage["rc"] == 0
    assert stage["detail"] == ("PREFLIGHT_SKIP not_imminent "
                               "target=2026-09-22 bar=2026-09-01")
    assert _preflight_invocations(fake_repo) == []


def test_settle_preflight_runs_rehearsal_when_imminent(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_SETTLE_MODE": "pending"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    stage = next(r for r in _history(fake_repo)
                 if r["stage"] == "settle-preflight")
    assert stage["rc"] == 0
    assert stage["detail"] == "PREFLIGHT_OK exit=2026-09-22 arms=2"
    calls = _preflight_invocations(fake_repo)
    assert len(calls) == 1
    line = f" {calls[0]} "
    # 预演面: 生产 root 字节级零写由工具自身守卫 (rc=4), 调用方供 canonical 绝对路径
    assert f"--trial-root {fake_repo}/{TRIAL_ROOT_REL} " in line
    assert "--identity-dir" in line
    assert "--trial-id trial-btst-regime-r1" in line
    assert "--calendar" in line
    assert "--bar-source" in line
    assert f"--scratch-root {fake_repo}/data/tmp/v3_settlement_preflight" in line
    # 预演工具无 --execute 面 (R246 契约): 调用方也不得注入
    assert "--execute" not in calls[0]
    # --keep 注入面 (R248 Op2 补钉): 成功路径副本必须即清理, 探针注入 --keep
    # (每夜副本滞留磁盘) 不得放行
    assert "--keep" not in calls[0]


def test_settle_preflight_rehearsal_failure_loud_advance_continues(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_SETTLE_MODE": "pending",
                                   "V3N_PREFLIGHT_MODE": "fail"})
    assert proc.returncode >= 1
    records = _history(fake_repo)
    stage = next(r for r in records if r["stage"] == "settle-preflight")
    assert stage["rc"] == 3
    assert stage["detail"] == "settle_preflight_failed"
    # 宪法 #9: 退出义务不因预演失败停 — advance 照常运行且在预演之后
    advance = next(r for r in records if r["stage"] == "advance")
    assert advance["rc"] == 0
    assert records.index(stage) < records.index(advance)


def test_settle_preflight_root_mutation_is_loudest(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_SETTLE_MODE": "pending",
                                   "V3N_PREFLIGHT_MODE": "mutate"})
    assert proc.returncode >= 1
    stage = next(r for r in _history(fake_repo)
                 if r["stage"] == "settle-preflight")
    assert stage["rc"] == 4
    assert stage["detail"] == "preflight_root_mutated"
    assert "生产 root" in proc.stdout


def test_settle_preflight_evidence_failure_is_fail_closed(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_SETTLE_MODE": "clifail"})
    assert proc.returncode >= 1
    records = _history(fake_repo)
    stage = next(r for r in records if r["stage"] == "settle-preflight")
    assert stage["rc"] == 3
    assert stage["detail"] == "settle_preflight_failed"
    assert _preflight_invocations(fake_repo) == []


def test_settle_preflight_missing_bar_horizon_is_fail_closed(fake_repo: Path) -> None:
    # OPEN 在场而 latest_bar_session 缺席 = 视野未知, 不能诚实判定 imminence
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_SETTLE_MODE": "nobar"})
    assert proc.returncode >= 1
    stage = next(r for r in _history(fake_repo)
                 if r["stage"] == "settle-preflight")
    assert stage["rc"] == 3
    assert stage["detail"] == "settle_preflight_failed"
    assert _preflight_invocations(fake_repo) == []


def test_settle_preflight_report_not_ok_is_fail_closed(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_SETTLE_MODE": "pending",
                                   "V3N_PREFLIGHT_MODE": "notok"})
    assert proc.returncode >= 1
    stage = next(r for r in _history(fake_repo)
                 if r["stage"] == "settle-preflight")
    assert stage["rc"] == 3
    assert stage["detail"] == "settle_preflight_failed"


def test_settle_preflight_multi_line_output_is_fail_closed(fake_repo: Path) -> None:
    # sh 级恰一行契约 (grep -cE '^PREFLIGHT_(OK|SKIP)' -ne 1 → fail-closed) 的
    # 触发世界 — consumer 自身恒单行, 唯一可达通路 = V3N_PREFLIGHT_PY 注入
    # rogue consumer 打两行 rc=0 输出 (R247 Op2 rogue settle 同构)
    rogue = _write_stub(
        fake_repo / "rogue_preflight_py",
        '#!/bin/bash\nprintf "PREFLIGHT_SKIP no_open\\n'
        'PREFLIGHT_SKIP no_open\\n"\nexit 0\n',
    )
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_PREFLIGHT_PY": rogue})
    assert proc.returncode >= 1
    stage = next(r for r in _history(fake_repo)
                 if r["stage"] == "settle-preflight")
    assert stage["rc"] == 3
    assert stage["detail"] == "settle_preflight_failed"


# ---- settle-preflight consumer 直测 (真实逻辑, 不经 sh; R248) ----

def _preflight_consumer_source() -> str:
    text = NIGHTLY.read_text()
    marker = "PREFLIGHT_CONSUMER_PY=$(cat <<'PYEOF'"
    start = text.index(marker) + len(marker)
    begin = text.index("\n", start) + 1
    end = text.index("\nPYEOF", begin)
    return text[begin:end]


def _run_preflight_consumer(
    tmp_path: Path, evidence_body: str,
    preflight_body: str | None = None,
) -> tuple[subprocess.CompletedProcess, list[str]]:
    cli = tmp_path / "evidence_stub"
    cli.write_text(evidence_body)
    cli.chmod(0o755)
    pf = tmp_path / "preflight_stub"
    if preflight_body is None:
        log = tmp_path / "preflight_calls.jsonl"
        preflight_body = (
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            f"open({str(log)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
            "print(json.dumps({'ok': True, 'exit_session': '2026-09-22', "
            "'settlements': [{}, {}]}))\n"
        )
    pf.write_text(preflight_body)
    pf.chmod(0o755)
    log = tmp_path / "preflight_calls.jsonl"
    # 同 tmp_path 多次调用时日志不跨运行累积 (每运行独立计数)
    log.unlink(missing_ok=True)
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    proc = subprocess.run(
        [sys.executable, "-c", _preflight_consumer_source(), str(cli),
         str(pf), str(tmp_path / "trial-root"), "trial-x",
         str(tmp_path / "identity"), str(tmp_path / "cal.json"),
         str(tmp_path / "bars"), str(scratch)],
        capture_output=True, text=True, timeout=TIMEOUT_S,
    )
    calls = []
    if log.exists():
        calls = log.read_text().splitlines()
    return proc, calls


def _preflight_doc(target: str, latest_bar: str | None) -> dict:
    lot = {"security_id": "600162.SH", "target_exit_session": target,
           "exit_overdue": False}
    closure = {"status": "in_progress", "arms": {
        "champion": {"open_lots": [lot]},
        "challenger": {"open_lots": [dict(lot)]}}}
    if latest_bar is not None:
        closure["latest_bar_session"] = latest_bar
    return {"closure": closure}


def test_preflight_consumer_horizon_boundary_and_skip(tmp_path: Path) -> None:
    def body(doc: dict) -> str:
        return _canned_evidence_body(doc)

    # 距离恰 5 日历日 (窗内边界) → 预演调用
    proc, calls = _run_preflight_consumer(
        tmp_path, body(_preflight_doc("2026-09-22", "2026-09-17")))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout == "PREFLIGHT_OK exit=2026-09-22 arms=2\n"
    assert len(calls) == 1
    # 距离 6 日 (窗外) → SKIP 且零调用
    proc, calls = _run_preflight_consumer(
        tmp_path, body(_preflight_doc("2026-09-22", "2026-09-16")))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout == ("PREFLIGHT_SKIP not_imminent "
                           "target=2026-09-22 bar=2026-09-16\n")
    assert calls == []


def test_preflight_consumer_overdue_gap_still_rehearses(tmp_path: Path) -> None:
    # 滑单顺延夜 (target < latest bar, 负距离): settle-watch 负责响亮, 预演
    # 照常运行提供诊断读数 — 绝不因负距离静默跳过
    proc, calls = _run_preflight_consumer(
        tmp_path, _canned_evidence_body(_preflight_doc("2026-09-22",
                                                       "2026-09-23")))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout == "PREFLIGHT_OK exit=2026-09-22 arms=2\n"
    assert len(calls) == 1


def test_preflight_consumer_earliest_target_is_min_not_max(tmp_path: Path) -> None:
    # R248 Op2 补钉: 既有钉双臂同 target, earliest 取 min 或 max 读数相同 —
    # min→max 探针零钉可杀 (等价存活面)。非对称双 target: min 在窗内,
    # max 在窗外, imminence 必须按 earliest (min) 判定并触发预演。
    doc = {"closure": {"status": "in_progress",
                       "latest_bar_session": "2026-09-18",
                       "arms": {
                           "champion": {"open_lots": [
                               {"security_id": "600162.SH",
                                "target_exit_session": "2026-09-22",
                                "exit_overdue": False}]},
                           "challenger": {"open_lots": [
                               {"security_id": "000001.SZ",
                                "target_exit_session": "2026-10-15",
                                "exit_overdue": False}]}}}}
    proc, calls = _run_preflight_consumer(
        tmp_path, _canned_evidence_body(doc))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout == "PREFLIGHT_OK exit=2026-09-22 arms=2\n"
    assert len(calls) == 1


def test_preflight_consumer_fail_closed_shapes(tmp_path: Path) -> None:
    # 零 OPEN → SKIP no_open 零调用
    settled = {"closure": {"status": "complete", "arms": {
        "champion": {"open_lots": []}, "challenger": {"open_lots": []}}}}
    proc, calls = _run_preflight_consumer(
        tmp_path, _canned_evidence_body(settled))
    assert (proc.returncode, proc.stdout) == (0, "PREFLIGHT_SKIP no_open\n")
    assert calls == []
    # OPEN 在场而 latest_bar 缺席 → bar_horizon_unknown fail-closed
    proc, calls = _run_preflight_consumer(
        tmp_path, _canned_evidence_body(_preflight_doc("2026-09-22", None)))
    assert proc.returncode == 3
    assert "bar_horizon_unknown" in proc.stderr
    assert calls == []
    # target 字段非字符串 → lot_fields fail-closed
    drift = {"closure": {"status": "in_progress", "latest_bar_session":
                         "2026-09-18", "arms": {"champion": {"open_lots": [
                             {"security_id": "600162.SH",
                              "target_exit_session": 20260922}]}}}}
    proc, calls = _run_preflight_consumer(
        tmp_path, _canned_evidence_body(drift))
    assert proc.returncode == 3
    assert "lot_fields" in proc.stderr
    # 预演 CLI rc=4 (root mutated) 原样透传
    proc, calls = _run_preflight_consumer(
        tmp_path, _canned_evidence_body(_preflight_doc("2026-09-22",
                                                       "2026-09-18")),
        preflight_body="#!/usr/bin/env python3\nimport sys\nsys.exit(4)\n")
    assert proc.returncode == 4
    assert "preflight_root_mutated" in proc.stderr
    # 预演 rc=0 但报告非 JSON → report_malformed fail-closed
    proc, calls = _run_preflight_consumer(
        tmp_path, _canned_evidence_body(_preflight_doc("2026-09-22",
                                                       "2026-09-18")),
        preflight_body="#!/usr/bin/env python3\nprint('garbage')\n")
    assert proc.returncode == 3
    assert "report_malformed" in proc.stderr
    # open_positions 与 itemized open_lots 背离 (R247 Op2 固定审查位镜像)
    mismatch = ('{"closure": {"status": "in_progress", '
                '"latest_bar_session": "2026-09-18", "arms": {"champion": '
                '{"open_positions": 2, "open_lots": [{"security_id": '
                '"600162.SH", "target_exit_session": "2026-09-22", '
                '"exit_overdue": false}]}, "challenger": '
                '{"open_positions": 0, "open_lots": []}}}}')
    proc, calls = _run_preflight_consumer(
        tmp_path, "#!/usr/bin/env python3\nprint('" + mismatch + "')\n")
    assert proc.returncode == 3
    assert "positions_mismatch" in proc.stderr
    assert calls == []
    # target 非法日期串 (形状对而值非法) → date_malformed fail-closed
    # (R248 Op2 补钉: ValueError 捕获分支此前无钉, 探针摘除捕获时 sh 级
    # rc3 钉对 traceback 与 typed 码不可区分)
    bad_date = _preflight_doc("2026-13-45", "2026-09-18")
    proc, calls = _run_preflight_consumer(
        tmp_path, _canned_evidence_body(bad_date))
    assert proc.returncode == 3
    assert "date_malformed" in proc.stderr
    assert calls == []
    # arm 无 open_lots 键 → open_lots_missing fail-closed (R248 Op2 补钉,
    # R247 Op2 arms 空守卫同族: 键缺席不得静默等价零持仓)
    no_lots_key = ('{"closure": {"status": "in_progress", '
                   '"latest_bar_session": "2026-09-18", "arms": '
                   '{"champion": {}, "challenger": {"open_lots": []}}}}')
    proc, calls = _run_preflight_consumer(
        tmp_path, "#!/usr/bin/env python3\nprint('" + no_lots_key + "')\n")
    assert proc.returncode == 3
    assert "open_lots_missing" in proc.stderr
    # evidence 侧畸形 JSON → json_malformed 码直测 (R248 Op2 补钉: sh 级
    # rc3 钉对「吞掉畸形改走 closure_missing」的探针不可区分, 码必须钉死)
    proc, calls = _run_preflight_consumer(
        tmp_path, "#!/usr/bin/env python3\nprint('not-json-evidence')\n")
    assert proc.returncode == 3
    assert "json_malformed" in proc.stderr
    assert calls == []
    # 预演报告缺 ok 键 (JSON 合法但 {"exit_session": ...}) → report_not_ok
    # fail-closed (R248 Op2 补钉: 探针把 is not True 弱化为 is False 时,
    # 既有 notok 钉 [ok:false] 两读数同向, 唯缺 ok 形态可区分)
    proc, calls = _run_preflight_consumer(
        tmp_path, _canned_evidence_body(_preflight_doc("2026-09-22",
                                                       "2026-09-18")),
        preflight_body="#!/usr/bin/env python3\n"
                       "print('{\"exit_session\": \"2026-09-22\"}')\n")
    assert proc.returncode == 3
    assert "report_not_ok" in proc.stderr
    assert calls == []


# ---- R251: settle-gate 结算周就绪门留痕 (链尾; R249 工具链内自动化) ----

def test_settle_gate_ready_records_green_by_default(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    records = _history(fake_repo)
    # 链尾恰为 settle-gate, 默认世界 (无 OPEN 义务形态由 stub ready 覆盖)
    assert records[-2]["stage"] == "settle-gate"
    assert records[-1]["stage"] == "outcome"
    assert records[-1]["rc"] == 0
    assert records[-1]["detail"] == "published:0 registered:0"


def test_settle_gate_not_ready_fails_loud_and_counts_failure(fake_repo: Path) -> None:
    # rc=1 GATE_NOT_READY = 就绪判定红 (需要人) — 计入 FAILS 响亮,
    # checks= 明细原样入史 (不重跑 gate 消红, 人工修复才是出口)
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_GATE_MODE": "notready"})
    assert proc.returncode >= 1
    records = _history(fake_repo)
    gate = next(r for r in records if r["stage"] == "settle-gate")
    assert gate["rc"] == 1
    assert gate["detail"] == ("gate_not_ready:checks=bar_source,"
                              "exit_preflight")
    assert "NOT_READY" in proc.stdout


def test_settle_gate_evidence_unavailable_is_fail_closed(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_GATE_MODE": "evidence"})
    assert proc.returncode >= 1
    records = _history(fake_repo)
    gate = next(r for r in records if r["stage"] == "settle-gate")
    assert gate["rc"] == 3
    assert gate["detail"] == "gate_evidence_unavailable"


def test_settle_gate_root_mutation_is_loudest(fake_repo: Path) -> None:
    # rc=4 = 只读就绪门期间 root/identity 字节变化 — 最响亮失败族
    # (R108/R246 同款语义), 单独 code 留史便于运维告警分流
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_GATE_MODE": "mutated"})
    assert proc.returncode >= 1
    records = _history(fake_repo)
    gate = next(r for r in records if r["stage"] == "settle-gate")
    assert gate["rc"] == 4
    assert gate["detail"] == "gate_root_mutated"


def test_settle_gate_output_drift_is_fail_closed(fake_repo: Path) -> None:
    # rc=0 但 stdout 无任何 GATE_* 判定行 = 输出形态漂移 (CLI 被替换/
    # 版本漂移) — 绝不静默当绿, settle-watch 恰一行契约同族
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_GATE_MODE": "drift"})
    assert proc.returncode >= 1
    records = _history(fake_repo)
    gate = next(r for r in records if r["stage"] == "settle-gate")
    assert gate["rc"] == 3
    assert gate["detail"] == "gate_output_drift"


def test_settle_gate_invokes_cli_readonly_after_settle_watch(fake_repo: Path) -> None:
    proc = _run_nightly(fake_repo, "--selftest-once")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    log_path = fake_repo / "gate_invocations.jsonl"
    lines = log_path.read_text().splitlines()
    # 每夜恰一次; 只读聚合器 — 绝无 --execute 面
    assert len(lines) == 1
    # R251 Op2 升级: 恰等全串断言 (子集式逐 flag 存在性对额外 flag 注入面
    # 不设防 — --json/--arms 漂移/任何未声明参数都必须不可通过)
    expected_argv = (
        f"--trial-root {fake_repo}/{TRIAL_ROOT_REL} "
        "--trial-id trial-btst-regime-r1 "
        f"--identity-dir {fake_repo}/data/v3_governance_identity "
        f"--calendar {fake_repo}/data/reports/trade_calendar.json "
        f"--bar-source {fake_repo}/data/research/btst_court/raw/daily"
    )
    assert lines[0] == expected_argv, lines[0]
    # 阶段序: settle-gate 紧随 settle-watch 之后 (门留痕在滑单守卫之后)
    records = _history(fake_repo)
    assert records.index(next(r for r in records
                              if r["stage"] == "settle-watch")) \
        < records.index(next(r for r in records if r["stage"] == "settle-gate"))
    assert [r["stage"] for r in records] == list(STAGES)


# ---- R251 Op2: 对抗收口补钉 (恰一行家族 + rc 权威语义 + 兜底分支) ----

def test_settle_gate_settled_and_not_applicable_verdicts_record_green(
        fake_repo: Path) -> None:
    # 绿判定行三形态中 Op1 只钉了 READY — SETTLED (09-22 结算夜后的常态) 与
    # NOT_APPLICABLE (零义务) 的绿记录通路补钉
    for mode, verdict in (("settled", "GATE_SETTLED closed_lots=2"),
                          ("notapplicable",
                           "GATE_NOT_APPLICABLE reason=no_open_obligations")):
        proc = _run_nightly(fake_repo, "--selftest-once",
                            extra_env={"V3N_GATE_MODE": mode})
        assert proc.returncode == 0, (mode, proc.stdout + proc.stderr)
        records = _history(fake_repo)
        # 同一 fake_repo 双跑历史累积 → 取最后一次 settle-gate 记录
        gate = [r for r in records if r["stage"] == "settle-gate"][-1]
        assert gate["rc"] == 0, mode
        assert gate["detail"] == verdict, mode


def test_settle_gate_rc_zero_with_not_ready_line_is_drift(fake_repo: Path) -> None:
    # rc 与判定行背离 (rc=0 携 NOT_READY 行) — rc 权威语义钉死: 绝不因行内容
    # 升级为 not_ready 响亮通道, 也绝不因 count==1 降级为绿 → gate_output_drift
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_GATE_MODE": "rclinelie"})
    assert proc.returncode >= 1
    records = _history(fake_repo)
    gate = next(r for r in records if r["stage"] == "settle-gate")
    assert gate["rc"] == 3
    assert gate["detail"] == "gate_output_drift"


def test_settle_gate_rc_one_without_line_falls_back_to_unknown(fake_repo: Path) -> None:
    # rc=1 而判定行缺席 — checks=unknown 兜底分支钉死 (失败方向不变, rc 权威)
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_GATE_MODE": "silentfail"})
    assert proc.returncode >= 1
    records = _history(fake_repo)
    gate = next(r for r in records if r["stage"] == "settle-gate")
    assert gate["rc"] == 1
    assert gate["detail"] == "gate_not_ready:checks=unknown"


def test_settle_gate_unexpected_rc_records_gate_failed(fake_repo: Path) -> None:
    # 非 0/1/3/4 的意外 rc — gate_failed 兜底分支钉死 (判定行是绿的也不算绿:
    # rc 权威, 契约外形态一律失败计数)
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_GATE_MODE": "weirdrc"})
    assert proc.returncode >= 1
    records = _history(fake_repo)
    gate = next(r for r in records if r["stage"] == "settle-gate")
    assert gate["rc"] == 7
    assert gate["detail"] == "gate_failed"


def test_settle_gate_double_verdict_lines_are_fail_closed(fake_repo: Path) -> None:
    # P1 补钉主世界: rogue gate 打双 GATE_ 行 — Op1 的 -m1 取首行静默当绿是
    # 假绿通路 (settle-watch 恰一行契约 R247 Op2 P8 家族), 计数!=1 → drift
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_GATE_MODE": "twolines"})
    assert proc.returncode >= 1
    records = _history(fake_repo)
    gate = next(r for r in records if r["stage"] == "settle-gate")
    assert gate["rc"] == 3
    assert gate["detail"] == "gate_output_drift"


def test_selftest_touches_no_lock_or_pid(fake_repo: Path) -> None:
    _run_nightly(fake_repo, "--selftest-once")
    assert not (fake_repo / "logs" / ".daily_daemon.pid").exists()
    assert not (fake_repo / "logs" / ".daily_daemon.lock.d").exists()


def _install_bre_literal_grep_shim(fake_repo: Path) -> Path:
    r"""模拟 toybox 0.8.13 (brokered 宿主): BRE 交替 ``\|`` 不是操作符。

    BSD/GNU grep 把 ``'^ADVANCE \|^BREACH '`` 当交替; toybox 把 ``\|`` 解析成
    字面量, 同一物理输出被判"无一行匹配"。shim 只把带 ``\|`` 的模式参数改写成
    等价的 BRE 字面量表达 (``[|]``), 其余参数逐字透传给系统 grep。
    """
    shim_dir = fake_repo / "shim"
    shim_dir.mkdir(exist_ok=True)
    shim = shim_dir / "grep"
    shim.write_text(
        r"""#!/bin/bash
out=()
for arg in "$@"; do
  case "$arg" in
    *'\|'*) arg="$(printf '%s' "$arg" | sed 's/\\|/[|]/g')" ;;
  esac
  out+=("$arg")
done
exec /usr/bin/grep "${out[@]}"
""",
        encoding="utf-8",
    )
    shim.chmod(0o755)
    return shim_dir


def test_advance_shape_predicate_is_portable_under_bre_literal_grep(
    fake_repo: Path,
) -> None:
    # R310: 同一枚举器输出在 BRE 字面量方言 (toybox) 下曾被判形态漂移 —
    # 修复后 advance 形态判定必须与 BSD/GNU 方言给出同一结论。
    _seed_pair_stores(
        fake_repo,
        pairs=["2026-01-01"],
        spine_rows=[("research.btst.regime", "2026-01-01", "2026-01-15")],
    )
    bar_source = _write_bars(fake_repo, ["20260101", "20260102"])
    shim_dir = _install_bre_literal_grep_shim(fake_repo)
    proc = _run_nightly(
        fake_repo,
        "--selftest-once",
        extra_env={
            "V3N_BAR_SOURCE": bar_source,
            "PATH": f"{shim_dir}:{os.environ.get('PATH', '')}",
        },
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    records = _history(fake_repo)
    advance = next(r for r in records if r["stage"] == "advance")
    assert advance["rc"] == 0, advance
    assert advance["detail"] == "ok:2026-01-01->2026-01-02"
    assert [line for line in _invocations(fake_repo)
            if " advance " in f" {line} "]


def test_nightly_script_has_no_bre_alternation_grep_predicates() -> None:
    # 家族闭合: BRE 交替在本脚本里没有第二处 (R309 混用面) — 新增谓词一律 ERE。
    offenders = [
        line.strip()
        for line in NIGHTLY.read_text(encoding="utf-8").splitlines()
        if "grep" in line
        and not line.lstrip().startswith("#")
        and "\\|" in line
    ]
    assert offenders == []


def test_outcome_parser_ignores_warning_prefix(fake_repo: Path) -> None:
    noisy = (
        "WARNING:src.data.enhanced_cache:Redis connection failed: Error 61 ...\n"
        + json.dumps({"ok": True, "mode": "execute", "registered_plan_lines": 0,
                      "published_outcomes": []})
    )
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_OUTCOME_STDOUT": noisy})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    outcome = _history(fake_repo)[-1]
    assert outcome["stage"] == "outcome"
    assert outcome["rc"] == 0
    assert outcome["detail"] == "published:0 registered:0"


def test_outcome_parser_handles_trailing_noise_and_counts_published(fake_repo: Path) -> None:
    payload = json.dumps({
        "ok": True, "mode": "execute", "registered_plan_lines": 3,
        "published_outcomes": [{"id": 1}, {"id": 2}],
    })
    noisy = "WARNING: first line\n" + payload + "\ntrailing diagnostic line"
    proc = _run_nightly(fake_repo, "--selftest-once",
                        extra_env={"V3N_OUTCOME_STDOUT": noisy})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    outcome = _history(fake_repo)[-1]
    assert outcome["detail"] == "published:2 registered:3"


def test_outcome_parser_keeps_unknown_without_json_dict(fake_repo: Path) -> None:
    for stdout in ("WARNING: no json here", "[1, 2, 3]", "{not-json"):
        proc = _run_nightly(fake_repo, "--selftest-once",
                            extra_env={"V3N_OUTCOME_STDOUT": stdout})
        assert proc.returncode == 0, proc.stdout + proc.stderr
        outcome = _history(fake_repo)[-1]
        assert outcome["stage"] == "outcome"
        assert outcome["rc"] == 0
        assert outcome["detail"] == "published:unknown"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
