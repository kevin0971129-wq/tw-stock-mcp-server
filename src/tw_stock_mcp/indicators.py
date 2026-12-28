"""指標計算（純函式，方便測試）。

月營收動能指標的算法如下：

月營收（金額單位沿用來源：千元）
- 月增率 mom_pct      = (當月營收 / 上月營收 − 1) × 100
- 年增率 yoy_pct      = (當月營收 / 去年同月營收 − 1) × 100
- 累計年增 cum_yoy_pct = (今年累計營收 / 去年同期累計營收 − 1) × 100
  → 以上三個都用「來源提供的原始金額」自己算；分母缺值或 ≤ 0 時改用來源自己公布的百分比，
    兩者都沒有就是 None（不會用 0 代替）。四捨五入到小數 2 位。
- 近三月年增 yoy_3m_pct = (最近 3 個月營收合計 / 去年同 3 個月營收合計 − 1) × 100
  （3 個月必須連續且都有資料，否則 None）。比單月年增不容易被單月認列時點干擾。
- 連續年增月數 yoy_positive_streak：從最新月份往回數，年增率 > 0 的連續月數；
  遇到年增率 ≤ 0、缺值、或月份不連續就停。若一路數到資料的最早一個月都還是正的，
  streak_may_be_longer = True（代表實際可能更長，只是抓的月份不夠）。
- 12 個月新高 is_12m_high：最新月營收 ≥ 前 11 個月的最大值（需要連續 12 個月資料，否則 None）。

ATR（Average True Range，Wilder 平滑）
- TR_t = max(最高−最低, |最高−前收|, |最低−前收|)；第一天沒有前收，TR = 最高−最低
- 第 period 個有效 TR 時，ATR = 前 period 個 TR 的簡單平均
- 之後 ATR_t = (ATR_{t−1} × (period−1) + TR_t) / period
- 沒成交（價格為 None）的日子不計入，ATR 也是 None
"""

from __future__ import annotations

from typing import Any

from .utils import month_index, parse_roc_year_month


def pct_change(current: float | None, base: float | None) -> float | None:
    if current is None or base is None or base <= 0:
        return None
    return round((current / base - 1.0) * 100.0, 2)


def enrich_revenue_row(row: dict[str, Any]) -> dict[str, Any]:
    """在月營收資料列加上 mom_pct / yoy_pct / cum_yoy_pct（見模組說明）。不修改原 dict。"""
    out = dict(row)

    def pick(computed: float | None, reported: Any) -> float | None:
        if computed is not None:
            return computed
        return None if reported is None else round(float(reported), 2)

    out["mom_pct"] = pick(pct_change(row.get("revenue"), row.get("prev_month_revenue")), row.get("reported_mom_pct"))
    out["yoy_pct"] = pick(pct_change(row.get("revenue"), row.get("last_year_revenue")), row.get("reported_yoy_pct"))
    out["cum_yoy_pct"] = pick(
        pct_change(row.get("cum_revenue"), row.get("last_year_cum_revenue")), row.get("reported_cum_yoy_pct")
    )
    return out


def _ym_idx(ym: str) -> int:
    y, m = parse_roc_year_month(ym)
    return month_index(y, m)


def contiguous_prefix(rows_desc: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """從最新月份開始，取出「月份連續」的那一段（rows 需由新到舊排序）。"""
    if not rows_desc:
        return []
    out = [rows_desc[0]]
    for r in rows_desc[1:]:
        if _ym_idx(out[-1]["year_month"]) - _ym_idx(r["year_month"]) != 1:
            break
        out.append(r)
    return out


def revenue_momentum(rows_desc: list[dict[str, Any]]) -> dict[str, Any]:
    """計算動能摘要。rows_desc：已 enrich 的月營收列，由新到舊。"""
    if not rows_desc:
        return {}
    seq = contiguous_prefix(rows_desc)
    latest = seq[0]

    streak = 0
    for r in seq:
        y = r.get("yoy_pct")
        if y is None or y <= 0:
            break
        streak += 1

    yoy_3m = None
    avg_yoy_3m = None
    if len(seq) >= 3:
        first3 = seq[:3]
        revs = [r.get("revenue") for r in first3]
        lys = [r.get("last_year_revenue") for r in first3]
        if all(v is not None for v in revs + lys):
            yoy_3m = pct_change(sum(revs), sum(lys))
        yoys = [r.get("yoy_pct") for r in first3]
        if all(v is not None for v in yoys):
            avg_yoy_3m = round(sum(yoys) / 3, 2)

    is_12m_high = None
    if len(seq) >= 12 and all(r.get("revenue") is not None for r in seq[:12]):
        is_12m_high = seq[0]["revenue"] >= max(r["revenue"] for r in seq[1:12])

    return {
        "latest_month": latest["year_month"],
        "revenue": latest.get("revenue"),
        "mom_pct": latest.get("mom_pct"),
        "yoy_pct": latest.get("yoy_pct"),
        "cum_yoy_pct": latest.get("cum_yoy_pct"),
        "yoy_3m_pct": yoy_3m,
        "avg_yoy_3m": avg_yoy_3m,
        "yoy_positive_streak": streak,
        "streak_may_be_longer": streak == len(seq) and streak > 0,
        "is_12m_high": is_12m_high,
        "contiguous_months_available": len(seq),
    }


def true_ranges(rows: list[dict[str, Any]]) -> list[float | None]:
    out: list[float | None] = []
    prev_close: float | None = None
    for r in rows:
        h, low, c = r.get("high"), r.get("low"), r.get("close")
        if h is None or low is None or c is None:
            out.append(None)
            continue
        if prev_close is None:
            tr = h - low
        else:
            tr = max(h - low, abs(h - prev_close), abs(low - prev_close))
        out.append(tr)
        prev_close = c
    return out


def atr_series(rows: list[dict[str, Any]], period: int = 14) -> list[float | None]:
    """rows 由舊到新。回傳與 rows 對齊的 ATR（前 period−1 個有效日為 None）。"""
    trs = true_ranges(rows)
    out: list[float | None] = [None] * len(rows)
    atr: float | None = None
    buf: list[float] = []
    for i, tr in enumerate(trs):
        if tr is None:
            continue
        if atr is None:
            buf.append(tr)
            if len(buf) == period:
                atr = sum(buf) / period
                out[i] = atr
        else:
            atr = (atr * (period - 1) + tr) / period
            out[i] = atr
    return out
