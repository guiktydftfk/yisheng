"""``interp-1``：结构化解释的解析、校验与归一化。

核心原则（对应契约 C4）：

1. **facts 与 inferences 必须分开** —— 推测混进事实，比没有解释更糟。
2. **每一条引文都必须在原文中逐字出现** —— 服务端自己定位，算绝对偏移；
   定位不到就判整条输出无效（不是"丢掉那一条"）。
3. **允许"信息不足"** —— ``unknowns`` 是合法且被鼓励的输出；
   但 ``facts``、``inferences``、``unknowns`` 三者全空则视为无效（那等于什么都没说）。

为什么让模型给"引文"而不是"偏移"：6B 级模型数不准字符偏移，
而"把这句话原样抄回来"是它能做到的。偏移由服务端算，可验证、可复算。
"""

from __future__ import annotations

import json
import re
from typing import Any

from .. import config
from ..errors import ModelOutputInvalidError

SCHEMA_ID = config.INTERPRETATION_SCHEMA_ID

# ---------------------------------------------------------------- 单一真相源（D-009）
#
# prompt 里的 JSON 结构、校验器、测试都从这里取字段名。
# 论文建议 5：schema 与 prompt 各写一份，冲突会掉 5–45 点（`2608.08254`）。
SCHEMA_FIELDS: tuple[str, ...] = ("schema", "facts", "inferences", "entities", "events", "time", "unknowns")
ITEM_FIELDS: dict[str, tuple[str, ...]] = {
    "facts": ("text", "quotes"),
    "inferences": ("text", "basis", "confidence"),
    "entities": ("name", "type", "quotes"),
    "events": ("what", "when", "quotes"),
}

# D-010（借自论文建议 3）：unknown 用**原因码**，而不是自由文本。
UNKNOWN_REASONS: tuple[str, ...] = (
    "not_in_source",           # 原文根本没写
    "underspecified",          # 原文太含糊
    "conflicting_source",      # 原文自相矛盾
    "inference_only",          # 只有推测，没有原文支持
    "stale",                   # 与更新的经历冲突
    "unresolvable_reference",  # 指代不明（"她""那边"）
    "unanchored_time",         # 相对时间没有锚点
    "ambiguous_span",          # 引文在原文出现多次，指哪处不明
)


def schema_skeleton() -> dict[str, Any]:
    """生成给 prompt 用的 JSON 骨架 —— 与校验器同源。"""
    return {
        "schema": SCHEMA_ID,
        "facts": [{"text": "…", "quotes": ["原文中的逐字片段"]}],
        "inferences": [{"text": "…", "basis": ["原文中的逐字片段"], "confidence": "low|medium|high"}],
        "entities": [{"name": "…", "type": "person|place|object|org|other", "quotes": ["…"]}],
        "events": [{"what": "…", "when": "…", "quotes": ["…"]}],
        "time": {"raw": "原文中的时间说法", "resolved": None},
        "unknowns": [{"reason": "not_in_source", "field": "facts[0].time", "detail": "…"}],
    }

# 单条解释里各类条目的上限（防止模型刷屏 / 输出爆炸）
MAX_ITEMS = 100
# 单条引文长度上限（字符）
MAX_QUOTE_CHARS = 500

# ---------------------------------------------------------------- 引文修复（C 方案）
#
# 2026-11-26 决策（D-005）：引文定位失败时，允许**只在边缘**做保守修复：
#   * 去掉首尾的标点/空白；
#   * 去掉开头的短标签（如「后果：」「图：」）。
# 修复后必须仍是原文里的**连续片段**，且长度 ≥ MIN_REPAIRED_CHARS——
# 存进库的永远是原文片段，不是模型改写后的字符串。
# 内部改写（改字、漏字、合并换行）**不修复**，仍然整条拒绝。
_TRAIL_PUNCT = "。．.！!？?，,、；;：:…）)」』”\"'》"
_LEAD_PUNCT = "（(「『“\"'《"
_LABEL_RE = re.compile(r"^[^：:\n]{1,6}[：:]")
MIN_REPAIRED_CHARS = 6


