#!/usr/bin/env python3
"""Inventory agent-facing unstructured text and classify every AGENTS.md block.

Outputs (under --out):
  inventory.json      machine-readable per-file and per-statement record
  statements.csv      one row per AGENTS.md block / non-AGENTS file statement group
  inventory.md        human-readable tables grouping by tier and section
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

TIER1_EXPLICIT = [
    "AGENTS.md",
    "CLAUDE.md",
    ".github/copilot-instructions.md",
    ".github/agents/btst-optmizer.agent.md",
    ".github/prompts/plan-institutionalMultiStrategyFramework.prompt.md",
    ".github/prompts/plan-dualTargetSystemDocumentationRefresh.prompt.md",
    ".commandcode/taste/taste.md",
    "src/agents/AGENTS.md",
    "src/backtesting/AGENTS.md",
    "app/frontend/AGENTS.md",
    "app/backend/AGENTS.md",
    "skills/ai-hedge-fund-btst/SKILL.md",
    "skills/ai-hedge-fund-btst/使用说明.md",
    "skills/ai-hedge-fund-btst/references/artifact-reading.md",
    "skills/ai-hedge-fund-btst/references/final-doc-spec.md",
    "skills/ai-hedge-fund-btst/references/final-response-template.md",
    "skills/ai-hedge-fund-btst/references/trigger-examples.md",
    "skills/stock-top8/SKILL.md",
    "skills/stock-top8/references/artifact-reading.md",
    "skills/stock-top8/references/final-doc-spec.md",
    "skills/stock-top8/references/trigger-examples.md",
    "planInstitutionalMultiStrategyFramework.prompt.md",
    "plan.md",
]

TIER2_GLOBS = [
    "docs/superpowers/specs/*.md",
    "docs/superpowers/plans/*.md",
    "docs/superpowers/migrations/*.md",
    "docs/runbooks/*.md",
    "docs/decisions/*.md",
    "docs/plans/*.md",
    "docs/bugs/*.md",
    "docs/winrate_payoff_optimization_charter.md",
    "docs/feature-flags.md",
    "docs/data_quality_improvement_plan.md",
]

TIER3_GLOBS = [
    "docs/old-zh-cn/**/*.md",
    "docs/prompt/**/*.md",
    "docs/cn/**/*.md",
    "docs/paper/**/*.md",
]

TIER1_META = {
    "AGENTS.md": ("root_instruction", "auto_injected", "trim_and_enforce"),
    "CLAUDE.md": ("root_instruction", "auto_loaded_by_claude_code", "dedupe_into_agents_md"),
    ".github/copilot-instructions.md": ("root_instruction", "auto_loaded_by_copilot", "dedupe_into_agents_md"),
    ".github/agents/btst-optmizer.agent.md": ("persona_prompt", "on_demand", "delete"),
    ".github/prompts/plan-institutionalMultiStrategyFramework.prompt.md": ("historical_prompt", "not_loaded", "delete"),
    ".github/prompts/plan-dualTargetSystemDocumentationRefresh.prompt.md": ("historical_prompt", "not_loaded", "delete"),
    ".commandcode/taste/taste.md": ("user_preference", "auto_loaded_by_commandcode", "merge_one_line_then_delete"),
    "src/agents/AGENTS.md": ("sub_instruction", "on_demand", "shrink_to_pointer"),
    "src/backtesting/AGENTS.md": ("sub_instruction", "on_demand", "delete_or_pointer"),
    "app/frontend/AGENTS.md": ("sub_instruction", "on_demand", "shrink_to_pointer"),
    "app/backend/AGENTS.md": ("sub_instruction", "on_demand", "shrink_to_pointer"),
    "skills/ai-hedge-fund-btst/SKILL.md": ("skill", "on_trigger", "ablate_then_trim"),
    "skills/ai-hedge-fund-btst/使用说明.md": ("skill_duplicate", "not_loaded", "delete"),
    "skills/ai-hedge-fund-btst/references/artifact-reading.md": ("skill_reference", "on_trigger", "ablate_then_trim"),
    "skills/ai-hedge-fund-btst/references/final-doc-spec.md": ("skill_reference", "on_trigger", "ablate_then_trim"),
    "skills/ai-hedge-fund-btst/references/final-response-template.md": ("skill_reference", "on_trigger", "ablate_then_trim"),
    "skills/ai-hedge-fund-btst/references/trigger-examples.md": ("skill_reference", "on_trigger", "delete"),
    "skills/stock-top8/SKILL.md": ("skill", "on_trigger", "ablate_then_trim"),
    "skills/stock-top8/references/artifact-reading.md": ("skill_reference", "on_trigger", "ablate_then_trim"),
    "skills/stock-top8/references/final-doc-spec.md": ("skill_reference", "on_trigger", "ablate_then_trim"),
    "skills/stock-top8/references/trigger-examples.md": ("skill_reference", "on_trigger", "delete"),
    "planInstitutionalMultiStrategyFramework.prompt.md": ("historical_prompt", "not_loaded", "delete"),
    "plan.md": ("historical_plan", "not_loaded", "delete"),
}


def classify_statement(text: str, section: str) -> tuple[str, str, str]:
    """Return (category, disposition, reason)."""
    t = text.strip()
    low = t.lower()
    chronicle_signals = [
        r"\bR\d{2,3}\b",
        r"autodev\s*第",
        r"commit\s*`",
        r"套件\s*\d+\s*绿",
        r"入册",
        r"收口",
        r"实测表现",
        r"^\*\*.*2026-\d\d-\d\d",
        r"Plan 0[2-7]（",
        r"前向 Trial",
        r"租户|批次|唤醒",
    ]
    if any(re.search(p, t, re.M) for p in chronicle_signals):
        return (
            "duplicate_code_or_type",
            "delete",
            "append-only round/operations chronicle; superseded history already in git log/reports",
        )
    enforce_patterns = [
        (r"420|行宽|line.?length", "tests/agent_contracts: formatter/linter config consistency"),
        (r"cross-agent|不.*import.*agent|agents must not import|No cross-agent", "tests/agent_contracts: AST cross-agent import guard"),
        (r"call_llm|provider SDK|direct provider", "tests/agent_contracts: provider import/call_llm guard"),
        (r"allow_origins|CORS|AUTH_DISABLED|public route|routes/__init__|JWT", "tests/agent_contracts: CORS + route auth allowlist guard"),
        (r"tmp_path|测试隔离|不得写.*data/|禁止写工作区", "tests/agent_contracts/doc-hygiene: test isolation rules"),
        (r"GrowthKernelPort|零.*reference|zero static|import boundary|契约.*测试", "existing tests/offensive/v3/contracts AST guards"),
        (r"poetry\.lock|uv\.lock|锁文件", "tests/agent_contracts: lockfile presence guard"),
        (r"signal.*confidence.*reasoning|ANALYST_CONFIG|注册", "existing runtime/registry contracts; doc reference test"),
        (r"`src/|`scripts/|`tests/|`config/", "doc reference existence test + code is source of truth"),
        (r"pct_change|复权|T\+1|T\+10|涨停", "tests in tests/screening + tests/offensive enforce data/execution contracts"),
    ]
    for pat, target in enforce_patterns:
        if re.search(pat, t, re.I):
            return ("mechanically_enforceable", "move_to_test_then_delete", target)
    # pure structural/code/status duplication
    if re.search(r"文件|目录|入口|命令|状态|数量|实测|当前|位置|深度|≈|n=\d|%", t):
        return ("duplicate_code_or_type", "delete", "restates repository code/layout/runtime measurements")
    return (
        "irreducible_judgment",
        "keep_concise",
        "workflow/evidence/authorization judgment not derivable from code or mechanical checks",
    )


def build(ref: str | None = None) -> dict:
    files = []
    seen = set()

    def exists(rel: str) -> bool:
        if ref is None:
            return (ROOT / rel).is_file()
        r = subprocess.run(
            ["git", "-C", str(ROOT), "cat-file", "-e", f"{ref}:{rel}"],
            capture_output=True,
        )
        return r.returncode == 0

    def read_bytes(rel: str) -> bytes:
        if ref is None:
            return (ROOT / rel).read_bytes()
        r = subprocess.run(
            ["git", "-C", str(ROOT), "show", f"{ref}:{rel}"],
            capture_output=True,
            check=True,
        )
        return r.stdout

    def tracked_glob(pattern: str) -> list[str]:
        if ref is None:
            return [str(x.relative_to(ROOT)) for x in sorted(ROOT.glob(pattern)) if x.is_file()]
        r = subprocess.run(
            ["git", "-C", str(ROOT), "ls-tree", "-r", "--name-only", ref],
            capture_output=True,
            text=True,
            check=True,
        )
        import fnmatch

        return sorted(rel for rel in r.stdout.splitlines() if fnmatch.fnmatch(rel, pattern))

    def add_file(rel: str, tier: str, role: str, load_mode: str, disposition: str, note: str = ""):
        if rel in seen:
            return
        if not exists(rel):
            return
        seen.add(rel)
        data = read_bytes(rel)
        text = data.decode("utf-8", errors="replace")
        files.append(
            {
                "path": rel,
                "bytes": len(data),
                "lines": text.count("\n") + (0 if text.endswith("\n") or not text else 1),
                "tier": tier,
                "role": role,
                "load_mode": load_mode,
                "disposition": disposition,
                "note": note,
            }
        )

    for rel in TIER1_EXPLICIT:
        role, load_mode, disp = TIER1_META.get(rel, ("instruction", "on_demand", "trim"))
        add_file(rel, "tier1_instruction_or_skill", role, load_mode, disp)

    for pattern in TIER2_GLOBS:
        for rel in tracked_glob(pattern):
            role = "authority_spec" if "/specs/" in rel or rel.endswith("charter.md") else (
                "runbook" if "/runbooks/" in rel else (
                    "decision_or_plan" if any(x in rel for x in ("/plans/", "/decisions/", "/migrations/", "docs/bugs/"))
                    else "architecture_doc"
                )
            )
            disp = "keep_authority_not_in_context" if ("2026-07-19-evidence-gated-growth-kernel-design" in rel or "/runbooks/" in rel or "/decisions/" in rel) else "historical_record_prune_candidate"
            add_file(rel, "tier2_referenced_docs", role, "not_auto_loaded", disp)

    for pattern in TIER3_GLOBS:
        for rel in tracked_glob(pattern):
            tier = "tier3_archive_or_human_docs"
            role = "legacy_archive" if "/old-zh-cn/" in rel else ("research_prompt" if "/prompt/" in rel else "human_doc")
            add_file(rel, tier, role, "not_loaded", "archive_or_delete_candidate")

    # AGENTS.md block-level statements
    statements = []
    agents_text = read_bytes("AGENTS.md").decode("utf-8")
    lines = agents_text.splitlines()
    # locate section for each line
    section_of_line = {}
    current = "(preamble)"
    for idx, line in enumerate(lines, 1):
        if line.startswith("## "):
            current = line[3:].strip()
        section_of_line[idx] = current

    # split blocks while tracking start line
    pos = 0
    for block in re.split(r"(\n\s*\n)", agents_text):
        if not block.strip():
            pos += len(block)
            continue
        start_line = agents_text[:pos].count("\n") + 1
        end_line = start_line + block.count("\n")
        pos += len(block)
        section = section_of_line.get(start_line, "(preamble)")
        cat, disp, reason = classify_statement(block, section)
        statements.append(
            {
                "file": "AGENTS.md",
                "statement_id": f"AGENTS:{start_line}-{end_line}",
                "start_line": start_line,
                "end_line": end_line,
                "bytes": len(block.encode("utf-8")),
                "section": section,
                "category": cat,
                "disposition": disp,
                "reason": reason,
                "excerpt": block.strip().replace("\n", " ")[:160],
            }
        )
    # non-AGENTS statement grouping: heading-level blocks for skills/subdocs, whole-file for tier2/3
    for f in files:
        if f["path"] == "AGENTS.md":
            continue
        text = read_bytes(f["path"]).decode("utf-8", errors="replace")
        if f["tier"] == "tier1_instruction_or_skill" and f["path"].endswith(".md"):
            chunks = re.split(r"(?m)^(?=#{1,3} )", text)
            for i, chunk in enumerate(c for c in chunks if c.strip()):
                head = chunk.strip().splitlines()[0][:100]
                cat, disp, reason = classify_statement(chunk, head)
                if f["disposition"] == "delete":
                    cat, disp, reason = ("duplicate_code_or_type", "delete", "duplicate/stale trigger or persona text")
                statements.append(
                    {
                        "file": f["path"],
                        "statement_id": f"{f['path']}#h{i}",
                        "start_line": 0,
                        "end_line": 0,
                        "bytes": len(chunk.encode("utf-8")),
                        "section": head,
                        "category": cat,
                        "disposition": disp,
                        "reason": reason,
                        "excerpt": chunk.strip().replace("\n", " ")[:160],
                    }
                )
        else:
            if f["tier"] == "tier2_referenced_docs":
                keep_role = f["role"] in ("authority_spec", "runbook") or f["path"] in (
                    "docs/decisions/decision_log_v1.md",
                    "docs/winrate_payoff_optimization_charter.md",
                )
                cat = "irreducible_judgment" if keep_role else "duplicate_code_or_type"
                disp = f["disposition"]
                reason = (
                    "authoritative design/ops reference; not auto-loaded; pointer only"
                    if keep_role
                    else "historical design/plan record superseded by canonical spec/code/git history; not auto-loaded"
                )
            else:
                cat = "duplicate_code_or_type"
                disp = "archive_or_delete_candidate"
                reason = "archived/superseded human or research doc; not loaded into agent context"
            statements.append(
                {
                    "file": f["path"],
                    "statement_id": f["path"] + ":whole",
                    "start_line": 1,
                    "end_line": f["lines"],
                    "bytes": f["bytes"],
                    "section": "(file)",
                    "category": cat,
                    "disposition": disp,
                    "reason": reason,
                    "excerpt": text.strip().replace("\n", " ")[:160],
                }
            )

    summary = {
        "tier1_bytes": sum(f["bytes"] for f in files if f["tier"] == "tier1_instruction_or_skill"),
        "tier1_files": sum(1 for f in files if f["tier"] == "tier1_instruction_or_skill"),
        "tier2_bytes": sum(f["bytes"] for f in files if f["tier"] == "tier2_referenced_docs"),
        "tier2_files": sum(1 for f in files if f["tier"] == "tier2_referenced_docs"),
        "tier3_bytes": sum(f["bytes"] for f in files if f["tier"] == "tier3_archive_or_human_docs"),
        "tier3_files": sum(1 for f in files if f["tier"] == "tier3_archive_or_human_docs"),
        "statement_categories_bytes": {},
        "statement_categories_count": {},
    }
    for s in statements:
        c = s["category"]
        summary["statement_categories_bytes"][c] = summary["statement_categories_bytes"].get(c, 0) + s["bytes"]
        summary["statement_categories_count"][c] = summary["statement_categories_count"].get(c, 0) + 1

    return {"root": str(ROOT), "files": files, "statements": statements, "summary": summary}


def write_outputs(record: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "inventory.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    with (out_dir / "statements.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(
            fh,
            fieldnames=["file", "statement_id", "start_line", "end_line", "bytes", "section", "category", "disposition", "reason", "excerpt"],
        )
        w.writeheader()
        w.writerows(record["statements"])

    files = record["files"]
    lines = []
    lines.append("# 智能体面向非结构化文本盘点（2026-12-16）")
    lines.append("")
    lines.append("原始指令快照：`main@77a2a737`（AGENTS.md 单文件 1,206,231 B）。全部逐块分类见 `statements.csv` / `inventory.json`。")
    lines.append("")
    lines.append("## 汇总")
    lines.append("")
    lines.append("| 层级 | 文件数 | 字节 | 载入方式 |")
    lines.append("|---|---:|---:|---|")
    lines.append(f"| Tier 1 指令/技能（会被注入或按触发读取） | {record['summary']['tier1_files']} | {record['summary']['tier1_bytes']:,} | 自动/按需 |")
    lines.append(f"| Tier 2 被引用架构/规格/运行手册 | {record['summary']['tier2_files']} | {record['summary']['tier2_bytes']:,} | 默认不载入，仅在指路径时读 |")
    lines.append(f"| Tier 3 归档/人类/研究文档 | {record['summary']['tier3_files']} | {record['summary']['tier3_bytes']:,} | 不载入 |")
    lines.append("")
    lines.append("## 陈述分类（按字节）")
    lines.append("")
    lines.append("| 类别 | 块数 | 字节 | 处理 |")
    lines.append("|---|---:|---:|---|")
    disp_map = {
        "duplicate_code_or_type": "删除（代码/类型/git 历史已有）",
        "mechanically_enforceable": "移入测试/lint 后删除",
        "irreducible_judgment": "仅保留精简判断规则",
    }
    for c, b in sorted(record["summary"]["statement_categories_bytes"].items(), key=lambda kv: -kv[1]):
        lines.append(f"| `{c}` | {record['summary']['statement_categories_count'][c]} | {b:,} | {disp_map.get(c, '')} |")
    lines.append("")
    lines.append("## AGENTS.md 按章节分类（字节）")
    lines.append("")
    by_sec: dict[str, dict[str, int]] = {}
    for s in record["statements"]:
        if s["file"] != "AGENTS.md":
            continue
        d = by_sec.setdefault(s["section"], {"total": 0})
        d["total"] += s["bytes"]
        d[s["category"]] = d.get(s["category"], 0) + s["bytes"]
    lines.append("| 章节 | 总字节 | duplicate | enforceable | irreducible |")
    lines.append("|---|---:|---:|---:|---:|")
    for sec, d in sorted(by_sec.items(), key=lambda kv: -kv[1]["total"]):
        lines.append(
            f"| {sec[:70]} | {d['total']:,} | {d.get('duplicate_code_or_type', 0):,} | {d.get('mechanically_enforceable', 0):,} | {d.get('irreducible_judgment', 0):,} |"
        )
    lines.append("")
    lines.append("## Tier 1 文件明细")
    lines.append("")
    lines.append("| 文件 | 字节 | 行 | 角色 | 载入 | 处置 |")
    lines.append("|---|---:|---:|---|---|---|")
    for f in sorted([x for x in files if x["tier"] == "tier1_instruction_or_skill"], key=lambda x: -x["bytes"]):
        lines.append(
            f"| `{f['path']}` | {f['bytes']:,} | {f['lines']} | {f['role']} | {f['load_mode']} | {f['disposition']} |"
        )
    lines.append("")
    lines.append("## Tier 2/3 完整文件清单（默认不进入上下文）")
    lines.append("")
    lines.append("| 文件 | 字节 | 角色 | 处置 |")
    lines.append("|---|---:|---|---|")
    for f in sorted([x for x in files if x["tier"] != "tier1_instruction_or_skill"], key=lambda x: (-x["bytes"], x["path"])):
        lines.append(f"| `{f['path']}` | {f['bytes']:,} | {f['role']} | {f['disposition']} |")
    lines.append("")
    lines.append("逐块分类与理由见 `statements.csv` / `inventory.json`。")
    (out_dir / "inventory.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "docs/audits/2026-12-16-agent-context-audit"))
    ap.add_argument("--ref", default="77a2a737", help="git snapshot ref to inventory (empty = working tree)")
    args = ap.parse_args()
    record = build(args.ref or None)
    write_outputs(record, Path(args.out))
    print(json.dumps(record["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
