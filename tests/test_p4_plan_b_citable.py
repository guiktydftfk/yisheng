"""P4 方案 B：rule 解释不可引用、默认生成器改为 llm。"""

from __future__ import annotations

import json
from pathlib import Path

from yisheng import config
from yisheng.db.connection import connect
from yisheng.db.migrate import init_db
from yisheng.services import experience_service, interpretation_service, read_service, status_service
from yisheng.system import store


def _sys(db_path):
    return store.connect(Path(db_path).with_name("system.db"))


def test_default_generator_is_llm():
    """默认不再偷偷降级成 rule。"""
    assert config.WORKER_GENERATOR_KIND == "llm"


def test_rule_is_not_citable():
    assert "rule" not in config.CITABLE_GENERATOR_KINDS
    assert "llm" in config.CITABLE_GENERATOR_KINDS
    assert "manual" in config.CITABLE_GENERATOR_KINDS


def test_status_marks_rule_as_not_citable(db_path):
    init_db(db_path)
    conn = connect(db_path)
    sysconn = _sys(db_path)
    try:
        row = experience_service.record_experience(conn, content="今天在整理书架。")
        interpretation_service.create_interpretation(
            conn, experience_id=row["id"], generator_kind="rule"
        )
        status = status_service.experience_status(conn, sysconn, row["id"])
        assert status["interpretation"]["generator_kind"] == "rule"
        assert status["interpretation"]["citable"] is False
        assert status["interpretation"]["citable_reason"]
    finally:
        sysconn.close()
        conn.close()


def test_status_marks_manual_as_citable(db_path):
    init_db(db_path)
    conn = connect(db_path)
    sysconn = _sys(db_path)
    try:
        row = experience_service.record_experience(conn, content="今天在整理书架。")
        text = "今天在整理书架。"
        payload = {
            "schema": "interp-1",
            "facts": [{"text": "整理书架", "evidence": [{"start": 4, "end": 8, "quote": "整理书架"}]}],
            "unknowns": [],
        }
        interpretation_service.create_interpretation(
            conn,
            experience_id=row["id"],
            generator_kind="manual",
            content=json.dumps(payload, ensure_ascii=False),
        )
        status = status_service.experience_status(conn, sysconn, row["id"])
        assert status["interpretation"]["citable"] is True
        assert status["interpretation"]["citable_reason"] is None
    finally:
        sysconn.close()
        conn.close()


def test_ask_reports_not_citable_instead_of_no_evidence(db_path):
    """有解释但不可引用时，理由必须说清楚，不能笼统说"没有证据"。"""
    init_db(db_path)
    conn = connect(db_path)
    try:
        row = experience_service.record_experience(conn, content="今天在整理书架。")
        interpretation_service.create_interpretation(
            conn, experience_id=row["id"], generator_kind="rule"
        )
        result = read_service.ask(conn, "书架", mode="template")
        assert result["unanswerable"] is True
        assert result["reason"] == "not_citable"
    finally:
        conn.close()