def _repair_variants(quote: str) -> list[tuple[str, str]]:
    """按"从保守到激进"的顺序给出候选，返回 [(规则名, 候选文本)]。"""
    variants: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(rule: str, value: str) -> None:
        if value and value not in seen:
            seen.add(value)
            variants.append((rule, value))

    add("exact", quote)
    trimmed = quote.strip()
    add("trim_whitespace", trimmed)

    no_trail = trimmed.rstrip(_TRAIL_PUNCT).rstrip()
    add("trim_trailing_punct", no_trail)

    no_lead = no_trail.lstrip(_LEAD_PUNCT).lstrip()
    add("trim_leading_punct", no_lead)

    # 去掉开头标签（"后果："这种图片说明残留）——只对已经做过边缘清理的候选尝试
    for rule, value in list(variants):
        match = _LABEL_RE.match(value)
        if match and len(value) - match.end() >= MIN_REPAIRED_CHARS:
            add(f"{rule}+strip_label", value[match.end():])

    return variants


def parse_json_object(text: str) -> dict[str, Any]:
    """把模型输出解析成 JSON 对象（容忍 ```json 包裹）。"""
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    if not cleaned:
        raise ModelOutputInvalidError("模型输出为空")

    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ModelOutputInvalidError(f"模型输出不是合法 JSON：{exc}") from exc

    if not isinstance(data, dict):
        raise ModelOutputInvalidError("模型输出的顶层必须是 JSON 对象")
    return data


def _require_text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ModelOutputInvalidError(f"{where} 必须是非空字符串")
    return value.strip()


def _quotes_of(item: dict[str, Any], key: str, where: str) -> list[str]:
    raw = item.get(key)
    if not isinstance(raw, list) or not raw:
        raise ModelOutputInvalidError(f"{where}.{key} 必须是非空数组（逐字引文）")
    if len(raw) > MAX_ITEMS:
        raise ModelOutputInvalidError(f"{where}.{key} 超过 {MAX_ITEMS} 条")
    quotes: list[str] = []
    for q in raw:
        text = _require_text(q, f"{where}.{key}[]")
        if len(text) > MAX_QUOTE_CHARS:
            raise ModelOutputInvalidError(f"{where}.{key}[] 引文过长（>{MAX_QUOTE_CHARS} 字符）")
        quotes.append(text)
    return quotes


def _locate(original: str, window_start: int, window_end: int, quote: str) -> dict[str, Any]:
    """在原文窗口内定位逐字引文，返回**绝对**偏移。

    定位策略（D-005）：
      1. 先按原样严格匹配；
      2. 不中则尝试**边缘修复**（去首尾标点/空白、去开头标签）；
      3. 修复命中的，存的是**原文片段**，并标 ``repaired: true`` 与所用规则；
      4. 全部不中 → 整条输出无效（内部改写不放过）。

    **唯一性（D-008，2026-11-26）**：同一片段在窗口内出现多次时，位置虽然对得上，
    但"指哪一处"是猜的——这是"位置对了却指错人"的最隐蔽错误。
    默认要求唯一；不唯一则抛错，由 D-006 的分级保真把这一条丢弃。
    """
    for rule, candidate in _repair_variants(quote):
        if rule != "exact" and len(candidate) < MIN_REPAIRED_CHARS:
            continue
        pos = original.find(candidate, window_start, window_end)
        if pos < 0:
            continue
        end = pos + len(candidate)
        if original[pos:end] != candidate:  # 双保险
            continue
        if config.LLM_REQUIRE_UNIQUE_SPAN:
            occurrences = original.count(candidate, window_start, window_end)
            if occurrences > 1:
                raise ModelOutputInvalidError(
                    f"引文在原文中出现 {occurrences} 次，无法确定指向哪一处：{candidate[:40]!r}"
                )
        evidence: dict[str, Any] = {"start": pos, "end": end, "quote": candidate}
        if rule != "exact":
            evidence["repaired"] = True
            evidence["repair_rule"] = rule
        return evidence

    raise ModelOutputInvalidError(
        f"引文在原文中找不到（模型可能改写了原文）：{quote[:40]!r}"
    )


