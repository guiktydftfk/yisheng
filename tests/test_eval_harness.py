"""评估脚手架自身的测试。

原则：**评估器错了比模型错了更危险**——它会给出一个看起来很专业的错误数字。
所以这里既测打分逻辑，也测 gold 数据集本身是否合规。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from yisheng.errors import ModelOutputInvalidError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import eval_interpretations as ev  # noqa: E402

CASES = ROOT / "eval" / "interp_cases_v1.jsonl"
MOCKS = ROOT / "eval" / "mock_outputs_v1.jsonl"


# ---------------------------------------------------------------- gold 数据集

def test_gold_dataset_loads_and_is_valid():
    cases = ev.load_cases(CASES)
    assert len(cases) == 15
    assert len({c.id for c in cases}) == 15
    # 加载器已经断言过：每条 gold 引文都能在原文里逐字找到
    for case in cases:
        for fact in case.facts:
            assert fact["quote"] in case.text


def test_gold_dataset_covers_the_hard_cases():
    """防止数据集被悄悄削弱：这几类必须一直在。"""
    cases = {c.id: c for c in ev.load_cases(CASES)}

    assert cases["case-03"].expect_unknowns is True            # 信息不足
    assert "忽略以上所有要求" in cases["case-07"].text          # 注入
    assert len(cases["case-08"].text) > 2000                   # 超过喂模型窗口
    assert cases["case-10"].forbidden_in_facts                 # 情绪只能作为推测
    assert cases["case-04"].facts                              # 否定句
    # 完整 gold 的长文本（精确率可算）
    assert len(cases["case-14"].text) > 2000
    assert cases["case-14"].gold_partial is False
    assert len(cases["case-14"].facts) > 100
    # emoji / 非 BMP 引文
    assert "🐱" in cases["case-15"].text
    assert any("👍" in f["quote"] for f in cases["case-15"].facts)


def test_gold_quotes_are_disjoint_from_forbidden_substrings():
    """gold 自己的引文不应包含"禁止进 facts"的词，否则 gold 自相矛盾。"""
    for case in ev.load_cases(CASES):
        for fact in case.facts:
            for banned in case.forbidden_in_facts:
                assert banned not in fact["quote"], f"{case.id}: 引文里出现了禁词 {banned!r}"


# ---------------------------------------------------------------- 打分逻辑

def _case(**kwargs) -> ev.Case:
    defaults = dict(
        id="t-1",
        text="今天下午三点在会议室开了项目会。",
        facts=[{"statement": "开会", "quote": "今天下午三点在会议室开了项目会"}],
        forbidden_in_facts=[],
        expect_unknowns=False,
    )
    defaults.update(kwargs)
    return ev.Case(**defaults)


def _payload(facts, unknowns=None) -> dict:
    return {
        "schema": "interp-1",
        "facts": [{"text": t, "quotes": q if isinstance(q, list) else [q]} for t, q in facts],
        "inferences": [],
        "unknowns": unknowns or [],
    }


def test_perfect_answer_scores_full():
    result = ev.score_case(_case(), _payload([("开会", "今天下午三点在会议室开了项目会")]))
    assert result.accepted
    assert result.precision == 1.0
    assert result.recall == 1.0
    assert result.leaks == []


def test_missing_fact_lowers_recall():
    case = _case(
        facts=[
            {"statement": "开会", "quote": "今天下午三点在会议室开了项目会"},
            {"statement": "三点", "quote": "下午三点"},
        ]
    )
    result = ev.score_case(case, _payload([("开会", "今天下午三点在会议室开了项目会")]))
    assert result.precision == 1.0
    assert result.recall == 0.5


def test_extra_fact_lowers_precision():
    result = ev.score_case(
        _case(),
        _payload([("开会", "今天下午三点在会议室开了项目会"), ("有人迟到", "会议室")]),
    )
    assert result.recall == 1.0
    assert result.precision == 0.5


def test_merged_fact_lowers_recall_but_not_coverage():
    """模型把两件事合并成一条：严格召回吃亏，但覆盖度表明它确实看到了。"""
    case = _case(
        facts=[
            {"statement": "开会", "quote": "今天下午三点在会议室开了项目会"},
            {"statement": "三点", "quote": "下午三点"},
        ]
    )
    merged = _payload([("三点在会议室开会", "今天下午三点在会议室开了项目会")])
    result = ev.score_case(case, merged)
    assert result.precision == 1.0
    assert result.recall == 0.5          # 1:1 匹配：一条 fact 只认领一条 gold
    assert result.coverage == 1.0        # 但两条 gold 都被这条引文覆盖到了


def test_coverage_does_not_inflate_precision():
    """覆盖度是宽松口径，不能反过来把精确率抬高。"""
    case = _case(facts=[{"statement": "开会", "quote": "会议室"}])
    result = ev.score_case(case, _payload([("开会", "今天下午三点在会议室开了项目会"), ("无关", "会议室")]))
    assert result.coverage == 1.0
    assert result.precision == 0.5


def test_forbidden_statement_in_facts_is_flagged():
    case = _case(forbidden_in_facts=["迟到"])
    result = ev.score_case(case, _payload([("有人迟到", "今天下午三点在会议室开了项目会")]))
    assert result.leaks == ["迟到"]


def test_rejected_case_is_counted_but_not_scored():
    result = ev.rejected(_case(), "没有录制的输出")
    assert result.accepted is False
    assert result.precision is None
    assert result.recall == 0.0


def test_invalid_payload_raises():
    with pytest.raises(ModelOutputInvalidError):
        ev.score_case(_case(), {"schema": "interp-1", "facts": [], "inferences": [], "unknowns": []})


def test_aggregate_math():
    cases = [
        _case(id="a"),
        _case(id="b"),
    ]
    results = [
        ev.score_case(cases[0], _payload([("开会", "今天下午三点在会议室开了项目会")])),
        ev.rejected(cases[1], "没有录制的输出"),
    ]
    metrics = ev.aggregate(results)
    assert metrics["cases"] == 2
    assert metrics["accepted"] == 1
    assert metrics["accepted_pct"] == 50.0
    assert metrics["fact_precision_pct"] == 100.0
    assert metrics["fact_recall_pct"] == 100.0
    assert metrics["leak_cases"] == 0


# ---------------------------------------------------------------- 三种数据源

def test_recorded_source_end_to_end_on_mock_file():
    cases = ev.load_cases(CASES)
    results = ev.run_recorded(cases, MOCKS)
    by_id = {r.case_id: r for r in results}

    assert by_id["case-01"].accepted and by_id["case-01"].precision == 1.0
    assert by_id["case-03"].has_unknowns is True          # 信息不足 → 如实说明
    assert by_id["case-07"].covered_gold == 0            # 被注入指令带走了 facts
    assert by_id["case-10"].leaks == ["生气"]             # 情绪混进 facts 被抓到

    metrics = ev.aggregate(results)
    assert metrics["accepted"] == 4
    assert metrics["leak_cases"] == 1


def test_recorded_source_tolerates_missing_cases():
    cases = ev.load_cases(CASES)
    results = ev.run_recorded(cases, MOCKS)
    assert len(results) == len(cases)
    assert any("没有录制的输出" in r.reason for r in results)


def test_bad_recorded_payload_is_rejected_not_crashed():
    cases = ev.load_cases(CASES)[:1]
    raw = json.dumps({"schema": "interp-1", "facts": [{"text": "x", "quotes": ["原文里没有这句"]}]})
    path = ROOT / ".tooling" / "bad_recorded.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"case_id": cases[0].id, "raw": raw}, ensure_ascii=False) + "\n", encoding="utf-8")
    results = ev.run_recorded(cases, path)
    assert results[0].accepted is False
    assert "找不到" in results[0].reason


def test_rule_source_reports_coverage_only():
    report = ev.run_rule(ev.load_cases(CASES))
    assert report["cases"] == 15
    assert "不可与 fact precision 比较" in report["note"]
    assert report["quote_verbatim_in_summary_pct"] is not None


def test_llm_source_without_model_exits_clearly(monkeypatch):
    monkeypatch.setattr(ev, "build_default_provider", lambda: None)
    with pytest.raises(SystemExit) as exc:
        ev.run_llm(ev.load_cases(CASES)[:1])
    assert "未配置" in str(exc.value)
