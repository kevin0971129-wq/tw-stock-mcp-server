"""重大訊息 JSON 匯出（格式嚴格遵守 SCHEMA-announcements.md，schema_version = 1）。

SCHEMA 重點：
- 檔案：data/announcements/YYYY-MM-DD.json，UTF-8、不加 BOM
- 頂層只有 schema_version / date / generated_at / sources / announcements
- id = {market小寫}-{stock_id}-{YYYYMMDD}-{兩位流水號}，檔案內不可重複
  → 流水號：同一市場、同一檔股票、同一天，依發言時間「由舊到新」編 01、02…
    （這樣當天稍後新增的重訊不會改到早先重訊的 id）
- announcements 依 published_at 由新到舊排序
- 當天沒有重訊：announcements = []，檔案照樣產生
- sources：這次「實際成功」取得資料的來源（twse / tpex）
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
TOP_LEVEL_KEYS = ("schema_version", "date", "generated_at", "sources", "announcements")
ITEM_KEYS = ("id", "stock_id", "name", "market", "published_at", "title", "content", "url")
ALLOWED_SOURCES = ("twse", "tpex")
ALLOWED_MARKETS = ("TWSE", "TPEx")
_ISO_0800_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?\+08:00$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_STOCK_RE = re.compile(r"^[0-9A-Z]+$")


def build_document(
    day: str, items: list[dict[str, Any]], sources: list[str], generated_at: str
) -> dict[str, Any]:
    """把內部重訊資料（parsers.parse_openapi_announcements 的格式）組成 SCHEMA 格式的 dict。

    items 只會保留 date == day 的重訊；重複（同市場、代號、時間、主旨）會去除。
    """
    uniq: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for it in items:
        if it.get("date") != day:
            continue
        key = (it["market"], it["stock_id"], it["published_at"], it["title"].strip())
        uniq.setdefault(key, it)

    # 依 (市場, 代號) 分組，組內由舊到新編流水號
    ymd = day.replace("-", "")
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for it in uniq.values():
        groups.setdefault((it["market"], it["stock_id"]), []).append(it)
    out: list[dict[str, Any]] = []
    for (market, sid), group in groups.items():
        group.sort(key=lambda x: (x["published_at"], x["title"]))
        if len(group) > 99:
            raise ValueError(f"{sid} 當天重訊超過 99 則，無法用兩位流水號編 id")
        for seq, it in enumerate(group, start=1):
            out.append(
                {
                    "id": f"{market.lower()}-{sid}-{ymd}-{seq:02d}",
                    "stock_id": sid,
                    "name": it["name"].strip(),
                    "market": market,
                    "published_at": it["published_at"],
                    "title": it["title"].strip(),
                    "content": it.get("content") or "",
                    "url": it.get("url") or None,
                }
            )
    # 由新到舊；同一時間則依 id 排，讓輸出穩定
    out.sort(key=lambda x: x["id"])
    out.sort(key=lambda x: datetime.fromisoformat(x["published_at"]), reverse=True)

    ordered_sources = [s for s in ALLOWED_SOURCES if s in set(sources)]
    return {
        "schema_version": SCHEMA_VERSION,
        "date": day,
        "generated_at": generated_at,
        "sources": ordered_sources,
        "announcements": out,
    }


def validate_document(doc: Any) -> list[str]:
    """檢查 dict 是否符合 SCHEMA-announcements.md。回傳錯誤清單（空＝通過）。

    寫檔前一定會跑這個檢查；不通過就不寫檔。
    """
    errs: list[str] = []
    if not isinstance(doc, dict):
        return ["頂層必須是 JSON 物件"]
    keys = set(doc.keys())
    for k in TOP_LEVEL_KEYS:
        if k not in keys:
            errs.append(f"缺少頂層欄位 {k}")
    for k in keys - set(TOP_LEVEL_KEYS):
        errs.append(f"多了 SCHEMA 沒有的頂層欄位 {k}")

    sv = doc.get("schema_version")
    if not (isinstance(sv, int) and not isinstance(sv, bool) and sv == SCHEMA_VERSION):
        errs.append(f"schema_version 必須是整數 1，實際為 {sv!r}")

    day = doc.get("date")
    if not (isinstance(day, str) and _DATE_RE.match(day) and _valid_date(day)):
        errs.append(f"date 必須是 YYYY-MM-DD，實際為 {day!r}")
        day = None

    ga = doc.get("generated_at")
    if not _valid_iso_0800(ga):
        errs.append(f"generated_at 必須是帶 +08:00 的 ISO 8601，實際為 {ga!r}")

    sources = doc.get("sources")
    if not isinstance(sources, list) or not all(isinstance(s, str) for s in sources):
        errs.append("sources 必須是字串陣列")
        sources = []
    else:
        bad = [s for s in sources if s not in ALLOWED_SOURCES]
        if bad:
            errs.append(f"sources 只能是 twse、tpex，出現 {bad}")
        if len(set(sources)) != len(sources):
            errs.append("sources 有重複值")

    anns = doc.get("announcements")
    if not isinstance(anns, list):
        errs.append("announcements 必須是陣列")
        return errs

    ids: set[str] = set()
    prev_dt: datetime | None = None
    for i, a in enumerate(anns):
        where = f"announcements[{i}]"
        if not isinstance(a, dict):
            errs.append(f"{where} 必須是物件")
            continue
        akeys = set(a.keys())
        for k in ITEM_KEYS:
            if k not in akeys:
                errs.append(f"{where} 缺少欄位 {k}")
        for k in akeys - set(ITEM_KEYS):
            errs.append(f"{where} 多了 SCHEMA 沒有的欄位 {k}")

        sid = a.get("stock_id")
        if not (isinstance(sid, str) and _STOCK_RE.match(sid)):
            errs.append(f"{where}.stock_id 必須是代號字串，實際為 {sid!r}")
        name = a.get("name")
        if not (isinstance(name, str) and name.strip()):
            errs.append(f"{where}.name 必須是非空字串")
        market = a.get("market")
        if market not in ALLOWED_MARKETS:
            errs.append(f"{where}.market 必須是 TWSE 或 TPEx，實際為 {market!r}")
        elif isinstance(sources, list) and market.lower() not in sources:
            errs.append(f"{where}.market={market} 但 sources 沒有 {market.lower()}")
        pa = a.get("published_at")
        if not _valid_iso_0800(pa):
            errs.append(f"{where}.published_at 必須是帶 +08:00 的 ISO 8601，實際為 {pa!r}")
        else:
            dt = datetime.fromisoformat(pa)
            if prev_dt is not None and dt > prev_dt:
                errs.append(f"{where} 排序錯誤：announcements 必須依 published_at 由新到舊")
            prev_dt = dt
        title = a.get("title")
        if not (isinstance(title, str) and title and title == title.strip()):
            errs.append(f"{where}.title 必須是去掉頭尾空白的非空字串")
        if not isinstance(a.get("content"), str):
            errs.append(f"{where}.content 必須是字串（抓不到全文放 \"\"，不可以是 null）")
        url = a.get("url")
        if not (url is None or isinstance(url, str)):
            errs.append(f"{where}.url 必須是字串或 null")

        aid = a.get("id")
        if not isinstance(aid, str):
            errs.append(f"{where}.id 必須是字串")
            continue
        if aid in ids:
            errs.append(f"{where}.id 重複：{aid}")
        ids.add(aid)
        if isinstance(market, str) and isinstance(sid, str) and day:
            pattern = rf"^{re.escape(market.lower())}-{re.escape(sid)}-{day.replace('-', '')}-\d{{2}}$"
            if not re.match(pattern, aid):
                errs.append(f"{where}.id 格式應為 {{market小寫}}-{{stock_id}}-{{YYYYMMDD}}-{{兩位流水號}}，實際為 {aid!r}")
    return errs


def _valid_date(s: str) -> bool:
    try:
        date.fromisoformat(s)
        return True
    except ValueError:
        return False


def _valid_iso_0800(s: Any) -> bool:
    if not isinstance(s, str) or not _ISO_0800_RE.match(s):
        return False
    try:
        datetime.fromisoformat(s)
        return True
    except ValueError:
        return False


def dumps_document(doc: dict[str, Any]) -> bytes:
    """序列化成 UTF-8（不加 BOM）、LF 換行的 bytes。"""
    return (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def write_document(doc: dict[str, Any], out_dir: Path) -> Path:
    """驗證後寫入 out_dir/YYYY-MM-DD.json（先寫暫存檔再改名，避免寫到一半的檔案）。"""
    errs = validate_document(doc)
    if errs:
        raise ValueError("輸出不符合 SCHEMA-announcements.md，未寫檔：" + "；".join(errs[:10]))
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{doc['date']}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_bytes(dumps_document(doc))
    os.replace(tmp, path)
    return path
