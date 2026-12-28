"""工具邏輯的端對端測試（假的 HTTP 回應 → 解析 → 指標 → 回傳 JSON）。"""

import httpx
import pytest

from conftest import FIXED_NOW, fixture_bytes
from tw_stock_mcp.errors import DataSourceError, NoDataError
from tw_stock_mcp.indicators import atr_series
from tw_stock_mcp.parsers import parse_mops_revenue_html, parse_openapi_announcements
from tw_stock_mcp.services import TwStockService, _revenue_meets_minimum

pytestmark = pytest.mark.anyio


def assert_no_string_numbers(obj):
    """回傳 JSON 裡的數值欄位不可以是字串（例如 "1,234"）。"""
    numeric_keys = {"open", "high", "low", "close", "volume", "value", "revenue", "yoy_pct", "mom_pct", "atr14",
                    "total_net", "foreign_net", "taiex", "net", "buy", "sell"}
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "units":  # 單位說明文字
                continue
            if k in numeric_keys and not isinstance(v, (dict, list)):
                assert v is None or isinstance(v, (int, float)), f"{k}={v!r} 應為數字"
            assert_no_string_numbers(v)
    elif isinstance(obj, list):
        for v in obj:
            assert_no_string_numbers(v)


# ---------------------------------------------------------------- 股價
async def test_price_history_twse_with_atr(service):
    out = await service.get_price_history("1111", days=20)
    assert out["market"] == "TWSE" and out["name"] == "範例一號"
    assert out["days_returned"] == 20
    data = out["data"]
    assert data[-1]["date"] == "2026-09-24"
    assert all(r["atr14"] is not None for r in data)  # 多抓 14 天，第一筆就有 ATR
    # 與獨立計算的 ATR 一致
    aug = (await service._twse_price_month("1111", 2026, 8))["rows"]
    sep = (await service._twse_price_month("1111", 2026, 9))["rows"]
    expected = atr_series(aug + sep, 14)[-20:]
    assert [r["atr14"] for r in data] == [round(x, 3) for x in expected]
    assert out["summary"]["latest_close"] == data[-1]["close"]
    assert out["incomplete"] is False
    assert_no_string_numbers(out)


async def test_price_history_tpex_autodetect_and_old_endpoint_fallback(service, router):
    out = await service.get_price_history("5555", days=30)
    assert out["market"] == "TPEx"
    assert out["days_returned"] == 30
    assert out["data"][0]["date"].startswith("2026-08")  # 八月資料來自舊版端點（新版回 404）
    assert service.cache.get_market("5555") == "TPEx"


async def test_price_history_unknown_stock(service):
    with pytest.raises(NoDataError, match="TWSE 與 TPEx"):
        await service.get_price_history("9999")


async def test_price_history_source_blocked(service, router):
    router.fail("www.twse.com.tw", "/rwd/zh/afterTrading/STOCK_DAY", 403)
    with pytest.raises(DataSourceError, match="403"):
        await service.get_price_history("1111", market="TWSE")


# ---------------------------------------------------------------- 法人
async def test_institutional_flows_twse(service):
    out = await service.get_institutional_flows("1111", days=3)
    assert [r["date"] for r in out["data"]] == ["2026-09-22", "2026-09-23", "2026-09-24"]
    assert out["summary"]["sum_shares"]["total_net"] == 145000 + 91000 + 223000
    assert out["summary"]["total_net_streak_days"] == 3
    assert_no_string_numbers(out)


async def test_institutional_flows_missing_day_is_null_not_zero(service):
    out = await service.get_institutional_flows("2222", days=3, market="TWSE")
    d23 = next(r for r in out["data"] if r["date"] == "2026-09-23")
    assert d23["in_report"] is False and d23["total_net"] is None
    assert any("in_report=false" in w for w in out["warnings"])


async def test_institutional_flows_tpex(service):
    out = await service.get_institutional_flows("5555", days=3)
    assert out["market"] == "TPEx"
    assert [r["total_net"] for r in out["data"]] == [-26000, -6000, 14000]
    assert out["summary"]["total_net_streak_days"] == 1


# ---------------------------------------------------------------- 大盤
async def test_market_summary(service):
    out = await service.get_market_summary()
    assert out["date"] == "2026-09-24"
    assert isinstance(out["taiex"]["close"], float)
    assert out["institutional"]["total"]["net"] == 10_500_000_000
    assert len(out["recent_days"]) == 5
    assert_no_string_numbers(out)


