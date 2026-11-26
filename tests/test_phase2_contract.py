"""Phase 2 契约测试（七条验收要求）。

  ① 原始经历零改动          —— 写解释前后 experiences 逐行哈希全等 + 静态扫描
  ② 解释写入后不可修改      —— 无修改端点；旧版本内容不因"重新解释"而变
  ③ 版本追加而非覆盖        —— 3 次解释 = 3 行历史，head 指向最新
  ④ 溯源可验证              —— experience_sha256 可核对；原文变了就 stale
  ⑤ 边界不越界              —— 表集合恰好 4 张；无越界端点
  ⑥ 生成器可复现            —— 同版本 + 同输入 → 同 content_sha256
  ⑦ 重启后不变              —— 新应用实例下历史与 head 保持
"""

from __future__ import annotations

import json
import re

import pytest

from yisheng import config
from yisheng.db import repository


def _experience_hashes(conn) -> dict[str, str]:
    rows = conn.execute(
        "SELECT id, content, content_sha256 FROM experiences ORDER BY sequence"
    ).fetchall()
    return {r["id"]: repository.sha256_of(r["content"]) + "|" + r["content_sha256"] for r in rows}


# ---------------------------------------------------------------- ① 零改动

def test_experiences_untouched_by_interpretation(client, conn):
    exp = client.post("/observe", json={"content": "原始经历不能被解释改动"}).json()
    before = _experience_hashes(conn)

    for _ in range(3):
        assert client.post(
            "/interpretations",
            json={"experience_id": exp["id"], "generator_kind": "manual", "content": "一种解释"},
        ).status_code == 201

    after = _experience_hashes(conn)
    assert after == before, "写解释之后原始经历被改动了"
    assert repository.count_experiences(conn) == 1
    assert client.get(f"/experiences/{exp['id']}").json()["content"] == "原始经历不能被解释改动"


@pytest.mark.static
def test_phase2_code_never_writes_experiences():
    """静态证据：除 Phase 1 那一个合法写入点外，代码里没有指向 experiences 的写语句。

    注意：这里**不剥掉三引号块** —— 三引号里的 SQL 正是要检查的对象。
    （Phase 1 的同类测试会剥掉三引号以避开 docstring，代价是看不到 SQL 字符串里
     的写法；本测试改为只看 SQL 关键字组合，避开文档措辞。）
    """
    pkg = config.PROJECT_ROOT / "src" / "yisheng"
    patterns = {
        "insert": re.compile(r"INSERT\s+INTO\s+experiences", re.IGNORECASE),
        "update": re.compile(r"UPDATE\s+experiences", re.IGNORECASE),
        "delete": re.compile(r"DELETE\s+FROM\s+experiences", re.IGNORECASE),
    }
    hits: dict[str, list[str]] = {k: [] for k in patterns}
    for path in sorted(pkg.rglob("*.py")):
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = re.sub(r"#.*", "", line)
            for key, pattern in patterns.items():
                if pattern.search(code):
                    hits[key].append(f"{path.name}:{line_no}")

    assert len(hits["insert"]) == 1 and hits["insert"][0].startswith("repository.py:"), \
        f"INSERT INTO experiences 应只出现在 repository.py 一次: {hits['insert']}"
    assert not hits["update"], f"出现了 UPDATE experiences: {hits['update']}"
    assert not hits["delete"], f"出现了 DELETE FROM experiences: {hits['delete']}"


