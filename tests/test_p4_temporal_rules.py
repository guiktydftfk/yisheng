"""P4-C：时间规则与关联校验器。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from yisheng.db.connection import connect
from yisheng.db.migrate import init_db
from yisheng.services import experience_service
from yisheng.system import assoc_validator, associations, store, temporal_rules


# ------------------------------------------------------------------ 时间规则

def test_interval_day_month_year():
    day = {"precision": "day", "resolved": "2026-01-05"}
    assert temporal_rules.interval_of(day) == (dt.date(2026, 1, 5), dt.date(2026, 1, 5))

    month = {"precision": "month", "resolved": "2026-02-10"}
    assert temporal_rules.interval_of(month) == (dt.date(2026, 2, 1), dt.date(2026, 2, 28))

    year = {"precision": "year", "resolved": "2025-07-01"}
    assert temporal_rules.interval_of(year) == (dt.date(2025, 1, 1), dt.date(2025, 12, 31))


def test_interval_rejects_unknown_or_missing():
    assert temporal_rules.interval_of({"precision": "unknown", "resolved": "2026-01-05"}) is None
    assert temporal_rules.interval_of({"precision": "day"}) is None
    assert temporal_rules.interval_of(None) is None
    assert temporal_rules.interval_of({}) is None


def test_relation_before_after_overlap():
    a = (dt.date(2026, 1, 1), dt.date(2026, 1, 2))
    b = (dt.date(2026, 3, 1), dt.date(2026, 3, 2))
    assert temporal_rules.relation_of(a, b)[0] == "temporal_before"
    assert temporal_rules.relation_of(b, a)[0] == "temporal_after"

    january = (dt.date(2026, 1, 1), dt.date(2026, 1, 31))
    crossing = (dt.date(2026, 1, 15), dt.date(2026, 2, 15))
    assert temporal_rules.relation_of(january, crossing) == ("temporal_overlap", "partial")
    assert temporal_rules.relation_of(january, january)[1] == "same_interval"


def test_same_month_two_events_are_overlap_not_before():
    """同一个月里发生的两件事，不能排出先后。"""
    a = (dt.date(2026, 1, 1), dt.date(2026, 1, 31))
    b = (dt.date(2026, 1, 1), dt.date(2026, 1, 31))
    relation, detail = temporal_rules.relation_of(a, b)
    assert relation == "temporal_overlap"
    assert detail in ("same_interval", "partial")


def test_time_evidence_must_be_verbatim():
    content = "昨天晚上和朋友聊到鲸歌。"
    evidence = temporal_rules.time_evidence(content, {"raw": "昨天晚上"})
    assert evidence == {"span": [0, 4], "quote": "昨天晚上"}

    assert temporal_rules.time_evidence("今天没提时间", {"raw": "昨晚"}) is None


# ------------------------------------------------------------------ 校验器

def _seed(db_path):
    init_db(db_path)
    conn = connect(db_path)
    first = experience_service.record_experience(conn, content="一月买了耳机，花了不少钱。")
    second = experience_service.record_experience(conn, content="三月换了笔记本。")
    return conn, first["id"], second["id"]


def _evidence(content, quote):
    start = content.index(quote)
    return {"experience_id": None, "span": [start, start + len(quote)], "quote": quote}


def test_validator_accepts_good_evidence(db_path):
    conn, a, b = _seed(db_path)
    sysconn = store.connect(Path(db_path).with_name("system.db"))
    try:
        ev = _evidence("一月买了耳机，花了不少钱。", "一月买了耳机")
        ev["experience_id"] = a
        result = assoc_validator.validate(
            conn, sysconn,
            src_kind="experience", src_id=a, dst_kind="experience", dst_id=b,
            relation="temporal_before", evidence_refs=[ev],
        )
        assert result["ok"], result["problems"]
    finally:
        sysconn.close()
        conn.close()


def test_validator_rejects_wrong_quote(db_path):
    conn, a, b = _seed(db_path)
    sysconn = store.connect(Path(db_path).with_name("system.db"))
    try:
        ev = {"experience_id": a, "span": [0, 4], "quote": "不存在的开头"}
        result = assoc_validator.validate(
            conn, sysconn,
            src_kind="experience", src_id=a, dst_kind="experience", dst_id=b,
            relation="temporal_before", evidence_refs=[ev],
        )
        assert not result["ok"]
        assert any("逐字" in problem for problem in result["problems"])
    finally:
        sysconn.close()
        conn.close()


def test_validator_dedupes_overlapping_spans(db_path):
    conn, a, b = _seed(db_path)
    sysconn = store.connect(Path(db_path).with_name("system.db"))
    try:
        content = "一月买了耳机，花了不少钱。"
        ev1 = {"experience_id": a, "span": [0, 6], "quote": content[0:6]}
        ev2 = {"experience_id": a, "span": [2, 8], "quote": content[2:8]}
        result = assoc_validator.validate(
            conn, sysconn,
            src_kind="experience", src_id=a, dst_kind="experience", dst_id=b,
            relation="temporal_before", evidence_refs=[ev1, ev2],
        )
        assert result["ok"], result["problems"]
        assert result["independent"] == 1
    finally:
        sysconn.close()
        conn.close()


def test_validator_detects_opposite_relation(db_path):
    conn, a, b = _seed(db_path)
    sysconn = store.connect(Path(db_path).with_name("system.db"))
    try:
        content = "一月买了耳机，花了不少钱。"
        ev = {"experience_id": a, "span": [0, 6], "quote": content[0:6]}
        associations.create(
            sysconn, src_kind="experience", src_id=a, dst_kind="experience", dst_id=b,
            relation="temporal_before", evidence_refs=[ev], generator_kind="rule",
            status="confirmed", confirmed_by="rule:temporal-v1",
        )
        result = assoc_validator.validate(
            conn, sysconn,
            src_kind="experience", src_id=a, dst_kind="experience", dst_id=b,
            relation="temporal_after", evidence_refs=[ev],
        )
        assert result["conflicts"], "相反关系必须被检出"
    finally:
        sysconn.close()
        conn.close()


def test_generate_dry_run_counts_without_writing(db_path):
    conn, a, b = _seed(db_path)
    # 给两条经历各写一条带 time 的手工解释
    for experience_id, raw, resolved in ((a, "一月", "2026-01-15"), (b, "三月", "2026-03-15")):
        row = conn.execute("SELECT content FROM experiences WHERE id=?", (experience_id,)).fetchone()
        start = row["content"].index(raw)
        payload = {
            "schema": "interp-1",
            "facts": [
                {
                    "text": raw,
                    "evidence": [{"start": start, "end": start + len(raw), "quote": raw}],
                }
            ],
            "time": {"raw": raw, "resolved": resolved, "precision": "month"},
            "inferences": [],
            "entities": [],
            "events": [],
            "unknowns": [],
        }
        conn.execute(
            "INSERT INTO interpretations (id, experience_id, experience_sha256, content, content_sha256,"
            " generator_kind, generator_version, generator_params, generator_meta, recorded_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                f"interp-{experience_id}", experience_id, "sha", json.dumps(payload, ensure_ascii=False), "sha",
                "manual", "manual", "{}", "{}", "2026-01-01T00:00:00.000000+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO interpretation_heads (experience_id, interpretation_id, set_at) VALUES (?,?,?)",
            (experience_id, f"interp-{experience_id}", "2026-01-01T00:00:00.000000+00:00"),
        )
    conn.commit()

    sysconn = store.connect(Path(db_path).with_name("system.db"))
    try:
        result = temporal_rules.generate(conn, sysconn, write=False)
        assert result["stats"]["with_time"] == 2
        assert result["stats"]["pairs"] == 1
        assert result["stats"]["written"] == 0
        assert associations.counts(sysconn) == {}
    finally:
        sysconn.close()
        conn.close()


def test_generate_writes_confirmed_before_and_candidate_overlap(db_path):
    conn, a, b = _seed(db_path)
    for experience_id, raw, resolved in ((a, "一月", "2026-01-15"), (b, "三月", "2026-03-15")):
        content = conn.execute("SELECT content FROM experiences WHERE id=?", (experience_id,)).fetchone()["content"]
        start = content.index(raw)
        payload = {
            "schema": "interp-1",
            "facts": [{"text": raw, "evidence": [{"start": start, "end": start + len(raw), "quote": raw}]}],
            "time": {"raw": raw, "resolved": resolved, "precision": "month"},
            "inferences": [], "entities": [], "events": [], "unknowns": [],
        }
        conn.execute(
            "INSERT INTO interpretations (id, experience_id, experience_sha256, content, content_sha256,"
            " generator_kind, generator_version, generator_params, generator_meta, recorded_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (f"i-{experience_id}", experience_id, "sha", json.dumps(payload, ensure_ascii=False),
             "sha", "manual", "manual", "{}", "{}", "2026-01-01T00:00:00.000000+00:00"),
        )
        conn.execute(
            "INSERT INTO interpretation_heads (experience_id, interpretation_id, set_at) VALUES (?,?,?)",
            (experience_id, f"i-{experience_id}", "2026-01-01T00:00:00.000000+00:00"),
        )
    conn.commit()

    sysconn = store.connect(Path(db_path).with_name("system.db"))
    try:
        result = temporal_rules.generate(conn, sysconn, write=True)
        assert result["stats"]["written"] == 1
        row = sysconn.execute("SELECT * FROM associations").fetchone()
        assert row["relation"] == "temporal_before"
        assert row["status"] == "confirmed"
        assert row["confirmed_by"] == "rule:temporal-v1"
        assert json.loads(row["evidence_refs"])[0]["quote"] == "一月"
    finally:
        sysconn.close()
        conn.close()

def test_generate_canonicalizes_to_before():
    """晚的那条写在前面，也必须存成"早 → 晚"。"""
    records = {
        "late": ("三月换了笔记本。", {"raw": "三月", "resolved": "2026-03-15", "precision": "month"}),
        "early": ("一月买了耳机。", {"raw": "一月", "resolved": "2026-01-15", "precision": "month"}),
    }
    items = list(temporal_rules.pair_relations(records))
    assert len(items) == 1
    assert items[0]["relation"] == "temporal_before"
    assert items[0]["src_id"] == "early"
    assert items[0]["dst_id"] == "late"
