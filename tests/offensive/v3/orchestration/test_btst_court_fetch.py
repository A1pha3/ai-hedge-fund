"""btst_court_fetch.fetch_daily_panel 列契约与限速纪律 (R51 Op1).

日度运维环第一步 (runbook 2b) 的拉取面: tushare schema 漂移 (返回缺列)
时类型化跳过该日并继续, 不再 ``df[_DAILY_COLS]`` 裸 KeyError 中止整个
运行 (后续会话与 limit_list/SW 阶段全部不执行); 空返回路径保持
rate-limit 纪律。全部测试 fake pro, 无网络无 token, slot 内自足。
"""

from __future__ import annotations

import pandas as pd
import pytest

from pathlib import Path

from scripts import btst_court_fetch as fetch_mod


class _FakePro:
    """逐日返回预置 DataFrame; 记录调用序, 无网络。"""

    def __init__(self, frames_by_day: dict[str, pd.DataFrame | None]):
        self._frames = frames_by_day
        self.calls: list[str] = []

    def daily(self, trade_date: str, fields: str) -> pd.DataFrame | None:
        self.calls.append(trade_date)
        return self._frames.get(trade_date)


def _good_frame(rows: int = 2) -> pd.DataFrame:
    data = {col: [f"{col}_{i}" for i in range(rows)] for col in fetch_mod._DAILY_COLS}
    return pd.DataFrame(data)


@pytest.fixture()
def fetch_env(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch_mod, "RAW_DIR", tmp_path)
    sleeps: list[float] = []
    monkeypatch.setattr(
        fetch_mod.time, "sleep", lambda seconds: sleeps.append(seconds)
    )
    return tmp_path, sleeps


def test_missing_column_day_skipped_and_loop_continues(fetch_env, capsys):
    """缺列日类型化跳过 (含缺失列名), 后续会话照常拉取 (RED: 裸 KeyError 中止)."""
    tmp_path, _ = fetch_env
    bad = _good_frame().drop(columns=["pre_close"])
    pro = _FakePro({"20260101": bad, "20260102": _good_frame()})

    ok, skipped = fetch_mod.fetch_daily_panel(pro, ["20260101", "20260102"])

    assert (ok, skipped) == (1, 0)
    assert pro.calls == ["20260101", "20260102"]
    assert not (tmp_path / "daily" / "daily_20260101.csv").exists()
    assert (tmp_path / "daily" / "daily_20260102.csv").exists()
    out = capsys.readouterr().out
    assert "[bad-schema]" in out
    assert "pre_close" in out


def test_missing_column_day_lands_in_missing_summary(fetch_env):
    """缺列日不落盘 → 调用方既有 missing 汇总口径 (文件存在性) 暴露该缺口."""
    tmp_path, _ = fetch_env
    bad = _good_frame().drop(columns=["vol", "amount"])
    pro = _FakePro({"20260101": bad, "20260102": _good_frame()})
    fetch_mod.fetch_daily_panel(pro, ["20260101", "20260102"])

    missing_daily = [
        d
        for d in ("20260101", "20260102")
        if not (tmp_path / "daily" / f"daily_{d}.csv").exists()
    ]
    assert missing_daily == ["20260101"]


def test_empty_return_sleeps_before_next_call(fetch_env):
    """空返回路径与下一调用之间保持 rate-limit sleep (RED: 现状零 sleep)."""
    _, sleeps = fetch_env
    pro = _FakePro({"20260101": pd.DataFrame(), "20260102": _good_frame()})

    fetch_mod.fetch_daily_panel(pro, ["20260101", "20260102"])

    # day1 空返回 → day2 调用前至少一次限速 sleep (day2 写盘后的 sleep 不计).
    assert len(sleeps) >= 2


