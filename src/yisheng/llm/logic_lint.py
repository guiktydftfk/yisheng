"""逻辑 lint：不需要 gold，机械检查"看起来蠢"的错误。

检查两类（都能从"事实文本 vs 它的引文"直接判定）：

1. **数字保真**：事实里出现的每个**独立**数字，必须原样出现在它的引文里。
   "独立"＝不是型号的一部分（`Z9GT`、`XPS13Pro9320` 里的数字不算）——
   否则 lint 会把绝大多数产品名判成错误，自己就很蠢。
2. **否定保真**：事实里有否定词（没/不/未/别/非），引文里也必须有。
   两处细化：
   * 反向不查——"拒绝"对应"不用了"是合理改写；
   * 排除"假否定词"（不错/不过/不仅/不得不/无比…），它们是肯定义。

为什么不做语义检查：那需要模型当裁判，而论文明确"生成者不能当评委"。
这里只做**可判定**的部分；语义部分留给人工抽查。
"""

from __future__ import annotations

import re

# 独立数字：前后都不能紧贴英文字母（排除 Z9GT / XPS13Pro 这类型号）
_NUMBER_RE = re.compile(r"(?<![A-Za-z])\d+(?:\.\d+)?(?![A-Za-z])")

# 否定词（只保留明确的否定）
_NEGATION_WORDS = ("没", "不", "未", "别", "非")

# 含"不"但表肯定的词，检查前先剔除
_FALSE_FRIENDS = (
    "不错", "不过", "不仅", "不但", "不少", "不久", "不同", "不断", "不然",
    "不免", "不妨", "不愧", "不得不", "不得已", "差不多", "了不起", "忍不住",
    "对不起", "说不定", "要不", "无比", "无论", "无数",
)


def numbers_of(text: str) -> set[str]:
    return set(_NUMBER_RE.findall(text))


def has_negation(text: str) -> bool:
    cleaned = text
    for word in _FALSE_FRIENDS:
        cleaned = cleaned.replace(word, "")
    return any(word in cleaned for word in _NEGATION_WORDS)


def lint_fact(fact_text: str, quote: str) -> list[str]:
    """返回违例列表（空 = 通过）。"""
    problems: list[str] = []

    for number in sorted(numbers_of(fact_text)):
        if number not in quote:
            problems.append(f"数字 {number!r} 不在引文里")

    if has_negation(fact_text) and not has_negation(quote):
        problems.append("事实里有否定词，引文里没有")

    return problems


def lint_content(content: dict) -> list[dict]:
    """对一份归一化后的 interp-1 内容做全量 lint。"""
    results: list[dict] = []
    for field in ("facts", "inferences"):
        for index, item in enumerate(content.get(field, []) or []):
            text = item.get("text", "")
            evidence = item.get("evidence") or item.get("basis") or []
            quotes = " ".join(e.get("quote", "") for e in evidence)
            problems = lint_fact(text, quotes)
            if problems:
                results.append(
                    {"field": f"{field}[{index}]", "text": text, "quote": quotes, "problems": problems}
                )
    return results


__all__ = ["has_negation", "lint_content", "lint_fact", "numbers_of"]
