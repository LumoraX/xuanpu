"""``XUANPU_TEST_V1``：第一版开关默认开着；``off`` 把默认值改成关着跑全量，验旧形态。"""

from __future__ import annotations

import pytest

from tests.conftest import v1_forced_off


@pytest.mark.parametrize(("raw", "expected"), [("", False), ("on", False), (" OFF ", True),
                                                ("off", True)])
def test_v1_forced_off_parses(raw: str, expected: bool) -> None:
    """空与 on 不动（默认本来就开），off 改成关（不分大小写、去空白）。"""
    assert v1_forced_off(raw) is expected


def test_v1_forced_off_rejects_other_values() -> None:
    """别的取值是用法错误，不当作开着或关着。"""
    with pytest.raises(pytest.UsageError, match="XUANPU_TEST_V1"):
        v1_forced_off("yes")
