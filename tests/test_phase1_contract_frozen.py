"""Phase 1 冻结回归测试 —— **本文件只断言 Phase 1 的原始边界**。

规则（重要）：

1. **任何 Phase 3 及以后的合入都不得修改本文件。**
   若确需修改，必须先在 `docs/` 提交一次显式批准，并在 `docs/契约索引.md` 登记变更。
2. 本文件**不追求**"只有 Phase 1 的 4 条端点/2 张表"这种随阶段变化的断言
   （那属于系统契约，见 `tests/test_schema_contract.py`）。
   它断言的是：Phase 1 那 4 条端点**仍然存在且语义不变**、`experiences` 的
   **字段与行为不变**、以及**没有任何结构把衍生数据塞回原始经历**。
3. 第 9 组把已批准的 4 张表名**写死**：将来若新增第 5 张表，本文件会失败 —— 这是有意的，
   因为"新增表即契约变更"原本就是 Phase 1 的契约，必须显式审一次。

对应 `docs/剩余事项清单-20261122.md` §A5 的 9 组断言。
"""

from __future__ import annotations

import base64

import pytest

from yisheng import config
from yisheng.db import repository

# Phase 1 原始数据字段（10 个，一个不多一个不少）
PHASE1_COLUMNS = {
    "sequence", "id", "recorded_at", "occurred_at",
    "content", "source", "context", "outcome", "metadata", "content_sha256",
}

# 已批准的表集合（Phase 1 两张 + Phase 2 两张）。写死，不读 config。
APPROVED_TABLES = {
    "experiences", "schema_version",           # Phase 1
    "interpretations", "interpretation_heads",  # Phase 2（2026-11-20 显式批准）
}

FORBIDDEN_TOKENS = ("embedding", "vector", "sentiment", "summary", "belief",
                    "cognitive", "emotion", "importance", "tag", "concept",
                    "interpret")


# ---------------------------------------------------------------------------
# 第 1 组：原始 4 条端点仍然存在，且语义不变
# ---------------------------------------------------------------------------

def test_group1_original_four_endpoints_behave_unchanged(client):
    created = client.post("/observe", json={"content": "冻结回归：原始端点必须还在"})
    assert created.status_code == 201
    body = created.json()
    # 写入响应只回身份与时间四元组（Phase 1 决定：写入路径保持轻量）
    assert set(body) == {"id", "sequence", "recorded_at", "occurred_at"}
    assert body["sequence"] == 1
    experience_id = body["id"]

    page = client.get("/experiences?limit=1").json()
    assert set(page) == {"items", "next_cursor", "has_more"}
    item = page["items"][0]
    # 列表是摘要：不得含 content 全文
    assert "content" not in item
    assert {"content_length", "content_preview", "content_truncated", "content_sha256"} <= set(item)

    detail = client.get(f"/experiences/{experience_id}").json()
    assert detail["content"] == "冻结回归：原始端点必须还在"
    assert set(detail) == PHASE1_COLUMNS

    health = client.get("/health").json()
    assert set(health) == {"status", "schema_version", "db_path", "db_writable", "db_write_status"}
    assert health["status"] == "ok"
    assert isinstance(health["schema_version"], int)
    assert health["db_write_status"] in ("writable", "readonly", "busy", "unknown", "error")


def test_group1_health_honesty_unchanged(client):
    """Phase 1 的可写性三态：默认不声称可写，显式探测才给确证结论。"""
    default = client.get("/health").json()
    assert default["db_writable"] is None
    assert default["db_write_status"] == "unknown"

    probed = client.get("/health?probe=write").json()
    assert probed["db_writable"] is True
    assert probed["db_write_status"] == "writable"


# ---------------------------------------------------------------------------
# 第 2–3 组：experiences 的字段集合与"无衍生列"
# ---------------------------------------------------------------------------

def test_group2_experiences_columns_exactly_ten(conn):
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(experiences)")}
    assert cols == PHASE1_COLUMNS, f"列集合变了：多了 {cols - PHASE1_COLUMNS}，少了 {PHASE1_COLUMNS - cols}"


def test_group3_no_derived_columns(conn):
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(experiences)")}
    offenders = [c for c in cols if any(t in c.lower() for t in FORBIDDEN_TOKENS)]
    assert not offenders, f"experiences 上出现了衍生/认知类列: {offenders}"


# ---------------------------------------------------------------------------
# 第 4 组：不可修改
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("method", ["put", "patch", "delete"])
def test_group4_modification_forbidden(client, method):
    created = client.post("/observe", json={"content": "不能被改"}).json()
    kwargs = {} if method == "delete" else {"json": {"content": "改了"}}
    r = getattr(client, method)(f"/experiences/{created['id']}", **kwargs)
    assert r.status_code == 405
    assert client.get(f"/experiences/{created['id']}").json()["content"] == "不能被改"


# ---------------------------------------------------------------------------
# 第 5 组：排序确定性
# ---------------------------------------------------------------------------

