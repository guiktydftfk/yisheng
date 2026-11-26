"""引文修复（D-005）的测试。

底线：修复只发生在**边缘**（标点/空白/开头标签），存进库的必须仍是**原文片段**；
内部改写（改字、重复、合并换行）不修复，仍然整条拒绝。
"""

from __future__ import annotations

import json

import pytest

from yisheng.errors import ModelOutputInvalidError
from yisheng.llm import schema_v1

ORIGINAL = (
    "那么我就推荐一个实用的小工具，让你永远告别“糊图图”的困扰。"
    "Upacay，一款开源的免费图像超分工具，并且算是我接触过的操作最简单的AI工具。"
    "后果直接黑屏，不得不重启。"
    "TranslucentTB可以让任务栏变成只显示软件图标的小透明。"
)


def _payload(quote: str) -> dict:
    return {
        "schema": "interp-1",
        "facts": [{"text": "测试", "quotes": [quote]}],
        "unknowns": [],
    }


def _evidence(quote: str) -> dict:
    return schema_v1.normalize(_payload(quote), original=ORIGINAL)["facts"][0]["evidence"][0]


# ---------------------------------------------------------------- 会修的

def test_exact_quote_is_not_repaired():
    ev = _evidence("Upacay，一款开源的免费图像超分工具")
    assert ev["quote"] == "Upacay，一款开源的免费图像超分工具"
    assert "repaired" not in ev


def test_trailing_period_is_repaired():
    """模型补了个句号（原文是逗号）→ 去掉句号后能定位，存的是原文片段。"""
    ev = _evidence("Upacay，一款开源的免费图像超分工具。")
    assert ev["repaired"] is True
    assert ev["repair_rule"] == "trim_trailing_punct"
    assert ev["quote"] == "Upacay，一款开源的免费图像超分工具"
    assert ORIGINAL[ev["start"]:ev["end"]] == ev["quote"]


def test_leading_label_is_stripped():
    """模型把图片说明「后果」拼进了引文 → 去掉标签后定位。"""
    ev = _evidence("后果：直接黑屏，不得不重启")
    assert ev["repaired"] is True
    assert "strip_label" in ev["repair_rule"]
    assert ev["quote"] == "直接黑屏，不得不重启"
    assert ORIGINAL[ev["start"]:ev["end"]] == ev["quote"]


def test_surrounding_whitespace_is_stripped_before_locating():
    """模型引文的首尾空白在校验前就被去掉，所以不需要走修复。"""
    ev = _evidence("  TranslucentTB可以让任务栏变成只显示软件图标的小透明。  ")
    assert ev["quote"] == "TranslucentTB可以让任务栏变成只显示软件图标的小透明。"
    assert "repaired" not in ev


def test_locate_handles_whitespace_directly():
    """直接调用 _locate 时（未经 _quotes_of 归一化），空白由修复规则处理。"""
    ev = schema_v1._locate(ORIGINAL, 0, len(ORIGINAL), "  TranslucentTB可以让任务栏变成只显示软件图标的小透明。  ")
    assert ev["repaired"] is True
    assert ev["repair_rule"] == "trim_whitespace"
    assert ORIGINAL[ev["start"]:ev["end"]] == ev["quote"]


def test_repaired_evidence_still_slices_back_to_original():
    """这是本次决策的核心保证：修复后的引文仍能在原文上切出来。"""
    for quote in (
        "Upacay，一款开源的免费图像超分工具。",
        "后果：直接黑屏，不得不重启",
        "推荐一个实用的小工具，让你永远告别“糊图图”的困扰！",
    ):
        ev = _evidence(quote)
        assert ORIGINAL[ev["start"]:ev["end"]] == ev["quote"]


# ---------------------------------------------------------------- 不会修的

def test_internal_rewrite_is_still_rejected():
    """改字/重复属于内部改写，不在修复范围内。"""
    with pytest.raises(ModelOutputInvalidError):
        _evidence("那么我就推荐一个好用的小工具，让你永远告别“糊图图”的困扰。")


def test_merged_newline_is_still_rejected():
    original = "现在向我们走来的是：土豆炖牛肉！\n\n作为第二份打开的主食，这份土豆炖牛肉很香。"
    payload = {
        "schema": "interp-1",
        "facts": [{"text": "测试", "quotes": ["土豆炖牛肉！作为第二份打开的主食"]}],
        "unknowns": [],
    }
    with pytest.raises(ModelOutputInvalidError):
        schema_v1.normalize(payload, original=original)


def test_too_short_after_repair_is_rejected():
    """修复后只剩几个字就不算修复，仍然拒绝（避免匹配到偶然片段）。"""
    with pytest.raises(ModelOutputInvalidError):
        _evidence("的重")


def test_repair_never_invents_text():
    """修复只做减法：返回的引文必须是模型原文的**前缀/去标签结果**，不能凭空补字。"""
    model_quote = "后果：直接黑屏，不得不重启"
    ev = _evidence(model_quote)
    assert ev["quote"] in model_quote


# ---------------------------------------------------------------- 统计与接线

def test_repair_summary_counts_rules():
    payload = {
        "schema": "interp-1",
        "facts": [
            {"text": "a", "quotes": ["Upacay，一款开源的免费图像超分工具。"]},
            {"text": "b", "quotes": ["后果：直接黑屏，不得不重启"]},
            {"text": "c", "quotes": ["TranslucentTB可以让任务栏变成只显示软件图标的小透明"]},
        ],
        "unknowns": [],
    }
    normalized = schema_v1.normalize(payload, original=ORIGINAL)
    summary = schema_v1.repair_summary(normalized)
    assert summary["count"] == 2
    assert summary["rules"]["trim_trailing_punct"] == 1
    assert sum(summary["rules"].values()) == 2


def test_service_records_quote_repair_in_meta(client, conn, monkeypatch):
    """端到端：meta 里要有 quote_repair 计数。"""
    from yisheng.services import interpretation_service
    from tests.test_phase2b_llm_prep import FakeProvider, SAMPLE

    payload = json.dumps(
        {
            "schema": "interp-1",
            "facts": [{"text": "聊到鲸歌", "quotes": ["晚上和朋友聊到鲸歌。"]}],
            "unknowns": [],
        },
        ensure_ascii=False,
    )
    monkeypatch.setattr(interpretation_service, "build_default_provider", lambda: FakeProvider(text=payload))
    exp = client.post("/observe", json={"content": SAMPLE}).json()
    r = client.post("/interpretations", json={"experience_id": exp["id"], "generator_kind": "llm"})
    assert r.status_code == 201, r.text

    detail = client.get(f"/interpretations/{r.json()['id']}").json()
    meta = json.loads(detail["generator_meta"])
    assert meta["quote_repair"]["count"] == 1
    content = json.loads(detail["content"])
    evidence = content["facts"][0]["evidence"][0]
    assert evidence["repaired"] is True
    assert SAMPLE[evidence["start"]:evidence["end"]] == evidence["quote"]
