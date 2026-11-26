"""D11 / D12 的测试：相对时间与季节的确定性解析。

对齐记录（2026-11-25，用户确认）：
  * D11：`上周三` **不是**信息不足，可由 recorded_at 推出具体日期；
  * D12：`2019 年夏天` 按节气给出日期区间，不取中点假装精确；
  * 推不出来（"下午三点"、"某天"）就返回 None，不编。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from yisheng.llm import time_resolver

REF = date(2026, 11, 25)          # 固定锚点，避免测试随日期漂移
MONDAY = REF - timedelta(days=REF.weekday())


def test_reference_is_stable():
    """锚点自身的星期必须确定，否则后面全部断言没意义。"""
    assert REF == date(2026, 11, 25)
    assert REF.weekday() == 2          # 周三
    assert MONDAY == date(2026, 11, 23)
    assert MONDAY.weekday() == 0


# ---------------------------------------------------------------- 日粒度

@pytest.mark.parametrize(
    "raw,expected",
    [
        ("上周三", MONDAY - timedelta(days=7) + timedelta(days=2)),
        ("这周三", MONDAY + timedelta(days=2)),
        ("周三", MONDAY + timedelta(days=2)),
        ("上上周三", MONDAY - timedelta(days=14) + timedelta(days=2)),
        ("昨天", REF - timedelta(days=1)),
        ("前天", REF - timedelta(days=2)),
        ("3 天前", REF - timedelta(days=3)),
        ("2026-11-20", date(2026, 11, 20)),
        ("2026 年 11 月 20 日", date(2026, 11, 20)),
    ],
)
def test_day_precision(raw, expected):
    result = time_resolver.resolve(raw, REF)
    assert result["resolved"] == expected.isoformat()
    assert result["precision"] == "day"
    assert result["range"] == [expected.isoformat(), expected.isoformat()]


# ---------------------------------------------------------------- 月/年/季节

def test_month_precision():
    result = time_resolver.resolve("2026 年 11 月", REF)
    assert result["resolved"] == "2026-11-01"
    assert result["precision"] == "month"
    assert result["range"] == ["2026-11-01", "2026-11-30"]


def test_last_month():
    result = time_resolver.resolve("上个月", REF)
    assert result["resolved"] == "2026-10-01"
    assert result["range"] == ["2026-10-01", "2026-10-31"]


def test_year_precision():
    assert time_resolver.resolve("2019 年", REF)["range"] == ["2019-01-01", "2019-12-31"]
    assert time_resolver.resolve("去年", REF)["resolved"] == "2025-01-01"
    assert time_resolver.resolve("今年", REF)["precision"] == "year"


@pytest.mark.parametrize(
    "raw,season_start,season_end",
    [
        ("2019 年夏天", "2019-05-05", "2019-08-06"),   # 立夏 → 立秋前一天
        ("2026 年春天", "2026-02-04", "2026-05-04"),   # 立春 → 立夏前一天
        ("2025 年秋", "2025-08-07", "2025-11-06"),
    ],
)
def test_season_by_solar_terms(raw, season_start, season_end):
    """季节按**节气**划分，不是按"6/1-8/31"那种自然季。"""
    result = time_resolver.resolve(raw, REF)
    assert result["precision"] == "season"
    assert result["range"] == [season_start, season_end]


def test_winter_crosses_year_boundary():
    result = time_resolver.resolve("2025 年冬天", REF)
    assert result["range"] == ["2025-11-07", "2026-02-03"]


def test_multi_segment_time_uses_first_mention():
    """回归：'昨天晚上、凌晨四点多、今天中午' 必须解析成昨天，不是今天。

    2026-11-26 预览真实经历时发现的 bug：原实现按关键词表顺序匹配，
    "今天" 排在 "昨天" 前面，于是把"昨晚四点睡"算成了今天。
    """
    result = time_resolver.resolve("昨天晚上、凌晨四点多、今天中午", REF)
    assert result["resolved"] == (REF - timedelta(days=1)).isoformat()
    assert result["precision"] == "day"


def test_multi_segment_with_spaces_still_parses_single_date():
    """带空格的时间不能因为切分而碎掉（'2026 年 11 月 20 日'）。"""
    result = time_resolver.resolve("2026 年 11 月 20 日", REF)
    assert result["resolved"] == "2026-11-20"


# ---------------------------------------------------------------- 拒绝编造

@pytest.mark.parametrize("raw", ["下午三点", "某天", "很久以前", "", None])
def test_unresolvable_returns_none(raw):
    result = time_resolver.resolve(raw, REF)
    assert result == {"resolved": None, "precision": None, "range": None}


# ---------------------------------------------------------------- enrich

def test_enrich_fills_relative_date_from_recorded_at():
    """D11 的核心：模型给的 resolved 是 null，服务端也要把它算出来。"""
    time_info = {"raw": "上周三", "resolved": None}
    enriched = time_resolver.enrich(time_info, recorded_at="2026-11-25T10:00:00+00:00")
    assert enriched["resolved"] == (MONDAY - timedelta(days=7) + timedelta(days=2)).isoformat()
    assert enriched["precision"] == "day"


def test_enrich_uses_local_date_of_recorded_at():
    """带时区的 recorded_at 要按**本地日期**解析（否则跨零点会差一天）。"""
    recorded = datetime(2026, 11, 25, 23, 30, tzinfo=timezone.utc)
    expected = time_resolver._as_local_date(recorded)
    enriched = time_resolver.enrich({"raw": "今天", "resolved": None}, recorded_at=recorded)
    assert enriched["resolved"] == expected.isoformat()


def test_enrich_keeps_unresolvable_untouched():
    time_info = {"raw": "下午三点", "resolved": None}
    assert time_resolver.enrich(time_info, recorded_at="2026-11-25T00:00:00+00:00") == time_info


def test_enrich_without_recorded_at_is_noop():
    time_info = {"raw": "昨天", "resolved": None}
    assert time_resolver.enrich(time_info, recorded_at=None) == time_info


def test_enrich_overrides_model_guessed_date():
    """模型若自己算了个日期，以服务端结果为准。"""
    time_info = {"raw": "上周三", "resolved": "2020-01-01"}
    enriched = time_resolver.enrich(time_info, recorded_at="2026-11-25T10:00:00+00:00")
    assert enriched["resolved"] != "2020-01-01"
    assert enriched["precision"] == "day"
