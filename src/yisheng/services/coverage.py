"""覆盖率（B0 的数据前提）。

**必须区分两种覆盖率**（架构审查意见 10）：

* **textual coverage**：处理过的字符 / 总字符 —— 可算，来自 ``generator_meta.input_range``；
* **semantic coverage**：抽出的有意义命题 / 实际命题总数 —— **算不出来**（分母需要人工 gold）。

本模块只算前者；后者恒为 ``None`` 并附 ``semantic_status='not_available'``。
**不许**用 facts 条数冒充语义覆盖率 —— 那正是 Phase 2 踩过的"精确率测标注覆盖率"。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..db import repository
from ..system import sql


def _ranges_of(conn: sqlite3.Connection, experience_id: str) -> list[tuple[int, int]]:
    """收集该经历所有解释的 input_range（缺失的不推测，直接跳过）。"""
    rows = conn.execute(sql.get("cov.meta_by_experience"), {"experience_id": experience_id}).fetchall()
    ranges: list[tuple[int, int]] = []
    for row in rows:
        try:
            meta = json.loads(row["generator_meta"] or "{}")
        except (TypeError, json.JSONDecodeError):  # pragma: no cover - 防御
            continue
        span = meta.get("input_range") if isinstance(meta, dict) else None
        if isinstance(span, list) and len(span) == 2 and all(isinstance(v, int) for v in span):
            ranges.append((int(span[0]), int(span[1])))
    return ranges


def _union_length(ranges: list[tuple[int, int]]) -> int:
    if not ranges:
        return 0
    merged: list[list[int]] = []
    for start, end in sorted(ranges):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return sum(end - start for start, end in merged)


def coverage(conn: sqlite3.Connection, experience_id: str) -> dict[str, Any]:
    experience = repository.get_experience(conn, experience_id)
    if experience is None:
        return {
            "experience_id": experience_id,
            "exists": False,
            "total_chars": 0,
            "processed_chars": 0,
            "coverage_textual": None,
            "coverage_semantic": None,
            "semantic_status": "not_available",
            "versions": 0,
            "versions_without_range": 0,
            "head_id": None,
            "head_generator_kind": None,
        }

    total = len(experience["content"])
    ranges = _ranges_of(conn, experience_id)
    processed = min(total, _union_length(ranges))
    versions = conn.execute(
        sql.get("cov.version_count"), {"experience_id": experience_id}
    ).fetchone()
    head = conn.execute(sql.get("cov.head"), {"experience_id": experience_id}).fetchone()
    head_generator = conn.execute(
        sql.get("cov.head_generator"), {"experience_id": experience_id}
    ).fetchone()
    version_count = int(versions["n"]) if versions else 0

    return {
        "experience_id": experience_id,
        "exists": True,
        "total_chars": total,
        "processed_chars": processed,
        "coverage_textual": round(processed / total, 3) if total else None,
        "coverage_semantic": None,
        "semantic_status": "not_available",
        "versions": version_count,
        "versions_without_range": version_count - len(ranges),
        "head_id": head["interpretation_id"] if head else None,
        "head_generator_kind": head_generator["kind"] if head_generator else None,
    }


__all__ = ["coverage"]
