"""共用小工具：數字／民國日期解析、月份運算。"""

from __future__ import annotations

import re
from datetime import date, datetime

from .config import TAIPEI_TZ

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[\s　]+")
_EMPTY_TOKENS = {"", "-", "--", "---", "N/A", "NA", "X", "x", "除權息", "除權", "除息", "不適用"}
STOCK_ID_RE = re.compile(r"^[0-9A-Z]{4,6}$")


def normalize_key(s: str) -> str:
    """移除所有空白（含全形空白），用來比對欄位名稱。"""
    return _WS_RE.sub("", str(s))


def clean_text(s: object) -> str:
    """去 HTML 標籤與頭尾空白。"""
    if s is None:
        return ""
    return _TAG_RE.sub("", str(s)).replace("　", " ").strip()


def parse_number(value: object) -> float | None:
    """把官方回應裡的數字字串轉成 float。

    - "1,234,567" → 1234567.0
    - "+5.00" / "-3.50" → 5.0 / -3.5
    - "X0.00"（TWSE 除權息標記）→ 0.0
    - "--"、""、"N/A"、None → None（代表沒有資料，不會當成 0）
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = clean_text(value).replace(",", "").replace(" ", "")
    if s in _EMPTY_TOKENS:
        return None
    if s[:1] in ("X", "x") and len(s) > 1:
        s = s[1:]
    if s.endswith("%"):
        s = s[:-1]
    try:
        return float(s)
    except ValueError:
        return None


def parse_int(value: object) -> int | None:
    n = parse_number(value)
    return None if n is None else int(round(n))


def parse_tw_date(value: object) -> date:
    """解析各種台灣官方日期格式成 date。

    支援："115/09/25"、"1150925"、"115-09-25"、"20260925"、"2026/09/25"、"2026-09-25"。
    民國年（2~3 碼）會自動加 1911。
    """
    s = clean_text(value)
    if not s:
        raise ValueError("空的日期")
    parts = re.split(r"[/\-.]", s)
    if len(parts) == 3:
        y, m, d = (int(p) for p in parts)
    elif s.isdigit() and len(s) == 8:
        y, m, d = int(s[:4]), int(s[4:6]), int(s[6:])
    elif s.isdigit() and len(s) in (6, 7):
        y, m, d = int(s[:-4]), int(s[-4:-2]), int(s[-2:])
    else:
        raise ValueError(f"無法解析的日期：{value!r}")
    if y < 1911:
        y += 1911
    return date(y, m, d)


def parse_roc_year_month(value: object) -> tuple[int, int]:
    """"11508" / "115/08" / "2026-08" → (2026, 8)"""
    s = clean_text(value)
    parts = re.split(r"[/\-.]", s)
    if len(parts) == 2:
        y, m = int(parts[0]), int(parts[1])
    elif s.isdigit() and len(s) in (5, 6):
        y, m = int(s[:-2]), int(s[-2:])
    else:
        raise ValueError(f"無法解析的年月：{value!r}")
    if y < 1911:
        y += 1911
    if not 1 <= m <= 12:
        raise ValueError(f"月份錯誤：{value!r}")
    return y, m


def parse_time_hhmmss(value: object) -> tuple[int, int, int] | None:
    """"173012" / "17:30:12" / "90510"（前面的 0 被吃掉）→ (h, m, s)"""
    s = clean_text(value).replace(":", "")
    if not s.isdigit():
        return None
    s = s.zfill(6)[-6:]
    h, m, sec = int(s[:2]), int(s[2:4]), int(s[4:])
    if h > 23 or m > 59 or sec > 59:
        return None
    return h, m, sec


def ym_str(y: int, m: int) -> str:
    return f"{y:04d}-{m:02d}"


def add_months(y: int, m: int, delta: int) -> tuple[int, int]:
    idx = y * 12 + (m - 1) + delta
    return idx // 12, idx % 12 + 1


def month_index(y: int, m: int) -> int:
    return y * 12 + (m - 1)


def now_taipei() -> datetime:
    return datetime.now(TAIPEI_TZ)


def iso_taipei(dt: datetime) -> str:
    """datetime → '2026-09-25T17:30:00+08:00'（秒為單位，不含微秒）"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TAIPEI_TZ)
    return dt.astimezone(TAIPEI_TZ).replace(microsecond=0).isoformat()


def validate_stock_id(stock_id: object) -> str:
    s = str(stock_id or "").strip().upper()
    if not STOCK_ID_RE.match(s):
        raise ValueError(f"股票代號格式不對：{stock_id!r}（應為 4~6 碼，例如 2330、00878）")
    return s


def round_or_none(x: float | None, digits: int = 2) -> float | None:
    return None if x is None else round(x, digits)
