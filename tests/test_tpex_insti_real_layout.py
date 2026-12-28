"""TPEx 三大法人：新版端點重複表頭的位置對應（欄位順序以 2026-09-24 實際回應驗證）。"""

from tw_stock_mcp.parsers import parse_tpex_insti

FIELDS = ["代號", "名稱"] + ["買進股數", "賣出股數", "買賣超股數"] * 7 + ["三大法人買賣超股數合計"]
# 依實際回應的欄位結構排列；數字為驗證加總關係用的範例
ROW = ["6488", "環球晶", "2,365,104", "4,727,374", "-2,362,270", "0", "0", "0",
       "2,365,104", "4,727,374", "-2,362,270", "0", "11,000", "-11,000",
       "9,800", "131,796", "-121,996", "324,162", "440,170", "-116,008",
       "333,962", "571,966", "-238,004", "-2,611,274"]


def test_duplicate_headers_use_positions():
    payload = {"stat": "ok", "tables": [{"fields": FIELDS, "data": [ROW]}]}
    rec = parse_tpex_insti(payload)["6488"]
    assert rec["foreign_net"] == -2362270
    assert rec["foreign_dealer_net"] == 0
    assert rec["investment_trust_net"] == -11000
    assert rec["dealer_net"] == -238004
    assert rec["total_net"] == -2611274
    assert rec["foreign_net"] + rec["foreign_dealer_net"] + rec["investment_trust_net"] + rec["dealer_net"] == rec["total_net"]
