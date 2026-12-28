"""把官方回應解析成乾淨的 Python 結構（英文 key、數字是數字、日期是 ISO）。

這裡只做「解析」，不做網路請求，所以可以用 tests/fixtures/ 的範例回應完整測試。
欄位名稱一律從 mappings.py 取得。
"""

from __future__ import annotations

import re
from datetime import datetime
from html.parser import HTMLParser
from typing import Any

from . import mappings as M
from .config import TAIPEI_TZ
from .errors import DataSourceError, FieldMappingError, NoDataError
from .utils import (
    clean_text,
    iso_taipei,
    normalize_key,
    parse_int,
    parse_number,
    parse_roc_year_month,
    parse_time_hhmmss,
    parse_tw_date,
    ym_str,
)

ColumnSpec = dict[str, tuple[list[str], int]]


# ---------------------------------------------------------------------------
# 共用：表格欄位對應、物件欄位對應
# ---------------------------------------------------------------------------
def resolve_columns(fields: list[str] | None, spec: ColumnSpec, required: list[str], where: str) -> dict[str, int]:
    """依表頭名稱找出每個英文 key 的欄位索引。

    有表頭：只用名稱比對（忽略空白、完全相符）；必要欄位找不到 → FieldMappingError。
    沒表頭：用 spec 裡的後備索引。
    """
    if not fields:
        return {key: idx for key, (_, idx) in spec.items()}
    norm = [normalize_key(f) for f in fields]
    out: dict[str, int] = {}
    for key, (cands, _) in spec.items():
        for cand in cands:
            nc = normalize_key(cand)
            if nc in norm:
                out[key] = norm.index(nc)
                break
    missing = [k for k in required if k not in out]
    if missing:
        raise FieldMappingError(
            f"{where} 欄位對應失敗：找不到 {', '.join(missing)}（候選名稱："
            + "；".join(f"{k}={spec[k][0]}" for k in missing)
            + f"）。實際表頭為 {fields}。請修改 src/tw_stock_mcp/mappings.py。"
        )
    return out


def map_record(record: dict[str, Any], spec: dict[str, list[str]], required: list[str], where: str) -> dict[str, Any]:
    """依候選欄位名稱從一筆 JSON 物件取值（忽略欄位名稱中的空白）。"""
    norm = {normalize_key(k): v for k, v in record.items()}
    out: dict[str, Any] = {}
    for key, cands in spec.items():
        for cand in cands:
            nc = normalize_key(cand)
            if nc in norm:
                out[key] = norm[nc]
                break
    missing = [k for k in required if k not in out]
    if missing:
        raise FieldMappingError(
            f"{where} 欄位對應失敗：找不到 {', '.join(missing)}（候選名稱："
            + "；".join(f"{k}={spec[k]}" for k in missing)
            + f"）。實際欄位為 {list(record.keys())}。請修改 src/tw_stock_mcp/mappings.py。"
        )
    return out


def _cell(row: list[Any], cols: dict[str, int], key: str) -> Any:
    idx = cols.get(key)
    if idx is None or idx >= len(row):
        return None
    return row[idx]


# ---------------------------------------------------------------------------
# TWSE rwd JSON（stat / fields / data，或 stat / tables[]）
# ---------------------------------------------------------------------------
def twse_table(payload: Any, where: str) -> tuple[list[str] | None, list[list[Any]], dict[str, Any]]:
    """取出 TWSE rwd JSON 的表頭與資料列。stat 不是 OK 時丟 NoDataError（附上官方訊息）。"""
    if not isinstance(payload, dict):
        raise DataSourceError(f"{where} 回應格式不對（不是 JSON 物件）")
    stat = str(payload.get("stat", "")).strip()
    if stat.upper() != "OK":
        raise NoDataError(f"{where} 沒有資料：{stat or '（無 stat 欄位）'}")
    if "fields" in payload and "data" in payload:
        return payload.get("fields"), payload.get("data") or [], payload
    tables = payload.get("tables")
    if isinstance(tables, list):
        for t in tables:
            if isinstance(t, dict) and t.get("data"):
                return t.get("fields"), t.get("data") or [], payload
        raise NoDataError(f"{where} 沒有資料（tables 皆為空）")
    raise FieldMappingError(f"{where} 回應裡找不到 fields/data 或 tables，實際 key：{list(payload.keys())}")


