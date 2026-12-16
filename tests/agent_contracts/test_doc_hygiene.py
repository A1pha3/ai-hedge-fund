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

SUB_INSTRUCTIONS = {
    "src/agents/AGENTS.md": 2000,
    "app/backend/AGENTS.md": 2000,
    "app/frontend/AGENTS.md": 2200,
}

SKILL_BUDGETS = {
    "skills/ai-hedge-fund-btst/SKILL.md": 7000,
    "skills/stock-top8/SKILL.md": 7000,
}

DOC_FILES = (
    list(ROOT_INSTRUCTIONS)
    + list(SUB_INSTRUCTIONS)
    + [p.relative_to(ROOT).as_posix() for p in sorted((ROOT / "skills").glob("*/SKILL.md"))]
    + [p.relative_to(ROOT).as_posix() for p in sorted((ROOT / "skills").glob("*/references/*.md"))]
)

PATH_TOKEN = re.compile(r"(?<![\w./-])((?:scripts|src|tests|config|app|skills|docs)/[A-Za-z0-9_./-]+\.(?:py|json|md|sh|tsx|ts|ya?ml|toml))")


def _text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8", errors="replace")


def test_instruction_and_skill_files_exist_within_context_budget() -> None:
    for rel, limit in {**ROOT_INSTRUCTIONS, **SUB_INSTRUCTIONS, **SKILL_BUDGETS}.items():
        path = ROOT / rel
        assert path.is_file(), f"missing instruction file {rel}"
        size = path.stat().st_size
        assert size <= limit, f"{rel} is {size} bytes (budget {limit}); move enforceable rules to tests"
    for path in sorted((ROOT / "skills").glob("*/references/*.md")):
        rel = path.relative_to(ROOT).as_posix()
        assert path.stat().st_size <= 8000, f"{rel} too large for on-demand reference ({path.stat().st_size} B)"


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


def test_skill_frontmatter_matches_directory_and_local_links_resolve() -> None:
    skills = sorted((ROOT / "skills").glob("*/SKILL.md"))
    assert skills, "no skills found"
    for skill_file in skills:
        text = skill_file.read_text(encoding="utf-8")
        assert text.startswith("---\n"), f"{skill_file} missing YAML frontmatter"
        fm = text.split("---", 2)[1]
        name_match = re.search(r"^name:\s*(.+)$", fm, re.M)
        assert name_match, f"{skill_file} missing name"
        assert name_match.group(1).strip() == skill_file.parent.name
        assert re.search(r"^description:\s*\S", fm, re.M), f"{skill_file} missing description"
        for link in re.findall(r"\]\(([^)#]+)\)", text):
            if link.startswith(("http://", "https://")):
                continue
            target = (skill_file.parent / link).resolve()
            assert target.exists(), f"{skill_file} broken link: {link}"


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
    ]
    for rel in removed:
        assert not (ROOT / rel).exists(), f"stale duplicate should stay deleted: {rel}"
