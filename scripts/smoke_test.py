"""本機驗證腳本：逐一連線每個資料來源，印出成功或失敗。

用法（在專案資料夾）：
    uv run python scripts/smoke_test.py
    uv run python scripts/smoke_test.py --twse 2330 --tpex 6488
    uv run python scripts/smoke_test.py --skip-tools        # 只測資料來源，不跑 7 個工具
    uv run python scripts/smoke_test.py --only tpex         # 只測某一類：twse / openapi / tpex / mops / tools
    uv run python scripts/smoke_test.py --export-real       # 重訊 JSON 真的寫進 data/announcements/

預設使用「暫存」的快取檔，所以每個來源都會真的連線一次（不影響 data/cache.db）。
全部跑完大約 2~4 分鐘（每個來源有限速）。

看到 [FAIL] 時：
- HTTP 403 / 連線錯誤 → 網站擋下或網址改版，檢查 src/tw_stock_mcp/config.py
- 「欄位對應失敗」→ 依錯誤訊息列出的實際欄位名稱修改 src/tw_stock_mcp/mappings.py
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import logging
import sys
import tempfile
import time
import traceback
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tw_stock_mcp import config as C  # noqa: E402
from tw_stock_mcp.errors import DataSourceError, NoDataError  # noqa: E402
from tw_stock_mcp.parsers import (  # noqa: E402
    parse_mops_revenue_html,
    parse_openapi_announcements,
    parse_openapi_revenue,
    parse_tpex_insti,
    parse_tpex_trading,
    parse_twse_bfi82u,
    parse_twse_fmtqik,
    parse_twse_stock_day,
    parse_twse_t86,
)
from tw_stock_mcp.services import TwStockService  # noqa: E402
from tw_stock_mcp.utils import add_months, now_taipei  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows 主控台避免亂碼當掉
except Exception:  # pragma: no cover
    pass

RESULTS: list[tuple[str, bool, str]] = []
GROUPS = ("twse", "openapi", "tpex", "mops", "tools")
STATE = {"group": "", "only": set(GROUPS)}


def section(group: str, title: str) -> bool:
    STATE["group"] = group
    if group in STATE["only"]:
        print(f"\n== {title} ==")
        return True
    return False


def report(name: str, ok: bool, detail: str) -> None:
    RESULTS.append((name, ok, detail))
    tag = "[ OK ]" if ok else "[FAIL]"
    print(f"{tag} {name}\n       {detail}", flush=True)


async def check(name: str, coro_factory):
    if STATE["group"] not in STATE["only"]:
        return None
    t0 = time.monotonic()
    try:
        detail = await coro_factory()
        report(name, True, f"{detail}（{time.monotonic() - t0:.1f}s）")
        return True
    except NoDataError as exc:
        report(name, False, f"來源有回應但沒有資料：{exc}")
    except DataSourceError as exc:
        report(name, False, str(exc))
    except Exception as exc:  # noqa: BLE001
        report(name, False, f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=2)}")
    return False


def keys_hint(payload) -> str:
    if isinstance(payload, list) and payload and isinstance(payload[0], dict):
        return f"第一筆欄位：{list(payload[0].keys())}"
    if isinstance(payload, dict):
        return f"頂層 key：{list(payload.keys())[:10]}"
    return ""


async def main() -> int:
    ap = argparse.ArgumentParser(description="tw-stock-mcp 本機資料來源驗證")
    ap.add_argument("--twse", default="2330", help="上市測試代號（預設 2330）")
    ap.add_argument("--tpex", default="6488", help="上櫃測試代號（預設 6488）")
    ap.add_argument("--skip-tools", action="store_true", help="只測資料來源，不呼叫 7 個工具")
    ap.add_argument("--export-real", action="store_true", help="重訊 JSON 寫進 data/announcements/（預設寫到暫存資料夾）")
    ap.add_argument("--use-cache", action="store_true", help="使用 data/cache.db（預設用暫存快取，確保真的連線）")
    ap.add_argument("--verbose", action="store_true", help="顯示每次重試的訊息")
    ap.add_argument("--only", choices=GROUPS, action="append",
                    help="只測某一類來源，可重複指定，例如 --only tpex --only mops")
    args = ap.parse_args()
    STATE["only"] = set(args.only or GROUPS)
    if args.skip_tools:
        STATE["only"].discard("tools")
    logging.basicConfig(level=logging.INFO if args.verbose else logging.ERROR, format="       (log) %(message)s")

    settings = C.Settings.from_env()
    tmpdir = Path(tempfile.mkdtemp(prefix="tw-stock-smoke-"))
    # 快取：預設用暫存檔（確保每個來源都真的連線）；--use-cache 則用 data/cache.db
    settings.cache_path = settings.db_path if args.use_cache else tmpdir / "cache.db"
    # 重訊 JSON：預設寫到暫存資料夾；--export-real 才寫進 data/announcements/
    if not args.export_real:
        settings.data_dir = tmpdir / "data"
    settings.time_budget_seconds = 300  # smoke test 不限時

    svc = TwStockService.create(settings)
    f = svc.fetcher
    today = now_taipei().date()
    y, m = today.year, today.month
    py, pm = add_months(y, m, -1)
    print(f"tw-stock-mcp smoke test　{now_taipei():%Y-%m-%d %H:%M}（台北）")
    print(f"快取：{settings.db_path}")

    # ---------------------------------------------------------------- 1. TWSE
    latest_day: dict[str, date] = {}
    # 沒測 TWSE 時，用「最近一個平日」當作最新交易日（15:00 前用前一個平日）
    guess = today if now_taipei().hour >= 15 else today - timedelta(days=1)
    while guess.weekday() >= 5:
        guess -= timedelta(days=1)
    latest_day["d"] = guess
    section("twse", "TWSE 證交所")

    async def fmtqik():
        rows = []
        for yy, mm in ((y, m), (py, pm)):
            try:
                res = await f.get("twse", C.TWSE_FMTQIK_URL, {"date": f"{yy}{mm:02d}01", "response": "json"}, ttl=0, use_cache=False)
                rows = parse_twse_fmtqik(res.json())
                break
            except NoDataError:
                continue
        if not rows:
            raise NoDataError("近兩個月都沒有資料")
        last = rows[-1]
        latest_day["d"] = date.fromisoformat(last["date"])
        return f"最新 {last['date']} 加權指數 {last['taiex']:,}，成交值 {last['value'] / 1e8:,.0f} 億元"

    await check("TWSE FMTQIK 大盤成交資訊", fmtqik)

    async def stock_day():
        for yy, mm in ((y, m), (py, pm)):
            try:
                res = await f.get("twse", C.TWSE_STOCK_DAY_URL,
                                  {"date": f"{yy}{mm:02d}01", "stockNo": args.twse, "response": "json"}, ttl=0, use_cache=False)
                out = parse_twse_stock_day(res.json())
                r = out["rows"][-1]
                return f"{args.twse} {out['name']}：{len(out['rows'])} 天，最新 {r['date']} 收盤 {r['close']}"
            except NoDataError:
                continue
        raise NoDataError("近兩個月都沒有資料")

    await check(f"TWSE STOCK_DAY 個股日成交（{args.twse}）", stock_day)

    async def t86():
        d = latest_day["d"]
        res = await f.get("twse", C.TWSE_T86_URL, {"date": d.strftime("%Y%m%d"), "selectType": "ALLBUT0999", "response": "json"},
                          ttl=0, use_cache=False)
        t = parse_twse_t86(res.json())
        r = t.get(args.twse)
        return f"{d} 共 {len(t)} 檔；{args.twse} 三大法人合計 {r['total_net'] if r else '（不在報表）'} 股"

    await check("TWSE T86 三大法人買賣超（個股）", t86)

    async def bfi():
        d = latest_day["d"]
        res = await f.get("twse", C.TWSE_BFI82U_URL, {"type": "day", "dayDate": d.strftime("%Y%m%d"), "response": "json"},
                          ttl=0, use_cache=False)
        b = parse_twse_bfi82u(res.json())
        return f"{d} 三大法人合計買賣差額 {b['total']['net'] / 1e8:,.1f} 億元"

    await check("TWSE BFI82U 三大法人買賣金額", bfi)

    # ---------------------------------------------------------------- 2. OpenAPI
    section("openapi", "OpenAPI")
    for market, source, url_rev, url_ann in (
        ("TWSE", "twse_openapi", C.TWSE_OPENAPI_REVENUE_URL, C.TWSE_OPENAPI_ANNOUNCEMENT_URL),
        ("TPEx", "tpex_openapi", C.TPEX_OPENAPI_REVENUE_URL, C.TPEX_OPENAPI_ANNOUNCEMENT_URL),
    ):
        async def rev(source=source, url=url_rev, market=market):
            res = await f.get(source, url, None, ttl=0, use_cache=False)
            payload = res.json()
            try:
                rows = parse_openapi_revenue(payload, market)
            except DataSourceError as exc:
                raise DataSourceError(f"{exc}\n       {keys_hint(payload)}") from exc
            return f"{len(rows)} 家，資料月份 {rows[0]['year_month']}；{keys_hint(payload)}"

        async def ann(source=source, url=url_ann, market=market):
            res = await f.get(source, url, None, ttl=0, use_cache=False)
            payload = res.json()
            try:
                items, warns = parse_openapi_announcements(payload, market)
            except DataSourceError as exc:
                raise DataSourceError(f"{exc}\n       {keys_hint(payload)}") from exc
            days = sorted({i["date"] for i in items})
            extra = f"；警告 {len(warns)} 則" if warns else ""
            return f"{len(items)} 則，日期 {days}{extra}；{keys_hint(payload)}"

        await check(f"{market} OpenAPI 月營收 {url_rev}", rev)
        await check(f"{market} OpenAPI 重大訊息 {url_ann}", ann)

    # ---------------------------------------------------------------- 3. TPEx
    section("tpex", "TPEx 櫃買中心")
    for ep in C.TPEX_DAILY_TRADING_ENDPOINTS:
        async def tpex_price(ep=ep):
            for yy, mm in ((y, m), (py, pm)):
                params = TwStockService._tpex_price_params(ep["style"], args.tpex, yy, mm)
                try:
                    res = await f.get("tpex", ep["url"], params, ttl=0, use_cache=False)
                    out = parse_tpex_trading(res.json())
                    r = out["rows"][-1]
                    return f"{args.tpex} {out['name'] or ''}：{len(out['rows'])} 天，最新 {r['date']} 收盤 {r['close']}，量 {r['volume']:,} 股"
                except NoDataError:
                    continue
            raise NoDataError("近兩個月都沒有資料")

        await check(f"TPEx 個股日成交（{ep['style']}）{ep['url']}", tpex_price)

    for ep in C.TPEX_INSTI_ENDPOINTS:
        async def tpex_insti(ep=ep):
            d = latest_day["d"]
            res = await f.get("tpex", ep["url"], TwStockService._tpex_insti_params(ep["style"], d), ttl=0, use_cache=False)
            payload = res.json()
            try:
                t = parse_tpex_insti(payload)
            except DataSourceError as exc:
                raise DataSourceError(f"{exc}\n       {keys_hint(payload)}") from exc
            r = t.get(args.tpex)
            return f"{d} 共 {len(t)} 檔；{args.tpex} 合計 {r['total_net'] if r else '（不在報表）'} 股"

        await check(f"TPEx 三大法人（{ep['style']}）{ep['url']}", tpex_insti)

    # ---------------------------------------------------------------- 4. MOPS
    section("mops", "MOPS 月營收彙總表")
    ry, rm = add_months(y, m, -1 if today.day >= 11 else -2)
    for tpl in C.MOPS_REVENUE_URL_TEMPLATES:
        for (market, mkt), page in itertools.product(C.MOPS_MARKET_CODES.items(), (C.MOPS_PAGE_DOMESTIC, C.MOPS_PAGE_FOREIGN)):
            url = tpl.format(mkt=mkt, roc=ry - 1911, month=rm, page=page)

            async def mops(url=url, market=market):
                res = await f.get("mops", url, None, ttl=0, use_cache=False, html=True)
                rows = parse_mops_revenue_html(res.text, market, ry, rm)
                return f"{ry}-{rm:02d} {market} {len(rows)} 家，例：{rows[0]['stock_id']} {rows[0]['name']} 營收 {rows[0]['revenue']:,} 千元"

            await check(f"MOPS {market} {url}", mops)

    # ---------------------------------------------------------------- 5. 7 個工具
    if section("tools", "7 個 MCP 工具（實際呼叫）"):

        async def t_rev():
            o = await svc.get_monthly_revenue(args.twse, months=6)
            mo = o["momentum"]
            return f"{o['name']} 最新 {mo['latest_month']} 年增 {mo['yoy_pct']}%，連續年增 {mo['yoy_positive_streak']} 個月；warnings={len(o['warnings'])}"

        async def t_screen():
            o = await svc.screen_revenue_momentum(min_yoy=20, consecutive=3, top_n=5)
            top = ", ".join(
                f"{r['stock_id']}{r['name']}({r['yoy_pct']}%，營收 {r['revenue']:,}／去年 {r['last_year_revenue']:,} 千元)"
                for r in o["results"]
            )
            return (
                f"{o['year_month']} 市場 {o['markets']} 門檻 {o['criteria']['min_revenue_thousand']:,.0f} 千元，"
                f"符合 {o['matched']} 檔、因營收門檻排除 {o['excluded_by_min_revenue']} 檔；前 5：{top}"
            )

        async def t_screen_no_min():
            # 和上一項同月份，資料已在快取；關掉營收門檻，對照被排除的是不是小基期公司
            o = await svc.screen_revenue_momentum(min_yoy=20, consecutive=3, top_n=5, min_revenue=0)
            top = ", ".join(
                f"{r['stock_id']}{r['name']}({r['yoy_pct']}%，營收 {r['revenue']}／去年 {r['last_year_revenue']} 千元)"
                for r in o["results"]
            )
            return f"min_revenue=0：符合 {o['matched']} 檔；前 5：{top}"

        async def t_price():
            o = await svc.get_price_history(args.tpex, days=30)
            return f"{o['stock_id']} {o['market']} {o['days_returned']} 天，ATR14={o['summary']['atr14']}"

        async def t_flow():
            o = await svc.get_institutional_flows(args.twse, days=5)
            return f"{o['days_returned']} 天合計 {o['summary']['sum_lots']['total_net']} 張，連續 {o['summary']['total_net_streak_days']} 天"

        async def t_mkt():
            o = await svc.get_market_summary()
            return f"{o['date']} 加權 {o['taiex']['close']}（{o['taiex']['change_pct']}%）"

        async def t_ann():
            o = await svc.get_major_announcements(max_content_chars=50)
            return f"{o['date']} {o['count']} 則，sources={o['sources']}，warnings={len(o['warnings'])}"

        async def t_export():
            o = await svc.export_announcements_json()
            return f"寫入 {o['path']}（{o['count']} 則，sources={o['sources']}）"

        for name, fn in (
            ("get_monthly_revenue", t_rev),
            ("screen_revenue_momentum", t_screen),
            ("screen_revenue_momentum（min_revenue=0 對照）", t_screen_no_min),
            ("get_price_history（上櫃）", t_price),
            ("get_institutional_flows", t_flow),
            ("get_market_summary", t_mkt),
            ("get_major_announcements", t_ann),
            ("export_announcements_json", t_export),
        ):
            await check(name, fn)

    await svc.aclose()
    ok = sum(1 for _, good, _ in RESULTS if good)
    print(f"\n結果：{ok} / {len(RESULTS)} 項成功。")
    if ok < len(RESULTS):
        print("失敗項目：")
        for name, good, _detail in RESULTS:
            if not good:
                print(f"  - {name}")
        print("說明：同一類有多個備援網址時（TPEx new/old、MOPS mopsov/mops），只要其中一個 OK，工具就能運作；")
        print("      失敗的備援網址可以從 config.py 的清單移除，減少等待。")
        print("可以把上面的輸出整段貼給 Claude，請它依錯誤訊息修改 config.py / mappings.py。")
    print(json.dumps({"ok": ok, "total": len(RESULTS)}, ensure_ascii=False))
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
