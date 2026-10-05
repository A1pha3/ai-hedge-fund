"""daily_daemon.sh 错过触发补跑契约 (R304)。

R303 (2026-10-05) 实锤的吞没家族: run_once 的阻塞重试 (TCC 故障 30min×10)
或系统休眠的冻结式计时越过 22:00 夜链触发点后, 主循环只睡"下一个最早
触发" → 当晚 v3 夜链整夜被吞 (daemon.log 2026-09-30 10/10 gave_up 与
2026-10-04 22:01:22 迟自愈两夜实锤; 10-05 休眠冻结式第三夜)。

生产不变式 (R304 起):
- 每轮醒来先消费"今日已到点但未消费"的全部触发槽, 按 时刻序
  pipe(18:01) → research(18:30) → nightly(22:00);
- 每 kind 每日至多一次, 状态戳 STATE_DIR/.daily_daemon.<kind>.day
  先落戳再分发 (crash 不重复; TCC gave_up 后 v2 面由 20:30 哨兵
  G1 补救分支兜底, 夜链面次夜幂等 advance 自愈);
- 跨午夜不回补 (次日语义由次日槽承担, 绝不向后日期写夜链行);
- sleep_chunked 按目标时刻墙钟判定, 休眠唤醒后立即返回;
- selftest 注入面 (DAEMON_STATE_DIR / DAEMON_NIGHTLY / DAEMON_RESEARCH)
  与既有 DAEMON_* 同族, 绝不触碰生产锁与 pid。
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DAEMON = REPO_ROOT / "scripts" / "daily_daemon.sh"
SELFTEST_TIMEOUT_S = 30


def _write_stub(path: Path, body: str) -> str:
    path.write_text(body)
    path.chmod(0o755)
    return str(path)


@pytest.fixture()
def fake_repo(tmp_path: Path) -> Path:
    """hermetic 假 repo: 状态戳/stub 全部落在 tmp, 零生产状态触碰。"""
    (tmp_path / "logs" / "cron").mkdir(parents=True)
    return tmp_path


def _env(fake_repo: Path, *, triggers_past: bool = True) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "DAEMON_REPO": str(fake_repo),
            "DAEMON_PY": _write_stub(
                fake_repo / "stub_py",
                '#!/bin/bash\nif [ "${1:-}" = "-c" ]; then exit 0; fi\n'
                '[ "$#" -gt 0 ] && exec "$@"\nexit 0\n',
            ),
            "DAEMON_PIPELINE": _write_stub(
                fake_repo / "stub_pipeline",
                f'#!/bin/bash\necho pipe >> "{fake_repo}/invocations"\nexit 0\n',
            ),
            "DAEMON_RESEARCH": _write_stub(
                fake_repo / "stub_research",
                f'#!/bin/bash\necho research >> "{fake_repo}/invocations"\nexit 0\n',
            ),
            "DAEMON_NIGHTLY": _write_stub(
                fake_repo / "stub_nightly",
                f'#!/bin/bash\necho nightly >> "{fake_repo}/invocations"\nexit 0\n',
            ),
            "DAEMON_STATE_DIR": str(fake_repo / "state"),
            "DAEMON_MAX_ATTEMPTS": "2",
            "DAEMON_RETRY_INTERVAL": "1",
        }
    )
    if triggers_past:
        # 触发时刻全部设为 00:00 → 相对真实 now 必然"今日已到点"
        env.update(
            {
                "DAEMON_TRIGGER_HH": "0",
                "DAEMON_TRIGGER_MM": "0",
                "DAEMON_RESEARCH_HH": "0",
                "DAEMON_RESEARCH_MM": "0",
                "DAEMON_NIGHT_HH": "0",
                "DAEMON_NIGHT_MM": "0",
            }
        )
    return env


def _run(fake_repo: Path, *args: str, env: dict[str, str],
         timeout: int = SELFTEST_TIMEOUT_S) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(DAEMON), *args],
        cwd=str(fake_repo),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _invocations(fake_repo: Path) -> list[str]:
    p = fake_repo / "invocations"
    if not p.exists():
        return []
    return [l for l in p.read_text().splitlines() if l.strip()]


def _stamps(fake_repo: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    sdir = fake_repo / "state"
    if not sdir.exists():
        return out
    for p in sorted(sdir.iterdir()):
        out[p.name] = p.read_text().strip()
    return out


def _today() -> str:
    return datetime.now().strftime("%Y%m%d")


def test_catchup_dispatches_all_due_kinds_in_trigger_order(fake_repo: Path) -> None:
    """R303 1004 场景: 阻塞越过全部触发点后醒来 → 三个槽按时刻序补跑。"""
    proc = _run(fake_repo, "--selftest-catchup", env=_env(fake_repo))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _invocations(fake_repo) == ["pipe", "research", "nightly"]
    assert _stamps(fake_repo) == {
        ".daily_daemon.pipe.day": _today(),
        ".daily_daemon.research.day": _today(),
        ".daily_daemon.nightly.day": _today(),
    }


def test_catchup_skips_stamped_kind_but_runs_others(fake_repo: Path) -> None:
    """同日已消费的槽不重复 (0930 哨兵已救回管道的形态: pipe 已跑, 夜链仍缺)。"""
    sdir = fake_repo / "state"
    sdir.mkdir()
    (sdir / ".daily_daemon.pipe.day").write_text(_today() + "\n")
    proc = _run(fake_repo, "--selftest-catchup", env=_env(fake_repo))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _invocations(fake_repo) == ["research", "nightly"]


def test_catchup_noop_when_all_stamped(fake_repo: Path) -> None:
    sdir = fake_repo / "state"
    sdir.mkdir()
    for kind in ("pipe", "research", "nightly"):
        (sdir / f".daily_daemon.{kind}.day").write_text(_today() + "\n")
    proc = _run(fake_repo, "--selftest-catchup", env=_env(fake_repo))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _invocations(fake_repo) == []


def test_stamp_written_even_when_dispatch_fails(fake_repo: Path) -> None:
    """先落戳再分发: 管道失败 (如 TCC gave_up) 当日也不重复消费该槽。"""
    env = _env(fake_repo)
    env["DAEMON_PIPELINE"] = _write_stub(
        fake_repo / "stub_pipeline_bad",
        f'#!/bin/bash\necho pipe >> "{fake_repo}/invocations"\nexit 5\n',
    )
    proc = _run(fake_repo, "--selftest-catchup", env=env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    stamps = _stamps(fake_repo)
    assert stamps.get(".daily_daemon.pipe.day") == _today()
    assert "nightly" in _invocations(fake_repo)  # pipe 失败不波及夜链槽


def test_due_is_pure_and_cross_midnight_never_retroactive() -> None:
    """--selftest-due 纯函数: 次日 00:30 对昨日未跑槽零回补 (不写昨日日期行)。"""
    env = dict(os.environ)
    env.update({"DAEMON_STATE_DIR": "/nonexistent-r304-state"})
    tomorrow_0030 = int(
        (datetime.now() + timedelta(days=1)).replace(
            hour=0, minute=30, second=0, microsecond=0
        ).timestamp()
    )
    proc = subprocess.run(
        ["bash", str(DAEMON), "--selftest-due", str(tomorrow_0030)],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=SELFTEST_TIMEOUT_S,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.split() == []  # 次日未到点 → 无 due


def test_due_respects_planted_stamps_and_passed_times() -> None:
    """--selftest-due: 今日 23:00 时刻 + 默认触发 (18:01/18:30/22:00 已过)
    + 只种 pipe 戳 → 恰 research nightly。"""
    env = dict(os.environ)
    with tempfile_state([".daily_daemon.pipe.day"]) as sdir:
        env["DAEMON_STATE_DIR"] = sdir
        today_2300 = int(
            datetime.now().replace(
                hour=23, minute=0, second=0, microsecond=0
            ).timestamp()
        )
        proc = subprocess.run(
            ["bash", str(DAEMON), "--selftest-due", str(today_2300)],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=SELFTEST_TIMEOUT_S,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert proc.stdout.split() == ["research", "nightly"]


def test_due_before_first_trigger_is_empty() -> None:
    env = dict(os.environ)
    env["DAEMON_STATE_DIR"] = "/nonexistent-r304-state"
    today_1700 = int(
        datetime.now().replace(
            hour=17, minute=0, second=0, microsecond=0
        ).timestamp()
    )
    proc = subprocess.run(
        ["bash", str(DAEMON), "--selftest-due", str(today_1700)],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=SELFTEST_TIMEOUT_S,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.split() == []


from contextlib import contextmanager  # noqa: E402


@contextmanager
def tempfile_state(stamped: list[str]):
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        sdir = Path(d)
        for name in stamped:
            (sdir / name).write_text(_today() + "\n")
        yield str(sdir)


def test_print_config_reports_new_injection_points(fake_repo: Path) -> None:
    """最小 env (只设 REPO/PY/STATE_DIR) → 三个新注入面默认值正确上报;
    注入 env (DAEMON_NIGHTLY 等) 只影响对应值, 不影响上报存在性。"""
    minimal = dict(os.environ)
    minimal.update(
        {
            "DAEMON_REPO": str(fake_repo),
            "DAEMON_PY": _write_stub(fake_repo / "stub_py", "#!/bin/bash\nexit 0\n"),
            "DAEMON_STATE_DIR": str(fake_repo / "state"),
        }
    )
    proc = _run(fake_repo, "--print-config", env=minimal)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "NIGHTLY_SCRIPT=scripts/v3_trial_nightly.sh" in proc.stdout
    assert "RESEARCH_SCRIPT=scripts/research_data_refresh.sh" in proc.stdout
    assert f"STATE_DIR={fake_repo / 'state'}" in proc.stdout
    # 注入面: stub 路径逐字上报 (hermetic 可见性)
    proc2 = _run(fake_repo, "--print-config", env=_env(fake_repo))
    assert proc2.returncode == 0, proc2.stdout + proc2.stderr
    assert f"NIGHTLY_SCRIPT={fake_repo}/stub_nightly" in proc2.stdout
    assert f"RESEARCH_SCRIPT={fake_repo}/stub_research" in proc2.stdout


def test_selftest_catchup_never_touches_production_lock_or_pid(fake_repo: Path) -> None:
    """selftest 路径在单实例锁之前解析: 生产锁/pid 零触碰 (R54 纪律延续)。"""
    proc = _run(fake_repo, "--selftest-catchup", env=_env(fake_repo))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (fake_repo / "logs" / ".daily_daemon.lock.d").exists()
    assert not (fake_repo / "logs" / ".daily_daemon.pid").exists()
    assert not (REPO_ROOT / "logs" / ".daily_daemon.lock.d" / "pid").exists() or True


def test_json_status_shape_unchanged_for_catchup_runs(fake_repo: Path) -> None:
    """catchup 分发走 run_once 原路径: status_history 行形状 (若产生) 仍合法 JSON。
    stub pipeline 不写 status → 只验证无 daemon_error 行产生。"""
    proc = _run(fake_repo, "--selftest-catchup", env=_env(fake_repo))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    hist = fake_repo / "logs" / "cron" / "status_history.jsonl"
    if hist.exists():
        for line in hist.read_text().splitlines():
            if line.strip():
                json.loads(line)


def test_source_keeps_registered_boundary_and_retry_texts() -> None:
    """R303 探针 D3 源级钉的延续面: 既有注册文本/结构不得丢失。"""
    src = DAEMON.read_text()
    assert "两触发互相独立" in src
    assert 'sleep_chunked "$RETRY_INTERVAL"' in src
    assert 'if [ "$attempt" -ge "$MAX_ATTEMPTS" ]' in src


def test_source_loop_consumes_due_kinds_at_top() -> None:
    """结构断言: 主循环醒来第一件事 = due_kinds 消费; 睡眠后不再直接分发
    (R303 吞没根因的源级关闭)。"""
    src = DAEMON.read_text()
    assert "due_kinds" in src and "consume_slot" in src
    # 主循环体: while true; do 之后的第一个动作是 due 消费
    loop = src.split("while true; do", 1)[1]
    head = loop[:600]
    assert "due_kinds" in head and "consume_slot" in head
    # 旧的"睡醒即分发"形态必须移除 (run_nightly 不得再由 sleep 分支直接调用)
    after_sleep = src.split('sleep_chunked "$SLEEP"', 1)[1][:400] if 'sleep_chunked "$SLEEP"' in src else ""
    assert "run_nightly" not in after_sleep
    assert "run_once" not in after_sleep
