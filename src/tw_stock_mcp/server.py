"""MCP server 本體（FastMCP，stdio 傳輸）。

啟動：uv run tw-stock-mcp（或 uv run python -m tw_stock_mcp）
注意：stdio 模式下 stdout 是 MCP 協定通道，程式裡絕對不能 print 到 stdout；log 一律寫 stderr。
"""

from __future__ import annotations

import logging
import sys
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from .errors import DataSourceError
from .services import DEFAULT_MIN_REVENUE, TwStockService

log = logging.getLogger("tw_stock_mcp")

INSTRUCTIONS = """\
台股資料工具（上市 TWSE、上櫃 TPEx）：月營收與動能篩選、日線與 ATR、三大法人、大盤摘要、重大訊息。
所有數字都即時向官方來源（TWSE / TPEx / MOPS）抓取並存本機快取；抓不到會回傳錯誤，不會編造數字。
回傳中的 warnings / incomplete 代表資料不完整，分析時請一併說明。本工具不提供任何下單或交易功能。
"""

mcp = FastMCP("tw-stock", instructions=INSTRUCTIONS)

_service: TwStockService | None = None


def get_service() -> TwStockService:
    global _service
    if _service is None:
        _service = TwStockService.create()
    return _service


def set_service(service: TwStockService | None) -> None:
    """測試用：注入使用假資料來源的 service。"""
    global _service
    _service = service


async def _run(coro_factory) -> dict[str, Any]:
    try:
        return await coro_factory(get_service())
    except ValueError as exc:
        raise ToolError(f"參數錯誤：{exc}") from exc
    except DataSourceError as exc:
        raise ToolError(f"資料來源錯誤：{exc}") from exc


@mcp.tool()
async def get_monthly_revenue(stock_id: str, months: int = 24, market: str | None = None) -> dict[str, Any]:
    """查詢「單一個股」的月營收歷史與動能指標（上市、上櫃都可）。

    什麼時候用：使用者問某檔股票的月營收、營收成長、月增率、年增率、累計年增、營收趨勢、
    「連續幾個月年增」時。

    參數：
    - stock_id：股票代號，例如 "2330"
    - months：要幾個月（預設 24，最多 60），由最新月份往回
    - market：可省略自動判斷；或指定 "TWSE"（上市）/ "TPEx"（上櫃）

    回傳（金額單位：千元）：
    - data：每月 revenue、mom_pct（月增%）、yoy_pct（年增%）、cum_yoy_pct（累計年增%），由新到舊
    - momentum：最新月指標、yoy_3m_pct（近三月合計年增）、yoy_positive_streak（連續年增月數）、is_12m_high
    - warnings / incomplete：資料不完整時的說明

    第一次查 24 個月可能要 30~60 秒（每月一頁全市場資料，之後會快取）。
    """
    return await _run(lambda s: s.get_monthly_revenue(stock_id, months, market))


@mcp.tool()
async def screen_revenue_momentum(
    min_yoy: float = 20,
    consecutive: int = 3,
    top_n: int = 30,
    market: str | None = None,
    year_month: str | None = None,
    sort_by: str = "yoy",
    min_revenue: float = DEFAULT_MIN_REVENUE,
) -> dict[str, Any]:
    """全市場「月營收動能」選股篩選（上市＋上櫃）。

    什麼時候用：使用者問「營收動能最強」「連續 N 個月年增」「營收年增超過 X% 的有哪些」這類
    全市場選股問題時。

    條件：最新月年增率 ≥ min_yoy（%），且含最新月在內連續 consecutive 個月年增率 > 0，
    且最新月營收與去年同月營收都 ≥ min_revenue（千元）。

    參數：
    - min_yoy：最新月年增率門檻（%），預設 20
    - consecutive：連續年增為正的月數，預設 3
    - top_n：回傳前幾名，預設 30
    - market：省略＝上市＋上櫃；"TWSE" 或 "TPEx" 只看單一市場
    - year_month：指定月份 "YYYY-MM"；省略時 11 日起用上個月、10 日前用上上個月
    - sort_by：排序依據 "yoy"（預設）、"yoy_3m"（近三月合計年增）、"cum_yoy"、"mom"、"revenue"
    - min_revenue：營收門檻（千元），預設 100000（＝1 億元）。當月營收「和」去年同月營收都要 ≥ 門檻才納入，
      避免去年基期很小、年增率動輒上千上萬 % 的公司排在最前面；任一缺值也會排除。
      使用者明確要看小型公司時可調低，0 = 不限營收規模。

    回傳 results（每檔含 revenue、last_year_revenue、yoy_history 逐月年增率）、matched（符合條件總數）、
    excluded_by_min_revenue（其他條件都符合、只因營收門檻被排除的檔數）、warnings。
    """
    return await _run(
        lambda s: s.screen_revenue_momentum(min_yoy, consecutive, top_n, market, year_month, sort_by, min_revenue)
    )