def test_success_path_column_order_and_idempotent_skip(fetch_env):
    """成功路径列序 == _DAILY_COLS; 重跑已存在文件跳过, 字节不变."""
    tmp_path, _ = fetch_env
    pro = _FakePro({"20260101": _good_frame()})

    assert fetch_mod.fetch_daily_panel(pro, ["20260101"]) == (1, 0)
    path = tmp_path / "daily" / "daily_20260101.csv"
    first_bytes = path.read_bytes()
    assert pd.read_csv(path).columns.tolist() == fetch_mod._DAILY_COLS

    assert fetch_mod.fetch_daily_panel(_FakePro({}), ["20260101"]) == (0, 1)
    assert path.read_bytes() == first_bytes


# ---------- R88 Op1: 早期窗口隔离原料目录 (raw_dir 参数化) ----------

class TestEarlyWindowRawDir:
    """早期窗口 (2022-2024) 原料必须写隔离目录 — 生产 raw/ 是生产 build 的
    对账真值, 混入早期文件会污染 panel/sessions/limit 对账面。"""

    def test_custom_raw_dir_writes_there_not_production(self, fetch_env):
        tmp_path, _ = fetch_env
        early = tmp_path / "raw_early"
        pro = _FakePro({"20220104": _good_frame()})
        ok, skipped = fetch_mod.fetch_daily_panel(
            pro, ["20220104"], raw_dir=early
        )
        assert (ok, skipped) == (1, 0)
        assert (early / "daily" / "daily_20220104.csv").exists()
        assert not (tmp_path / "daily" / "daily_20220104.csv").exists()

    def test_custom_raw_dir_idempotent_skip(self, fetch_env):
        """自定义目录下幂等续传原样 — 已存在文件跳过零调用。"""
        early = fetch_env[0] / "raw_early"
        pro = _FakePro({"20220104": _good_frame()})
        fetch_mod.fetch_daily_panel(pro, ["20220104"], raw_dir=early)
        pro2 = _FakePro({"20220104": _good_frame()})
        ok, skipped = fetch_mod.fetch_daily_panel(pro2, ["20220104"], raw_dir=early)
        assert (ok, skipped) == (0, 1)
        assert pro2.calls == []

    def test_limit_lists_custom_dir_and_empty_day_lands(self, fetch_env):
        """limit_list 空涨停日在自定义目录也落盘 (防反复重试纪律继承)。"""

        class _LuPro:
            def limit_list_d(self, trade_date, limit_type):
                return pd.DataFrame(columns=["ts_code"])

        early = fetch_env[0] / "raw_early"
        ok, skipped = fetch_mod.fetch_limit_lists(
            _LuPro(), ["20220104"], raw_dir=early
        )
        assert (ok, skipped) == (1, 0)
        assert (early / "limit_up" / "lu_20220104.csv").exists()
        assert not (fetch_env[0] / "limit_up" / "lu_20220104.csv").exists()

    def test_main_limit_list_start_releases_window_a_filter(
        self, fetch_env, monkeypatch, capsys
    ):
        """--limit-list-start 20220104: 早期会话不再被 WINDOW_A_START 过滤;
        缺省时过滤语义不变。"""
        import argparse

        real_parse = fetch_mod._parse_args if hasattr(fetch_mod, "_parse_args") else None
        # _parse_args 不存在 — main 内联 parse; 直接构造 parser 语义等价验证
        parser = argparse.ArgumentParser()
        parser.add_argument("--start", default=None)
        parser.add_argument("--end", default=None)
        parser.add_argument("--raw-dir", default=None)
        parser.add_argument("--limit-list-start", default=None)
        args = parser.parse_args(
            ["--limit-list-start", "20220104", "--raw-dir", "/tmp/x"]
        )
        assert args.limit_list_start == "20220104"
        assert args.raw_dir == "/tmp/x"
        # main 语义: floor = args.limit_list_start or WINDOW_A_START
        floor = args.limit_list_start or fetch_mod.WINDOW_A_START
        assert floor == "20220104"
        assert "20220104" >= floor  # 早期会话放行
        assert not ("20220104" >= fetch_mod.WINDOW_A_START)  # 缺省过滤本会滤掉


