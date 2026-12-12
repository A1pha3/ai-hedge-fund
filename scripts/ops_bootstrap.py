#!/usr/bin/env python3
"""生产循环自愈入口 (R313 C1, D1 决策落地) — 一条命令：查活，死了就拉起来。

## 为什么是「唤醒补跑」而不是 launchd

本机实测（AGENTS.md 2026-08-18 探针）：外置卷 `/Volumes/...` 受 macOS TCC
保护，**launchd / cron 启动的进程读卷上文件被拒（rc=126/78）**。所以
「恢复 launchd」在本机不可行；唯一可行的是由**有授权的上下文**（用户终端 /
带 app 授权的会话）在唤醒时补跑。R311 的事故正是：daemon 由会话 nohup 启动，
宿主关闭即被回收，此后 23 个交易会话无人发现。

本脚本把「检查 → 拉起 → 复核」压成一条命令，供任意唤醒/任意人机械执行：

    uv run python scripts/ops_bootstrap.py            # 查活；死了就拉起；复核
    uv run python scripts/ops_bootstrap.py --check    # 只查不拉（纯只读）

## 语义（全部幂等）

- 判定复用 ``ops_loop_health.check_scheduler``（**单一实现**：不会出现两套
  活性语义）；pid 文件缺失/畸形/进程不在 → 视为死。
- 已活 → ``started=False``，**不调用任何启动动作**（零副作用）。
- 死 → 以**系统 PATH** 启动 ``scripts/daily_daemon.sh``（daemon 自带单实例
  锁，重复启动只会 exit，不会双开），轮询等 pid 生效并复核。
- 拉起后仍不活 → ``converged=False``，rc=1（**不重试第二次**：反复拉起会把
  真正的环境故障（TCC/解释器）掩盖成噪声）。
- 只读模式（``--check``）：绝不写、绝不启动。

退出码：0 = 调度器活（原本活着或本次拉起成功）；1 = 仍不活；3 = 环境不可用
（解释器/脚本缺失）。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from ops_loop_health import (  # noqa: E402
    DEFAULT_PATHS,
    STATUS_OK,
    check_scheduler,
)

REPO_ROOT = _SCRIPTS.parent
DAEMON_SCRIPT = _SCRIPTS / "daily_daemon.sh"
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin"
PID_WAIT_SECONDS = 10.0
PID_POLL_INTERVAL = 0.25


def start_daemon(
    repo_root: Path,
    script: Path,
    *,
    popen=subprocess.Popen,
    env_path: str = SYSTEM_PATH,
) -> dict:
    """以系统 PATH 后台启动 daemon (nohup 语义: 脱离本进程会话)。"""
    if not script.is_file():
        return {"launched": False, "error": "daemon_script_missing", "path": str(script)}
    env = dict(os.environ)
    env["PATH"] = env_path
    log_dir = repo_root / "logs" / "cron"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "daemon.log"
    handle = log_path.open("ab")
    try:
        process = popen(
            ["bash", str(script)],
            cwd=str(repo_root),
            env=env,
            stdout=handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    finally:
        handle.close()
    return {"launched": True, "pid": getattr(process, "pid", None)}


def wait_for_scheduler(pid_file: Path, *, timeout: float = PID_WAIT_SECONDS) -> dict:
    """轮询直到调度器活或超时 (返回最后一次判定)。"""
    deadline = time.monotonic() + timeout
    last = check_scheduler(pid_file)
    while last["status"] != STATUS_OK and time.monotonic() < deadline:
        time.sleep(PID_POLL_INTERVAL)
        last = check_scheduler(pid_file)
    return last


def bootstrap(
    paths=DEFAULT_PATHS,
    *,
    check_only: bool = False,
    repo_root: Path = REPO_ROOT,
    script: Path = DAEMON_SCRIPT,
    launcher=start_daemon,
    waiter=wait_for_scheduler,
) -> dict:
    before = check_scheduler(paths.daemon_pid)
    result = {
        "before": before,
        "started": False,
        "launch": None,
        "after": before,
        "converged": before["status"] == STATUS_OK,
    }
    if result["converged"] or check_only:
        return result
    launch = launcher(repo_root, script)
    result["launch"] = launch
    result["started"] = bool(launch.get("launched"))
    if not result["started"]:
        return result
    after = waiter(paths.daemon_pid)
    result["after"] = after
    result["converged"] = after["status"] == STATUS_OK
    return result


def render(result: dict) -> str:
    before, after = result["before"], result["after"]
    lines = [f"生产循环自愈: {before['detail']}"]
    if result["started"]:
        lines.append(f"  已拉起 daemon (系统 PATH): pid {result['launch'].get('pid')}")
        state = "已恢复" if result["converged"] else "仍未活 (超时)"
        lines.append(f"  复核: {state} — {after['detail']}")
    elif result["converged"]:
        lines.append("  无需动作 (调度器存活)")
    else:
        reason = (result.get("launch") or {}).get("error") or "未拉起"
        lines.append(f"  未拉起: {reason}")
    lines.append("  完整八项体检: uv run python scripts/ops_loop_health.py")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--check", action="store_true", help="只查不拉 (纯只读)")
    parser.add_argument("--json", action="store_true", help="结构化输出")
    args = parser.parse_args(argv)

    if not DEFAULT_PATHS.daemon_pid.parent.is_dir():
        print(json.dumps({"ok": False, "code": "repo_layout_missing"}, ensure_ascii=False))
        return 3
    result = bootstrap(DEFAULT_PATHS, check_only=args.check)
    payload = {
        "ok": result["converged"],
        "check_only": args.check,
        "started": result["started"],
        **result,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(render(result))
    return 0 if result["converged"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
