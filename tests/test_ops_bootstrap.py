"""生产循环自愈入口契约 (R313 C1, D1) — hermetic stub daemon, 零生产进程。

被验契约 (scripts/ops_bootstrap.py):
- 判定复用 ops_loop_health.check_scheduler (单一实现);
- 已活 → started=False 且**不调用启动** (幂等零副作用);
- 死 → 拉起一次并等待 pid 生效; 拉起后仍不活 → converged=False, **不重试第二次**;
- --check 纯只读 (绝不拉起);
- 拉起环境 = 系统 PATH (launchd 在本机被 TCC 拒, 见 AGENTS 2026-08-18 实测)。
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import ops_bootstrap as boot  # noqa: E402
import ops_loop_health as health  # noqa: E402


def _stub_daemon(pid_file: Path, *, pid_value: str = "$$") -> Path:
    """写 pid 文件并 sleep 的假 daemon (模拟真实启动行为, pid 落 checker 读的位置)。"""
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    script = pid_file.parent / "stub_daemon.sh"
    script.write_text(
        "#!/bin/bash\n"
        f'printf "%s" {pid_value} > "{pid_file}"\n'
        "sleep 3\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


def _paths(tmp_path: Path) -> health.HealthPaths:
    root = tmp_path / "repo"
    (root / "logs" / "cron").mkdir(parents=True, exist_ok=True)
    return health.HealthPaths(
        calendar=root / "data" / "reports" / "trade_calendar.json",
        pipeline_history=root / "logs" / "cron" / "status_history.jsonl",
        nightly_history=root / "logs" / "cron" / "v3_nightly_history.jsonl",
        research_history=root / "logs" / "cron" / "research_refresh_history.jsonl",
        signal_log_dir=root / "data" / "reports" / "setup_output_log",
        ledger=root / "data" / "paper_trading_v2" / "ledger.sqlite3",
        daemon_pid=root / "logs" / ".daily_daemon.pid",
    )


def _launcher_counter(script: Path, calls: list[tuple[Path, Path]]):
    def _launch(repo_root: Path, target: Path):
        calls.append((repo_root, target))
        return boot.start_daemon(repo_root, target)

    return _launch


def test_alive_scheduler_is_noop(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    paths.daemon_pid.write_text(str(os.getpid()), encoding="utf-8")
    calls: list[tuple[Path, Path]] = []
    result = boot.bootstrap(
        paths,
        repo_root=tmp_path,
        script=_stub_daemon(_paths(tmp_path).daemon_pid),
        launcher=_launcher_counter(_stub_daemon(_paths(tmp_path).daemon_pid), calls),
    )
    assert result["converged"] is True
    assert result["started"] is False
    assert calls == []  # 幂等零副作用


def test_dead_scheduler_is_started_once_and_converges(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    paths.daemon_pid.write_text("999999999", encoding="utf-8")
    script = _stub_daemon(_paths(tmp_path).daemon_pid)
    calls: list[tuple[Path, Path]] = []
    result = boot.bootstrap(
        paths,
        repo_root=tmp_path,
        script=script,
        launcher=_launcher_counter(script, calls),
        waiter=lambda pid_file: boot.wait_for_scheduler(pid_file, timeout=5.0),
    )
    assert len(calls) == 1
    assert result["started"] is True
    assert result["converged"] is True
    assert result["after"]["status"] == "ok"


def test_started_but_not_alive_does_not_retry(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    paths.daemon_pid.write_text("999999999", encoding="utf-8")
    calls: list[tuple[Path, Path]] = []

    def _launch(repo_root: Path, target: Path):
        calls.append((repo_root, target))
        return {"launched": True, "pid": 1234}

    result = boot.bootstrap(
        paths,
        repo_root=tmp_path,
        script=tmp_path / "nope.sh",
        launcher=_launch,
        waiter=lambda pid_file: health.check_scheduler(pid_file),
    )
    assert len(calls) == 1  # 绝不重试第二次
    assert result["started"] is True
    assert result["converged"] is False


def test_missing_daemon_script_is_typed_and_not_launched(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    paths.daemon_pid.write_text("999999999", encoding="utf-8")
    result = boot.bootstrap(paths, repo_root=tmp_path, script=tmp_path / "nope.sh")
    assert result["started"] is False
    assert result["converged"] is False
    assert result["launch"]["error"] == "daemon_script_missing"


def test_check_only_never_starts(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    paths.daemon_pid.write_text("999999999", encoding="utf-8")
    calls: list[tuple[Path, Path]] = []
    result = boot.bootstrap(
        paths,
        check_only=True,
        repo_root=tmp_path,
        script=_stub_daemon(_paths(tmp_path).daemon_pid),
        launcher=_launcher_counter(_stub_daemon(_paths(tmp_path).daemon_pid), calls),
    )
    assert calls == []
    assert result["started"] is False
    assert result["converged"] is False


def test_start_daemon_uses_system_path_and_detached_session(tmp_path: Path) -> None:
    captured: dict = {}

    class _Popen:
        pid = 4242

    def _popen(argv, **kwargs):
        captured["argv"] = argv
        captured.update(kwargs)
        return _Popen()

    script = tmp_path / "d.sh"
    script.write_text("exit 0\n", encoding="utf-8")
    out = boot.start_daemon(tmp_path, script, popen=_popen)
    assert out == {"launched": True, "pid": 4242}
    assert captured["env"]["PATH"] == boot.SYSTEM_PATH
    assert captured["start_new_session"] is True
    assert captured["cwd"] == str(tmp_path)


def test_health_judgement_is_shared_single_implementation() -> None:
    """活性判定必须来自 ops_loop_health (import 身份, 防第二套语义)。"""
    assert boot.check_scheduler is health.check_scheduler


def test_cli_rc_reflects_convergence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = _paths(tmp_path)
    paths.daemon_pid.write_text(str(os.getpid()), encoding="utf-8")
    monkeypatch.setattr(boot, "DEFAULT_PATHS", paths)
    assert boot.main(["--check", "--json"]) == 0

    paths.daemon_pid.write_text("999999999", encoding="utf-8")
    monkeypatch.setattr(boot, "DAEMON_SCRIPT", tmp_path / "nope.sh")
    assert boot.main(["--json"]) == 1