def _evidence(items: list[str], original: str, window_start: int, window_end: int) -> list[dict[str, Any]]:
    return [_locate(original, window_start, window_end, q) for q in items]


def _normalize_unknown(item: Any, where: str) -> Any:
    """unknown 支持两种形态（向后兼容）：

    * 旧式字符串：``"信息不足：…"`` —— 原样保留，不做原因归类；
    * 新式对象：``{"reason": "...", "field": "...", "detail": "..."}`` —— reason 必须合法。
    """
    if isinstance(item, str):
        return _require_text(item, where)
    if isinstance(item, dict):
        reason = item.get("reason")
        if reason not in UNKNOWN_REASONS:
            raise ModelOutputInvalidError(
                f"{where}.reason 必须是 {UNKNOWN_REASONS} 之一（收到 {reason!r}）"
            )
        normalized: dict[str, Any] = {"reason": reason}
        field_name = item.get("field")
        if isinstance(field_name, str) and field_name.strip():
            normalized["field"] = field_name.strip()
        detail = item.get("detail")
        if isinstance(detail, str) and detail.strip():
            normalized["detail"] = detail.strip()
        return normalized
    raise ModelOutputInvalidError(f"{where} 必须是字符串或带 reason 的对象")


def _list_field(payload: dict[str, Any], name: str) -> list[Any]:
    value = payload.get(name, [])
    if value is None:
        return []
    if not isinstance(value, list):
        raise ModelOutputInvalidError(f"{name} 必须是数组")
    if len(value) > MAX_ITEMS:
        raise ModelOutputInvalidError(f"{name} 超过 {MAX_ITEMS} 条（模型输出过多）")
    return value


# `resolved` 允许两种形状：纯日期，或日期+时间（不带时区）。
# 之所以不接受时区：原文里没有时区信息，模型加 `+08:00` 也是编的。
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")


def _normalize_time(time_info: dict[str, Any] | None) -> dict[str, Any] | None:
    """校验并去伪精度 ``time.resolved``。

    2026-11-23 首次接入时发现的问题：原文写"早上/中午/下午/傍晚"，
    模型给出 ``2026-11-01T00:00:00`` —— 那个 ``T00:00:00`` 是**凭空加的精度**。
    这里的处理是**去掉伪精度**（保留日期），而不是拒绝整条输出：
    日期是原文可推的，午夜不是。
    """
    if time_info is None:
        return None

    resolved = time_info.get("resolved")
    if resolved is None:
        return {"raw": time_info.get("raw"), "resolved": None}

    if not isinstance(resolved, str):
        raise ModelOutputInvalidError("time.resolved 必须是字符串或 null")

    value = resolved.strip()
    if _DATETIME_RE.match(value):
        if value.endswith("T00:00:00"):
            value = value[:10]          # 去掉伪精度：只保留日期
    elif not _DATE_RE.match(value):
        raise ModelOutputInvalidError(
            f"time.resolved 不是合法的 ISO 日期/时间（不带时区）：{resolved!r}"
        )

    return {"raw": time_info.get("raw"), "resolved": value}


FIDELITY_VERIFIED = "verified"
FIDELITY_REPAIRED = "repaired"
FIDELITY_DEGRADED = "degraded"


