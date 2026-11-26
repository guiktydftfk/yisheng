"""D-006 分级保真的测试。

原则：**记忆可以模糊，但不能造假。**
  * 某条内容的引文核验不了 → 丢掉那一条，保留其余（degraded）；
  * 丢得太多（> 30%）→ 说明它不是在写这篇原文，整条拒绝；
  * 存进库的内容里绝不出现无法核验的引文。
"""

from __future__ import annotations

import json

import pytest

from yisheng import config
from yisheng.errors import ModelOutputInvalidError
from yisheng.llm import schema_v1

TEXT = (
    "今天早上七点我去了菜市场，买了三斤西红柿，花了十二块钱。"
    "中午在家煮了一锅面条。"
    "下午去图书馆还了三本书。"
    "傍晚在小区门口遇到老陈，他说他家的狗最近总叫。"
    "晚上把阳台上的花浇了一遍。"
)

GOOD = [
    ("去菜市场买了西红柿", "今天早上七点我去了菜市场，买了三斤西红柿，花了十二块钱"),
    ("煮了一锅面条", "中午在家煮了一锅面条"),
    ("去图书馆还了三本书", "下午去图书馆还了三本书"),
    ("遇到老陈", "傍晚在小区门口遇到老陈"),
    ("给花浇水", "晚上把阳台上的花浇了一遍"),
]
BAD_QUOTE = "早上我去了一趟菜市场"      # 原文里没有（改写）


def _payload(pairs: list[tuple[str, str]]) -> dict:
    return {
        "schema": "interp-1",
        "facts": [{"text": t, "quotes": [q]} for t, q in pairs],
        "unknowns": [],
    }


# ---------------------------------------------------------------- 降级

def test_one_bad_of_five_is_degraded():
    pairs = GOOD[:4] + [("去菜市场", BAD_QUOTE)]      # 1/5 = 20% ≤ 30%
    content, report = schema_v1.normalize_detailed(_payload(pairs), original=TEXT)
    assert report["fidelity"] == schema_v1.FIDELITY_DEGRADED
    assert report["dropped_items"] == 1
    assert report["total_items"] == 5
    assert len(content["facts"]) == 4
    assert report["reasons"] and "facts[4]" in report["reasons"][0]


def test_degraded_content_has_no_unverifiable_quote():
    """核心保证：降级后存下来的每条引文都能在原文上切出来。"""
    pairs = GOOD[:4] + [("去菜市场", BAD_QUOTE)]
    content, _ = schema_v1.normalize_detailed(_payload(pairs), original=TEXT)
    for fact in content["facts"]:
        for ev in fact["evidence"]:
            assert TEXT[ev["start"]:ev["end"]] == ev["quote"]


def test_two_bad_of_five_is_rejected():
    """2/5 = 40% > 30% → 说明它不是在写这篇原文。"""
    pairs = GOOD[:3] + [("a", BAD_QUOTE), ("b", "晚上给花浇了水")]
    with pytest.raises(ModelOutputInvalidError, match="整条拒绝"):
        schema_v1.normalize_detailed(_payload(pairs), original=TEXT)


def test_threshold_is_configurable():
    pairs = GOOD[:3] + [("a", BAD_QUOTE), ("b", "晚上给花浇了水")]   # 40%
    content, report = schema_v1.normalize_detailed(
        _payload(pairs), original=TEXT, max_drop_ratio=0.5
    )
    assert report["dropped_items"] == 2
    assert len(content["facts"]) == 3


def test_all_good_is_verified():
    content, report = schema_v1.normalize_detailed(_payload(GOOD), original=TEXT)
    assert report["fidelity"] == schema_v1.FIDELITY_VERIFIED
    assert report["dropped_items"] == 0
    assert len(content["facts"]) == 5


def test_repaired_quotes_mark_fidelity_repaired():
    # 原文这里以「。」结尾，模型写了「！」→ 走边缘修复，不是精确命中
    pairs = [("去菜市场", "今天早上七点我去了菜市场，买了三斤西红柿，花了十二块钱！")]
    content, report = schema_v1.normalize_detailed(_payload(pairs), original=TEXT)
    assert report["fidelity"] == schema_v1.FIDELITY_REPAIRED
    assert report["repairs"]["count"] == 1
    assert content["facts"][0]["evidence"][0]["repaired"] is True


# ---------------------------------------------------------------- 边界

