"""daily_daemon 启动自检契约 (R312)。

R311 根因: daemon 被 brokered 宿主回收后无人知晓, 23 个交易会话零产出。
R311 交付了只读哨兵 `scripts/ops_loop_health.py`, 但**没有任何东西会去跑它**;
R312 把「重启」——唯一必然发生的醒来点——变成披露点: 启动横幅后自检一次,
缺口逐项打印, 且自检**绝不阻断 daemon** (运行可用性优先)。

生产不变式 (R312 起):
- 启动横幅后恰一次 `ops_loop_health --as-of 今日`;
- rc=0 → 单行 PASS, 不打印明细 (健康日零噪声);
- rc≠0 → ⚠ 行含项数 + 哨兵输出逐行缩进打印;
- 哨兵缺席 → 跳过行, daemon 继续;
- 自检 rc 绝不成为 daemon 退出码; `--selftest-startup` 在单实例锁之前解析
  (不触碰 logs/.daily_daemon.pid 与锁目录)。

变异探针 3 枚: M2 (健康日打印明细) TEETH; M1 (`return "$rc"`) 与 M3
(哨兵缺席 `return 1`) 为**等价变异** —— 调用方 (`--selftest-startup` 与启动
横幅后的调用) 都不消费返回值, `set -u` 无 `set -e`, 行为逐字节不变。保留
`return 0` 作意图声明 (防未来调用方写 `report_loop_health || exit`, 如实入册)。
"""

from __future__ import annotations

import os
import subprocess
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
    (tmp_path / "logs" / "cron").mkdir(parents=True)
    return tmp_path


def _stub_py(repo: Path) -> str:
    """解释器 stub: `-c` 探活恒 0; 其余透传执行。"""
    return _write_stub(
        repo / "stub_py",
        '#!/bin/bash\nif [ "${1:-}" = "-c" ]; then exit 0; fi\n[ "$#" -gt 0 ] && exec "$@"\nexit 0\n',
    )


def _health_stub(repo: Path, *, rc: int, body: str) -> str:
    return _write_stub(repo / "stub_health.sh", f'#!/bin/bash\ncat <<\'EOF\'\n{body}\nEOF\nexit {rc}\n')


def _run_startup(repo: Path, env_extra: dict[str, str]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.update(
        {
            "DAEMON_REPO": str(repo),
            "DAEMON_PY": _stub_py(repo),
            "DAEMON_STATE_DIR": str(repo / "state"),
            "DAEMON_STATUS_HISTORY": str(repo / "logs" / "cron" / "status_history.jsonl"),
        }
    )
    env.update(env_extra)
    return subprocess.run(
        ["bash", str(DAEMON), "--selftest-startup"],
        capture_output=True,
        text=True,
        env=env,
        timeout=SELFTEST_TIMEOUT_S,
    )


def test_healthy_health_check_prints_single_pass_line(fake_repo: Path) -> None:
    stub = _health_stub(fake_repo, rc=0, body="生产循环健康: 0 项异常 (rc=0)")
    proc = _run_startup(fake_repo, {"DAEMON_LOOP_HEALTH": stub})
    assert proc.returncode == 0, proc.stderr
    assert "启动自检 PASS" in proc.stdout
    assert "0 项异常" not in proc.stdout  # 健康日不打印明细


def test_unhealthy_health_check_echoes_each_check(fake_repo: Path) -> None:
    body = "生产循环健康: 5 项异常 (rc=5)\n  [警报] scheduler  daemon pid 92256 无活动进程"
    stub = _health_stub(fake_repo, rc=5, body=body)
    proc = _run_startup(fake_repo, {"DAEMON_LOOP_HEALTH": stub})
    assert proc.returncode == 0, proc.stderr  # 自检 rc 绝不传播
    assert "⚠ 循环健康: 启动自检发现 5 项异常" in proc.stdout
    assert "[警报] scheduler" in proc.stdout
    assert "    生产循环健康" in proc.stdout  # 明细缩进


def test_missing_sentinel_is_skipped_not_fatal(fake_repo: Path) -> None:
    proc = _run_startup(fake_repo, {"DAEMON_LOOP_HEALTH": str(fake_repo / "nope.py")})
    assert proc.returncode == 0, proc.stderr
    assert "哨兵缺席" in proc.stdout


def test_production_defaults_point_at_repo_sentinel(fake_repo: Path) -> None:
    """未注入 env 时默认 scripts/ops_loop_health.py + $PY (源级钉, 防默认漂移)。"""
    source = DAEMON.read_text(encoding="utf-8")
    assert 'LOOP_HEALTH="${DAEMON_LOOP_HEALTH:-scripts/ops_loop_health.py}"' in source
    assert 'LOOP_HEALTH_PY="${DAEMON_LOOP_HEALTH_PY:-$PY}"' in source


def test_startup_selftest_does_not_touch_production_lock(fake_repo: Path) -> None:
    stub = _health_stub(fake_repo, rc=0, body="ok")
    _run_startup(fake_repo, {"DAEMON_LOOP_HEALTH": stub})
    assert not (fake_repo / "logs" / ".daily_daemon.pid").exists()
    assert not (fake_repo / "logs" / ".daily_daemon.lock.d").exists()
