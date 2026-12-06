"""P3 答案生成测试：模型只能用证据包，且每条断言必须有合法引用。"""

from __future__ import annotations

import json

import pytest

from yisheng.llm.provider import LLMRequest, LLMResult
from yisheng.services import answer_service, read_service


class ClaimProvider:
    """按预设返回 claims 的假模型。"""

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls: list[str] = []

    def generate(self, request: LLMRequest) -> LLMResult:
        self.calls.append(request.user)
        return LLMResult(
            text=json.dumps(self.payload, ensure_ascii=False),
            model="claim-fake",
            provider="claim-fake",
            latency_ms=1,
        )


def _seed(client, text: str, quote: str) -> str:
    experience_id = client.post("/observe", json={"content": text}).json()["id"]
    start = text.index(quote)
    payload = {
        "schema": "interp-1",
        "facts": [{"text": quote, "evidence": [{"start": start, "end": start + len(quote), "quote": quote}]}],
        "unknowns": [],
    }
    client.post(
        "/interpretations",
        json={"experience_id": experience_id, "generator_kind": "manual", "content": json.dumps(payload, ensure_ascii=False)},
    )
    return experience_id


def test_llm_mode_returns_cited_claims(client, conn):
    _seed(client, "昨天晚上十点我在书房读完了三体第二部。", "昨天晚上十点我在书房读完了三体第二部")
    provider = ClaimProvider({"claims": [{"text": "你昨晚在读三体", "evidence": [1]}]})

    result = read_service.ask(conn, "三体", provider=provider, mode="llm")
    assert result["mode"] == "llm"
    assert result["unanswerable"] is False
    assert result["claims"][0]["evidence"] == [1]
    assert "[1]" in result["answer"]


def test_claim_without_valid_evidence_is_dropped(client, conn):
    _seed(client, "今天下午在整理书架。", "今天下午在整理书架")
    provider = ClaimProvider(
        {
            "claims": [
                {"text": "这句没有引用", "evidence": []},
                {"text": "这句引用了不存在的编号", "evidence": [99]},
                {"text": "书架被整理了", "evidence": [1]},
            ]
        }
    )
    result = read_service.ask(conn, "书架", provider=provider, mode="llm")
    assert [c["text"] for c in result["claims"]] == ["书架被整理了"]


def test_all_claims_invalid_falls_back_to_template(client, conn):
    _seed(client, "傍晚在河边散步。", "傍晚在河边散步")
    provider = ClaimProvider({"claims": [{"text": "无引用", "evidence": []}]})
    result = read_service.ask(conn, "散步", provider=provider, mode="llm")
    assert result["mode"] == "template"
    assert "「" in result["answer"]


def test_provider_failure_falls_back_to_template(client, conn):
    _seed(client, "上午去了一趟银行。", "上午去了一趟银行")

    class Boom:
        def generate(self, request):  # noqa: ANN001
            raise RuntimeError("model down")

    result = read_service.ask(conn, "银行", provider=Boom(), mode="llm")
    assert result["mode"] == "template"
    assert result["unanswerable"] is False


def test_default_mode_is_template(client, conn):
    _seed(client, "中午吃了牛肉面。", "中午吃了牛肉面")
    provider = ClaimProvider({"claims": [{"text": "吃了面", "evidence": [1]}]})
    result = read_service.ask(conn, "牛肉面", provider=provider)
    assert result["mode"] == "template"


def test_prompt_contains_only_evidence_not_full_text(client, conn):
    _seed(client, "上周三去菜市场买了西红柿和鸡蛋。", "上周三去菜市场买了西红柿和鸡蛋")
    provider = ClaimProvider({"claims": [{"text": "买了菜", "evidence": [1]}]})
    read_service.ask(conn, "菜市场", provider=provider, mode="llm")
    assert provider.calls, "应该调用过模型"
    prompt = provider.calls[0]
    assert "上周三去菜市场买了西红柿和鸡蛋" in prompt   # 引文在
    assert "证据（编号" in prompt