def _parse_ohlc_rows(
    fields: list[str] | None, data: list[list[Any]], spec: ColumnSpec, where: str, multipliers: dict[str, int] | None = None
) -> list[dict[str, Any]]:
    cols = resolve_columns(fields, spec, ["date", "open", "high", "low", "close", "volume"], where)
    mult = multipliers or {}
    rows: list[dict[str, Any]] = []
    for r in data:
        try:
            d = parse_tw_date(_cell(r, cols, "date"))
        except ValueError:
            continue  # 合計列、註記列等
        rec: dict[str, Any] = {"date": d.isoformat()}
        for key in ("open", "high", "low", "close", "change"):
            rec[key] = parse_number(_cell(r, cols, key))
        for key in ("volume", "value", "transactions"):
            v = parse_number(_cell(r, cols, key))
            rec[key] = None if v is None else int(round(v * mult.get(key, 1)))
        rows.append(rec)
    rows.sort(key=lambda x: x["date"])
    return rows


_TITLE_NAME_RE = re.compile(r"\d{2,3}年\d{1,2}月\s+(\S+)\s+(\S+)\s+")


def parse_twse_stock_day(payload: Any) -> dict[str, Any]:
    """STOCK_DAY：個股某月每日 OHLCV。回傳 {"name": str|None, "rows": [...]}（日期由舊到新）。"""
    fields, data, raw = twse_table(payload, "TWSE STOCK_DAY")
    name = None
    m = _TITLE_NAME_RE.search(str(raw.get("title", "")))
    if m:
        name = m.group(2)
    rows = _parse_ohlc_rows(fields, data, M.TWSE_STOCK_DAY_COLUMNS, "TWSE STOCK_DAY")
    if not rows:
        raise NoDataError("TWSE STOCK_DAY 沒有資料列")
    return {"name": name, "rows": rows}


def _parse_insti_table(fields: list[str] | None, data: list[list[Any]], spec: ColumnSpec, where: str) -> dict[str, dict[str, Any]]:
    cols = resolve_columns(
        fields, spec, ["stock_id", "foreign_net", "investment_trust_net", "dealer_net", "total_net"], where
    )
    out: dict[str, dict[str, Any]] = {}
    for r in data:
        sid = clean_text(_cell(r, cols, "stock_id")).upper()
        if not sid:
            continue
        rec = {"stock_id": sid, "name": clean_text(_cell(r, cols, "name")) or None}
        for key in ("foreign_net", "foreign_dealer_net", "investment_trust_net", "dealer_net", "total_net"):
            rec[key] = parse_int(_cell(r, cols, key))
        out[sid] = rec
    return out


def parse_twse_t86(payload: Any) -> dict[str, dict[str, Any]]:
    """T86：單日全市場三大法人買賣超（股）。回傳 {stock_id: {...}}。"""
    fields, data, _ = twse_table(payload, "TWSE T86")
    return _parse_insti_table(fields, data, M.TWSE_T86_COLUMNS, "TWSE T86")


def parse_twse_fmtqik(payload: Any) -> list[dict[str, Any]]:
    """FMTQIK：某月每日大盤成交量值與加權指數（日期由舊到新）。"""
    fields, data, _ = twse_table(payload, "TWSE FMTQIK")
    cols = resolve_columns(fields, M.TWSE_FMTQIK_COLUMNS, ["date", "value", "taiex", "change"], "TWSE FMTQIK")
    rows = []
    for r in data:
        try:
            d = parse_tw_date(_cell(r, cols, "date"))
        except ValueError:
            continue
        rows.append(
            {
                "date": d.isoformat(),
                "volume": parse_int(_cell(r, cols, "volume")),
                "value": parse_int(_cell(r, cols, "value")),
                "transactions": parse_int(_cell(r, cols, "transactions")),
                "taiex": parse_number(_cell(r, cols, "taiex")),
                "change": parse_number(_cell(r, cols, "change")),
            }
        )
    rows.sort(key=lambda x: x["date"])
    if not rows:
        raise NoDataError("TWSE FMTQIK 沒有資料列")
    return rows