async def test_market_summary_bfi_failure_is_reported(service, router):
    router.fail("www.twse.com.tw", "/rwd/zh/fund/BFI82U", 403)
    out = await service.get_market_summary()
    assert out["institutional"] is None and out["incomplete"] is True
    assert any("BFI82U" in w and "403" in w for w in out["warnings"])


# ---------------------------------------------------------------- 月營收
async def test_monthly_revenue_twse(service, router):
    out = await service.get_monthly_revenue("1111", months=6)
    assert out["market"] == "TWSE" and out["unit"].startswith("千元")
    assert [r["year_month"] for r in out["data"]] == ["2026-08", "2026-07", "2026-06", "2026-05", "2026-04", "2026-03"]
    assert [r["yoy_pct"] for r in out["data"]] == [35.0, 30.0, 25.0, 20.0, 18.0, 15.0]
    assert out["data"][0]["source"] == "twse_openapi"  # 最新月來自 OpenAPI
    assert out["data"][1]["source"] == "mops"  # 歷史月份來自 MOPS
    m = out["momentum"]
    assert m["yoy_positive_streak"] == 6 and m["streak_may_be_longer"] is True
    assert m["yoy_3m_pct"] == pytest.approx(30.12, abs=0.01)
    assert out["industry"] == "半導體業"
    assert_no_string_numbers(out)


async def test_monthly_revenue_tpex_falls_back_to_mops(service):
    out = await service.get_monthly_revenue("5555", months=3)
    assert out["market"] == "TPEx"
    assert [r["yoy_pct"] for r in out["data"]] == [50.0, 30.0, 20.0]
    assert any("TPEx OpenAPI" in w and "404" in w for w in out["warnings"])


async def test_monthly_revenue_not_found(service):
    with pytest.raises(NoDataError, match="9999"):
        await service.get_monthly_revenue("9999", months=6)


async def test_monthly_revenue_all_sources_down(service, router):
    router.fail("openapi.twse.com.tw", "/v1/opendata/t187ap05_L", 503)
    for m in range(1, 13):
        for mkt in ("sii", "otc"):
            router.fail("mopsov.twse.com.tw", f"/nas/t21/{mkt}/t21sc03_115_{m}_0.html", 403)
    with pytest.raises(DataSourceError, match="403"):
        await service.get_monthly_revenue("1111", months=3, market="TWSE")


async def test_screen_revenue_momentum(service):
    # fixtures 的營收是虛構的小數字（千元級），這裡關掉營收門檻，只測年增條件；門檻另有測試
    out = await service.screen_revenue_momentum(min_yoy=20, consecutive=3, top_n=30, min_revenue=0)
    assert out["year_month"] == "2026-08"
    assert out["markets"] == ["TWSE", "TPEx"]
    assert out["universe_size"] == 6
    ids = [r["stock_id"] for r in out["results"]]
    assert ids == ["4444", "5555", "1111"]  # 依 yoy 由大到小；2222 六月年增為負、3333 年增不足、6666 去年基期為 0
    r1111 = next(r for r in out["results"] if r["stock_id"] == "1111")
    assert [h["yoy_pct"] for h in r1111["yoy_history"]] == [35.0, 30.0, 25.0]
    assert r1111["note"] is None  # 八月上市資料來自 OpenAPI，備註 "-" → None
    assert_no_string_numbers(out)


async def test_screen_filters_and_sort(service):
    out = await service.screen_revenue_momentum(min_yoy=20, consecutive=3, min_revenue=100, sort_by="yoy_3m")
    assert [r["stock_id"] for r in out["results"]] == ["5555", "1111"]
    out2 = await service.screen_revenue_momentum(min_yoy=0, consecutive=3, market="TWSE", top_n=2, min_revenue=0)
    assert out2["markets"] == ["TWSE"] and out2["returned"] == 2 and out2["matched"] == 3
    with pytest.raises(ValueError):
        await service.screen_revenue_momentum(sort_by="bogus")


async def test_screen_default_min_revenue_is_100_million(service):
    """預設門檻 100,000 千元（1 億）：fixtures 的虛構公司營收都遠低於門檻，全部被排除。"""
    out = await service.screen_revenue_momentum(min_yoy=20, consecutive=3)
    assert out["criteria"]["min_revenue_thousand"] == 100_000
    assert out["matched"] == 0 and out["results"] == []
    # 4444、5555、1111 其他條件都符合，只因營收門檻被排除
    assert out["excluded_by_min_revenue"] == 3


