"""本地 HTTP Provider：访问本机的 OpenAI 兼容推理服务（llama.cpp server / ollama 等）。

三条硬约束：

1. **只允许回环地址**。构造时就检查 ``base_url`` 的 host，非回环直接 ``ValueError``。
   这不是"建议"——它是"经历不出本机"的技术落点。
2. **不用任何第三方库**。标准库 ``urllib`` 足够，且能避免为接模型先装一堆依赖。
3. **错误分类必须准确**：
     连不上 / HTTP 4xx-5xx  → :class:`ModelUnavailableError`（→ 503，可重试）
     读超时                 → :class:`ModelTimeoutError`     （→ 504，可重试）
     响应不是合法 JSON      → :class:`ModelOutputInvalidError`（→ 500，别重试）
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from ..errors import ModelOutputInvalidError, ModelTimeoutError, ModelUnavailableError
from .provider import LLMRequest, LLMResult, ProviderCapabilities

# 允许的主机名。``localhost`` 由系统解析，仍可能被 hosts 文件指到外部，
# 因此解析后再校验 IP（见 _assert_loopback）。
_LOOPBACK_HOSTNAMES = {"127.0.0.1", "::1", "localhost"}
_LOOPBACK_IPS = {"127.0.0.1", "::1"}

# 分片 GGUF 的命名：<prefix>-00001-of-00002.gguf
_SHARD_RE = re.compile(r"^(?P<prefix>.+)-(?P<index>\d{5})-of-(?P<total>\d{5})\.gguf$", re.IGNORECASE)


def _expand_shards(path: str) -> list[str]:
    """把一个分片 GGUF 展开成**全部分片**（按序号）。

    只看第一个分片算指纹是不够的：q4_k_m 有两片，换掉第二片权重就变了，
    而第一片的哈希不会变。所以指纹要覆盖全部分片。
    """
    name = os.path.basename(path)
    match = _SHARD_RE.match(name)
    if not match:
        return [path]
    directory = os.path.dirname(path) or "."
    pattern = f"{match.group('prefix')}-*-of-{match.group('total')}.gguf"
    files = sorted(glob.glob(os.path.join(glob.escape(directory), pattern)))
    return files or [path]


def _sha256_files(files: list[str]) -> str:
    """对多个文件求一个合成指纹：**文件名** + 内容依次喂进同一个 hasher。

    只用文件名（不用完整路径）：同一份权重放在 `W:\\` 还是 `D:\\` 应当得到同一个指纹，
    否则"内容指纹"就变成了"路径指纹"，换台机器就失效。
    """
    hasher = hashlib.sha256()
    for file_path in files:
        hasher.update(os.path.basename(file_path).encode("utf-8"))
        hasher.update(b"\0")
        with open(file_path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                hasher.update(chunk)
    return hasher.hexdigest()


def _cache_path(files: list[str]) -> str:
    return files[0] + ".sha256.json"


def _stat_key(files: list[str]) -> list[list[Any]]:
    return [[os.path.basename(f), os.path.getsize(f), os.stat(f).st_mtime_ns] for f in files]


def _read_digest_cache(files: list[str]) -> str | None:
    try:
        with open(_cache_path(files), encoding="utf-8") as fh:
            data = json.load(fh)
        if data.get("files") == _stat_key(files) and isinstance(data.get("digest"), str):
            return data["digest"]
    except (OSError, ValueError, TypeError):
        pass
    return None


def _write_digest_cache(files: list[str], digest: str) -> None:
    try:
        with open(_cache_path(files), "w", encoding="utf-8") as fh:
            json.dump({"digest": digest, "files": _stat_key(files)}, fh, ensure_ascii=False)
    except OSError:
        pass  # 写不了缓存不影响正确性，只是下次要重算


def _assert_loopback(base_url: str) -> None:
    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme != "http":
        raise ValueError(f"本地模型地址必须是 http://（收到 {parsed.scheme!r}）")
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTNAMES:
        raise ValueError(
            f"本地模型地址必须是回环地址（127.0.0.1 / ::1 / localhost），拒绝把经历发送到 {host!r}"
        )
    if host == "localhost":
        try:
            resolved = socket.gethostbyname(host)
        except OSError as exc:  # pragma: no cover - 解析失败视为不可用
            raise ModelUnavailableError(f"无法解析 {host}: {exc}") from exc
        if resolved not in _LOOPBACK_IPS:
            raise ValueError(
                f"localhost 解析到非回环地址 {resolved!r}，拒绝使用（可能是 hosts 被改过）"
            )


class LocalHTTPProvider:
    """最小实现的本地推理客户端（OpenAI 兼容 ``/v1/chat/completions``）。"""

    name = "local-http"

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout: float = 60.0,
        model_path: str | None = None,
    ) -> None:
        _assert_loopback(base_url)
        if not model:
            raise ValueError("必须提供模型名（用于写进 generator_meta）")
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout = float(timeout)
        self._endpoint = self._base_url + "/v1/chat/completions"
        self._model_path = model_path
        self._digest: str | None = None
        self._digest_done = False
        self._runtime: str | None = None

    @property
    def model(self) -> str:
        return self._model

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            is_local=True,
            max_input_chars=None,      # 由服务端窗口控制（YISHENG_LLM_INPUT_LIMIT）
            supports_json_mode=True,
            model_digest_kind="file",
            notes="OpenAI 兼容的本地推理服务（llama.cpp / ollama 等）",
        )

    # ---------------------------------------------------------- 指纹（可追溯）

    def describe(self) -> dict[str, Any]:
        """返回模型与运行时的指纹，供 ``generator_meta`` 使用。

        * ``model_digest``：GGUF 文件的 sha256（**内容指纹**）。没有配置路径时为 ``None``，
          不伪称有。
        * ``runtime``：推理服务的构建标识。取不到时为 ``"unknown"``。
        """
        return {"model_digest": self._model_digest(), "runtime": self._runtime_info()}

    def _model_digest(self) -> str | None:
        if self._digest_done:
            return self._digest
        self._digest_done = True
        if not self._model_path:
            return None
        try:
            files = _expand_shards(self._model_path)
            # 侧车缓存：权重 4 GB，不能每次进程启动都重算
            cached = _read_digest_cache(files)
            if cached is not None:
                self._digest = cached
                return self._digest
            self._digest = _sha256_files(files)
            _write_digest_cache(files, self._digest)
        except OSError:
            self._digest = None  # 路径不可读：不报错，也不编一个指纹
        return self._digest

    def _runtime_info(self) -> str:
        if self._runtime is not None:
            return self._runtime
        self._runtime = "unknown"
        try:
            request = urllib.request.Request(self._base_url + "/props", method="GET")
            with urllib.request.urlopen(request, timeout=min(self._timeout, 5.0)) as response:
                data = json.loads(response.read().decode("utf-8", errors="replace"))
            if isinstance(data, dict):
                build = data.get("build_info") or data.get("build") or data.get("version")
                if isinstance(build, str) and build.strip():
                    self._runtime = f"llama.cpp/{build.strip()}"
        except (urllib.error.URLError, OSError, json.JSONDecodeError, TimeoutError):
            pass  # 拿不到就是 unknown —— 比编一个强
        return self._runtime

    def generate(self, request: LLMRequest) -> LLMResult:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.user},
            ],
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
            "stream": False,
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        http_request = urllib.request.Request(
            self._endpoint,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        started = time.perf_counter()
        try:
            with urllib.request.urlopen(http_request, timeout=self._timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:  # 4xx / 5xx
            detail = exc.read().decode("utf-8", errors="replace")[:200]
            raise ModelUnavailableError(
                f"本地模型返回 HTTP {exc.code}（服务未就绪或配置不符）：{detail}"
            ) from exc
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in str(reason):
                raise ModelTimeoutError(f"本地模型响应超时（>{self._timeout}s）") from exc
            raise ModelUnavailableError(f"连不上本地模型服务：{reason}") from exc
        except (socket.timeout, TimeoutError) as exc:
            raise ModelTimeoutError(f"本地模型响应超时（>{self._timeout}s）") from exc
        except OSError as exc:  # 连接被拒等
            raise ModelUnavailableError(f"连不上本地模型服务：{exc}") from exc

        latency_ms = int((time.perf_counter() - started) * 1000)

        try:
            data = json.loads(raw)
            text = data["choices"][0]["message"]["content"]
        except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
            raise ModelOutputInvalidError(
                f"本地模型返回的响应无法解析为 chat 响应：{raw[:200]!r}"
            ) from exc

        if not isinstance(text, str):
            raise ModelOutputInvalidError("本地模型返回的 content 不是字符串")

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        return LLMResult(
            text=text,
            model=self._model,
            provider=self.name,
            latency_ms=latency_ms,
            usage=usage,
        )


__all__ = ["LocalHTTPProvider"]
