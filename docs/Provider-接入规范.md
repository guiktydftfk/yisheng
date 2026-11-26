# Provider 接入规范（换模型/接插件）

> **目的**：让"换一个模型"或"接一个第三方服务"不需要改业务代码、不需要改契约。
> **现状**：内置 `local-http`（OpenAI 兼容的本地推理服务）；第三方可通过注册表或 entry point 接入。

---

## 一、接口只有四个成员

```python
class LLMProvider(Protocol):
    name: str                    # Provider 名（写进 generator_meta.provider_name）
    capabilities: ProviderCapabilities
    def generate(self, request: LLMRequest) -> LLMResult: ...
    def describe(self) -> dict:  # {"model_digest": str|None, "runtime": str}
        ...
```

**不加**：streaming、embedding、多轮对话、工具调用。接口越小越好换；
真需要时再加，并同步升级 `LLMRequest` 的版本，而不是让每个 Provider 各写一套。

---

## 二、能力必须自述，不能让人猜

```python
@dataclass(frozen=True)
class ProviderCapabilities:
    is_local: bool = True          # 数据是否留在本机
    max_input_chars: int | None = None   # 单次输入上限；None = 由服务端窗口控制
    supports_json_mode: bool = False     # 是否支持强 JSON 约束（当前未启用）
    model_digest_kind: str | None = None # "file" | "remote" | None
    notes: str = ""
```

服务端**真的会用**这些声明：

- `max_input_chars` 会收窄输入窗口（`min(服务端上限, 该值)`）；
- `is_local=False` 会触发数据出境策略（见 §五）；
- `model_digest_kind` 决定 `describe()` 里指纹的可信来源。

---

## 三、错误映射约定（必须遵守）

Provider 内部要把错误翻译成这三种异常，服务端据此返回状态码：

| 情况 | 抛 | HTTP | 语义 |
|---|---|---|---|
| 连不上 / 服务未就绪 / 认证失败 | `ModelUnavailableError` | **503** | 环境问题，可重试 |
| 超时 | `ModelTimeoutError` | **504** | 可重试（或减小输入） |
| 返回体无法解析（不是合法响应） | `ModelOutputInvalidError` | **500** | 别重试，先看日志 |

**硬要求**：这三种情况都必须保证**没有写入任何数据**（服务端在写库前抛出，天然满足；
但如果 Provider 内部有副作用，需要自己保证幂等）。

---

## 四、最小实现示例

```python
# my_provider.py
from yisheng.llm.provider import LLMRequest, LLMResult, ProviderCapabilities
from yisheng.errors import ModelUnavailableError


class MyProvider:
    name = "my-remote"

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            is_local=False,          # 会发到外部服务 → 需要显式放行
            max_input_chars=8000,
            model_digest_kind="remote",
            notes="某云厂商的 7B 模型",
        )

    def generate(self, request: LLMRequest) -> LLMResult:
        try:
            text, usage = call_my_api(request.system, request.user, request.max_tokens)
        except TimeoutError as exc:
            raise ModelTimeoutError(str(exc)) from exc
        except ConnectionError as exc:
            raise ModelUnavailableError(str(exc)) from exc
        return LLMResult(text=text, model="my-7b-2026-01", provider=self.name,
                         latency_ms=elapsed_ms, usage=usage)

    def describe(self) -> dict:
        return {"model_digest": None, "runtime": "my-api/v1"}
```

注册：

```python
from yisheng.llm.provider import register_provider
register_provider("my-remote", lambda: MyProvider())
```

或在 `pyproject.toml` 里声明入口点，**不用改本仓库代码**：

```toml
[project.entry-points."yisheng.llm_providers"]
my-remote = "my_provider:MyProvider"
```

启用：

```powershell
$env:YISHENG_LLM_ENABLED='1'
$env:YISHENG_LLM_PROVIDER='my-remote'
$env:YISHENG_LLM_ALLOW_REMOTE='1'   # is_local=False 时必须显式打开
```

---

## 五、数据出境策略：默认拒绝

`capabilities.is_local=False` 的 Provider **默认不可用**，必须设 `YISHENG_LLM_ALLOW_REMOTE=1`。
理由：这个项目的前提是"经历不出本机"，而"靠开发者自觉"不算保证。

出境事实会写进每条解释的 `generator_meta`：

```json
{"provider_name": "my-remote", "data_egress": "remote", ...}
```

**这意味着**：将来你可以检索出"哪些解释是发到外部服务算出来的"，也就能按需清除。

---

## 六、指纹（`describe`）怎么做

| 模型类型 | `model_digest` | 说明 |
|---|---|---|
| 本地 GGUF | **文件内容 sha256**（覆盖全部分片，不含路径） | 换量化/换权重一定会变 |
| 远端 API | 建议填 `"<vendor>:<model-id>:<日期>"` 或 `None` | 远端没有"文件"，如实说明比编一个强 |
| 无法获取 | `None` | 允许，但 `generator_meta.model_digest` 会是 null |

**不允许**：把模型名当指纹（同名不同版本的情况太多）。

---

## 七、接入一个新模型，检查清单

1. 实现 Provider（四成员 + 三种异常）；
2. 跑 `pytest tests/test_provider_plugin.py`（注册、发现、出境策略、能力收窄）；
3. 确认 `capabilities` 如实（尤其 `is_local`）；
4. **重跑评估**：`python scripts\eval_interpretations.py --source llm --cases eval\real_cases_v1.jsonl`，
   把结果存成 `eval/<model>_v1.json`；
5. 在 `决策记录.md` 里记一条新决策（为什么换、旧模型的数字是什么）；
6. **不要**拿旧模型的评估数字说新模型的事。

---

## 八、当前内置的 `local-http`

| 项 | 值 |
|---|---|
| 协议 | OpenAI 兼容 `POST /v1/chat/completions` |
| 校验 | **只允许回环地址**（`127.0.0.1` / `::1` / `localhost`，且 `localhost` 会再解析一次 IP） |
| 指纹 | GGUF 全分片 sha256（文件名 + 内容，不含路径），带侧车缓存 |
| 运行时 | 取自 llama.cpp `/props`，取不到则 `unknown` |
| 能力 | `is_local=True`、`max_input_chars=None`、`supports_json_mode=True` |
