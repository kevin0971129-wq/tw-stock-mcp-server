# tests/fixtures：範例回應（非真實資料）

這裡的檔案全部是 **依官方公開文件／過去使用經驗整理的格式，手工建構的範例**：

- 公司名稱（範例一號…範例六號）、代號（1111、5555…）與所有數字都是虛構的。
- **不是**從 TWSE / TPEx / MOPS 真實抓到的回應。
- JSON 檔裡的 `_fixture_note` 欄位、HTML 檔裡的註解都有標註這件事。
- 用途：測試「解析」與「指標計算」的程式邏輯。格式是否與真實 API 一致，
  要在本機跑 `uv run python scripts/smoke_test.py` 才能確認。

重新產生：`uv run python tests/fixtures/make_fixtures.py`

| 檔案 | 模擬的來源 |
|---|---|
| `twse_stock_day_*`、`twse_fmtqik_*`、`twse_bfi82u_*`、`twse_t86_*` | TWSE 網站 JSON |
| `twse_openapi_*` | TWSE OpenAPI |
| `tpex_*` | TPEx 新版（tables）與舊版（aaData） |
| `mops_t21sc03_*` | MOPS 月營收彙總表（Big5） |
