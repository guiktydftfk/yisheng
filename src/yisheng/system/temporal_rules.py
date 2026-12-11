"""时间关系规则（P4-C 第一批）：纯确定性，不用模型。

输入是 P2 解释里的 ``time`` 记录：

    {"raw": "昨天晚上", "resolved": "2026-11-25", "range": ["2026-11-25","2026-11-25"],
     "precision": "day"}

规则只做三件事：
1. 把 ``range`` 按 ``precision`` 展开成一个日区间（day / month / year）；
2. 比较两个区间，得出 before / after / overlap；
3. 把时间说法本身作为证据（必须能在原文里逐字定位），拿不到证据就不建边。

**不做的**：不解析"上周末""前很久"这类没有 resolved 的说法；不猜。
"""

from __future__ import annotations

import calendar
import datetime as dt
from typing import Any, Iterable

from yisheng.system import associations, sql

PRECISIONS = ("day", "month", "year")


def interval_of(time_record: Any) -> tuple[dt.date, dt.date] | None:
    """把解释里的 time 记录展开成闭区间；拿不到就返回 None（不猜）。"""
    if not isinstance(time_record, dict):
        return None
    precision = time_record.get("precision")
    if precision not in PRECISIONS:
        return None

    span = time_record.get("range")
    if isinstance(span, list) and len(span) == 2 and all(isinstance(x, str) for x in span):
        start = _parse_date(span[0])
        end = _parse_date(span[1])
        if start and end and start <= end:
            return (start, end)
        return None

    resolved = time_record.get("resolved")
    if isinstance(resolved, str):
        day = _parse_date(resolved)
        if day:
            return _expand(day, precision)
    return None


def _parse_date(value: str) -> dt.date | None:
    try:
        return dt.date.fromisoformat(value[:10])
    except (ValueError, TypeError):
        return None


def _expand(day: dt.date, precision: str) -> tuple[dt.date, dt.date]:
    if precision == "day":
        return (day, day)
    if precision == "month":
        last = calendar.monthrange(day.year, day.month)[1]
        return (dt.date(day.year, day.month, 1), dt.date(day.year, day.month, last))
    return (dt.date(day.year, 1, 1), dt.date(day.year, 12, 31))


def relation_of(a: tuple[dt.date, dt.date], b: tuple[dt.date, dt.date]) -> tuple[str, str]:
    """返回 (relation, detail)。detail 记录两端的精度组合，便于事后筛选。"""
    (a_start, a_end), (b_start, b_end) = a, b
    if a_end < b_start:
        return "temporal_before", "disjoint"
    if b_end < a_start:
        return "temporal_after", "disjoint"
    if a_start == a_end and b_start == b_end and a_start == b_start:
        return "temporal_overlap", "same_day"
    if a_start == b_start and a_end == b_end:
        return "temporal_overlap", "same_interval"
    return "temporal_overlap", "partial"


def time_evidence(content: str, time_record: Any) -> dict | None:
    """把时间说法本身变成可定位证据；定位不到就返回 None（宁可不建边）。"""
    if not isinstance(time_record, dict):
        return None
    raw = time_record.get("raw")
    if not isinstance(raw, str) or not raw.strip():
        return None
    # raw 可能是"昨天晚上、凌晨四点多、今天中午"，取第一个能在原文里找到的片段
    parts = [p.strip() for p in raw.replace("，", "、").replace(",", "、").split("、")]
    for part in parts:
        if not part:
            continue
        start = content.find(part)
        if start >= 0:
            return {"span": [start, start + len(part)], "quote": part}
    return None


def pair_relations(records: dict[str, tuple[str, Any]]) -> Iterable[dict]:
    """对每两个"有时间"的经历给出候选关系。records: id -> (content, time_record)。"""
    items = [(ident, content, time_record) for ident, (content, time_record) in records.items()]
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            id_a, content_a, time_a = items[i]
            id_b, content_b, time_b = items[j]
            interval_a = interval_of(time_a)
            interval_b = interval_of(time_b)
            if interval_a is None or interval_b is None:
                continue
            relation, detail = relation_of(interval_a, interval_b)
            evidence_a = time_evidence(content_a, time_a)
            evidence_b = time_evidence(content_b, time_b)
            if evidence_a is None or evidence_b is None:
                continue
            # 规范化：一律用"早 → 晚"表示，避免 before/after 两种同义写法并存
            if relation == "temporal_after":
                id_a, id_b = id_b, id_a
                evidence_a, evidence_b = evidence_b, evidence_a
                relation = "temporal_before"
            yield {
                "src_id": id_a,
                "dst_id": id_b,
                "relation": relation,
                "detail": detail,
                "evidence": [
                    {"experience_id": id_a, **evidence_a},
                    {"experience_id": id_b, **evidence_b},
                ],
            }


def generate(conn: Any, sysconn: Any, *, write: bool = False) -> dict:
    """读取"有 time 记录的当前解释"，生成时间关系。

    write=False 时只统计，不写库（用于隔离评测）。
    before/after 可直接 confirmed（规则确定）；overlap 只能是 candidate。
    """
    rows = conn.execute(sql.get("assoc.time_records")).fetchall()
    records: dict[str, tuple[str, Any]] = {}
    for row in rows:
        import json

        try:
            payload = json.loads(row["interp"])
        except (TypeError, ValueError):
            continue
        time_record = payload.get("time") if isinstance(payload, dict) else None
        if interval_of(time_record) is None:
            continue
        records[row["id"]] = (row["content"], time_record)

    stats = {"with_time": len(records), "pairs": 0, "written": 0, "skipped_duplicate": 0}
    details = []
    for item in pair_relations(records):
        stats["pairs"] += 1
        detail = dict(item)
        details.append(detail)
        if not write:
            continue
        try:
            associations.create(
                sysconn,
                src_kind="experience",
                src_id=item["src_id"],
                dst_kind="experience",
                dst_id=item["dst_id"],
                relation=item["relation"],
                relation_detail=item["detail"],
                evidence_refs=item["evidence"],
                generator_kind="rule",
                generator_version="temporal-v1",
                status="candidate" if item["relation"] == "temporal_overlap" else "confirmed",
                confirmed_by=None if item["relation"] == "temporal_overlap" else "rule:temporal-v1",
                derived_from=["rule:temporal-v1"],
            )
            stats["written"] += 1
        except Exception as exc:  # noqa: BLE001 - 唯一索引冲突即重复
            if exc.__class__.__name__ == "IntegrityError":
                stats["skipped_duplicate"] += 1
            else:
                raise
    return {"stats": stats, "items": details}