@pytest.mark.static
def test_repository_sql_has_no_update_or_delete():
    """更严的静态检查：仓储层的 SQL 字符串里也不许出现改/删语句。

    Phase 1 的同类测试会把三引号整块剥掉（为了避开 docstring），因此看不到
    SQL 字符串内部的写法。这里对**原始行**检查，只用行注释剔除说明文字，
    并且只匹配真正的 SQL 句式（`UPDATE x SET` / `DELETE FROM`），
    以免误伤「不提供任何 UPDATE 或 DELETE 方法」这类文档措辞。
    """
    source = (config.PROJECT_ROOT / "src" / "yisheng" / "db" / "repository.py").read_text(
        encoding="utf-8"
    )
    code = "\n".join(re.sub(r"#.*", "", line) for line in source.splitlines())
    code_upper = code.upper()

    for pattern, label in (
        (r"\bUPDATE\s+\w+\s+SET\b", "UPDATE ... SET"),
        (r"\bDELETE\s+FROM\b", "DELETE FROM"),
        (r"\bALTER\s+TABLE\b", "ALTER TABLE"),
        (r"\bDROP\s+TABLE\b", "DROP TABLE"),
    ):
        assert not re.search(pattern, code_upper), f"仓储层出现 {label}"


# ---------------------------------------------------------------- ② 不可修改

def test_earlier_version_byte_identical_after_new_version(client):
    exp = client.post("/observe", json={"content": "旧解释必须原样留着"}).json()
    first = client.post("/interpretations", json={"experience_id": exp["id"]}).json()
    snapshot = client.get(f"/interpretations/{first['id']}").json()

    for _ in range(2):
        client.post("/interpretations", json={"experience_id": exp["id"]})

    again = client.get(f"/interpretations/{first['id']}").json()
    for field in ("content", "content_sha256", "experience_sha256", "recorded_at", "sequence"):
        assert again[field] == snapshot[field]
    # 唯一变化的是派生状态
    assert again["is_current"] is False
    assert again["superseded_by"] is not None


# ---------------------------------------------------------------- ③ 版本历史

def test_every_interpretation_is_a_row(client, conn):
    exp = client.post("/observe", json={"content": "版本要能数得出来"}).json()
    ids = [client.post("/interpretations", json={"experience_id": exp["id"]}).json()["id"]
           for _ in range(3)]

    assert repository.count_interpretations(conn, exp["id"]) == 3
    history = repository.list_head_history(conn, exp["id"])
    assert [h["interpretation_id"] for h in history] == ids     # 指针每次都前进一格
    assert len(history) == 3                                    # 指针历史本身也留痕


# ---------------------------------------------------------------- ④ 溯源

def test_provenance_records_experience_hash(client):
    exp = client.post("/observe", json={"content": "溯源要能核对"}).json()
    created = client.post("/interpretations", json={"experience_id": exp["id"]}).json()
    detail = client.get(f"/interpretations/{created['id']}").json()
    original = client.get(f"/experiences/{exp['id']}").json()
    assert detail["experience_sha256"] == original["content_sha256"]


def test_stale_detected_after_experience_content_changes(client, conn):
    """原文被改写（连同哈希）→ 旧解释变 stale，但**不被删除、不被改写**。"""
    exp = client.post("/observe", json={"content": "第一版原文"}).json()
    created = client.post("/interpretations", json={"experience_id": exp["id"]}).json()
    snapshot = client.get(f"/interpretations/{created['id']}").json()
    assert snapshot["stale"] is False

    # 直接改库：同时改 content 与 content_sha256（模拟"被换掉了原文"）
    new_text = "第二版原文（被替换）"
    conn.execute(
        "UPDATE experiences SET content = ?, content_sha256 = ? WHERE id = ?",
        (new_text, repository.sha256_of(new_text), exp["id"]),
    )

    after = client.get(f"/interpretations/{created['id']}").json()
    assert after["stale"] is True
    assert after["content"] == snapshot["content"]            # 解释本身没变
    assert after["experience_sha256"] == snapshot["experience_sha256"]
    assert after["is_current"] is True                        # 仍然是当前解释，只是过期了


def test_generate_refuses_tampered_experience(client, conn):
    """原文被改但哈希没跟着改 → 生成解释必须拒绝（500），不能基于坏原文解释。"""
    exp = client.post("/observe", json={"content": "完好原文"}).json()
    conn.execute("UPDATE experiences SET content = '被篡改的原文' WHERE id = ?", (exp["id"],))

    r = client.post("/interpretations", json={"experience_id": exp["id"]})
    assert r.status_code == 500
    assert r.json()["error"] == "data_integrity_error"


