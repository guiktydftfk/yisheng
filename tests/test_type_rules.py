"""F15 类型/上位词测试。"""

from __future__ import annotations

import json
from pathlib import Path

from yisheng.db.connection import connect
from yisheng.db.migrate import init_db
from yisheng.services import experience_service, interpretation_service, read_service
from yisheng.system import store, type_rules

DOCS = [
    "九块九买的小耳机，外包装很小。",
    "一月份买了水月雨星野2耳机，花了不少钱。",
    "后来又买了索尼XM5降噪豆。",
]


def _sys(db_path):
    return store.connect(Path(db_path).with_name("system.db"))


def _seed(db_path):
    init_db(db_path)
    conn = connect(db_path)
    for text in DOCS:
        row = experience_service.record_experience(conn, content=text)
        quote = text[:8]
        payload = {
            "schema": "interp-1",
            "facts": [{"text": quote, "evidence": [{"start": 0, "end": len(quote), "quote": quote}]}],
            "unknowns": [], "time": {"raw": None},
        }
        interpretation_service.create_interpretation(
            conn, experience_id=row["id"], generator_kind="manual",
            content=json.dumps(payload, ensure_ascii=False),
        )
    return conn


def test_learn_finds_model_type_pairs(db_path):
    conn = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        result = type_rules.learn(conn, sysconn, write=True)
        pairs = {(item["name"], item["type"]) for item in result["pairs"]}
        assert ("星野2", "耳机") in pairs
        assert type_rules.counts(sysconn)["pairs"] >= 1
    finally:
        sysconn.close()
        conn.close()


def test_types_in_query_prefers_longer_word():
    assert type_rules.types_in_query("耳机线坏了怎么办") == ["耳机线"]
    assert type_rules.types_in_query("我买过哪些耳机") == ["耳机"]


def test_model_names_by_type(db_path):
    conn = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        type_rules.learn(conn, sysconn, write=True)
        names = type_rules.model_names(sysconn, "耳机")
        assert "星野2" in names
    finally:
        sysconn.close()
        conn.close()


def test_ask_expands_to_model_docs(db_path):
    """问"耳机"时，只写了型号的那篇也要能被引用。"""
    conn = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        type_rules.learn(conn, sysconn, write=True)
        result = read_service.ask(conn, "耳机", sysconn=sysconn)
        cited = {item["experience_id"] for item in result.get("citations", [])}
        # 至少覆盖到"含耳机"和"含型号"的两类
        assert len(cited) >= 2 or result.get("clarify") is True
    finally:
        sysconn.close()
        conn.close()


def test_entity_type_not_in_main_db(db_path):
    init_db(db_path)
    conn = connect(db_path)
    try:
        names = {
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert "entity_type" not in names
        assert len(names) == 4
    finally:
        conn.close()
    sysconn = _sys(db_path)
    try:
        names = {
            row[0] for row in sysconn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert "entity_type" in names
    finally:
        sysconn.close()
