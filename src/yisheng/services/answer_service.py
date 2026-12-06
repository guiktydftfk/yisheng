"""答案生成（P3 第③段）：用证据包组织语言，**每句必须带引用**。

约束（比提示词更强，靠代码兜底）：

1. 模型只能看到证据包（编号 + 引文），看不到原文全文；
2. 输出是结构化 JSON：``{"claims": [{"text": "...", "evidence": [1, 2]}]}``；
3. 每条 claim 的 evidence 编号必须真实存在；引用不到的直接丢弃；
4. 全部被丢弃 → 回退到模板回答（**不输出无出处的话**）。

这样即便模型"想说点自己的知识"，也会因为没有引用编号而被过滤掉。
"""

from __future__ import annotations

import json
from typing import Any

from .. import config
from ..llm.provider import LLMRequest

SYSTEM = (
    "你只能依据给定的证据回答。凡是没有证据支撑的内容一律不要写。"
    "只输出 JSON，不要解释。"
)

TEMPLATE = """根据下面的证据回答问题：{query}

证据（编号 : 原文引文）：
{evidence}

要求：
1. 只使用上面的证据，不要使用你自己的知识；
2. 每条断言必须标注它依据的证据编号（可多个）；
3. 证据不足时，claims 返回空数组；
4. 输出 JSON：{{"claims": [{{"text": "...", "evidence": [1, 2]}}]}}
"""


def _parse_claims(raw: str) -> list[dict[str, Any]]:
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        return []
    try:
        payload = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return []
    claims = payload.get("claims")
    return claims if isinstance(claims, list) else []


def generate_claims(
    provider: Any, *, query: str, citations: list[dict[str, Any]], max_claims: int | None = None
) -> list[dict[str, Any]]:
    """调用模型产出 claims；返回**已校验**的 claims（evidence 编号合法）。"""
    if provider is None or not citations:
        return []

    limit = max_claims if max_claims is not None else config.ASK_MAX_CLAIMS
    lines = []
    for index, citation in enumerate(citations, 1):
        quote = str(citation.get("quote", "")).replace("\n", " ")[:120]
        lines.append(f"{index} : {quote}")
    prompt = TEMPLATE.format(query=query, evidence="\n".join(lines))

    try:
        result = provider.generate(
            LLMRequest(system=SYSTEM, user=prompt, max_tokens=600, temperature=0.0)
        )
    except Exception:  # noqa: BLE001 - 生成失败就走模板
        return []

    verified: list[dict[str, Any]] = []
    for claim in _parse_claims(result.text)[:limit]:
        if not isinstance(claim, dict):
            continue
        text = str(claim.get("text") or "").strip()
        refs = claim.get("evidence")
        if not text or not isinstance(refs, list):
            continue
        valid = [int(r) for r in refs if isinstance(r, int) and 1 <= r <= len(citations)]
        if not valid:
            continue
        verified.append({"text": text, "evidence": valid})
    return verified


def render_claims(claims: list[dict[str, Any]], citations: list[dict[str, Any]]) -> str:
    """把 claims 拼成答案，句尾标引用编号。"""
    parts = []
    for claim in claims:
        marks = "".join(f"[{index}]" for index in claim["evidence"])
        parts.append(f"{claim['text']}{marks}")
    return "；".join(parts)


__all__ = ["generate_claims", "render_claims"]
