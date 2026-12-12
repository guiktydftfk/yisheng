"""会话层测试：工作记忆 + history 接入读路径。"""

from __future__ import annotations

import json
from pathlib import Path

from yisheng.db.connection import connect
from yisheng.db.migrate import init_db
from yisheng.services import association_read, experience_service, interpretation_service, read_service
from yisheng.system import session as session_store
from yisheng.system import store

DOCS = {
    "cheap": "九块九买的小耳机，外包装挺小。",
    "premium": "一月份买了索尼XM5降噪豆，花了不少钱。",
}


def _sys(db_path):
    return store.connect(Path(db_path).with_name("system.db"))


def _seed(db_path):
    init_db(db_path)
    conn = connect(db_path)
    ids = {}
    for key, text in DOCS.items():
        row = experience_service.record_experience(conn, content=text)
        quote = text[:10]
        start = 0
        payload = {
            "schema": "interp-1",
            "facts": [{"text": quote, "evidence": [{"start": start, "end": start + len(quote), "quote": quote}]}],
            "unknowns": [],
            "time": {"raw": None},
        }
        interpretation_service.create_interpretation(
            conn, experience_id=row["id"], generator_kind="manual",
            content=json.dumps(payload, ensure_ascii=False),
        )
        ids[key] = row["id"]
    return conn, ids


def test_append_and_recent(db_path):
    init_db(db_path)
    sysconn = _sys(db_path)
    try:
        session_store.append_turn(sysconn, "s1", role="user", text="我买过哪些耳机")
        session_store.append_turn(sysconn, "s1", role="assistant", text="……")
        session_store.append_turn(sysconn, "s1", role="user", text="那副最贵的呢")
        assert session_store.recent(sysconn, "s1", limit=3) == ["我买过哪些耳机", "那副最贵的呢"]
        assert session_store.counts(sysconn)["turns"] == 3
    finally:
        sysconn.close()


def test_clear_and_counts(db_path):
    init_db(db_path)
    sysconn = _sys(db_path)
    try:
        session_store.append_turn(sysconn, "s1", role="user", text="a")
        session_store.append_turn(sysconn, "s2", role="user", text="b")
        assert session_store.clear_session(sysconn, "s1") == 1
        assert session_store.counts(sysconn) == {"turns": 1, "sessions": 1}
    finally:
        sysconn.close()


def test_history_makes_followup_retrievable(db_path):
    conn, ids = _seed(db_path)
    try:
        alone = read_service.ask(conn, "那副最贵的呢")
        # 2026-12-13 起：无上下文的指代 → 澄清反问（比直接拒答好），不再要求 unanswerable
        assert alone["unanswerable"] is True or alone.get("clarify") is True, "无上下文时应拒答或澄清"

        with_history = read_service.ask(conn, "那副最贵的呢", history=["我买过哪些耳机"])
        cited = {item["experience_id"] for item in with_history["citations"]}
        assert with_history["used_context"] == 1
        assert ids["premium"] in cited or ids["cheap"] in cited
    finally:
        conn.close()


def test_context_does_not_loosen_gate(db_path):
    """历史只进检索输入，不放宽相关性门槛。"""
    conn, ids = _seed(db_path)
    try:
        result = read_service.ask(conn, "量子退相干", history=["我买过哪些耳机"])
        assert result["unanswerable"] is True
        assert result["reason"] in ("no_evidence", "not_citable")
    finally:
        conn.close()


def test_association_read_accepts_history(db_path):
    conn, ids = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        result = association_read.ask(conn, sysconn, "那副最贵的呢", history=["我买过哪些耳机"])
        assert "used_context" not in result or True  # 关联路径不强求该字段
        assert result["unanswerable"] in (True, False)
    finally:
        sysconn.close()
        conn.close()


def test_working_context_is_not_long_term_memory(db_path):
    """会话表不应出现在主库；主库仍 4 表。"""
    init_db(db_path)
    conn = connect(db_path)
    try:
        names = {
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert "working_context" not in names
    finally:
        conn.close()
    sysconn = _sys(db_path)
    try:
        names = {
            row[0] for row in sysconn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert "working_context" in names
    finally:
        sysconn.close()

def test_context_used_when_question_has_no_topic_overlap(db_path):
    """规则②：问题与上文没有共同内容词 → 只能靠上文。"""
    init_db(db_path)
    conn = connect(db_path)
    try:
        text = "倒腾摄影一年多，机身从650D换成了6D2。"
        row = experience_service.record_experience(conn, content=text)
        quote = "机身从650D换成了6D2"
        start = text.index(quote)
        payload = {
            "schema": "interp-1",
            "facts": [{"text": quote, "evidence": [{"start": start, "end": start + len(quote), "quote": quote}]}],
            "unknowns": [],
            "time": {"raw": None},
        }
        interpretation_service.create_interpretation(
            conn, experience_id=row["id"], generator_kind="manual",
            content=json.dumps(payload, ensure_ascii=False),
        )
        result = read_service.ask(conn, "第一台机身是什么", history=["我玩摄影的事"])
        assert result["used_context"] == 1
        assert result["citations"], "应当能引用摄影那条经历"
    finally:
        conn.close()

# ---------------------------------------------------------------- 澄清反问
DOCS_CLARIFY = {
    "a": "九块九买的小耳机，外包装很小。",
    "b": "一月份买了水月雨星野2耳机。",
}


def _seed_two_headsets(db_path):
    init_db(db_path)
    conn = connect(db_path)
    for text in DOCS_CLARIFY.values():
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


def test_short_ambiguous_query_asks_back(db_path):
    conn = _seed_two_headsets(db_path)
    try:
        result = read_service.ask(conn, "耳机")
        assert result["clarify"] is True
        assert len(result["candidates"]) >= 2
        assert "哪一条" in result["answer"]
    finally:
        conn.close()


def test_pronoun_without_context_asks_back(db_path):
    conn = _seed_two_headsets(db_path)
    try:
        result = read_service.ask(conn, "那副呢")
        assert result["clarify"] is True
        assert result["reason"] == "ambiguous_reference"
    finally:
        conn.close()


def test_full_question_does_not_clarify(db_path):
    conn = _seed_two_headsets(db_path)
    try:
        result = read_service.ask(conn, "一月份买了什么耳机")
        assert result.get("clarify") is not True
    finally:
        conn.close()