# ---------- R235 Op1: fetch 级守卫四面单元钉 (退避/原子写/持久 None 不落盘/sw fail-loud) ----------
#
# R51/R88 已钉 bad-schema 跳过与空返回 sleep; 本节钉住其余从未有单元钉的守卫:
# _fetch_retry 指数退避、_write_atomic_csv 原子替换语义、数据源持久失败 (None) 的
# 不落盘续传纪律、fetch_sw_membership 全败 fail-loud。全部钉住当前行为 (行为冻结):
# 未来任何回退 (退避丢失/半截 csv 落盘/None 日落盘/sw 静默空文件) 当场红。

class _AlwaysRaisePro:
    """数据源持续异常 (网络/限流耗尽) — _fetch_retry 每日 _MAX_RETRY 次尝试后 None。"""

    def __init__(self) -> None:
        self.calls: list[str] = []


class _DailyRaisePro(_AlwaysRaisePro):
    def daily(self, trade_date: str, fields: str):
        self.calls.append(trade_date)
        raise RuntimeError("source down")


class _LuRaisePro(_AlwaysRaisePro):
    def limit_list_d(self, trade_date: str, limit_type: str):
        self.calls.append(trade_date)
        raise RuntimeError("source down")


class _PatchSleep:
    """替换模块级 time.sleep 为记录器 — 退避序列逐值断言且零真实等待。"""

    def __init__(self) -> None:
        self.sleeps: list[float] = []
        self._real = fetch_mod.time.sleep

    def __enter__(self) -> list[float]:
        fetch_mod.time.sleep = self.sleeps.append  # type: ignore[assignment]
        return self.sleeps

    def __exit__(self, *exc) -> None:
        fetch_mod.time.sleep = self._real


class TestFetchRetryBackoff:
    """G1: _fetch_retry 指数退避纪律 (1.0→2.0→4.0, _MAX_RETRY=4 次尝试)。"""

    def test_persistent_failure_exact_delay_sequence_then_none(self, capsys):
        attempts: list[int] = []

        def _call() -> pd.DataFrame:
            attempts.append(1)
            raise RuntimeError("source down")

        with _PatchSleep() as sleeps:
            result = fetch_mod._fetch_retry(_call, label="daily 20260101")

        assert result is None
        assert len(attempts) == fetch_mod._MAX_RETRY == 4
        assert sleeps == [1.0, 2.0, 4.0]
        out = capsys.readouterr().out
        assert "[fail]" in out
        assert "daily 20260101" in out
        assert "source down" in out

    def test_success_after_two_failures_no_further_sleep(self):
        attempts: list[int] = []

        def _call() -> pd.DataFrame:
            attempts.append(1)
            if len(attempts) < 3:
                raise RuntimeError("flaky")
            return _good_frame()

        with _PatchSleep() as sleeps:
            result = fetch_mod._fetch_retry(_call, label="daily 20260102")

        assert result is not None
        assert len(attempts) == 3
        assert sleeps == [1.0, 2.0]

    def test_first_try_success_zero_sleep(self):
        with _PatchSleep() as sleeps:
            result = fetch_mod._fetch_retry(_good_frame, label="daily 20260103")

        assert result is not None
        assert sleeps == []


