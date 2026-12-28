"""SQLite 本機快取（預設 data/cache.db）。

三種資料：
- http_cache：原始 HTTP 回應（依網址＋參數），有到期時間，避免重複打同一個 API。
- stock_market：股票代號屬於上市（TWSE）還是上櫃（TPEx），查過一次就記住。
- announcements / announcement_days：抓過的重大訊息。OpenAPI 只提供「最新一日」，
  把抓過的存起來，之後才查得到以前的日期。

只存公開市場資料，不存任何個人資料。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS http_cache (
    key TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    url TEXT NOT NULL,
    status INTEGER NOT NULL,
    body TEXT NOT NULL,
    fetched_at REAL NOT NULL,
    expires_at REAL
);
CREATE TABLE IF NOT EXISTS stock_market (
    stock_id TEXT PRIMARY KEY,
    market TEXT NOT NULL,
    name TEXT,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS announcements (
    market TEXT NOT NULL,
    stock_id TEXT NOT NULL,
    name TEXT NOT NULL,
    date TEXT NOT NULL,
    published_at TEXT NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    url TEXT,
    clause TEXT,
    fact_date TEXT,
    fetched_at REAL NOT NULL,
    PRIMARY KEY (market, stock_id, published_at, title)
);
CREATE INDEX IF NOT EXISTS idx_ann_date ON announcements(date);
CREATE TABLE IF NOT EXISTS announcement_days (
    market TEXT NOT NULL,
    date TEXT NOT NULL,
    last_fetched_at REAL NOT NULL,
    PRIMARY KEY (market, date)
);
"""


def make_key(method: str, url: str, params: dict[str, Any] | None) -> str:
    payload = json.dumps([method.upper(), url, sorted((params or {}).items())], ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class Cache:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---- HTTP 回應 ---------------------------------------------------------
    def get_response(self, key: str, now: float | None = None) -> sqlite3.Row | None:
        now = time.time() if now is None else now
        row = self.conn.execute("SELECT * FROM http_cache WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        if row["expires_at"] is not None and row["expires_at"] < now:
            return None
        return row

    def put_response(self, key: str, source: str, url: str, status: int, body: str, ttl: float | None) -> None:
        now = time.time()
        expires = None if ttl is None else now + ttl
        self.conn.execute(
            "INSERT OR REPLACE INTO http_cache(key, source, url, status, body, fetched_at, expires_at) VALUES (?,?,?,?,?,?,?)",
            (key, source, url, status, body, now, expires),
        )
        self.conn.commit()

    def purge_expired(self) -> int:
        cur = self.conn.execute("DELETE FROM http_cache WHERE expires_at IS NOT NULL AND expires_at < ?", (time.time(),))
        self.conn.commit()
        return cur.rowcount

    # ---- 股票市場別 --------------------------------------------------------
    def get_market(self, stock_id: str) -> str | None:
        row = self.conn.execute("SELECT market FROM stock_market WHERE stock_id = ?", (stock_id,)).fetchone()
        return row["market"] if row else None

    def set_market(self, stock_id: str, market: str, name: str | None = None) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO stock_market(stock_id, market, name, updated_at) VALUES (?,?,?,?)",
            (stock_id, market, name, time.time()),
        )
        self.conn.commit()

    # ---- 重大訊息 ----------------------------------------------------------
    def save_announcements(self, market: str, items: list[dict[str, Any]]) -> None:
        now = time.time()
        days = set()
        for it in items:
            days.add(it["date"])
            self.conn.execute(
                """INSERT OR REPLACE INTO announcements
                   (market, stock_id, name, date, published_at, title, content, url, clause, fact_date, fetched_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    market,
                    it["stock_id"],
                    it["name"],
                    it["date"],
                    it["published_at"],
                    it["title"],
                    it["content"],
                    it.get("url"),
                    it.get("clause"),
                    it.get("fact_date"),
                    now,
                ),
            )
        for d in days:
            self.conn.execute(
                "INSERT OR REPLACE INTO announcement_days(market, date, last_fetched_at) VALUES (?,?,?)", (market, d, now)
            )
        self.conn.commit()

    def announcement_day_fetched_at(self, market: str, day: str) -> float | None:
        row = self.conn.execute(
            "SELECT last_fetched_at FROM announcement_days WHERE market = ? AND date = ?", (market, day)
        ).fetchone()
        return row["last_fetched_at"] if row else None

    def load_announcements(self, market: str, day: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM announcements WHERE market = ? AND date = ? ORDER BY published_at DESC", (market, day)
        ).fetchall()
        return [
            {
                "market": r["market"],
                "stock_id": r["stock_id"],
                "name": r["name"],
                "date": r["date"],
                "published_at": r["published_at"],
                "title": r["title"],
                "content": r["content"],
                "url": r["url"],
                "clause": r["clause"],
                "fact_date": r["fact_date"],
            }
            for r in rows
        ]
