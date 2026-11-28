"""逻辑 lint 的测试：数字与否定有没有被抄错。

这是"看起来蠢"的最主要来源，而且**不需要 gold** 就能机械判定。
"""

from __future__ import annotations

from yisheng.llm import logic_lint


# ---------------------------------------------------------------- 数字

def test_number_missing_from_quote_is_flagged():
    problems = logic_lint.lint_fact("血压是 118 和 76", "今天早上我量了血压，是 118 和 67")
    assert any("76" in p for p in problems)


def test_number_present_in_quote_passes():
    assert logic_lint.lint_fact("血压是 118 和 76", "我量了血压，是 118 和 76") == []


def test_model_name_digits_are_ignored():
    """Z9GT / XPS13Pro9320 里的数字不算数量，不该误报。"""
    assert logic_lint.lint_fact("试驾了 Z9GT", "我第一个试驾的是腾势Z9GT") == []
    assert logic_lint.lint_fact("买到了 XPS13Pro9320", "买到了这台9320") == []


def test_decimal_number_is_checked():
    problems = logic_lint.lint_fact("花了 3.5 元", "花了 3.8 元")
    assert problems


def test_cjk_name_digit_is_known_false_positive():
    """已知误报：中文名+数字（星野2）。当前接受为 0.6% 的噪声。"""
    problems = logic_lint.lint_fact("选择星野2是因为颜值", "看中了这款耳机的颜值")
    assert problems     # 确实会报——记录为已知边界


# ---------------------------------------------------------------- 否定

def test_dropped_negation_is_flagged():
    problems = logic_lint.lint_fact("没有参加周五的会议", "我参加了周五的会议")
    assert any("否定" in p for p in problems)


def test_negation_preserved_passes():
    assert logic_lint.lint_fact("没有参加周五的会议", "我没有参加周五的会议") == []


def test_false_friend_negation_not_flagged():
    """『不错/不过/不得不』是肯定义，不能当成否定。"""
    assert logic_lint.lint_fact("特效和画面不错", "特效和画面还是挺顶的") == []
    assert logic_lint.lint_fact("不得不推迟", "结果不得不推迟到两三个月一换") == []


def test_reverse_direction_not_checked():
    """引文有否定、事实没有（『拒绝』←『不用了』）是合理改写，不报。"""
    assert logic_lint.lint_fact("拒绝了一起吃饭的邀请", "他说不用了") == []


# ---------------------------------------------------------------- 全量

def test_lint_content_reports_field_paths():
    content = {
        "facts": [{"text": "血压 118 和 76", "evidence": [{"quote": "118 和 67"}]}],
        "inferences": [{"text": "他拒绝了", "basis": [{"quote": "他说不用了"}]}],
    }
    violations = logic_lint.lint_content(content)
    assert len(violations) == 1
    assert violations[0]["field"] == "facts[0]"
