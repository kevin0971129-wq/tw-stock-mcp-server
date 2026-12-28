"""集中設定：資料來源網址、限速、快取時間、資料夾位置。

網址改版時只要改這個檔案；`scripts/smoke_test.py` 可以逐一檢查每個來源。

大部分設定可以用環境變數覆寫（見 Settings.from_env）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import timedelta, timezone
from pathlib import Path

# 台灣沒有日光節約時間，用固定 +08:00 即可（Windows 也不需要另外安裝 tzdata）。
TAIPEI_TZ = timezone(timedelta(hours=8), name="Asia/Taipei")

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)

# ---------------------------------------------------------------------------
# 資料來源代號 → 顯示名稱（錯誤訊息會用到）
# ---------------------------------------------------------------------------
SOURCE_LABELS: dict[str, str] = {
    "twse": "TWSE 證交所",
    "twse_openapi": "TWSE OpenAPI",
    "tpex": "TPEx 櫃買中心",
    "tpex_openapi": "TPEx OpenAPI",
    "mops": "MOPS 公開資訊觀測站",
}

# 每個來源兩次請求之間至少間隔幾秒。
# TWSE 對短時間大量請求會暫時封鎖 IP（社群經驗約「5 秒 3 次」），所以設 2 秒。
DEFAULT_MIN_INTERVALS: dict[str, float] = {
    "twse": 2.0,
    "twse_openapi": 1.0,
    "tpex": 2.0,
    "tpex_openapi": 1.0,
    "mops": 2.0,
}

# ---------------------------------------------------------------------------
# TWSE（上市）— www.twse.com.tw 的 rwd JSON 端點
# 格式：stat / fields / data。2026-09-27 在本機實測可用。
# ---------------------------------------------------------------------------
TWSE_STOCK_DAY_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY"  # ?date=YYYYMMDD&stockNo=2330&response=json
TWSE_T86_URL = "https://www.twse.com.tw/rwd/zh/fund/T86"  # ?date=YYYYMMDD&selectType=ALLBUT0999&response=json
TWSE_FMTQIK_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK"  # ?date=YYYYMMDD&response=json
TWSE_BFI82U_URL = "https://www.twse.com.tw/rwd/zh/fund/BFI82U"  # ?type=day&dayDate=YYYYMMDD&response=json
TWSE_MI_INDEX_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"  # ?date=YYYYMMDD&type=ALLBUT0999&response=json（指數、漲跌家數、個股收盤）

# TWSE OpenAPI（JSON 陣列）。欄位名稱集中在 mappings.py
TWSE_OPENAPI_REVENUE_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"  # 上市公司每月營業收入彙總表（只有最新一個月）
TWSE_OPENAPI_ANNOUNCEMENT_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap04_L"  # 上市公司每日重大訊息（只有最新一日）

# ---------------------------------------------------------------------------
# TPEx（上櫃）
# TPEx 2024 年改版後的新網址放前面，舊版 php 網址當備援；程式會依序嘗試。
# ---------------------------------------------------------------------------
TPEX_OPENAPI_REVENUE_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O"  # 2026-12-24 本機驗證可用（以前誤寫成 mopsfe_，所以一直回 HTML）
TPEX_OPENAPI_ANNOUNCEMENT_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O"  # 2026-12-24 本機驗證可用（代號、名稱是英文欄位名，見 mappings.py）

# 個股日成交資訊。{code}=股票代號；日期參數格式見 services.py 的 _tpex_price_params
TPEX_DAILY_TRADING_ENDPOINTS: list[dict[str, str]] = [
    {"style": "new", "url": "https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock"},
    {"style": "old", "url": "https://www.tpex.org.tw/web/stock/aftertrading/daily_trading_info/st43_result.php"},
]
# 三大法人買賣明細（全市場、單日）
TPEX_INSTI_ENDPOINTS: list[dict[str, str]] = [
    {"style": "new", "url": "https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade"},
    {"style": "old", "url": "https://www.tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php"},
]

# ---------------------------------------------------------------------------
# MOPS 月營收彙總表（HTML，一個市場一個月一頁）
# MOPS 在 2025 年改版，舊版頁面搬到 mopsov.twse.com.tw，兩個都試。
# {mkt}: sii=上市、otc=上櫃；{roc}: 民國年；{month}: 1~12（不補 0）
# ---------------------------------------------------------------------------
MOPS_REVENUE_URL_TEMPLATES: list[str] = [
    # 2026-09-27 在本機實測：mopsov 可用（上市、上櫃都有）；mops.twse.com.tw 同路徑回 404，已移除。
    "https://mopsov.twse.com.tw/nas/t21/{mkt}/t21sc03_{roc}_{month}_{page}.html",
]
# 每個市場每個月分成兩頁：0=國內公司、1=國外公司（KY 股）。只抓 0 的話，世芯-KY 這類股票會查不到歷史營收。
MOPS_PAGE_DOMESTIC = "0"
MOPS_PAGE_FOREIGN = "1"
MOPS_MARKET_CODES = {"TWSE": "sii", "TPEx": "otc"}

# ---------------------------------------------------------------------------
# 快取時間（秒）
# ---------------------------------------------------------------------------
TTL_RECENT = 15 * 60  # 當月／當日資料：15 分鐘（盤後資料陸續更新）
TTL_HISTORY = 365 * 24 * 3600  # 已經結束的月份／日期：視為不會再變
TTL_OPENAPI_REVENUE = 6 * 3600
TTL_ANNOUNCEMENTS = 10 * 60
TTL_REVENUE_RECENT_MONTH = 12 * 3600  # 最近兩個月的月營收頁：公司陸續申報，12 小時更新一次


def _project_root() -> Path | None:
    """src/tw_stock_mcp/config.py → 專案根目錄（有 pyproject.toml 的那層）。"""
    root = Path(__file__).resolve().parents[2]
    return root if (root / "pyproject.toml").exists() else None


def default_data_dir() -> Path:
    env = os.environ.get("TW_STOCK_MCP_DATA_DIR")
    if env:
        return Path(env)
    root = _project_root()
    return (root / "data") if root else (Path.home() / ".tw-stock-mcp")  # 用 uvx／pip 安裝時，目前資料夾不一定能寫入


@dataclass
class Settings:
    data_dir: Path = field(default_factory=default_data_dir)
    cache_path: Path | None = None  # None → data_dir / "cache.db"
    user_agent: str = DEFAULT_USER_AGENT
    timeout_seconds: float = 20.0
    max_retries: int = 3  # 逾時、連線錯誤、HTTP 429/5xx 時重試
    backoff_base_seconds: float = 1.0  # 重試等待：1、2、4 秒…
    min_intervals: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_MIN_INTERVALS))
    time_budget_seconds: float = 45.0  # 單次工具呼叫最多花多久抓資料（避免 Claude 桌面版逾時）
    ca_bundle: str | None = None

    @property
    def db_path(self) -> Path:
        return self.cache_path or (self.data_dir / "cache.db")

    @property
    def announcements_dir(self) -> Path:
        return self.data_dir / "announcements"

    @classmethod
    def from_env(cls) -> "Settings":
        s = cls()
        if v := os.environ.get("TW_STOCK_MCP_USER_AGENT"):
            s.user_agent = v
        if v := os.environ.get("TW_STOCK_MCP_TIMEOUT"):
            s.timeout_seconds = float(v)
        if v := os.environ.get("TW_STOCK_MCP_TIME_BUDGET"):
            s.time_budget_seconds = float(v)
        if v := os.environ.get("TW_STOCK_MCP_MIN_INTERVAL"):
            # 一次覆寫所有來源（但不允許低於 1 秒）
            s.min_intervals = {k: max(1.0, float(v)) for k in s.min_intervals}
        s.ca_bundle = os.environ.get("TW_STOCK_MCP_CA_BUNDLE") or os.environ.get("SSL_CERT_FILE") or None
        return s