def test_group5_order_deterministic_same_millisecond(conn):
    for i in range(20):
        repository.insert_experience(conn, content=f"burst {i}")
    rows = repository.list_experiences(conn, limit=20)
    seqs = [r["sequence"] for r in rows]
    assert seqs == sorted(seqs, reverse=True)
    assert len(set(seqs)) == len(seqs)
    again = [r["sequence"] for r in repository.list_experiences(conn, limit=20)]
    assert again == seqs


# ---------------------------------------------------------------------------
# 第 6 组：游标分页
# ---------------------------------------------------------------------------

def test_group6_cursor_no_dup_no_miss(client):
    total = 37
    for i in range(total):
        client.post("/observe", json={"content": f"e{i}"})

    seen: list[int] = []
    cursor = None
    for _ in range(100):
        url = f"/experiences?limit=9" + (f"&cursor={cursor}" if cursor else "")
        page = client.get(url).json()
        seen.extend(x["sequence"] for x in page["items"])
        if not page["has_more"]:
            break
        cursor = page["next_cursor"]
    assert len(seen) == total
    assert len(set(seen)) == total
    assert seen == sorted(seen, reverse=True)


def test_group6_cursor_is_opaque_and_stable(client):
    for i in range(12):
        client.post("/observe", json={"content": f"e{i}"})
    page = client.get("/experiences?limit=5").json()
    cursor = page["next_cursor"]
    assert cursor != str(page["items"][-1]["sequence"])
    assert client.get(f"/experiences?limit=5&cursor={cursor}").json() == \
           client.get(f"/experiences?limit=5&cursor={cursor}").json()


@pytest.mark.parametrize("bad", ["zzz", "!!!", "c2Fi", "czot", "czow"])
def test_group6_invalid_cursor_rejected(client, bad):
    client.post("/observe", json={"content": "x"})
    r = client.get(f"/experiences?cursor={bad}")
    assert r.status_code == 400
    assert r.json()["error"] in {"invalid_cursor", "bad_request"}


def test_group6_cursor_over_sqlite_int_rejected(client):
    client.post("/observe", json={"content": "x"})
    huge = base64.urlsafe_b64encode(f"s:{2**63}".encode()).decode()
    r = client.get(f"/experiences?cursor={huge}")
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_cursor"


# ---------------------------------------------------------------------------
# 第 7 组：完整性
# ---------------------------------------------------------------------------

def test_group7_integrity_detects_tampering(client, conn):
    created = client.post("/observe", json={"content": "完好内容"}).json()
    conn.execute("UPDATE experiences SET content = '被篡改' WHERE id = ?", (created["id"],))
    r = client.get(f"/experiences/{created['id']}")
    assert r.status_code == 500
    assert r.json()["error"] == "data_integrity_error"


def test_group7_sha256_matches_content(client):
    created = client.post("/observe", json={"content": "哈希要对得上"}).json()
    detail = client.get(f"/experiences/{created['id']}").json()
    assert detail["content_sha256"] == repository.sha256_of(detail["content"])


# ---------------------------------------------------------------------------
# 第 8 组：时间契约
# ---------------------------------------------------------------------------

def test_group8_occurred_at_requires_timezone(client):
    r = client.post("/observe", json={"content": "x", "occurred_at": "2026-11-07T10:00:00"})
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_occurred_at"


def test_group8_client_cannot_forge_recorded_at(client):
    r = client.post("/observe", json={"content": "x", "recorded_at": "1999-01-01T00:00:00+00:00"})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# 第 9 组：结构性隔离 —— 衍生数据不得塞回原始经历
# ---------------------------------------------------------------------------

def test_group9_no_outgoing_foreign_keys_from_experiences(conn):
    """原始经历不指向任何衍生表：方向必须是"衍生 → 原始"，不能反过来。"""
    fks = list(conn.execute("PRAGMA foreign_key_list(experiences)"))
    assert fks == [], f"experiences 出现了指向外的外键: {fks}"


def test_group9_no_triggers_or_views(conn):
    assert repository.list_non_table_objects(conn) == []


def test_group9_ddl_has_no_derived_columns(conn):
    ddl = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='experiences'"
    ).fetchone()["sql"]
    lowered = ddl.lower()
    offenders = [t for t in FORBIDDEN_TOKENS if t in lowered]
    assert not offenders, f"experiences 的 DDL 里出现了衍生概念: {offenders}"


def test_group9_only_approved_tables(conn):
    """已批准的表恰好这 4 张。新增第 5 张 → 本测试失败（有意的，需显式审一次）。"""
    tables = set(repository.list_user_tables(conn))
    assert tables == APPROVED_TABLES, (
        f"表集合偏离已批准集合：多了 {tables - APPROVED_TABLES}，少了 {APPROVED_TABLES - tables}。"
        "新增表属于契约变更，须先批准并更新本文件（本文件默认冻结）。"
    )
