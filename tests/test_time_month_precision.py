"""P2 时间解析：只有月份的说法（2026-12-12 补）。"""

from __future__ import annotations

from datetime import date

from yisheng.llm import time_resolver


def test_month_only_anchors_to_record_year():
    result = time_resolver.resolve("一月份", date(2026, 12, 11))
    assert result["resolved"] == "2026-01-01"
    assert result["precision"] == "month"
    assert result["range"] == ["2026-01-01", "2026-01-31"]
    assert result["year_assumed"] is True


def test_december_range_is_closed_correctly():
    result = time_resolver.resolve("十二月", date(2026, 12, 11))
    assert result["resolved"] == "2026-12-01"
    assert result["range"] == ["2026-12-01", "2026-12-31"]


def test_month_with_year_offset():
    assert time_resolver.resolve("去年三月", date(2026, 12, 11))["resolved"] == "2025-03-01"
    assert time_resolver.resolve("今年三月", date(2026, 12, 11))["resolved"] == "2026-03-01"
    assert time_resolver.resolve("明年一月", date(2026, 12, 11))["resolved"] == "2027-01-01"


def test_month_with_explicit_year_is_not_assumed():
    result = time_resolver.resolve("2026年11月", date(2026, 12, 11))
    assert result["resolved"] == "2026-11-01"
    assert result["precision"] == "month"
    assert not result.get("year_assumed")


def test_relative_month_still_wins():
    """\"上个月\"不能被\"X月\"规则抢走。"""
    result = time_resolver.resolve("上个月", date(2026, 12, 11))
    assert result["resolved"] == "2026-11-01"
    assert result.get("year_assumed") is not True


def test_numeric_month():
    assert time_resolver.resolve("12月", date(2026, 6, 1))["resolved"] == "2026-12-01"


def test_unresolvable_month_token_returns_none():
    assert time_resolver.resolve("十三月", date(2026, 6, 1))["resolved"] is None


def test_enrich_writes_month_precision():
    info = time_resolver.enrich(
        {"raw": "一月份", "resolved": None},
        recorded_at="2026-12-11T10:00:00+08:00",
    )
    assert info["resolved"] == "2026-01-01"
    assert info["precision"] == "month"


def test_p4_interval_uses_month():
    from yisheng.system import temporal_rules

    assert temporal_rules.interval_of(
        {"resolved": "2026-01-01", "precision": "month"}
    ) is not None
