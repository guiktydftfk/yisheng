"""本地 LLM 接入层（模型到位前的准备）。

本包的边界：

  * **不依赖任何第三方库**：只用标准库（``urllib``）访问本地 HTTP 推理服务，
    因此不需要为了"接模型"先装 torch / transformers。
  * **与具体模型解耦**：:class:`LLMProvider` 只要求 ``generate(request) -> LLMResult``；
    llama.cpp、ollama、或将来别的运行时，都只需要实现这一个方法。
  * **只允许回环地址**：这是"经历不出本机"这条承诺的技术落点（见 :mod:`yisheng.llm.local_http`）。
  * **失败语义固定**：连不上 → ``503``；超时 → ``504``；输出不合 schema → ``500``。
    三种情况都**不会写入任何数据**。
"""

from __future__ import annotations

from .provider import LLMProvider, LLMRequest, LLMResult, build_default_provider
from .schema_v1 import SCHEMA_ID, normalize, parse_json_object

__all__ = [
    "LLMProvider",
    "LLMRequest",
    "LLMResult",
    "SCHEMA_ID",
    "build_default_provider",
    "normalize",
    "parse_json_object",
]
