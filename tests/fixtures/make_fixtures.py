"""產生 tests/fixtures/ 裡的範例回應檔。

⚠ 這些檔案是「依官方公開文件／過去使用經驗整理的格式」手工建構的範例，
   公司名稱（範例一號…）與所有數字都是虛構的，不是真實抓到的資料。
   格式是否與真實 API 完全一致，要在本機跑 scripts/smoke_test.py 才能確認。

重新產生：uv run python tests/fixtures/make_fixtures.py
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).parent
NOTE = "範例資料：依官方公開格式手工整理，數字為虛構，非真實抓取結果"


def roc(d: date, sep: str = "/") -> str:
    return f"{d.year - 1911}{sep}{d.month:02d}{sep}{d.day:02d}"


def weekdays(start: date, end: date) -> list[date]:
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def fmt_int(n: int) -> str:
    return f"{n:,}"


def fmt_chg(x: float) -> str:
    return f"+{x:.2f}" if x > 0 else (f"{x:.2f}" if x < 0 else " 0.00")


def write_json(name: str, obj: object) -> None:
    (HERE / name).write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


# ----------------------------------------------------------------- 日線
AUG = weekdays(date(2026, 8, 1), date(2026, 8, 31))
SEP = weekdays(date(2026, 9, 1), date(2026, 9, 24))


def price_series(days: list[date], start: float, seed: int) -> list[dict]:
    rows, close = [], start
    for i, d in enumerate(days):
        step = ((i * 7 + seed) % 11 - 5) * 0.4  # 決定性的假波動
        o = round(close + step * 0.3, 2)
        c = round(close + step, 2)
        h = round(max(o, c) + 1.0 + (i % 3) * 0.5, 2)
        low = round(min(o, c) - 0.8 - (i % 2) * 0.5, 2)
        vol = 1_000_000 + i * 12_345
        rows.append({"d": d, "o": o, "h": h, "l": low, "c": c, "chg": round(c - close, 2), "v": vol, "val": int(vol * c), "n": 5000 + i})
        close = c
    return rows


def twse_stock_day(sid: str, name: str, rows: list[dict], ym: tuple[int, int]) -> dict:
    y, m = ym
    return {
        "_fixture_note": NOTE,
        "stat": "OK",
        "date": f"{y}{m:02d}01",
        "title": f"{y - 1911}年{m:02d}月 {sid} {name}           各日成交資訊",
        "fields": ["日期", "成交股數", "成交金額", "開盤價", "最高價", "最低價", "收盤價", "漲跌價差", "成交筆數"],
        "data": [
            [roc(r["d"]), fmt_int(r["v"]), fmt_int(r["val"]), f"{r['o']:.2f}", f"{r['h']:.2f}", f"{r['l']:.2f}",
             f"{r['c']:.2f}", fmt_chg(r["chg"]), fmt_int(r["n"])]
            for r in rows
        ],
        "notes": ["符號說明:+/-/X表示漲/跌/不比價", "當日統計資訊含一般、零股、盤後定價、鉅額交易，不含拍賣、標購。"],
        "total": len(rows),
    }


def main() -> None:
    p1111 = price_series(AUG + SEP, 100.0, 3)
    write_json("twse_stock_day_1111_202608.json", twse_stock_day("1111", "範例一號", p1111[: len(AUG)], (2026, 8)))
    write_json("twse_stock_day_1111_202609.json", twse_stock_day("1111", "範例一號", p1111[len(AUG):], (2026, 9)))
    write_json("twse_stock_day_nodata.json", {"stat": "很抱歉，沒有符合條件的資料!", "_fixture_note": NOTE})

    # TPEx 5555：九月用新版格式（tables），八月用舊版 aaData 格式；量以「張」、值以「仟元」表示
    p5555 = price_series(AUG + SEP, 50.0, 5)

    def tpex_row(r: dict) -> list[str]:
        return [roc(r["d"]), fmt_int(r["v"] // 1000), fmt_int(r["val"] // 1000), f"{r['o']:.2f}", f"{r['h']:.2f}",
                f"{r['l']:.2f}", f"{r['c']:.2f}", f"{r['chg']:.2f}", fmt_int(r["n"])]

    write_json(
        "tpex_trading_5555_202609_new.json",
        {
            "_fixture_note": NOTE + "（TPEx 新版格式，待本機驗證）",
            "tables": [
                {
                    "title": "個股日成交資訊",
                    "date": "20260901",
                    "fields": ["日 期", "成交張數", "成交仟元", "開盤", "最高", "最低", "收盤", "漲跌", "筆數"],
                    "data": [tpex_row(r) for r in p5555[len(AUG):]],
                    "totalCount": len(SEP),
                }
            ],
            "code": "5555",
            "name": "範例五號",
            "date": "20260901",
            "stat": "ok",
        },
    )
    write_json(
        "tpex_trading_5555_202608_old.json",
        {
            "_fixture_note": NOTE + "（TPEx 舊版 aaData 格式，待本機驗證）",
            "stkNo": "5555",
            "stkName": "範例五號",
            "reportDate": "115/08",
            "iTotalRecords": len(AUG),
            "aaData": [tpex_row(r) for r in p5555[: len(AUG)]],
        },
    )
    write_json("tpex_nodata_new.json", {"tables": [{"title": "", "data": [], "fields": []}], "stat": "ok"})

    # ------------------------------------------------------------- 大盤 FMTQIK / BFI82U
    taiex = 22000.0
    fm = []
    for i, d in enumerate(SEP):
        chg = round(((i * 5) % 9 - 4) * 23.7, 2)
        taiex = round(taiex + chg, 2)
        fm.append([roc(d), fmt_int(5_000_000_000 + i * 1_000_000), fmt_int(400_000_000_000 + i * 3_000_000_000),
                   fmt_int(2_500_000 + i * 1000), f"{taiex:,.2f}", f"{chg:.2f}"])
    write_json(
        "twse_fmtqik_202609.json",
        {"_fixture_note": NOTE, "stat": "OK", "date": "20260901", "title": "115年09月市場成交資訊",
         "fields": ["日期", "成交股數", "成交金額", "成交筆數", "發行量加權股價指數", "漲跌點數"], "data": fm,
         "notes": ["當日統計資訊含一般、零股、盤後定價、鉅額交易，不含拍賣、標購。"]},
    )
    write_json(
        "twse_bfi82u_20260924.json",
        {"_fixture_note": NOTE, "stat": "OK", "date": "20260924", "title": "115年09月24日 三大法人買賣金額統計表",
         "fields": ["單位名稱", "買進金額", "賣出金額", "買賣差額"],
         "data": [
             ["自營商(自行買賣)", "3,000,000,000", "2,500,000,000", "500,000,000"],
             ["自營商(避險)", "8,000,000,000", "9,000,000,000", "-1,000,000,000"],
             ["投信", "5,000,000,000", "4,000,000,000", "1,000,000,000"],
             ["外資及陸資(不含外資自營商)", "120,000,000,000", "110,000,000,000", "10,000,000,000"],
             ["外資自營商", "0", "0", "0"],
             ["合計", "136,000,000,000", "125,500,000,000", "10,500,000,000"],
         ],
         "hints": "單位：元"},
    )

    # ------------------------------------------------------------- T86 / TPEx 三大法人
    t86_fields = [
        "證券代號", "證券名稱", "外陸資買進股數(不含外資自營商)", "外陸資賣出股數(不含外資自營商)",
        "外陸資買賣超股數(不含外資自營商)", "外資自營商買進股數", "外資自營商賣出股數", "外資自營商買賣超股數",
        "投信買進股數", "投信賣出股數", "投信買賣超股數", "自營商買賣超股數", "自營商買進股數(自行買賣)",
        "自營商賣出股數(自行買賣)", "自營商買賣超股數(自行買賣)", "自營商買進股數(避險)", "自營商賣出股數(避險)",
        "自營商買賣超股數(避險)", "三大法人買賣超股數",
    ]

    def t86_row(sid: str, name: str, f: int, t: int, dl: int) -> list[str]:
        vals = [f + 100000, 100000, f, 0, 0, 0, t + 5000, 5000, t, dl, dl + 1000, 1000, dl, 0, 0, 0, f + t + dl]
        return [sid, f"{name}          "] + [fmt_int(v) for v in vals]

    flows = {
        "20260922": [("1111", 120000, 30000, -5000), ("2222", -50000, 0, 2000)],
        "20260923": [("1111", 80000, 10000, 1000)],
        "20260924": [("1111", 200000, 20000, 3000), ("2222", 10000, 0, 0)],
    }
    names = {"1111": "範例一號", "2222": "範例二號"}
    for ds, lst in flows.items():
        write_json(
            f"twse_t86_{ds}.json",
            {"_fixture_note": NOTE, "stat": "OK", "date": ds, "title": f"{int(ds[:4]) - 1911}年{ds[4:6]}月{ds[6:]}日 三大法人買賣超日報",
             "fields": t86_fields, "data": [t86_row(s, names[s], *v) for s, *v in lst], "selectType": "ALLBUT0999"},
        )

    tpex_insti_fields = [
        "代號", "名稱",
        "外資及陸資(不含外資自營商)-買進股數", "外資及陸資(不含外資自營商)-賣出股數", "外資及陸資(不含外資自營商)-買賣超股數",
        "外資自營商-買進股數", "外資自營商-賣出股數", "外資自營商-買賣超股數",
        "外資及陸資-買進股數", "外資及陸資-賣出股數", "外資及陸資-買賣超股數",
        "投信-買進股數", "投信-賣出股數", "投信-買賣超股數",
        "自營商(自行買賣)-買進股數", "自營商(自行買賣)-賣出股數", "自營商(自行買賣)-買賣超股數",
        "自營商(避險)-買進股數", "自營商(避險)-賣出股數", "自營商(避險)-買賣超股數",
        "自營商-買進股數", "自營商-賣出股數", "自營商-買賣超股數",
        "三大法人買賣超股數合計",
    ]
    for i, ds in enumerate(["20260922", "20260923", "20260924"]):
        f, t, dl = -30000 + i * 20000, 5000, -1000
        vals = [f + 50000, 50000, f, 0, 0, 0, f + 50000, 50000, f, t + 1000, 1000, t, 0, 0, 0, 0, -dl, dl, 0, -dl, dl, f + t + dl]
        write_json(
            f"tpex_insti_{ds}_new.json",
            {"_fixture_note": NOTE + "（TPEx 新版格式與欄位名稱，待本機驗證）", "date": ds, "stat": "ok",
             "tables": [{"title": "三大法人買賣明細資訊", "date": ds, "fields": tpex_insti_fields,
                         "data": [["5555", "範例五號"] + [fmt_int(v) for v in vals]]}]},
        )

    # ------------------------------------------------------------- 月營收
    # 2026 年 1~8 月（ty）與 2025 年 1~8 月（ly），單位千元
    rev = {
        "1111": ([1000, 950, 1100, 1050, 1080, 1120, 1150, 1200], [1.10, 1.12, 1.15, 1.18, 1.20, 1.25, 1.30, 1.35]),
        "2222": ([2000] * 8, [1.05, 1.02, 1.03, 1.01, 1.04, 0.95, 1.10, 1.25]),
        "3333": ([3000] * 8, [1.02, 1.03, 1.04, 1.02, 1.03, 1.05, 1.08, 1.10]),
        "4444": ([10] * 8, [1.5, 1.5, 1.5, 1.5, 1.5, 2.0, 3.0, 4.0]),
        "5555": ([500] * 8, [1.1, 1.1, 1.1, 1.1, 1.1, 1.2, 1.3, 1.5]),
        "6666": ([0] * 8, None),
    }
    meta = {
        "1111": ("範例一號", "TWSE", "半導體業"),
        "2222": ("範例二號", "TWSE", "電子零組件業"),
        "3333": ("範例三號", "TWSE", "半導體業"),
        "4444": ("範例四號", "TWSE", "其他業"),
        "5555": ("範例五號", "TPEx", "光電業"),
        "6666": ("範例六號", "TPEx", "生技醫療業"),
    }

    def series(sid: str) -> tuple[list[int], list[int]]:
        ly, fac = rev[sid]
        ty = [100] * 8 if fac is None else [int(round(a * b)) for a, b in zip(ly, fac)]
        return ty, ly

    def pct(a: int, b: int) -> str:
        return f"{(a / b - 1) * 100:.2f}" if b else "-"

    def month_values(sid: str, m: int) -> dict:
        ty, ly = series(sid)
        i = m - 1
        prev = ty[i - 1] if i > 0 else 1000  # 2025/12 的營收（虛構）
        cum, lcum = sum(ty[: i + 1]), sum(ly[: i + 1])
        return {"rev": ty[i], "prev": prev, "ly": ly[i], "mom": pct(ty[i], prev), "yoy": pct(ty[i], ly[i]),
                "cum": cum, "lcum": lcum, "cyoy": pct(cum, lcum)}

    # TWSE OpenAPI t187ap05_L（最新月 = 2026-08）
    oa = []
    for sid in ("1111", "2222", "3333", "4444"):
        v = month_values(sid, 8)
        name, _, ind = meta[sid]
        oa.append({
            "出表日期": "1150910", "資料年月": "11508", "公司代號": sid, "公司名稱": name, "產業別": ind,
            "營業收入-當月營收": str(v["rev"]), "營業收入-上月營收": str(v["prev"]), "營業收入-去年當月營收": str(v["ly"]),
            "營業收入-上月比較增減(%)": v["mom"], "營業收入-去年同月增減(%)": v["yoy"],
            "累計營業收入-當月累計營收": str(v["cum"]), "累計營業收入-去年累計營收": str(v["lcum"]),
            "累計營業收入-前期比較增減(%)": v["cyoy"], "備註": "-",
        })
    write_json("twse_openapi_t187ap05_L.json", oa)

    # MOPS t21sc03 HTML（Big5 編碼），2026-03 ~ 2026-08，上市 sii / 上櫃 otc
    for mkt, market in (("sii", "TWSE"), ("otc", "TPEx")):
        for m in range(3, 9):
            by_ind: dict[str, list[str]] = {}
            for sid, (name, mk, ind) in meta.items():
                if mk != market:
                    continue
                v = month_values(sid, m)
                note = "新產品出貨增加" if (sid == "1111" and m == 8) else "-"
                by_ind.setdefault(ind, []).append(
                    f"<tr align=right><td align=center>{sid}</td><td align=left>{name}</td>"
                    f"<td nowrap>{fmt_int(v['rev'])}</td><td nowrap>{fmt_int(v['prev'])}</td><td nowrap>{fmt_int(v['ly'])}</td>"
                    f"<td nowrap>{v['mom']}</td><td nowrap>{v['yoy']}</td><td nowrap>{fmt_int(v['cum'])}</td>"
                    f"<td nowrap>{fmt_int(v['lcum'])}</td><td nowrap>{v['cyoy']}</td><td align=left>{note}</td></tr>"
                )
            tables = []
            for ind, trs in by_ind.items():
                tables.append(
                    "<table><tr><td><table class='hasBorder' border=0 width='100%'>\n"
                    f"<tr><th class='tt' colspan=11 align=left>產業別：{ind}</th></tr>\n"
                    "<tr><th rowspan=2>公司<br>代號</th><th rowspan=2>公司名稱</th><th colspan=5>營業收入</th>"
                    "<th colspan=3>累計營業收入</th><th rowspan=2>備註</th></tr>\n"
                    "<tr><th>當月營收</th><th>上月營收</th><th>去年當月營收</th><th>上月比較<br>增減(%)</th>"
                    "<th>去年同月<br>增減(%)</th><th>當月累計營收</th><th>去年累計營收</th><th>前期比較<br>增減(%)</th></tr>\n"
                    + "\n".join(trs)
                    + "\n<tr align=right><th colspan=2 class='tt'>合計</th><td>0</td><td>0</td><td>0</td><td>0</td>"
                    "<td>0</td><td>0</td><td>0</td><td>0</td><td></td></tr>\n</table></td></tr></table>"
                )
            html = (
                "<html><head><meta http-equiv='Content-Type' content='text/html; charset=big5'>"
                f"<title>{115}年{m}月營業收入統計表</title></head><body>\n"
                f"<!-- {NOTE}（MOPS t21sc03 格式，待本機驗證） -->\n<center>"
                f"<b>{'上市' if mkt == 'sii' else '上櫃'}公司 115年{m}月份 營業收入統計表</b><br>單位：仟元\n"
                + "\n".join(tables)
                + "\n</center></body></html>\n"
            )
            (HERE / f"mops_t21sc03_{mkt}_115_{m}.html").write_bytes(html.encode("cp950"))
    (HERE / "mops_security_block.html").write_bytes(
        "<html><body><center><h3>FOR SECURITY REASONS, THIS PAGE CAN NOT BE ACCESSED!</h3>因為安全性考量，您所執行的頁面無法呈現</center></body></html>".encode("cp950")
    )

    # ------------------------------------------------------------- 重大訊息
    content1 = "【範例資料，非真實公告】1.董事會決議日期：115/09/24 2.股利所屬年(季)度：115年上半年 3.普通股每股分派現金股利：新台幣2.5元。"
    twse_ann = [
        {"出表日期": "1150924", "發言日期": "1150924", "發言時間": "173012", "公司代號": "1111", "公司名稱": "範例一號",
         "主旨 ": "  【範例】公告本公司董事會決議配發現金股利  ", "符合條款": "第14款", "事實發生日": "1150924", "說明": content1},
        {"出表日期": "1150924", "發言日期": "1150924", "發言時間": "90510", "公司代號": "1111", "公司名稱": "範例一號",
         "主旨 ": "【範例】公告本公司代子公司取得機器設備", "符合條款": "第20款", "事實發生日": "1150923",
         "說明": "【範例資料，非真實公告】1.標的物名稱：生產設備一批 2.交易總金額：新台幣1.2億元。"},
        {"出表日期": "1150924", "發言日期": "1150924", "發言時間": "143000", "公司代號": "2222", "公司名稱": "範例二號",
         "主旨 ": "【範例】公告本公司新藥臨床試驗未達主要療效指標", "符合條款": "第51款", "事實發生日": "1150924", "說明": ""},
        {"出表日期": "1150924", "發言日期": "1150923", "發言時間": "180000", "公司代號": "3333", "公司名稱": "範例三號",
         "主旨 ": "【範例】前一日的重訊（應被日期過濾掉）", "符合條款": "第51款", "事實發生日": "1150923", "說明": "【範例資料】"},
    ]
    write_json("twse_openapi_t187ap04_L.json", twse_ann)
    tpex_ann = [
        {"出表日期": "1150924", "發言日期": "1150924", "發言時間": "161000", "公司代號": "5555", "公司名稱": "範例五號",
         "主旨": "【範例】澄清媒體報導", "符合條款": "第51款", "事實發生日": "1150924",
         "說明": "【範例資料，非真實公告】1.傳播媒體名稱：某財經媒體 2.澄清說明：該報導係媒體臆測。"},
    ]
    write_json("tpex_openapi_announcements.json", tpex_ann)
    print("fixtures written to", HERE)


if __name__ == "__main__":
    main()
