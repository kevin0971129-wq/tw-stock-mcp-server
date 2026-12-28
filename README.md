# tw-stock-mcp

讓 Claude（或任何支援 MCP 的程式）直接查台股公開資料：月營收、股價、三大法人、大盤、重大訊息。

*An MCP server for Taiwan stock market data from TWSE, TPEx and MOPS: monthly revenue, daily prices, institutional flows, market summary and company announcements. Runs locally over stdio, needs no API key, and never places orders.*

接上之後可以直接用中文問：

- 「這個月營收動能最強、而且連續三個月年增的有哪幾檔？」
- 「2330 最近 20 天法人怎麼買賣？」
- 「今天有哪些公司發重大訊息？」

## 特色

- **上市、上櫃都查得到**，月營收也包含 KY 股。
- **不編數字**：抓不到就回傳錯誤；只抓到一部分會標 `incomplete: true` 並說明原因，缺值是 `null`，不補 0。
- **對來源網站客氣**：每個來源有請求間隔，抓過的資料存在本機快取。
- **只讀公開資料**：不需要 API key，沒有下單功能，也不會把你的資料上傳到別的地方。

## 安裝

需要 [uv](https://docs.astral.sh/uv/) 和 Git。打開 Claude 桌面版的設定檔（Settings → Developer → Edit Config），加入：

```json
{
  "mcpServers": {
    "tw-stock": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/kevin0971129-wq/tw-stock-mcp-server", "tw-stock-mcp"]
    }
  }
}
```

存檔後完全結束 Claude 桌面版再重開。找不到 `uvx` 的話，把 `command` 換成完整路徑（Windows 用 `where.exe uvx` 查，macOS／Linux 用 `which uvx`）。

## 工具

| 工具 | 功能 | 資料來源 |
|---|---|---|
| `get_monthly_revenue` | 個股月營收、月增、年增、累計年增、連續年增月數 | TWSE／TPEx OpenAPI、MOPS |
| `screen_revenue_momentum` | 全市場月營收動能篩選 | 同上 |
| `get_price_history` | 日線與 ATR(14) | TWSE、TPEx |
| `get_institutional_flows` | 個股三大法人買賣超 | TWSE、TPEx |
| `get_market_summary` | 加權指數、成交值、三大法人買賣金額 | TWSE |
| `get_major_announcements` | 重大訊息 | TWSE／TPEx OpenAPI |
| `export_announcements_json` | 把重大訊息存成 JSON（[格式](SCHEMA-announcements.md)） | 同上 |

## 使用上的限制

- **第一次查比較慢**：24 個月營收要抓很多頁，單次超過 45 秒會先回傳已抓到的部分，再問一次就會接著抓。
- **重大訊息只有最新一日**：官方 OpenAPI 不提供歷史資料，以前的日期只查得到本機抓過的紀錄。
- **來源網站會改版**：欄位或網址變了，工具會回報錯誤。欄位對應在 `mappings.py`，網址在 `config.py`。

## 設定（環境變數）

| 變數 | 用途 | 預設 |
|---|---|---|
| `TW_STOCK_MCP_DATA_DIR` | 快取與匯出的資料夾 | `~/.tw-stock-mcp`；從原始碼執行時是專案的 `data/` |
| `TW_STOCK_MCP_TIMEOUT` | 單次連線逾時秒數 | 20 |
| `TW_STOCK_MCP_TIME_BUDGET` | 單次工具呼叫最多花幾秒 | 45 |
| `TW_STOCK_MCP_MIN_INTERVAL` | 請求間隔秒數（最低 1） | 網站 2、OpenAPI 1 |
| `TW_STOCK_MCP_USER_AGENT` | 自訂 User-Agent | 一般瀏覽器字串 |
| `TW_STOCK_MCP_CA_BUNDLE` | 自訂 CA 憑證檔 | certifi |

## 開發

```bash
uv sync
uv run pytest                        # 離線測試，用虛構的範例資料
uv run python scripts/smoke_test.py  # 真的連線，逐一檢查每個資料來源（約 2～4 分鐘）
```

歡迎開 issue 或 PR。回報問題時，附上 `smoke_test.py` 的輸出最有幫助。

## 注意

資料來自證交所、櫃買中心和公開資訊觀測站，正確性以官方公布為準，使用時請遵守各網站的使用條款。本專案與這些機構無關，內容不是投資建議。

授權：[MIT](LICENSE)
