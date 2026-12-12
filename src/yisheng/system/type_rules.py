"""类型/上位词（F15）：从语料里学"型号属于哪一类"。

思路（确定性，不用模型）：
1. 种子泛称：耳机、笔记本、相机、镜头、手机、键盘、显示器…
2. 某篇正文里出现泛称 → 把该篇里"型号样式"的词（星野2、XM5、XPS13）记成这个类型；
3. 查询里出现泛称 → 召回"含该泛称的篇" + "含该类型型号的篇"。

存在侧库 `entity_type`，可整表重建。
"""

from __future__ import annotations

from typing import Any

from yisheng.system import sql, store

SEED_TYPES = (
    "耳机", "耳机线", "笔记本", "游戏本", "相机", "机身", "镜头", "手机",
    "平板", "键盘", "显示器", "显卡", "鼠标", "音箱",
)


def learn(conn: Any, sysconn: Any, *, write: bool = False) -> dict:
    """扫全库，建立 型号 → 类型 的映射。"""
    from yisheng.system import entity_rules

    rows = conn.execute(sql.get("exp.all_contents")).fetchall()
    learned: dict[tuple[str, str], str] = {}
    for row in rows:
        content = str(row["content"])
        present = [word for word in SEED_TYPES if word in content]
        if not present:
            continue
        for name, _start, _end in entity_rules.lexical_candidates(content):
            for type_word in present:
                if name == type_word:
                    continue
                learned.setdefault((name, type_word), row["id"])

    # 只留"型号样式"：必须含数字、长度 2–12、不是年份、不过度常见
    doc_counts: dict[str, int] = {}
    for name, _type in learned:
        doc_counts[name] = doc_counts.get(name, 0) + 1
    limit = 3  # 27 篇语料里，出现在 >3 篇的"型号"多半是普通词
    cleaned = {
        key: value
        for key, value in learned.items()
        if any(ch.isdigit() for ch in key[0])
        and (
            any(ch.isupper() for ch in key[0])
            or any("\u4e00" <= ch <= "\u9fff" for ch in key[0])
        )
        and 2 <= len(key[0]) <= 12
        and not key[0].isdigit()
        and key[0] not in SEED_TYPES
        and doc_counts.get(key[0], 0) <= limit
    }

    if write:
        for (name, type_word), experience_id in cleaned.items():
            sysconn.execute(
                sql.get("type.upsert"),
                {
                    "name": name,
                    "type": type_word,
                    "evidence_experience_id": experience_id,
                    "source": "cooccurrence",
                    "updated_at": store.utc_now(),
                },
            )
    return {
        "pairs": [{"name": name, "type": type_word} for name, type_word in cleaned],
        "count": len(cleaned),
        "raw_count": len(learned),
    }


def types_in_query(query: str) -> list[str]:
    """问题里出现的类型词（长词优先，避免"耳机线"被"耳机"截断）。"""
    hits = [word for word in SEED_TYPES if word in query]
    hits.sort(key=len, reverse=True)
    filtered: list[str] = []
    for word in hits:
        if any(word in other and word != other for other in filtered):
            continue
        filtered.append(word)
    return filtered


def model_names(sysconn: Any, type_word: str) -> list[str]:
    rows = sysconn.execute(sql.get("type.by_type"), {"type": type_word}).fetchall()
    return [row["name"] for row in rows]


def experiences_for_type(sysconn: Any, type_word: str) -> list[str]:
    """属于该类型的经历：含型号的篇 + 含类型词的篇（后者由调用方补）。"""
    rows = sysconn.execute(sql.get("type.experiences"), {"type": type_word}).fetchall()
    return [row["evidence_experience_id"] for row in rows]


def counts(sysconn: Any) -> dict[str, int]:
    row = sysconn.execute(sql.get("type.counts")).fetchone()
    return {"pairs": int(row["n"] or 0), "types": int(row["t"] or 0)}


__all__ = ["SEED_TYPES", "counts", "experiences_for_type", "learn", "model_names", "types_in_query"]