async def test_screen_min_revenue_requires_last_year_revenue_too(service):
    """當月營收達標但去年同月基期太小，也要排除（避免年增率極端高的小基期公司排在最前面）。"""
    base = await service.screen_revenue_momentum(min_yoy=20, consecutive=3, min_revenue=0)
    r4444 = next(r for r in base["results"] if r["stock_id"] == "4444")
    assert (r4444["revenue"], r4444["last_year_revenue"]) == (40, 10)  # fixture：年增 300%，排第一
    assert base["results"][0]["stock_id"] == "4444"

    # 門檻 20：4444 當月 40 ≥ 20，但去年同月 10 < 20 → 排除
    out = await service.screen_revenue_momentum(min_yoy=20, consecutive=3, min_revenue=20)
    assert [r["stock_id"] for r in out["results"]] == ["5555", "1111"]
    assert out["excluded_by_min_revenue"] == 1
    assert "去年同月" in out["criteria"]["min_revenue_rule"]

    # 門檻 600：5555 當月 750 ≥ 600，但去年同月 500 < 600 → 排除；1111（1620／1200）保留
    out = await service.screen_revenue_momentum(min_yoy=20, consecutive=3, min_revenue=600)
    assert [r["stock_id"] for r in out["results"]] == ["1111"]
    assert all(r["revenue"] >= 600 and r["last_year_revenue"] >= 600 for r in out["results"])


async def test_screen_min_revenue_boundary_and_validation(service):
    # 門檻剛好等於去年同月營收（1111 去年 8 月 1200）→ 「大於等於」要納入
    out = await service.screen_revenue_momentum(min_yoy=20, consecutive=3, min_revenue=1200)
    assert [r["stock_id"] for r in out["results"]] == ["1111"]
    out = await service.screen_revenue_momentum(min_yoy=20, consecutive=3, min_revenue=1201)
    assert out["results"] == []
    with pytest.raises(ValueError, match="min_revenue"):
        await service.screen_revenue_momentum(min_revenue=-1)


def test_revenue_meets_minimum_missing_values_excluded():
    assert _revenue_meets_minimum({"revenue": 200_000, "last_year_revenue": 100_000}, 100_000)
    assert not _revenue_meets_minimum({"revenue": 200_000, "last_year_revenue": 99_999}, 100_000)
    assert not _revenue_meets_minimum({"revenue": 200_000, "last_year_revenue": None}, 100_000)
    assert not _revenue_meets_minimum({"revenue": None, "last_year_revenue": 200_000}, 100_000)


async def test_screen_excludes_failed_market_with_warning(service, router):
    for m in range(1, 13):
        router.fail("mopsov.twse.com.tw", f"/nas/t21/otc/t21sc03_115_{m}_0.html", 403)
    out = await service.screen_revenue_momentum()
    assert out["markets"] == ["TWSE"] and out["incomplete"] is True
    assert any("不含 TPEx" in w for w in out["warnings"])


# ---------------------------------------------------------------- 重大訊息
async def test_major_announcements(service):
    out = await service.get_major_announcements()
    assert out["date"] == "2026-09-24"
    assert out["sources"] == ["twse", "tpex"]
    assert out["count"] == 4
    times = [a["published_at"] for a in out["announcements"]]
    assert times == sorted(times, reverse=True)
    one = await service.get_major_announcements(stock_id="1111", max_content_chars=10)
    assert one["count"] == 2
    assert any(a["content_truncated"] for a in one["announcements"])
    none = await service.get_major_announcements(stock_id="4444")
    assert none["count"] == 0 and "note" in none


async def test_announcements_old_date_without_cache_is_error(service):
    with pytest.raises(DataSourceError, match="所有來源都無法取得"):
        await service.get_major_announcements(date="2026-09-01")


async def test_announcements_served_from_cache_when_source_down(service, router):
    await service.get_major_announcements()  # 先抓一次，存進 SQLite
    router.fail("openapi.twse.com.tw", "/v1/opendata/t187ap04_L", 503)
    router.fail("www.tpex.org.tw", "/openapi/v1/mopsfin_t187ap04_O", 403)
    service.cache.conn.execute("DELETE FROM http_cache")  # 讓它必須重新連線
    out = await service.get_major_announcements(date="2026-09-24")
    assert out["count"] == 4 and out["sources"] == ["twse", "tpex"]
    assert any("本機快取" in w for w in out["warnings"])


async def test_create_uses_env_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("TW_STOCK_MCP_DATA_DIR", str(tmp_path / "d"))
    svc = TwStockService.create(transport=httpx.MockTransport(lambda r: httpx.Response(404)), now=lambda: FIXED_NOW)
    assert svc.settings.db_path == tmp_path / "d" / "cache.db"
    assert (tmp_path / "d" / "cache.db").exists()
    await svc.aclose()


