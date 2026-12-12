"""五项修正的回归测试（2026-12-12）。"""

from __future__ import annotations

import json
from pathlib import Path

from yisheng.db.connection import connect
from yisheng.db.migrate import init_db
from yisheng.services import (
    answer_service,
    association_read,
    audit_service,
    experience_service,
    interpretation_service,
    read_service,
)
from yisheng.system import associations, store

TEXT = "昨晚在书房读完了三体第二部。"


def _sys(db_path):
    return store.connect(Path(db_path).with_name("system.db"))


def _manual(conn, experience_id, content, facts, time=None):
    payload = {"schema": "interp-1", "facts": facts, "unknowns": [], "time": time or {"raw": None}}
    interpretation_service.create_interpretation(
        conn, experience_id=experience_id, generator_kind="manual",
        content=json.dumps(payload, ensure_ascii=False),
    )


def _seed(db_path):
    init_db(db_path)
    conn = connect(db_path)
    second_text = "上个月去了一趟保定参加培训。"
    first = experience_service.record_experience(conn, content=TEXT)["id"]
    second = experience_service.record_experience(conn, content=second_text)["id"]

    quote_a = "三体第二部"
    start_a = TEXT.index(quote_a)
    _manual(conn, first, TEXT, [{
        "text": "读完三体第二部",
        "evidence": [{"start": start_a, "end": start_a + len(quote_a), "quote": quote_a}],
    }])

    quote_b = "去了一趟保定"
    start_b = second_text.index(quote_b)
    _manual(conn, second, "", [{
        "text": "去保定培训",
        "evidence": [{"start": start_b, "end": start_b + len(quote_b), "quote": quote_b}],
    }])
    return conn, first, second


# ---------------------------------------------------------------- 主张支撑

def test_verify_support_keeps_overlapping_claim():
    citations = [{"quote": "昨晚在书房读完了三体第二部", "statement": "读完了三体"}]
    claims = [{"text": "三体第二部读完了", "evidence": [1]}]
    kept, dropped = answer_service.verify_support(claims, citations)
    assert kept and not dropped


def test_verify_support_drops_unrelated_claim():
    citations = [{"quote": "昨晚在书房读完了三体第二部", "statement": "读完了三体"}]
    claims = [{"text": "作者养了一只猫", "evidence": [1]}]
    kept, dropped = answer_service.verify_support(claims, citations)
    assert not kept and dropped
    assert dropped[0]["support_overlap"] == 0


# ---------------------------------------------------------------- 覆盖与来源

def test_ask_reports_memory_coverage(db_path):
    conn, first, _ = _seed(db_path)
    try:
        hit = read_service.ask(conn, "三体")
        assert hit["memory_coverage"] == "full"
        assert hit["answer_source"] == "memory"

        miss = read_service.ask(conn, "量子退相干")
        assert miss["memory_coverage"] == "missing"
        assert miss["answer_source"] == "none"
    finally:
        conn.close()


# ---------------------------------------------------------------- 不确定与表态

def test_uncertain_when_order_asked_without_time_edges(db_path):
    conn, first, second = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        result = association_read.ask(conn, sysconn, "三体和保定培训哪个先")
        assert result["unanswerable"] is False
        assert result["uncertain"] is True
        assert "无法排出先后" in result["answer"]
    finally:
        sysconn.close()
        conn.close()


def test_partial_relation_says_cannot_confirm(db_path):
    conn, first, second = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        result = association_read.ask(conn, sysconn, "三体和保定培训是同一件事吗")
        if result["sufficiency"]["level"] == "partial":
            assert "不能确认" in result["answer"]
    finally:
        sysconn.close()
        conn.close()


# ---------------------------------------------------------------- 审计五问

def test_audit_origin_and_attribution(db_path):
    conn, first, _ = _seed(db_path)
    try:
        row = conn.execute(
            "SELECT id FROM interpretations WHERE experience_id=? ORDER BY recorded_at LIMIT 1", (first,)
        ).fetchone()
        interpretation_id = row["id"]
        origin = audit_service.origin(conn, interpretation_id)
        assert origin["found"] and origin["experience_id"] == first

        attribution = audit_service.attribution(conn, interpretation_id, 0)
        assert attribution["verbatim"] is True
    finally:
        conn.close()


def test_audit_supersession_and_belief_at(db_path):
    conn, first, _ = _seed(db_path)
    try:
        _manual(conn, first, TEXT, [{"text": "第二版", "evidence": [{"start": 0, "end": 2, "quote": "昨晚"}]}])
        history = audit_service.supersession(conn, first)
        assert history["count"] >= 2
        assert sum(1 for v in history["versions"] if v["is_head"]) == 1

        belief = audit_service.belief_at(conn, first, "2099-01-01T00:00:00.000000+00:00")
        assert belief["found"] is True
    finally:
        conn.close()


def test_audit_contamination_clean(db_path):
    conn, _, _ = _seed(db_path)
    try:
        report = audit_service.contamination(conn)
        assert report["clean"] is True
        assert "survey" not in report["by_source"]
    finally:
        conn.close()
