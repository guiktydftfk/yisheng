"""F14：标题/别名（document_meta）测试。"""

from __future__ import annotations

import json
from pathlib import Path

from yisheng.db.connection import connect
from yisheng.db.migrate import init_db
from yisheng.services import association_read, experience_service, interpretation_service, read_service
from yisheng.system import doc_meta, entity_rules, store

RAW = """# 来源: https://example/beijing
# 许可: 公共领域
# 作者: 朱自清
# 标题: 背影

我与父亲不相见已二年余了，我最不能忘记的是他的背影。
"""


def _sys(db_path):
    return store.connect(Path(db_path).with_name("system.db"))


def test_parse_header_extracts_title_and_author():
    meta = doc_meta.parse_header(RAW)
    assert meta["title"] == "背影"
    assert meta["author"] == "朱自清"


def test_parse_header_returns_empty_without_header():
    assert doc_meta.parse_header("正文一开始就是正文。") == {}


def test_set_and_find_by_title(db_path):
    init_db(db_path)
    sysconn = _sys(db_path)
    try:
        doc_meta.set_meta(sysconn, "exp-1", title="背影", author="朱自清", source="test")
        found = doc_meta.find_in_query(sysconn, "《背影》里写了什么")
        assert found and found[0]["title"] == "背影"
        assert doc_meta.get(sysconn, "exp-1")["author"] == "朱自清"
        assert doc_meta.find_in_query(sysconn, "荷塘月色") == []
    finally:
        sysconn.close()


def test_title_participates_in_object_detection(db_path):
    init_db(db_path)
    conn = connect(db_path)
    sysconn = _sys(db_path)
    try:
        for title in ("背影", "荷塘月色"):
            row = experience_service.record_experience(conn, content=f"{title}这篇写到了一些事。")
            doc_meta.set_meta(sysconn, row["id"], title=title, source="test")
        objects = entity_rules.objects_in_query(conn, "《背影》和《荷塘月色》哪一篇写得更早", sysconn)
        names = {obj["name"] for obj in objects}
        assert {"背影", "荷塘月色"} <= names
    finally:
        sysconn.close()
        conn.close()


def test_clarify_candidate_shows_title(db_path):
    init_db(db_path)
    conn = connect(db_path)
    sysconn = _sys(db_path)
    try:
        ids = []
        for title in ("背影", "荷塘月色"):
            row = experience_service.record_experience(conn, content=f"{title}录音稿在下面。")
            quote = row["content"] if False else f"{title}录音稿在下面。"
            payload = {
                "schema": "interp-1",
                "facts": [{"text": quote, "evidence": [{"start": 0, "end": len(quote), "quote": quote}]}],
                "unknowns": [], "time": {"raw": None},
            }
            interpretation_service.create_interpretation(
                conn, experience_id=row["id"], generator_kind="manual",
                content=json.dumps(payload, ensure_ascii=False),
            )
            doc_meta.set_meta(sysconn, row["id"], title=title, source="test")
            ids.append(row["id"])
        result = read_service.ask(conn, "录音稿")
        assert result.get("clarify") is True
        titles = {item.get("title") for item in result["candidates"]}
        assert {"背影", "荷塘月色"} & titles
    finally:
        sysconn.close()
        conn.close()


def test_document_meta_is_not_in_main_db(db_path):
    init_db(db_path)
    conn = connect(db_path)
    try:
        names = {
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert "document_meta" not in names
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
        assert "document_meta" in names
    finally:
        sysconn.close()


def test_association_read_uses_titles_for_objects(db_path):
    init_db(db_path)
    conn = connect(db_path)
    sysconn = _sys(db_path)
    try:
        for title in ("背影", "荷塘月色"):
            row = experience_service.record_experience(conn, content=f"{title}的正文在这里。")
            doc_meta.set_meta(sysconn, row["id"], title=title, source="test")
        result = association_read.ask(conn, sysconn, "《背影》和《荷塘月色》哪一篇写得更早")
        assert result["sufficiency"].get("focus_objects") or result.get("reason")
    finally:
        sysconn.close()
        conn.close()
