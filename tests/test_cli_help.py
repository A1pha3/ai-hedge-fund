"""CLI 可发现性：主入口 --help 必须列出 A 股 early-dispatch 工作流命令。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from src.cli import dispatcher
from src.cli.dispatcher import COMMAND_REGISTRY
from src.cli.help_catalog import COMMAND_GROUPS, render_command_catalog

ROOT = Path(__file__).resolve().parents[1]


def _catalog_flags() -> set[str]:
    return {
        flag.split()[0]
        for _, entries in COMMAND_GROUPS
        for flag, _ in entries
    }


def test_help_catalog_covers_every_registered_early_command() -> None:
    registered = {flag for flag, _ in COMMAND_REGISTRY}
    assert registered <= _catalog_flags()
    for _, entries in COMMAND_GROUPS:
        for flag, description in entries:
            assert description.strip(), f"{flag} 缺少帮助说明"


def test_help_catalog_has_no_duplicate_flag() -> None:
    flags = [
        flag.split()[0]
        for _, entries in COMMAND_GROUPS
        for flag, _ in entries
    ]
    assert len(flags) == len(set(flags))
    assert "--daily-action" in render_command_catalog()


def test_main_help_lists_ashare_workflow_commands() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "src.main", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    output = completed.stdout
    assert "A 股研究选股工作台" in output
    for command in (
        "--auto",
        "--daily-action",
        "--top-picks",
        "--top-setups",
        "--daily-brief",
        "--decision-flow",
        "--explain",
        "--why-not",
    ):
        assert command in output
    # 原上游 options 必须在同一份帮助中继续可见。
    assert "--strict-quality" in output
    assert "--initial-cash" in output
    assert "Run the hedge fund trading system" not in output
    assert "Redis connection failed" not in completed.stderr


def test_unknown_flag_suggests_closest_early_dispatch_command() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "src.main", "--tickers", "000001", "--daily-acton"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 2
    assert "你是不是想用" in completed.stderr
    assert "--daily-action" in completed.stderr
    assert "--help" in completed.stderr


def test_early_command_help_short_circuits_the_real_handler(capsys) -> None:
    with patch.object(
        dispatcher, "_resolve_daily_action", side_effect=AssertionError("handler ran")
    ) as mocked_handler:
        rc = dispatcher.dispatch(["--daily-action", "--help"])

    assert rc == 0
    mocked_handler.assert_not_called()
    output = capsys.readouterr().out
    assert "A 股研究工作台 — 命令帮助" in output
    assert "--daily-action" in output
    assert "cli-reference.md" in output


def test_early_command_dash_h_help_short_circuits() -> None:
    rc = dispatcher.dispatch(["--daily-action", "-h"])
    assert rc == 0


def test_help_without_early_command_still_returns_none() -> None:
    assert dispatcher.dispatch(["--help"]) is None
    assert dispatcher.dispatch(["--tickers", "000001"]) is None
