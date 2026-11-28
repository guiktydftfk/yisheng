"""元记忆事件：只追加的处理历史。

元记忆不另建数据库，而是"事件流 + 视图"（`docs/architecture/03-协作与元记忆.md` §三）。
所有模块通过 :func:`emit` 写入，任何"当前元记忆"都是对这张表的查询结果。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from . import sql
from .store import dumps, utc_now


def emit(
    conn: sqlite3.Connection,
    *,
    actor: str,
    action: str,
    target_kind: str | None = None,
    target_id: str | None = None,
    outcome: str = "ok",
    detail: dict[str, Any] | None = None,
    policy_id: str | None = None,
    model_digest: str | None = None,
    prompt_version: str | None = None,
) -> int:
    cur = conn.execute(
        sql.get("events.insert"),
        {
            "at": utc_now(),
            "actor": actor,
            "action": action,
            "target_kind": target_kind,
            "target_id": target_id,
            "policy_id": policy_id,
            "model_digest": model_digest,
            "prompt_version": prompt_version,
            "outcome": outcome,
            "detail": dumps(detail) if detail is not None else None,
        },
    )
    return int(cur.lastrowid or 0)


def recent(conn: sqlite3.Connection, *, limit: int = 50, action: str | None = None) -> list[dict[str, Any]]:
    if action:
        rows = conn.execute(sql.get("events.recent_by_action"), {"action": action, "limit": limit}).fetchall()
    else:
        rows = conn.execute(sql.get("events.recent"), {"limit": limit}).fetchall()
    return [dict(row) for row in rows]


def count_by_outcome(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(sql.get("events.count_by_outcome")).fetchall()
    return {str(row["o"]): int(row["n"]) for row in rows}


__all__ = ["count_by_outcome", "emit", "recent"]
