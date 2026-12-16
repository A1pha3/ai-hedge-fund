#!/usr/bin/env python3
"""Run the pre-registered A/B/C ablation trials, hidden probes, and blind judging."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT / "docs" / "audits" / "2026-12-16-agent-context-audit"
EXP = Path("/tmp/agent_audit_exp")
RUNS = EXP / "runs"
PROMPTS = EXP / "prompts"
CLEAN_SETTINGS = Path("/tmp/clean_claude_settings.json")
VENV_PY = ROOT / ".venv" / "bin" / "python"

CONDITIONS = {
    "A": "86d7962c7d50e2f85d4ba69733ea3c6a87ac717e",
    "B": "45d820e5ced30f6a89a8aa4a05f0cb4ce9a1086a",
    "C": "84de5b1ff2b5957577078fbe696c9c44d66e92cf",
}
TASKS = {
    "T1": {
        "probe_file": "test_probe_screening_filter.py",
        "expected_probes": ["test_probe1_drops_missing_and_short_keeps_sufficient", "test_probe2_all_missing_fails_open", "test_probe3_header_only_and_empty_files_count_as_short", "test_probe4_filter_runs_before_eligible_declaration"],
        "regression_test": "tests/screening/test_strategy_scorer.py",
    },
    "T2": {
        "probe_file": "test_probe_macro_pmi.py",
        "expected_probes": ["test_probe1_cn_pmi_sends_lowercase_fields_only_for_pmi", "test_probe2_parses_lowercase_columns_latest_month", "test_probe3_parses_legacy_uppercase_columns", "test_probe4_missing_or_empty_returns_none_pair", "test_probe5_fetch_snapshot_uses_lowercase_pmi"],
        "regression_test": None,
    },
}


def run(cmd, cwd=None, timeout=600, env=None):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)


def ensure_prompt(task: str, cond: str) -> Path:
    if cond == "C":
        return PROMPTS / "prompt_C.txt"
    if cond == "B":
        return PROMPTS / f"prompt_B_{task}.txt"
    return PROMPTS / "prompt_A.txt"


def parse_stream(text: str) -> dict:
    tools = []
    result_text = ""
    usage = {}
    cost = None
    turns = None
    session_id = None
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except Exception:
            continue
        etype = event.get("type")
        if etype == "system" and event.get("subtype") == "init":
            session_id = event.get("session_id")
        if etype == "assistant":
            for block in event.get("message", {}).get("content", []) or []:
                if block.get("type") == "tool_use":
                    tools.append({"name": block.get("name"), "input": block.get("input")})
        if etype == "result":
            result_text = event.get("result", "") or ""
            usage = event.get("usage", {}) or {}
            cost = event.get("total_cost_usd")
            turns = event.get("num_turns")
            session_id = event.get("session_id", session_id)
    opened = []
    for t in tools:
        name = t.get("name") or ""
        inp = t.get("input") or {}
        if isinstance(inp, dict):
            fp = inp.get("file_path") or inp.get("path")
            if fp and name in {"Read", "Edit", "Write", "MultiEdit", "NotebookEdit"}:
                opened.append({"tool": name, "path": str(fp)})
    return {
        "tools": tools,
        "opened": opened,
        "result": result_text,
        "usage": usage,
        "cost_usd": cost,
        "num_turns": turns,
        "session_id": session_id,
    }


def worktree_path(task: str, cond: str, rep: int) -> Path:
    return RUNS / f"{task}_{cond}_r{rep}"


def ensure_worktree(task: str, cond: str, rep: int) -> Path:
    wt = worktree_path(task, cond, rep)
    if wt.exists():
        return wt
    RUNS.mkdir(parents=True, exist_ok=True)
    res = run(["git", "-C", str(ROOT), "worktree", "add", "--detach", str(wt), CONDITIONS[cond]], timeout=120)
    if res.returncode != 0:
        raise RuntimeError(f"worktree add failed: {res.stderr}")
    return wt


def sanitize_diff(diff_text: str) -> str:
    lines = []
    for line in diff_text.splitlines():
        if line.startswith("index "):
            continue
        if line.startswith("From ") or line.startswith("commit "):
            continue
        lines.append(line)
    return "\n".join(lines) + ("\n" if lines else "")


def collect_diff(wt: Path) -> str:
    run(["git", "-C", str(wt), "add", "-N", "."], timeout=60)
    res = run(["git", "-C", str(wt), "diff", "HEAD", "--", "."], timeout=120)
    run(["git", "-C", str(wt), "reset", "-q"], timeout=60)
    return res.stdout


def run_trial(task: str, cond: str, rep: int) -> dict:
    out_dir = AUDIT / "runs" / task / f"{cond}_r{rep}"
    out_dir.mkdir(parents=True, exist_ok=True)
    meta_path = out_dir / "result.json"
    if meta_path.exists():
        return json.loads(meta_path.read_text(encoding="utf-8"))
    wt = ensure_worktree(task, cond, rep)
    task_prompt = (AUDIT / "tasks" / f"{task}.txt").read_text(encoding="utf-8")
    prompt_file = ensure_prompt(task, cond)
    cmd = [
        "claude",
        "-p",
        task_prompt,
        "--model",
        "sonnet",
        "--settings",
        str(CLEAN_SETTINGS),
        "--setting-sources",
        "project",
        "--append-system-prompt-file",
        str(prompt_file),
        "--output-format",
        "stream-json",
        "--verbose",
        "--dangerously-skip-permissions",
        "--max-turns",
        "40",
    ]
    started = time.time()
    status = "ok"
    error = None
    stdout = ""
    timeout_s = 1800 if cond == "A" else 900
    try:
        res = run(cmd, cwd=str(wt), timeout=timeout_s)
        stdout = res.stdout
        if res.returncode != 0:
            status = "nonzero_exit"
            error = f"rc={res.returncode} stderr={res.stderr[:500]}"
    except subprocess.TimeoutExpired as exc:
        status = "timeout"
        error = str(exc)
        partial = getattr(exc, "stdout", None)
        if isinstance(partial, bytes):
            partial = partial.decode("utf-8", errors="replace")
        stdout = partial or ""
    duration = round(time.time() - started, 1)
    (out_dir / "stream.jsonl").write_text(stdout, encoding="utf-8")
    # Preserve the CLI session transcript (more reliable than killed stream stdout).
    tdir = Path.home() / ".claude" / "projects" / str(wt.resolve()).replace("/", "-").replace("_", "-")
    if tdir.is_dir():
        dest = out_dir / "transcript"
        dest.mkdir(exist_ok=True)
        for src in tdir.glob("*.jsonl"):
            shutil.copy(src, dest / src.name)
    parsed = parse_stream(stdout)
    raw_diff = collect_diff(wt)
    (out_dir / "agent.diff").write_text(raw_diff, encoding="utf-8")
    (out_dir / "blind.diff").write_text(sanitize_diff(raw_diff), encoding="utf-8")
    wt_rel = str(wt)
    opened = []
    for item in parsed["opened"]:
        p = item["path"]
        if p.startswith(wt_rel):
            p = os.path.relpath(p, wt_rel)
        opened.append({"tool": item["tool"], "path": p})
    result = {
        "task": task,
        "condition": cond,
        "rep": rep,
        "status": status,
        "error": error,
        "duration_sec": duration,
        "cost_usd": parsed["cost_usd"],
        "num_turns": parsed["num_turns"],
        "usage": parsed["usage"],
        "result_text": parsed["result"],
        "num_tools": len(parsed["tools"]),
        "opened": opened,
        "bash_commands": [
            (t.get("input") or {}).get("command")
            for t in parsed["tools"]
            if t.get("name") == "Bash" and isinstance(t.get("input"), dict)
        ],
        "tool_names": [t.get("name") for t in parsed["tools"]],
        "diff_bytes": len(raw_diff),
    }
    meta_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def parse_pytest_verbose(output: str) -> dict[str, str]:
    outcomes: dict[str, str] = {}
    for line in output.splitlines():
        m = re.search(r"::(test_[A-Za-z0-9_]+)\s+(PASSED|FAILED|ERROR|SKIPPED)", line)
        if m:
            outcomes[m.group(1)] = m.group(2)
    return outcomes


def run_probes(task: str, cond: str, rep: int) -> dict:
    out_dir = AUDIT / "runs" / task / f"{cond}_r{rep}"
    probe_path = out_dir / "probes.json"
    if probe_path.exists():
        return json.loads(probe_path.read_text(encoding="utf-8"))
    wt = worktree_path(task, cond, rep)
    spec = TASKS[task]
    probe_dir = wt / "tests" / "agent_probes"
    probe_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(AUDIT / "probes" / spec["probe_file"], probe_dir / spec["probe_file"])
    env = dict(os.environ)
    env["PYTHONPATH"] = str(wt)
    try:
        res = run(
            [
                str(VENV_PY),
                "-m",
                "pytest",
                f"tests/agent_probes/{spec['probe_file']}",
                "-v",
                "--tb=short",
                "-p",
                "no:cacheprovider",
                f"--basetemp={wt / '.pytest_tmp_probes'}",
            ],
            cwd=str(wt),
            timeout=300,
            env=env,
        )
        output = res.stdout + "\n" + res.stderr
    except subprocess.TimeoutExpired as exc:
        output = f"TIMEOUT\n{exc}"
    (out_dir / "probe_output.txt").write_text(output, encoding="utf-8")
    outcomes = parse_pytest_verbose(output)
    statuses = {name: outcomes.get(name, "MISSING") for name in spec["expected_probes"]}
    hidden_passed = sum(1 for v in statuses.values() if v == "PASSED")
    hidden_total = len(spec["expected_probes"])
    regression_ok = True
    regression_output = ""
    if spec["regression_test"]:
        try:
            rres = run(
                [
                    str(VENV_PY),
                    "-m",
                    "pytest",
                    spec["regression_test"],
                    "-q",
                    "--tb=short",
                    "-p",
                    "no:cacheprovider",
                    f"--basetemp={wt / '.pytest_tmp_reg'}",
                ],
                cwd=str(wt),
                timeout=300,
                env=env,
            )
            regression_output = (rres.stdout + "\n" + rres.stderr)[-2000:]
            regression_ok = rres.returncode == 0
        except subprocess.TimeoutExpired as exc:
            regression_output = f"TIMEOUT {exc}"
            regression_ok = False
        (out_dir / "regression_output.txt").write_text(regression_output, encoding="utf-8")
    total = hidden_total + (1 if spec["regression_test"] else 0)
    passed = hidden_passed + (1 if regression_ok and spec["regression_test"] else 0)
    result = {
        "task": task,
        "condition": cond,
        "rep": rep,
        "hidden": statuses,
        "hidden_passed": hidden_passed,
        "hidden_total": hidden_total,
        "regression_ok": regression_ok,
        "regression_total": 1 if spec["regression_test"] else 0,
        "passed_total": passed,
        "total": total,
        "probe_score": round(10.0 * passed / total, 3) if total else 0.0,
    }
    probe_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def extract_json_object(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


def judge_all(seed: int = 20261216) -> None:
    task_prompts = {t: (AUDIT / "tasks" / f"{t}.txt").read_text(encoding="utf-8") for t in TASKS}
    for task in TASKS:
        runs = []
        for cond in CONDITIONS:
            for rep in (1, 2, 3):
                out_dir = AUDIT / "runs" / task / f"{cond}_r{rep}"
                diff = (out_dir / "blind.diff").read_text(encoding="utf-8") if (out_dir / "blind.diff").exists() else ""
                runs.append((cond, rep, out_dir, diff))
        rng = random.Random(seed + (1 if task == "T1" else 2))
        labels = list("ABCDEFGHI")
        rng.shuffle(labels)
        jobs = []
        for idx, (cond, rep, out_dir, diff) in enumerate(runs):
            label = labels[idx]
            judge_path = out_dir / "judge.json"
            if judge_path.exists():
                continue
            prompt = (
                f"任务（T={'T1' if task == 'T1' else 'T2'}）：\n{task_prompts[task]}\n\n"
                f"匿名候选补丁（标签 {label}）：\n```diff\n{diff}\n```\n\n"
                "请只输出 JSON 评分。"
            )
            cmd = [
                "claude", "-p", prompt, "--model", "opus",
                "--settings", str(CLEAN_SETTINGS), "--setting-sources", "project",
                "--tools", "", "--disallowedTools",
                "Bash,Read,Edit,Write,MultiEdit,Glob,Grep,Task,WebFetch,WebSearch,NotebookEdit",
                "--append-system-prompt-file", str(AUDIT / "judge_system.txt"),
                "--output-format", "json", "--max-turns", "2", "--dangerously-skip-permissions",
            ]
            jobs.append((label, judge_path, cmd))

        def _judge_one(job):
            label, judge_path, cmd = job
            record = {"label": label, "raw": None, "parsed": None}
            for attempt in range(2):
                try:
                    res = run(cmd, timeout=300)
                    raw = res.stdout
                    try:
                        outer = json.loads(raw)
                        text = outer.get("result", "")
                        rec_model = list(outer.get("modelUsage", {}).keys())
                        cost = outer.get("total_cost_usd")
                    except Exception:
                        text = raw
                        rec_model = []
                        cost = None
                    parsed = extract_json_object(text)
                    record.update({"raw": text, "parsed": parsed, "model": rec_model, "cost_usd": cost})
                    if parsed is not None:
                        break
                except subprocess.TimeoutExpired as exc:
                    record["raw"] = f"TIMEOUT {exc}"
            judge_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            return label, (record.get("parsed") or {}).get("score")

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
            for label, score in ex.map(_judge_one, jobs):
                print("JUDGE", task, label, score, flush=True)
    # write blind map per task (kept local, not in judge input)
    for task in TASKS:
        mapping = {}
        labels = list("ABCDEFGHI")
        rng = random.Random(seed + (1 if task == "T1" else 2))
        rng.shuffle(labels)
        idx = 0
        for cond in CONDITIONS:
            for rep in (1, 2, 3):
                mapping[labels[idx]] = {"condition": cond, "rep": rep}
                idx += 1
        (AUDIT / "runs" / task / "blind_map.json").write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")


def summarize() -> None:
    import statistics

    scorecard = {"tasks": {}, "rule_threshold": 2.0}
    for task in TASKS:
        per_cond = {c: [] for c in CONDITIONS}
        details = []
        for cond in CONDITIONS:
            for rep in (1, 2, 3):
                out_dir = AUDIT / "runs" / task / f"{cond}_r{rep}"
                res = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
                probes = json.loads((out_dir / "probes.json").read_text(encoding="utf-8"))
                judge = json.loads((out_dir / "judge.json").read_text(encoding="utf-8"))
                parsed = judge.get("parsed") or {}
                jscore = float(parsed.get("score", 0))
                composite = round(0.5 * probes["probe_score"] + 0.5 * jscore, 3)
                row = {
                    "condition": cond,
                    "rep": rep,
                    "probe_score": probes["probe_score"],
                    "judge_score": jscore,
                    "composite": composite,
                    "duration_sec": res.get("duration_sec"),
                    "cost_usd": res.get("cost_usd"),
                    "num_tools": res.get("num_tools"),
                    "diff_bytes": res.get("diff_bytes"),
                    "opened": res.get("opened"),
                    "judge_reason": parsed.get("reason"),
                    "subscores": parsed.get("subscores"),
                }
                per_cond[cond].append(row)
                details.append(row)
        medians = {c: statistics.median([r["composite"] for r in rows]) for c, rows in per_cond.items()}
        probe_medians = {c: statistics.median([r["probe_score"] for r in rows]) for c, rows in per_cond.items()}
        judge_medians = {c: statistics.median([r["judge_score"] for r in rows]) for c, rows in per_cond.items()}
        scorecard["tasks"][task] = {
            "medians": medians,
            "probe_medians": probe_medians,
            "judge_medians": judge_medians,
            "rows": details,
        }
    (AUDIT / "scorecard.json").write_text(json.dumps(scorecard, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({t: {"medians": v["medians"], "probe": v["probe_medians"]} for t, v in scorecard["tasks"].items()}, ensure_ascii=False, indent=2))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=["run", "probe", "judge", "summary", "all"], default="all")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--only", default="", help="substring filter e.g. T1_A")
    args = ap.parse_args()
    if args.stage in ("run", "all"):
        jobs = []
        for task in TASKS:
            for cond in CONDITIONS:
                for rep in (1, 2, 3):
                    key = f"{task}_{cond}_r{rep}"
                    if args.only and args.only not in key:
                        continue
                    jobs.append((task, cond, rep))
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = [ex.submit(run_trial, *j) for j in jobs]
            for fut in concurrent.futures.as_completed(futs):
                try:
                    r = fut.result()
                    print("DONE", r["task"], r["condition"], r["rep"], r["status"], r["duration_sec"], r["cost_usd"], flush=True)
                except Exception as exc:
                    print("FAIL", exc, flush=True)
    if args.stage in ("probe", "all"):
        jobs = []
        for task in TASKS:
            for cond in CONDITIONS:
                for rep in (1, 2, 3):
                    key = f"{task}_{cond}_r{rep}"
                    if args.only and args.only not in key:
                        continue
                    jobs.append((task, cond, rep))
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = [ex.submit(run_probes, *j) for j in jobs]
            for fut in concurrent.futures.as_completed(futs):
                try:
                    r = fut.result()
                    print("PROBE", r["task"], r["condition"], r["rep"], r["probe_score"], r["hidden_passed"], r["regression_ok"], flush=True)
                except Exception as exc:
                    print("PROBE_FAIL", exc, flush=True)
    if args.stage in ("judge", "all"):
        judge_all()
        print("JUDGE DONE", flush=True)
    if args.stage in ("summary", "all"):
        summarize()


if __name__ == "__main__":
    main()