@mcp.tool()
async def get_price_history(stock_id: str, days: int = 120, market: str | None = None) -> dict[str, Any]:
    """查詢個股日線（開高低收、成交量值）與 ATR(14)。

    什麼時候用：使用者問股價走勢、最近漲跌、波動度、ATR、停損停利距離、區間高低點時。

    參數：
    - stock_id：股票代號，例如 "2330"
    - days：交易日數（預設 120，最多 750）
    - market：可省略自動判斷；或 "TWSE" / "TPEx"

    回傳 data（由舊到新；volume 單位股、value 單位元）、每日 atr14 與 atr14_pct（ATR 佔收盤價 %），
    summary 有最新收盤、ATR、區間高低與區間報酬率。
    """
    return await _run(lambda s: s.get_price_history(stock_id, days, market))


@mcp.tool()
async def get_institutional_flows(stock_id: str, days: int = 20, market: str | None = None) -> dict[str, Any]:
    """查詢個股最近 N 個交易日的三大法人買賣超（外資、投信、自營商）。

    什麼時候用：使用者問某檔股票「法人怎麼買賣」「外資／投信有沒有在買」「籌碼」時。

    參數：
    - stock_id：股票代號
    - days：交易日數（預設 20，最多 120；每天一個請求，第一次 20 天約需 40 秒，之後有快取）
    - market：可省略自動判斷；或 "TWSE" / "TPEx"

    回傳 data（由舊到新，單位：股）與 summary（期間合計股數／張數、連續買超或賣超天數）。
    某天 in_report=false 表示當日報表沒有這檔，數值留空（不是 0）。
    """
    return await _run(lambda s: s.get_institutional_flows(stock_id, days, market))


@mcp.tool()
async def get_market_summary() -> dict[str, Any]:
    """查詢最新交易日的上市大盤摘要：加權指數、漲跌、成交值，以及三大法人買賣金額合計。

    什麼時候用：使用者問「今天大盤如何」「成交量多少」「外資今天買賣多少」「市場多空」時。
    回傳 recent_days 另附最近 5 個交易日的指數與成交值，可看短期趨勢。
    """
    return await _run(lambda s: s.get_market_summary())


@mcp.tool()
async def get_major_announcements(
    date: str | None = None, stock_id: str | None = None, max_content_chars: int = 500
) -> dict[str, Any]:
    """查詢上市櫃公司的重大訊息（主旨、內容、發言時間）。

    什麼時候用：使用者問「今天有哪些重大訊息」「某公司最近發了什麼公告」「哪些重訊看起來是利多」時。
    （利多利空請由你閱讀標題與內容後判斷，本工具只提供原文。）

    參數：
    - date：日期 "YYYY-MM-DD"；省略＝來源最新的一天。官方 OpenAPI 只提供最新一日，
      更早的日期只能查本機曾經抓過的紀錄。
    - stock_id：只看某一檔（可省略）
    - max_content_chars：每則內容最多回傳幾個字（預設 500，0 = 不截斷）

    回傳 announcements（由新到舊）、sources（實際成功的來源）、warnings。
    """
    return await _run(lambda s: s.get_major_announcements(date, stock_id, max_content_chars))


@mcp.tool()
async def export_announcements_json(date: str | None = None) -> dict[str, Any]:
    """把某日（預設：來源最新的一天）上市櫃重大訊息匯出成 data/announcements/YYYY-MM-DD.json。

    什麼時候用：使用者要「匯出今天的重訊」「產生重訊 JSON 給其他程式用」時。
    輸出格式嚴格遵守 SCHEMA-announcements.md（寫檔前會自動驗證）；當天沒有重訊也會產生檔案
    （announcements 為空陣列）。所有來源都失敗時不寫檔並回傳錯誤。

    回傳檔案路徑、筆數、sources、warnings。
    """
    return await _run(lambda s: s.export_announcements_json(date))


TOOL_NAMES = (
    "get_monthly_revenue",
    "screen_revenue_momentum",
    "get_price_history",
    "get_institutional_flows",
    "get_market_summary",
    "get_major_announcements",
    "export_announcements_json",
)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    log.info("tw-stock-mcp 啟動（stdio）")
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