def normalize_detailed(
    payload: dict[str, Any],
    *,
    original: str,
    window_start: int = 0,
    window_end: int | None = None,
    max_drop_ratio: float | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """校验、归一化，并给出**分级保真**报告（D-006）。

    与旧行为的区别：某一条内容的引文无法核验时，**丢掉那一条、保留其余**，
    而不是整条作废——只要丢弃比例不超过 ``max_drop_ratio``。

    三条不变式：
      1. 存进库的内容里，**不存在无法核验的引文**（无法核验的整条被丢弃）；
      2. 丢弃行为必须留痕（``report["dropped_items"]`` / ``reasons``）；
      3. 丢弃比例过高（> 阈值）仍整条拒绝——那说明模型不是在写这篇原文。
    """
    if window_end is None:
        window_end = len(original)
    if max_drop_ratio is None:
        max_drop_ratio = config.INTERPRETATION_MAX_DROP_RATIO

    schema = payload.get("schema")
    if schema != SCHEMA_ID:
        raise ModelOutputInvalidError(f"schema 字段必须是 {SCHEMA_ID!r}（收到 {schema!r}）")

    dropped_items = 0
    total_items = 0
    dropped_aux = 0
    reasons: list[str] = []

    def try_evidence(quotes: list[str], where: str) -> list[dict[str, Any]] | None:
        try:
            return _evidence(quotes, original, window_start, window_end)
        except ModelOutputInvalidError as exc:
            reasons.append(f"{where}: {str(exc)[:80]}")
            return None

    facts: list[dict[str, Any]] = []
    for idx, item in enumerate(_list_field(payload, "facts")):
        if not isinstance(item, dict):
            raise ModelOutputInvalidError(f"facts[{idx}] 必须是对象")
        text = _require_text(item.get("text"), f"facts[{idx}].text")
        quotes = _quotes_of(item, "quotes", f"facts[{idx}]")
        total_items += 1
        evidence = try_evidence(quotes, f"facts[{idx}]")
        if evidence is None:
            dropped_items += 1
            continue
        facts.append({"text": text, "evidence": evidence})

    inferences: list[dict[str, Any]] = []
    for idx, item in enumerate(_list_field(payload, "inferences")):
        if not isinstance(item, dict):
            raise ModelOutputInvalidError(f"inferences[{idx}] 必须是对象")
        confidence = item.get("confidence")
        if confidence not in config.LLM_CONFIDENCE_LEVELS:
            raise ModelOutputInvalidError(
                f"inferences[{idx}].confidence 必须是 {config.LLM_CONFIDENCE_LEVELS} 之一"
            )
        text = _require_text(item.get("text"), f"inferences[{idx}].text")
        quotes = _quotes_of(item, "basis", f"inferences[{idx}]")
        total_items += 1
        evidence = try_evidence(quotes, f"inferences[{idx}]")
        if evidence is None:
            dropped_items += 1
            continue
        inferences.append({"text": text, "basis": evidence, "confidence": confidence})

    entities: list[dict[str, Any]] = []
    for idx, item in enumerate(_list_field(payload, "entities")):
        if not isinstance(item, dict):
            raise ModelOutputInvalidError(f"entities[{idx}] 必须是对象")
        name = _require_text(item.get("name"), f"entities[{idx}].name")
        kind = _require_text(item.get("type"), f"entities[{idx}].type")
        evidence = try_evidence(_quotes_of(item, "quotes", f"entities[{idx}]"), f"entities[{idx}]")
        if evidence is None:          # 实体是辅助信息，丢弃不计入比例
            dropped_aux += 1
            continue
        entities.append({"name": name, "type": kind, "evidence": evidence})

    events: list[dict[str, Any]] = []
    for idx, item in enumerate(_list_field(payload, "events")):
        if not isinstance(item, dict):
            raise ModelOutputInvalidError(f"events[{idx}] 必须是对象")
        what = _require_text(item.get("what"), f"events[{idx}].what")
        when = item.get("when")
        evidence = try_evidence(_quotes_of(item, "quotes", f"events[{idx}]"), f"events[{idx}]")
        if evidence is None:
            dropped_aux += 1
            continue
        events.append(
            {"what": what, "when": when.strip() if isinstance(when, str) else None, "evidence": evidence}
        )

    time_info = payload.get("time")
    if time_info is not None and not isinstance(time_info, dict):
        raise ModelOutputInvalidError("time 必须是对象或 null")
    time_info = _normalize_time(time_info)

    unknowns: list[Any] = []
    for idx, item in enumerate(_list_field(payload, "unknowns")):
        unknowns.append(_normalize_unknown(item, f"unknowns[{idx}]"))

    drop_ratio = (dropped_items / total_items) if total_items else 0.0
    if total_items and drop_ratio > max_drop_ratio:
        first = reasons[0] if reasons else "（无细节）"
        raise ModelOutputInvalidError(
            f"{dropped_items}/{total_items} 条内容无法核验（{drop_ratio:.0%} > {max_drop_ratio:.0%}），"
            f"整条拒绝。首个原因：{first}"
        )

    if not facts and not inferences and not unknowns:
        if dropped_items:
            first = reasons[0] if reasons else "（无细节）"
            raise ModelOutputInvalidError(
                f"{dropped_items}/{total_items} 条内容全部无法核验：{first}"
            )
        raise ModelOutputInvalidError(
            "facts / inferences / unknowns 全为空：模型既没解释也没说明信息不足"
        )

    content = {
        "schema": SCHEMA_ID,
        "facts": facts,
        "inferences": inferences,
        "entities": entities,
        "events": events,
        "time": time_info,
        "unknowns": unknowns,
    }

    repairs = repair_summary(content)
    if dropped_items:
        fidelity = FIDELITY_DEGRADED
    elif repairs["count"]:
        fidelity = FIDELITY_REPAIRED
    else:
        fidelity = FIDELITY_VERIFIED

    report = {
        "fidelity": fidelity,
        "dropped_items": dropped_items,
        "total_items": total_items,
        "dropped_aux": dropped_aux,
        "drop_ratio": round(drop_ratio, 3),
        "max_drop_ratio": max_drop_ratio,
        "reasons": reasons[:5],
        "repairs": repairs,
    }
    return content, report


def normalize(
    payload: dict[str, Any],
    *,
    original: str,
    window_start: int = 0,
    window_end: int | None = None,
) -> dict[str, Any]:
    """``normalize_detailed`` 的便捷版：只要内容，丢弃比例超阈值时抛错。"""
    content, _report = normalize_detailed(
        payload, original=original, window_start=window_start, window_end=window_end
    )
    return content


def repair_summary(normalized: dict[str, Any]) -> dict[str, Any]:
    """统计一次归一化里发生了多少次引文修复（写进 generator_meta 留痕）。"""
    count = 0
    rules: dict[str, int] = {}

    for field in ("facts", "inferences", "entities", "events"):
        for item in normalized.get(field, []) or []:
            if not isinstance(item, dict):
                continue
            for key in ("evidence", "basis"):
                for evidence in item.get(key, []) or []:
                    if isinstance(evidence, dict) and evidence.get("repaired"):
                        count += 1
                        rule = str(evidence.get("repair_rule", "unknown"))
                        rules[rule] = rules.get(rule, 0) + 1

    return {"count": count, "rules": rules}


__all__ = [
    "FIDELITY_DEGRADED",
    "FIDELITY_REPAIRED",
    "FIDELITY_VERIFIED",
    "ITEM_FIELDS",
    "MAX_ITEMS",
    "MAX_QUOTE_CHARS",
    "MIN_REPAIRED_CHARS",
    "SCHEMA_FIELDS",
    "SCHEMA_ID",
    "UNKNOWN_REASONS",
    "normalize",
    "normalize_detailed",
    "parse_json_object",
    "repair_summary",
    "schema_skeleton",
]
