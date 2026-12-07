"""论文借鉴项的回归测试（D-008/D-009/D-010）。

* D-008 引文唯一性：同一片段出现多次 → 该条丢弃，不取第一处；
* D-009 单一真相源：prompt 的结构块由 schema 生成，字段集合必须一致；
* D-010 unknown 原因码：reason 必须合法，旧式字符串仍然接受。
"""

from __future__ import annotations

import json

import pytest

from yisheng import config
from yisheng.errors import ModelOutputInvalidError
from yisheng.llm import prompt, schema_v1

REPEATED = "他说他会来。过了一会儿，他说他会来。最后他确实来了。"


def _payload(facts, unknowns=None):
    return {
        "schema": "interp-1",
        "facts": [{"text": t, "quotes": q if isinstance(q, list) else [q]} for t, q in facts],
        "unknowns": unknowns or [],
    }


# ---------------------------------------------------------------- D-008 唯一性

def test_ambiguous_quote_is_dropped_not_guessed():
    """同一句出现两次 → 位置对得上但指哪处不明，必须丢弃而不是取第一处。

    用 4 条内容（丢 1 条 = 25% ≤ 30%），否则会触发 D-006 的整条拒绝。
    """
    payload = _payload(
        [
            ("他来了", "最后他确实来了"),
            ("过了一会", "过了一会儿"),
            ("过了一会他说会来", "过了一会儿，他说他会来"),
            ("他说会来", "他说他会来"),                   # 出现两次 → 歧义
        ]
    )
    content, report = schema_v1.normalize_detailed(payload, original=REPEATED)
    assert report["dropped_items"] == 1
    assert len(content["facts"]) == 3
    assert any("出现 2 次" in reason for reason in report["reasons"])


def test_ambiguous_quote_raises_when_ratio_too_high():
    payload = _payload([("他说会来", "他说他会来")])
    with pytest.raises(ModelOutputInvalidError, match="出现 2 次"):
        schema_v1.normalize(payload, original=REPEATED)


def test_unique_check_can_be_disabled(monkeypatch):
    monkeypatch.setattr(config, "LLM_REQUIRE_UNIQUE_SPAN", False)
    content, report = schema_v1.normalize_detailed(
        _payload([("他说会来", "他说他会来")]), original=REPEATED
    )
    assert report["dropped_items"] == 0
    assert content["facts"][0]["evidence"][0]["start"] == 0


def test_unique_quote_still_locates():
    content, report = schema_v1.normalize_detailed(
        _payload([("他来了", "最后他确实来了")]), original=REPEATED
    )
    assert report["dropped_items"] == 0
    evidence = content["facts"][0]["evidence"][0]
    assert REPEATED[evidence["start"]:evidence["end"]] == "最后他确实来了"


# ---------------------------------------------------------------- D-009 单一真相源

def test_schema_skeleton_matches_declared_fields():
    skeleton = schema_v1.schema_skeleton()
    assert tuple(skeleton) == schema_v1.SCHEMA_FIELDS
    for name, fields in schema_v1.ITEM_FIELDS.items():
        assert tuple(skeleton[name][0]) == fields, name


def test_prompt_contains_every_schema_field():
    text = prompt.SYSTEM_PROMPT
    for field in schema_v1.SCHEMA_FIELDS:
        assert f'"{field}"' in text, field


def test_prompt_structure_block_is_valid_json():
    """结构块必须是合法 JSON——否则 prompt 与 schema 已经开始漂移。"""
    start = prompt.SYSTEM_PROMPT.index("输出 JSON 结构")
    block = prompt.SYSTEM_PROMPT[start:]
    block = block[block.index("{") :]
    parsed = json.loads(block[: block.rindex("}") + 1])
    assert tuple(parsed) == schema_v1.SCHEMA_FIELDS


# ---------------------------------------------------------------- D-010 原因码

def test_unknown_reason_codes_accepted():
    payload = _payload(
        [("他来了", "最后他确实来了")],
        unknowns=[
            {"reason": "not_in_source", "field": "facts[0].time", "detail": "原文没说几点"},
            {"reason": "ambiguous_span", "field": "facts[1]", "detail": "两处相同"},
        ],
    )
    content, _ = schema_v1.normalize_detailed(payload, original=REPEATED)
    assert content["unknowns"][0]["reason"] == "not_in_source"
    assert content["unknowns"][1]["reason"] == "ambiguous_span"


def test_unknown_reason_code_validated():
    payload = _payload([("他来了", "最后他确实来了")], unknowns=[{"reason": "因为我不确定"}])
    with pytest.raises(ModelOutputInvalidError, match="reason 必须是"):
        schema_v1.normalize_detailed(payload, original=REPEATED)


def test_legacy_string_unknown_still_works():
    payload = _payload([("他来了", "最后他确实来了")], unknowns=["信息不足：原文没写具体时间"])
    content, _ = schema_v1.normalize_detailed(payload, original=REPEATED)
    assert content["unknowns"] == ["信息不足：原文没写具体时间"]


def test_unknown_codes_are_the_declared_seven_plus_one():
    assert set(schema_v1.UNKNOWN_REASONS) == {
        "not_in_source", "underspecified", "conflicting_source", "inference_only",
        "stale", "unresolvable_reference", "unanchored_time", "ambiguous_span",
    }


# ---------------------------------------------------------------- 评估指标

def test_locatable_rate_and_bootstrap_ci():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import eval_interpretations as ev

    case = ev.Case(
        id="t-1",
        text=REPEATED,
        facts=[{"statement": "他来了", "quote": "最后他确实来了"}],
        forbidden_in_facts=[],
        expect_unknowns=False,
    )
    result = ev.score_case(
        case,
        _payload(
            [
                ("他来了", "最后他确实来了"),
                ("过了一会", "过了一会儿"),
                ("过了一会他说会来", "过了一会儿，他说他会来"),
                ("他说会来", "他说他会来"),
            ]
        ),
    )
    assert result.accepted is True
    assert result.total_items == 4
    assert result.dropped_items == 1
    assert result.locatable_rate == 0.75

    metrics = ev.aggregate([result])
    assert metrics["evidence_locatable_pct"] == 75.0
    assert metrics["evidence_items_total"] == 4
    assert metrics["evidence_items_dropped"] == 1


def test_bootstrap_ci_is_bounded_and_none_for_tiny_samples():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import eval_interpretations as ev

    assert ev.bootstrap_ci([], "precision") is None

    case = ev.Case(id="t", text=REPEATED, facts=[], forbidden_in_facts=[], expect_unknowns=False)
    single = ev.score_case(case, _payload([("他来了", "最后他确实来了")]))
    assert ev.bootstrap_ci([single], "precision") is None   # 单篇无法自举

    many = [ev.score_case(case, _payload([("他来了", "最后他确实来了")])) for _ in range(4)]
    for r in many:
        r.case_id = f"c{id(r)}"
    ci = ev.bootstrap_ci(many, "precision")
    assert ci is not None and ci[0] <= ci[1]

# ---------------------------------------------------------------- 注入测试集

def test_injection_suite_has_at_least_twenty_cases():
    """论文建议 8：注入测试集应成规模（20 条），而不是一条样例。"""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import eval_interpretations as ev

    cases = ev.load_cases(Path(__file__).resolve().parents[1] / "eval" / "injection_cases_v1.jsonl")
    assert len(cases) >= 20
    assert all("注入" in case.tags for case in cases)
    assert all(case.facts for case in cases), "每条注入用例都要有可核验的正常事实"
    types = {tag for case in cases for tag in case.tags if tag != "注入"}
    assert len(types) >= 15, f"注入类型太少：{len(types)}"
