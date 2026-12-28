"""數字／日期解析與指標計算的單元測試。"""

from datetime import date

import pytest

from tw_stock_mcp.indicators import (
    atr_series,
    contiguous_prefix,
    enrich_revenue_row,
    pct_change,
    revenue_momentum,
    true_ranges,
)
from tw_stock_mcp.utils import (
    add_months,
    parse_number,
    parse_roc_year_month,
    parse_time_hhmmss,
    parse_tw_date,
    validate_stock_id,
)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("1,234,567", 1234567.0),
        ("+5.00", 5.0),
        ("-3.50", -3.5),
        ("X0.00", 0.0),
        (" 0.00", 0.0),
        ("--", None),
        ("", None),
        (None, None),
        ("N/A", None),
        ("12.5%", 12.5),
        ("<p style= color:red>+</p>1.50", 1.5),
        (42, 42.0),
    ],
)
def test_parse_number(raw, expected):
    assert parse_number(raw) == expected


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("115/09/25", date(2026, 9, 25)),
        ("1150925", date(2026, 9, 25)),
        ("20260925", date(2026, 9, 25)),
        ("2026/09/25", date(2026, 9, 25)),
        ("2026-09-25", date(2026, 9, 25)),
        ("99/01/05", date(2010, 1, 5)),
    ],
)
def test_parse_tw_date(raw, expected):
    assert parse_tw_date(raw) == expected


def test_parse_year_month_and_time():
    assert parse_roc_year_month("11508") == (2026, 8)
    assert parse_roc_year_month("2026-08") == (2026, 8)
    assert parse_time_hhmmss("173012") == (17, 30, 12)
    assert parse_time_hhmmss("90510") == (9, 5, 10)
    assert parse_time_hhmmss("17:30:12") == (17, 30, 12)
    assert parse_time_hhmmss("") is None
    assert add_months(2026, 1, -1) == (2025, 12)
    assert add_months(2026, 12, 1) == (2027, 1)


def test_validate_stock_id():
    assert validate_stock_id(" 2330 ") == "2330"
    assert validate_stock_id("00632r") == "00632R"
    with pytest.raises(ValueError):
        validate_stock_id("23")
    with pytest.raises(ValueError):
        validate_stock_id("2330; DROP")


# ---------------------------------------------------------------- 月營收指標
def _row(ym, rev, ly, prev=None, cum=None, lcum=None, **kw):
    return enrich_revenue_row(
        {"year_month": ym, "revenue": rev, "last_year_revenue": ly, "prev_month_revenue": prev,
         "cum_revenue": cum, "last_year_cum_revenue": lcum, **kw}
    )


def test_pct_change_and_enrich():
    assert pct_change(120, 100) == 20.0
    assert pct_change(80, 100) == -20.0
    assert pct_change(100, 0) is None
    assert pct_change(None, 100) is None
    r = _row("2026-08", 1350, 1000, prev=1200, cum=9000, lcum=8000)
    assert r["yoy_pct"] == 35.0
    assert r["mom_pct"] == 12.5
    assert r["cum_yoy_pct"] == 12.5
    # 分母為 0 → 改用來源公布的百分比；兩者都沒有 → None（不是 0）
    r2 = _row("2026-08", 100, 0, reported_yoy_pct=None)
    assert r2["yoy_pct"] is None
    r3 = _row("2026-08", 100, None, reported_yoy_pct=12.345)
    assert r3["yoy_pct"] == 12.35


def test_revenue_momentum_streak_and_3m():
    rows = [
        _row("2026-08", 130, 100),
        _row("2026-07", 125, 100),
        _row("2026-06", 110, 100),
        _row("2026-05", 90, 100),  # 年增為負 → streak 停在 3
        _row("2026-04", 150, 100),
    ]
    m = revenue_momentum(rows)
    assert m["latest_month"] == "2026-08"
    assert m["yoy_pct"] == 30.0
    assert m["yoy_positive_streak"] == 3
    assert m["streak_may_be_longer"] is False
    assert m["yoy_3m_pct"] == pytest.approx(21.67, abs=0.01)  # (130+125+110)/300 − 1
    assert m["avg_yoy_3m"] == pytest.approx(21.67, abs=0.01)
    assert m["is_12m_high"] is None  # 不足 12 個月


def test_revenue_momentum_gap_stops_streak():
    rows = [_row("2026-08", 130, 100), _row("2026-07", 125, 100), _row("2026-05", 120, 100)]  # 缺 6 月
    assert len(contiguous_prefix(rows)) == 2
    m = revenue_momentum(rows)
    assert m["yoy_positive_streak"] == 2
    assert m["streak_may_be_longer"] is True
    assert m["yoy_3m_pct"] is None


def test_revenue_12m_high():
    rows = [_row(f"2026-{m:02d}", 100 + m, 90) for m in range(8, 0, -1)]
    rows += [_row(f"2025-{m:02d}", 50 + m, 40) for m in range(12, 8, -1)]
    m = revenue_momentum(rows)
    assert m["contiguous_months_available"] == 12
    assert m["is_12m_high"] is True


# ---------------------------------------------------------------- ATR
def test_true_range_and_atr_by_hand():
    rows = [
        {"high": 10, "low": 8, "close": 9},  # TR = 2
        {"high": 11, "low": 9, "close": 10},  # max(2, |11-9|, |9-9|) = 2
        {"high": 13, "low": 10, "close": 12},  # max(3, 3, 0) = 3
        {"high": 12, "low": 9, "close": 9.5},  # max(3, 0, 3) = 3
        {"high": None, "low": None, "close": None},  # 沒成交
        {"high": 11, "low": 10, "close": 10.5},  # 前收 9.5 → max(1, 1.5, 0.5) = 1.5
    ]
    assert true_ranges(rows) == [2, 2, 3, 3, None, 1.5]
    atr = atr_series(rows, period=3)
    assert atr[0] is None and atr[1] is None
    assert atr[2] == pytest.approx(7 / 3)  # (2+2+3)/3
    assert atr[3] == pytest.approx((7 / 3 * 2 + 3) / 3)  # Wilder
    assert atr[4] is None
    assert atr[5] == pytest.approx((atr[3] * 2 + 1.5) / 3)
