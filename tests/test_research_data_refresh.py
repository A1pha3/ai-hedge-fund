"""研究数据面统一日更契约 (R58 数据新鲜度工作线)。

覆盖三件交付物 (hermetic: 注入 fetch_fn / stub 解释器, 零网络、零生产数据):
- scripts/fetch_lhb_daily.py — 龙虎榜续传: 幂等 (已存在日零 API)、
  空返回日落表头空文件且续传越过、失败类型化绝不 except:pass 静默
  (旧 _ensure_lhb_backfill 静默死亡 53 天的根因收口)。
- scripts/research_freshness.py — 只读新鲜度仪表: 五数据集 latest vs
  权威日历期望会话; session 语义 (bars/lhb 文件名精确) 与 bulk 语义
  (mtime 日期) 分流; 日历缺失/过期类型化拒绝 (R57 同款)。
- scripts/research_data_refresh.sh — 18:30 驱动器: bars→lhb→freshness
  三阶段, 单阶段失败不中止后续, rc=失败阶段数, preflight 失败 97,
  阶段 JSONL 记录。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd
import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from fetch_lhb_daily import (  # noqa: E402
    LhbFetchError,
    expected_session,
    load_calendar_sessions,
    run_fetch,
)
from research_freshness import check_freshness  # noqa: E402

REFRESH = SCRIPTS / "research_data_refresh.sh"
TIMEOUT_S = 30
CAL = ["20260101", "20260102", "20260103", "20260105"]


def _write_calendar(repo: Path, sessions: list[str]) -> Path:
    path = repo / "calendar.json"
    path.write_text(json.dumps(sessions), encoding="utf-8")
    return path


def _lhb_frame(session: str) -> pd.DataFrame:
    return pd.DataFrame([
        {"trade_date": session, "ts_code": "000001.SZ", "exalter": "x",
         "buy": 1.0, "buy_rate": 1.0, "sell": 0.0, "sell_rate": 0.0,
         "net_buy": 1.0, "side": 0, "reason": "r"},
    ])


# ---- fetch_lhb_daily: 期望会话 ----


def test_expected_session_picks_last_completed_before_today(tmp_path: Path) -> None:
    cal = _write_calendar(tmp_path, CAL)
    # T-1 语义 (严格 < today): 交易日今日的期望是昨日已完成会话
    assert expected_session(cal, "20260105") == "20260103"
    assert expected_session(cal, "20260104") == "20260103"  # 非交易日同样回退
    assert expected_session(cal, "20260102") == "20260101"


def test_expected_session_include_today_includes_trading_day_and_falls_back(tmp_path: Path) -> None:
    cal = _write_calendar(tmp_path, CAL)
    # R323 C1: 18:30 研究刷新显式请求当日榜; 非交易日回退最近已完成会话
    assert expected_session(cal, "20260105", include_today=True) == "20260105"
    assert expected_session(cal, "20260104", include_today=True) == "20260103"
    assert expected_session(cal, "20260102", include_today=True) == "20260102"
    # 默认 (仪表/手动晨间) 严格 T-1 语义不变
    assert expected_session(cal, "20260105") == "20260103"


def test_expected_session_rejects_missing_or_stale_calendar(tmp_path: Path) -> None:
    with pytest.raises(LhbFetchError) as ei:
        expected_session(tmp_path / "absent.json", "20260105")
    assert ei.value.code == "calendar_not_found"
    cal = _write_calendar(tmp_path, ["20251231"])
    with pytest.raises(LhbFetchError) as ei2:
        expected_session(cal, "20260105")
    assert ei2.value.code == "calendar_stale"


def test_load_calendar_rejects_malformed(tmp_path: Path) -> None:
    bad = tmp_path / "cal.json"
    bad.write_text('{"not": "a list"}', encoding="utf-8")
    with pytest.raises(LhbFetchError) as ei:
        load_calendar_sessions(bad)
    assert ei.value.code == "calendar_malformed"


# ---- fetch_lhb_daily: 续传主循环 ----


def test_run_fetch_catches_up_idempotent_and_empty_days(tmp_path: Path) -> None:
    cal = _write_calendar(tmp_path, CAL)
    cache = tmp_path / "lhb_cache"
    cache.mkdir()
    (cache / "20260101.csv").write_text("existing\n", encoding="utf-8")

    calls: list[str] = []

    def fetch_fn(session: str):
        calls.append(session)
        if session == "20260103":
            return None  # 空榜日 (API 合法空返回)
        return _lhb_frame(session)

    summary = run_fetch(cache_dir=cache, calendar_path=cal, today="20260105",
                        fetch_fn=fetch_fn, rate_sleep=0)
    # 期望会话 = T-1 (20260103); 只补缺口 02/03; 已存在 01 零调用; 05 超出期望不拉
    assert calls == ["20260102", "20260103"]
    assert summary["fetched"] == ["20260102"]
    assert summary["empty_days"] == ["20260103"]
    # 空榜日 = 表头空文件 (已尝试标记), 续传窗口越过了它 (05 已拉)
    assert (cache / "20260103.csv").read_text().startswith("trade_date,ts_code")
    assert len(_lhb_frame("x")) == 1  # sanity: 非空日有数据行

    # 幂等重放 (R234 修订): 真实数据日零重探; frontier marker (0103 仍空)
    # 恰重探一次 — 『marker=终态』正是 R234 修复的永久缺失形态, 复探直到
    # 数据落地是设计语义而非幂等破坏 (修订依据: op intent A5)
    calls.clear()
    replay = run_fetch(cache_dir=cache, calendar_path=cal, today="20260105",
                       fetch_fn=fetch_fn, rate_sleep=0)
    assert calls == ["20260103"]
    assert replay["fetched"] == []
    assert replay["empty_days"] == ["20260103"]


def test_run_fetch_include_today_fetches_same_session_only_when_requested(tmp_path: Path) -> None:
    cal = _write_calendar(tmp_path, CAL)
    cache = tmp_path / "lhb_cache"
    cache.mkdir()
    calls: list[str] = []

    def fetch_fn(session: str):
        calls.append(session)
        return _lhb_frame(session)

    default = run_fetch(cache_dir=cache, calendar_path=cal, today="20260103",
                        fetch_fn=fetch_fn, rate_sleep=0)
    assert default["expected_session"] == "20260102"
    assert calls == ["20260101", "20260102"]
    assert not (cache / "20260103.csv").exists()

    calls.clear()
    included = run_fetch(cache_dir=cache, calendar_path=cal, today="20260103",
                         fetch_fn=fetch_fn, rate_sleep=0, include_today=True)
    assert included["expected_session"] == "20260103"
    assert calls == ["20260103"]
    assert (cache / "20260103.csv").is_file()


def test_run_fetch_include_today_empty_days_mark_and_reprobe(tmp_path: Path) -> None:
    cal = _write_calendar(tmp_path, CAL)
    cache = tmp_path / "lhb_cache"
    cache.mkdir()
    for session in ("20260101", "20260102", "20260103"):
        _lhb_frame(session).to_csv(cache / f"{session}.csv", index=False)
    calls: list[str] = []
    returns: list[object] = [None, _lhb_frame("20260105")]

    def fetch_fn(session: str):
        calls.append(session)
        return returns.pop(0)

    first = run_fetch(cache_dir=cache, calendar_path=cal, today="20260105",
                      fetch_fn=fetch_fn, rate_sleep=0, include_today=True)
    assert calls == ["20260105"]
    assert first["empty_days"] == ["20260105"]
    assert is_lhb_marker_file(cache / "20260105.csv")

    # R234 frontier 复探: 当日 marker 不冒充真实数据, 次日/重跑会再次尝试
    calls.clear()
    second = run_fetch(cache_dir=cache, calendar_path=cal, today="20260105",
                       fetch_fn=fetch_fn, rate_sleep=0, include_today=True)
    assert calls == ["20260105"]
    assert second["fetched"] == ["20260105"]
    assert not is_lhb_marker_file(cache / "20260105.csv")


def test_run_fetch_types_api_failure_never_silent(tmp_path: Path) -> None:
    cal = _write_calendar(tmp_path, CAL)
    cache = tmp_path / "lhb_cache"
    cache.mkdir()

    def fetch_fn(session: str):
        raise RuntimeError("rate limit exhausted")

    with pytest.raises(LhbFetchError) as ei:
        run_fetch(cache_dir=cache, calendar_path=cal, today="20260103",
                  fetch_fn=fetch_fn, rate_sleep=0)
    assert ei.value.code == "lhb_api_failed"
    assert ei.value.details["session"] == "20260101"  # 空缓存 → 首个缺口即日历首日


def test_run_fetch_rejects_bad_today(tmp_path: Path) -> None:
    cal = _write_calendar(tmp_path, CAL)
    with pytest.raises(LhbFetchError) as ei:
        run_fetch(cache_dir=tmp_path, calendar_path=cal, today="2026-01-05",
                  fetch_fn=lambda s: None, rate_sleep=0)
    assert ei.value.code == "invalid_today"


# ---- research_freshness: 仪表 ----


def _build_world(repo: Path, *, with_lhb: bool) -> Path:
    (repo / "data/research/btst_court/raw/daily").mkdir(parents=True)
    (repo / "data/research/btst_court/raw/daily/daily_20260105.csv").write_text("x\n")
    if with_lhb:
        (repo / "data/lhb_cache").mkdir(parents=True)
        (repo / "data/lhb_cache/20260105.csv").write_text("trade_date,ts_code\n")
    court_dir = repo / "data/research/btst_court/event_tables"
    court_dir.mkdir(parents=True)
    pd.DataFrame({"signal_date": ["20260105"]}).to_csv(
        court_dir / "event_table_v1.csv.gz", index=False, compression="gzip")
    for bulk in ("price_cache", "fund_flow_cache", "industry_index_cache"):
        d = repo / "data" / bulk
        d.mkdir(parents=True)
        f = d / "sample.csv"
        f.write_text("x\n")
        # mtime 锚到 20260105 当日 (bulk 语义)
        stamp = time.mktime(time.strptime("20260105 19:00:00", "%Y%m%d %H:%M:%S"))
        os.utime(f, (stamp, stamp))
    court_dir = repo / "data/research/btst_court/event_tables"
    court_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"signal_date": ["20260105"]}).to_csv(
        court_dir / "event_table_v1.csv.gz", index=False, compression="gzip")
    # 日历须覆盖 today 之后 (否则 expected_session 判 calendar_stale — 真实日历
    # 前向覆盖数月, 周末 today > 上一会话是常态而非过期)
    return _write_calendar(repo, CAL + ["20260107"])


def test_freshness_all_fresh_rc_zero(tmp_path: Path) -> None:
    cal = _build_world(tmp_path, with_lhb=True)
    report = check_freshness(repo_root=tmp_path, calendar_path=cal, today="20260106")
    # T-1 语义: 0106 的期望会话 = 20260105 (今日之前的最近已完成)
    assert report["expected_session"] == "20260105"
    assert all(not r["stale"] for r in report["datasets"])
    assert len(report["datasets"]) == 6


def test_freshness_missing_lhb_is_loud(tmp_path: Path) -> None:
    cal = _build_world(tmp_path, with_lhb=False)
    report = check_freshness(repo_root=tmp_path, calendar_path=cal, today="20260106")
    stale = [r for r in report["datasets"] if r["stale"]]
    assert [r["dataset"] for r in stale] == ["lhb"]
    assert report["datasets"][1]["latest"] is None


def test_freshness_rejects_uncovered_calendar(tmp_path: Path) -> None:
    cal = _write_calendar(tmp_path, ["20251231"])  # max < today → 过期响亮
    with pytest.raises(LhbFetchError) as ei:
        check_freshness(repo_root=tmp_path, calendar_path=cal, today="20260105")
    assert ei.value.code == "calendar_stale"


# ---- research_data_refresh.sh: 18:30 驱动器 (stub 解释器, hermetic) ----


def _stage_stub_py(fake_repo: Path, fail_stage: str, fail_rc: int,
                   fail_stdout: str) -> str:
    log = fake_repo / "stub_invocations.jsonl"
    return _write_stub_simple(
        fake_repo / "stub_py",
        f'#!/bin/bash\n'
        f'if [ "${{1:-}}" = "-c" ]; then [ "${{V3R_PREFLIGHT_FAIL:-0}}" = "1" ] '
        f'&& exit 7; exit 0; fi\n'
        f'printf \'%s\\n\' "$*" >> "{log}"\n'
        f'subject=" ${{1##*/}} "\n'
        f'case "$subject" in\n'
        f'  *" ${{V3R_FAIL_STAGE:-__none__}} "*) '
        f'[ -n "${{V3R_FAIL_STDOUT:-}}" ] && printf \'%s\\n\' "$V3R_FAIL_STDOUT"; '
        f'exit ${{V3R_FAIL_RC:-0}} ;;\n'
        f'  *) exit 0 ;;\n'
        f'esac\n'
        f'exit 0\n',
    )


def _write_stub_simple(path: Path, body: str) -> str:
    path.write_text(body)
    path.chmod(0o755)
    return str(path)


def _run_refresh(fake_repo: Path, *extra_env: dict) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    for key in [k for k in env if k.startswith("V3R_")]:
        env.pop(key)
    env.update({
        "V3R_REPO": str(fake_repo),
        "V3R_PY": str(fake_repo / "stub_py"),
        "V3R_BARS_FETCH": str(fake_repo / "bars_fetch_dummy"),
        "V3R_FLOW_REMEDIATE": str(fake_repo / "flow_backfill_dummy"),
        "V3R_LHB_FETCH": str(fake_repo / "lhb_fetch_dummy"),
        "V3R_FRESHNESS": str(fake_repo / "freshness_dummy"),
        "V3R_COURT_BUILD": str(fake_repo / "court_build_dummy"),
        "V3R_HISTORY": str(fake_repo / "logs" / "cron" / "research_refresh_history.jsonl"),
        "V3R_TODAY": "20260105",
    })
    for patch in extra_env:
        env.update(patch)
    return subprocess.run(["bash", str(REFRESH)], cwd=str(fake_repo), env=env,
                          capture_output=True, text=True, timeout=TIMEOUT_S)


def _history(fake_repo: Path) -> list[dict]:
    path = fake_repo / "logs" / "cron" / "research_refresh_history.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


@pytest.fixture()
def refresh_repo(tmp_path: Path) -> Path:
    (tmp_path / "logs" / "cron").mkdir(parents=True)
    _stage_stub_py(tmp_path, fail_stage="__none__", fail_rc=0, fail_stdout="")
    return tmp_path


def test_refresh_all_stages_ok_in_order(refresh_repo: Path) -> None:
    proc = _run_refresh(refresh_repo)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    records = _history(refresh_repo)
    # R232 Op1: flow_backfill 插入为第 2 阶段 (bars→flow_backfill→lhb→court_build→freshness)
    assert [r["stage"] for r in records] == [
        "bars", "flow_backfill", "lhb", "court_build", "freshness",
    ]
    assert all(r["rc"] == 0 for r in records)
    invocations = (refresh_repo / "stub_invocations.jsonl").read_text().splitlines()
    assert len(invocations) == 5
    assert invocations[1].startswith("flow_backfill_dummy ") or "/flow_backfill_dummy " in invocations[1]
    assert invocations[1].endswith("--execute")
    assert invocations[2].startswith("lhb_fetch_dummy ") or "/lhb_fetch_dummy " in invocations[2]
    assert invocations[2].endswith("--today 20260105 --include-today")
    assert "court_build_dummy" in invocations[3]
    assert "freshness_dummy" in invocations[4]


def test_refresh_stage_failure_recorded_without_aborting(refresh_repo: Path) -> None:
    # lhb 失败 (rc=3, typed code 转记): freshness 照常; 整体 rc=1
    proc = _run_refresh(refresh_repo, {
        "V3R_FAIL_STAGE": "lhb_fetch_dummy", "V3R_FAIL_RC": "3",
        "V3R_FAIL_STDOUT": '{"ok": false, "code": "lhb_api_failed"}',
    })
    assert proc.returncode == 1, proc.stdout + proc.stderr
    records = _history(refresh_repo)
    lhb = next(r for r in records if r["stage"] == "lhb")
    assert lhb["rc"] == 3
    assert lhb["detail"] == "lhb_api_failed"
    # R232 Op1: flow_backfill 与 court_build/freshness 在 lhb 失败后照常执行
    assert [r["stage"] for r in records] == [
        "bars", "flow_backfill", "lhb", "court_build", "freshness",
    ]


def test_refresh_flow_backfill_failure_recorded_without_aborting(refresh_repo: Path) -> None:
    # R232 Op1: flow_backfill 失败 (超窗类型化拒绝 rc=2) — 后续阶段照常, 整体 rc=1
    proc = _run_refresh(refresh_repo, {
        "V3R_FAIL_STAGE": "flow_backfill_dummy", "V3R_FAIL_RC": "2",
        "V3R_FAIL_STDOUT": '{"ok": false, "code": "plan_window_exceeds_cap"}',
    })
    assert proc.returncode == 1, proc.stdout + proc.stderr
    records = _history(refresh_repo)
    flow = next(r for r in records if r["stage"] == "flow_backfill")
    assert flow["rc"] == 2
    assert flow["detail"] == "plan_window_exceeds_cap"
    assert [r["stage"] for r in records] == [
        "bars", "flow_backfill", "lhb", "court_build", "freshness",
    ]
    assert [r["stage"] for r in records if r["stage"] != "flow_backfill"] == [
        "bars", "lhb", "court_build", "freshness",
    ]


def test_refresh_preflight_failure_exits_97_zero_stages(refresh_repo: Path) -> None:
    proc = _run_refresh(refresh_repo, {"V3R_PREFLIGHT_FAIL": "1"})
    assert proc.returncode == 97
    records = _history(refresh_repo)
    assert len(records) == 1
    assert records[0]["detail"] == "interpreter_unavailable"
    assert not (refresh_repo / "stub_invocations.jsonl").exists()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))


# ---- R73: freshness court 数据集携带 regime 漂移状态 ----

def test_freshness_court_regime_drift_disclosed(tmp_path: Path) -> None:
    """无 manifest → checked=False 如实未知; 有 manifest+修订 → drift=True 响亮。"""
    cal = _build_world(tmp_path, with_lhb=True)
    report = check_freshness(repo_root=tmp_path, calendar_path=cal, today="20260106")
    court_row = [r for r in report["datasets"] if r["dataset"] == "court"][0]
    assert court_row["regime_drift"] == {"checked": False, "drift": False,
                                         "changed_sessions": []}

    manifest = (tmp_path / "data/research/btst_court/event_tables/manifest_v1.json")
    manifest.write_text(json.dumps({"regime_window": {"20260105": "crisis"}}),
                        encoding="utf-8")
    report = check_freshness(repo_root=tmp_path, calendar_path=cal,
                             today="20260106",
                             regime_history={"20260105": "normal"})
    court_row = [r for r in report["datasets"] if r["dataset"] == "court"][0]
    assert court_row["regime_drift"]["drift"] is True
    assert court_row["regime_drift"]["changed_sessions"] == [
        {"session": "20260105", "manifest": "crisis", "current": "normal"}]


# ---- R73 Op3: freshness 对损坏 manifest 降级不崩 (仪表可用性) ----

def test_freshness_court_corrupt_manifest_degrades_loud(tmp_path: Path, caplog) -> None:
    """manifest 损坏 JSON → 仪表正常输出, court 行 checked=False + WARNING (不裸崩)。"""
    import logging

    cal = _build_world(tmp_path, with_lhb=True)
    manifest = (tmp_path / "data/research/btst_court/event_tables/manifest_v1.json")
    manifest.write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        report = check_freshness(repo_root=tmp_path, calendar_path=cal, today="20260106")
    court_row = [r for r in report["datasets"] if r["dataset"] == "court"][0]
    assert court_row["regime_drift"] == {"checked": False, "drift": False,
                                         "changed_sessions": []}
    assert any("manifest" in r.message for r in caplog.records)


# ---- R234 Op1: lhb 空 marker 永久孔家族 (sentinel 数据感知 + fetcher frontier 复探) ----

from fetch_lhb_daily import LHB_MARKER_BYTES, is_lhb_marker_file  # noqa: E402


def _write_real_lhb(cache: Path, session: str) -> None:
    _lhb_frame(session).to_csv(cache / f"{session}.csv", index=False)


def _write_marker_lhb(cache: Path, session: str) -> None:
    (cache / f"{session}.csv").write_bytes(LHB_MARKER_BYTES)


def test_freshness_lhb_marker_is_not_fresh(tmp_path: Path) -> None:
    # 表头空 marker 顶替真数据 = 门静默绿的缺陷形态: marker@expected 必须
    # 不算鲜, latest 回溯到最近真实数据日 → stale 响亮
    cal = _build_world(tmp_path, with_lhb=False)
    lhb = tmp_path / "data/lhb_cache"
    lhb.mkdir(parents=True)
    _write_real_lhb(lhb, "20260103")
    _write_marker_lhb(lhb, "20260105")
    report = check_freshness(repo_root=tmp_path, calendar_path=cal, today="20260106")
    row = report["datasets"][1]
    assert row["dataset"] == "lhb"
    assert row["latest"] == "20260103"
    assert row["stale"] is True


def test_freshness_lhb_all_markers_is_stale(tmp_path: Path) -> None:
    # 全 marker 世界: 无任何真实数据 → latest=None → stale (绝不因文件存在而绿)
    cal = _build_world(tmp_path, with_lhb=False)
    lhb = tmp_path / "data/lhb_cache"
    lhb.mkdir(parents=True)
    _write_marker_lhb(lhb, "20260103")
    _write_marker_lhb(lhb, "20260105")
    report = check_freshness(repo_root=tmp_path, calendar_path=cal, today="20260106")
    row = report["datasets"][1]
    assert row["latest"] is None
    assert row["stale"] is True


def test_freshness_lhb_marker_behind_real_data_is_fresh(tmp_path: Path) -> None:
    # marker 落在更晚真实数据之后 = 已定居的历史空洞: latest=真实数据日,
    # 门按真实覆盖判鲜 (数据语义, 非文件名字典序)
    cal = _build_world(tmp_path, with_lhb=False)
    lhb = tmp_path / "data/lhb_cache"
    lhb.mkdir(parents=True)
    _write_marker_lhb(lhb, "20260103")
    _write_real_lhb(lhb, "20260105")
    report = check_freshness(repo_root=tmp_path, calendar_path=cal, today="20260106")
    row = report["datasets"][1]
    assert row["latest"] == "20260105"
    assert row["stale"] is False


def test_freshness_bars_semantics_ignores_marker_concept(tmp_path: Path) -> None:
    # bars 逐会话语义逐字节不变: 文件内容形态 (哪怕仅表头) 不参与判定 —
    # bars 无 marker 形态, 数据感知是 lhb 专属
    cal = _build_world(tmp_path, with_lhb=False)
    (tmp_path / "data/research/btst_court/raw/daily").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data/research/btst_court/raw/daily/daily_20260105.csv").write_bytes(
        LHB_MARKER_BYTES)
    report = check_freshness(repo_root=tmp_path, calendar_path=cal, today="20260106")
    row = report["datasets"][0]
    assert row["dataset"] == "bars"
    assert row["latest"] == "20260105"
    assert row["stale"] is False


def test_run_fetch_frontier_marker_reprobed_and_lands(tmp_path: Path) -> None:
    # frontier marker (已尝试但无数据) 必须被复探: 发布晚到时数据落地,
    # 真实文件替换 marker — 修复『marker=终态』的永久缺失形态
    cal = _write_calendar(tmp_path, CAL)
    cache = tmp_path / "lhb_cache"
    cache.mkdir()
    _write_real_lhb(cache, "20260101")
    _write_marker_lhb(cache, "20260102")
    calls: list[str] = []

    def fetch_fn(session: str):
        calls.append(session)
        return _lhb_frame(session)

    summary = run_fetch(cache_dir=cache, calendar_path=cal, today="20260105",
                        fetch_fn=fetch_fn, rate_sleep=0)
    # 缺集 = 02 (marker 复探) + 03 (真实缺口); 01 真实数据零调用; 05 超出期望
    assert calls == ["20260102", "20260103"]
    assert summary["fetched"] == ["20260102", "20260103"]
    assert not is_lhb_marker_file(cache / "20260102.csv")
    assert (cache / "20260102.csv").read_text().startswith("trade_date,ts_code,exalter")


def test_run_fetch_frontier_marker_still_empty_rewrites_and_discloses(tmp_path: Path) -> None:
    # 复探仍空 → marker 字节原样重写 (已尝试标记刷新) + empty_days 如实披露,
    # 次夜继续复探 — 不再永久钉死
    cal = _write_calendar(tmp_path, CAL)
    cache = tmp_path / "lhb_cache"
    cache.mkdir()
    _write_real_lhb(cache, "20260101")
    _write_marker_lhb(cache, "20260102")
    calls: list[str] = []

    def fetch_fn(session: str):
        calls.append(session)
        return None

    summary = run_fetch(cache_dir=cache, calendar_path=cal, today="20260103",
                        fetch_fn=fetch_fn, rate_sleep=0)
    # expected = T-1 = 0102, 缺集恰为该 frontier marker 本体
    assert calls == ["20260102"]
    assert summary["empty_days"] == ["20260102"]
    assert (cache / "20260102.csv").read_bytes() == LHB_MARKER_BYTES


def test_lhb_marker_bytes_golden_is_pinned_constant_format() -> None:
    # marker 字节硬编码 golden (R234 Op2 探针 M11 判死依据): 单一来源常量
    # 自身漂移、或未来写面统一到常量后与常量一起漂移时, 本钉是唯一不随
    # 常量走的独立锚 — 生产旧 marker (恰等本字节) 永远可被识别
    assert LHB_MARKER_BYTES == (
        b"trade_date,ts_code,exalter,buy,buy_rate,"
        b"sell,sell_rate,net_buy,side,reason\n"
    )
