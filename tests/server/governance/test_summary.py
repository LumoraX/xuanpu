"""摘要校验的测试。"""

from __future__ import annotations

import pytest

from server.contexts.governance.domain.summary import check_summary


def test_ok_summary_returned_as_is() -> None:
    """正常摘要原样返回，200 字恰好通过。"""
    assert check_summary("改了标题") == "改了标题"
    assert check_summary("字" * 200) == "字" * 200


@pytest.mark.parametrize("text", [
    "字" * 201, "", "key sk-abcdefghijklmnop", "Bearer abc.def", "a3f" * 12,
    "token ghp_abcdefgh12345678", "xoxb-12345-abcde",
])
def test_bad_summary_rejected(text: str) -> None:
    """空、超长、形似凭据都抛 ValueError。"""
    with pytest.raises(ValueError):
        check_summary(text)


@pytest.mark.parametrize("text", [
    "claude-opus-5-5-20261130-preview", "governance_pending_decisions_query",
    "字" * 40, "g" * 40,
])
def test_long_identifiers_pass(text: str) -> None:
    """普通长标识符、没有数字的长单词不算凭据。"""
    assert check_summary(text) == text


@pytest.mark.parametrize("text", ["Zm9vYmFy" * 5, "x" * 20 + "9" + "y" * 20, "a3f" * 12])
def test_digit_letter_runs_rejected(text: str) -> None:
    """32 位以上既有数字又有字母的连续段被拒。"""
    with pytest.raises(ValueError):
        check_summary(text)