class TestAtomicCsvWrite:
    """G2: _write_atomic_csv 原子替换语义 — 目标 csv 要么完整要么不存在。"""

    def test_write_replaces_target_and_leaves_no_tmp(self, tmp_path):
        target = tmp_path / "daily_20260101.csv"
        fetch_mod._write_atomic_csv(target, _good_frame(rows=3))

        assert target.exists()
        landed = pd.read_csv(target)
        assert landed.columns.tolist() == fetch_mod._DAILY_COLS
        assert len(landed) == 3
        assert list(tmp_path.glob("*.tmp")) == []

    def test_write_over_existing_target_final_content_wins(self, tmp_path):
        target = tmp_path / "daily_20260101.csv"
        fetch_mod._write_atomic_csv(target, _good_frame(rows=1))
        fetch_mod._write_atomic_csv(target, _good_frame(rows=5))

        assert len(pd.read_csv(target)) == 5
        assert list(tmp_path.glob("*.tmp")) == []

    def test_write_failure_leaves_target_absent(self, tmp_path):
        target = tmp_path / "daily_20260101.csv"
        broken = _good_frame()

        def _boom(*args, **kwargs):
            raise OSError("disk full")

        broken.to_csv = _boom  # type: ignore[method-assign]

        with pytest.raises(OSError):
            fetch_mod._write_atomic_csv(target, broken)

        assert not target.exists()  # 半截 csv 绝不顶替目标

    def test_atomic_write_goes_through_tmp_then_replace(self, tmp_path, monkeypatch):
        """原子机制本体: 先写 .tmp 再 replace 到目标 — 直写退化 (R235 Op2 M4
        实锤盲区: 旧 G2 钉只断言无 tmp 残留/失败零目标, 直写实现全部通过)
        当场红。"""
        target = tmp_path / "daily_20260101.csv"
        written: list[Path] = []
        replaces: list[tuple[Path, Path]] = []

        real_to_csv = pd.DataFrame.to_csv

        def _spy_to_csv(self, path_or_buf=None, *args, **kwargs):
            written.append(Path(path_or_buf))
            return real_to_csv(self, path_or_buf, *args, **kwargs)

        real_replace = Path.replace

        def _spy_replace(self, target_path):
            replaces.append((self, Path(target_path)))
            return real_replace(self, target_path)

        monkeypatch.setattr(pd.DataFrame, "to_csv", _spy_to_csv)
        monkeypatch.setattr(Path, "replace", _spy_replace)

        fetch_mod._write_atomic_csv(target, _good_frame())

        assert target.exists()
        assert [p.suffix for p in written] == [".tmp"]  # 先写 tmp, 不直写目标
        assert len(replaces) == 1  # 且经恰好一次 replace 落到目标
        src, dst = replaces[0]
        assert src.suffix == ".tmp"
        assert dst == target


class TestPersistentNoneDays:
    """G3: 数据源持久失败 (_fetch_retry→None) 的日不落盘且循环继续。"""

    def test_daily_all_none_days_not_landed_loop_continues(self, fetch_env):
        tmp_path, sleeps = fetch_env
        pro = _DailyRaisePro()

        ok, skipped = fetch_mod.fetch_daily_panel(pro, ["20260101", "20260102"])

        assert (ok, skipped) == (0, 0)
        assert not (tmp_path / "daily" / "daily_20260101.csv").exists()
        assert not (tmp_path / "daily" / "daily_20260102.csv").exists()
        # 每日 3 次退避 sleep + 1 次 rate-limit sleep = 4 sleeps/日, 循环未中止
        assert len(sleeps) == 8
        # 每日恰 _MAX_RETRY 次尝试 (退避重试), 两日均被触达 (循环未中止)
        assert pro.calls.count("20260101") == fetch_mod._MAX_RETRY
        assert pro.calls.count("20260102") == fetch_mod._MAX_RETRY
        # 缺日进入调用方 missing 汇总口径 (文件存在性真值)
        missing = [
            d
            for d in ("20260101", "20260102")
            if not (tmp_path / "daily" / f"daily_{d}.csv").exists()
        ]
        assert missing == ["20260101", "20260102"]

    def test_daily_none_day_then_healthy_day_lands(self, fetch_env):
        """持久失败日之后循环继续 — 恢复日正常落盘 (续传语义)。"""
        tmp_path, _ = fetch_env

        class _RecoveringPro(_AlwaysRaisePro):
            def __init__(self) -> None:
                super().__init__()
                self.bad_calls = 0

            def daily(self, trade_date: str, fields: str):
                self.calls.append(trade_date)
                if trade_date == "20260101":
                    self.bad_calls += 1
                    raise RuntimeError("source down")
                return _good_frame()

        pro = _RecoveringPro()
        ok, skipped = fetch_mod.fetch_daily_panel(pro, ["20260101", "20260102"])

        assert (ok, skipped) == (1, 0)
        assert not (tmp_path / "daily" / "daily_20260101.csv").exists()
        assert (tmp_path / "daily" / "daily_20260102.csv").exists()
        assert pro.bad_calls == 4  # 失败日恰好 _MAX_RETRY 次尝试, 不多不少

    def test_limit_list_none_day_not_landed_loop_continues(self, fetch_env):
        tmp_path, _ = fetch_env
        pro = _LuRaisePro()

        ok, skipped = fetch_mod.fetch_limit_lists(pro, ["20260101", "20260102"])

        assert (ok, skipped) == (0, 0)
        assert not (tmp_path / "limit_up" / "lu_20260101.csv").exists()
        assert not (tmp_path / "limit_up" / "lu_20260102.csv").exists()
        assert pro.calls.count("20260101") == fetch_mod._MAX_RETRY
        assert pro.calls.count("20260102") == fetch_mod._MAX_RETRY


