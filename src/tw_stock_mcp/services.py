"""各工具的實際邏輯（抓資料 → 解析 → 計算）。server.py 只負責把它們包成 MCP 工具。

設計原則：
- 抓不到就丟 DataSourceError（訊息寫清楚哪個來源、什麼錯），絕不回傳假資料。
- 部分資料抓不到（例如 20 天裡有 1 天失敗）時，回傳真實抓到的部分，並在 warnings 說明、
  incomplete = True；不會用 0 或估計值補洞。
- 單次呼叫有時間預算（Settings.time_budget_seconds），超過就停止並標記 incomplete，
  已抓到的資料都在快取裡，再呼叫一次會接著抓。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Awaitable, Callable

import httpx

from . import config as C
from .announcements import build_document, write_document
from .cache import Cache
from .errors import DataSourceError, NoDataError
from .fetcher import Fetcher, FetchResult, label
from .indicators import atr_series, enrich_revenue_row, revenue_momentum
from .parsers import (
    parse_mops_revenue_html,
    parse_openapi_announcements,
    parse_openapi_revenue,
    parse_tpex_insti,
    parse_tpex_trading,
    parse_twse_bfi82u,
    parse_twse_fmtqik,
    parse_twse_stock_day,
    parse_twse_t86,
    tpex_table,
)
from .utils import (
    add_months,
    iso_taipei,
    month_index,
    now_taipei,
    parse_roc_year_month,
    parse_tw_date,
    round_or_none,
    validate_stock_id,
    ym_str,
)

log = logging.getLogger(__name__)
ATR_PERIOD = 14
# 月營收篩選的營收下限（千元）：100,000 千元 = 1 億元。避免去年基期很小的公司因年增率極高排在最前面。
DEFAULT_MIN_REVENUE = 100_000
MARKETS = ("TWSE", "TPEx")


def normalize_market(value: str | None) -> str | None:
    """None / "auto" → None（自動判斷）；接受 TWSE/上市/sii、TPEx/上櫃/otc。"""
    if value is None:
        return None
    v = str(value).strip().lower()
    if v in ("", "auto", "all", "全部"):
        return None
    if v in ("twse", "上市", "sii", "tse"):
        return "TWSE"
    if v in ("tpex", "上櫃", "otc"):
        return "TPEx"
    raise ValueError(f"market 只能是 TWSE（上市）或 TPEx（上櫃），收到 {value!r}")


def _twse_ok(res: FetchResult) -> bool:
    try:
        return str(json.loads(res.text).get("stat", "")).upper() == "OK"
    except (json.JSONDecodeError, AttributeError):
        return False


def _tpex_ok(res: FetchResult) -> bool:
    try:
        tpex_table(json.loads(res.text), "")
        return True
    except (json.JSONDecodeError, DataSourceError):
        return False


def _json_list_ok(res: FetchResult) -> bool:
    try:
        return isinstance(json.loads(res.text), list)
    except json.JSONDecodeError:
        return False


def _nonempty_json_list_ok(res: FetchResult) -> bool:
    try:
        v = json.loads(res.text)
        return isinstance(v, list) and len(v) > 0
    except json.JSONDecodeError:
        return False


def _revenue_meets_minimum(row: dict[str, Any], min_revenue: float) -> bool:
    """當月營收與去年同月營收都 ≥ min_revenue（千元）。任一缺值視為不符合（無法確認基期）。"""
    rev, last_year = row.get("revenue"), row.get("last_year_revenue")
    return rev is not None and last_year is not None and rev >= min_revenue and last_year >= min_revenue


def _mops_ok(res: FetchResult) -> bool:
    from .mappings import MOPS_REVENUE_REQUIRED_TEXT

    return all(t in res.text for t in MOPS_REVENUE_REQUIRED_TEXT) and "安全性考量" not in res.text


@dataclass
class _Call:
    """單次工具呼叫的狀態：時間預算、警告、暫存。"""

    started: float
    budget: float
    monotonic: Callable[[], float]
    warnings: list[str] = field(default_factory=list)
    memo: dict[Any, Any] = field(default_factory=dict)
    incomplete: bool = False

    def over_budget(self) -> bool:
        return self.monotonic() - self.started > self.budget

    def warn(self, msg: str) -> None:
        if msg not in self.warnings:
            self.warnings.append(msg)

    def stop_for_budget(self, what: str) -> None:
        self.incomplete = True
        self.warn(
            f"已達單次呼叫時間上限（{self.budget:g} 秒），{what}尚未抓取；"
            "已抓到的資料都存在本機快取，再呼叫一次同樣的工具就會接著抓。"
        )


class TwStockService:
    def __init__(
        self,
        settings: C.Settings,
        fetcher: Fetcher,
        cache: Cache,
        *,
        now: Callable[[], datetime] = now_taipei,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self.settings = settings
        self.fetcher = fetcher
        self.cache = cache
        self.now = now
        self._monotonic = monotonic
        self._mops_template_order = list(range(len(C.MOPS_REVENUE_URL_TEMPLATES)))

    @classmethod
    def create(
        cls,
        settings: C.Settings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        now: Callable[[], datetime] = now_taipei,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> "TwStockService":
        settings = settings or C.Settings.from_env()
        cache = Cache(settings.db_path)
        kwargs: dict[str, Any] = {"transport": transport}
        if sleep is not None:
            kwargs["sleep"] = sleep
        fetcher = Fetcher(settings, cache, **kwargs)
        return cls(settings, fetcher, cache, now=now)

    async def aclose(self) -> None:
        await self.fetcher.aclose()
        self.cache.close()

    # ------------------------------------------------------------------ 共用
    def _call(self) -> _Call:
        return _Call(self._monotonic(), self.settings.time_budget_seconds, self._monotonic)

    def _today(self) -> date:
        return self.now().date()

    def _ttl_for_day(self, d: date) -> float:
        return C.TTL_HISTORY if d < self._today() else C.TTL_RECENT

    def _ttl_for_month(self, y: int, m: int) -> float:
        t = self._today()
        return C.TTL_HISTORY if month_index(y, m) < month_index(t.year, t.month) else C.TTL_RECENT

    # ================================================================== 股價
    async def _twse_price_month(self, sid: str, y: int, m: int) -> dict[str, Any]:
        params = {"date": f"{y:04d}{m:02d}01", "stockNo": sid, "response": "json"}
        res = await self.fetcher.get("twse", C.TWSE_STOCK_DAY_URL, params, ttl=self._ttl_for_month(y, m), accept=_twse_ok)
        return parse_twse_stock_day(res.json())

    @staticmethod
    def _tpex_price_params(style: str, sid: str, y: int, m: int) -> dict[str, str]:
        if style == "new":
            return {"code": sid, "date": f"{y:04d}/{m:02d}/01", "id": "", "response": "json"}
        return {"l": "zh-tw", "d": f"{y - 1911}/{m:02d}", "stkno": sid}

    async def _tpex_price_month(self, sid: str, y: int, m: int) -> dict[str, Any]:
        errors: list[str] = []
        for ep in C.TPEX_DAILY_TRADING_ENDPOINTS:
            params = self._tpex_price_params(ep["style"], sid, y, m)
            try:
                res = await self.fetcher.get("tpex", ep["url"], params, ttl=self._ttl_for_month(y, m), accept=_tpex_ok)
                return parse_tpex_trading(res.json())
            except NoDataError:
                raise
            except DataSourceError as exc:
                errors.append(str(exc))
        raise DataSourceError("TPEx 個股日成交：所有端點都失敗 — " + " | ".join(errors), source="tpex")

    async def _price_month(self, market: str, sid: str, y: int, m: int) -> dict[str, Any]:
        if market == "TWSE":
            return await self._twse_price_month(sid, y, m)
        return await self._tpex_price_month(sid, y, m)

    async def _detect_market(self, sid: str) -> str:
        """用近兩個月日成交資料判斷上市或上櫃，結果記在 SQLite。"""
        known = self.cache.get_market(sid)
        if known:
            return known
        t = self._today()
        months = [(t.year, t.month), add_months(t.year, t.month, -1)]
        errors: list[str] = []
        for market in MARKETS:
            for y, m in months:
                try:
                    r = await self._price_month(market, sid, y, m)
                except NoDataError:
                    continue
                except DataSourceError as exc:
                    errors.append(str(exc))
                    break
                self.cache.set_market(sid, market, r.get("name"))
                return market
        if errors:
            raise DataSourceError(f"無法判斷 {sid} 是上市或上櫃：" + " | ".join(errors))
        raise NoDataError(f"TWSE 與 TPEx 近兩個月都查無 {sid} 的日成交資料，請確認股票代號。")

    async def get_price_history(self, stock_id: str, days: int = 120, market: str | None = None) -> dict[str, Any]:
        sid = validate_stock_id(stock_id)
        days = max(1, min(int(days), 750))
        mk = normalize_market(market) or await self._detect_market(sid)
        call = self._call()
        need = days + ATR_PERIOD  # 多抓 14 天讓第一筆就有 ATR
        t = self._today()
        y, m = t.year, t.month
        by_date: dict[str, dict[str, Any]] = {}
        name = None
        max_months = need // 15 + 3
        for i in range(max_months):
            if len(by_date) >= need:
                break
            if by_date and call.over_budget():
                call.stop_for_budget(f"{ym_str(y, m)} 以前的日線")
                break
            try:
                r = await self._price_month(mk, sid, y, m)
            except NoDataError:
                if i == 0:  # 當月還沒有交易日（例如月初假日）
                    y, m = add_months(y, m, -1)
                    continue
                break  # 更早的月份沒有資料（可能是上市前）
            except DataSourceError as exc:
                if not by_date:
                    raise
                call.incomplete = True
                call.warn(f"{ym_str(y, m)} 抓取失敗，只回傳較新的資料：{exc}")
                break
            name = name or r.get("name")
            for row in r["rows"]:
                by_date[row["date"]] = row
            y, m = add_months(y, m, -1)
        if not by_date:
            raise NoDataError(f"{mk} 查無 {sid} 的日成交資料")

        rows = [by_date[d] for d in sorted(by_date)]
        atrs = atr_series(rows, ATR_PERIOD)
        out_rows = []
        for row, a in zip(rows, atrs):
            rec = dict(row)
            rec["atr14"] = round_or_none(a, 3)
            rec["atr14_pct"] = round_or_none(a / row["close"] * 100, 2) if (a is not None and row.get("close")) else None
            out_rows.append(rec)
        out_rows = out_rows[-days:]
        if len(out_rows) < days and not call.incomplete:
            call.warn(f"只找到 {len(out_rows)} 個交易日（要求 {days} 天），可能是上市時間較短。")
        closes = [r["close"] for r in out_rows if r.get("close") is not None]
        highs = [r["high"] for r in out_rows if r.get("high") is not None]
        lows = [r["low"] for r in out_rows if r.get("low") is not None]
        latest = out_rows[-1]
        return {
            "stock_id": sid,
            "name": name or None,
            "market": mk,
            "source": "twse STOCK_DAY" if mk == "TWSE" else "tpex 個股日成交",
            "units": {"price": "元", "volume": "股", "value": "元"},
            "order": "oldest_first",
            "days_requested": days,
            "days_returned": len(out_rows),
            "summary": {
                "latest_date": latest["date"],
                "latest_close": latest.get("close"),
                "atr14": latest.get("atr14"),
                "atr14_pct": latest.get("atr14_pct"),
                "period_high": max(highs) if highs else None,
                "period_low": min(lows) if lows else None,
                "period_return_pct": round((closes[-1] / closes[0] - 1) * 100, 2) if len(closes) >= 2 and closes[0] else None,
            },
            "atr_method": "ATR(14)，Wilder 平滑；TR = max(高−低, |高−前收|, |低−前收|)",
            "data": out_rows,
            "incomplete": call.incomplete,
            "warnings": call.warnings,
        }

    # ================================================================== 交易日
    async def _fmtqik_month(self, y: int, m: int) -> list[dict[str, Any]]:
        params = {"date": f"{y:04d}{m:02d}01", "response": "json"}
        res = await self.fetcher.get("twse", C.TWSE_FMTQIK_URL, params, ttl=self._ttl_for_month(y, m), accept=_twse_ok)
        return parse_twse_fmtqik(res.json())

    async def _recent_trading_days(self, n: int, call: _Call) -> list[str]:
        """用 TWSE FMTQIK 取得最近 n 個交易日（由舊到新）。上市櫃交易日相同。"""
        t = self._today()
        y, m = t.year, t.month
        found: list[str] = []
        for i in range(n // 15 + 3):
            if len(found) >= n:
                break
            try:
                rows = await self._fmtqik_month(y, m)
                found = [r["date"] for r in rows] + found
            except NoDataError:
                if i > 0:
                    break
            y, m = add_months(y, m, -1)
        if not found:
            raise NoDataError("TWSE FMTQIK 查不到最近的交易日")
        return sorted(set(found))[-n:]

    # ================================================================== 法人
    async def _t86_day(self, d: date) -> dict[str, dict[str, Any]]:
        params = {"date": d.strftime("%Y%m%d"), "selectType": "ALLBUT0999", "response": "json"}
        res = await self.fetcher.get("twse", C.TWSE_T86_URL, params, ttl=self._ttl_for_day(d), accept=_twse_ok)
        return parse_twse_t86(res.json())

    @staticmethod
    def _tpex_insti_params(style: str, d: date) -> dict[str, str]:
        if style == "new":
            return {"type": "Daily", "sect": "EW", "date": d.strftime("%Y/%m/%d"), "id": "", "response": "json"}
        return {"l": "zh-tw", "se": "EW", "t": "D", "d": f"{d.year - 1911}/{d.month:02d}/{d.day:02d}"}

    async def _tpex_insti_day(self, d: date) -> dict[str, dict[str, Any]]:
        errors: list[str] = []
        for ep in C.TPEX_INSTI_ENDPOINTS:
            try:
                res = await self.fetcher.get(
                    "tpex", ep["url"], self._tpex_insti_params(ep["style"], d), ttl=self._ttl_for_day(d), accept=_tpex_ok
                )
                return parse_tpex_insti(res.json())
            except NoDataError:
                raise
            except DataSourceError as exc:
                errors.append(str(exc))
        raise DataSourceError("TPEx 三大法人：所有端點都失敗 — " + " | ".join(errors), source="tpex")

    async def get_institutional_flows(self, stock_id: str, days: int = 20, market: str | None = None) -> dict[str, Any]:
        sid = validate_stock_id(stock_id)
        days = max(1, min(int(days), 120))
        mk = normalize_market(market) or await self._detect_market(sid)
        call = self._call()
        trading_days = await self._recent_trading_days(days, call)
        fetch_day = self._t86_day if mk == "TWSE" else self._tpex_insti_day
        results: dict[str, dict[str, Any]] = {}
        name = None
        errors: list[str] = []
        latest_day = trading_days[-1]
        for ds in reversed(trading_days):  # 由新到舊抓，時間不夠時保留最近的
            if results and call.over_budget():
                call.stop_for_budget(f"{ds}（含）以前的法人資料")
                break
            d = date.fromisoformat(ds)
            try:
                table = await fetch_day(d)
            except NoDataError as exc:
                if ds == latest_day:
                    call.warn(f"{ds} 的法人資料尚未公布（{exc}），不列入。")
                else:
                    call.incomplete = True
                    call.warn(f"{ds}：{exc}")
                continue
            except DataSourceError as exc:
                errors.append(f"{ds}：{exc}")
                call.incomplete = True
                continue
            row = table.get(sid)
            if row is None:
                results[ds] = {
                    "date": ds,
                    "in_report": False,
                    "foreign_net": None,
                    "foreign_dealer_net": None,
                    "investment_trust_net": None,
                    "dealer_net": None,
                    "total_net": None,
                }
            else:
                name = name or row.get("name")
                results[ds] = {"date": ds, "in_report": True, **{k: v for k, v in row.items() if k not in ("stock_id", "name")}}
        for e in errors:
            call.warn(e)
        if not any(r["in_report"] for r in results.values()):
            if errors and not results:
                raise DataSourceError(f"{mk} 三大法人資料全部抓取失敗：" + " | ".join(errors))
            if results:
                raise NoDataError(
                    f"最近 {len(results)} 個交易日的{'T86' if mk == 'TWSE' else 'TPEx 三大法人'}報表都沒有 {sid}"
                    "（請確認代號與市場別）"
                )
            raise NoDataError(f"{sid} 沒有可用的三大法人資料")
        if any(not r["in_report"] for r in results.values()):
            call.warn("in_report=false 的日子代表該日報表沒有這檔（通常是三大法人當日都沒有買賣），數值留空，不當成 0。")

        data = [results[d] for d in sorted(results)]

        def total(key: str) -> int:
            return sum(r[key] for r in data if r.get(key) is not None)

        streak = 0
        for r in reversed(data):
            v = r.get("total_net")
            if v is None or v == 0:
                break
            if streak == 0:
                streak = 1 if v > 0 else -1
            elif (v > 0) == (streak > 0):
                streak += 1 if v > 0 else -1
            else:
                break
        sums = {k: total(k) for k in ("foreign_net", "foreign_dealer_net", "investment_trust_net", "dealer_net", "total_net")}
        return {
            "stock_id": sid,
            "name": name,
            "market": mk,
            "source": "twse T86" if mk == "TWSE" else "tpex 三大法人買賣明細",
            "unit": "股（1 張 = 1000 股）",
            "order": "oldest_first",
            "days_requested": days,
            "days_returned": len(data),
            "summary": {
                "sum_shares": sums,
                "sum_lots": {k: round(v / 1000) for k, v in sums.items()},
                "total_net_streak_days": streak,
                "total_net_streak_note": "正數＝三大法人合計連續買超天數，負數＝連續賣超天數（從最新一天往回算）",
                "foreign_total_note": "foreign_net 不含外資自營商；外資合計 = foreign_net + foreign_dealer_net",
            },
            "data": data,
            "incomplete": call.incomplete,
            "warnings": call.warnings,
        }

    # ================================================================== 大盤
    async def _bfi82u_day(self, d: date) -> dict[str, Any]:
        params = {"type": "day", "dayDate": d.strftime("%Y%m%d"), "response": "json"}
        res = await self.fetcher.get("twse", C.TWSE_BFI82U_URL, params, ttl=self._ttl_for_day(d), accept=_twse_ok)
        return parse_twse_bfi82u(res.json())

    async def get_market_summary(self) -> dict[str, Any]:
        call = self._call()
        t = self._today()
        rows: list[dict[str, Any]] = []
        y, m = t.year, t.month
        for i in range(3):
            try:
                rows = (await self._fmtqik_month(y, m)) + rows
            except NoDataError:
                if i > 0:
                    break
            if len(rows) >= 6:
                break
            y, m = add_months(y, m, -1)
        if not rows:
            raise NoDataError("TWSE FMTQIK 查不到最近的大盤資料")
        rows.sort(key=lambda r: r["date"])
        latest = rows[-1]
        change_pct = None
        if latest.get("taiex") is not None and latest.get("change") is not None:
            prev = latest["taiex"] - latest["change"]
            change_pct = round(latest["change"] / prev * 100, 2) if prev else None

        institutional = None
        try:
            institutional = await self._bfi82u_day(date.fromisoformat(latest["date"]))
        except DataSourceError as exc:
            call.incomplete = True
            call.warn(f"三大法人買賣金額（BFI82U）{latest['date']} 抓取失敗：{exc}")
        return {
            "date": latest["date"],
            "market": "TWSE（上市）",
            "taiex": {
                "close": latest.get("taiex"),
                "change": latest.get("change"),
                "change_pct": change_pct,
            },
            "turnover": {
                "value": latest.get("value"),
                "value_billion": round(latest["value"] / 1e8, 1) if latest.get("value") is not None else None,
                "volume_shares": latest.get("volume"),
                "transactions": latest.get("transactions"),
                "units": "value 元；value_billion 億元；volume 股",
            },
            "institutional": institutional,
            "institutional_units": "元（buy 買進金額、sell 賣出金額、net 買賣差額）",
            "institutional_note": "foreign 不含外資自營商；dealer_self 自營商自行買賣、dealer_hedge 自營商避險",
            "recent_days": rows[-5:],
            "sources": ["twse FMTQIK", "twse BFI82U"],
            "incomplete": call.incomplete,
            "warnings": call.warnings,
        }

    # ================================================================== 月營收
    async def _openapi_revenue(self, market: str, call: _Call) -> list[dict[str, Any]] | None:
        """OpenAPI 最新一個月的月營收（全市場）。失敗回 None 並記警告（之後改用 MOPS）。"""
        key = ("openapi_revenue", market)
        if key in call.memo:
            return call.memo[key]
        source = "twse_openapi" if market == "TWSE" else "tpex_openapi"
        url = C.TWSE_OPENAPI_REVENUE_URL if market == "TWSE" else C.TPEX_OPENAPI_REVENUE_URL
        rows = None
        try:
            res = await self.fetcher.get(source, url, None, ttl=C.TTL_OPENAPI_REVENUE, accept=_nonempty_json_list_ok)
            rows = parse_openapi_revenue(res.json(), market)
        except DataSourceError as exc:
            call.warn(f"{label(source)} 月營收抓取失敗，改用 MOPS 月營收彙總表：{exc}")
        call.memo[key] = rows
        return rows

    async def _mops_revenue_page(self, market: str, y: int, m: int, page: str) -> list[dict[str, Any]]:
        """MOPS 彙總表的其中一頁（國內公司或 KY 股）。"""
        t = self._today()
        recent = month_index(y, m) >= month_index(t.year, t.month) - 2
        ttl = C.TTL_REVENUE_RECENT_MONTH if recent else C.TTL_HISTORY
        errors: list[str] = []
        nodata: NoDataError | None = None
        for idx in list(self._mops_template_order):
            url = C.MOPS_REVENUE_URL_TEMPLATES[idx].format(
                mkt=C.MOPS_MARKET_CODES[market], roc=y - 1911, month=m, page=page
            )
            try:
                res = await self.fetcher.get("mops", url, None, ttl=ttl, accept=_mops_ok, html=True)
                rows = parse_mops_revenue_html(res.text, market, y, m)
            except NoDataError as exc:
                nodata = exc
                continue
            except DataSourceError as exc:
                errors.append(str(exc))
                continue
            # 記住能用的網址，下次先試
            self._mops_template_order.remove(idx)
            self._mops_template_order.insert(0, idx)
            return rows
        if nodata is not None:
            raise NoDataError(str(nodata) + (f"（其他網址錯誤：{' | '.join(errors)}）" if errors else ""), source="mops")
        raise DataSourceError(f"MOPS {market} {ym_str(y, m)} 月營收：所有網址都失敗 — " + " | ".join(errors), source="mops")

    async def _mops_revenue(self, market: str, y: int, m: int, call: _Call) -> list[dict[str, Any]]:
        """某市場某月的全部公司：國內公司 + KY 股。KY 那頁抓取失敗時照樣回傳國內公司，但會標記不完整。"""
        rows = await self._mops_revenue_page(market, y, m, C.MOPS_PAGE_DOMESTIC)
        try:
            rows = rows + await self._mops_revenue_page(market, y, m, C.MOPS_PAGE_FOREIGN)
        except NoDataError:
            pass  # 這個月沒有 KY 股的表
        except DataSourceError as exc:
            call.incomplete = True
            call.warn(f"{market} {ym_str(y, m)} 的 KY 股月營收抓取失敗，這個月不含 KY 股：{exc}")
        return rows

    async def _revenue_row(
        self, sid: str, market: str, y: int, m: int, call: _Call, foreign: bool = False
    ) -> dict[str, Any] | None:
        """單一個股某月的月營收，沒有就回 None。先抓最可能有它的那一頁，找到就不抓另一頁。"""
        ym = ym_str(y, m)
        latest = {r["stock_id"]: r for r in (await self._openapi_revenue(market, call) or []) if r["year_month"] == ym}
        if latest:
            return enrich_revenue_row(latest[sid]) if sid in latest else None
        pages = (C.MOPS_PAGE_DOMESTIC, C.MOPS_PAGE_FOREIGN)
        failed: DataSourceError | None = None
        nodata: list[NoDataError] = []
        for page in reversed(pages) if foreign else pages:
            try:
                rows = await self._mops_revenue_page(market, y, m, page)
            except NoDataError as exc:
                nodata.append(exc)
                continue
            except DataSourceError as exc:
                failed = exc
                continue
            for r in rows:
                if r["stock_id"] == sid:
                    return enrich_revenue_row(r)
        if failed is not None:
            raise failed  # 有一頁沒抓到，不能說「表裡沒有這檔」
        if len(nodata) == len(pages):
            raise nodata[0]
        return None

    async def _revenue_month(self, market: str, y: int, m: int, call: _Call) -> dict[str, dict[str, Any]]:
        """某市場某月的全市場月營收 {stock_id: row}。優先用 OpenAPI（僅限它提供的那個月），否則 MOPS。"""
        key = ("revenue", market, y, m)
        if key in call.memo:
            v = call.memo[key]
            if isinstance(v, Exception):
                raise v
            return v
        ym = ym_str(y, m)
        try:
            oa = await self._openapi_revenue(market, call)
            rows = [r for r in (oa or []) if r["year_month"] == ym]
            if not rows:
                rows = await self._mops_revenue(market, y, m, call)
        except DataSourceError as exc:
            call.memo[key] = exc
            raise
        table = {r["stock_id"]: enrich_revenue_row(r) for r in rows}
        call.memo[key] = table
        return table

    def _default_latest_month(self) -> tuple[int, int]:
        """篩選預設月份：每月 10 日前公司還在申報，11 日起用上個月，否則用上上個月。"""
        t = self._today()
        back = 1 if t.day >= 11 else 2
        return add_months(t.year, t.month, -back)

    async def get_monthly_revenue(self, stock_id: str, months: int = 24, market: str | None = None) -> dict[str, Any]:
        sid = validate_stock_id(stock_id)
        months = max(1, min(int(months), 60))
        call = self._call()
        fixed = normalize_market(market) or self.cache.get_market(sid)
        candidates = [fixed] if fixed else list(MARKETS)
        chosen: str | None = None
        t = self._today()
        start = add_months(t.year, t.month, -1)
        rows: list[dict[str, Any]] = []
        errors: list[str] = []
        not_found_recent: list[str] = []
        for i in range(months + 2):
            if len(rows) >= months:
                break
            y, m = add_months(*start, -i)
            ym = ym_str(y, m)
            if rows and call.over_budget():
                call.stop_for_budget(f"{ym}（含）以前的月營收")
                break
            found = None
            fetch_failed = False
            for mk in [chosen] if chosen else candidates:
                try:
                    row = await self._revenue_row(sid, mk, y, m, call, foreign=bool(rows) and "KY" in (rows[0].get("name") or ""))
                except NoDataError as exc:
                    if rows:
                        call.warn(f"{ym}：{exc}")
                    else:
                        not_found_recent.append(f"{ym} {mk}：{exc}")
                    continue
                except DataSourceError as exc:
                    errors.append(f"{ym} {mk}：{exc}")
                    fetch_failed = True
                    continue
                if row is not None:
                    found = row
                    chosen = mk
                    break
            if found is not None:
                rows.append(found)
                continue
            if rows:
                if fetch_failed:
                    call.incomplete = True
                    call.warn(f"{ym} 月營收抓取失敗，只回傳較新的 {len(rows)} 個月。")
                else:
                    call.warn(f"{ym} 的月營收表沒有 {sid}（可能尚未上市櫃或當月未申報），停止往前查。")
                break
            if not fetch_failed:
                not_found_recent.append(f"{ym}：月營收表中沒有 {sid}（可能尚未公布）")
            if i >= 2:
                break
        if not rows:
            detail = " | ".join(errors + not_found_recent)
            if errors:
                raise DataSourceError(f"{sid} 月營收抓取失敗：{detail}")
            raise NoDataError(f"最近 3 個月的月營收彙總表都找不到 {sid}：{detail}")
        for e in errors:
            call.warn(e)
        if rows[0]["year_month"] != ym_str(*start):
            call.warn(f"{ym_str(*start)} 的月營收尚未公布或尚未申報，最新資料為 {rows[0]['year_month']}。")
        assert chosen is not None
        self.cache.set_market(sid, chosen, rows[0].get("name"))
        momentum = revenue_momentum(rows)
        keep = (
            "year_month", "revenue", "prev_month_revenue", "last_year_revenue", "mom_pct", "yoy_pct",
            "cum_revenue", "last_year_cum_revenue", "cum_yoy_pct", "note", "source",
        )
        return {
            "stock_id": sid,
            "name": rows[0].get("name"),
            "market": chosen,
            "industry": next((r.get("industry") for r in rows if r.get("industry")), None),
            "unit": "千元（新台幣）",
            "order": "newest_first",
            "months_requested": months,
            "months_returned": len(rows),
            "momentum": momentum,
            "data": [{k: r.get(k) for k in keep} for r in rows],
            "sources": sorted({r["source"] for r in rows}),
            "methodology": (
                "mom_pct=當月/上月−1；yoy_pct=當月/去年同月−1；cum_yoy_pct=累計/去年累計−1（%，用原始金額計算）；"
                "yoy_3m_pct=近3月合計/去年同期3月合計−1；yoy_positive_streak=從最新月往回連續年增>0的月數。"
            ),
            "incomplete": call.incomplete,
            "warnings": call.warnings,
        }

    async def screen_revenue_momentum(
        self,
        min_yoy: float = 20,
        consecutive: int = 3,
        top_n: int = 30,
        market: str | None = None,
        year_month: str | None = None,
        sort_by: str = "yoy",
        min_revenue: float = DEFAULT_MIN_REVENUE,
    ) -> dict[str, Any]:
        consecutive = int(consecutive)
        min_revenue = float(min_revenue)
        if min_revenue < 0:
            raise ValueError("min_revenue 不可小於 0（單位：千元）")
        if consecutive < 1 or consecutive > 12:
            raise ValueError("consecutive 必須介於 1 到 12")
        top_n = max(1, min(int(top_n), 200))
        sort_keys = {"yoy": "yoy_pct", "yoy_3m": "yoy_3m_pct", "cum_yoy": "cum_yoy_pct", "mom": "mom_pct", "revenue": "revenue"}
        if sort_by not in sort_keys:
            raise ValueError(f"sort_by 只能是 {list(sort_keys)}")
        call = self._call()
        if year_month:
            ty, tm = parse_roc_year_month(year_month)
            month_note = "使用指定月份"
        else:
            ty, tm = self._default_latest_month()
            month_note = "預設月份：每月 11 日起用上個月，10 日（含）前用上上個月（公司 10 日前申報完畢）"
        target = ym_str(ty, tm)
        n_months = max(consecutive, 3)
        mk_filter = normalize_market(market)
        markets = [mk_filter] if mk_filter else list(MARKETS)

        tables: dict[str, list[dict[str, dict[str, Any]]]] = {}
        used: list[str] = []
        for mk in markets:
            seq: list[dict[str, dict[str, Any]]] = []
            ok = True
            for k in range(n_months):
                y, m = add_months(ty, tm, -k)
                if call.over_budget():
                    call.stop_for_budget(f"{mk} {ym_str(y, m)} 以前的月營收")
                    ok = k >= consecutive
                    break
                try:
                    seq.append(await self._revenue_month(mk, y, m, call))
                except DataSourceError as exc:  # 含 NoDataError
                    call.warn(f"{mk} {ym_str(y, m)}：{exc}")
                    if k < consecutive:
                        ok = False
                    else:
                        call.incomplete = True
                    break
            if ok:
                tables[mk] = seq
                used.append(mk)
            else:
                call.incomplete = True
                call.warn(f"{mk} 缺少 {target} 往前 {consecutive} 個月的完整月營收，這次篩選不含 {mk}。")
        if not used:
            raise DataSourceError(f"{target} 月營收篩選失敗，沒有任何市場取得足夠資料：" + " | ".join(call.warnings))

        results = []
        universe = 0
        below_min_revenue = 0
        for mk in used:
            seq = tables[mk]
            for sid, latest in seq[0].items():
                universe += 1
                series = []
                for tbl in seq:
                    r = tbl.get(sid)
                    if r is None:
                        break
                    series.append(r)
                if len(series) < consecutive:
                    continue
                yoy = latest.get("yoy_pct")
                if yoy is None or yoy < min_yoy:
                    continue
                if any((r.get("yoy_pct") is None or r["yoy_pct"] <= 0) for r in series[:consecutive]):
                    continue
                if min_revenue > 0 and not _revenue_meets_minimum(latest, min_revenue):
                    below_min_revenue += 1
                    continue
                mom = revenue_momentum(series)
                results.append(
                    {
                        "stock_id": sid,
                        "name": latest.get("name"),
                        "market": mk,
                        "industry": latest.get("industry"),
                        "revenue": latest.get("revenue"),
                        "last_year_revenue": latest.get("last_year_revenue"),
                        "mom_pct": latest.get("mom_pct"),
                        "yoy_pct": yoy,
                        "cum_yoy_pct": latest.get("cum_yoy_pct"),
                        "yoy_3m_pct": mom.get("yoy_3m_pct"),
                        "yoy_positive_streak_in_window": mom.get("yoy_positive_streak"),
                        "yoy_history": [{"year_month": r["year_month"], "yoy_pct": r.get("yoy_pct")} for r in series],
                        "note": latest.get("note"),
                    }
                )
        skey = sort_keys[sort_by]
        results.sort(key=lambda r: (r.get(skey) is None, -(r.get(skey) or 0), r["stock_id"]))
        return {
            "year_month": target,
            "month_note": month_note,
            "criteria": {
                "min_yoy": min_yoy,
                "consecutive": consecutive,
                "rule": f"{target} 年增率 ≥ {min_yoy}%，且含 {target} 在內連續 {consecutive} 個月年增率 > 0",
                "min_revenue_thousand": min_revenue,
                "min_revenue_rule": (
                    f"{target} 當月營收與去年同月營收都 ≥ {min_revenue:,.0f} 千元（任一缺值也排除）"
                    if min_revenue > 0
                    else "不限營收規模"
                ),
                "sort_by": sort_by,
            },
            "unit": "千元（新台幣）",
            "markets": used,
            "universe_size": universe,
            "matched": len(results),
            "excluded_by_min_revenue": below_min_revenue,
            "returned": min(top_n, len(results)),
            "results": results[:top_n],
            "caution": (
                "年增率高可能來自去年同期基期低；min_revenue 已排除當月或去年同月營收低於門檻的公司，"
                "仍請搭配 revenue、last_year_revenue 與 yoy_3m_pct 判讀。"
            ),
            "incomplete": call.incomplete,
            "warnings": call.warnings,
        }

    # ================================================================== 重大訊息
    async def _announcement_feed(self, market: str) -> tuple[list[dict[str, Any]], list[str]]:
        source = "twse_openapi" if market == "TWSE" else "tpex_openapi"
        url = C.TWSE_OPENAPI_ANNOUNCEMENT_URL if market == "TWSE" else C.TPEX_OPENAPI_ANNOUNCEMENT_URL
        res = await self.fetcher.get(source, url, None, ttl=C.TTL_ANNOUNCEMENTS, accept=_json_list_ok)
        items, warnings = parse_openapi_announcements(res.json(), market)
        self.cache.save_announcements(market, items)
        return items, warnings

    async def _collect_announcements(self, day: str | None, markets: tuple[str, ...] = tuple(MARKETS)) -> dict[str, Any]:
        """取得某日（預設：來源最新一日）的重訊，預設兩個市場都抓。回傳 date / items / sources / warnings。"""
        feeds: dict[str, list[dict[str, Any]]] = {}
        errors: dict[str, str] = {}
        warnings: list[str] = []
        for mk in markets:
            try:
                items, w = await self._announcement_feed(mk)
                feeds[mk] = items
                warnings += w
            except DataSourceError as exc:
                errors[mk] = str(exc)

        today = self._today().isoformat()
        if day is None:
            dates = [it["date"] for items in feeds.values() for it in items]
            day = max(dates) if dates else today
        else:
            try:
                day = parse_tw_date(day).isoformat()
            except ValueError as exc:
                raise ValueError(f"date 格式不對：{day!r}（請用 YYYY-MM-DD）") from exc

        items: list[dict[str, Any]] = []
        sources: list[str] = []
        for mk in markets:
            lbl = "TWSE" if mk == "TWSE" else "TPEx"
            fetched_at = self.cache.announcement_day_fetched_at(mk, day)
            if mk in feeds:
                feed_dates = {it["date"] for it in feeds[mk]}
                if day in feed_dates:
                    items += self.cache.load_announcements(mk, day)
                    sources.append(mk.lower())
                    continue
                if (feed_dates and day > max(feed_dates)) or (not feed_dates and day == today):
                    items += self.cache.load_announcements(mk, day)
                    sources.append(mk.lower())
                    latest = max(feed_dates) if feed_dates else "（無資料）"
                    warnings.append(f"{lbl} 重訊來源目前最新日期為 {latest}，{day} 目前沒有重訊（也可能來源尚未更新）。")
                    continue
                if fetched_at is not None:
                    items += self.cache.load_announcements(mk, day)
                    sources.append(mk.lower())
                    warnings.append(
                        f"{lbl} OpenAPI 只提供最新一日，{day} 的資料來自本機快取（最後更新 "
                        f"{iso_taipei(datetime.fromtimestamp(fetched_at, C.TAIPEI_TZ))}，可能不完整）。"
                    )
                    continue
                warnings.append(
                    f"{lbl} OpenAPI 只提供最新一日（{sorted(feed_dates) or '無'}）的重訊，本機也沒有 {day} 的紀錄，無法取得。"
                )
            else:
                if fetched_at is not None:
                    items += self.cache.load_announcements(mk, day)
                    sources.append(mk.lower())
                    warnings.append(f"{lbl} 重訊抓取失敗（{errors[mk]}），改用本機快取（可能不完整）。")
                else:
                    warnings.append(f"{lbl} 重訊抓取失敗：{errors[mk]}")
        if not sources:
            raise DataSourceError(f"{day} 重大訊息：所有來源都無法取得 — " + " | ".join(warnings))
        items.sort(key=lambda x: x["published_at"], reverse=True)
        return {"date": day, "items": items, "sources": sources, "warnings": warnings}

    async def get_major_announcements(
        self, date: str | None = None, stock_id: str | None = None, max_content_chars: int = 500
    ) -> dict[str, Any]:
        sid = validate_stock_id(stock_id) if stock_id else None
        coll = await self._collect_announcements(date)
        items = [it for it in coll["items"] if sid is None or it["stock_id"] == sid]
        out = []
        for it in items:
            content = it.get("content") or ""
            truncated = bool(max_content_chars and max_content_chars > 0 and len(content) > max_content_chars)
            out.append(
                {
                    "stock_id": it["stock_id"],
                    "name": it["name"],
                    "market": it["market"],
                    "published_at": it["published_at"],
                    "title": it["title"],
                    "content": content[:max_content_chars] if truncated else content,
                    "content_truncated": truncated,
                    "content_length": len(content),
                    "clause": it.get("clause"),
                    "fact_date": it.get("fact_date"),
                    "url": it.get("url"),
                }
            )
        res: dict[str, Any] = {
            "date": coll["date"],
            "stock_id": sid,
            "count": len(out),
            "sources": coll["sources"],
            "order": "newest_first",
            "announcements": out,
            "warnings": coll["warnings"],
        }
        if sid and not out:
            res["note"] = f"來源正常，但 {coll['date']} 沒有 {sid} 的重大訊息。"
        return res

    async def export_announcements_json(
        self, date: str | None = None, markets: tuple[str, ...] = tuple(MARKETS)
    ) -> dict[str, Any]:
        coll = await self._collect_announcements(date, markets)
        doc = build_document(coll["date"], coll["items"], coll["sources"], iso_taipei(self.now()))
        out_dir = self.settings.announcements_dir
        existed = (out_dir / f"{doc['date']}.json").exists()
        path = write_document(doc, out_dir)
        by_market = {mk: sum(1 for a in doc["announcements"] if a["market"] == mk) for mk in MARKETS}
        return {
            "path": str(path),
            "date": doc["date"],
            "count": len(doc["announcements"]),
            "by_market": by_market,
            "sources": doc["sources"],
            "overwritten": existed,
            "schema": "SCHEMA-announcements.md（schema_version 1），寫檔前已驗證",
            "warnings": coll["warnings"],
        }
