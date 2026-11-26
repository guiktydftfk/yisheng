"""Phase 2 功能测试：解释的写入、读取、版本与分页。

契约 P2-2：解释只追加、不修改；"重新解释"= 再 POST 一次。
"""

from __future__ import annotations

import uuid

import pytest


@pytest.fixture()
def experience(client):
    r = client.post("/observe", json={"content": "2026-11-20 和小D聊了鲸歌 #记忆 https://example.org/whale"})
    assert r.status_code == 201
    return r.json()


# ---------------------------------------------------------------- 写入

def test_create_rule_interpretation(client, experience):
    r = client.post("/interpretations", json={"experience_id": experience["id"]})
    assert r.status_code == 201
    body = r.json()
    assert set(body) == {"id", "sequence", "experience_id", "recorded_at"}
    assert body["sequence"] == 1
    assert body["experience_id"] == experience["id"]


def test_rule_interpretation_content_is_structured(client, experience):
    created = client.post("/interpretations", json={"experience_id": experience["id"]}).json()
    detail = client.get(f"/interpretations/{created['id']}").json()

    import json

    payload = json.loads(detail["content"])
    assert set(payload) >= {"summary", "tags", "entities", "dates", "affect", "rule"}
    assert "记忆" in payload["tags"]
    assert "https://example.org/whale" in payload["entities"]
    assert "2026-11-20" in payload["dates"]
    assert payload["affect"] is None            # rule 生成器不臆断情绪
    assert detail["generator_kind"] == "rule"
    assert detail["generator_version"].startswith("rule-")
    assert detail["stale"] is False
    assert detail["is_current"] is True
    assert detail["superseded_by"] is None


def test_manual_interpretation(client, experience):
    r = client.post(
        "/interpretations",
        json={
            "experience_id": experience["id"],
            "generator_kind": "manual",
            "content": "这条经历在说：他今天想起了一头鲸。",
            "generator_params": '{"by":"human"}',
        },
    )
    assert r.status_code == 201
    detail = client.get(f"/interpretations/{r.json()['id']}").json()
    assert detail["generator_kind"] == "manual"
    assert detail["generator_version"] == "manual"
    assert detail["generator_params"] == '{"by":"human"}'
    assert detail["content"] == "这条经历在说：他今天想起了一头鲸。"


# ---------------------------------------------------------------- 版本

def test_new_interpretation_supersedes_but_keeps_history(client, experience):
    ids = [
        client.post("/interpretations", json={"experience_id": experience["id"]}).json()["id"]
        for _ in range(3)
    ]

    page = client.get(f"/experiences/{experience['id']}/interpretations").json()
    assert [item["id"] for item in page["items"]] == list(reversed(ids))   # sequence DESC
    assert page["current_interpretation_id"] == ids[-1]
    assert [item["is_current"] for item in page["items"]] == [True, False, False]

    # 旧版本仍然可读，而且被标记了"被谁取代"
    first = client.get(f"/interpretations/{ids[0]}").json()
    assert first["is_current"] is False
    assert first["superseded_by"] == ids[1]

    middle = client.get(f"/interpretations/{ids[1]}").json()
    assert middle["superseded_by"] == ids[2]

    latest = client.get(f"/interpretations/{ids[2]}").json()
    assert latest["is_current"] is True
    assert latest["superseded_by"] is None


def test_current_interpretation_endpoint(client, experience):
    assert client.get(f"/experiences/{experience['id']}/interpretation").status_code == 404

    created = client.post("/interpretations", json={"experience_id": experience["id"]}).json()
    current = client.get(f"/experiences/{experience['id']}/interpretation").json()
    assert current["id"] == created["id"]


def test_history_is_per_experience(client):
    a = client.post("/observe", json={"content": "经历 A"}).json()
    b = client.post("/observe", json={"content": "经历 B"}).json()
    client.post("/interpretations", json={"experience_id": a["id"]})
    client.post("/interpretations", json={"experience_id": b["id"]})
    client.post("/interpretations", json={"experience_id": b["id"]})

    page_a = client.get(f"/experiences/{a['id']}/interpretations").json()
    page_b = client.get(f"/experiences/{b['id']}/interpretations").json()
    assert len(page_a["items"]) == 1
    assert len(page_b["items"]) == 2
    assert {i["experience_id"] for i in page_b["items"]} == {b["id"]}


