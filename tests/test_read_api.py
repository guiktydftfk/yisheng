"""读路径 API 的验收测试（C2 变更后新增的 3 个端点）。

对应 `docs/architecture/10-C2变更申请-读路径端点.md` §六 的 E1–E7。
"""

from __future__ import annotations

import json

from yisheng.db import repository


def _observe(client, content: str) -> str:
    response = client.post("/observe", json={"content": content})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _manual_interp(client, experience_id: str, text: str, quote: str) -> None:
    start = text.index(quote)
    payload = {
        "schema": "interp-1",
        "facts": [
            {"text": quote, "evidence": [{"start": start, "end": start + len(quote), "quote": quote}]}
        ],
        "unknowns": [],
    }
    response = client.post(
        "/interpretations",
        json={
            "experience_id": experience_id,
            "generator_kind": "manual",
            "content": json.dumps(payload, ensure_ascii=False),
        },
    )
    assert response.status_code == 201, response.text


# ---------------------------------------------------------------- E1 端点集合

def test_e1_eleven_endpoints(client):
    paths = set(client.get("/openapi.json").json()["paths"])
    assert "/ask" in paths
    assert "/experiences/{experience_id}/status" in paths
    assert "/meta/backlog" in paths
    assert len(paths) == 11


# ---------------------------------------------------------------- E2 引用可回溯

def test_e2_ask_citations_are_verbatim(client, conn):
    text = "昨天晚上十点我在书房读完了三体第二部。"
    experience_id = _observe(client, text)
    _manual_interp(client, experience_id, text, "昨天晚上十点我在书房读完了三体第二部")

    response = client.get("/ask", params={"q": "三体"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["unanswerable"] is False
    assert body["citations"], body

    row = repository.get_experience(conn, experience_id)
    for citation in body["citations"]:
        start, end = citation["span"]
        assert row["content"][start:end] == citation["quote"]


# ---------------------------------------------------------------- E3 无证据必拒答

def test_e3_unrelated_question_is_unanswerable(client):
    _observe(client, "今天下午在整理书架。")
    response = client.get("/ask", params={"q": "量子计算机的退相干时间"})
    assert response.status_code == 200
    body = response.json()
    assert body["unanswerable"] is True
    assert body["reason"] == "no_evidence"
    assert body["citations"] == []


def test_e3_empty_query_is_400(client):
    response = client.get("/ask", params={"q": "   "})
    assert response.status_code == 400


def test_e3_too_long_query_is_400(client):
    response = client.get("/ask", params={"q": "测" * 300})
    assert response.status_code == 400


# ---------------------------------------------------------------- E4 status 两态

def test_e4_status_separates_persisted_and_interpreted(client):
    experience_id = _observe(client, "刚写入还没解释。")

    pending = client.get(f"/experiences/{experience_id}/status")
    assert pending.status_code == 200, pending.text
    body = pending.json()
    assert body["experience"]["persisted"] is True
    assert body["interpretation"]["status"] == "none"
    assert body["interpretation"]["coverage_textual"] == 0.0
    assert body["interpretation"]["coverage_semantic"] is None
    assert body["interpretation"]["semantic_status"] == "not_available"

    _manual_interp(client, experience_id, "刚写入还没解释。", "刚写入还没解释")
    done = client.get(f"/experiences/{experience_id}/status").json()
    assert done["interpretation"]["status"] == "done"
    assert done["interpretation"]["head_id"]


def test_e4_status_missing_experience_is_404(client):
    response = client.get("/experiences/00000000-0000-0000-0000-000000000000/status")
    assert response.status_code == 404


def test_e4_status_bad_uuid_is_400(client):
    response = client.get("/experiences/not-a-uuid/status")
    assert response.status_code == 400


# ---------------------------------------------------------------- backlog

def test_backlog_returns_counts(client):
    response = client.get("/meta/backlog")
    assert response.status_code == 200
    body = response.json()
    assert "counts" in body
    assert body["counts"]["total"] == 0
    assert body["failed"] == []


# ---------------------------------------------------------------- E7 只读

def test_e7_ask_does_not_modify_database(client, conn):
    text = "读路径不能写库。"
    experience_id = _observe(client, text)
    _manual_interp(client, experience_id, text, "读路径不能写库")

    before = {
        row["id"]: row["content_sha256"]
        for row in conn.execute("SELECT id, content_sha256 FROM experiences").fetchall()
    }
    interp_before = conn.execute("SELECT COUNT(*) AS n FROM interpretations").fetchone()["n"]

    client.get("/ask", params={"q": "写库"})
    client.get(f"/experiences/{experience_id}/status")
    client.get("/meta/backlog")

    after = {
        row["id"]: row["content_sha256"]
        for row in conn.execute("SELECT id, content_sha256 FROM experiences").fetchall()
    }
    interp_after = conn.execute("SELECT COUNT(*) AS n FROM interpretations").fetchone()["n"]
    assert before == after
    assert interp_before == interp_after
