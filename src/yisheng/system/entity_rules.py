"""实体提及与同实体候选（P4-C 第二批）。

两条来源：
1. **解释里的 entities**（LLM/manual 产出，带逐字证据）——首选；
2. **词法回退**：模型没给实体时，从原文抓"字母+数字"与"汉字+数字"的型号（XM5、650D、星野2）。

产出：
* `same_entity_candidate` 关联（**永远只是 candidate**，永不 confirmed）；
* `objects_in_query()`：问题里提到哪些已知实体、各对应哪些经历——
  这是"问题在比较哪两个对象"的确定性答案。
"""

from __future__ import annotations

import json
import re

from yisheng import config
from yisheng.system import doc_meta
from typing import Any

from yisheng.system import associations, sql

LEXICAL = re.compile(r"[A-Za-z]{1,8}\d+[A-Za-z]?")
# 汉字+数字的型号（"星野2"）：取数字前最后 2–3 个汉字，避免把整句抓进来
CJK_MODEL = re.compile(r"([\u4e00-\u9fff]{1,6})(\d+)")

# 太泛的词不做实体（否则会把"一月""两天后"当成实体）
STOP_NAMES = {"一月", "二月", "三月", "四月", "五月", "六月", "七月", "八月", "九月",
              "十月", "十一月", "十二月", "上个月", "这个月", "今天", "昨天", "明天"}

MAX_DOC_FRACTION = 0.5  # 出现在超过一半文档里的名字不当实体


def _normalize(name: str) -> str:
    return re.sub(r"\s+", "", name).casefold()


def mentions(conn: Any) -> list[dict]:
    """从当前解释里取实体提及（带逐字证据）。"""
    rows = conn.execute(sql.get("audit.interpretation_entities")).fetchall()
    out: list[dict] = []
    for row in rows:
        try:
            payload = json.loads(row["content"])
        except (TypeError, ValueError):
            continue
        for entity in payload.get("entities") or []:
            name = str(entity.get("name") or "").strip()
            if len(name) < 2 or name in STOP_NAMES:
                continue
            for evidence in entity.get("evidence") or []:
                start, end = evidence.get("start"), evidence.get("end")
                quote = evidence.get("quote")
                if not (isinstance(start, int) and isinstance(end, int) and isinstance(quote, str)):
                    continue
                out.append(
                    {
                        "experience_id": row["experience_id"],
                        "interpretation_id": row["id"],
                        "name": name,
                        "type": str(entity.get("type") or "other"),
                        "span": [start, end],
                        "quote": quote,
                        "source": "entity",
                    }
                )
    return out


def lexical_candidates(content: str) -> list[tuple[str, int, int]]:
    """从一段正文里抓"型号样式"的词（XM5 / 650D / 星野2）。"""
    found: list[tuple[str, int, int]] = []
    for match in LEXICAL.finditer(content):
        found.append((match.group(0), match.start(), match.end()))
    for match in CJK_MODEL.finditer(content):
        prefix = match.group(1)
        name = prefix[-2:] + match.group(2) if len(prefix) >= 2 else prefix + match.group(2)
        found.append((name, match.end() - len(name), match.end()))
    return found


def lexical_mentions(conn: Any) -> list[dict]:
    """解释里没有实体时的词法回退：抓型号样式的词。"""
    rows = conn.execute(sql.get("assoc.time_records")).fetchall()
    out: list[dict] = []
    for row in rows:
        content = row["content"]
        found: list[tuple[str, int, int]] = []
        for match in LEXICAL.finditer(content):
            found.append((match.group(0), match.start(), match.end()))
        for match in CJK_MODEL.finditer(content):
            prefix = match.group(1)
            name = prefix[-2:] + match.group(2) if len(prefix) >= 2 else prefix + match.group(2)
            start = match.end() - len(name)
            found.append((name, start, match.end()))
        for name, start, end in found:
            if len(name) < 2 or name in STOP_NAMES:
                continue
            out.append(
                {
                    "experience_id": row["id"],
                    "interpretation_id": None,
                    "name": name,
                    "type": "object",
                    "span": [start, end],
                    "quote": name,
                    "source": "lexical",
                }
            )
    return out


