"""P2.5 离线再提取：把长经历分段重读，补足覆盖率。

设计（`docs/architecture/07-WalkingSkeleton.md` 之后确定的 P2.5 边界）：

* 窗口 = ``LLM_INPUT_CHAR_LIMIT``，相邻窗口重叠 ``REEXTRACT_OVERLAP_CHARS``；
* 只对**覆盖不足**的窗口排任务，已覆盖的部分不重复花钱；
* 每段写一份**新解释**（``input_range`` 标明范围），旧版本一律保留；
* **不合并、不删除、不改 head 语义**——读路径自己跨版本取事实（"Head 不是唯一事实来源"）。

为什么不做"合并版"：那需要一个新 ``generator_kind``，属于改主库 CHECK 约束（C2），
已登记为 `FutureResearch.md` 的 F7，本轮不做。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from .. import config
from ..db import repository
from ..system import queue, sql

#: 相邻窗口重叠的字符数（实验结论：100 字足够避免切断跨段事实，又几乎不产生重复）
REEXTRACT_OVERLAP_CHARS = 100


def _covered_ranges(conn: sqlite3.Connection, experience_id: str) -> list[tuple[int, int]]:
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


def _union(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[list[int]] = []
    for start, end in sorted(ranges):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def _window_len() -> int:
    return max(200, int(config.LLM_INPUT_CHAR_LIMIT))


def plan_windows(conn: sqlite3.Connection, experience_id: str) -> list[tuple[int, int]]:
    """返回仍未覆盖的窗口（按顺序）。"""
    experience = repository.get_experience(conn, experience_id)
    if experience is None:
        return []
    total = len(experience["content"])
    if total == 0:
        return []

    window = _window_len()
    covered = _union(_covered_ranges(conn, experience_id))

    def covered_ratio(start: int, end: int) -> float:
        span = end - start
        if span <= 0:
            return 1.0
        hit = 0
        for c_start, c_end in covered:
            hit += max(0, min(end, c_end) - max(start, c_start))
        return hit / span

    windows: list[tuple[int, int]] = []
    start = 0
    while start < total:
        end = min(start + window, total)
        if covered_ratio(start, end) < 0.95:
            windows.append((start, end))
        if end >= total:
            break
        start = end - REEXTRACT_OVERLAP_CHARS
    return windows


def enqueue(conn: sqlite3.Connection, sysconn: sqlite3.Connection, experience_id: str, *, max_windows: int | None = None) -> int:
    """把未覆盖窗口排进队列，返回新入队条数。"""
    windows = plan_windows(conn, experience_id)
    if max_windows is not None:
        windows = windows[:max_windows]
    created = 0
    for start, end in windows:
        _, is_new = queue.enqueue(
            sysconn, kind="reextract", target_id=experience_id,
            payload={"span": [start, end]}, priority=1,
        )
        created += int(is_new)
    return created


def enqueue_all(conn: sqlite3.Connection, sysconn: sqlite3.Connection, *, max_windows_per_experience: int = 4) -> dict[str, Any]:
    """对全部经历排再提取任务（逐条限量，避免一次塞爆队列）。"""
    rows = conn.execute(sql.get("reextract.experiences")).fetchall()
    total = 0
    for row in rows:
        total += enqueue(conn, sysconn, row["id"], max_windows=max_windows_per_experience)
    return {"experiences": len(rows), "tasks": total}


__all__ = ["REEXTRACT_OVERLAP_CHARS", "enqueue", "enqueue_all", "plan_windows"]
