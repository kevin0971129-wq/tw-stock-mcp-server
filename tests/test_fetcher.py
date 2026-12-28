"""HTTP 抓取層：快取、重試、錯誤訊息、限速。"""

import httpx
import pytest

from tw_stock_mcp.cache import Cache
from tw_stock_mcp.config import Settings
from tw_stock_mcp.errors import DataSourceError
from tw_stock_mcp.fetcher import Fetcher

pytestmark = pytest.mark.anyio


class FakeClock:
    def __init__(self):
        self.t = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


def make(tmp_path, handler, **settings_kw):
    s = Settings(data_dir=tmp_path, max_retries=2, backoff_base_seconds=0.5, min_intervals={"twse": 2.0, "tpex": 2.0},
                 **settings_kw)
    clock = FakeClock()
    f = Fetcher(s, Cache(tmp_path / "c.db"), transport=httpx.MockTransport(handler), sleep=clock.sleep,
                monotonic=clock.monotonic)
    return f, clock


async def test_cache_hit_avoids_second_request(tmp_path):
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(200, json={"stat": "OK", "n": len(calls)})

    f, _ = make(tmp_path, handler)
    r1 = await f.get("twse", "https://www.twse.com.tw/x", {"a": "1"}, ttl=60)
    r2 = await f.get("twse", "https://www.twse.com.tw/x", {"a": "1"}, ttl=60)
    assert r1.json()["n"] == 1 and r2.json()["n"] == 1
    assert r2.from_cache and len(calls) == 1
    await f.get("twse", "https://www.twse.com.tw/x", {"a": "2"}, ttl=60)  # 不同參數 → 新請求
    assert len(calls) == 2
    await f.aclose()


async def test_rejected_response_not_cached(tmp_path):
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(200, json={"stat": "很抱歉，沒有符合條件的資料!"})

    f, _ = make(tmp_path, handler)
    ok = lambda r: r.json()["stat"] == "OK"  # noqa: E731
    await f.get("twse", "https://www.twse.com.tw/x", None, ttl=60, accept=ok)
    await f.get("twse", "https://www.twse.com.tw/x", None, ttl=60, accept=ok)
    assert len(calls) == 2


async def test_retry_on_503_then_success(tmp_path):
    seq = [503, 200]

    def handler(req):
        return httpx.Response(seq.pop(0), json={"ok": True})

    f, clock = make(tmp_path, handler)
    r = await f.get("twse", "https://www.twse.com.tw/x", None, ttl=60)
    assert r.status == 200
    assert 0.5 in clock.sleeps  # 退避等待
    assert f.network_requests == 2


async def test_403_is_not_retried_and_message_is_clear(tmp_path):
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(403, text="Forbidden")

    f, _ = make(tmp_path, handler)
    with pytest.raises(DataSourceError) as ei:
        await f.get("tpex", "https://www.tpex.org.tw/y", None, ttl=60)
    assert "TPEx" in str(ei.value) and "403" in str(ei.value)
    assert ei.value.status == 403
    assert len(calls) == 1


async def test_timeout_retries_then_fails(tmp_path):
    def handler(req):
        raise httpx.ReadTimeout("slow", request=req)

    f, _ = make(tmp_path, handler)
    with pytest.raises(DataSourceError, match="逾時.*已重試 2 次"):
        await f.get("twse", "https://www.twse.com.tw/z", None, ttl=60)
    assert f.network_requests == 3


async def test_rate_limit_per_source(tmp_path):
    def handler(req):
        return httpx.Response(200, json={})

    f, clock = make(tmp_path, handler)
    await f.get("twse", "https://www.twse.com.tw/a", None, ttl=60, use_cache=False)
    await f.get("twse", "https://www.twse.com.tw/b", None, ttl=60, use_cache=False)
    assert clock.sleeps == [pytest.approx(2.0)]  # 同來源第二次要等 2 秒
    await f.get("tpex", "https://www.tpex.org.tw/c", None, ttl=60, use_cache=False)
    assert len(clock.sleeps) == 1  # 不同來源各自計時，不用等


async def test_user_agent_is_sent(tmp_path):
    seen = {}

    def handler(req):
        seen["ua"] = req.headers.get("user-agent")
        return httpx.Response(200, json={})

    f, _ = make(tmp_path, handler)
    await f.get("twse", "https://www.twse.com.tw/a", None, ttl=60)
    assert seen["ua"].startswith("Mozilla/5.0")
