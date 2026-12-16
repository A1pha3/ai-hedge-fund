"""Context-budget and doc-reference guards for agent-facing text.

Prevents the append-only instruction bloat that made AGENTS.md 1.2 MB and
catches stale path references / broken skill files before an agent wastes a
turn discovering them.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

ROOT_INSTRUCTIONS = {
    "AGENTS.md": 9000,
    "CLAUDE.md": 2500,
    ".github/copilot-instructions.md": 2500,
}

# The ablation removed skills/ and sub-directory AGENTS.md files (never opened
# by any trial agent; see docs/audits/2026-12-16-agent-context-audit/REPORT.md).

DOC_FILES = list(ROOT_INSTRUCTIONS)

PATH_TOKEN = re.compile(r"(?<![\w./-])((?:scripts|src|tests|config|app|skills|docs)/[A-Za-z0-9_./-]+\.(?:py|json|md|sh|tsx|ts|ya?ml|toml))")


def _text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8", errors="replace")


def test_instruction_and_skill_files_exist_within_context_budget() -> None:
    for rel, limit in ROOT_INSTRUCTIONS.items():
        path = ROOT / rel
        assert path.is_file(), f"missing instruction file {rel}"
        size = path.stat().st_size
        assert size <= limit, f"{rel} is {size} bytes (budget {limit}); move enforceable rules to tests"


def test_root_instructions_do_not_regrow_into_a_chronicle() -> None:
    for rel in ROOT_INSTRUCTIONS:
        text = _text(rel)
        assert not re.search(r"\bR\d{2,3}\b", text), f"{rel} contains round-number chronicle entries"
        assert "autodev 第" not in text, f"{rel} contains append-only operation log text"
        long_lines = [i for i, line in enumerate(text.splitlines(), 1) if len(line) > 800]
        assert long_lines == [], f"{rel} has chronicle-length lines: {long_lines}"


def test_documents_only_reference_existing_repo_paths() -> None:
    missing: list[str] = []
    for rel in DOC_FILES:
        path = ROOT / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in PATH_TOKEN.finditer(text):
            token = match.group(1).rstrip(".,;:)")
            if any(marker in token for marker in ("YYYY", "<", "{", "*")):
                continue
            if not (ROOT / token).exists():
                missing.append(f"{rel}: {token}")
    assert missing == [], "stale repo paths in agent docs: " + "; ".join(sorted(set(missing)))


def test_unevaluated_agent_skill_and_nested_instruction_docs_are_not_retained() -> None:
    """The pre-registered never-opened gate removed skills and nested AGENTS.md."""
    assert not (ROOT / "skills").exists()
    for rel in ("src/agents/AGENTS.md", "app/backend/AGENTS.md", "app/frontend/AGENTS.md", "src/backtesting/AGENTS.md"):
        assert not (ROOT / rel).exists(), f"nested instruction file should stay removed: {rel}"


def test_legacy_duplicate_and_stale_instruction_files_are_removed() -> None:
    removed = [
        "skills/ai-hedge-fund-btst/使用说明.md",
        "skills/ai-hedge-fund-btst/references/trigger-examples.md",
        "skills/stock-top8/references/trigger-examples.md",
        ".github/agents/btst-optmizer.agent.md",
        ".github/prompts/plan-institutionalMultiStrategyFramework.prompt.md",
        ".github/prompts/plan-dualTargetSystemDocumentationRefresh.prompt.md",
        ".commandcode/taste/taste.md",
        "src/backtesting/AGENTS.md",
        "planInstitutionalMultiStrategyFramework.prompt.md",
        "plan.md",
    ]
    for rel in removed:
        assert not (ROOT / rel).exists(), f"stale duplicate should stay deleted: {rel}"