async def test_time_budget_returns_partial_then_resumes_from_cache(service, router):
    """超過單次時間預算：回傳已抓到的部分並標記 incomplete；再呼叫一次會用快取接著抓。"""
    clock = {"t": 0.0}

    def fake_monotonic():
        clock["t"] += 10
        return clock["t"]

    service._monotonic = fake_monotonic
    service.settings.time_budget_seconds = 25
    first = await service.get_monthly_revenue("1111", months=6)
    assert first["incomplete"] is True
    assert 0 < first["months_returned"] < 6
    assert any("時間上限" in w for w in first["warnings"])

    service.settings.time_budget_seconds = 1000
    mops_before = router.count("mopsov.twse.com.tw")
    second = await service.get_monthly_revenue("1111", months=6)
    assert second["incomplete"] is False and second["months_returned"] == 6
    # 已抓過的月份不會重抓
    assert router.count("mopsov.twse.com.tw") - mops_before == 6 - first["months_returned"]


# ---------------------------------------------------------------- KY 股（MOPS 的第二頁 _1）與上櫃 OpenAPI
def _add_ky_page(router, mkt: str, months: range, sid: str = "7777", name: str = "範例七號-KY") -> None:
    """用國內公司那頁的 fixture 改代號、名稱，當作 KY 股那一頁。"""
    for m in months:
        html = fixture_bytes(f"mops_t21sc03_{mkt}_115_{m}.html").decode("cp950")
        old = parse_mops_revenue_html(html, "TWSE" if mkt == "sii" else "TPEx", 2026, m)[0]
        page = html.replace(old["stock_id"], sid).replace(old["name"], name).encode("cp950")
        router.overrides[("mopsov.twse.com.tw", f"/nas/t21/{mkt}/t21sc03_115_{m}_1.html")] = (
            lambda req, page=page: httpx.Response(200, content=page, headers={"content-type": "text/html"})
        )


async def test_ky_stock_history_comes_from_second_mops_page(service, router):
    _add_ky_page(router, "otc", range(3, 9))
    out = await service.get_monthly_revenue("7777", months=4, market="TPEx")
    assert out["name"] == "範例七號-KY"
    assert [r["year_month"] for r in out["data"]] == ["2026-08", "2026-07", "2026-06", "2026-05"]


async def test_ky_page_failure_is_not_reported_as_missing_stock(service, router):
    for m in range(1, 13):
        router.fail("mopsov.twse.com.tw", f"/nas/t21/otc/t21sc03_115_{m}_1.html", 403)
    with pytest.raises(DataSourceError, match="403"):
        await service.get_monthly_revenue("7777", months=3, market="TPEx")


async def test_screen_includes_ky_and_warns_when_ky_page_fails(service, router):
    _add_ky_page(router, "otc", range(3, 9))
    out = await service.screen_revenue_momentum(min_yoy=-100, consecutive=1, market="TPEx", min_revenue=0)
    assert "7777" in [r["stock_id"] for r in out["results"]]
    assert out["incomplete"] is False


async def test_screen_ky_page_failure_keeps_domestic_and_marks_incomplete(service, router):
    for m in range(1, 13):
        router.fail("mopsov.twse.com.tw", f"/nas/t21/otc/t21sc03_115_{m}_1.html", 403)
    out = await service.screen_revenue_momentum(min_yoy=20, consecutive=3, market="TPEx", min_revenue=0)
    assert out["markets"] == ["TPEx"] and out["incomplete"] is True
    assert any("KY" in w for w in out["warnings"])


async def test_export_can_be_limited_to_one_market(service):
    out = await service.export_announcements_json(markets=("TWSE",))
    assert out["sources"] == ["twse"] and out["by_market"]["TPEx"] == 0


def test_tpex_announcements_real_field_names():
    """2026-12-24 實際回應：代號與名稱是英文欄位、發言時間前面的 0 會不見。"""
    rec = {"Date": "1151223", "發言日期": "1151222", "發言時間": "53752", "SecuritiesCompanyCode": "7547",
           "CompanyName": "碩網", "主旨": "主旨", "符合條款": "第11款", "事實發生日": "1151221", "說明": "內容"}
    items, warnings = parse_openapi_announcements([rec], "TPEx")
    assert warnings == []
    assert (items[0]["stock_id"], items[0]["name"]) == ("7547", "碩網")
    assert items[0]["published_at"] == "2026-12-22T05:37:52+08:00"
