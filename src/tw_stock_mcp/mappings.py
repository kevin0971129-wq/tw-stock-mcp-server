"""欄位對應表：把官方回應的「中文欄位名稱」對應到本 server 使用的英文 key。

★ 這是跑 smoke test 發現欄位不符時「唯一需要改的地方」。

規則：
- JSON 物件型（OpenAPI）：每個英文 key 對應一串「候選原始欄位名」，依序比對，先找到的用。
  比對時會忽略所有空白（包含全形空白），所以 "主旨 " 和 "主旨" 視為相同。
- 表格型（fields + data）：每個英文 key 對應 (候選表頭名稱, 後備欄位索引)。
  有表頭時「只」用表頭名稱比對（完全相符、忽略空白），找不到就報錯，不會默默用索引猜；
  只有回應完全沒有表頭（例如 TPEx 舊版 aaData）時才用後備索引。
- 必要欄位找不到時會丟出 FieldMappingError，錯誤訊息會列出實際收到的欄位名稱，照著改這裡即可。

標記：
  [已知] = 先前專案實際用過的格式
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# TWSE OpenAPI t187ap05_L 上市公司每月營業收入彙總表
# 金額單位：千元；資料年月為民國年月，例如 "11508"
# ---------------------------------------------------------------------------
TWSE_OPENAPI_REVENUE_FIELDS: dict[str, list[str]] = {
    "report_date": ["出表日期"],
    "year_month": ["資料年月"],
    "stock_id": ["公司代號"],
    "name": ["公司名稱"],
    "industry": ["產業別"],
    "revenue": ["營業收入-當月營收"],
    "prev_month_revenue": ["營業收入-上月營收"],
    "last_year_revenue": ["營業收入-去年當月營收"],
    "reported_mom_pct": ["營業收入-上月比較增減(%)"],
    "reported_yoy_pct": ["營業收入-去年同月增減(%)"],
    "cum_revenue": ["累計營業收入-當月累計營收"],
    "last_year_cum_revenue": ["累計營業收入-去年累計營收"],
    "reported_cum_yoy_pct": ["累計營業收入-前期比較增減(%)"],
    "note": ["備註"],
}
REVENUE_REQUIRED = ["year_month", "stock_id", "name", "revenue", "last_year_revenue"]

# TPEx OpenAPI 上櫃月營收
# 假設與 TWSE 同為 MOPS 來源、欄位相同；另外附上可能的英文欄位名當候選。
TPEX_OPENAPI_REVENUE_FIELDS: dict[str, list[str]] = {
    key: list(cands) for key, cands in TWSE_OPENAPI_REVENUE_FIELDS.items()
}
TPEX_OPENAPI_REVENUE_FIELDS["stock_id"] += ["SecuritiesCompanyCode", "CompanyCode"]
TPEX_OPENAPI_REVENUE_FIELDS["name"] += ["CompanyName", "CompanyAbbreviation"]

# ---------------------------------------------------------------------------
# TWSE OpenAPI t187ap04_L 上市公司每日重大訊息
# 發言日期為民國 7 碼（例如 "1150925"），發言時間為 6 碼（例如 "173012"）
# 已知部分 OpenAPI 欄位名稱尾端會帶空白（例如 "主旨 "），比對時會忽略。
# ---------------------------------------------------------------------------
TWSE_OPENAPI_ANNOUNCEMENT_FIELDS: dict[str, list[str]] = {
    "date": ["發言日期"],
    "time": ["發言時間"],
    "stock_id": ["公司代號"],
    "name": ["公司名稱"],
    "title": ["主旨"],
    "clause": ["符合條款"],
    "fact_date": ["事實發生日"],
    "content": ["說明"],
}
ANNOUNCEMENT_REQUIRED = ["date", "stock_id", "name", "title"]

TPEX_OPENAPI_ANNOUNCEMENT_FIELDS: dict[str, list[str]] = {
    key: list(cands) for key, cands in TWSE_OPENAPI_ANNOUNCEMENT_FIELDS.items()
}
TPEX_OPENAPI_ANNOUNCEMENT_FIELDS["stock_id"] += ["SecuritiesCompanyCode", "CompanyCode"]
TPEX_OPENAPI_ANNOUNCEMENT_FIELDS["name"] += ["CompanyName", "CompanyAbbreviation"]

# ---------------------------------------------------------------------------
# 表格型回應：(候選表頭, 後備索引)
# ---------------------------------------------------------------------------
# TWSE STOCK_DAY 個股日成交資訊 [已知]：股數、元
TWSE_STOCK_DAY_COLUMNS: dict[str, tuple[list[str], int]] = {
    "date": (["日期"], 0),
    "volume": (["成交股數"], 1),
    "value": (["成交金額"], 2),
    "open": (["開盤價"], 3),
    "high": (["最高價"], 4),
    "low": (["最低價"], 5),
    "close": (["收盤價"], 6),
    "change": (["漲跌價差"], 7),
    "transactions": (["成交筆數"], 8),
}

# TWSE T86 三大法人買賣超日報（個股）：單位＝股
TWSE_T86_COLUMNS: dict[str, tuple[list[str], int]] = {
    "stock_id": (["證券代號"], 0),
    "name": (["證券名稱"], 1),
    "foreign_net": (["外陸資買賣超股數(不含外資自營商)"], 4),
    "foreign_dealer_net": (["外資自營商買賣超股數"], 7),
    "investment_trust_net": (["投信買賣超股數"], 10),
    "dealer_net": (["自營商買賣超股數"], 11),
    "total_net": (["三大法人買賣超股數"], 18),
}

# TWSE FMTQIK 市場成交資訊 [已知]：股數、元、點
TWSE_FMTQIK_COLUMNS: dict[str, tuple[list[str], int]] = {
    "date": (["日期"], 0),
    "volume": (["成交股數"], 1),
    "value": (["成交金額"], 2),
    "transactions": (["成交筆數"], 3),
    "taiex": (["發行量加權股價指數"], 4),
    "change": (["漲跌點數"], 5),
}

# TWSE BFI82U 三大法人買賣金額統計 [已知]：元
TWSE_BFI82U_COLUMNS: dict[str, tuple[list[str], int]] = {
    "item": (["單位名稱"], 0),
    "buy": (["買進金額"], 1),
    "sell": (["賣出金額"], 2),
    "net": (["買賣差額"], 3),
}
# BFI82U 的列名稱 → 英文 key（列名以「開頭相符、忽略空白」比對）
TWSE_BFI82U_ROWS: dict[str, list[str]] = {
    "dealer_self": ["自營商(自行買賣)"],
    "dealer_hedge": ["自營商(避險)"],
    "investment_trust": ["投信"],
    "foreign": ["外資及陸資(不含外資自營商)"],
    "foreign_dealer": ["外資自營商"],
    "total": ["合計"],
}

# TPEx 個股日成交
# 新版 tables[0].fields；舊版 aaData 沒有表頭，用後備索引。
# 成交量單位是「張／仟股」、成交金額是「仟元」，程式會乘上 TPEX_TRADING_MULTIPLIERS 換成股、元。
TPEX_TRADING_COLUMNS: dict[str, tuple[list[str], int]] = {
    "date": (["日期"], 0),
    "volume": (["成交張數", "成交仟股"], 1),
    "value": (["成交仟元", "成交金額(仟元)"], 2),
    "open": (["開盤"], 3),
    "high": (["最高"], 4),
    "low": (["最低"], 5),
    "close": (["收盤"], 6),
    "change": (["漲跌"], 7),
    "transactions": (["筆數", "成交筆數"], 8),
}
TPEX_TRADING_MULTIPLIERS = {"volume": 1000, "value": 1000}

# TPEx 三大法人買賣明細單位＝股
TPEX_INSTI_COLUMNS: dict[str, tuple[list[str], int]] = {
    "stock_id": (["代號", "證券代號"], 0),
    "name": (["名稱", "證券名稱"], 1),
    "foreign_net": (["外資及陸資(不含外資自營商)-買賣超股數", "外資及陸資(不含外資自營商)買賣超股數"], 4),
    "foreign_dealer_net": (["外資自營商-買賣超股數", "外資自營商買賣超股數"], 7),
    "investment_trust_net": (["投信-買賣超股數", "投信買賣超股數"], 13),
    "dealer_net": (["自營商-買賣超股數", "自營商買賣超股數"], 22),
    "total_net": (["三大法人買賣超股數合計", "三大法人買賣超股數"], 23),
}

# ---------------------------------------------------------------------------
# MOPS 月營收彙總表 HTML（t21sc03）
# 每列資料的欄位順序（表頭是兩層合併儲存格，所以用位置對應）。金額單位：千元。
# ---------------------------------------------------------------------------
MOPS_REVENUE_COLUMN_INDEX: dict[str, int] = {
    "stock_id": 0,
    "name": 1,
    "revenue": 2,
    "prev_month_revenue": 3,
    "last_year_revenue": 4,
    "reported_mom_pct": 5,
    "reported_yoy_pct": 6,
    "cum_revenue": 7,
    "last_year_cum_revenue": 8,
    "reported_cum_yoy_pct": 9,
    "note": 10,
}
# 頁面裡必須出現這些字，才認定是月營收彙總表（避免把錯誤頁當成「沒資料」）
MOPS_REVENUE_REQUIRED_TEXT = ["當月營收", "去年當月營收"]
