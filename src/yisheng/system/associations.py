"""关联记录（P4）的读写与失效。

约定：
* 表结构在 ``system/schema.sql``，连接系统库时自动创建（可重复执行）。
* 本模块**不提供**物理删除单条记录的方法——失效用 ``retire()``，历史保留。
  只有 ``drop_all()`` 用于回滚整张派生物表。
* 关联端点只能是 experience / interpretation / fact；事实用 (id, item_path) 定位。
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from yisheng.system import sql, store

KINDS = ("experience", "interpretation", "fact")

RELATIONS = (
    "temporal_before",
    "temporal_after",
    "temporal_overlap",
    "same_entity_candidate",
    "same_event_candidate",
    "shared_topic",
    "related_to",
)

STATUSES = ("candidate", "confirmed", "rejected", "retired", "superseded")

# v1 里哪些关系允许进入 confirmed（关系类型 → 是否可确认）
CONFIRMABLE = {
    "temporal_before": True,
    "temporal_after": True,
    "temporal_overlap": False,
    "same_entity_candidate": False,
    "same_event_candidate": False,
    "shared_topic": False,
    "related_to": False,
}


class AssociationError(ValueError):
    """关联参数不合法（端点类型、关系类型、证据缺失等）。"""


def _check_endpoint(kind: str, ident: str, item_path: str | None) -> None:
    if kind not in KINDS:
        raise AssociationError(f"非法端点类型：{kind}")
    if not ident:
        raise AssociationError("端点 id 不能为空")
    if kind == "fact" and not item_path:
        raise AssociationError("fact 端点必须带 item_path（如 'facts[3]'）")
    if kind != "fact" and item_path is not None:
        raise AssociationError(f"{kind} 端点不应带 item_path")


def create(
    conn: Any,
    *,
    src_kind: str,
    src_id: str,
    dst_kind: str,
    dst_id: str,
    relation: str,
    evidence_refs: list[dict],
    generator_kind: str,
    src_item_path: str | None = None,
    dst_item_path: str | None = None,
    status: str = "candidate",
    relation_detail: str | None = None,
    valid_at: str | None = None,
    invalid_at: str | None = None,
    supersedes: str | None = None,
    generator_version: str | None = None,
    generator_params: dict | None = None,
    generator_meta: dict | None = None,
    confirmed_by: str | None = None,
    derived_from: list[str] | None = None,
) -> str:
    """写入一条关联；返回 id。重复的"活"关联会被唯一索引拒绝。"""
    _check_endpoint(src_kind, src_id, src_item_path)
    _check_endpoint(dst_kind, dst_id, dst_item_path)
    if relation not in RELATIONS:
        raise AssociationError(f"非法关系类型：{relation}")
    if status not in STATUSES:
        raise AssociationError(f"非法状态：{status}")
    if status == "confirmed" and not CONFIRMABLE[relation]:
        raise AssociationError(f"{relation} 在 v1 不允许直接置为 confirmed")
    if status == "confirmed" and not confirmed_by:
        raise AssociationError("confirmed 必须记录 confirmed_by（确认边界）")
    if generator_kind not in ("rule", "llm", "manual"):
        raise AssociationError(f"非法 generator_kind：{generator_kind}")
    if not evidence_refs:
        raise AssociationError("关联必须带 evidence_refs：没有可定位证据的关联不允许写入")
    for ref in evidence_refs:
        if not isinstance(ref, dict) or not ref.get("experience_id"):
            raise AssociationError("evidence_refs 的每一项都必须含 experience_id")

    assoc_id = str(uuid.uuid4())
    conn.execute(
        sql.get("assoc.insert"),
        {
            "id": assoc_id,
            "src_kind": src_kind,
            "src_id": src_id,
            "src_item_path": src_item_path,
            "dst_kind": dst_kind,
            "dst_id": dst_id,
            "dst_item_path": dst_item_path,
            "relation": relation,
            "relation_detail": relation_detail,
            "status": status,
            "evidence_refs": json.dumps(evidence_refs, ensure_ascii=False),
            "valid_at": valid_at,
            "invalid_at": invalid_at,
            "asserted_at": store.utc_now(),
            "supersedes": supersedes,
            "generator_kind": generator_kind,
            "generator_version": generator_version,
            "generator_params": json.dumps(generator_params or {}, ensure_ascii=False),
            "generator_meta": json.dumps(generator_meta or {}, ensure_ascii=False),
            "confirmed_by": confirmed_by,
            "derived_from": json.dumps(derived_from or [], ensure_ascii=False),
        },
    )
    return assoc_id


def retire(conn: Any, assoc_id: str, reason: str) -> None:
    """失效一条关联：保留历史，不物理删除。"""
    if not reason:
        raise AssociationError("失效必须写原因")
    conn.execute(sql.get("assoc.retire"), {"id": assoc_id, "reason": reason, "at": store.utc_now()})


def live(conn: Any, kind: str, ident: str, item_path: str | None = None) -> list[dict]:
    """取某个端点上仍然有效的关联。"""
    rows = conn.execute(
        sql.get("assoc.live_by_src"),
        {"kind": kind, "id": ident, "item_path": item_path or ""},
    ).fetchall()
    return [dict(row) for row in rows]


def counts(conn: Any) -> dict[str, int]:
    rows = conn.execute(sql.get("assoc.counts")).fetchall()
    return {row["status"]: row["n"] for row in rows}


def drop_all(conn: Any) -> None:
    """回滚：整表删除（仅派生物；下次连接会按 schema.sql 自动重建空表）。"""
    conn.execute(sql.get("assoc.drop_table"))
