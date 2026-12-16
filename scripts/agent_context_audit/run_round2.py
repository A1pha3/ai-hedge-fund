#!/usr/bin/env python3
"""Round-2 ablation: complex cross-module task (T3) + skill-triggered report task (T4)."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import random
import re
import shutil
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT / "docs" / "audits" / "2026-12-16-agent-context-audit" / "round2"
PREV_AUDIT = AUDIT.parent
EXP = Path("/tmp/agent_audit_r2")
RUNS = EXP / "runs"
PROMPTS = EXP / "prompts"
CLEAN_SETTINGS = Path("/tmp/clean_claude_settings.json")
VENV_PY = ROOT / ".venv" / "bin" / "python"

CONDITIONS = {
    "T3": {
        "A": "2fbf4c66",  # original full docs at task base
        "C": "8f76369b26a75b2533ce2ca3af7785d6075266ba",
    },
    "T4": {
        "C": "67cf0cbb021c62e1cd4e0e8d6bc7937d386d9252",
        "S": "4809943026e0cd6874dcb8829c4bd6fcae687208",
    },
}


def run(cmd, cwd=None, timeout=600, env=None):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)


def wt_path(task, cond, rep):
    return RUNS / f"{task}_{cond}_r{rep}"


def out_dir(task, cond, rep):
    return AUDIT / "runs" / task / f"{cond}_r{rep}"


def ensure_wt(task, cond, rep):
    wt = wt_path(task, cond, rep)
    if not wt.exists():
        RUNS.mkdir(parents=True, exist_ok=True)
        res = run(["git", "-C", str(ROOT), "worktree", "add", "--detach", str(wt), CONDITIONS[task][cond]], timeout=120)
        if res.returncode != 0:
            raise RuntimeError(res.stderr)
    return wt


def prompt_file(task, cond):
    if task == "T3":
        return PROMPTS / ("prompt_A_T3.txt" if cond == "A" else "prompt_C.txt")
    return PROMPTS / ("prompt_S_T4.txt" if cond == "S" else "prompt_C.txt")


def parse_stream(text):
    tools, opened, result, usage, cost, turns = [], [], "", {}, None, None
    for line in text.splitlines():
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if ev.get("type") == "system" and ev.get("subtype") == "init":
            pass
        if ev.get("type") == "assistant":
            for b in (ev.get("message", {}).get("content") or []):
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    tools.append({"name": b.get("name"), "input": b.get("input")})
        if ev.get("type") == "result":
            result = ev.get("result", "") or ""
            usage = ev.get("usage", {}) or {}
            cost = ev.get("total_cost_usd")
            turns = ev.get("num_turns")
    for t in tools:
        inp = t.get("input") or {}
        if isinstance(inp, dict) and t.get("name") in {"Read", "Edit", "Write", "MultiEdit"}:
            fp = inp.get("file_path")
            if fp:
                opened.append({"tool": t.get("name"), "path": str(fp)})
    return {"tools": tools, "opened": opened, "result": result, "usage": usage, "cost_usd": cost, "num_turns": turns}


def collect_diff(wt, task):
    if task == "T4":
        outdir = wt / "outputs/202612/20261215/stock-top8"
        if outdir.is_dir():
            run(["git", "-C", str(wt), "add", "-f", "-N", "outputs/202612/20261215/stock-top8"], timeout=60)
    else:
        run(["git", "-C", str(wt), "add", "-N", "."], timeout=60)
    res = run(["git", "-C", str(wt), "diff", "HEAD", "--", "."], timeout=120)
    run(["git", "-C", str(wt), "reset", "-q"], timeout=60)
    return res.stdout


def blind(diff):
    lines = []
    for line in diff.splitlines():
        if line.startswith("index ") or line.startswith("From ") or line.startswith("commit "):
            continue
        lines.append(line)
    return "\n".join(lines) + ("\n" if lines else "")


def run_trial(task, cond, rep):
    od = out_dir(task, cond, rep)
    od.mkdir(parents=True, exist_ok=True)
    meta = od / "result.json"
    if meta.exists():
        return json.loads(meta.read_text(encoding="utf-8"))
    wt = ensure_wt(task, cond, rep)
    prompt = (AUDIT / "tasks" / f"{task}.txt").read_text(encoding="utf-8")
    cmd = [
        "claude", "-p", prompt, "--model", "sonnet",
        "--settings", str(CLEAN_SETTINGS), "--setting-sources", "project",
        "--append-system-prompt-file", str(prompt_file(task, cond)),
        "--output-format", "stream-json", "--verbose",
        "--dangerously-skip-permissions", "--max-turns", "40",
    ]
    timeout_s = 900 if cond == "A" else 600
    started = time.time()
    status, err, stdout = "ok", None, ""
    try:
        res = run(cmd, cwd=str(wt), timeout=timeout_s)
        stdout = res.stdout
        if res.returncode != 0:
            status = "nonzero_exit"
            err = f"rc={res.returncode} stderr={res.stderr[:300]}"
    except subprocess.TimeoutExpired as exc:
        status = "timeout"
        err = str(exc)
        partial = getattr(exc, "stdout", None)
        if isinstance(partial, bytes):
            partial = partial.decode("utf-8", errors="replace")
        stdout = partial or ""
    dur = round(time.time() - started, 1)
    (od / "stream.jsonl").write_text(stdout, encoding="utf-8")
    # copy transcript
    tdir = Path.home() / ".claude/projects" / str(wt.resolve()).replace("/", "-").replace("_", "-")
    parsed_tools = []
    if tdir.is_dir():
        dest = od / "transcript"
        dest.mkdir(exist_ok=True)
        for src in tdir.glob("*.jsonl"):
            shutil.copy(src, dest / src.name)
            for line in src.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
                for b in (msg.get("content") or []):
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        parsed_tools.append({"name": b.get("name"), "input": b.get("input")})
    diff = collect_diff(wt, task)
    (od / "agent.diff").write_text(diff, encoding="utf-8")
    (od / "blind.diff").write_text(blind(diff), encoding="utf-8")
    p = parse_stream(stdout)
    opened = []
    pref = str(wt.resolve()) + "/"
    for it in p["opened"]:
        pp = it["path"]
        if pp.startswith(pref):
            pp = pp[len(pref):]
        opened.append({"tool": it["tool"], "path": pp})
    result = {
        "task": task, "condition": cond, "rep": rep, "status": status, "error": err,
        "duration_sec": dur, "cost_usd": p["cost_usd"], "num_turns": p["num_turns"],
        "usage": p["usage"], "result_text": p["result"], "num_tools": len(parsed_tools),
        "opened": opened, "tool_names": [t["name"] for t in parsed_tools],
        "bash_commands": [(t.get("input") or {}).get("command") for t in parsed_tools if t.get("name") == "Bash"],
        "diff_bytes": len(diff),
    }
    meta.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def parse_pytest(text):
    outcomes = []
    for line in text.splitlines():
        m = re.search(r"::([A-Za-z0-9_\[\]\-. ]+)\s+(PASSED|FAILED|ERROR|SKIPPED)", line)
        if m:
            outcomes.append((m.group(1), m.group(2)))
    return outcomes


def run_probe(task, cond, rep):
    od = out_dir(task, cond, rep)
    ppath = od / "probes.json"
    if ppath.exists():
        return json.loads(ppath.read_text(encoding="utf-8"))
    wt = wt_path(task, cond, rep)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(wt)
    if task == "T3":
        dest = wt / "tests" / "test_probe_sap_seal_preflight.py"
        shutil.copy(AUDIT / "probes" / "test_probe_sap_seal_preflight.py", dest)
        target = "tests/test_probe_sap_seal_preflight.py"
    else:
        destdir = wt / "tests" / "agent_probes"
        destdir.mkdir(parents=True, exist_ok=True)
        shutil.copy(AUDIT / "probes" / "test_probe_stock_top8.py", destdir / "test_probe_stock_top8.py")
        target = "tests/agent_probes/test_probe_stock_top8.py"
    try:
        res = run(
            [str(VENV_PY), "-m", "pytest", target, "-v", "--tb=short", "-p", "no:cacheprovider",
             f"--basetemp={wt / '.pytest_tmp_r2'}"],
            cwd=str(wt), timeout=300, env=env,
        )
        text = res.stdout + "\n" + res.stderr
    except subprocess.TimeoutExpired as exc:
        text = f"TIMEOUT {exc}"
    (od / "probe_output.txt").write_text(text, encoding="utf-8")
    outs = parse_pytest(text)
    # count unique test ids (parametrized ids repeat base? use full id string)
    total = len(outs)
    passed = sum(1 for _, s in outs if s == "PASSED")
    result = {
        "task": task, "condition": cond, "rep": rep,
        "passed": passed, "total": total,
        "outcomes": {name: status for name, status in outs},
        "probe_score": round(10.0 * passed / total, 3) if total else 0.0,
    }
    ppath.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def judge_task(task, seed=20261216):
    tp = (AUDIT / "tasks" / f"{task}.txt").read_text(encoding="utf-8")
    runs = []
    for cond in CONDITIONS[task]:
        for rep in (1, 2, 3):
            od = out_dir(task, cond, rep)
            diff = (od / "blind.diff").read_text(encoding="utf-8") if (od / "blind.diff").exists() else ""
            runs.append((cond, rep, od, diff))
    labels = list("ABCDEF")
    random.Random(seed + (3 if task == "T3" else 4)).shuffle(labels)
    jobs = []
    for idx, (cond, rep, od, diff) in enumerate(runs):
        jp = od / "judge.json"
        if jp.exists():
            continue
        label = labels[idx]
        prompt = (
            f"任务（{task}）：\n{tp}\n\n匿名候选产物/补丁（标签 {label}）：\n```diff\n{diff}\n```\n\n"
            "请只输出 JSON 评分：{\"score\":0-10,\"subscores\":{\"correctness\":0-5,\"completeness\":0-3,\"minimality\":0-2},\"reason\":\"中文简述\"}。"
        )
        cmd = [
            "claude", "-p", prompt, "--model", "opus",
            "--settings", str(CLEAN_SETTINGS), "--setting-sources", "project",
            "--tools", "", "--disallowedTools",
            "Bash,Read,Edit,Write,MultiEdit,Glob,Grep,Task,WebFetch,WebSearch,NotebookEdit",
            "--append-system-prompt-file", str(AUDIT / "judge_system.txt"),
            "--output-format", "json", "--max-turns", "2", "--dangerously-skip-permissions",
        ]
        jobs.append((label, jp, cmd))

    def one(job):
        label, jp, cmd = job
        rec = {"label": label, "raw": None, "parsed": None}
        for _ in range(2):
            try:
                res = run(cmd, timeout=300)
                raw = res.stdout
                try:
                    outer = json.loads(raw)
                    text = outer.get("result", "")
                    model = list(outer.get("modelUsage", {}).keys())
                    cost = outer.get("total_cost_usd")
                except Exception:
                    text, model, cost = raw, [], None
                m = re.search(r"\{.*\}", text, re.S)
                parsed = json.loads(m.group(0)) if m else None
                rec.update({"raw": text, "parsed": parsed, "model": model, "cost_usd": cost})
                if parsed is not None:
                    break
            except Exception as exc:
                rec["raw"] = f"ERR {exc}"
        jp.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        return label, (rec.get("parsed") or {}).get("score")

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        for label, score in ex.map(one, jobs):
            print("JUDGE", task, label, score, flush=True)


def summarize():
    import statistics
    out = {}
    for task in ("T3", "T4"):
        per = {}
        for cond in CONDITIONS[task]:
            rows = []
            for rep in (1, 2, 3):
                od = out_dir(task, cond, rep)
                res = json.loads((od / "result.json").read_text(encoding="utf-8"))
                pr = json.loads((od / "probes.json").read_text(encoding="utf-8"))
                jd = json.loads((od / "judge.json").read_text(encoding="utf-8"))
                js = float((jd.get("parsed") or {}).get("score", 0))
                comp = round(0.5 * pr["probe_score"] + 0.5 * js, 3)
                rows.append({
                    "task": task, "condition": cond, "rep": rep, "status": res["status"],
                    "probe_score": pr["probe_score"], "passed": pr["passed"], "total": pr["total"],
                    "judge_score": js, "composite": comp,
                    "cost_usd": res.get("cost_usd"), "duration_sec": res.get("duration_sec"),
                    "diff_bytes": res.get("diff_bytes"), "judge_reason": (jd.get("parsed") or {}).get("reason"),
                    "opened": res.get("opened"),
                })
            per[cond] = rows
        out[task] = {
            "medians": {c: statistics.median([r["composite"] for r in rows]) for c, rows in per.items()},
            "probe_medians": {c: statistics.median([r["probe_score"] for r in rows]) for c, rows in per.items()},
            "judge_medians": {c: statistics.median([r["judge_score"] for r in rows]) for c, rows in per.items()},
            "rows": sum(per.values(), []),
        }
    (AUDIT / "scorecard_round2.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({t: {"medians": v["medians"], "probe": v["probe_medians"]} for t, v in out.items()}, ensure_ascii=False, indent=2))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=["run", "probe", "judge", "summary", "all"], default="all")
    ap.add_argument("--only", default="")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--task", default="")
    args = ap.parse_args()
    jobs = []
    for task in ("T3", "T4"):
        if args.task and task != args.task:
            continue
        for cond in CONDITIONS[task]:
            for rep in (1, 2, 3):
                key = f"{task}_{cond}_r{rep}"
                if args.only and args.only not in key:
                    continue
                jobs.append((task, cond, rep))
    if args.stage in ("run", "all"):
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
            for fut in concurrent.futures.as_completed([ex.submit(run_trial, *j) for j in jobs]):
                try:
                    r = fut.result()
                    print("DONE", r["task"], r["condition"], r["rep"], r["status"], r["duration_sec"], r["cost_usd"], flush=True)
                except Exception as exc:
                    print("FAIL", exc, flush=True)
    if args.stage in ("probe", "all"):
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
            for fut in concurrent.futures.as_completed([ex.submit(run_probe, *j) for j in jobs]):
                try:
                    r = fut.result()
                    print("PROBE", r["task"], r["condition"], r["rep"], r["probe_score"], r["passed"], r["total"], flush=True)
                except Exception as exc:
                    print("PROBE_FAIL", exc, flush=True)
    if args.stage in ("judge", "all"):
        for task in ("T3", "T4"):
            if args.task and task != args.task:
                continue
            judge_task(task)
        print("JUDGE DONE", flush=True)
    if args.stage in ("summary", "all"):
        summarize()


if __name__ == "__main__":
    main()
