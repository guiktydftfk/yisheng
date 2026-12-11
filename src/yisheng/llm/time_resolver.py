"""相对时间与季节的**确定性**解析（D11 / D12）。

为什么放在服务端而不是让模型算：
  模型算日期不可靠（它会"编"），而"上周三"这类表达的解析是**纯算术**。
  所以：模型只负责把原文的时间说法原样抄进 ``time.raw``，解析由这里完成。

三条已定标准（2026-11-25 与用户对齐）：

* **D11**：``上周三`` 不是"信息不足"——它能由 ``recorded_at`` 推出具体日期；
* **D12**：``2019 年夏天`` 按**节气**划分季节给出日期区间（不是随便取个中点）；
* 推不出来（如只有"某天"、只有"三点"）时返回 ``None``，不编。

季节按节气（近似固定日期，逐年 ±1 天）：

    春  立春 02-04 → 立夏 05-05
    夏  立夏 05-05 → 立秋 08-07
    秋  立秋 08-07 → 立冬 11-07
    冬  立冬 11-07 → 次年立春 02-04
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

_CN_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7, "七": 7}

# 中文月份（"一月"…"十二月"）
_CN_MONTHS = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
    "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12,
}

# 节气的近似日期（月, 日）
_LICHUN = (2, 4)
_LIXIA = (5, 5)
_LIQIU = (8, 7)
_LIDONG = (11, 7)

_SEASON_NAMES = {"春": "spring", "夏": "summer", "秋": "autumn", "冬": "winter"}


def _d(month: int, day: int, year: int) -> date:
    return date(year, month, day)


def _season_range(year: int, season: str) -> tuple[date, date]:
    """按节气返回季节的起止日期（含首含尾）。"""
    if season == "spring":
        return _d(*_LICHUN, year), _d(*_LIXIA, year) - timedelta(days=1)
    if season == "summer":
        return _d(*_LIXIA, year), _d(*_LIQIU, year) - timedelta(days=1)
    if season == "autumn":
        return _d(*_LIQIU, year), _d(*_LIDONG, year) - timedelta(days=1)
    # 冬：立冬 → 次年立春前一天
    return _d(*_LIDONG, year), _d(*_LICHUN, year + 1) - timedelta(days=1)


def _month_number(token: str) -> int | None:
    """"一月"…"十二月" 或 "1"…"12" 转月份；非法返回 None。"""
    if token.isdigit():
        value = int(token)
        return value if 1 <= value <= 12 else None
    return _CN_MONTHS.get(token)


def _month_result(year: int, month: int, *, year_assumed: bool) -> dict:
    """按月份给区间；year_assumed 表示年份来自记录时间而非原文。"""
    start = date(year, month, 1)
    end = date(year + (month == 12), 1 if month == 12 else month + 1, 1) - timedelta(days=1)
    return {
        "resolved": start.isoformat(),
        "precision": "month",
        "range": [start.isoformat(), end.isoformat()],
        "year_assumed": year_assumed,
    }


def _weekday(text: str) -> int | None:
    """把 周一/周二/…/周日（或 星期X）转成 0=周一 … 6=周日。"""
    match = re.search(r"(?:周|星期)([一二三四五六日天七])", text)
    if not match:
        return None
    value = _CN_DIGITS.get(match.group(1))
    return None if value is None else value - 1


# 只在**强分隔符**上切分：中文时间表达里常含空格（"2026 年 11 月 20 日"），
# 按空格切会把它切成碎片。
_SEGMENT_SPLIT = re.compile(r"[、，,；;/\n]+")


def resolve(raw: str | None, reference: date) -> dict:
    """把一句时间说法解析成 ``{resolved, precision, range}``。

    ``reference`` 是**记录这条经历时的本地日期**（不是"现在"）——
    一条 11 月写的经历里说"今天"，指的是 11 月那天。

    多段时间（"昨天晚上、凌晨四点多、今天中午"）按**原文顺序**取第一个能解析的。
    2026-11-26 的 bug：原实现按关键词表的顺序匹配，于是"今天"抢在"昨天"前面，
    把"昨晚四点睡"解析成了今天。
    """
    if not raw:
        return {"resolved": None, "precision": None, "range": None}

    segments = [segment.strip() for segment in _SEGMENT_SPLIT.split(raw.strip()) if segment.strip()]
    for segment in segments:
        result = _resolve_single(segment, reference)
        if result["resolved"] is not None:
            return result

    # 分段都解不出时，再拿整句试一次（例如空格分隔的"昨天晚上 凌晨四点"）
    return _resolve_single(raw.strip(), reference)


def _resolve_single(text: str, reference: date) -> dict:
    """解析**单个**时间片段（不含多段切分）。"""

    # 1) 明确日期：2026-11-20 / 2026年11月20日 / 2026/11/20
    match = re.search(r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})", text)
    if match:
        try:
            value = date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
            return {"resolved": value.isoformat(), "precision": "day", "range": [value.isoformat(), value.isoformat()]}
        except ValueError:
            return {"resolved": None, "precision": None, "range": None}

    # 2) 年 + 月：2026年11月
    match = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", text)
    if match:
        year, month = int(match.group(1)), int(match.group(2))
        if 1 <= month <= 12:
            start = date(year, month, 1)
            end = date(year + (month == 12), 1 if month == 12 else month + 1, 1) - timedelta(days=1)
            return {"resolved": start.isoformat(), "precision": "month", "range": [start.isoformat(), end.isoformat()]}

    # 3) 年 + 季节：2019 年夏天 / 2026年冬
    match = re.search(r"(\d{4})\s*年\s*(春|夏|秋|冬)(?:季|天)?", text)
    if match:
        year, season = int(match.group(1)), _SEASON_NAMES[match.group(2)]
        start, end = _season_range(year, season)
        return {"resolved": start.isoformat(), "precision": "season", "range": [start.isoformat(), end.isoformat()]}

    # 4) 只有年份：2019 年
    match = re.search(r"(\d{4})\s*年(?:\s|$|[，。、])", text)
    if match:
        year = int(match.group(1))
        return {"resolved": f"{year}-01-01", "precision": "year", "range": [f"{year}-01-01", f"{year}-12-31"]}

    # 5) 相对日：今天 / 昨天 / 前天 / 大前天 / 明天 / 后天 / N 天前
    offsets = {"今天": 0, "今日": 0, "昨天": -1, "昨日": -1, "前天": -2, "大前天": -3,
               "明天": 1, "明日": 1, "后天": 2}
    for word, offset in offsets.items():
        if word in text:
            value = reference + timedelta(days=offset)
            return {"resolved": value.isoformat(), "precision": "day", "range": [value.isoformat(), value.isoformat()]}

    match = re.search(r"(\d+)\s*天前", text)
    if match:
        value = reference - timedelta(days=int(match.group(1)))
        return {"resolved": value.isoformat(), "precision": "day", "range": [value.isoformat(), value.isoformat()]}

    # 6) 周内：上周三 / 这周三 / 周三 / 上上周三
    weekday = _weekday(text)
    if weekday is not None:
        monday = reference - timedelta(days=reference.weekday())
        if "上上周" in text:
            target = monday - timedelta(days=14) + timedelta(days=weekday)
        elif "上周" in text or "上个星期" in text:
            target = monday - timedelta(days=7) + timedelta(days=weekday)
        elif "下周" in text:
            target = monday + timedelta(days=7 + weekday)
        else:  # "周三" / "这周三"：指本周
            target = monday + timedelta(days=weekday)
        return {"resolved": target.isoformat(), "precision": "day", "range": [target.isoformat(), target.isoformat()]}

    # 6.5) 年偏移 + 月：去年三月 / 今年十二月
    match = re.search(r"(去年|今年|明年)\s*(十[一二]|[一二三四五六七八九十]|\d{1,2})\s*月(?:份)?", text)
    if match:
        shift = {"去年": -1, "今年": 0, "明年": 1}[match.group(1)]
        month = _month_number(match.group(2))
        if month:
            return _month_result(reference.year + shift, month, year_assumed=False)

    # 6.6) 只有月份：一月 / 一月份 / 12月
    # 年份取记录时间所在年，并在字段里标明"年份是假设的"，不假装精确。
    match = re.search(r"(?<![\d年])(十[一二三四五六七八九]?|[一二三四五六七八九]|\d{1,2})\s*月(?:份)?", text)
    if match:
        month = _month_number(match.group(1))
        if month:
            return _month_result(reference.year, month, year_assumed=True)

    # 7) 月粒度：上个月 / 这个月
    if "上个月" in text or "上月" in text:
        first = date(reference.year, reference.month, 1)
        end = first - timedelta(days=1)
        start = date(end.year, end.month, 1)
        return {"resolved": start.isoformat(), "precision": "month", "range": [start.isoformat(), end.isoformat()]}

    # 8) 年粒度：去年 / 今年 / 明年
    if "去年" in text:
        year = reference.year - 1
        return {"resolved": f"{year}-01-01", "precision": "year", "range": [f"{year}-01-01", f"{year}-12-31"]}
    if "今年" in text:
        year = reference.year
        return {"resolved": f"{year}-01-01", "precision": "year", "range": [f"{year}-01-01", f"{year}-12-31"]}
    if "明年" in text:
        year = reference.year + 1
        return {"resolved": f"{year}-01-01", "precision": "year", "range": [f"{year}-01-01", f"{year}-12-31"]}

    return {"resolved": None, "precision": None, "range": None}


def enrich(time_info: dict | None, *, recorded_at: str | datetime | None) -> dict | None:
    """把解析结果补进 ``time`` 字段（模型给的值不够时以服务端为准）。

    * ``resolved``：能确定日期就写具体日期（``上周三`` → 具体某天）；
    * ``precision``：``day`` / ``month`` / ``season`` / ``year``，**如实标注精度**；
    * ``range``：区间（季节/月/年），避免用"某天"假装精确。
    """
    if not time_info:
        return time_info

    reference = _as_local_date(recorded_at)
    if reference is None:
        return time_info

    parsed = resolve(time_info.get("raw"), reference)
    if parsed["resolved"] is None:
        return time_info

    # 服务端能算就以服务端为准；算不出来才保留模型给的
    time_info = dict(time_info)
    time_info["resolved"] = parsed["resolved"]
    time_info["precision"] = parsed["precision"]
    time_info["range"] = parsed["range"]
    return time_info


def _as_local_date(value: str | datetime | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone().date() if value.tzinfo else value.date()
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.astimezone().date() if parsed.tzinfo else parsed.date()


__all__ = ["enrich", "resolve"]
