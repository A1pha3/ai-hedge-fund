"""RedisCache 不得在构造时联网（CLI --help 导入期不再打印连接警告）。"""

from __future__ import annotations

import src.data.enhanced_cache as enhanced_cache


def _fake_redis(calls: list[dict], *, fail: bool = False):
    class FakeRedis:
        def __init__(self, **kwargs):
            calls.append(kwargs)

        def ping(self):
            if fail:
                raise ConnectionError("redis unavailable")
            return True

    return FakeRedis


def test_redis_cache_connects_lazily_and_only_once(monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(enhanced_cache, "REDIS_AVAILABLE", True)
    monkeypatch.setattr(enhanced_cache.redis, "Redis", _fake_redis(calls))

    cache = enhanced_cache.RedisCache(host="example.invalid", port=6399, db=2)

    assert calls == [], "构造缓存对象时不应联网"
    assert cache.is_available() is True
    assert len(calls) == 1
    assert calls[0]["host"] == "example.invalid"
    assert calls[0]["port"] == 6399
    assert calls[0]["db"] == 2

    # 后续读取复用同一个判定结果，不再重复 ping / 打印警告。
    assert cache.is_available() is True
    assert len(calls) == 1


def test_redis_cache_failed_connect_is_cached(monkeypatch, caplog):
    calls: list[dict] = []
    monkeypatch.setattr(enhanced_cache, "REDIS_AVAILABLE", True)
    monkeypatch.setattr(
        enhanced_cache.redis, "Redis", _fake_redis(calls, fail=True)
    )

    cache = enhanced_cache.RedisCache()
    assert calls == []
    with caplog.at_level("WARNING", logger=enhanced_cache.logger.name):
        assert cache.is_available() is False
        assert cache.is_available() is False

    assert len(calls) == 1
    warnings = [r for r in caplog.records if "Redis connection failed" in r.message]
    assert len(warnings) == 1
