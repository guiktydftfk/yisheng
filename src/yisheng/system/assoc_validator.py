"""关联校验器（P4-C）：所有写入前的确定性检查。

检查四件事：
1. 端点存在（experience / interpretation / fact）；
2. 证据可逐字定位（``content[start:end] == quote``）——与 P3 同一套标准；
3. 证据去重（同一经历里重叠的 span 只算一条）；
4. 冲突：同一对端点已存在**相反方向**的时间关系时，不静默覆盖，返回冲突。
"""

from __future__ import annotations

import json
from typing import Any

from yisheng.system import associations, sql

OPPOSITE = {
    "temporal_before": "temporal_after",
    "temporal_after": "temporal_before",
}


def _experience(conn: Any, experience_id: str) -> Any:
    return conn.execute(sql.get("assoc.experience_by_id"), {"id": experience_id}).fetchone()


def _interpretation(conn: Any, interpretation_id: str) -> Any:
    return conn.execute(sql.get("assoc.interpretation_by_id"), {"id": interpretation_id}).fetchone()


def _fact_exists(conn: Any, interpretation_id: str, item_path: str) -> bool:
    row = _interpretation(conn, interpretation_id)
    if row is None:
        return False
    try:
        payload = json.loads(row["content"])
    except (TypeError, ValueError):
        return False
    facts = payload.get("facts") if isinstance(payload, dict) else None
    if not isinstance(facts, list):
        return False
    if not item_path.startswith("facts[") or not item_path.endswith("]"):
        return False
    try:
        index = int(item_path[6:-1])
    except ValueError:
        return False
    return 0 <= index < len(facts)


def _endpoint_problems(conn: Any, kind: str, ident: str, item_path: str | None) -> list[str]:
    problems: list[str] = []
    if kind == "experience":
        if _experience(conn, ident) is None:
            problems.append(f"经历不存在：{ident}")
    elif kind == "interpretation":
        if _interpretation(conn, ident) is None:
            problems.append(f"解释不存在：{ident}")
    elif kind == "fact":
        if not item_path:
            problems.append("fact 端点缺 item_path")
        elif not _fact_exists(conn, ident, item_path):
            problems.append(f"事实不存在：{ident}/{item_path}")
    else:
        problems.append(f"未知端点类型：{kind}")
    return problems


def _evidence_problems(conn: Any, evidence_refs: list[dict]) -> tuple[list[str], int]:
    problems: list[str] = []
    if not evidence_refs:
        return (["没有证据"], 0)

    seen: dict[str, list[tuple[int, int]]] = {}
    for ref in evidence_refs:
        if not isinstance(ref, dict):
            problems.append("证据项不是对象")
            continue
        experience_id = ref.get("experience_id")
        if not experience_id:
            problems.append("证据缺 experience_id")
            continue
        row = _experience(conn, str(experience_id))
        if row is None:
            problems.append(f"证据指向不存在的经历：{experience_id}")
            continue
        span = ref.get("span")
        quote = ref.get("quote")
        if not (isinstance(span, list) and len(span) == 2 and all(isinstance(x, int) for x in span)):
            problems.append(f"证据 span 非法：{experience_id}")
            continue
        start, end = span
        if not (0 <= start <= end <= len(row["content"])):
            problems.append(f"证据 span 越界：{experience_id}")
            continue
        if isinstance(quote, str) and row["content"][start:end] != quote:
            problems.append(f"证据不能逐字定位：{experience_id}[{start}:{end}]")
            continue
        seen.setdefault(str(experience_id), []).append((start, end))

    # 去重：同一经历里重叠的 span 只算一条独立证据
    independent = 0
    for spans in seen.values():
        spans.sort()
        merged: list[tuple[int, int]] = []
        for start, end in spans:
            if merged and start < merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        independent += len(merged)

    if independent < 1:
        problems.append("没有独立证据")
    return (problems, independent)


def conflicts(sysconn: Any, src_id: str, dst_id: str, relation: str) -> list[dict]:
    """同一对端点已有的相反时间关系（不静默覆盖，交由调用方处理）。"""
    opposite = OPPOSITE.get(relation)
    if opposite is None:
        return []
    rows = sysconn.execute(sql.get("assoc.between_pair"), {"a": src_id, "b": dst_id}).fetchall()
    out = []
    for row in rows:
        existing = row["relation"]
        if existing == relation:
            continue
        if existing == opposite:
            out.append(dict(row))
    return out


def validate(
    conn: Any,
    sysconn: Any,
    *,
    src_kind: str,
    src_id: str,
    dst_kind: str,
    dst_id: str,
    relation: str,
    evidence_refs: list[dict],
    src_item_path: str | None = None,
    dst_item_path: str | None = None,
) -> dict:
    """返回 {'ok': bool, 'problems': [...], 'conflicts': [...], 'independent': int}。"""
    problems: list[str] = []
    if relation not in associations.RELATIONS:
        problems.append(f"非法关系：{relation}")
    problems += _endpoint_problems(conn, src_kind, src_id, src_item_path)
    problems += _endpoint_problems(conn, dst_kind, dst_id, dst_item_path)

    evidence_problems, independent = _evidence_problems(conn, evidence_refs)
    problems += evidence_problems

    found = (
        conflicts(sysconn, src_id, dst_id, relation)
        if src_kind == "experience" and dst_kind == "experience"
        else []
    )

    return {
        "ok": not problems,
        "problems": problems,
        "conflicts": found,
        "independent": independent,
    }
