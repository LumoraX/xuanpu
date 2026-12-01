"""出处核对的测试：没有依据的事实改成待核实，推测加前缀。"""

from __future__ import annotations

from server.contexts.steward.domain.claims import ButlerReply, Claim, verify_claims


def test_fact_without_known_assertion_becomes_pending() -> None:
    """事实没有已知断言就改成待核实，并在回复里标出。"""
    r = verify_claims(ButlerReply("老张下周到。", (Claim("老张下周到", "fact", None),)), known=set())
    assert r.claims[0].kind == "pending" and "（待核实）" in r.text


def test_fact_with_known_assertion_kept() -> None:
    """有已知断言的事实原样保留。"""
    r = verify_claims(
        ButlerReply("老张下周到。", (Claim("老张下周到", "fact", "as_1"),)), known={"as_1"})
    assert r.claims[0].kind == "fact" and r.text == "老张下周到。"


def test_claim_not_in_text_dropped() -> None:
    """文字里找不到的 claim 被丢掉。"""
    r = verify_claims(ButlerReply("好的。", (Claim("别的话", "fact", "as_1"),)), known={"as_1"})
    assert r.claims == ()


def test_inference_gets_prefix() -> None:
    """推测句前加「我推测」。"""
    r = verify_claims(
        ButlerReply("他会迟到。", (Claim("他会迟到", "inference", None),)), known=set())
    assert "我推测他会迟到" in r.text


def test_inference_with_prefix_not_doubled() -> None:
    """已有「我推测」时不重复加。"""
    r = verify_claims(
        ButlerReply("我推测他会迟到。", (Claim("他会迟到", "inference", None),)), known=set())
    assert r.text.count("我推测") == 1


def test_whitespace_collapsed_when_matching() -> None:
    """匹配前把连续空白压成一个。"""
    r = verify_claims(
        ButlerReply("老张  下周到。", (Claim("老张 下周到", "fact", None),)), known=set())
    assert r.claims[0].kind == "pending" and "（待核实）" in r.text


def test_pending_claim_with_terminator_marks_own_sentence() -> None:
    """主张自带句末标点时，标记插在它自己的标点前，不落到下一句。"""
    r = verify_claims(
        ButlerReply("老张下周到。别的事。", (Claim("老张下周到。", "fact", None),)), known=set())
    assert r.text == "老张下周到（待核实）。别的事。"


def test_pending_claim_without_terminator_in_two_sentences() -> None:
    """主张不带标点时，标记插在它所在句的句末标点前。"""
    r = verify_claims(
        ButlerReply("老张下周到。别的事。", (Claim("老张下周到", "fact", None),)), known=set())
    assert r.text == "老张下周到（待核实）。别的事。"
