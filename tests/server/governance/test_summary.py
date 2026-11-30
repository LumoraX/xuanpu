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
