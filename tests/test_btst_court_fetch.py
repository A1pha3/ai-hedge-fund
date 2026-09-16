"""btst_court_fetch main() 缺日 fail-loud 语义 (R95 Op8) — fixture 零网络.

钉死: 缺 daily → exit 1 (nightly 历史如实记录); 仅缺 limit_list → rc=0
(floor 语义 + build 兜底, report-only 防误收紧); 全覆盖 → rc=0。

R240 Op1: TestMainWiring 补 main() 接线面 (start/end/raw_dir/floor/披露行),
fixture 捕获扩展向后兼容 (R95 家族不受影响)。
R240 Op2 对抗收口: 13 探针隔离 worktree 实跑全 TEETH 零 SURVIVOR (M1-M9
接线面 9 探针各恰正中 TestMainWiring 预期钉族; M9 str(RAW_DIR) 强制 str 化
由身份 is 检查捕获; time.strftime 机制哨兵对 datetime.now() 重实现类行为
变化敏感 = 有意冻结, 改实现须显式更新本钉); provenance 注记, 测试逻辑零改动。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import btst_court_fetch as fetch_mod  # noqa: E402


SESSIONS = ["20260105", "20260106", "20260107"]


@pytest.fixture
def stubbed(monkeypatch):
    """零网络 stub: _pro + 三个 fetch 函数; 日线按写入集落盘。

    R240 Op1 捕获扩展 (向后兼容): load_sessions 实参 (start, end) 与三个
    fetch 函数收到的 raw_dir 全部落 ``configure.calls`` — R95 家族对这些
    实参的盲区 (stub 无视 start/end/raw_dir) 由 TestMainWiring 消费。
    """
    calls = {}

    def configure(tmp_path, present_daily, present_lu=(), sessions=None):
        raw_dir = tmp_path / "raw"
        (raw_dir / "daily").mkdir(parents=True)
        (raw_dir / "limit_up").mkdir(parents=True)
        for s in present_daily:
            (raw_dir / "daily" / f"daily_{s}.csv").write_text("ts_code\n", encoding="utf-8")
        for s in present_lu:
            (raw_dir / "limit_up" / f"lu_{s}.csv").write_text("ts_code\n", encoding="utf-8")

        def fake_load_sessions(start, end):
            calls["sessions_args"] = (start, end)
            return list(sessions if sessions is not None else SESSIONS)

        def fake_daily(pro, sessions, raw_dir=None):
            calls["daily"] = list(sessions)
            calls["daily_raw_dir"] = raw_dir
            return 0, 0

        def fake_lu(pro, sessions, raw_dir=None):
            calls["lu"] = list(sessions)
            calls["lu_raw_dir"] = raw_dir
            return 0, 0

        def fake_sw(pro, raw_dir=None):
            calls["sw"] = True
            calls["sw_raw_dir"] = raw_dir
            return raw_dir

        monkeypatch.setattr(fetch_mod, "load_sessions", fake_load_sessions)
        monkeypatch.setattr(fetch_mod, "_pro", lambda: object())
        monkeypatch.setattr(fetch_mod, "fetch_daily_panel", fake_daily)
        monkeypatch.setattr(fetch_mod, "fetch_limit_lists", fake_lu)
        monkeypatch.setattr(fetch_mod, "fetch_sw_membership", fake_sw)
        return raw_dir

    configure.calls = calls
    return configure


def _run_main(monkeypatch, raw_dir):
    monkeypatch.setattr(
        "sys.argv",
        ["btst_court_fetch.py", "--raw-dir", str(raw_dir), "--limit-list-start", SESSIONS[0]],
    )
    fetch_mod.main()


class TestFailLoud:
    def test_all_present_rc0(self, tmp_path, monkeypatch, stubbed):
        raw_dir = stubbed(tmp_path, present_daily=SESSIONS, present_lu=SESSIONS)
        _run_main(monkeypatch, raw_dir)  # 不抛 = rc 0

    def test_missing_daily_exits_1(self, tmp_path, monkeypatch, stubbed, capsys):
        raw_dir = stubbed(tmp_path, present_daily=SESSIONS[:2], present_lu=SESSIONS)
        with pytest.raises(SystemExit) as exc:
            _run_main(monkeypatch, raw_dir)
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert "20260107" in out  # 缺失清单披露

    def test_missing_lu_only_still_rc0(self, tmp_path, monkeypatch, stubbed):
        """仅缺 limit_list → rc=0 (report-only 语义钉死, 防误收紧)。"""
        raw_dir = stubbed(tmp_path, present_daily=SESSIONS, present_lu=[])
        _run_main(monkeypatch, raw_dir)  # 不抛 = rc 0

    def test_missing_list_named_first_days(self, tmp_path, monkeypatch, stubbed, capsys):
        raw_dir = stubbed(tmp_path, present_daily=[], present_lu=[])
        with pytest.raises(SystemExit):
            _run_main(monkeypatch, raw_dir)
        out = capsys.readouterr().out
        assert SESSIONS[0] in out and "daily 缺 3 天" in out


class TestMainWiring:
    """main() 接线面钉 (R240 Op1; R237/R239 frontier 候选⑤残余收窄).

    R95 fixture 家族对 load_sessions(start, end) 实参、raw_dir 缺省、floor
    过滤全部无视/未及 — 本节以捕获 stub 经真实 main() 补钉:
    - 显式 --start/--end 透传 load_sessions;
    - 缺省 start = _btst_court_common.PANEL_START (main 内联 from-import,
      调用时刻读 common 模块属性, 故哨兵钉在 common 上)、
      缺省 end = time.strftime("%Y%m%d") (哨兵钉机制本身 — 换实现须显式更新);
    - 缺省 raw_dir = 模块常量 RAW_DIR (R88 只钉函数级参数, main 缺省接线零钉);
    - WINDOW_A_START floor 过滤经真实 main (orchestration 侧
      test_main_limit_list_start_releases_window_a_filter 自注是 parser
      复制品形态弱钉, 本节升为真实 main 直测 — 互补不重复);
    - limit_list 缺日披露行 report-only (R95 只钉 daily 半边)。
    哨兵/身份钉接线语义, 不复制常量值 (常量 golden 在 R236 G4)。
    """

    def test_start_end_flags_pass_through(self, tmp_path, monkeypatch, stubbed):
        raw_dir = stubbed(tmp_path, present_daily=SESSIONS, present_lu=SESSIONS)
        monkeypatch.setattr(
            "sys.argv",
            ["btst_court_fetch.py", "--start", "20250102", "--end", "20250228",
             "--raw-dir", str(raw_dir)],
        )
        fetch_mod.main()
        assert stubbed.calls["sessions_args"] == ("20250102", "20250228")

    def test_default_start_panel_start_end_today(self, tmp_path, monkeypatch, stubbed):
        import _btst_court_common as common

        raw_dir = stubbed(tmp_path, present_daily=SESSIONS, present_lu=SESSIONS)
        monkeypatch.setattr(common, "PANEL_START", "19991231")
        monkeypatch.setattr(fetch_mod.time, "strftime", lambda fmt: "20260917")
        monkeypatch.setattr(
            "sys.argv", ["btst_court_fetch.py", "--raw-dir", str(raw_dir)]
        )
        fetch_mod.main()
        assert stubbed.calls["sessions_args"] == ("19991231", "20260917")

    def test_raw_dir_default_is_module_constant(self, tmp_path, monkeypatch, stubbed):
        raw_dir = stubbed(tmp_path, present_daily=SESSIONS, present_lu=SESSIONS)
        monkeypatch.setattr(fetch_mod, "RAW_DIR", raw_dir)
        monkeypatch.setattr("sys.argv", ["btst_court_fetch.py"])
        fetch_mod.main()
        assert stubbed.calls["daily_raw_dir"] is raw_dir
        assert stubbed.calls["sw_raw_dir"] is raw_dir

    def test_limit_list_floor_filter_default_and_release(
        self, tmp_path, monkeypatch, stubbed
    ):
        straddle = ["20250630", "20250701", "20250702"]
        raw_dir = stubbed(
            tmp_path, present_daily=straddle, present_lu=straddle, sessions=straddle
        )
        monkeypatch.setattr(
            "sys.argv", ["btst_court_fetch.py", "--raw-dir", str(raw_dir)]
        )
        fetch_mod.main()
        # 缺省 floor = WINDOW_A_START (20250701): 边界会话保留, 之前滤除;
        # daily 不受 floor 影响全量。
        assert stubbed.calls["lu"] == ["20250701", "20250702"]
        assert stubbed.calls["daily"] == straddle

        raw_dir2 = stubbed(
            tmp_path / "r2",
            present_daily=straddle,
            present_lu=straddle,
            sessions=straddle,
        )
        monkeypatch.setattr(
            "sys.argv",
            ["btst_court_fetch.py", "--raw-dir", str(raw_dir2),
             "--limit-list-start", "20250101"],
        )
        fetch_mod.main()
        assert stubbed.calls["lu"] == straddle

    def test_limit_list_missing_disclosure_report_only(
        self, tmp_path, monkeypatch, stubbed, capsys
    ):
        raw_dir = stubbed(tmp_path, present_daily=SESSIONS, present_lu=SESSIONS[:2])
        monkeypatch.setattr(
            "sys.argv",
            ["btst_court_fetch.py", "--raw-dir", str(raw_dir),
             "--limit-list-start", SESSIONS[0]],
        )
        fetch_mod.main()  # 不抛 = rc 0 (report-only, 防误收紧 — R95 同款语义)
        out = capsys.readouterr().out
        assert "limit_list 缺 1 天" in out
        assert "daily 缺 0 天" in out