# ---------------------------------------------------------------- 分页

def test_interpretation_pagination_no_dup_no_miss(client, experience):
    for _ in range(25):
        client.post("/interpretations", json={"experience_id": experience["id"]})

    seen: list[int] = []
    cursor = None
    for _ in range(50):
        url = f"/experiences/{experience['id']}/interpretations?limit=7"
        if cursor:
            url += f"&cursor={cursor}"
        page = client.get(url).json()
        seen.extend(item["sequence"] for item in page["items"])
        if not page["has_more"]:
            break
        cursor = page["next_cursor"]

    assert seen == sorted(seen, reverse=True)
    assert len(seen) == 25
    assert len(set(seen)) == 25


# ---------------------------------------------------------------- 拒绝

@pytest.mark.parametrize("payload", [
    {"experience_id": "not-a-uuid"},
    {"experience_id": str(uuid.uuid4())},                      # 经历不存在
])
def test_create_rejects_bad_or_missing_experience(client, payload):
    r = client.post("/interpretations", json=payload)
    assert r.status_code in {400, 404}
    assert r.json()["error"] in {"bad_request", "not_found"}


def test_rule_generator_rejects_foreign_content(client, experience):
    r = client.post(
        "/interpretations",
        json={"experience_id": experience["id"], "generator_kind": "rule", "content": "假扮规则"},
    )
    assert r.status_code == 422


def test_manual_requires_content(client, experience):
    r = client.post(
        "/interpretations",
        json={"experience_id": experience["id"], "generator_kind": "manual"},
    )
    assert r.status_code == 422


def test_unknown_generator_kind_rejected(client, experience):
    r = client.post(
        "/interpretations",
        json={"experience_id": experience["id"], "generator_kind": "bogus"},
    )
    assert r.status_code == 422


def test_llm_kind_is_accepted_but_reports_model_unavailable(client, experience):
    """C1 之后 `llm` 是合法枚举，但 Provider 还没接 → 503；且**不得写入任何东西**。"""
    before = client.get(f"/experiences/{experience['id']}/interpretations").json()

    r = client.post(
        "/interpretations",
        json={"experience_id": experience["id"], "generator_kind": "llm"},
    )
    assert r.status_code == 503
    assert r.json()["error"] == "model_unavailable"

    after = client.get(f"/experiences/{experience['id']}/interpretations").json()
    assert after["items"] == before["items"]
    assert after["current_interpretation_id"] == before["current_interpretation_id"]


def test_llm_rejects_foreign_content(client, experience):
    """llm 与 rule 一样不接受调用方正文（否则就是"假装是模型生成的"）。"""
    r = client.post(
        "/interpretations",
        json={"experience_id": experience["id"], "generator_kind": "llm", "content": "假扮模型"},
    )
    assert r.status_code == 422


@pytest.mark.parametrize("method", ["put", "patch", "delete"])
def test_interpretation_modification_forbidden(client, experience, method):
    created = client.post("/interpretations", json={"experience_id": experience["id"]}).json()
    before = client.get(f"/interpretations/{created['id']}").json()

    kwargs = {} if method == "delete" else {"json": {"content": "改了"}}
    r = getattr(client, method)(f"/interpretations/{created['id']}", **kwargs)
    assert r.status_code == 405

    after = client.get(f"/interpretations/{created['id']}").json()
    assert after["content"] == before["content"]
    assert after["content_sha256"] == before["content_sha256"]


def test_get_bad_interpretation_uuid(client):
    r = client.get("/interpretations/not-a-uuid")
    assert r.status_code == 400


def test_get_missing_interpretation(client):
    r = client.get(f"/interpretations/{uuid.uuid4()}")
    assert r.status_code == 404


@pytest.mark.parametrize("limit", [0, -1, 101])
def test_interpretation_limit_bounds(client, experience, limit):
    client.post("/interpretations", json={"experience_id": experience["id"]})
    r = client.get(f"/experiences/{experience['id']}/interpretations?limit={limit}")
    assert r.status_code == 422


def test_interpretation_invalid_cursor(client, experience):
    client.post("/interpretations", json={"experience_id": experience["id"]})
    r = client.get(f"/experiences/{experience['id']}/interpretations?cursor=zzz")
    assert r.status_code == 400
