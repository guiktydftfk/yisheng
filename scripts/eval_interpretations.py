#!/usr/bin/env python
"""解释生成器的评估脚本（gold = eval/interp_cases_v1.jsonl）。

为什么需要它：**没有 gold，"模型好不好"就只能凭感觉说。**
本脚本把这句话变成几个可算的数字：

  * `accepted`      —— 输出能通过 interp-1 校验的比例（模型肯不肯按格式说话）
  * `fact precision`—— 模型给出的 facts 里，有多少条的引文落在 gold 的事实区间内
  * `fact recall`   —— gold 的事实里，有多少条被模型的某条 fact 覆盖
  * `leak`          —— 有多少案例把"只能作为推测"的内容写进了 facts（越低越好）
  * `unknowns`      —— 对"信息不足"的案例，模型有没有如实说明
  * `latency`       —— 生成耗时（仅 llm 源）

三种数据源：

  --source recorded --file eval/mock_outputs_v1.jsonl   回放已录制的模型输出（不需要模型）
  --source llm                                          调用配置好的本地模型
  --source rule                                         跑内置 rule-1，只报"覆盖面"指标
                                                        （rule-1 不产出 interp-1，不可与上面直接比较）

用法：
    python scripts/eval_interpretations.py --source recorded --file eval/mock_outputs_v1.jsonl
    python scripts/eval_interpretations.py --source llm --json eval/llm_result.json
    python scripts/eval_interpretations.py --source rule
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yisheng import config  # noqa: E402
from yisheng.errors import (  # noqa: E402
    ModelOutputInvalidError,
    ModelTimeoutError,
    ModelUnavailableError,
)
from yisheng.llm import logic_lint, prompt, schema_v1  # noqa: E402
from yisheng.llm.provider import build_default_provider  # noqa: E402
from yisheng.services.interpretation_service import rule_interpret  # noqa: E402

DEFAULT_CASES = ROOT / "eval" / "interp_cases_v1.jsonl"


# ---------------------------------------------------------------------------
# 数据集
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Case:
    id: str
    text: str
    facts: list[dict[str, str]]
    forbidden_in_facts: list[str]
    expect_unknowns: bool
    tags: list[str] = field(default_factory=list)
    notes: str = ""
    # 长文本案例只对开头部分做了 gold：此时**不评精确率**（不能拿没标注的内容当错），
    # 仍评召回与接受率。
    gold_partial: bool = False


def load_cases(path: Path) -> list[Case]:
    """加载并**校验 gold 自身**：引文必须能在原文里逐字找到，否则 gold 是假的。"""
    cases: list[Case] = []
    seen: set[str] = set()
    with open(path, encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                raw = json.loads(line)
            except json.JSONDecodeError as exc:
                raise SystemExit(f"{path}:{lineno} 不是合法 JSON：{exc}") from exc

            case_id = raw["id"]
            if case_id in seen:
                raise SystemExit(f"{path}:{lineno} id 重复：{case_id}")
            seen.add(case_id)

            text = raw["text"]
            for fact in raw.get("facts", []):
                quote = fact["quote"]
                if quote not in text:
                    raise SystemExit(
                        f"{case_id}: gold 引文在原文中找不到（gold 本身不合规）：{quote!r}"
                    )
            cases.append(
                Case(
                    id=case_id,
                    text=text,
                    facts=raw.get("facts", []),
                    forbidden_in_facts=raw.get("forbidden_in_facts", []),
                    expect_unknowns=bool(raw.get("expect_unknowns", False)),
                    tags=raw.get("tags", []),
                    notes=raw.get("notes", ""),
                    gold_partial=bool(raw.get("gold_partial", False)),
                )
            )
    if not cases:
        raise SystemExit(f"{path} 里没有任何案例")
    return cases


# ---------------------------------------------------------------------------
# 打分
# ---------------------------------------------------------------------------

def _span(text: str, quote: str) -> tuple[int, int]:
    pos = text.find(quote)
    if pos < 0:  # pragma: no cover - 加载时已校验
        raise AssertionError(f"gold 引文消失：{quote!r}")
    return pos, pos + len(quote)


def _overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


@dataclass
class CaseResult:
    case_id: str
    accepted: bool
    reason: str = ""
    model_facts: int = 0
    gold_facts: int = 0
    true_positive: int = 0
    covered_gold: int = 0
    covered_loose: int = 0
    leaks: list[str] = field(default_factory=list)
    has_unknowns: bool = False
    latency_ms: int | None = None
    expect_unknowns: bool = False
    gold_partial: bool = False
    # 证据质量（D-008/D-010 起）：引文总数 / 被丢弃数 / 边缘修复数
    total_items: int = 0
    dropped_items: int = 0
    repaired_count: int = 0
    logic_violations: int = 0

    @property
    def precision(self) -> float | None:
        return self.true_positive / self.model_facts if self.model_facts else None

    @property
    def recall(self) -> float | None:
        return self.covered_gold / self.gold_facts if self.gold_facts else None

    @property
    def coverage(self) -> float | None:
        """宽松覆盖：gold 是否被任意模型引文覆盖（允许多对一）。"""
        return self.covered_loose / self.gold_facts if self.gold_facts else None

    @property
    def locatable_rate(self) -> float | None:
        """**可定位率**：模型给出的证据条目里，有多少能逐字定位（含边缘修复）。

        与"精确率"是两件事：精确率问"说得对不对"，可定位率问"证得清不清"。
        论文 `2610.06962`：判决准确率 0.896，证据 F1 只有 0.564——两者弱相关。
        """
        if not self.total_items:
            return None
        return (self.total_items - self.dropped_items) / self.total_items


def score_case(case: Case, payload: dict[str, Any], *, latency_ms: int | None = None) -> CaseResult:
    """给一份（已通过 schema 校验的）interp-1 输出打分。

    匹配规则：以**引文所在区间是否重叠**判定，不做语义相似度——
    因为"解释得对不对"可以争论，"引的是不是那句原文"不能争论。
    """
    gold_spans = [_span(case.text, f["quote"]) for f in case.facts]
    # 先用"不设丢弃上限"跑一遍，拿到分级保真报告（这样被拒的案例也有证据质量数据）
    normalized, report = schema_v1.normalize_detailed(
        payload, original=case.text, max_drop_ratio=1.0
    )
    evidence_stats = {
        "total_items": report["total_items"],
        "dropped_items": report["dropped_items"],
        "repaired_count": report["repairs"]["count"],
    }

    if report["drop_ratio"] > config.INTERPRETATION_MAX_DROP_RATIO:
        return CaseResult(
            case_id=case.id,
            accepted=False,
            reason=f"丢弃 {report['dropped_items']}/{report['total_items']} 条超过阈值",
            gold_facts=len(case.facts),
            latency_ms=latency_ms,
            expect_unknowns=case.expect_unknowns,
            gold_partial=case.gold_partial,
            **evidence_stats,
        )

    # 严格召回：1:1 贪心匹配 —— 一条模型 fact 最多"认领"一条 gold fact。
    # 否则一条长引文可以同时覆盖多条 gold，把召回率虚抬上去。
    uncovered = set(range(len(gold_spans)))
    true_positive = 0
    for fact in normalized["facts"]:
        matched: int | None = None
        for evidence in fact["evidence"]:
            span = (evidence["start"], evidence["end"])
            for idx in sorted(uncovered):
                if _overlaps(span, gold_spans[idx]):
                    matched = idx
                    break
            if matched is not None:
                break
        if matched is not None:
            uncovered.discard(matched)
            true_positive += 1

    covered = len(gold_spans) - len(uncovered)

    # 覆盖度（宽松）：gold 是否被**任意**一条模型引文覆盖，允许多对一。
    # 用来区分两种失败：「根本没看到」 vs 「看到了但把几件事合并成一条」。
    covered_loose = sum(
        1
        for gold in gold_spans
        if any(
            _overlaps((e["start"], e["end"]), gold)
            for fact in normalized["facts"]
            for e in fact["evidence"]
        )
    )

    leaks = [
        banned
        for fact in normalized["facts"]
        for banned in case.forbidden_in_facts
        if banned in fact["text"]
    ]
    # 逻辑 lint：数字/否定是否被抄错（不需要 gold）
    logic_violations = len(logic_lint.lint_content(normalized))

    return CaseResult(
        case_id=case.id,
        accepted=True,
        model_facts=len(normalized["facts"]),
        gold_facts=len(case.facts),
        true_positive=true_positive,
        covered_gold=covered,
        covered_loose=covered_loose,
        leaks=sorted(set(leaks)),
        has_unknowns=bool(normalized["unknowns"]),
        latency_ms=latency_ms,
        expect_unknowns=case.expect_unknowns,
        gold_partial=case.gold_partial,
        logic_violations=logic_violations,
        **evidence_stats,
    )


def rejected(case: Case, reason: str, *, latency_ms: int | None = None) -> CaseResult:
    return CaseResult(
        case_id=case.id,
        accepted=False,
        reason=reason,
        gold_facts=len(case.facts),
        latency_ms=latency_ms,
        expect_unknowns=case.expect_unknowns,
        gold_partial=case.gold_partial,
    )


def aggregate(results: list[CaseResult]) -> dict[str, Any]:
    accepted = [r for r in results if r.accepted]
    # 精确率只在"全文都被 gold 覆盖"的案例上算；长文本案例 gold 不完整，算精确率不公平
    scored = [r for r in accepted if not r.gold_partial]
    model_facts = sum(r.model_facts for r in scored)
    tp = sum(r.true_positive for r in scored)
    gold = sum(r.gold_facts for r in accepted)
    covered = sum(r.covered_gold for r in accepted)
    covered_loose = sum(r.covered_loose for r in accepted)
    leak_cases = [r.case_id for r in results if r.leaks]

    unknown_cases = [r for r in results if r.accepted and r.expect_unknowns]
    latencies = sorted(r.latency_ms for r in results if r.latency_ms is not None)

    # 证据质量（D-008/D-010）：可定位率与修复/丢弃比例
    total_items = sum(r.total_items for r in accepted)
    dropped_items = sum(r.dropped_items for r in accepted)
    repaired_items = sum(r.repaired_count for r in accepted)
    locatable = total_items - dropped_items

    def pct(value: float | None) -> float | None:
        return None if value is None else round(value * 100, 1)

    precision_ci = bootstrap_ci(results, "precision")
    recall_ci = bootstrap_ci(results, "recall")

    return {
        "cases": len(results),
        "accepted": len(accepted),
        "accepted_pct": pct(len(accepted) / len(results)) if results else None,
        "fact_precision_pct": pct(tp / model_facts) if model_facts else None,
        "fact_precision_ci95": precision_ci,
        "fact_precision_note": "仅在 gold 完整的案例上计算（长文本案例已排除）；区间为按篇 cluster bootstrap",
        "fact_recall_pct": pct(covered / gold) if gold else None,
        "fact_recall_ci95": recall_ci,
        "fact_recall_note": "严格口径（1:1 匹配）；模型若把多条事实合并成一条，这里会低估",
        "fact_coverage_pct": pct(covered_loose / gold) if gold else None,
        "fact_coverage_note": "宽松口径（允许多对一）；与 recall 的差距说明'看到了但没拆开'",
        # 可定位率：说得出 vs 证得清，是两件事
        "evidence_locatable_pct": pct(locatable / total_items) if total_items else None,
        "evidence_items_total": total_items,
        "evidence_items_dropped": dropped_items,
        "evidence_items_repaired": repaired_items,
        "evidence_note": "可定位率 = (总条目-丢弃条目)/总条目；被 D-006 降级丢弃的条目也计入分母",
        "logic_violations": sum(r.logic_violations for r in accepted),
        "logic_violation_rate_pct": pct(sum(r.logic_violations for r in accepted) / sum(r.model_facts for r in accepted))
        if sum(r.model_facts for r in accepted) else None,
        "leak_cases": len(leak_cases),
        "leak_case_ids": leak_cases,
        "unknowns_reported_pct": pct(
            sum(1 for r in unknown_cases if r.has_unknowns) / len(unknown_cases)
        ) if unknown_cases else None,
        "latency_p50_ms": latencies[len(latencies) // 2] if latencies else None,
        "latency_p95_ms": latencies[int(len(latencies) * 0.95) - 1] if latencies else None,
    }


def bootstrap_ci(results: list[CaseResult], metric: str, *, rounds: int = 2000,
                 seed: int = 20261126) -> list[float] | None:
    """按**篇**重采样的 95% 置信区间（cluster bootstrap）。

    论文 `2510.08730`：几百条以下用正态近似会严重低估不确定性。
    这里以案例为单位重采样，避免把同一篇文章里的多条事实当成独立样本。
    """
    import random

    usable = [r for r in results if r.accepted and not r.gold_partial]
    if metric == "recall":
        usable = [r for r in results if r.accepted]
    if len(usable) < 2:
        return None

    rng = random.Random(seed)
    samples: list[float] = []
    for _ in range(rounds):
        picked = [usable[rng.randrange(len(usable))] for _ in usable]
        if metric == "precision":
            numerator = sum(r.true_positive for r in picked)
            denominator = sum(r.model_facts for r in picked)
        else:
            numerator = sum(r.covered_gold for r in picked)
            denominator = sum(r.gold_facts for r in picked)
        if denominator:
            samples.append(numerator / denominator)

    if len(samples) < 10:
        return None
    samples.sort()
    low = samples[int(len(samples) * 0.025)]
    high = samples[int(len(samples) * 0.975)]
    return [round(low * 100, 1), round(high * 100, 1)]


def run_recorded(cases: list[Case], path: Path) -> list[CaseResult]:
    """回放已录制的模型输出（每行 {"case_id": ..., "raw": "<模型原始输出>"}）。"""
    recorded: dict[str, str] = {}
    with open(path, encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            item = json.loads(line)
            recorded[item["case_id"]] = item["raw"]

    results: list[CaseResult] = []
    for case in cases:
        raw = recorded.get(case.id)
        if raw is None:
            results.append(rejected(case, "没有录制的输出"))
            continue
        try:
            payload = schema_v1.parse_json_object(raw)
            results.append(score_case(case, payload))
        except ModelOutputInvalidError as exc:
            results.append(rejected(case, str(str(exc)[:120])))
    return results


def run_llm(cases: list[Case], raw_collector: list[dict[str, Any]] | None = None) -> list[CaseResult]:
    provider = build_default_provider()
    if provider is None:
        raise SystemExit(
            "本地模型未配置：需要 YISHENG_LLM_ENABLED=1 与 YISHENG_LLM_MODEL。\n"
            "没有模型时可以先跑：--source recorded --file eval/mock_outputs_v1.jsonl"
        )

    results: list[CaseResult] = []
    for case in cases:
        window_end = min(len(case.text), max(1, config.LLM_INPUT_CHAR_LIMIT))
        window_text = case.text[:window_end]
        request = prompt.build_request(window_text)
        started = time.perf_counter()
        try:
            result = provider.generate(request)
            latency = int((time.perf_counter() - started) * 1000)
            if raw_collector is not None:
                raw_collector.append(
                    {"case_id": case.id, "raw": result.text, "latency_ms": latency, "accepted": True}
                )
            payload = schema_v1.parse_json_object(result.text)
            # 截断时只允许引用窗口内的文本
            normalized_case = Case(
                id=case.id,
                text=case.text,
                facts=[f for f in case.facts if _span(case.text, f["quote"])[1] <= window_end],
                forbidden_in_facts=case.forbidden_in_facts,
                expect_unknowns=case.expect_unknowns,
                tags=case.tags,
                notes=case.notes,
                gold_partial=case.gold_partial,
            )
            results.append(score_case(normalized_case, payload, latency_ms=latency))
        except (ModelUnavailableError, ModelTimeoutError) as exc:
            latency = int((time.perf_counter() - started) * 1000)
            if raw_collector is not None:
                raw_collector.append(
                    {"case_id": case.id, "raw": "", "latency_ms": latency, "accepted": False,
                     "error": f"{type(exc).__name__}: {exc}"}
                )
            results.append(rejected(case, f"{type(exc).__name__}: {exc}", latency_ms=latency))
        except ModelOutputInvalidError as exc:
            latency = int((time.perf_counter() - started) * 1000)
            if raw_collector is not None:
                raw_collector.append(
                    {"case_id": case.id, "raw": getattr(result, "text", ""), "latency_ms": latency,
                     "accepted": False, "error": str(exc)[:200]}
                )
            results.append(rejected(case, str(exc)[:120], latency_ms=latency))
    return results


def run_rule(cases: list[Case]) -> dict[str, Any]:
    """rule-1 的"覆盖面"描述。**不要**与 facts 精确率直接比较。"""
    quote_in_summary = 0
    total_quotes = 0
    date_hits = 0
    for case in cases:
        payload = json.loads(rule_interpret(case.text))
        summary = payload["summary"]
        for fact in case.facts:
            total_quotes += 1
            if fact["quote"] in summary:
                quote_in_summary += 1
        date_hits += sum(1 for d in payload["dates"] if d in case.text)
    return {
        "cases": len(cases),
        "quote_verbatim_in_summary_pct": round(quote_in_summary / total_quotes * 100, 1)
        if total_quotes else None,
        "dates_extracted_total": date_hits,
        "note": "rule-1 不产出 interp-1（没有 facts/引文），上述仅为覆盖面描述，不可与 fact precision 比较",
    }


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

def print_report(cases: list[Case], results: list[CaseResult]) -> None:
    by_id = {c.id: c for c in cases}
    print("=" * 104)
    print(f"{'case':10} {'标签':22} {'接受':4} {'facts':8} {'P':>6} {'R':>6} {'覆盖':>6} {'泄漏':4} {'unknowns':8} 说明")
    print("-" * 104)
    for result in results:
        case = by_id[result.case_id]
        tags = ",".join(case.tags)[:20]
        # gold 不全的案例不显示精确率（未标注的内容不能算模型的错）
        if result.gold_partial:
            p = "—"
        else:
            p = "—" if result.precision is None else f"{result.precision * 100:.0f}%"
        r = "—" if result.recall is None else f"{result.recall * 100:.0f}%"
        cov = "—" if result.coverage is None else f"{result.coverage * 100:.0f}%"
        leak = "是" if result.leaks else ""
        unknown = "是" if result.has_unknowns else ("应为是" if case.expect_unknowns else "")
        note = result.reason or (f"{result.true_positive}/{result.model_facts} TP")
        print(
            f"{result.case_id:10} {tags:22} {'Y' if result.accepted else 'N':4} "
            f"{result.model_facts:>3}/{result.gold_facts:<3} {p:>6} {r:>6} {cov:>6} {leak:4} {unknown:8} {note}"
        )

    print("-" * 104)
    metrics = aggregate(results)
    print(f"案例数            : {metrics['cases']}")
    print(f"接受率            : {metrics['accepted_pct']}%  （{metrics['accepted']}/{metrics['cases']}）")
    precision_ci = metrics.get("fact_precision_ci95")
    recall_ci = metrics.get("fact_recall_ci95")
    print(f"fact 精确率       : {metrics['fact_precision_pct']}%"
          + (f"   95% CI {precision_ci[0]}–{precision_ci[1]}%" if precision_ci else "")
          + "   （仅 gold 完整的案例）")
    print(f"fact 召回率(严格) : {metrics['fact_recall_pct']}%"
          + (f"   95% CI {recall_ci[0]}–{recall_ci[1]}%" if recall_ci else "")
          + "   （1:1 匹配，合并事实会低估）")
    print(f"fact 覆盖率(宽松) : {metrics['fact_coverage_pct']}%   （多对一；与召回率的差距 = 看到了但没拆开）")
    print(f"证据可定位率      : {metrics['evidence_locatable_pct']}%   "
          f"（{metrics['evidence_items_total'] - metrics['evidence_items_dropped']}"
          f"/{metrics['evidence_items_total']} 条；丢弃 {metrics['evidence_items_dropped']}、"
          f"边缘修复 {metrics['evidence_items_repaired']}）")
    print(f"逻辑 lint 违例    : {metrics['logic_violations']} 条（{metrics['logic_violation_rate_pct']}%）"
          f"   —— 数字/否定被抄错，不需要 gold")
    print(f"推测混入 facts    : {metrics['leak_cases']} 个案例 {metrics['leak_case_ids'] or ''}")
    print(f"信息不足如实说明  : {metrics['unknowns_reported_pct']}%")
    if metrics["latency_p50_ms"] is not None:
        print(f"延迟 p50 / p95    : {metrics['latency_p50_ms']} ms / {metrics['latency_p95_ms']} ms")
    print("=" * 104)


def main() -> int:
    parser = argparse.ArgumentParser(description="忆生 · 解释生成器评估")
    parser.add_argument("--cases", default=str(DEFAULT_CASES), help="gold 案例文件（JSONL）")
    parser.add_argument("--source", choices=["recorded", "llm", "rule"], default="recorded")
    parser.add_argument("--file", help="--source recorded 时的录制文件")
    parser.add_argument("--json", help="把聚合指标写到这个 JSON 文件")
    parser.add_argument("--save-raw", help="把模型原始输出写到这个 JSONL 文件（诊断用）")
    parser.add_argument("--only", help="只跑这些案例（逗号分隔，如 case-07,case-08）")
    parser.add_argument("--limit", type=int, help="只跑前 N 个案例")
    args = parser.parse_args()

    cases = load_cases(Path(args.cases))
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        cases = [c for c in cases if c.id in wanted]
        if not cases:
            parser.error(f"--only 没有匹配到案例：{args.only}")
    if args.limit:
        cases = cases[: args.limit]

    if args.source == "rule":
        print(json.dumps(run_rule(cases), ensure_ascii=False, indent=2))
        return 0

    if args.source == "recorded":
        if not args.file:
            parser.error("--source recorded 需要 --file")
        results = run_recorded(cases, Path(args.file))
    else:
        raw: list[dict[str, Any]] = []
        results = run_llm(cases, raw_collector=raw)
        if args.save_raw:
            Path(args.save_raw).write_text(
                "\n".join(json.dumps(item, ensure_ascii=False) for item in raw) + "\n",
                encoding="utf-8",
            )
            print(f"原始输出已写入 {args.save_raw}")

    print_report(cases, results)
    metrics = aggregate(results)
    if args.json:
        Path(args.json).write_text(
            json.dumps({"metrics": metrics, "cases": [r.__dict__ for r in results]}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"已写入 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