def parse_twse_bfi82u(payload: Any) -> dict[str, dict[str, int | None]]:
    """BFI82U：三大法人買賣金額（元）。回傳 {"foreign": {"buy","sell","net"}, ...}。"""
    fields, data, _ = twse_table(payload, "TWSE BFI82U")
    cols = resolve_columns(fields, M.TWSE_BFI82U_COLUMNS, ["item", "buy", "sell", "net"], "TWSE BFI82U")
    out: dict[str, dict[str, int | None]] = {}
    for r in data:
        item = normalize_key(clean_text(_cell(r, cols, "item")))
        for key, cands in M.TWSE_BFI82U_ROWS.items():
            if key in out:
                continue
            if any(item == normalize_key(c) for c in cands):
                out[key] = {
                    "buy": parse_int(_cell(r, cols, "buy")),
                    "sell": parse_int(_cell(r, cols, "sell")),
                    "net": parse_int(_cell(r, cols, "net")),
                }
    if "total" not in out:
        raise FieldMappingError(
            f"TWSE BFI82U 找不到「合計」列，實際列名：{[clean_text(_cell(r, cols, 'item')) for r in data]}。"
            "請修改 mappings.TWSE_BFI82U_ROWS。"
        )
    return out


# ---------------------------------------------------------------------------
# TPEx（新版 tables[] / 舊版 aaData）
# ---------------------------------------------------------------------------
def tpex_table(payload: Any, where: str) -> tuple[list[str] | None, list[list[Any]], dict[str, Any]]:
    if not isinstance(payload, dict):
        raise DataSourceError(f"{where} 回應格式不對（不是 JSON 物件）")
    if "aaData" in payload:  # 舊版 php
        data = payload.get("aaData") or []
        if not data:
            raise NoDataError(f"{where} 沒有資料（aaData 為空）")
        return None, data, payload
    tables = payload.get("tables")
    if isinstance(tables, list):
        for t in tables:
            if isinstance(t, dict) and t.get("data"):
                return t.get("fields"), t["data"], payload
        raise NoDataError(f"{where} 沒有資料（stat={payload.get('stat')!r}）")
    if "fields" in payload and "data" in payload:
        if not payload["data"]:
            raise NoDataError(f"{where} 沒有資料")
        return payload["fields"], payload["data"], payload
    raise FieldMappingError(f"{where} 回應格式無法辨識，實際 key：{list(payload.keys())}")


def parse_tpex_trading(payload: Any) -> dict[str, Any]:
    fields, data, raw = tpex_table(payload, "TPEx 個股日成交")
    rows = _parse_ohlc_rows(
        fields, data, M.TPEX_TRADING_COLUMNS, "TPEx 個股日成交", multipliers=M.TPEX_TRADING_MULTIPLIERS
    )
    if not rows:
        raise NoDataError("TPEx 個股日成交 沒有資料列")
    name = clean_text(raw.get("name") or raw.get("stkName") or "")
    return {"name": name or None, "rows": rows}


def parse_tpex_insti(payload: Any) -> dict[str, dict[str, Any]]:
    fields, data, _ = tpex_table(payload, "TPEx 三大法人")
    # 新版端點的表頭是兩層合併儲存格，第二層只剩重複的「買進股數／賣出股數／買賣超股數」，
    # 無法用名稱對應，改用位置。欄位順序已用 2026-09-24 實際資料驗證：
    # 外資(不含外資自營商) + 外資自營商 = 外資合計；自營商(自行買賣) + 自營商(避險) = 自營商合計；
    # 外資合計 + 投信 + 自營商合計 = 三大法人合計。
    if fields and len(fields) == 24 and sum(normalize_key(f) == "買賣超股數" for f in fields) >= 7:
        fields = None
    return _parse_insti_table(fields, data, M.TPEX_INSTI_COLUMNS, "TPEx 三大法人")


