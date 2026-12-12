"""会话工作记忆（Contextual Memory Activation · 最小实现）。

原则（见 docs/研究-情境化记忆激活-20261213.md）：
* 只存"这一轮在聊什么"，**不进长期记忆**；
* 有 TTL，过期即清，可整表删除重来（派生物）；
* 只由读路径写，`/observe` 仍是长期记忆的唯一入口。
"""

from __future__ import annotations

from typing import Any

from yisheng.system import sql, store

DEFAULT_TTL_MINUTES = 120


def append_turn(sysconn: Any, session_id: str, *, role: str, text: str) -> int:
    """追加一轮；返回该轮的 turn_index。"""
    if not session_id:
        raise ValueError("session_id 不能为空")
    row = sysconn.execute(
        sql.get("session.next_index"), {"session_id": session_id}
    ).fetchone()
    index = int(row["next_index"] or 0)
    sysconn.execute(
        sql.get("session.append"),
        {
            "session_id": session_id,
            "turn_index": index,
            "role": role,
            "text": text,
            "created_at": store.utc_now(),
        },
    )
    return index


def recent(sysconn: Any, session_id: str, *, limit: int = 3) -> list[str]:
    """取最近若干轮的用户发言（按时间正序返回，便于拼接）。"""
    if not session_id:
        return []
    rows = sysconn.execute(
        sql.get("session.recent"), {"session_id": session_id, "limit": limit}
    ).fetchall()
    return [f"{row['text']}" for row in reversed(rows)]


def purge_expired(sysconn: Any, *, ttl_minutes: int = DEFAULT_TTL_MINUTES) -> int:
    """清掉过期的会话轮次；返回删除行数。"""
    row = sysconn.execute(
        sql.get("session.purge"), {"ttl_minutes": ttl_minutes}
    )
    return row.rowcount or 0


def counts(sysconn: Any) -> dict[str, int]:
    row = sysconn.execute(sql.get("session.counts")).fetchone()
    return {"turns": int(row["n"] or 0), "sessions": int(row["s"] or 0)}


def clear_session(sysconn: Any, session_id: str) -> int:
    row = sysconn.execute(sql.get("session.clear"), {"session_id": session_id})
    return row.rowcount or 0


__all__ = ["append_turn", "clear_session", "counts", "purge_expired", "recent"]
