"""export_announcements_json 的輸出必須符合 SCHEMA-announcements.md 的每一條規則。

這裡的檢查是「照著 SCHEMA 文件逐條手寫」的，刻意不呼叫程式裡的 validate_document，
避免用同一段程式碼驗證自己。另外也用 data/announcements/sample.json 確認這些檢查本身是對的。
"""

import json
import re
from datetime import date, datetime
from pathlib import Path

import pytest

from tw_stock_mcp.announcements import build_document, validate_document
from tw_stock_mcp.errors import DataSourceError

pytestmark = pytest.mark.anyio

REPO = Path(__file__).resolve().parents[1]
SAMPLE = REPO / "data" / "announcements" / "sample.json"
ISO_0800 = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?\+08:00$")


def check_schema_rules(raw: bytes, expected_filename: str | None = None) -> dict:
    """逐條檢查 SCHEMA-announcements.md。回傳解析後的 dict。"""
    # 規則：檔案編碼一律 UTF-8，不加 BOM
    assert not raw.startswith(b"\xef\xbb\xbf"), "不可以有 BOM"
    doc = json.loads(raw.decode("utf-8"))

    # 格式：頂層欄位就是這五個（兩邊都不可自行更改格式）
    assert set(doc) == {"schema_version", "date", "generated_at", "sources", "announcements"}

    # schema_version：整數，固定 1
    assert type(doc["schema_version"]) is int and doc["schema_version"] == 1

    # date：YYYY-MM-DD
    assert isinstance(doc["date"], str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", doc["date"])
    date.fromisoformat(doc["date"])
    # 檔案位置：data/announcements/YYYY-MM-DD.json
    if expected_filename is not None:
        assert expected_filename == f"{doc['date']}.json"

    # generated_at：ISO 8601，帶 +08:00
    assert ISO_0800.fullmatch(doc["generated_at"])
    assert datetime.fromisoformat(doc["generated_at"]).utcoffset().total_seconds() == 8 * 3600

    # sources：字串陣列，值只能是 twse、tpex
    assert isinstance(doc["sources"], list)
    assert all(isinstance(s, str) and s in ("twse", "tpex") for s in doc["sources"])
    assert len(doc["sources"]) == len(set(doc["sources"]))

    anns = doc["announcements"]
    assert isinstance(anns, list)
    ymd = doc["date"].replace("-", "")
    ids = [a["id"] for a in anns]
    # id：同一個檔案裡不可重複
    assert len(ids) == len(set(ids))
    for a in anns:
        assert set(a) == {"id", "stock_id", "name", "market", "published_at", "title", "content", "url"}
        # stock_id：字串，保留開頭的 0
        assert isinstance(a["stock_id"], str) and a["stock_id"]
        # name：公司簡稱
        assert isinstance(a["name"], str) and a["name"]
        # market：TWSE 或 TPEx
        assert a["market"] in ("TWSE", "TPEx")
        # sources 是「實際成功抓到的來源」，所以每則的市場一定在 sources 裡
        assert a["market"].lower() in doc["sources"]
        # id 格式：{market小寫}-{stock_id}-{YYYYMMDD}-{兩位流水號}
        assert re.fullmatch(rf"{a['market'].lower()}-{re.escape(a['stock_id'])}-{ymd}-\d{{2}}", a["id"]), a["id"]
        # published_at：ISO 8601，帶 +08:00
        assert ISO_0800.fullmatch(a["published_at"])
        # title：去掉頭尾空白
        assert isinstance(a["title"], str) and a["title"] == a["title"].strip() and a["title"]
        # content：字串；抓不到全文放 ""，不可以是 null
        assert isinstance(a["content"], str)
        # url：字串或 null
        assert a["url"] is None or isinstance(a["url"], str)

    # announcements 依 published_at 由新到舊排序
    times = [datetime.fromisoformat(a["published_at"]) for a in anns]
    assert times == sorted(times, reverse=True)
    return doc


def test_rule_checker_accepts_official_sample():
    """先確認這組檢查本身正確：SCHEMA 附的 sample.json 必須通過。"""
    check_schema_rules(SAMPLE.read_bytes())
    assert validate_document(json.loads(SAMPLE.read_text(encoding="utf-8"))) == []


async def test_export_output_satisfies_every_schema_rule(service):
    out = await service.export_announcements_json()
    path = Path(out["path"])
    assert path.parent == service.settings.announcements_dir
    raw = path.read_bytes()
    doc = check_schema_rules(raw, expected_filename=path.name)

    assert doc["date"] == "2026-09-24"
    assert doc["sources"] == ["twse", "tpex"]
    assert out["count"] == 4 and out["by_market"] == {"TWSE": 3, "TPEx": 1}
    # 流水號：同一檔同一天依發言時間由舊到新編號
    by_id = {a["id"]: a for a in doc["announcements"]}
    assert by_id["twse-1111-20260924-01"]["published_at"] == "2026-09-24T09:05:10+08:00"
    assert by_id["twse-1111-20260924-02"]["published_at"] == "2026-09-24T17:30:12+08:00"
    assert by_id["twse-2222-20260924-01"]["content"] == ""
    assert "tpex-5555-20260924-01" in by_id
    # 前一天的重訊不會混進來
    assert all(a["stock_id"] != "3333" for a in doc["announcements"])
    assert [a["id"] for a in doc["announcements"]] == [
        "twse-1111-20260924-02",
        "tpex-5555-20260924-01",
        "twse-2222-20260924-01",
        "twse-1111-20260924-01",
    ]
    # 不會動到 repo 裡的 sample.json
    assert not (service.settings.announcements_dir / "sample.json").exists()


async def test_export_empty_day_still_writes_file(service):
    out = await service.export_announcements_json(date="2026-09-25")
    doc = check_schema_rules(Path(out["path"]).read_bytes(), "2026-09-25.json")
    assert doc["announcements"] == []
    assert doc["sources"] == ["twse", "tpex"]
    assert out["warnings"]


async def test_export_only_lists_sources_that_succeeded(service, router):
    router.fail("www.tpex.org.tw", "/openapi/v1/mopsfin_t187ap04_O", 403)
    out = await service.export_announcements_json()
    doc = check_schema_rules(Path(out["path"]).read_bytes())
    assert doc["sources"] == ["twse"]
    assert all(a["market"] == "TWSE" for a in doc["announcements"])
    assert any("TPEx" in w and "403" in w for w in out["warnings"])


async def test_export_all_sources_failed_writes_nothing(service, router):
    router.fail("openapi.twse.com.tw", "/v1/opendata/t187ap04_L", 403)
    router.fail("www.tpex.org.tw", "/openapi/v1/mopsfin_t187ap04_O", 403)
    with pytest.raises(DataSourceError, match="所有來源都無法取得"):
        await service.export_announcements_json()
    assert not service.settings.announcements_dir.exists() or not any(service.settings.announcements_dir.iterdir())


def test_validator_catches_violations():
    base = build_document(
        "2026-09-24",
        [
            {"market": "TWSE", "stock_id": "0050", "name": "範例", "date": "2026-09-24",
             "published_at": "2026-09-24T10:00:00+08:00", "title": "標題", "content": "", "url": None},
        ],
        ["twse"],
        "2026-09-24T19:00:00+08:00",
    )
    assert validate_document(base) == []
    assert base["announcements"][0]["id"] == "twse-0050-20260924-01"  # 開頭的 0 保留

    def broken(**changes):
        doc = json.loads(json.dumps(base))
        for path, value in changes.items():
            if path.startswith("a_"):
                doc["announcements"][0][path[2:]] = value
            else:
                doc[path] = value
        return validate_document(doc)

    assert broken(schema_version="1")
    assert broken(date="2026/09/24")
    assert broken(generated_at="2026-09-24T11:00:00Z")
    assert broken(sources=["twse", "mops"])
    assert broken(a_content=None)
    assert broken(a_title=" 標題 ")
    assert broken(a_market="TSE")
    assert broken(a_id="twse-0050-20260924-1")
    assert broken(a_published_at="2026-09-24 10:00:00")
    assert broken(extra="x")