# ---------------------------------------------------------------- ⑤ 边界

def test_table_set_is_exactly_four(conn):
    assert set(repository.list_user_tables(conn)) == {
        "experiences", "schema_version", "interpretations", "interpretation_heads",
    }
    assert set(config.ALLOWED_TABLES) == {
        "experiences", "schema_version", "interpretations", "interpretation_heads",
    }


def test_no_hidden_objects(conn):
    assert repository.list_non_table_objects(conn) == []


# ---------------------------------------------------------------- ⑥ 可复现

def test_rule_generator_is_deterministic(client):
    a = client.post("/observe", json={"content": "同样的输入 #标签 2026-11-20"}).json()
    b = client.post("/observe", json={"content": "同样的输入 #标签 2026-11-20"}).json()

    ia = client.post("/interpretations", json={"experience_id": a["id"]}).json()
    ib = client.post("/interpretations", json={"experience_id": b["id"]}).json()

    da = client.get(f"/interpretations/{ia['id']}").json()
    db = client.get(f"/interpretations/{ib['id']}").json()

    assert da["content_sha256"] == db["content_sha256"]     # 字节级相同
    assert da["generator_version"] == db["generator_version"]


def test_rule_generator_differs_for_different_input(client):
    a = client.post("/observe", json={"content": "甲的 #x"}).json()
    b = client.post("/observe", json={"content": "乙的 #y"}).json()
    ia = client.post("/interpretations", json={"experience_id": a["id"]}).json()
    ib = client.post("/interpretations", json={"experience_id": b["id"]}).json()
    da = client.get(f"/interpretations/{ia['id']}").json()
    db = client.get(f"/interpretations/{ib['id']}").json()
    assert da["content_sha256"] != db["content_sha256"]


def test_rule_generator_payload_shape():
    from yisheng.services.interpretation_service import rule_interpret

    payload = json.loads(rule_interpret("聊了鲸歌 https://example.org #记忆 2026-11-20"))
    assert payload["tags"] == ["记忆"]
    assert payload["entities"] == ["https://example.org"]
    assert payload["dates"] == ["2026-11-20"]
    assert payload["affect"] is None


# ---------------------------------------------------------------- ⑦ 重启

def test_persist_after_restart(db_path):
    from fastapi.testclient import TestClient

    from yisheng.main import create_app

    with TestClient(create_app()) as c1:
        exp = c1.post("/observe", json={"content": "重启前的经历"}).json()
        first = c1.post("/interpretations", json={"experience_id": exp["id"]}).json()
        second = c1.post("/interpretations", json={"experience_id": exp["id"]}).json()

    with TestClient(create_app()) as c2:
        page = c2.get(f"/experiences/{exp['id']}/interpretations").json()
        assert [i["id"] for i in page["items"]] == [second["id"], first["id"]]
        assert page["current_interpretation_id"] == second["id"]
        current = c2.get(f"/experiences/{exp['id']}/interpretation").json()
        assert current["id"] == second["id"]
        assert c2.get(f"/experiences/{exp['id']}").json()["content"] == "重启前的经历"


# ---------------------------------------------------------------- 读取路径的完整性
#
# 2026-11-23 对抗性自查发现两处真缺陷，这里固化为回归测试：
#   ① 解释的读取路径不校验 content_sha256（被篡改的解释会被原样返回 200）；
#   ② 数据库层不保证 head 指向的解释属于同一条经历（外部写库可构造跨经历指针）。