# ---------------------------------------------------------------------------
# OpenAPI 月營收（TWSE t187ap05_L / TPEx 對應端點）
# ---------------------------------------------------------------------------
def _revenue_record(mapped: dict[str, Any], market: str, source: str) -> dict[str, Any]:
    y, m = parse_roc_year_month(mapped["year_month"])
    return {
        "stock_id": clean_text(mapped["stock_id"]).upper(),
        "name": clean_text(mapped.get("name")),
        "market": market,
        "industry": clean_text(mapped.get("industry")) or None,
        "year_month": ym_str(y, m),
        "revenue": parse_int(mapped.get("revenue")),
        "prev_month_revenue": parse_int(mapped.get("prev_month_revenue")),
        "last_year_revenue": parse_int(mapped.get("last_year_revenue")),
        "reported_mom_pct": parse_number(mapped.get("reported_mom_pct")),
        "reported_yoy_pct": parse_number(mapped.get("reported_yoy_pct")),
        "cum_revenue": parse_int(mapped.get("cum_revenue")),
        "last_year_cum_revenue": parse_int(mapped.get("last_year_cum_revenue")),
        "reported_cum_yoy_pct": parse_number(mapped.get("reported_cum_yoy_pct")),
        "note": _note(mapped.get("note")),
        "source": source,
    }


def _note(value: Any) -> str | None:
    """備註欄："-"、空白 → None。"""
    t = clean_text(value)
    return None if t in ("", "-", "--") else t


def parse_openapi_revenue(payload: Any, market: str) -> list[dict[str, Any]]:
    if market == "TWSE":
        spec, where, source = M.TWSE_OPENAPI_REVENUE_FIELDS, "TWSE OpenAPI t187ap05_L", "twse_openapi"
    else:
        spec, where, source = M.TPEX_OPENAPI_REVENUE_FIELDS, "TPEx OpenAPI 月營收", "tpex_openapi"
    if not isinstance(payload, list):
        raise DataSourceError(f"{where} 回應格式不對（應為 JSON 陣列）")
    if not payload:
        raise NoDataError(f"{where} 回傳空陣列")
    out = []
    for rec in payload:
        if not isinstance(rec, dict):
            continue
        mapped = map_record(rec, spec, M.REVENUE_REQUIRED, where)
        if not clean_text(mapped["stock_id"]):
            continue
        out.append(_revenue_record(mapped, market, source))
    return out


