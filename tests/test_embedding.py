"""嵌入检索与 RRF 融合测试（不需要真的装模型）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from yisheng import config
from yisheng.db.connection import connect
from yisheng.db.migrate import init_db
from yisheng.services import embedding, experience_service, interpretation_service, read_service


def _row(conn, text):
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
    return row["id"]


def test_rrf_fuse_prefers_agreement():
    lexical = [{"id": "a", "content": "a"}, {"id": "b", "content": "b"}, {"id": "c", "content": "c"}]
    merged = read_service._rrf_fuse(lexical, ["c", "a", "b"], k=1)
    ids = [row["id"] for row in merged]
    assert ids[0] in ("a", "c"), "两路都靠前的应排前面"
    assert set(ids) == {"a", "b", "c"}


def test_rrf_fuse_keeps_only_known_rows():
    lexical = [{"id": "a", "content": "a"}]
    merged = read_service._rrf_fuse(lexical, ["zzz"], k=1)
    assert [row["id"] for row in merged] == ["a"]


def test_embedding_unavailable_without_model():
    assert embedding.available("") is False
    assert embedding.available(str(Path("no-such-dir"))) is False
    assert embedding.similarities("q", ["a"], "") is None


def test_retrieve_unchanged_when_embedding_disabled(db_path, monkeypatch):
    init_db(db_path)
    conn = connect(db_path)
    try:
        _row(conn, "九块九买的小耳机，外包装挺小。")
        _row(conn, "一月份买了水月索尼XM5降噪豆。")
        monkeypatch.setattr(config, "EMBED_ENABLED", False)
        rows = read_service.retrieve(conn, "耳机", limit=5)
        assert rows
    finally:
        conn.close()


def test_retrieve_falls_back_when_model_missing(db_path, monkeypatch):
    """开了开关但没有模型 → 必须退回 BM25，不能报错。"""
    init_db(db_path)
    conn = connect(db_path)
    try:
        _row(conn, "九块九买的小耳机，外包装挺小。")
        monkeypatch.setattr(config, "EMBED_ENABLED", True)
        monkeypatch.setattr(config, "EMBED_MODEL_DIR", "")
        rows = read_service.retrieve(conn, "耳机", limit=5)
        assert rows
    finally:
        conn.close()