def test_tampered_interpretation_rejected_on_read(client, conn):
    """篡改解释正文（哈希保持原值）后，三种读取路径都必须拒绝，而不是原样返回。"""
    exp = client.post("/observe", json={"content": "会被篡改解释的经历"}).json()
    created = client.post("/interpretations", json={"experience_id": exp["id"]}).json()

    conn.execute(
        "UPDATE interpretations SET content = '被篡改的解释' WHERE id = ?", (created["id"],)
    )

    single = client.get(f"/interpretations/{created['id']}")
    assert single.status_code == 500
    assert single.json()["error"] == "data_integrity_error"
    assert "被篡改的解释" not in single.text          # 不回显被篡改的内容

    listing = client.get(f"/experiences/{exp['id']}/interpretations")
    assert listing.status_code == 500

    current = client.get(f"/experiences/{exp['id']}/interpretation")
    assert current.status_code == 500


def test_head_cannot_point_across_experiences(client, conn):
    """v3 之后：跨经历指针在**数据库层**被复合外键拒绝。

    2A 审查时这里只能靠服务层兜底（DB 拦不住）；v3 的 C2 变更把它变成了硬约束。
    """
    import sqlite3

    a = client.post("/observe", json={"content": "经历 A"}).json()
    b = client.post("/observe", json={"content": "经历 B"}).json()

    # 直接插一条属于 B、但没有 head 的解释（API 不会产生这种行）
    orphan_id = repository.new_interpretation_id()
    conn.execute(
        "INSERT INTO interpretations (id, experience_id, experience_sha256, content, content_sha256,"
        " generator_kind, generator_version, generator_params, recorded_at)"
        " VALUES (?, ?, ?, ?, ?, 'manual', 'manual', '{}', ?)",
        (
            orphan_id,
            b["id"],
            repository.sha256_of("经历 B"),
            "属于 B 的解释",
            repository.sha256_of("属于 B 的解释"),
            repository.utc_now_str(),
        ),
    )

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO interpretation_heads (experience_id, interpretation_id, set_at)"
            " VALUES (?, ?, ?)",
            (a["id"], orphan_id, repository.utc_now_str()),
        )

    # 该经历仍然没有任何解释 → 当前解释是 404，而不是指向别人的
    assert client.get(f"/experiences/{a['id']}/interpretation").status_code == 404


@pytest.mark.static
def test_service_still_guards_cross_experience_head():
    """即使 DB 拦住了，服务层的兜底校验也要保留（纵深防御）。"""
    from yisheng.errors import DataIntegrityError
    from yisheng.services import interpretation_service

    with pytest.raises(DataIntegrityError):
        interpretation_service._assert_head_belongs_to(  # noqa: SLF001
            {"sequence": 1, "id": "x", "experience_id": "B"},
            "A",
        )


def test_empty_generator_params_normalized_to_empty_object(client):
    """空字符串参数与不传参数应落到同一个值，避免出现 "" 和 "{}" 两种"没有参数"。"""
    exp = client.post("/observe", json={"content": "参数归一化"}).json()
    created = client.post(
        "/interpretations",
        json={
            "experience_id": exp["id"],
            "generator_kind": "manual",
            "content": "人工解释",
            "generator_params": "",
        },
    ).json()
    assert client.get(f"/interpretations/{created['id']}").json()["generator_params"] == "{}"


def test_concurrent_interpretations_do_not_lose_versions(client, conn):
    """10 线程并发写解释：全部成功，版本数与 head 历史长度一致（不丢版本）。"""
    import threading

    exp = client.post("/observe", json={"content": "并发解释的经历"}).json()
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            r = client.post("/interpretations", json={"experience_id": exp["id"]})
            assert r.status_code == 201, r.text[:120]
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"{len(errors)} 个并发写入失败: {errors[:2]}"
    versions = repository.count_interpretations(conn, exp["id"])
    heads = repository.list_head_history(conn, exp["id"])
    assert versions == 10
    assert len(heads) == 10
    page = client.get(f"/experiences/{exp['id']}/interpretations?limit=100").json()
    assert len(page["items"]) == 10
    assert page["current_interpretation_id"] == heads[-1]["interpretation_id"]
