"""B0-lite 读路径：确定性检索 → 证据组织 → 模板回答 → 来源自检。

骨架阶段**不接 LLM**：回答用模板拼接，每一句都来自原文引文。
目的不是"说得像人"，而是先证明**每个字都有出处**（架构审查意见 1 的四段里，只做①、②、④，
第③段"LLM 生成"留到完整读路径）。

任何引文在返回前都会**重新校验** ``content[start:end] == quote``；校验不过的直接丢弃。
一条都组织不出来 → 返回 ``unanswerable``，绝不输出无出处的句子。
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from .. import config
from ..system import sql as store_sql
from . import interpretation_service

_CJK = re.compile(r"[\u4e00-\u9fff]+")
_WORD = re.compile(r"[A-Za-z0-9]{2,}")


def _tokens(query: str) -> list[str]:
    """把问题切成检索词：英文/数字词 + 中文二字组 + 整段中文。"""
    words = set(_WORD.findall(query))
    for run in _CJK.findall(query):
        if len(run) <= 4:
            words.add(run)
        for i in range(len(run) - 1):
            words.add(run[i : i + 2])
    return sorted(words)


def _search(conn: sqlite3.Connection, tokens: list[str], *, scan_limit: int = 200) -> list[dict[str, Any]]:
    """粗检索：任意词命中即召回，再按命中词数排序。

    SQL 保持固定 6 个槽位（不在 Python 里拼语句）；不足时填哨兵值。
    """
    if not tokens:
        return []
    params = {f"t{index}": f"%{token}%" for index, token in enumerate(tokens[:6])}
    for index in range(len(tokens), 6):
        params[f"t{index}"] = "\u0000"
    params["limit"] = scan_limit

    rows = conn.execute(store_sql.get("read.search"), params).fetchall()

    scored = []
    for row in rows:
        hits = sum(1 for token in tokens if token in row["content"])
        scored.append((hits, row))
    scored.sort(key=lambda item: (item[0], item[1]["sequence"]), reverse=True)
    return [dict(row) for _, row in scored]


def _fact_citations(
    experience: dict[str, Any],
    interpretation: dict[str, Any],
    tokens: list[str],
) -> list[dict[str, Any]]:
    """从当前解释里取事实，逐条校验引文，产出 citation。"""
    try:
        payload = json.loads(interpretation["content"])
    except (TypeError, json.JSONDecodeError):
        return []
    facts = payload.get("facts") if isinstance(payload, dict) else None
    if not isinstance(facts, list):
        return []

    content = experience["content"]
    citations: list[dict[str, Any]] = []
    for index, fact in enumerate(facts):
        if not isinstance(fact, dict):
            continue
        text = str(fact.get("text") or "")
        for evidence in fact.get("evidence") or []:
            if not isinstance(evidence, dict):
                continue
            start, end = evidence.get("start"), evidence.get("end")
            quote = evidence.get("quote")
            if not isinstance(start, int) or not isinstance(end, int) or not isinstance(quote, str):
                continue
            # 自检：区间必须真的指向这段引文
            if content[start:end] != quote:
                continue
            if tokens and not any(token in quote or token in text for token in tokens):
                continue
            citations.append(
                {
                    "experience_id": experience["id"],
                    "interpretation_id": interpretation["id"],
                    "item_path": f"facts[{index}]",
                    "span": [start, end],
                    "quote": quote,
                    "statement": text,
                    "recorded_at": experience["recorded_at"],
                }
            )
            break
    return citations


def _summary_citation(experience: dict[str, Any], interpretation: dict[str, Any]) -> list[dict[str, Any]]:
    """``rule`` 生成器的兜底：它没有 facts，但有逐字 summary。

    只有 ``payload`` 里**完全不存在** facts 字段时才用（避免 facts 不相关时误引摘要）。
    summary 必须在原文里逐字找到，否则放弃。
    """
    try:
        payload = json.loads(interpretation["content"])
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(payload, dict) or "facts" in payload:
        return []

    summary = payload.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        return []
    content = experience["content"]
    pos = content.find(summary)
    if pos < 0:
        return []
    return [
        {
            "experience_id": experience["id"],
            "interpretation_id": interpretation["id"],
            "item_path": "summary",
            "span": [pos, pos + len(summary)],
            "quote": summary,
            "statement": summary,
            "recorded_at": experience["recorded_at"],
        }
    ]


def _render(citations: list[dict[str, Any]]) -> str:
    seen: set[str] = set()
    pieces: list[str] = []
    for item in citations:
        if item["quote"] in seen:
            continue
        seen.add(item["quote"])
        date = str(item["recorded_at"])[:10]
        pieces.append(f"{date}：「{item['quote']}」")
    return "；".join(pieces)


def ask(conn: sqlite3.Connection, query: str, *, limit: int | None = None) -> dict[str, Any]:
    q = (query or "").strip()
    if not q:
        raise ValueError("查询不能为空")
    if len(q) > config.ASK_MAX_QUERY_CHARS:
        raise ValueError(f"查询过长（>{config.ASK_MAX_QUERY_CHARS} 字符）")

    take = limit if limit is not None else config.ASK_DEFAULT_LIMIT
    take = max(1, min(take, config.ASK_MAX_LIMIT))

    tokens = _tokens(q)
    experiences = _search(conn, tokens)[: max(take * 4, 10)]

    citations: list[dict[str, Any]] = []
    for experience in experiences:
        # "Head 不是唯一事实来源"（审查意见 10）：跨版本取事实，
        # 这样分段再提取出来的片段解释也能被引用。
        versions = conn.execute(
            store_sql.get("read.interpretations"),
            {"experience_id": experience["id"], "limit": config.ASK_MAX_VERSIONS},
        ).fetchall()
        if not versions:
            continue
        found: list[dict[str, Any]] = []
        for row in versions:
            found.extend(_fact_citations(experience, dict(row), tokens))
        if not found:
            found = _summary_citation(experience, dict(versions[-1]))
        citations.extend(found)

    # 去重（同区间同引文只出现一次），并按时间倒序
    unique: dict[str, dict[str, Any]] = {}
    for item in citations:
        start, end = item["span"]
        unique.setdefault(f"{start}:{end}:{item['quote']}", item)
    ordered = sorted(unique.values(), key=lambda item: str(item["recorded_at"]), reverse=True)[:take]

    if not ordered:
        return {
            "mode": "template",
            "answer": "没有找到与这个问题相关的记录。",
            "citations": [],
            "unanswerable": True,
            "reason": "no_evidence",
            "tokens": tokens,
            "scanned": len(experiences),
        }

    return {
        "mode": "template",
        "answer": _render(ordered),
        "citations": ordered,
        "unanswerable": False,
        "reason": None,
        "tokens": tokens,
        "scanned": len(experiences),
    }


__all__ = ["ask"]
