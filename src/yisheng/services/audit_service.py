"""审计五问（借 BPMA 的 AuditEval 分类）。

对应问题：
  origin         这条解释来自哪条经历、哪段原文？
  supersession   这条经历的解释被谁取代、为什么？
  attribution    某条事实引的文是否真的在原文里？
  belief_at      某个时间点，系统当时的判断是哪一版？
  contamination  正式库里有没有混入评测/测试内容？

只读；不改任何数据。
"""

from __future__ import annotations

import json
from typing import Any

from yisheng.system import sql


def origin(conn: Any, interpretation_id: str) -> dict:
    row = conn.execute(sql.get("audit.interpretation"), {"id": interpretation_id}).fetchone()
    if row is None:
        return {"found": False, "interpretation_id": interpretation_id}
    payload = json.loads(row["content"])
    return {
        "found": True,
        "interpretation_id": interpretation_id,
        "experience_id": row["experience_id"],
        "generator_kind": row["generator_kind"],
        "generator_version": row["generator_version"],
        "recorded_at": row["recorded_at"],
        "facts": len(payload.get("facts") or []),
    }


def supersession(conn: Any, experience_id: str) -> dict:
    rows = conn.execute(sql.get("audit.versions"), {"experience_id": experience_id}).fetchall()
    head = conn.execute(sql.get("cov.head"), {"experience_id": experience_id}).fetchone()
    versions = [
        {
            "interpretation_id": row["id"],
            "generator_kind": row["generator_kind"],
            "recorded_at": row["recorded_at"],
            "is_head": bool(head) and row["id"] == head["interpretation_id"],
        }
        for row in rows
    ]
    return {"experience_id": experience_id, "versions": versions, "count": len(versions)}


def attribution(conn: Any, interpretation_id: str, fact_index: int) -> dict:
    row = conn.execute(sql.get("audit.interpretation"), {"id": interpretation_id}).fetchone()
    if row is None:
        return {"found": False}
    payload = json.loads(row["content"])
    facts = payload.get("facts") or []
    if not (0 <= fact_index < len(facts)):
        return {"found": False, "reason": "fact_index_out_of_range"}
    experience = conn.execute(
        sql.get("assoc.experience_by_id"), {"id": row["experience_id"]}
    ).fetchone()
    content = experience["content"] if experience else ""
    spans = []
    ok = True
    for evidence in facts[fact_index].get("evidence") or []:
        start, end = evidence.get("start"), evidence.get("end")
        quote = evidence.get("quote")
        valid = (
            isinstance(start, int) and isinstance(end, int) and isinstance(quote, str)
            and content[start:end] == quote
        )
        spans.append({"span": [start, end], "quote": quote, "verbatim": valid})
        ok = ok and valid
    return {
        "found": True,
        "interpretation_id": interpretation_id,
        "fact_index": fact_index,
        "statement": facts[fact_index].get("text"),
        "spans": spans,
        "verbatim": ok,
    }


def belief_at(conn: Any, experience_id: str, at: str) -> dict:
    row = conn.execute(
        sql.get("audit.belief_at"), {"experience_id": experience_id, "at": at}
    ).fetchone()
    if row is None:
        return {"found": False, "experience_id": experience_id, "at": at}
    return {
        "found": True,
        "experience_id": experience_id,
        "at": at,
        "interpretation_id": row["id"],
        "generator_kind": row["generator_kind"],
        "recorded_at": row["recorded_at"],
    }


def contamination(conn: Any) -> dict:
    rows = conn.execute(sql.get("audit.sources")).fetchall()
    by_source = {str(row["source"]): row["n"] for row in rows}
    suspicious = {
        source: count
        for source, count in by_source.items()
        if source.lower().startswith(("eval", "test", "gold", "benchmark"))
    }
    return {"by_source": by_source, "suspicious": suspicious, "clean": not suspicious}


__all__ = ["attribution", "belief_at", "contamination", "origin", "supersession"]
