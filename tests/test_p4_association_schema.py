"""P4-B：关联表（侧库）的结构、约束与回滚。

这些测试只碰 `system.db`（派生物），不碰主库；主库表集合必须仍是 4 张。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from yisheng.db.connection import connect
from yisheng.db.migrate import init_db
from yisheng.services import experience_service
from yisheng.system import associations, store

EVIDENCE = [{"experience_id": "exp-1", "span": [0, 4], "quote_sha256": "deadbeef"}]


def _sysconn(db_path):
    return store.connect(Path(db_path).with_name("system.db"))


def _make_experience(db_path) -> str:
    conn = connect(db_path)
    try:
        return experience_service.record_experience(conn, content="今天在整理书架。")["id"]
    finally:
        conn.close()


def test_associations_table_exists(db_path):
    init_db(db_path)
    sysconn = _sysconn(db_path)
    try:
        names = {
            row["name"]
            for row in sysconn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert "associations" in names
    finally:
        sysconn.close()


def test_main_db_still_has_exactly_four_tables(db_path):
    init_db(db_path)
    conn = connect(db_path)
    try:
        names = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert names == {"experiences", "interpretations", "interpretation_heads", "schema_version"}
    finally:
        conn.close()


def test_create_and_read_back(db_path):
    init_db(db_path)
    experience_id = _make_experience(db_path)
    sysconn = _sysconn(db_path)
    try:
        assoc_id = associations.create(
            sysconn,
            src_kind="experience",
            src_id=experience_id,
            dst_kind="experience",
            dst_id=experience_id,
            relation="temporal_before",
            evidence_refs=[{"experience_id": experience_id, "span": [0, 4]}],
            generator_kind="rule",
            generator_version="rule-1",
        )
        row = sysconn.execute("SELECT * FROM associations WHERE id=?", (assoc_id,)).fetchone()
        assert row["status"] == "candidate"
        assert json.loads(row["evidence_refs"])[0]["experience_id"] == experience_id
        assert row["asserted_at"].endswith("+00:00")
    finally:
        sysconn.close()


def test_duplicate_live_relation_is_rejected(db_path):
    init_db(db_path)
    sysconn = _sysconn(db_path)
    try:
        kwargs = dict(
            src_kind="experience",
            src_id="a",
            dst_kind="experience",
            dst_id="b",
            relation="temporal_before",
            evidence_refs=EVIDENCE,
            generator_kind="rule",
        )
        associations.create(sysconn, **kwargs)
        with pytest.raises(sqlite3.IntegrityError):
            associations.create(sysconn, **kwargs)
    finally:
        sysconn.close()


def test_retire_then_recreate_is_allowed(db_path):
    init_db(db_path)
    sysconn = _sysconn(db_path)
    try:
        kwargs = dict(
            src_kind="experience",
            src_id="a",
            dst_kind="experience",
            dst_id="b",
            relation="shared_topic",
            evidence_refs=EVIDENCE,
            generator_kind="rule",
        )
        first = associations.create(sysconn, **kwargs)
        associations.retire(sysconn, first, "证据不足")
        row = sysconn.execute("SELECT * FROM associations WHERE id=?", (first,)).fetchone()
        assert row["status"] == "retired" and row["retired_reason"] == "证据不足"

        second = associations.create(sysconn, **kwargs)
        assert second != first
        assert len(associations.live(sysconn, "experience", "a")) == 1
        assert associations.counts(sysconn) == {"candidate": 1, "retired": 1}
    finally:
        sysconn.close()


def test_entity_candidate_cannot_be_confirmed(db_path):
    init_db(db_path)
    sysconn = _sysconn(db_path)
    try:
        with pytest.raises(associations.AssociationError):
            associations.create(
                sysconn,
                src_kind="experience",
                src_id="a",
                dst_kind="experience",
                dst_id="b",
                relation="same_entity_candidate",
                evidence_refs=EVIDENCE,
                generator_kind="llm",
                status="confirmed",
                confirmed_by="rule:dup-guard",
            )
    finally:
        sysconn.close()


def test_confirmed_requires_confirmed_by(db_path):
    init_db(db_path)
    sysconn = _sysconn(db_path)
    try:
        with pytest.raises(associations.AssociationError):
            associations.create(
                sysconn,
                src_kind="experience",
                src_id="a",
                dst_kind="experience",
                dst_id="b",
                relation="temporal_before",
                evidence_refs=EVIDENCE,
                generator_kind="rule",
                status="confirmed",
            )
    finally:
        sysconn.close()


def test_evidence_is_mandatory(db_path):
    init_db(db_path)
    sysconn = _sysconn(db_path)
    try:
        with pytest.raises(associations.AssociationError):
            associations.create(
                sysconn,
                src_kind="experience",
                src_id="a",
                dst_kind="experience",
                dst_id="b",
                relation="temporal_before",
                evidence_refs=[],
                generator_kind="rule",
            )
    finally:
        sysconn.close()


def test_fact_endpoint_requires_item_path(db_path):
    init_db(db_path)
    sysconn = _sysconn(db_path)
    try:
        with pytest.raises(associations.AssociationError):
            associations.create(
                sysconn,
                src_kind="fact",
                src_id="interp-1",
                dst_kind="experience",
                dst_id="exp-1",
                relation="temporal_before",
                evidence_refs=EVIDENCE,
                generator_kind="rule",
            )
    finally:
        sysconn.close()


def test_illegal_relation_and_status_are_rejected_by_db(db_path):
    init_db(db_path)
    sysconn = _sysconn(db_path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            sysconn.execute(
                "INSERT INTO associations (id, src_kind, src_id, dst_kind, dst_id, relation,"
                " status, evidence_refs, asserted_at, generator_kind)"
                " VALUES ('x','experience','a','experience','b','made_up','candidate','[]','t','rule')"
            )
    finally:
        sysconn.close()


def test_rollback_drops_table_and_reconnect_recreates(db_path):
    init_db(db_path)
    sysconn = _sysconn(db_path)
    try:
        associations.create(
            sysconn,
            src_kind="experience",
            src_id="a",
            dst_kind="experience",
            dst_id="b",
            relation="temporal_before",
            evidence_refs=EVIDENCE,
            generator_kind="rule",
        )
        associations.drop_all(sysconn)
        exists = sysconn.execute(
            "SELECT COUNT(*) AS n FROM sqlite_master WHERE type='table' AND name='associations'"
        ).fetchone()["n"]
        assert exists == 0
    finally:
        sysconn.close()

    # 重新连接会按 schema.sql 重建空表（派生物，清空不影响任何真相）
    sysconn = _sysconn(db_path)
    try:
        rows = sysconn.execute("SELECT COUNT(*) AS n FROM associations").fetchone()["n"]
        assert rows == 0
    finally:
        sysconn.close()


def test_no_delete_statement_in_module():
    """关联只允许失效，不允许 DELETE 单条（回滚整表除外）。"""
    from pathlib import Path

    source = Path(associations.__file__).read_text(encoding="utf-8").upper()
    assert "DELETE FROM" not in source
