"""经历的处理状态：把"持久化成功"与"解释处理完成"分开（审查意见 5）。

骨架阶段没有新 HTTP 端点（端点集合被契约测试写死为 8 条），因此通过 CLI 暴露。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from .. import config
from ..db import repository
from ..system import sql
from . import coverage


def _task_state(sysconn: sqlite3.Connection, experience_id: str) -> dict[str, Any] | None:
    row = sysconn.execute(sql.get("status.task"), {"experience_id": experience_id}).fetchone()
    return dict(row) if row else None


def experience_status(conn: sqlite3.Connection, sysconn: sqlite3.Connection, experience_id: str) -> dict[str, Any]:
    """返回 ``persisted``（经历已落库）与 ``interpretation``（解释处理状态）两块。"""
    experience = repository.get_experience(conn, experience_id)
    if experience is None:
        return {"experience": {"id": experience_id, "persisted": False}, "interpretation": None}

    stats = coverage.coverage(conn, experience_id)
    task = _task_state(sysconn, experience_id)
    generator_kind = stats.get("head_generator_kind")
    citable = generator_kind in config.CITABLE_GENERATOR_KINDS

    if stats["head_id"]:
        status = "done"
    elif task is None:
        status = "none"
    else:
        status = str(task["status"])

    return {
        "experience": {
            "id": experience["id"],
            "persisted": True,
            "created_at": experience["recorded_at"],
            "chars": len(experience["content"]),
        },
        "interpretation": {
            "status": status,
            "head_id": stats["head_id"],
            "generator_kind": generator_kind,
            "citable": citable,
            "citable_reason": None
            if citable
            else "该解释由规则生成，只用于诊断，不能作为证据引用",
            "versions": stats["versions"],
            "versions_without_range": stats["versions_without_range"],
            "coverage_textual": stats["coverage_textual"],
            "coverage_semantic": None,
            "semantic_status": "not_available",
            "attempts": task["attempts"] if task else 0,
            "last_error": task["last_error"] if task else None,
            "task_updated_at": task["updated_at"] if task else None,
        },
    }


__all__ = ["experience_status"]
