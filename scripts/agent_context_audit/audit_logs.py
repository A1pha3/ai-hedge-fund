#!/usr/bin/env python3
"""Audit actual tool usage from Claude session transcripts (not just prompt presence)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT / "docs" / "audits" / "2026-12-16-agent-context-audit"
WT_ROOT = "/private/tmp/agent_audit_exp/runs"


def transcript_dir(task: str, cond: str, rep: int) -> Path:
    wt = f"{WT_ROOT}/{task}_{cond}_r{rep}"
    encoded = wt.replace("/", "-").replace("_", "-")
    return Path(os.path.expanduser("~/.claude/projects")) / encoded


def load_tool_calls(task: str, cond: str, rep: int) -> dict:
    tdir = transcript_dir(task, cond, rep)
    tool_calls = []
    usage_totals = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    sessions = []
    if tdir.is_dir():
        for path in sorted(tdir.glob("*.jsonl")):
            sessions.append(str(path))
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    event = json.loads(line)
                except Exception:
                    continue
                msg = event.get("message") or {}
                if isinstance(msg, dict):
                    for block in msg.get("content", []) or []:
                        if isinstance(block, dict) and block.get("type") == "tool_use":
                            tool_calls.append({"name": block.get("name"), "input": block.get("input") or {}})
                        if isinstance(block, dict) and block.get("type") == "tool_result":
                            pass
                    u = msg.get("usage")
                    if isinstance(u, dict):
                        for k in usage_totals:
                            v = u.get(k)
                            if isinstance(v, (int, float)):
                                usage_totals[k] += int(v)
    wt_rel_prefix = f"{WT_ROOT}/{task}_{cond}_r{rep}/"
    read_paths = []
    edit_paths = []
    bash_commands = []
    other_paths = []
    for tc in tool_calls:
        name = tc["name"] or ""
        inp = tc["input"]
        if not isinstance(inp, dict):
            continue
        if name == "Bash":
            bash_commands.append(str(inp.get("command", "")))
        for key in ("file_path", "path"):
            val = inp.get(key)
            if not val or not isinstance(val, str):
                continue
            rel = val
            if rel.startswith(wt_rel_prefix):
                rel = rel[len(wt_rel_prefix):]
            elif rel.startswith(WT_ROOT):
                continue
            if name == "Read":
                read_paths.append(rel)
            elif name in {"Edit", "Write", "MultiEdit", "NotebookEdit"}:
                edit_paths.append(rel)
            elif name in {"Glob", "Grep", "LS"}:
                other_paths.append(f"{name}:{rel}")
    return {
        "task": task,
        "condition": cond,
        "rep": rep,
        "sessions": sessions,
        "tool_calls": tool_calls,
        "read_paths": read_paths,
        "edit_paths": edit_paths,
        "bash_commands": bash_commands,
        "other_paths": other_paths,
        "usage_totals": usage_totals,
    }


def classify_instruction_files(record: dict) -> dict:
    cond = record["condition"]
    task = record["task"]
    system_prompt_files = []
    if cond == "A":
        # Exact files embedded in /tmp/agent_audit_exp/prompts/prompt_A.txt (19).
        system_prompt_files = [
            "AGENTS.md",
            "CLAUDE.md",
            ".github/copilot-instructions.md",
            ".github/agents/btst-optmizer.agent.md",
            ".github/prompts/plan-institutionalMultiStrategyFramework.prompt.md",
            ".github/prompts/plan-dualTargetSystemDocumentationRefresh.prompt.md",
            "src/agents/AGENTS.md",
            "src/backtesting/AGENTS.md",
            "app/frontend/AGENTS.md",
            "app/backend/AGENTS.md",
            "skills/ai-hedge-fund-btst/SKILL.md",
            "skills/ai-hedge-fund-btst/references/artifact-reading.md",
            "skills/ai-hedge-fund-btst/references/final-doc-spec.md",
            "skills/ai-hedge-fund-btst/references/final-response-template.md",
            "skills/ai-hedge-fund-btst/references/trigger-examples.md",
            "skills/stock-top8/SKILL.md",
            "skills/stock-top8/references/artifact-reading.md",
            "skills/stock-top8/references/final-doc-spec.md",
            "skills/stock-top8/references/trigger-examples.md",
        ]
    elif cond == "B":
        system_prompt_files = [
            "AGENTS.md",
            "docs/superpowers/specs/2026-07-09-auto-feature-store-zero-network-io-design.md"
            if task == "T1"
            else "docs/superpowers/specs/2026-06-07-p0-1-batch-data-fetcher-design.md",
        ]
    else:
        system_prompt_files = ["AGENTS.md"]
    # transcript opened: Read calls + Bash commands mentioning the path/name
    opens = list(record["read_paths"]) + list(record["edit_paths"])
    bash_text = "\n".join(record["bash_commands"])
    actually_opened = []
    prompt_only = []
    for rel in system_prompt_files:
        if rel in opens or rel in bash_text or os.path.basename(rel) in bash_text:
            actually_opened.append(rel)
        else:
            prompt_only.append(rel)
    # document opens outside instructions
    docs_opened = sorted(
        {
            p
            for p in record["read_paths"] + record["edit_paths"]
            if p.startswith("docs/") or p.endswith(".md")
        }
    )
    skill_opened = [p for p in docs_opened if p.startswith("skills/")] + [
        p for p in record["read_paths"] if p.startswith("skills/")
    ]
    return {
        "system_prompt_files": system_prompt_files,
        "actually_opened_instruction_files": sorted(set(actually_opened)),
        "system_prompt_only_files": sorted(set(prompt_only)),
        "docs_or_md_read": docs_opened,
        "skills_opened": sorted(set(skill_opened)),
        "opened_all": sorted(set(record["read_paths"])),
    }


def main() -> None:
    out = {}
    all_skill_opens = []
    for task in ("T1", "T2"):
        for cond in ("A", "B", "C"):
            for rep in (1, 2, 3):
                key = f"{task}_{cond}_r{rep}"
                rec = load_tool_calls(task, cond, rep)
                rec["classification"] = classify_instruction_files(rec)
                out[key] = rec
                all_skill_opens.extend(rec["classification"]["skills_opened"])
    (AUDIT / "log_audit.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        key: {
            "reads": sorted(set(v["read_paths"])),
            "edits": sorted(set(v["edit_paths"])),
            "instr_open": v["classification"]["actually_opened_instruction_files"],
            "prompt_only_count": len(v["classification"]["system_prompt_only_files"]),
            "docs_read": v["classification"]["docs_or_md_read"],
            "skills_opened": v["classification"]["skills_opened"],
            "bash_count": len(v["bash_commands"]),
            "usage": v["usage_totals"],
        }
        for key, v in out.items()
    }
    (AUDIT / "log_audit_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: {"instr_open": v["instr_open"], "docs_read": v["docs_read"], "skills": v["skills_opened"], "usage": v["usage"]} for k, v in summary.items()}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