def test_single_item_bad_is_still_rejected():
    """只有一条内容还核验不了 → 100% 丢弃，必须拒绝。"""
    with pytest.raises(ModelOutputInvalidError):
        schema_v1.normalize_detailed(_payload([("a", BAD_QUOTE)]), original=TEXT)


def test_bad_entity_is_dropped_without_affecting_ratio():
    payload = _payload(GOOD)
    payload["entities"] = [{"name": "菜市场", "type": "place", "quotes": ["不存在的地方"]}]
    content, report = schema_v1.normalize_detailed(payload, original=TEXT)
    assert report["fidelity"] == schema_v1.FIDELITY_VERIFIED   # 辅助信息不计入比例
    assert report["dropped_aux"] == 1
    assert content["entities"] == []


def test_bad_basis_drops_only_that_inference():
    payload = _payload(GOOD[:4])
    payload["inferences"] = [
        {"text": "老陈很担心他的狗", "basis": ["他说他家的狗最近总叫"], "confidence": "medium"},
        {"text": "老陈要搬家", "basis": ["他要搬去别的城市"], "confidence": "low"},
    ]
    content, report = schema_v1.normalize_detailed(payload, original=TEXT)
    assert report["dropped_items"] == 1          # 1/6 = 17%
    assert len(content["inferences"]) == 1
    assert content["inferences"][0]["text"] == "老陈很担心他的狗"


def test_dropping_everything_is_rejected():
    """全部被丢弃且没有 unknowns → 等于什么都没说。"""
    payload = _payload([("a", BAD_QUOTE), ("b", "菜市场买西红柿")])
    payload["unknowns"] = []
    with pytest.raises(ModelOutputInvalidError):
        schema_v1.normalize_detailed(payload, original=TEXT, max_drop_ratio=0.9)


# ---------------------------------------------------------------- 服务接线

def test_service_records_fidelity_in_meta(client, conn, monkeypatch):
    from tests.test_phase2b_llm_prep import FakeProvider, SAMPLE
    from yisheng.services import interpretation_service

    # SAMPLE 里只有一句真话可引；其余三条引文核验不了 → 丢弃比例过高会被拒。
    # 这里构造 4 条内容、1 条坏 → 25% ≤ 30% → degraded。
    payload = json.dumps(
        {
            "schema": "interp-1",
            "facts": [
                {"text": "a", "quotes": ["晚上和朋友聊到鲸歌"]},
                {"text": "b", "quotes": ["他说 52 赫兹那头鲸很孤独"]},
                {"text": "c", "quotes": ["那头鲸很孤独"]},
                {"text": "d", "quotes": ["他们聊到了海洋"]},
            ],
            "unknowns": [],
        },
        ensure_ascii=False,
    )
    monkeypatch.setattr(interpretation_service, "build_default_provider", lambda: FakeProvider(text=payload))
    exp = client.post("/observe", json={"content": SAMPLE}).json()
    r = client.post("/interpretations", json={"experience_id": exp["id"], "generator_kind": "llm"})
    assert r.status_code == 201, r.text

    meta = json.loads(client.get(f"/interpretations/{r.json()['id']}").json()["generator_meta"])
    assert meta["fidelity"] == "degraded"
    assert meta["dropped_items"] == 1
    assert meta["total_items"] == 4
    assert meta["drop_ratio"] == 0.25
    assert meta["drop_reasons"]


def test_service_rejects_when_drop_ratio_too_high(client, conn, monkeypatch):
    from tests.test_phase2b_llm_prep import FakeProvider, SAMPLE
    from yisheng.services import interpretation_service

    payload = json.dumps(
        {
            "schema": "interp-1",
            "facts": [
                {"text": "a", "quotes": ["他们聊到了海洋"]},
                {"text": "b", "quotes": ["海洋非常深"]},
            ],
            "unknowns": [],
        },
        ensure_ascii=False,
    )
    monkeypatch.setattr(interpretation_service, "build_default_provider", lambda: FakeProvider(text=payload))
    exp = client.post("/observe", json={"content": SAMPLE}).json()
    r = client.post("/interpretations", json={"experience_id": exp["id"], "generator_kind": "llm"})
    assert r.status_code == 500
    assert r.json()["error"] == "model_output_invalid"
    assert __import__("yisheng.db.repository", fromlist=["x"]).count_interpretations(conn, exp["id"]) == 0


def test_max_drop_ratio_default_is_30_percent():
    assert config.INTERPRETATION_MAX_DROP_RATIO == 0.3
