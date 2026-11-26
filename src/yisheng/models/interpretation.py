"""Pydantic 模型（Phase 2）：解释的请求 / 响应形状。

三个字段策略（与经历一致）：
  * ``Interpretation``          —— 详情响应，含完整 ``content``
  * ``InterpretationSummary``   —— 列表响应的轻量条目，不含全文
  * ``InterpretationResponse``  —— 写入响应，只返回身份与时间

派生字段（不存库、每次读取时算）：
  * ``stale``       —— 生成时看到的原文哈希 ≠ 原文当前哈希
  * ``is_current``  —— 它是否是该经历"当前"的那条解释
  * ``superseded_by`` —— 取代它的那条解释（没有则为 null）
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .. import config


class InterpretRequest(BaseModel):
    """``POST /interpretations`` 的请求体。

    * ``generator_kind="rule"``：由内置规则生成，**不接受** ``content``；
    * ``generator_kind="manual"``：必须由调用方给出 ``content``；
    * ``generator_kind="llm"``：由本地模型生成（C1，2026-11-23 批准），同样**不接受** ``content``。

    ``generator_meta``（模型/采样/输入区间）是**服务端**写的，客户端不能提供 ——
    因此不在本模型里出现。
    """

    model_config = ConfigDict(extra="forbid")

    experience_id: str

    generator_kind: Literal["rule", "manual", "llm"] = "rule"

    # 仅 manual 使用；rule / llm 生成器会拒绝它。
    content: str | None = Field(None, max_length=config.MAX_INTERPRETATION_CHARS)

    # 原样存的审计信息（**调用方**提供的）：不解析、不校验内部结构（同 metadata 的规矩）。
    generator_params: str | None = Field(None, max_length=config.MAX_GENERATOR_PARAMS_CHARS)

    @model_validator(mode="after")
    def _kind_matches_content(self) -> InterpretRequest:
        if self.generator_kind == "manual":
            if self.content is None or not self.content.strip():
                raise ValueError("generator_kind=manual 时必须提供非空的 content")
        else:
            if self.content is not None:
                raise ValueError(
                    f"generator_kind={self.generator_kind} 时不能提供 content"
                    "（生成器不接受外来正文）"
                )
        return self


class InterpretationResponse(BaseModel):
    """``POST /interpretations`` 的 201 响应：只回身份，不回正文。"""

    id: str
    sequence: int
    experience_id: str
    recorded_at: str


class Interpretation(BaseModel):
    """一条解释的完整表示（详情 / 当前解释）。"""

    id: str
    sequence: int
    experience_id: str
    experience_sha256: str
    content: str
    content_sha256: str
    generator_kind: str
    generator_version: str
    generator_params: str      # 调用方提供的审计附注（原样）
    generator_meta: str        # 服务端记录的溯源（模型/采样/输入区间），v3
    recorded_at: str

    # 派生字段
    stale: bool
    is_current: bool
    superseded_by: str | None = None


class InterpretationSummary(BaseModel):
    """列表条目：轻量摘要，不含解释全文。"""

    id: str
    sequence: int
    experience_id: str
    recorded_at: str
    generator_kind: str
    generator_version: str
    content_length: int
    content_preview: str
    content_truncated: bool
    content_sha256: str
    stale: bool
    is_current: bool


class InterpretationPage(BaseModel):
    """``GET /experiences/{id}/interpretations`` 的响应。

    ``current_interpretation_id`` 让客户端不必再猜"哪条是当前"。
    """

    items: list[InterpretationSummary]
    next_cursor: str | None = None
    has_more: bool
    current_interpretation_id: str | None = None


__all__ = [
    "InterpretRequest",
    "Interpretation",
    "InterpretationPage",
    "InterpretationResponse",
    "InterpretationSummary",
]
