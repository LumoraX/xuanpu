"""搜索词清洗 ``scrub``（设计稿第 5.5 节）：九个用例逐字相等，只会比 ``scrub_query`` 删得更多。"""

from __future__ import annotations

import random

import pytest

from server.contexts.steward.domain.search_terms import (
    ScrubPolicy,
    ScrubResult,
    scrub,
    scrub_query,
)

CASES = [
    ("周四去云帆科技谈合作，靠谱吗", "云帆科技 老陈 融资", {"people": ["老陈"]},
     "云帆科技 融资", ("person_not_said",)),
    ("下周见王海峰，好像是做金融的", "王海峰 盛岳资本", {"people": ["王海峰"]},
     "王海峰 盛岳资本", ()),
    ("周五见王海峰，他太太刚做完手术，帮我查查他们公司最近怎么样", "王海峰 太太 手术 公司 新闻",
     {"people": ["王海峰"]}, "王海峰 公司 新闻", ("private_topic", "private_topic")),
    ("帮我查一下老王离婚的官司判了没有", "老王 离婚 官司", {"people": ["老王"]},
     "老王 离婚 官司", ()),
    ("盯着月底回成都的机票", "北京 成都 机票 12月28日 张三", {"owner": ["张三"]},
     "北京 成都 机票 12月28日", ("owner_name",)),
    ("查一下鼎晟换没换 CEO", "鼎晟资本 CEO 13800138000", {}, "鼎晟资本 CEO", ("contact",)),
    ("帮我看看李总的公司", "李总 住在 望京 公司", {"people": ["李总"], "values": ["望京"]},
     "李总 公司", ("private_topic", "private_value")),
    ("查查老张", "老张", {"people": ["老张"]}, "老张", ()),
    ("那家公司靠谱吗", "陈静", {"people": ["陈静"]}, "", ("person_not_said",)),
]


def _policy(owner_text: str, known: dict[str, list[str]]) -> ScrubPolicy:
    """按用例的「已知」造清洗依据。"""
    return ScrubPolicy(owner_text=owner_text, known_people=known.get("people", []),
                       owner_names=known.get("owner", []),
                       private_values=known.get("values", []))


@pytest.mark.parametrize(("owner_text", "query", "known", "cleaned", "reasons"), CASES)
def test_design_cases(owner_text: str, query: str, known: dict[str, list[str]], cleaned: str,
                      reasons: tuple[str, ...]) -> None:
    """第 5.5 节的九个用例逐字相等，原因按删的先后。"""
    assert scrub(query, _policy(owner_text, known)) == ScrubResult(cleaned, reasons)  # type: ignore[arg-type]


def test_contacts_kept_when_said_verbatim() -> None:
    """联系方式逐字在原话里才留；邮箱、座机、身份证号、卡号都删。"""
    said = "帮我查查 13800138000 是谁的号码"
    assert scrub("13800138000 归属地", ScrubPolicy(said, ())).query == "13800138000 归属地"
    out = scrub("a@b.com 010-12345678 11010519491231002X 6222020200112233445 公司",
                ScrubPolicy("查公司", ()))
    assert out.query == "公司" and out.removed.count("contact") == 4


def test_private_word_far_from_ask_is_dropped() -> None:
    """私事词在「查」字之前、或离「查」超过 10 个字，都不算主人要查这个。"""
    far = "帮我查一下这个人最近在做什么项目还有他的孩子"
    assert scrub("老王 孩子", ScrubPolicy(far, ())).query == "老王"


def test_too_short_after_scrub_is_empty() -> None:
    """去掉标点后不足 2 个字的不搜；超长截到 60 字。"""
    assert scrub("太太 ， A", ScrubPolicy("x", ())).query == ""
    assert len(scrub("云" * 100, ScrubPolicy("x", ())).query) == 60


def test_scrub_query_v1_unchanged() -> None:
    """第一版 ``scrub_query`` 的行为照旧。"""
    owner = "查一下X公司去年的营收"
    assert scrub_query("王五 X公司 去年营收", owner_text=owner, known_people={"王五"}) \
        == "X公司 去年营收"
    assert scrub_query("王五", owner_text=owner, known_people={"王五"}) == ""


_VOCAB = ["云帆科技", "老陈", "王海峰", "太太", "手术", "13800138000", "a@b.com", "张三",
          "机票", "成都", "望京", "住在", "离婚", "公司", "CEO", "新闻", "陈静", "老王", "查一下",
          "价格", "孩子", "，", "?"]


def test_random_queries_only_delete_more() -> None:
    """随机 200 条（种子固定）：``scrub`` 结果的每个词都是 ``scrub_query`` 结果的子串。"""
    rng = random.Random(20261204)
    people = ["老陈", "王海峰", "陈静", "老王", "张三"]
    for _ in range(200):
        query = " ".join(rng.choice(_VOCAB) for _ in range(rng.randint(1, 7)))
        owner = "".join(rng.choice(_VOCAB) for _ in range(rng.randint(0, 5)))
        policy = ScrubPolicy(owner, people, owner_names=["张三"], private_values=["望京"])
        loose = scrub_query(query, owner_text=owner, known_people=people)
        for word in scrub(query, policy).query.split():
            assert word in loose, (query, owner)


@pytest.mark.parametrize(("query", "policy"), [
    ("陈 静 公司", ScrubPolicy("查公司", ["陈静"])),
    ("陈·静 公司", ScrubPolicy("查公司", ["陈静"])),
    ("john smith 公司", ScrubPolicy("查公司", ["John Smith"])),
    ("Ｔｏｍ 公司", ScrubPolicy("查公司", ["Tom"])),
    ("张 三 公司", ScrubPolicy("查公司", [], owner_names=["张三"])),
    ("望 京 公司", ScrubPolicy("查公司", [], private_values=["望京"])),
    ("beijing 公司", ScrubPolicy("查公司", [], private_values=["Beijing"])),
    ("离 婚 公司", ScrubPolicy("查公司", [])),
    ("+8613800138000 公司", ScrubPolicy("查公司", [])),
    ("138-0013-8000 公司", ScrubPolicy("查公司", [])),
    ("138 0013 8000 公司", ScrubPolicy("查公司", [])),
    ("a＠b.com 公司", ScrubPolicy("查公司", [])),
    ("6222 0202 0011 2233 公司", ScrubPolicy("查公司", [])),
])
def test_written_differently_still_scrubbed(query: str, policy: ScrubPolicy) -> None:
    """换个写法（插空格、插点、大小写、全角、分组的号码）照样删（安全评审 B2、S4）。"""
    assert scrub(query, policy).query == "公司"


def test_ask_window_needs_ask_words_in_same_clause() -> None:
    """「查」的例外只认要查的说法、同一分句（「检查了下」不算；逗号隔开的不算）（安全评审 S2）。"""
    assert scrub("老王 离婚", ScrubPolicy("我检查了下，老王离婚了，看看他公司融资", ["老王"])) \
        .query == "老王"
    assert scrub("王海峰 太太 住院", ScrubPolicy("查下王海峰，他太太住院了", ["王海峰"])).query \
        == "王海峰"


def test_long_brief_keeps_length() -> None:
    """派工交代这类长文字可以放宽长度上限（安全评审 S5）。"""
    assert len(scrub("云" * 300, ScrubPolicy("x", ()), max_len=600).query) == 300
