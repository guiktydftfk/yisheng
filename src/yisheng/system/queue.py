"""任务队列：入队、租约、回收、完成、失败、统计。

设计要点（对应 `docs/architecture/07-WalkingSkeleton.md`）：

* **租约**（lease）而不是"取走即删"：worker 崩溃后任务自动回到队列，可续跑。
* **幂等入队**：同一 ``(kind, target_id)`` 同时只允许一条未完成任务（部分唯一索引）。
* **失败上限**：未到上限退回队列重试，达到上限转 ``dead``（死信）。

SQL 全部来自 ``queries.sql``（契约要求 SQL 不散落在业务模块里）。
"""

from __future__ import annotations

import sqlite3
import uuid

from .. import config
from . import sql
from .store import dumps, utc_after, utc_now

STATUSES = ("queued", "leased", "done", "failed", "dead")


def enqueue(
    conn: sqlite3.Connection,
    *,
    kind: str,
    target_id: str,
    payload: dict | None = None,
    priority: int = 0,
) -> tuple[str, bool]:
    """入队。返回 ``(task_id, created)``；若已有未完成任务，返回既有的 id。"""
    payload_json = dumps(payload or {})
    existing = conn.execute(
        sql.get("tasks.existing_open"),
        {"kind": kind, "target_id": target_id, "payload": payload_json},
    ).fetchone()
    if existing is not None:
        return str(existing["id"]), False

    task_id = f"task-{uuid.uuid4()}"
    conn.execute(
        sql.get("tasks.insert"),
        {
            "id": task_id,
            "kind": kind,
            "target_id": target_id,
            "payload": payload_json,
            "priority": priority,
            "now": utc_now(),
        },
    )
    return task_id, True


def reclaim_expired(conn: sqlite3.Connection) -> int:
    """把租约过期的任务退回 queued。返回回收条数。"""
    cur = conn.execute(sql.get("tasks.reclaim"), {"now": utc_now()})
    return cur.rowcount or 0


def lease_next(conn: sqlite3.Connection, *, lease_seconds: int | None = None) -> dict | None:
    """取一条待办任务并加租约；没有则返回 None。"""
    reclaim_expired(conn)
    row = conn.execute(sql.get("tasks.pick")).fetchone()
    if row is None:
        return None

    lease = lease_seconds if lease_seconds is not None else config.WORKER_LEASE_SECONDS
    conn.execute(
        sql.get("tasks.lease"),
        {"lease_until": utc_after(lease), "now": utc_now(), "id": row["id"]},
    )
    return dict(row)


def complete(conn: sqlite3.Connection, task_id: str) -> None:
    conn.execute(sql.get("tasks.complete"), {"now": utc_now(), "id": task_id})


def fail(conn: sqlite3.Connection, task_id: str, error: str, *, max_attempts: int | None = None) -> str:
    """记一次失败；未到上限则**退回队列重试**，到上限转 ``dead``。返回新状态。"""
    limit = max_attempts if max_attempts is not None else config.WORKER_MAX_ATTEMPTS
    row = conn.execute(sql.get("tasks.attempts"), {"id": task_id}).fetchone()
    attempts = int(row["attempts"]) + 1 if row else limit
    status = "dead" if attempts >= limit else "queued"
    conn.execute(
        sql.get("tasks.fail"),
        {
            "status": status,
            "attempts": attempts,
            "error": error[:500],
            "now": utc_now(),
            "id": task_id,
        },
    )
    return status


def counts(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(sql.get("tasks.counts")).fetchall()
    result = {status: 0 for status in STATUSES}
    for row in rows:
        result[str(row["status"])] = int(row["n"])
    result["total"] = sum(result[status] for status in STATUSES)
    return result


def backlog(conn: sqlite3.Connection, *, limit: int = 50) -> dict[str, object]:
    """运维视图：各状态计数 + 死信/失败明细。"""
    dead = [dict(row) for row in conn.execute(sql.get("tasks.backlog"), {"limit": limit}).fetchall()]
    return {"counts": counts(conn), "failed": dead}


__all__ = [
    "STATUSES",
    "backlog",
    "complete",
    "counts",
    "enqueue",
    "fail",
    "lease_next",
    "reclaim_expired",
]