def all_mentions(conn: Any) -> list[dict]:
    """解释里的实体优先；词法回退默认关闭（噪声大，见 config 注释）。"""
    found = mentions(conn)
    if not config.ENTITY_LEXICAL_FALLBACK:
        return found
    have = {item["experience_id"] for item in found}
    found.extend(item for item in lexical_mentions(conn) if item["experience_id"] not in have)
    return found


def same_entity_pairs(conn: Any, sysconn: Any, *, write: bool = False) -> dict:
    """同名提及跨经历 → same_entity_candidate（永远只是候选）。"""
    items = all_mentions(conn)
    total_docs = conn.execute(sql.get("bm25.corpus")).fetchone()["n"] or 1

    by_name: dict[str, list[dict]] = {}
    for item in items:
        by_name.setdefault(_normalize(item["name"]), []).append(item)

    pairs = []
    for key, group in by_name.items():
        experiences = {item["experience_id"] for item in group}
        if len(experiences) < 2:
            continue
        # 只在语料足够大时才按"过半"过滤；小语料里 2 篇同名是正常信号
        if total_docs >= 10 and len(experiences) > total_docs * MAX_DOC_FRACTION:
            continue
        # 取每个经历的第一条提及做证据
        picked: dict[str, dict] = {}
        for item in group:
            picked.setdefault(item["experience_id"], item)
        ids = list(picked)[:2]
        evidence = [
            {
                "experience_id": ids[0],
                "span": picked[ids[0]]["span"],
                "quote": picked[ids[0]]["quote"],
            },
            {
                "experience_id": ids[1],
                "span": picked[ids[1]]["span"],
                "quote": picked[ids[1]]["quote"],
            },
        ]
        pair = {
            "src_id": ids[0],
            "dst_id": ids[1],
            "name": group[0]["name"],
            "evidence": evidence,
        }
        pairs.append(pair)
        if write:
            associations.create(
                sysconn,
                src_kind="experience", src_id=ids[0],
                dst_kind="experience", dst_id=ids[1],
                relation="same_entity_candidate",
                relation_detail="name_match",
                evidence_refs=evidence,
                generator_kind="rule",
                generator_version="entity-v1",
                status="candidate",
                derived_from=["rule:entity-v1"],
            )
    return {"mentioned": len(items), "names": len(by_name), "pairs": pairs}


def objects_in_query(conn: Any, query: str, sysconn: Any = None) -> list[dict]:
    """问题里提到的已知实体/标题，以及各自对应的经历（长名优先）。"""
    known: dict[str, dict] = {}
    for item in all_mentions(conn):
        key = _normalize(item["name"])
        entry = known.setdefault(key, {"name": item["name"], "experiences": set()})
        entry["experiences"].add(item["experience_id"])

    hits = []
    for key, entry in known.items():
        if len(key) < 2 or key not in _normalize(query):
            continue
        hits.append({"name": entry["name"], "experiences": sorted(entry["experiences"])})
    hits.sort(key=lambda item: len(item["name"]), reverse=True)
    # 去掉被更长命中包含的短名（"星野2" 命中时不再单独算 "星野"）
    filtered: list[dict] = []
    for hit in hits:
        if any(hit["name"] in other["name"] and hit["name"] != other["name"] for other in hits):
            continue
        filtered.append(hit)

    # 标题/别名：不在正文里，不能当实体提及，但可以用来识别"问题在说哪篇"
    if sysconn is not None:
        try:
            for item in doc_meta.find_in_query(sysconn, query):
                if any(item["experience_id"] in hit["experiences"] for hit in filtered):
                    continue
                filtered.append(
                    {"name": item["matched"], "experiences": [item["experience_id"]], "kind": "title"}
                )
        except Exception:  # noqa: BLE001
            pass
    return filtered


__all__ = ["all_mentions", "lexical_mentions", "mentions", "objects_in_query", "same_entity_pairs"]