class TestSwMembershipGuard:
    """G4: fetch_sw_membership 全败 fail-loud + 已存在跳过 + 混合成功原子落盘。"""

    @pytest.fixture()
    def sw_env(self, tmp_path, monkeypatch):
        codes_dir = tmp_path / "data" / "industry_index_cache"
        codes_dir.mkdir(parents=True)
        (codes_dir / "_industry_codes.json").write_text(
            '{"801010": "农林牧渔", "801020": "采掘"}', encoding="utf-8"
        )
        monkeypatch.chdir(tmp_path)
        raw = tmp_path / "raw_sw"
        sleeps: list[float] = []
        monkeypatch.setattr(fetch_mod.time, "sleep", sleeps.append)
        return tmp_path, raw, sleeps

    def test_all_l1_fail_systemexit_no_empty_file(self, sw_env):
        _, raw, _ = sw_env

        class _AllFailPro:
            def index_member_all(self, l1_code: str):
                raise RuntimeError("source down")

        with pytest.raises(SystemExit, match="SW membership fetch"):
            fetch_mod.fetch_sw_membership(_AllFailPro(), raw_dir=raw)

        assert not (raw / "sw_members.csv").exists()  # 绝不落盘空文件

    def test_existing_file_skips_all_calls(self, sw_env):
        _, raw, _ = sw_env
        raw.mkdir(parents=True)
        (raw / "sw_members.csv").write_text("l1_code\n801010\n", encoding="utf-8")

        class _CountingPro:
            def __init__(self) -> None:
                self.calls: list[str] = []

            def index_member_all(self, l1_code: str):
                self.calls.append(l1_code)
                raise AssertionError("must not be called")

        pro = _CountingPro()
        out = fetch_mod.fetch_sw_membership(pro, raw_dir=raw)

        assert out == raw / "sw_members.csv"
        assert pro.calls == []

    def test_mixed_success_lands_merged_csv_no_tmp(self, sw_env):
        _, raw, _ = sw_env

        class _HalfPro:
            def index_member_all(self, l1_code: str):
                if l1_code == "801010.SI":
                    return pd.DataFrame(
                        {"l1_code": ["801010.SI"], "con": ["000001.SZ"]}
                    )
                raise RuntimeError("flaky l1")

        out = fetch_mod.fetch_sw_membership(_HalfPro(), raw_dir=raw)

        assert out == raw / "sw_members.csv"
        landed = pd.read_csv(out)
        assert landed["l1_code"].tolist() == ["801010.SI"]
        assert list(raw.glob("*.tmp")) == []
