"""比对规则（N7 设计稿第 5.6 节；第 6.1 节第 8 条）：纯领域的核对与结论拼接。"""

from __future__ import annotations

from server.contexts.workshop.application.sections import blocks
from server.contexts.workshop.domain.consult import (
    compare_problems,
    compose_conclusion,
    parse_compare,
)
from tests.server.workshop.research.support import compare_md

NAMES = ["文档匠人", "调研匠人"]
ORIGINAL = {"文档匠人": "这份合同对我们有利，违约金对等", "调研匠人": "这份合同对我们不利，违约金过高"}
SPLITS = ["【文档匠人】认为有利，【调研匠人】认为不利", "【调研匠人】说违约金过高，【文档匠人】说对等"]


def _check(name: str, data: bytes) -> tuple[str, ...]:
    """按规则核对一份比对报告。"""
    return compare_problems(parse_compare(blocks("md", data)), file_name=name,
                            conclusions=ORIGINAL)


def test_good_compare_passes_and_conclusion_says_k() -> None:
    """合格：结论以「有 2 处分歧，要你来定」开头、分歧两条原文、不超过 1000 字。"""
    name, data = compare_md(NAMES, list(ORIGINAL.values()), splits=SPLITS,
                            summary="\n".join(["比对" * 90] * 10))
    assert name == "会诊比对（2 处分歧）.md"
    assert _check(name, data) == ()
    doc = parse_compare(blocks("md", data))
    conclusion = compose_conclusion(doc)
    assert conclusion.startswith("几位匠人有 2 处分歧，要你来定。")
    assert doc.real("分歧") == SPLITS and len(conclusion) <= 1000


def test_no_disagreement_says_agreed() -> None:
    """「分歧」只有一条「无」：K=0，结论说一致。"""
    name, data = compare_md(NAMES, list(ORIGINAL.values()), splits=["无"])
    assert name == "会诊比对（0 处分歧）.md" and _check(name, data) == ()
    assert compose_conclusion(parse_compare(blocks("md", data))).startswith("几位匠人结论一致。")


def test_missing_section_rejected() -> None:
    """缺「分歧」节。"""
    name, data = compare_md(NAMES, list(ORIGINAL.values()))
    cut = data.split(b"# \xe5\x88\x86\xe6\xad\xa7")[0]  # 去掉「# 分歧」及以后
    assert any("分歧" in p for p in _check(name, cut))


def test_invented_conclusion_rejected() -> None:
    """某位的结论与原文没有 6 字连续相同。"""
    name, data = compare_md(NAMES, ["这份合同对我们有利，违约金对等", "完全编出来的别的说法啊"])
    assert any("摘录原文" in p for p in _check(name, data))


def test_split_naming_one_rejected() -> None:
    """某条分歧只点一个名。"""
    name, data = compare_md(NAMES, list(ORIGINAL.values()), splits=["【文档匠人】认为有利"])
    assert any("至少两位" in p for p in _check(name, data))


def test_file_name_k_mismatch_rejected() -> None:
    """文件名里的 K 与条数不符。"""
    _, data = compare_md(NAMES, list(ORIGINAL.values()), splits=SPLITS)
    assert any("文件名" in p for p in _check("会诊比对（1 处分歧）.md", data))


def test_missing_participant_and_too_many_items_rejected() -> None:
    """少一位参与者的条目；一节超过 10 条。"""
    name, data = compare_md(NAMES[:1], ["这份合同对我们有利，违约金对等"],
                            splits=["【文档匠人】与【调研匠人】不同"])
    assert any("【调研匠人】要恰好一条" in p for p in _check(name, data))
    name, data = compare_md(NAMES, list(ORIGINAL.values()), splits=SPLITS * 6)
    assert any("至多 10 条" in p for p in _check(name, data))
