# 重大訊息 JSON 格式

`export_announcements_json` 輸出的檔案格式。要改格式時，請同時更新這份文件、`data/announcements/sample.json` 和測試。

## 檔案位置

`data/announcements/YYYY-MM-DD.json`（例如 `data/announcements/2026-09-25.json`）

## 格式

```json
{
  "schema_version": 1,
  "date": "2026-09-25",
  "generated_at": "2026-09-25T19:05:12+08:00",
  "sources": ["twse", "tpex"],
  "announcements": [
    {
      "id": "twse-1234-20260925-01",
      "stock_id": "1234",
      "name": "範例電子",
      "market": "TWSE",
      "published_at": "2026-09-25T17:30:00+08:00",
      "title": "公告本公司董事會決議發放現金股利",
      "content": "完整重訊內文……",
      "url": null
    }
  ]
}
```

## 欄位規則

| 欄位 | 型別 | 規則 |
|---|---|---|
| `schema_version` | 整數 | 目前固定是 `1` |
| `date` | 字串 | `YYYY-MM-DD`，台北時間的交易日 |
| `generated_at` | 字串 | ISO 8601，帶 `+08:00` |
| `sources` | 字串陣列 | 這次實際成功抓到的來源，值只能是 `twse`、`tpex` |
| `announcements[].id` | 字串 | 同一個檔案裡不可重複，格式：`{market小寫}-{stock_id}-{YYYYMMDD}-{兩位流水號}` |
| `stock_id` | 字串 | 股票代號（字串，保留開頭的 0） |
| `name` | 字串 | 公司簡稱 |
| `market` | 字串 | `TWSE` 或 `TPEx` |
| `published_at` | 字串 | ISO 8601，帶 `+08:00` |
| `title` | 字串 | 重訊主旨，去掉頭尾空白 |
| `content` | 字串 | 重訊全文；抓不到全文時放空字串 `""`，不可以是 `null` |
| `url` | 字串或 `null` | 原文連結；沒有就放 `null` |

- `announcements` 依 `published_at` 由新到舊排序
- 當天沒有重訊時，`announcements` 是空陣列 `[]`，但檔案還是要產生
- 檔案編碼一律 UTF-8，不加 BOM
