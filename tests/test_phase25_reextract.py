"""P2.5 离线再提取的验收测试。

对应 `docs/architecture/07-WalkingSkeleton.md` 之后的 P2.5 边界：
* 分段重读，窗口互不覆盖（除 100 字重叠）；
* 每段写新解释（``input_range`` 标明），旧版本保留；
* 读路径跨版本取事实（"Head 不是唯一事实来源"）；
* **不改**任何表结构 / 端点 / head 语义（无合并版，见 FutureResearch F7）。
"""

from __future__ import annotations

import json

import pytest

from yisheng import config, worker
from yisheng.db import repository
from yisheng.db.connection import connect
from yisheng.llm.provider import LLMRequest, LLMResult, ProviderCapabilities
from yisheng.services import coverage, interpretation_service, read_service, reextract
from yisheng.system import queue, store

LONG_TEXT = "".join(f"第{i:02d}段：今天在笔记本上记录了第{i:02d}条观察，内容与编号一致。" for i in range(120))


class SliceFakeProvider:
    """把收到的原文切片里最后一句当作引文，产出合法的 interp-1。"""

    name = "slice-fake"
    model = "slice-fake"
    capabilities = ProviderCapabilities(
        is_local=True, max_input_chars=10_000, supports_json_mode=True, model_digest_kind="none"
    )

    def __init__(self) -> None:
        self.calls: list[str] = []

    def generate(self, request: LLMRequest) -> LLMResult:
        text = request.user or ""
        start = text.find("<<<EXPERIENCE>>>")
        end = text.find("<<<END_EXPERIENCE>>>")
        body = text[start + len("<<<EXPERIENCE>>>") : end].strip() if start >= 0 and end > start else text
        self.calls.append(body)
        sentence = body.split("。")[0][:30]
        payload = {
            "schema": "interp-1",
            "facts": [{"text": sentence, "quotes": [sentence]}],
            "unknowns": [],
        }
        return LLMResult(text=json.dumps(payload, ensure_ascii=False), model="slice-fake", provider="slice-fake", latency_ms=1)

    def describe(self) -> dict:
        return {"model_digest": "fake", "runtime": "test"}


@pytest.fixture()
def fake_provider(monkeypatch):
    provider = SliceFakeProvider()
    monkeypatch.setattr(interpretation_service, "build_default_provider", lambda: provider)
    monkeypatch.setattr(config, "LLM_ENABLE_REMOTE", True, raising=False)
    return provider


def _window_len() -> int:
    return max(200, int(config.LLM_INPUT_CHAR_LIMIT))


def test_plan_windows_covers_long_text_with_overlap(client, db_path):
    experience_id = client.post("/observe", json={"content": LONG_TEXT}).json()["id"]
    conn = connect()
    try:
        windows = reextract.plan_windows(conn, experience_id)
        assert windows, "长文必须有待处理窗口"
        assert windows[0][0] == 0
        assert windows[-1][1] == len(LONG_TEXT)
        # 相邻窗口重叠正好 100 字
        for (_, prev_end), (next_start, _) in zip(windows, windows[1:]):
            assert prev_end - next_start == reextract.REEXTRACT_OVERLAP_CHARS
    finally:
        conn.close()


def test_reextract_reaches_full_coverage(client, db_path, fake_provider):
    experience_id = client.post("/observe", json={"content": LONG_TEXT}).json()["id"]
    conn = connect()
    sysconn = store.connect()
    try:
        # 先用一次普通解释覆盖第一段
        interpretation_service.create_interpretation(conn, experience_id=experience_id, generator_kind="llm")
        before = coverage.coverage(conn, experience_id)
        assert 0 < before["coverage_textual"] < 1

        summary = reextract.enqueue_all(conn, sysconn, max_windows_per_experience=10)
        assert summary["tasks"] >= 1
    finally:
        conn.close()
        sysconn.close()

    stats = worker.run_once(generator_kind="rule")
    assert stats["failed"] == 0

    conn = connect()
    try:
        after = coverage.coverage(conn, experience_id)
        assert after["coverage_textual"] == 1.0
        assert after["versions"] >= 2
        # 每一份解释都必须带 input_range（否则覆盖率无法计算）
        assert after["versions_without_range"] == 0
    finally:
        conn.close()


def test_reextract_keeps_old_versions(client, db_path, fake_provider):
    experience_id = client.post("/observe", json={"content": LONG_TEXT}).json()["id"]
    conn = connect()
    try:
        first = interpretation_service.create_interpretation(
            conn, experience_id=experience_id, generator_kind="llm"
        )
    finally:
        conn.close()

    sysconn = store.connect()
    conn = connect()
    try:
        reextract.enqueue_all(conn, sysconn, max_windows_per_experience=10)
    finally:
        conn.close()
        sysconn.close()
    worker.run_once(generator_kind="rule")

    conn = connect()
    try:
        ids = {
            row["id"]
            for row in conn.execute(
                "SELECT id FROM interpretations WHERE experience_id=?", (experience_id,)
            ).fetchall()
        }
        assert first["id"] in ids          # 旧版本仍在
        assert len(ids) >= 2
    finally:
        conn.close()


def test_read_path_unions_fragments(client, db_path):
    """两段不同区间的解释，必须都能被引用（head 不是唯一来源）。"""
    text = "甲" * 30 + "在书房读完了三体第二部。" + "乙" * 30 + "傍晚去河边散步看到了白鹭。"
    experience_id = client.post("/observe", json={"content": text}).json()["id"]
    conn = connect()
    try:
        def manual(quote: str) -> str:
            start = text.index(quote)
            return json.dumps(
                {
                    "schema": "interp-1",
                    "facts": [{"text": quote, "evidence": [{"start": start, "end": start + len(quote), "quote": quote}]}],
                    "unknowns": [],
                },
                ensure_ascii=False,
            )

        interpretation_service.create_interpretation(
            conn, experience_id=experience_id, generator_kind="manual",
            content=manual("在书房读完了三体第二部。"), server_meta={"input_range": [30, 42]},
        )
        interpretation_service.create_interpretation(
            conn, experience_id=experience_id, generator_kind="manual",
            content=manual("傍晚去河边散步看到了白鹭。"), server_meta={"input_range": [72, 85]},
        )

        result = read_service.ask(conn, "三体 白鹭")
        assert result["unanswerable"] is False, result
        quotes = {citation["quote"] for citation in result["citations"]}
        assert "在书房读完了三体第二部。" in quotes
        assert "傍晚去河边散步看到了白鹭。" in quotes
    finally:
        conn.close()


def test_reextract_never_touches_main_schema(client, db_path, fake_provider):
    """P2.5 不得改变主库结构（4 张表）。"""
    experience_id = client.post("/observe", json={"content": LONG_TEXT}).json()["id"]
    conn = connect()
    try:
        interpretation_service.create_interpretation(conn, experience_id=experience_id, generator_kind="llm")
        tables = set(repository.list_user_tables(conn))
        assert tables == {"experiences", "schema_version", "interpretations", "interpretation_heads"}
        assert repository.list_non_table_objects(conn) == []
    finally:
        conn.close()
