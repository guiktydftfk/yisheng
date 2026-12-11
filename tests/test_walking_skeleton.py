"""Walking Skeleton 的验收测试（W1–W9）。

对应 `docs/architecture/07-WalkingSkeleton.md` §六。
全部使用 ``rule`` / ``manual`` 生成器，不依赖模型，因此可在 CI 中跑。
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from yisheng import config, worker
from yisheng.db import repository
from yisheng.db.connection import connect
from yisheng.services import coverage, read_service, status_service
from yisheng.system import events, queue, store


def _observe(client, content: str) -> str:
    response = client.post("/observe", json={"content": content})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _interp_payload(text: str, quote: str) -> str:
    start = text.index(quote)
    return json.dumps(
        {
            "schema": "interp-1",
            "facts": [
                {
                    "text": quote,
                    "evidence": [{"start": start, "end": start + len(quote), "quote": quote}],
                }
            ],
            "unknowns": [],
        },
        ensure_ascii=False,
    )


# ---------------------------------------------------------------- W1 批量跑完

def test_w1_batch_all_done(client, db_path):
    ids = [_observe(client, f"第{i}条经历：今天在测试队列。") for i in range(20)]
    sysconn = store.connect()
    try:
        for experience_id in ids:
            queue.enqueue(sysconn, kind="interpret", target_id=experience_id)
        stats = worker.run_once(generator_kind="rule")
        assert stats["done"] == 20
        assert stats["counts"]["done"] == 20
        assert stats["counts"]["queued"] == 0
    finally:
        sysconn.close()

    conn = connect()
    try:
        for experience_id in ids:
            row = repository.get_experience(conn, experience_id)
            assert row is not None
            stats = coverage.coverage(conn, experience_id)
            assert stats["coverage_textual"] == 1.0
    finally:
        conn.close()


# ---------------------------------------------------------------- W2 崩溃续跑

def test_w2_lease_is_reclaimed_after_crash(client, db_path, monkeypatch):
    experience_id = _observe(client, "这条经历用于验证租约回收。")
    sysconn = store.connect()
    try:
        task_id, _ = queue.enqueue(sysconn, kind="interpret", target_id=experience_id)
        leased = queue.lease_next(sysconn)
        assert leased is not None and leased["status"] == "queued"  # 返回的是租约前快照
        # 模拟 worker 崩溃：租约已过期
        sysconn.execute("UPDATE tasks SET lease_until='2000-01-01T00:00:00+00:00' WHERE id=?", (task_id,))

        stats = worker.run_once(generator_kind="rule")
        assert stats["reclaimed"] == 1   # 过期租约被回收
        assert stats["done"] == 1
    finally:
        sysconn.close()

    conn = connect()
    try:
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM interpretations WHERE experience_id=?", (experience_id,)
        ).fetchone()["n"]
        assert count == 1                # 没有重复生成
    finally:
        conn.close()


# ---------------------------------------------------------------- W3 死信

def test_w3_failed_task_becomes_dead_and_is_visible(client, db_path):
    sysconn = store.connect()
    try:
        # 指向一个不存在的经历 → 每次执行都会失败
        task_id, _ = queue.enqueue(sysconn, kind="interpret", target_id="00000000-0000-0000-0000-000000000000")
        for _ in range(config.WORKER_MAX_ATTEMPTS):
            worker.run_once(limit=1, generator_kind="rule")

        row = sysconn.execute("SELECT status, attempts, last_error FROM tasks WHERE id=?", (task_id,)).fetchone()
        assert row["status"] == "dead"
        assert row["attempts"] == config.WORKER_MAX_ATTEMPTS
        assert row["last_error"]

        backlog = queue.backlog(sysconn)
        assert backlog["counts"]["dead"] == 1
        assert any(item["id"] == task_id for item in backlog["failed"])
    finally:
        sysconn.close()


# ---------------------------------------------------------------- W4 覆盖率

def test_w4_textual_coverage_is_correct(client, db_path):
    content = "甲" * 100
    experience_id = _observe(client, content)
    conn = connect()
    try:
        # 直接写两份覆盖不同区间的解释（模拟分段）
        from yisheng.services import interpretation_service

        manual = json.dumps({"schema": "interp-1", "facts": [], "unknowns": ["信息不足：测试"]}, ensure_ascii=False)
        interpretation_service.create_interpretation(
            conn, experience_id=experience_id, generator_kind="manual", content=manual,
            server_meta={"input_range": [0, 60]},
        )
        stats = coverage.coverage(conn, experience_id)
        assert stats["processed_chars"] == 60
        assert stats["coverage_textual"] == 0.6

        interpretation_service.create_interpretation(
            conn, experience_id=experience_id, generator_kind="manual", content=manual,
            server_meta={"input_range": [50, 100]},
        )
        stats = coverage.coverage(conn, experience_id)
        assert stats["processed_chars"] == 100        # 重叠区间只算一次
        assert stats["coverage_textual"] == 1.0
    finally:
        conn.close()


# ---------------------------------------------------------------- W5 语义覆盖率不撒谎

def test_w5_semantic_coverage_is_not_faked(client, db_path):
    experience_id = _observe(client, "语义覆盖率不允许编造。")
    worker.run_once(generator_kind="rule")
    conn = connect()
    try:
        stats = coverage.coverage(conn, experience_id)
        assert stats["coverage_semantic"] is None
        assert stats["semantic_status"] == "not_available"
    finally:
        conn.close()


# ---------------------------------------------------------------- W6 回答必有出处

def test_w6_answer_citations_are_verbatim(client, db_path):
    text = "昨天晚上十点我在书房读完了三体第二部。"
    experience_id = _observe(client, text)
    sysconn = store.connect()
    try:
        queue.enqueue(sysconn, kind="interpret", target_id=experience_id,
                      payload={"content": _interp_payload(text, "昨天晚上十点我在书房读完了三体第二部")})
        worker.run_once(generator_kind="rule")
    finally:
        sysconn.close()

    conn = connect()
    try:
        result = read_service.ask(conn, "三体")
        assert result["unanswerable"] is False
        assert result["citations"], result
        row = repository.get_experience(conn, experience_id)
        for citation in result["citations"]:
            start, end = citation["span"]
            assert row["content"][start:end] == citation["quote"]
    finally:
        conn.close()


# ---------------------------------------------------------------- W7 无出处则拒答

def test_w7_unrelated_question_is_unanswerable(client, db_path):
    _observe(client, "今天下午在整理书架。")
    worker.run_once(generator_kind="rule")
    conn = connect()
    try:
        result = read_service.ask(conn, "量子计算机的退相干时间")
        assert result["unanswerable"] is True
        assert result["reason"] == "no_evidence"
        assert result["citations"] == []
    finally:
        conn.close()


# ---------------------------------------------------------------- W8 旧契约不变

def test_w8_observe_response_keys_unchanged(client, db_path):
    body = client.post("/observe", json={"content": "契约字段集不能变。"}).json()
    assert set(body) == {"id", "sequence", "recorded_at", "occurred_at"}


# ---------------------------------------------------------------- W9 片段不退场

def test_w9_fragment_interpretations_remain_queryable(client, db_path):
    text = "甲" * 40 + "乙" * 40
    experience_id = _observe(client, text)
    conn = connect()
    try:
        from yisheng.services import interpretation_service

        manual = json.dumps({"schema": "interp-1", "facts": [], "unknowns": ["信息不足：测试"]}, ensure_ascii=False)
        first = interpretation_service.create_interpretation(
            conn, experience_id=experience_id, generator_kind="manual", content=manual,
            server_meta={"input_range": [0, 40]},
        )
        second = interpretation_service.create_interpretation(
            conn, experience_id=experience_id, generator_kind="manual", content=manual,
            server_meta={"input_range": [40, 80]},
        )
        # head 指向最新，但两份都能查
        current = interpretation_service.get_current(conn, experience_id)
        assert current["id"] == second["id"]
        rows = conn.execute(
            "SELECT id FROM interpretations WHERE experience_id=? ORDER BY recorded_at", (experience_id,)
        ).fetchall()
        assert {row["id"] for row in rows} == {first["id"], second["id"]}
        stats = coverage.coverage(conn, experience_id)
        assert stats["versions"] == 2
    finally:
        conn.close()


# ---------------------------------------------------------------- 状态与事件

def test_status_separates_persisted_from_interpreted(client, db_path):
    experience_id = _observe(client, "刚写入还没解释。")
    sysconn = store.connect()
    conn = connect()
    try:
        pending = status_service.experience_status(conn, sysconn, experience_id)
        assert pending["experience"]["persisted"] is True
        assert pending["interpretation"]["status"] == "none"

        queue.enqueue(sysconn, kind="interpret", target_id=experience_id)
        worker.run_once(generator_kind="rule")
        done = status_service.experience_status(conn, sysconn, experience_id)
        assert done["interpretation"]["status"] == "done"
        assert done["interpretation"]["head_id"]
        assert done["interpretation"]["coverage_textual"] == 1.0
        assert done["interpretation"]["coverage_semantic"] is None
    finally:
        conn.close()
        sysconn.close()


def test_events_are_appended(client, db_path):
    experience_id = _observe(client, "事件要留痕。")
    sysconn = store.connect()
    try:
        queue.enqueue(sysconn, kind="interpret", target_id=experience_id)
        worker.run_once(generator_kind="rule")
        rows = events.recent(sysconn, limit=10, action="interpret.done")
        assert rows and rows[0]["target_id"] == experience_id
        assert rows[0]["outcome"] == "ok"
        assert json.loads(rows[0]["detail"])["interpretation_id"]
    finally:
        sysconn.close()


def test_backfill_enqueues_experiences_without_interpretation(client, db_path):
    ids = [_observe(client, f"待补解释 {i}") for i in range(3)]
    conn = connect()
    sysconn = store.connect()
    try:
        created = worker.enqueue_pending(conn, sysconn)
        assert created == len(ids)
        # 再跑一次不会重复入队（幂等）
        assert worker.enqueue_pending(conn, sysconn) == 0
    finally:
        conn.close()
        sysconn.close()

# ---------------------------------------------------------------- rule 形状也可引用

def test_rule_summary_is_citable(client, db_path):
    """方案 B：rule 解释只用于诊断，不进入证据包（即使 summary 能逐字定位）。"""
    text = "今天下午在整理书架，把旧杂志装进了纸箱。"
    experience_id = _observe(client, text)
    sysconn = store.connect()
    try:
        queue.enqueue(sysconn, kind="interpret", target_id=experience_id)
        worker.run_once(generator_kind="rule")
    finally:
        sysconn.close()

    conn = connect()
    try:
        result = read_service.ask(conn, "书架")
        assert result["unanswerable"] is True, result
        assert result["reason"] == "not_citable"
        assert result["citations"] == []
    finally:
        conn.close()
