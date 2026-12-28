"""測試共用設定：用 httpx.MockTransport 把官方網址對應到 tests/fixtures/ 的範例回應。

完全不連網路。fixtures 是依公開格式手工整理的虛構資料（見 tests/fixtures/README.md）。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Callable

import httpx
import pytest

from tw_stock_mcp.config import TAIPEI_TZ, Settings
from tw_stock_mcp.services import TwStockService

FIXTURES = Path(__file__).parent / "fixtures"
FIXED_NOW = datetime(2026, 9, 24, 20, 0, 0, tzinfo=TAIPEI_TZ)  # 測試中的「現在」：2026-09-24（四）20:00


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def fixture_json(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


TWSE_NODATA = {"stat": "很抱歉，沒有符合條件的資料!"}


def _json(obj, status: int = 200) -> httpx.Response:
    return httpx.Response(status, content=json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                          headers={"content-type": "application/json; charset=utf-8"})


def _file(name: str, ctype: str = "application/json; charset=utf-8") -> httpx.Response:
    return httpx.Response(200, content=fixture_bytes(name), headers={"content-type": ctype})


class FixtureRouter:
    """依 host + path + query 回傳對應的 fixture。overrides 可模擬錯誤（例如 403）。"""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.overrides: dict[tuple[str, str], Callable[[httpx.Request], httpx.Response]] = {}

    def fail(self, host: str, path: str, status: int) -> None:
        self.overrides[(host, path)] = lambda req: httpx.Response(status, text=f"error {status}")

    def count(self, host: str, path_prefix: str = "") -> int:
        return sum(1 for r in self.requests if r.url.host == host and r.url.path.startswith(path_prefix))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host, path, q = request.url.host, request.url.path, request.url.params
        if (host, path) in self.overrides:
            return self.overrides[(host, path)](request)

        if host == "www.twse.com.tw":
            if path == "/rwd/zh/afterTrading/STOCK_DAY":
                name = f"twse_stock_day_{q.get('stockNo')}_{q.get('date', '')[:6]}.json"
                return _file(name) if (FIXTURES / name).exists() else _json(TWSE_NODATA)
            if path == "/rwd/zh/fund/T86":
                name = f"twse_t86_{q.get('date')}.json"
                return _file(name) if (FIXTURES / name).exists() else _json(TWSE_NODATA)
            if path == "/rwd/zh/afterTrading/FMTQIK":
                name = f"twse_fmtqik_{q.get('date', '')[:6]}.json"
                return _file(name) if (FIXTURES / name).exists() else _json(TWSE_NODATA)
            if path == "/rwd/zh/fund/BFI82U":
                name = f"twse_bfi82u_{q.get('dayDate')}.json"
                return _file(name) if (FIXTURES / name).exists() else _json(TWSE_NODATA)

        if host == "openapi.twse.com.tw":
            if path == "/v1/opendata/t187ap05_L":
                return _file("twse_openapi_t187ap05_L.json")
            if path == "/v1/opendata/t187ap04_L":
                return _file("twse_openapi_t187ap04_L.json")

        if host == "www.tpex.org.tw":
            if path == "/openapi/v1/mopsfin_t187ap04_O":
                return _file("tpex_openapi_announcements.json")
            if path == "/www/zh-tw/afterTrading/tradingStock":
                if q.get("code") == "5555" and q.get("date") == "2026/09/01":
                    return _file("tpex_trading_5555_202609_new.json")
                if q.get("code") == "5555" and q.get("date") == "2026/08/01":
                    return httpx.Response(404, text="not found")  # 模擬新版端點失敗 → 改用舊版
                return _file("tpex_nodata_new.json")
            if path == "/web/stock/aftertrading/daily_trading_info/st43_result.php":
                if q.get("stkno") == "5555" and q.get("d") == "115/08":
                    return _file("tpex_trading_5555_202608_old.json")
                return _json({"aaData": [], "iTotalRecords": 0})
            if path == "/www/zh-tw/insti/dailyTrade":
                name = f"tpex_insti_{q.get('date', '').replace('/', '')}_new.json"
                return _file(name) if (FIXTURES / name).exists() else _file("tpex_nodata_new.json")

        if host == "mopsov.twse.com.tw" and path.startswith("/nas/t21/"):
            name = "mops_" + path.rsplit("/", 1)[-1].replace("_0.html", ".html")
            mkt = path.split("/")[3]
            name = name.replace("mops_t21sc03_", f"mops_t21sc03_{mkt}_")
            if (FIXTURES / name).exists():
                return _file(name, "text/html")  # 不帶 charset，靠 <meta charset=big5> 解碼
            return httpx.Response(200, content="<html><body>查無資料</body></html>".encode("cp950"),
                                  headers={"content-type": "text/html"})

        return httpx.Response(404, text=f"no fixture for {request.url}")


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def router() -> FixtureRouter:
    return FixtureRouter()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        min_intervals={k: 0.0 for k in ("twse", "twse_openapi", "tpex", "tpex_openapi", "mops")},
        max_retries=1,
        backoff_base_seconds=0.0,
        time_budget_seconds=60.0,
    )


async def _no_sleep(_: float) -> None:
    return None


@pytest.fixture
async def service(settings: Settings, router: FixtureRouter):
    svc = TwStockService.create(settings, transport=httpx.MockTransport(router), now=lambda: FIXED_NOW, sleep=_no_sleep)
    yield svc
    await svc.aclose()
