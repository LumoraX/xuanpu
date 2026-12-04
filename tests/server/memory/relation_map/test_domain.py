"""N5 的纯规则：名字匹配、关键词、矛盾判定、边与名字节点。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from server.contexts.memory.domain.contradictions import (
    Member,
    conflict,
    norm_value,
    overlaps,
    values_digest,
)
from server.contexts.memory.domain.mentions import (
    MAX_MENTIONS,
    TITLES,
    NameMatcher,
    eligible_name,
    keywords,
)
from server.contexts.memory.domain.relations import (
    name_node_id,
    relation_id,
    strictest,
    weakest,
)
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Compartment, Label


def _y(year: int) -> datetime:
    """某年一月一日。"""
    return datetime(year, 1, 1, tzinfo=UTC)


class TestMentions:
    """名字匹配器。"""

    def test_eligible(self) -> None:
        """中文至少 2 字、拉丁至少 3 字母、称谓不算。"""
        assert eligible_name("老张") and eligible_name("Acme") and eligible_name("启明资本")
        assert not eligible_name("张") and not eligible_name("AB") and not eligible_name("客户")
        assert len(TITLES) == 30

    def test_find_in_order_with_exclude_and_limit(self) -> None:
        """按出现先后、去重、可排除、至多 10 个。"""
        m = NameMatcher([("启明资本", "nm_q"), ("王总", "ent_w"), ("王总监", "ent_w"),
                         ("陈姐", "ent_c"), ("客户", "ent_x")])
        assert m.find("2019到2023年在启明资本投资部，和陈姐、王总共事；客户很多") == [
            "nm_q", "ent_c", "ent_w"]
        assert m.find("陈姐在启明资本", exclude=["ent_c"]) == ["nm_q"]
        many = NameMatcher([(f"名字{i:02d}", f"ent_{i}") for i in range(20)])
        text = "".join(f"名字{i:02d}" for i in range(20))
        assert len(many.find(text)) == MAX_MENTIONS

    def test_keywords(self) -> None:
        """「明天下午两点见宁远电池的销售」切出含「电池」的检索词；拉丁词至少 3 字母。"""
        words = keywords("明天下午两点见宁远电池的销售")
        assert "电池" in words and "销售" in words and "明天" not in words
        assert keywords("meet Bob at Acme tomorrow") == ["bob", "acme"]
        assert len(keywords("甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉戌亥")) == 8


class TestContradictions:
    """矛盾判定。"""

    def test_norm_and_same(self) -> None:
        """规范化去空白标点；「华辰」与「华辰科技」同一值；对得上同一实体同一值。"""
        assert norm_value(" 华辰（科技）") == "华辰科技"
        assert conflict([Member("a", "华辰"), Member("b", "华辰科技")]) is None
        assert conflict([Member("a", "ent_1", entity_id="ent_1"),
                         Member("b", "华辰", entity_id="ent_1")]) is None

    def test_two_values_conflict(self) -> None:
        """「华辰」与「宁远」→ 一处矛盾，两条都卷进来。"""
        found = conflict([Member("a", "华辰"), Member("b", "宁远"), Member("c", "华辰科技")])
        assert found is not None
        assert found.assertion_ids == ("a", "b", "c") and found.values == ("华辰", "宁远")

    def test_disjoint_validity_not_conflict(self) -> None:
        """2019–2021 与 2022 至今不算；一条没给有效期就算重叠。"""
        a = Member("a", "华辰", valid_from=_y(2019), valid_to=_y(2021))
        b = Member("b", "宁远", valid_from=_y(2022))
        assert not overlaps(a, b) and conflict([a, b]) is None
        assert conflict([a, Member("c", "宁远")]) is not None

    def test_digest_stable(self) -> None:
        """值集合的指纹与顺序、写法无关；多一个值就变。"""
        assert values_digest(["华辰", "宁远"]) == values_digest(["宁远 ", "华辰"])
        assert values_digest(["华辰", "宁远"]) != values_digest(["华辰", "宁远", "启明"])


class TestRelations:
    """边与名字节点。"""

    def test_ids(self) -> None:
        """边 id 与名字节点 id 确定；名字节点按隔间与规范化名字。"""
        assert relation_id("ent_a", "rel.x", "ent_b").startswith("rln_")
        assert relation_id("ent_a", "rel.x", "ent_b") == relation_id("ent_a", "rel.x", "ent_b")
        private = Compartment.private()
        assert name_node_id(private, "启明资本") == name_node_id(private, " 启明资本 ")
        assert name_node_id(private, "启明资本") != name_node_id(Compartment("realm", "r1"),
                                                                "启明资本")

    def test_weakest_and_strictest(self) -> None:
        """最弱出处、最严标签。"""
        assert weakest(["owner_said", "inferred", "pending"]) == "inferred"
        label = strictest([OWNER_LABEL, EXTERNAL_LABEL,
                           Label(Compartment.private(), "owner", "private")])
        assert (label.trust, label.sensitivity) == ("external", "private")
        with pytest.raises(ValueError):
            strictest([])
