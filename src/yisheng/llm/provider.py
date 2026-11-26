"""Provider 契约与**注册表**：换模型只换一个 Provider，不动其它任何东西。

设计原则（2026-11-26 按"未来要能接别的模型"收紧）：

1. **接口只有四个成员**：``name`` / ``capabilities`` / ``generate`` / ``describe``。
   接口越小越好换。
2. **能力要声明**，而不是让调用方猜：是否本地、输入上限、是否支持 JSON 模式。
   服务端据此调整输入窗口，而不是把 2000 字硬编码给所有模型。
3. **数据出境必须显式放行**：``capabilities.is_local=False`` 的 Provider 默认被拒，
   必须设 ``YISHENG_LLM_ALLOW_REMOTE=1`` 才可用，且出境事实会写进 ``generator_meta``。
4. **可插拔**：内置 ``local-http``；第三方通过 ``register_provider()`` 或
   entry point ``yisheng.llm_providers`` 注册，无需改本仓库代码。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, runtime_checkable

ENTRY_POINT_GROUP = "yisheng.llm_providers"


@dataclass(frozen=True)
class LLMRequest:
    """一次生成请求（纯数据，不含任何 I/O 语义）。"""

    system: str
    user: str
    max_tokens: int
    temperature: float


@dataclass(frozen=True)
class LLMResult:
    """一次生成结果。``text`` 是模型原始输出（未解析）。"""

    text: str
    model: str
    provider: str
    latency_ms: int
    usage: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ProviderCapabilities:
    """Provider 自述的能力。服务端据此调整行为，而不是假设所有模型一样。

    * ``is_local``：数据是否留在本机。``False`` 必须显式放行（见模块文档第 3 条）。
    * ``max_input_chars``：单次输入上限（字符）。``None`` 表示由服务端窗口控制。
    * ``supports_json_mode``：是否支持强 JSON 约束（仅为将来留口，当前不启用）。
    * ``model_digest_kind``：指纹来源——本地权重是 ``"file"``，远端 API 只能是 ``"remote"`` 或 ``None``。
    """

    is_local: bool = True
    max_input_chars: int | None = None
    supports_json_mode: bool = False
    model_digest_kind: str | None = None
    notes: str = ""


@runtime_checkable
class LLMProvider(Protocol):
    """统一入口。实现者只需保证 ``generate``；``describe`` 缺省可返回空字典。"""

    name: str
    capabilities: ProviderCapabilities

    def generate(self, request: LLMRequest) -> LLMResult:  # pragma: no cover - 协议声明
        ...

    def describe(self) -> dict[str, Any]:  # pragma: no cover - 协议声明
        ...


ProviderFactory = Callable[[], "LLMProvider | None"]

_FACTORIES: dict[str, ProviderFactory] = {}
_CACHE: dict[str, LLMProvider] = {}


def register_provider(name: str, factory: ProviderFactory) -> None:
    """注册一个 Provider 工厂。重复注册以最后一次为准（便于测试覆盖）。"""
    _FACTORIES[name] = factory
    _CACHE.pop(name, None)


def available_providers() -> list[str]:
    """内置 + 入口点注册的全部 Provider 名称。"""
    names = set(_FACTORIES)
    for entry_point in _entry_points():
        names.add(entry_point.name)
    return sorted(names)


def reset_provider_cache() -> None:
    """清掉进程内缓存（测试用）。"""
    _CACHE.clear()


def _entry_points() -> list[Any]:
    try:
        from importlib.metadata import entry_points
    except ImportError:  # pragma: no cover
        return []
    try:
        found = entry_points()
        selected = found.select(group=ENTRY_POINT_GROUP) if hasattr(found, "select") else found.get(ENTRY_POINT_GROUP, [])
        return list(selected)
    except Exception:  # pragma: no cover - 入口点损坏不应拖垮主流程
        return []


def _load_from_entry_point(name: str) -> ProviderFactory | None:
    for entry_point in _entry_points():
        if entry_point.name != name:
            continue
        try:
            loaded = entry_point.load()
        except Exception:  # pragma: no cover
            return None
        return loaded if callable(loaded) else None
    return None


def _local_http_factory() -> "LLMProvider | None":
    from .. import config
    from .local_http import LocalHTTPProvider

    if not config.LLM_MODEL_NAME:
        return None
    return LocalHTTPProvider(
        base_url=config.LLM_BASE_URL,
        model=config.LLM_MODEL_NAME,
        timeout=config.LLM_TIMEOUT_SECONDS,
        model_path=config.LLM_MODEL_PATH or None,
    )


register_provider("local-http", _local_http_factory)


def _enforce_egress_policy(provider: LLMProvider, key: str) -> None:
    """非本地 Provider 必须显式放行，否则拒绝——这是"经历不出本机"的技术落点。"""
    from .. import config
    from ..errors import ModelUnavailableError

    capabilities = getattr(provider, "capabilities", None)
    is_local = bool(getattr(capabilities, "is_local", True))
    if is_local or config.LLM_ALLOW_REMOTE:
        return
    raise ModelUnavailableError(
        f"Provider {key!r} 声明 is_local=False（数据会离开本机），"
        "当前未开启 YISHENG_LLM_ALLOW_REMOTE=1，已拒绝。"
    )


def build_provider(name: str | None = None) -> "LLMProvider | None":
    """按名字构造 Provider（进程内缓存）；未启用/未配置时返回 ``None``。

    缓存原因：Provider 可能持有模型指纹（要对 4 GB 权重做 sha256），
    每次请求都新建等于每次解释都重读一遍权重。
    """
    from .. import config
    from ..errors import ModelUnavailableError

    if not config.LLM_ENABLED:
        return None

    key = name or config.LLM_PROVIDER
    cached = _CACHE.get(key)
    if cached is not None:
        _enforce_egress_policy(cached, key)
        return cached

    factory = _FACTORIES.get(key) or _load_from_entry_point(key)
    if factory is None:
        raise ModelUnavailableError(
            f"未知的 LLM Provider：{key!r}。可用：{', '.join(available_providers()) or '（无）'}"
        )

    provider = factory()
    if provider is None:
        return None
    _enforce_egress_policy(provider, key)
    _CACHE[key] = provider
    return provider


def build_default_provider() -> "LLMProvider | None":
    """配置里指定的默认 Provider（``YISHENG_LLM_PROVIDER``，缺省 ``local-http``）。"""
    from .. import config

    return build_provider(config.LLM_PROVIDER)


__all__ = [
    "ENTRY_POINT_GROUP",
    "LLMProvider",
    "LLMRequest",
    "LLMResult",
    "ProviderCapabilities",
    "available_providers",
    "build_default_provider",
    "build_provider",
    "register_provider",
    "reset_provider_cache",
]
