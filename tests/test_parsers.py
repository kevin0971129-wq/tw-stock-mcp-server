"""用 tests/fixtures/ 的範例回應測試各來源的解析。"""

import pytest

from conftest import FIXTURES, fixture_json
from tw_stock_mcp.errors import DataSourceError, FieldMappingError, NoDataError
from tw_stock_mcp.fetcher import decode_html
from tw_stock_mcp.parsers import (
    map_record,
    parse_mops_revenue_html,
    parse_openapi_announcements,
    parse_openapi_revenue,
    parse_tpex_insti,
    parse_tpex_trading,
    parse_twse_bfi82u,
    parse_twse_fmtqik,
    parse_twse_stock_day,
    parse_twse_t86,
    resolve_columns,
)


def test_twse_stock_day():
    out = parse_twse_stock_day(fixture_json("twse_stock_day_1111_202609.json"))
    assert out["name"] == "範例一號"
    rows = out["rows"]
    assert rows[0]["date"] == "2026-09-01"
    assert rows[-1]["date"] == "2026-09-24"
    r = rows[0]
    assert isinstance(r["close"], float) and isinstance(r["volume"], int)
    assert r["high"] >= max(r["open"], r["close"]) and r["low"] <= min(r["open"], r["close"])


def test_twse_stock_day_nodata():
    with pytest.raises(NoDataError, match="沒有符合條件"):
        parse_twse_stock_day(fixture_json("twse_stock_day_nodata.json"))


def test_twse_t86():
    t = parse_twse_t86(fixture_json("twse_t86_20260922.json"))
    assert set(t) == {"1111", "2222"}
    r = t["1111"]
    assert r["name"] == "範例一號"
    assert r["foreign_net"] == 120000
    assert r["investment_trust_net"] == 30000
    assert r["dealer_net"] == -5000
    assert r["total_net"] == 120000 + 30000 - 5000


def test_twse_fmtqik_and_bfi82u():
    rows = parse_twse_fmtqik(fixture_json("twse_fmtqik_202609.json"))
    assert rows[-1]["date"] == "2026-09-24"
    assert isinstance(rows[-1]["taiex"], float) and isinstance(rows[-1]["value"], int)
    b = parse_twse_bfi82u(fixture_json("twse_bfi82u_20260924.json"))
    assert b["total"]["net"] == 10_500_000_000
    assert b["foreign"]["net"] == 10_000_000_000
    assert b["dealer_hedge"]["net"] == -1_000_000_000


def test_tpex_trading_new_and_old_formats():
    new = parse_tpex_trading(fixture_json("tpex_trading_5555_202609_new.json"))
    old = parse_tpex_trading(fixture_json("tpex_trading_5555_202608_old.json"))
    assert new["name"] == "範例五號" and old["name"] == "範例五號"
    assert new["rows"][0]["date"] == "2026-09-01" and old["rows"][0]["date"] == "2026-08-03"
    # 張 → 股、仟元 → 元
    raw_lots = int(fixture_json("tpex_trading_5555_202609_new.json")["tables"][0]["data"][0][1].replace(",", ""))
    assert new["rows"][0]["volume"] == raw_lots * 1000


def test_tpex_insti():
    t = parse_tpex_insti(fixture_json("tpex_insti_20260924_new.json"))
    r = t["5555"]
    assert r["foreign_net"] == 10000
    assert r["investment_trust_net"] == 5000
    assert r["dealer_net"] == -1000
    assert r["total_net"] == 14000


def test_openapi_revenue():
    rows = parse_openapi_revenue(fixture_json("twse_openapi_t187ap05_L.json"), "TWSE")
    by = {r["stock_id"]: r for r in rows}
    r = by["1111"]
    assert r["year_month"] == "2026-08"
    assert r["revenue"] == 1620 and r["last_year_revenue"] == 1200
    assert r["reported_yoy_pct"] == 35.0
    assert r["note"] is None  # "-" → None
    assert r["source"] == "twse_openapi"


def test_mops_revenue_html_big5():
    raw = (FIXTURES / "mops_t21sc03_sii_115_8.html").read_bytes()
    html = decode_html(raw, None)
    rows = parse_mops_revenue_html(html, "TWSE", 2026, 8)
    by = {r["stock_id"]: r for r in rows}
    assert set(by) == {"1111", "2222", "3333", "4444"}  # 「合計」列不算
    assert by["1111"]["name"] == "範例一號"
    assert by["1111"]["industry"] == "半導體業"
    assert by["1111"]["revenue"] == 1620
    assert by["1111"]["note"] == "新產品出貨增加"
    assert by["2222"]["industry"] == "電子零組件業"


def test_mops_blocked_and_empty():
    blocked = decode_html((FIXTURES / "mops_security_block.html").read_bytes(), None)
    with pytest.raises(DataSourceError, match="擋下"):
        parse_mops_revenue_html(blocked, "TWSE", 2026, 8)
    with pytest.raises(NoDataError):
        parse_mops_revenue_html("<html>查無資料</html>", "TWSE", 2026, 9)


def test_openapi_announcements():
    items, warnings = parse_openapi_announcements(fixture_json("twse_openapi_t187ap04_L.json"), "TWSE")
    assert warnings == []
    assert len(items) == 4
    first = items[0]
    # 欄位名稱 "主旨 "（尾端空白）也能對應；主旨去頭尾空白
    assert first["title"] == "【範例】公告本公司董事會決議配發現金股利"
    assert first["published_at"] == "2026-09-24T17:30:12+08:00"
    assert items[1]["published_at"] == "2026-09-24T09:05:10+08:00"  # "90510" 補 0
    assert items[2]["content"] == ""
    assert items[3]["date"] == "2026-09-23"


def test_mapping_error_lists_actual_fields():
    with pytest.raises(FieldMappingError) as ei:
        map_record({"Code": "2330", "Name": "x"}, {"stock_id": ["公司代號"]}, ["stock_id"], "測試")
    msg = str(ei.value)
    assert "公司代號" in msg and "Code" in msg and "mappings.py" in msg

    with pytest.raises(FieldMappingError, match="實際表頭"):
        resolve_columns(["日期", "成交量"], {"close": (["收盤價"], 6)}, ["close"], "測試")
    # 沒有表頭時才使用後備索引
    assert resolve_columns(None, {"close": (["收盤價"], 6)}, ["close"], "測試") == {"close": 6}


def test_openapi_revenue_field_mismatch_is_clear_error():
    with pytest.raises(FieldMappingError, match="資料年月"):
        parse_openapi_revenue([{"公司代號": "1111"}], "TWSE")
