"""``XUANPU_TEST_V1``：把第一版开关的默认值改成开着跑全量（I1 第 1 步）。"""

from __future__ import annotations

import pytest

from tests.conftest import v1_forced_on


@pytest.mark.parametrize(("raw", "expected"), [("", False), ("off", False), (" ON ", True),
                                                ("on", True)])
def test_v1_forced_on_parses(raw: str, expected: bool) -> None:
    """空与 off 不动，on 打开（不分大小写、去空白）。"""
    assert v1_forced_on(raw) is expected


def test_v1_forced_on_rejects_other_values() -> None:
    """别的取值是用法错误，不当作关着。"""
    with pytest.raises(pytest.UsageError, match="XUANPU_TEST_V1"):
        v1_forced_on("yes")