# ---------------------------------------------------------------------------
# MOPS 月營收彙總表 HTML（t21sc03）
# ---------------------------------------------------------------------------
class _TableRowParser(HTMLParser):
    """把 HTML 裡所有 <tr> 轉成「儲存格文字」清單（不管巢狀 table）。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._row is not None and self._cell is not None:
            self._row.append("".join(self._cell).replace("\xa0", " ").strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._cell is not None:
                self._row.append("".join(self._cell).strip())
                self._cell = None
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


_MOPS_CODE_RE = re.compile(r"^[0-9]{4}[0-9A-Z]{0,2}$")
_INDUSTRY_RE = re.compile(r"產業別[：:]\s*(\S+)")
_SECURITY_TEXT = ("FOR SECURITY REASONS", "因為安全性考量", "頁面無法執行", "查詢過於頻繁")


def parse_mops_revenue_html(html: str, market: str, year: int, month: int) -> list[dict[str, Any]]:
    """解析 MOPS t21sc03 月營收彙總表（全市場、單月）。金額單位：千元。

    - 頁面出現「安全性考量／查詢過於頻繁」→ DataSourceError（被擋，不是沒資料）
    - 頁面不是月營收表（找不到「當月營收」「去年當月營收」）→ NoDataError（多半是該月尚未公布）
    """
    if any(t in html for t in _SECURITY_TEXT):
        raise DataSourceError("MOPS 公開資訊觀測站 擋下請求（安全性考量／查詢過於頻繁），請稍後再試")
    if not all(t in html for t in M.MOPS_REVENUE_REQUIRED_TEXT):
        raise NoDataError(f"MOPS 沒有 {ym_str(year, month)} 的月營收彙總表（可能尚未公布或網址改版）")
    p = _TableRowParser()
    p.feed(html)
    idx = M.MOPS_REVENUE_COLUMN_INDEX
    need = max(idx.values())
    industry: str | None = None
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for cells in p.rows:
        joined = " ".join(cells)
        m = _INDUSTRY_RE.search(joined)
        if m:
            industry = m.group(1)
            continue
        if len(cells) < need or not _MOPS_CODE_RE.match(cells[idx["stock_id"]].strip()):
            continue
        sid = cells[idx["stock_id"]].strip()
        if sid in seen:
            continue
        seen.add(sid)

        def get(k: str, cells: list[str] = cells) -> str | None:
            return cells[idx[k]] if idx[k] < len(cells) else None

        out.append(
            {
                "stock_id": sid,
                "name": clean_text(get("name")),
                "market": market,
                "industry": industry,
                "year_month": ym_str(year, month),
                "revenue": parse_int(get("revenue")),
                "prev_month_revenue": parse_int(get("prev_month_revenue")),
                "last_year_revenue": parse_int(get("last_year_revenue")),
                "reported_mom_pct": parse_number(get("reported_mom_pct")),
                "reported_yoy_pct": parse_number(get("reported_yoy_pct")),
                "cum_revenue": parse_int(get("cum_revenue")),
                "last_year_cum_revenue": parse_int(get("last_year_cum_revenue")),
                "reported_cum_yoy_pct": parse_number(get("reported_cum_yoy_pct")),
                "note": _note(get("note")),
                "source": "mops",
            }
        )
    if not out:
        raise NoDataError(f"MOPS {ym_str(year, month)} 月營收表沒有任何公司資料列")
    return out


# ---------------------------------------------------------------------------
# OpenAPI 重大訊息（TWSE t187ap04_L / TPEx 對應端點）
# ---------------------------------------------------------------------------
def parse_openapi_announcements(payload: Any, market: str) -> tuple[list[dict[str, Any]], list[str]]:
    """回傳 (重訊清單, 警告)。每筆：market, stock_id, name, date, published_at, title, content, url, clause, fact_date。

    OpenAPI 空陣列＝來源目前沒有重訊（合法），回傳空清單。
    """
    if market == "TWSE":
        spec, where = M.TWSE_OPENAPI_ANNOUNCEMENT_FIELDS, "TWSE OpenAPI t187ap04_L"
    else:
        spec, where = M.TPEX_OPENAPI_ANNOUNCEMENT_FIELDS, "TPEx OpenAPI 重大訊息"
    if not isinstance(payload, list):
        raise DataSourceError(f"{where} 回應格式不對（應為 JSON 陣列）")
    items: list[dict[str, Any]] = []
    warnings: list[str] = []
    for rec in payload:
        if not isinstance(rec, dict):
            continue
        mp = map_record(rec, spec, M.ANNOUNCEMENT_REQUIRED, where)
        sid = clean_text(mp["stock_id"]).upper()
        title = clean_text(mp["title"])
        if not sid or not title:
            continue
        try:
            d = parse_tw_date(mp["date"])
        except ValueError:
            warnings.append(f"{where}：{sid} 的發言日期無法解析（{mp['date']!r}），已略過")
            continue
        hms = parse_time_hhmmss(mp.get("time"))
        if hms is None:
            warnings.append(f"{where}：{sid}「{title[:20]}」沒有有效的發言時間，published_at 以 00:00:00 表示")
            hms = (0, 0, 0)
        dt = datetime(d.year, d.month, d.day, *hms, tzinfo=TAIPEI_TZ)
        fact = None
        if mp.get("fact_date"):
            try:
                fact = parse_tw_date(mp["fact_date"]).isoformat()
            except ValueError:
                fact = clean_text(mp["fact_date"]) or None
        content_raw = mp.get("content")
        items.append(
            {
                "market": market,
                "stock_id": sid,
                "name": clean_text(mp["name"]),
                "date": d.isoformat(),
                "published_at": iso_taipei(dt),
                "title": title,
                "content": "" if content_raw is None else str(content_raw).strip(),
                "url": None,
                "clause": clean_text(mp.get("clause")) or None,
                "fact_date": fact,
            }
        )
    return items, warnings
