"""文档元数据（标题/作者/别名）：存在侧库，不动 P1 的经历表。

为什么在侧库：`experiences` 的形态被 P1 冻结（4 表、字段不可加），
而标题是**导入时的元数据**，属于可重建的派生物，放 `document_meta` 最合适。
"""

from __future__ import annotations

import re
from typing import Any

from yisheng.system import sql, store

_TITLE = re.compile(r"^#\s*标题[:：]\s*(.+)$")
_AUTHOR = re.compile(r"^#\s*作者[:：]\s*(.+)$")


def parse_header(raw: str) -> dict[str, str]:
    """从维基文库文本的头部注释里取标题/作者；取不到就返回空。"""
    head = raw.split("\n\n", 1)[0]
    found: dict[str, str] = {}
    for line in head.splitlines():
        title = _TITLE.match(line.strip())
        if title:
            found["title"] = title.group(1).strip()
            continue
        author = _AUTHOR.match(line.strip())
        if author:
            found["author"] = author.group(1).strip()
    return found


def set_meta(
    sysconn: Any,
    experience_id: str,
    *,
    title: str | None = None,
    author: str | None = None,
    aliases: list[str] | None = None,
    source: str | None = None,
) -> None:
    sysconn.execute(
        sql.get("meta.upsert"),
        {
            "experience_id": experience_id,
            "title": title,
            "author": author,
            "aliases": "|".join(alias for alias in (aliases or []) if alias) or None,
            "source": source,
            "updated_at": store.utc_now(),
        },
    )


def get(sysconn: Any, experience_id: str) -> dict | None:
    row = sysconn.execute(sql.get("meta.get"), {"experience_id": experience_id}).fetchone()
    if row is None:
        return None
    aliases = [item for item in (row["aliases"] or "").split("|") if item]
    return {
        "experience_id": row["experience_id"],
        "title": row["title"],
        "author": row["author"],
        "aliases": aliases,
        "source": row["source"],
    }


def all_meta(sysconn: Any) -> list[dict]:
    rows = sysconn.execute(sql.get("meta.all")).fetchall()
    return [
        {
            "experience_id": row["experience_id"],
            "title": row["title"],
            "author": row["author"],
            "aliases": [item for item in (row["aliases"] or "").split("|") if item],
            "source": row["source"],
        }
        for row in rows
    ]


def find_in_query(sysconn: Any, query: str) -> list[dict]:
    """问题里提到的标题/别名（长名优先），返回命中的元数据。"""
    hits = []
    for item in all_meta(sysconn):
        names = [name for name in [item["title"], *item["aliases"]] if name]
        matched = [name for name in names if len(name) >= 2 and name in query]
        if matched:
            hits.append({**item, "matched": max(matched, key=len)})
    hits.sort(key=lambda item: len(item["matched"]), reverse=True)
    return hits


def title_of(experience_id: str) -> str | None:
    """尽力而为：给候选片段配一个可读标题；侧库不可用时返回 None。"""
    try:
        sysconn = store.connect()
    except Exception:  # noqa: BLE001
        return None
    try:
        item = get(sysconn, experience_id)
        return item["title"] if item else None
    except Exception:  # noqa: BLE001
        return None
    finally:
        sysconn.close()


__all__ = ["all_meta", "find_in_query", "get", "parse_header", "set_meta", "title_of"]
