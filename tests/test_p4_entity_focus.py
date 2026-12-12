"""P4-C 第二批：实体候选与"问题在比较哪两个对象"。"""

from __future__ import annotations

import json
from pathlib import Path

from yisheng.db.connection import connect
from yisheng.db.migrate import init_db
from yisheng.services import association_read, experience_service, interpretation_service
from yisheng.system import entity_rules, store

FIRST = "一月买了星野2耳机，颜值很高。"
SECOND = "一月份也入手了索尼XM5降噪豆。"
THIRD = "上周末去4S店看了高尔夫GTI。"


def _sys(db_path):
    return store.connect(Path(db_path).with_name("system.db"))


def _manual_with_entities(conn, text, entities):
    row = experience_service.record_experience(conn, content=text)
    quote = text[:20]
    payload = {
        "schema": "interp-1",
        "facts": [{"text": quote, "evidence": [{"start": 0, "end": len(quote), "quote": quote}]}],
        "entities": entities,
        "unknowns": [],
        "time": {"raw": None},
    }
    interpretation_service.create_interpretation(
        conn, experience_id=row["id"], generator_kind="manual",
        content=json.dumps(payload, ensure_ascii=False),
    )
    return row["id"]


def _seed(db_path):
    init_db(db_path)
    conn = connect(db_path)
    a = _manual_with_entities(conn, FIRST, [
        {"name": "星野2", "type": "object", "evidence": [{"start": 5, "end": 8, "quote": "星野2"}]},
    ])
    b = _manual_with_entities(conn, SECOND, [
        {"name": "XM5", "type": "object", "evidence": [{"start": 9, "end": 12, "quote": "XM5"}]},
    ])
    c = _manual_with_entities(conn, THIRD, [
        {"name": "高尔夫GTI", "type": "object", "evidence": [{"start": 8, "end": 14, "quote": "高尔夫GTI"}]},
    ])
    return conn, a, b, c


def test_lexical_fallback_extracts_model_names(db_path):
    conn, *_ = _seed(db_path)
    try:
        names = {item["name"] for item in entity_rules.lexical_mentions(conn)}
        assert "星野2" in names
        assert "XM5" in names
    finally:
        conn.close()


def test_same_entity_pairs_are_candidates_only(db_path):
    conn, a, b, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        # 手工造一个同名提及（两篇都提到"索尼"）
        entities = [{"name": "索尼", "type": "org",
                     "evidence": [{"start": 0, "end": 2, "quote": "一月"}]}]
        for experience_id in (a, b):
            row = conn.execute(
                "SELECT id, content FROM interpretations WHERE experience_id=?", (experience_id,)
            ).fetchone()
            payload = json.loads(row["content"])
            payload["entities"] = entities
            conn.execute(
                "UPDATE interpretations SET content=? WHERE id=?",
                (json.dumps(payload, ensure_ascii=False), row["id"]),
            )
        conn.commit()
        result = entity_rules.same_entity_pairs(conn, sysconn, write=True)
        assert result["pairs"], "同名应产生候选"
        row = sysconn.execute("SELECT relation, status FROM associations").fetchone()
        assert row["relation"] == "same_entity_candidate"
        assert row["status"] == "candidate"
    finally:
        sysconn.close()
        conn.close()


def test_objects_in_query_finds_both(db_path):
    conn, a, b, _ = _seed(db_path)
    try:
        objects = entity_rules.objects_in_query(conn, "星野2 和 XM5 哪个先买")
        names = {obj["name"] for obj in objects}
        assert {"星野2", "XM5"} <= names
    finally:
        conn.close()


def test_order_question_between_two_objects_without_time_is_uncertain(db_path):
    conn, a, b, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        result = association_read.ask(conn, sysconn, "星野2 和 XM5 哪个先买")
        assert result["uncertain"] is True
    finally:
        sysconn.close()
        conn.close()


def test_sameness_question_says_cannot_confirm(db_path):
    conn, a, b, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        result = association_read.ask(conn, sysconn, "星野2 和 XM5 是同一个吗")
        assert result["uncertain"] is True
        assert "不能确认" in result["answer"]
    finally:
        sysconn.close()
        conn.close()
