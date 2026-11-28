"""服务层（Phase 2）：解释的生成、版本与溯源。

契约在这里被兑现：
  * **P2-1** 原始经历只读：本层只读 ``experiences``，写任何一行都发生在
    ``interpretations`` / ``interpretation_heads``；生成前必须校验原文哈希。
  * **P2-2** 解释不可变：只追加，不修改；"重新解释"= 再写一行。
  * **P2-3** 溯源完整性：``stale`` / ``is_current`` / ``superseded_by`` 全部**推导**，
    不存列 —— 存了就必须 UPDATE 才能保持正确。

分层约定（与 Phase 1 相同）：SQL 只在 :mod:`yisheng.db.repository` 里。
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from typing import Any

from .. import config
from ..db import repository
from ..errors import (
    DataIntegrityError,
    ExperienceNotFoundError,
    ModelOutputTooLargeError,
    ModelUnavailableError,
)
from ..llm import logic_lint, prompt, schema_v1, time_resolver
from ..llm.provider import build_default_provider
from .experience_service import decode_cursor, encode_cursor, validate_limit, verify_row_integrity

logger = logging.getLogger("yisheng")

# 只提取确定性的东西：链接、话题标签、日期。不调用任何模型、不依赖当前时间。
_URL_RE = re.compile(r"https?://[^\s<>\"'）)]+")
_TAG_RE = re.compile(r"#([\w\u4e00-\u9fff-]{1,24})")
_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")


# ---------------------------------------------------------------------------
# 规则生成器（rule-1）
#
# "同一 generator_version + 同一输入 → 同一输出" 是硬承诺，因此：
#   * 只用纯函数式字符串处理；
#   * 不读系统时间、不读随机数、不读环境；
#   * 输出用 sort_keys + 固定分隔符序列化，保证字节级稳定。
# 任何规则改动都必须把 config.RULE_GENERATOR_VERSION 一起改掉。
# ---------------------------------------------------------------------------

def rule_interpret(content: str) -> str:
    """把一条原始经历压成结构化的解释 JSON（确定性）。"""
    flat = " ".join(content.split())
    summary = flat[: config.RULE_SUMMARY_CHARS]
    payload = {
        "summary": summary,
        "summary_truncated": len(flat) > config.RULE_SUMMARY_CHARS,
        "tags": sorted(set(_TAG_RE.findall(content))),
        "entities": sorted(set(_URL_RE.findall(content))),
        "dates": sorted(set(_DATE_RE.findall(content))),
        "affect": None,
        "rule": config.RULE_GENERATOR_VERSION,
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# ---------------------------------------------------------------------------
# 写入
# ---------------------------------------------------------------------------

def create_interpretation(
    conn: sqlite3.Connection,
    *,
    experience_id: str,
    generator_kind: str = "rule",
    content: str | None = None,
    generator_params: str | None = None,
    provider: Any = None,
    server_meta: dict[str, Any] | None = None,
    window: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """为一条原始经历生成一个新的解释版本，并把它设为当前解释。

    三条路径的行为边界：

    * ``rule`` / ``manual``：在本事务内"读原文 → 校验 → 生成 → 写库"，很快，不占锁；
    * ``llm``：**生成在事务外**，写库时才开事务并再次校验原文哈希。
      原因：本地模型可能要几十秒，不能拿着 SQLite 写锁空等。

    任何失败（含模型不可用、超时、输出不合 schema）都**不会写入任何数据**。
    """
    if generator_kind == "llm":
        return _create_llm_interpretation(
            conn,
            experience_id=experience_id,
            generator_params=generator_params,
            provider=provider,
            window=window,
        )
    return _create_rule_or_manual(
        conn,
        experience_id=experience_id,
        generator_kind=generator_kind,
        content=content,
        generator_params=generator_params,
        server_meta=server_meta,
    )


def _create_rule_or_manual(
    conn: sqlite3.Connection,
    *,
    experience_id: str,
    generator_kind: str,
    content: str | None,
    generator_params: str | None,
    server_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    with repository.transaction(conn):
        experience = repository.get_experience(conn, experience_id)
        if experience is None:
            raise ExperienceNotFoundError(experience_id)

        verify_row_integrity(experience)
        experience_sha = repository.sha256_of(experience["content"])

        if generator_kind == "manual":
            if content is None or not content.strip():  # pragma: no cover - 模型层已拦
                raise ValueError("generator_kind=manual 需要非空 content")
            interpretation_content = content
            generator_version = "manual"
        elif generator_kind == "rule":
            interpretation_content = rule_interpret(experience["content"])
            generator_version = config.RULE_GENERATOR_VERSION
        else:  # pragma: no cover - 模型层用 Literal 拦住
            raise ValueError(f"未知的 generator_kind: {generator_kind}")

        params = generator_params if generator_params else "{}"

        created = repository.insert_interpretation(
            conn,
            experience_id=experience_id,
            experience_sha256=experience_sha,
            content=interpretation_content,
            generator_kind=generator_kind,
            generator_version=generator_version,
            generator_params=params,
            generator_meta=json.dumps(server_meta, ensure_ascii=False, sort_keys=True)
            if server_meta
            else "{}",
        )
        repository.set_interpretation_head(
            conn,
            experience_id=experience_id,
            interpretation_id=created["id"],
        )

    logger.info(
        "interpreted experience=%s interpretation=%s kind=%s version=%s",
        experience_id,
        created["id"],
        generator_kind,
        generator_version,
    )
    return created


def _create_llm_interpretation(
    conn: sqlite3.Connection,
    *,
    experience_id: str,
    generator_params: str | None,
    provider: Any,
    window: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """本地模型路径：生成在事务外，写库在事务内且再校验一次原文哈希。"""
    engine = provider if provider is not None else build_default_provider()
    if engine is None:
        raise ModelUnavailableError(
            "本地模型尚未接入：未启用或未配置 LLM Provider"
            "（需要 YISHENG_LLM_ENABLED=1 与 YISHENG_LLM_MODEL）。"
        )

    experience = repository.get_experience(conn, experience_id)
    if experience is None:
        raise ExperienceNotFoundError(experience_id)
    verify_row_integrity(experience)
    experience_sha = repository.sha256_of(experience["content"])

    original = experience["content"]
    # 输入窗口：服务端上限，但不超过 Provider 自己声明的能力（另一个模型可能只吃得下 800 字）
    input_limit = config.LLM_INPUT_CHAR_LIMIT
    capabilities = getattr(engine, "capabilities", None)
    declared_limit = getattr(capabilities, "max_input_chars", None)
    if isinstance(declared_limit, int) and declared_limit > 0:
        input_limit = min(input_limit, declared_limit)

    if window is not None:
        # P2.5 离线再提取：显式窗口（调用方保证不超过 input_limit）
        window_start = max(0, int(window[0]))
        window_end = min(len(original), int(window[1]))
        if window_end <= window_start:
            raise ValueError(f"非法窗口: {window}")
        window_text = original[window_start:window_end]
        input_mode = "slice"
    else:
        window_start = 0
        window_end = min(len(original), max(1, input_limit))
        window_text = original[:window_end]
        input_mode = "full" if window_end >= len(original) else "slice"
    input_sha = repository.sha256_of(window_text)

    request = prompt.build_request(window_text)
    result = engine.generate(request)

    payload = schema_v1.parse_json_object(result.text)
    normalized, fidelity = schema_v1.normalize_detailed(
        payload,
        original=original,
        window_start=window_start,
        window_end=window_end,
    )
    # D11/D12：相对时间与季节由服务端确定性解析（"上周三"以 recorded_at 为锚点）
    normalized["time"] = time_resolver.enrich(
        normalized.get("time"), recorded_at=experience["recorded_at"]
    )

    interpretation_content = json.dumps(
        normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    if len(interpretation_content) > config.MAX_INTERPRETATION_CHARS:
        raise ModelOutputTooLargeError(
            f"模型生成的解释正文 {len(interpretation_content)} 字符，"
            f"超过上限 {config.MAX_INTERPRETATION_CHARS}"
        )

    describe = getattr(engine, "describe", None)
    fingerprint = describe() if callable(describe) else {}
    if not isinstance(fingerprint, dict):
        fingerprint = {}

    meta = {
        "engine": getattr(result, "model", "") or getattr(engine, "model", ""),
        "provider": getattr(result, "provider", "") or getattr(engine, "name", ""),
        # Provider 身份与数据出境事实（换模型/换插件时，这条解释出自哪类通道仍然可查）
        "provider_name": getattr(engine, "name", ""),
        "data_egress": "local" if bool(getattr(capabilities, "is_local", True)) else "remote",
        "input_limit": input_limit,
        # 内容指纹：同一模型名可能对应不同量化文件，没有它就无法证明"出自哪份权重"。
        "model_digest": fingerprint.get("model_digest"),
        "runtime": fingerprint.get("runtime") or "unknown",
        "prompt_version": config.LLM_PROMPT_VERSION,
        "schema": config.INTERPRETATION_SCHEMA_ID,
        "sampling": {
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
        },
        "input_mode": input_mode,
        "input_range": [window_start, window_end],
        "input_sha256": input_sha,
        "experience_sha256": experience_sha,
        "latency_ms": int(getattr(result, "latency_ms", 0)),
        "usage": getattr(result, "usage", {}) or {},
        # D-005：引文修复留痕（修复发生在边缘；存进库的仍是原文片段）
        "quote_repair": fidelity["repairs"],
        # D-006：分级保真——降级也要能查（丢了几条、为什么、阈值是多少）
        "fidelity": fidelity["fidelity"],
        "dropped_items": fidelity["dropped_items"],
        "total_items": fidelity["total_items"],
        "drop_ratio": fidelity["drop_ratio"],
        "drop_reasons": fidelity["reasons"],
        # 逻辑 lint：数字/否定是否被抄错（只观测，不拦截——它有已知误报）
        "logic_lint_violations": len(logic_lint.lint_content(normalized)),
    }
    generator_meta = json.dumps(meta, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(generator_meta) > config.MAX_GENERATOR_META_CHARS:
        raise ModelOutputTooLargeError(
            f"generator_meta 太长（{len(generator_meta)} 字符）"
        )

    generator_version = f"{config.LLM_PROMPT_VERSION}+{meta['engine'] or 'unknown'}"

    # 写库：短事务，且再次确认原文没被外部改动（生成期间可能过去几十秒）
    with repository.transaction(conn):
        current = repository.get_experience(conn, experience_id)
        if current is None:  # pragma: no cover - 经历不可删除
            raise ExperienceNotFoundError(experience_id)
        if repository.sha256_of(current["content"]) != experience_sha:
            raise DataIntegrityError(
                int(current["sequence"]),
                str(current["id"]),
                "生成解释期间原文发生了变化",
            )
        created = repository.insert_interpretation(
            conn,
            experience_id=experience_id,
            experience_sha256=experience_sha,
            content=interpretation_content,
            generator_kind="llm",
            generator_version=generator_version,
            generator_params=generator_params if generator_params else "{}",
            generator_meta=generator_meta,
        )
        repository.set_interpretation_head(
            conn,
            experience_id=experience_id,
            interpretation_id=created["id"],
        )

    logger.info(
        "interpreted(by %s) experience=%s interpretation=%s version=%s latency=%sms",
        meta["engine"],
        experience_id,
        created["id"],
        generator_version,
        meta["latency_ms"],
    )
    return created


# ---------------------------------------------------------------------------
# 读取与派生状态
# ---------------------------------------------------------------------------

def verify_interpretation_integrity(row: dict[str, Any]) -> None:
    """校验一条解释的 ``content`` 与 ``content_sha256`` 是否一致。

    为什么必须有这一步（2026-11-23 补）：Phase 1 的读取路径一直会校验经历的完整性，
    但 Phase 2 最初的读路径**没有**校验解释 —— 于是被直接篡改过内容的解释会被
    原样返回 200。这是本项目自己定下的"读也要验"规则的漏洞，不是理论风险。

    抛 :class:`DataIntegrityError`（→ 500 ``data_integrity_error``），不回显被篡改的内容。
    """
    content = row.get("content")
    stored = row.get("content_sha256")
    if content is None or stored is None:  # pragma: no cover - 列有 NOT NULL 约束
        raise DataIntegrityError(int(row.get("sequence", -1)), str(row.get("id", "?")), "missing fields")

    if repository.sha256_of(content) != stored:
        raise DataIntegrityError(
            int(row["sequence"]),
            str(row["id"]),
            "解释的 content 与 content_sha256 不一致",
        )


def _assert_head_belongs_to(row: dict[str, Any], experience_id: str) -> None:
    """校验 head 指向的解释确实属于这条经历。

    数据库层目前**没有**这条约束（``interpretation_heads.experience_id`` 与
    ``interpretations.experience_id`` 之间只有单列外键），因此只能靠这里兜。
    正式修复（复合外键）列入 schema v3，见 ``docs/Phase2-实现说明.md``。
    """
    if row["experience_id"] != experience_id:
        raise DataIntegrityError(
            int(row["sequence"]),
            str(row["id"]),
            f"head 指向的解释属于另一条经历（{row['experience_id']} ≠ {experience_id}）",
        )


def _experience_sha(conn: sqlite3.Connection, experience_id: str) -> str | None:
    row = repository.get_experience(conn, experience_id)
    return repository.sha256_of(row["content"]) if row is not None else None


def _supersede_map(head_history: list[dict[str, Any]]) -> dict[str, str]:
    """把 head 历史折叠成 ``{被取代的解释: 取代它的解释}``。"""
    mapping: dict[str, str] = {}
    for prev, nxt in zip(head_history, head_history[1:]):
        mapping[prev["interpretation_id"]] = nxt["interpretation_id"]
    return mapping


def _current_id(head_history: list[dict[str, Any]]) -> str | None:
    return head_history[-1]["interpretation_id"] if head_history else None


def decorate(
    conn: sqlite3.Connection,
    rows: list[dict[str, Any]],
    experience_sha: str | None,
) -> list[dict[str, Any]]:
    """给解释行补上三个派生字段（stale / is_current / superseded_by）。"""
    if not rows:
        return []
    history = repository.list_head_history(conn, rows[0]["experience_id"])
    superseded_by = _supersede_map(history)
    current = _current_id(history)

    out: list[dict[str, Any]] = []
    for row in rows:
        enriched = dict(row)
        enriched["stale"] = experience_sha is not None and row["experience_sha256"] != experience_sha
        enriched["is_current"] = row["id"] == current
        enriched["superseded_by"] = superseded_by.get(row["id"])
        out.append(enriched)
    return out


def get_interpretation(conn: sqlite3.Connection, interpretation_id: str) -> dict[str, Any] | None:
    row = repository.get_interpretation(conn, interpretation_id)
    if row is None:
        return None
    verify_interpretation_integrity(row)
    sha = _experience_sha(conn, row["experience_id"])
    return decorate(conn, [row], sha)[0]


def get_current(conn: sqlite3.Connection, experience_id: str) -> dict[str, Any] | None:
    """取某条经历当前的解释；没有解释返回 ``None``（路由层转 404）。"""
    row = repository.get_current_interpretation(conn, experience_id)
    if row is None:
        return None
    verify_interpretation_integrity(row)
    _assert_head_belongs_to(row, experience_id)
    sha = _experience_sha(conn, experience_id)
    return decorate(conn, [row], sha)[0]


def _summarize(row: dict[str, Any]) -> dict[str, Any]:
    content = row["content"]
    return {
        "id": row["id"],
        "sequence": int(row["sequence"]),
        "experience_id": row["experience_id"],
        "recorded_at": row["recorded_at"],
        "generator_kind": row["generator_kind"],
        "generator_version": row["generator_version"],
        "content_length": len(content),
        "content_preview": content[: config.INTERPRETATION_PREVIEW_CHARS],
        "content_truncated": len(content) > config.INTERPRETATION_PREVIEW_CHARS,
        "content_sha256": row["content_sha256"],
        "stale": row["stale"],
        "is_current": row["is_current"],
    }


def list_interpretations(
    conn: sqlite3.Connection,
    *,
    experience_id: str,
    limit: int,
    cursor: str | None = None,
) -> dict[str, Any]:
    """键集分页列出某条经历的解释历史（``sequence DESC``）。

    游标格式与经历列表相同（``base64("s:<sequence>")``），但序号空间属于
    ``interpretations`` 表 —— 两边各自独立递增。
    """
    validate_limit(limit)

    experience = repository.get_experience(conn, experience_id)
    if experience is None:
        raise ExperienceNotFoundError(experience_id)

    before = decode_cursor(cursor) if cursor else None
    rows = repository.list_interpretations_for_experience(
        conn, experience_id=experience_id, limit=limit, before_sequence=before
    )
    has_more = len(rows) > limit
    rows = rows[:limit]

    # 读也要验（与 Phase 1 对 experiences 的做法一致）：先验，再产出摘要。
    for row in rows:
        verify_interpretation_integrity(row)

    sha = repository.sha256_of(experience["content"])
    decorated = decorate(conn, rows, sha)

    history = repository.list_head_history(conn, experience_id)
    current_id = _current_id(history)
    if current_id is not None:
        head_row = repository.get_current_interpretation(conn, experience_id)
        if head_row is not None:
            verify_interpretation_integrity(head_row)
            _assert_head_belongs_to(head_row, experience_id)

    next_cursor = encode_cursor(int(decorated[-1]["sequence"])) if (has_more and decorated) else None
    return {
        "items": [_summarize(r) for r in decorated],
        "next_cursor": next_cursor,
        "has_more": has_more,
        "current_interpretation_id": current_id,
    }


__all__ = [
    "create_interpretation",
    "decorate",
    "get_current",
    "get_interpretation",
    "list_interpretations",
    "rule_interpret",
    "verify_interpretation_integrity",
]
