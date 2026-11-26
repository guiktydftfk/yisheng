"""可插拔 Provider 的测试（2026-11-26"未来要能接别的模型"）。

验证四件事：
  1. 注册表能注册/查找/列出 Provider；
  2. 未知 Provider 给出明确的可执行错误（而不是静默失败）；
  3. 声明 `is_local=False` 的 Provider **默认被拒**，必须显式放行；
  4. 能力声明（max_input_chars）真的会收窄输入窗口。
"""

from __future__ import annotations

import json

import pytest

from yisheng import config
from yisheng.errors import ModelUnavailableError
from yisheng.llm import provider as provider_module
from yisheng.llm.provider import (
    LLMRequest,
    LLMResult,
    ProviderCapabilities,
    available_providers,
    build_provider,
    register_provider,
    reset_provider_cache,
)


class StubProvider:
    """最简 Provider：不联网，返回固定文本。"""

    name = "stub"

    def __init__(self, text: str = "{}", is_local: bool = True, max_input_chars: int | None = None) -> None:
        self._text = text
        self.capabilities = ProviderCapabilities(
            is_local=is_local, max_input_chars=max_input_chars, model_digest_kind="remote"
        )
        self.last_request: LLMRequest | None = None

    def generate(self, request: LLMRequest) -> LLMResult:
        self.last_request = request
        return LLMResult(text=self._text, model="stub-1", provider=self.name, latency_ms=1, usage={})

    def describe(self) -> dict:
        return {"model_digest": None, "runtime": "stub/0.1"}


@pytest.fixture(autouse=True)
def _clean_registry():
    reset_provider_cache()
    yield
    reset_provider_cache()


def test_builtin_local_http_is_registered():
    assert "local-http" in available_providers()


def test_register_and_build_custom_provider(monkeypatch):
    monkeypatch.setattr(config, "LLM_ENABLED", True)
    stub = StubProvider()
    register_provider("stub", lambda: stub)
    assert build_provider("stub") is stub
    assert "stub" in available_providers()


def test_unknown_provider_is_explicit_error(monkeypatch):
    monkeypatch.setattr(config, "LLM_ENABLED", True)
    with pytest.raises(ModelUnavailableError, match="未知的 LLM Provider"):
        build_provider("no-such-provider")


def test_disabled_llm_returns_none(monkeypatch):
    monkeypatch.setattr(config, "LLM_ENABLED", False)
    assert build_provider("stub") is None


def test_remote_provider_is_blocked_by_default(monkeypatch):
    """声明 is_local=False 的 Provider 默认拒绝——数据不出本机不能靠自觉。"""
    monkeypatch.setattr(config, "LLM_ENABLED", True)
    monkeypatch.setattr(config, "LLM_ALLOW_REMOTE", False)
    register_provider("remote-stub", lambda: StubProvider(is_local=False))
    with pytest.raises(ModelUnavailableError, match="ALLOW_REMOTE"):
        build_provider("remote-stub")


def test_remote_provider_allowed_when_explicitly_enabled(monkeypatch):
    monkeypatch.setattr(config, "LLM_ENABLED", True)
    monkeypatch.setattr(config, "LLM_ALLOW_REMOTE", True)
    stub = StubProvider(is_local=False)
    register_provider("remote-stub", lambda: stub)
    assert build_provider("remote-stub") is stub


def test_provider_is_cached(monkeypatch):
    monkeypatch.setattr(config, "LLM_ENABLED", True)
    calls = {"n": 0}

    def factory():
        calls["n"] += 1
        return StubProvider()

    register_provider("cached-stub", factory)
    first = build_provider("cached-stub")
    second = build_provider("cached-stub")
    assert first is second
    assert calls["n"] == 1


def test_entry_point_provider_is_discovered(monkeypatch):
    """第三方插件通过 entry point `yisheng.llm_providers` 注册，不改本仓库代码。"""
    stub = StubProvider()

    class FakeEntryPoint:
        name = "plugin-stub"

        @staticmethod
        def load():
            return lambda: stub

    monkeypatch.setattr(config, "LLM_ENABLED", True)
    monkeypatch.setattr(provider_module, "_entry_points", lambda: [FakeEntryPoint()])
    assert "plugin-stub" in available_providers()
    assert build_provider("plugin-stub") is stub


def test_capabilities_narrow_the_input_window(client, conn, monkeypatch):
    """Provider 声明 max_input_chars=100 → 服务端窗口收到 100，而不是 2000。"""
    from yisheng.services import interpretation_service

    long_text = "甲" * 300 + "。" 
    stub = StubProvider(
        text=json.dumps({"schema": "interp-1", "facts": [{"text": "甲", "quotes": ["甲" * 120]}], "unknowns": []}, ensure_ascii=False),
        max_input_chars=100,
    )
    monkeypatch.setattr(interpretation_service, "build_default_provider", lambda: stub)

    exp = client.post("/observe", json={"content": long_text}).json()
    r = client.post("/interpretations", json={"experience_id": exp["id"], "generator_kind": "llm"})
    # 引文在第 120 个字符之后 → 超出 100 字窗口 → 丢弃 → 剩余为 0 → 拒绝
    assert r.status_code == 500
    assert stub.last_request is not None
    assert "甲" * 120 not in stub.last_request.user


def test_meta_records_provider_and_egress(client, conn, monkeypatch):
    from yisheng.services import interpretation_service

    stub = StubProvider(
        text=json.dumps(
            {"schema": "interp-1", "facts": [{"text": "聊到鲸歌", "quotes": ["晚上和朋友聊到鲸歌"]}], "unknowns": []},
            ensure_ascii=False,
        )
    )
    monkeypatch.setattr(interpretation_service, "build_default_provider", lambda: stub)
    exp = client.post("/observe", json={"content": "2026-11-20 晚上和朋友聊到鲸歌，他说 52 赫兹那头鲸很孤独。"}).json()
    r = client.post("/interpretations", json={"experience_id": exp["id"], "generator_kind": "llm"})
    assert r.status_code == 201, r.text

    meta = json.loads(client.get(f"/interpretations/{r.json()['id']}").json()["generator_meta"])
    assert meta["provider_name"] == "stub"
    assert meta["data_egress"] == "local"
    assert meta["input_limit"] == config.LLM_INPUT_CHAR_LIMIT
