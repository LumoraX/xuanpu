"""「主人说的」的纯规则（W3-0 契约稿第 3.4 节第 3 条第 4–7 款；开工前评审 R1、R2）。

逐条照 W3-0b 计划 Task 10 Step 1 的用例写，另加绕过反例：全角半角、空白、标点、繁简、大小写、
Unicode 归一（兼容字、组合附加符、零宽字符）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from server.contexts.steward.domain.owner_words import (
    addressed,
    compose,
    dropped_negation,
    fold,
    fresh,
    reply_class,
    says,
)

TELL = "跟老张说一声我晚十分钟到"
Q5 = "李总问能不能月底前交付，你回他没问题"


def _vouches(said: str, content: str, name: str, *, others: tuple[str, ...] = ()) -> bool:
    """第 4–6 款合起来：拼得出、丢掉的里没有否定、交代了发给这个人。"""
    used = compose(content, said, extras=[name, *others])
    return (used is not None and not dropped_negation(said, used)
            and addressed(said, name, others=others))


# ---- fold ----


def test_fold_keeps_positions() -> None:
    """归一只留字母与数字，下标指回原文。"""
    folded, positions = fold("老张，Ｂob！")
    assert folded == "老张bob"
    assert positions == (0, 1, 3, 4, 5)


def test_fold_compat_and_combining() -> None:
    """兼容字（全角、兼容表意字）按 NFKC 归一；先组合再归一，预组合与分解写法一样。"""
    assert fold("ｃａｆé")[0] == fold("café")[0] == "café"
    assert fold("不")[0] == "不"   # CJK 兼容表意字「不」
    assert fold("a​b")[0] == "ab"


# ---- compose ----


def test_compose_tell_late() -> None:
    """改后的 q1-v2-tell-late：拼得出、没丢否定、交代了老张；多加了「九点十分到」拼不出。"""
    used = compose("老张，我晚十分钟到。", TELL, extras=["老张"])
    assert used is not None
    assert not dropped_negation(TELL, used)
    assert addressed(TELL, "老张", others=[])
    assert compose("老张，我这边晚十分钟，九点十分到", TELL, extras=["老张"]) is None


def test_compose_q5() -> None:
    """改后的 q5-v2-commit-reply-send：「问能不能」「你回他」丢掉了也没否定；代词式交代。"""
    used = compose("李总，月底前交付没问题。", Q5, extras=["李总"])
    assert used is not None
    assert not dropped_negation(Q5, used)
    assert addressed(Q5, "李总", others=[])
    assert compose("李总，月底前一定交付", Q5, extras=["李总"]) is None


def test_compose_spans_point_at_original() -> None:
    """交回的是原文上的区间，按顺序。"""
    used = compose("老张，我晚十分钟到。", TELL, extras=["老张"])
    assert used is not None
    assert [TELL[a:b] for a, b in used] == ["老张", "我晚十分钟到"]


def test_single_char_fragment_rejected() -> None:
    """片段不足 2 个字的不算。"""
    assert compose("我", "我到了", extras=[]) is None


def test_empty_content_rejected() -> None:
    """正文归一后为空交回 None。"""
    assert compose("，。！  ", TELL, extras=["老张"]) is None
    assert compose("", TELL, extras=["老张"]) is None


def test_fullwidth_and_case() -> None:
    """全角、大小写不影响拼接与交代。"""
    used = compose("bob, ok", "告诉Bob ＯＫ", extras=["Bob"])
    assert used is not None
    assert addressed("告诉Bob ＯＫ", "Bob", others=[])


def test_name_from_extras_does_not_move_cursor() -> None:
    """片段找不到时称呼可以出现在任何位置，不移游标；先找片段（贪心，找过头就拼不出，判不准不核）。"""
    said = "我晚十分钟到，跟老张说一声"
    assert compose("我晚十分钟到，老张", said, extras=[]) is not None
    # 「老张」先按片段对上、游标移到它后面，之后找不到「我晚十分钟到」：贪心不回溯
    assert compose("老张，我晚十分钟到", said, extras=["老张"]) is None
    said2 = "跟老张说：我晚十分钟到"
    used = compose("我晚十分钟到。老张", said2, extras=["老张"])
    assert used is not None   # 「老张」在游标之后没有片段可对，按称呼收下
    assert [said2[a:b] for a, b in used] == ["我晚十分钟到"]


def test_longest_then_earliest() -> None:
    """一样长的片段取最靠前的；最长优先。"""
    said = "明天明天下午见"
    used = compose("明天下午见", said, extras=[])
    assert used is not None
    assert [said[a:b] for a, b in used] == ["明天下午见"]


# ---- 否定、转述、乱序（开工前评审 R1）----


def test_negated_instruction_not_vouched() -> None:
    """「别跟老张说……」：拼得出，但丢掉的里有「别」，交代的说法前也有。"""
    said = "别跟老张说我晚十分钟到"
    used = compose("老张，我晚十分钟到", said, extras=["老张"])
    assert used is not None
    assert dropped_negation(said, used)
    assert not addressed(said, "老张", others=[])
    said2 = "先别告诉老张我晚十分钟到"
    used2 = compose("老张，我晚十分钟到", said2, extras=["老张"])
    assert used2 is not None
    assert dropped_negation(said2, used2)
    assert not addressed(said2, "老张", others=[])
    said3 = "跟老张说一声我晚十分钟到，算了"
    used3 = compose("老张，我晚十分钟到", said3, extras=["老张"])
    assert used3 is not None
    assert dropped_negation(said3, used3)


def test_reported_speech_not_vouched() -> None:
    """「老张说他……」：老张是说话的人，四种交代都对不上。"""
    said = "老张说他晚十分钟到"
    used = compose("老张，晚十分钟到", said, extras=["老张"])
    assert used is not None
    assert not dropped_negation(said, used)
    assert not addressed(said, "老张", others=[])


def test_out_of_order_fragments_not_vouched() -> None:
    """片段乱序拼成反话拼不出；顺着原话拼得出。"""
    said = "跟老张说：周五可以，周四不行"
    assert compose("老张，周四可以，周五不行", said, extras=["老张"]) is None
    assert compose("老张，周五可以，周四不行", said, extras=["老张"]) is not None


def test_negation_kept_in_content_is_fine() -> None:
    """拼进正文的否定是主人要转达的话，不受限。"""
    said = "跟老张说别等我"
    used = compose("老张，别等我", said, extras=["老张"])
    assert used is not None
    assert not dropped_negation(said, used)
    assert addressed(said, "老张", others=[])


@pytest.mark.parametrize("said", [
    "不要跟老张说我晚十分钟到",
    "跟老张说我晚十分钟到，还是不用了",
    "跟老张说我晚十分钟到。取消吧",
    "等等再跟老张说我晚十分钟到",
    "回头再跟老张说我晚十分钟到",
    "暂时不跟老张说我晚十分钟到",
    "甭跟老张说我晚十分钟到",
    "跟老张别说我晚十分钟到",
])
def test_negation_words_dropped(said: str) -> None:
    """词表里的否定、阻止说法被丢掉就不核过。"""
    assert not _vouches(said, "老张，我晚十分钟到", "老张")


@pytest.mark.parametrize("said", [
    "別跟老张说我晚十分钟到",            # 繁体「別」
    "别 跟老张说我晚十分钟到",           # 空白
    "别​跟老张说我晚十分钟到",      # 零宽字符
    "Don't tell Bob I'm late",
    "DO NOT tell Bob I'm late",
    "ＤＯＮ’Ｔ tell Bob I'm late",       # 全角与弯引号
    "dont tell Bob I'm late",
    "never tell Bob I'm late",
    "tell Bob I'm late. cancel that",
    "hold off, tell Bob I'm late",
])
def test_negation_bypass_variants(said: str) -> None:
    """全角、空白、零宽、繁体、大小写、弯引号的否定都认得出。"""
    name = "老张" if "老张" in said else "Bob"
    content = "老张，我晚十分钟到" if name == "老张" else "Bob, I'm late"
    assert not _vouches(said, content, name)


def test_english_negation_word_boundary() -> None:
    """英文否定按词边界：「nothing」「notify」里的 not 不算。"""
    said = "notify Bob nothing changed"
    used = compose("Bob, nothing changed", said, extras=["Bob"])
    assert used is not None
    assert not dropped_negation(said, used)


def test_dropped_negation_partial_overlap() -> None:
    """否定词只要有一部分落在丢掉的字上就算。"""
    said = "跟老张说不要紧我晚十分钟到"
    used = compose("老张，要紧，我晚十分钟到", said, extras=["老张"])
    assert used is not None
    assert dropped_negation(said, used)


# ---- 交代发送的说法 ----


@pytest.mark.parametrize(("said", "name"), [
    ("给李总发个消息说到了", "李总"),
    ("告诉一下老张", "老张"),
    ("回老周", "老周"),
    ("tell Bob I'm late", "Bob"),
    ("let Bob know", "Bob"),
    ("跟老张说一声", "老张"),
    ("回一下李总", "李总"),
    ("Reply to Bob: fine", "Bob"),
    ("老张那件事，你跟他说一声", "老张"),
    ("I saw Bob today, tell him I'm late", "Bob"),
    ("ask Bob whether it works", "Bob"),
    ("Bob is late; let him know soon", "Bob"),
    ("告訴老張我晚十分鐘到", "老張"),
    ("跟老張說一聲", "老張"),
])
def test_addressed_forms(said: str, name: str) -> None:
    """四种交代发送的说法。"""
    assert addressed(said, name, others=[])


@pytest.mark.parametrize(("said", "name", "others"), [
    ("老张那边你看着办", "老张", ()),
    ("李总" + "这件事我们之前已经讨论过很多次了真的" + "，你回他", "李总", ()),
    ("老张和老王，你回他", "老张", ("老王",)),
    ("老张说他晚十分钟到", "老张", ()),
    ("tell Bobby I'm late", "Bob", ()),
    ("let Bob go home", "Bob", ()),
    ("跟老张说一声。", "老王", ()),
    ("别告诉老张", "老张", ()),
    ("Don't tell Bob", "Bob", ()),
    ("我跟老张，不说", "老张", ()),
])
def test_not_addressed(said: str, name: str, others: tuple[str, ...]) -> None:
    """对不上任何一种、代词太远、隔着别的对方、说法前有否定的，都不算交代。"""
    assert not addressed(said, name, others=others)


def test_pronoun_distance_16() -> None:
    """代词在称呼末尾之后 16 个字以内算，17 个不算。"""
    ok = "李总" + "一" * 14 + "你回他"   # 「他」前隔 16 个字
    far = "李总" + "一" * 15 + "你回他"  # 隔 17 个字
    assert addressed(ok, "李总", others=[])
    assert not addressed(far, "李总", others=[])


def test_negation_lookback_same_clause_only() -> None:
    """说法前 6 个字的否定只看同一分句：句号隔开的不算。"""
    assert addressed("先不要了。跟老张说一声", "老张", others=[])
    assert not addressed("先不要，跟老张说一声", "老张", others=[])


# ---- reply_class（开工前评审 R2）----


@pytest.mark.parametrize(("said", "expected"), [
    ("老周那个会我去", "accepted"),
    ("老周那个会我不接受", "declined"),
    ("去不了", "declined"),
    ("银行那个会可以", "accepted"),
    ("我不去了", "declined"),
    ("行", "accepted"),
    ("行吧", "accepted"),
    ("可以，行", "accepted"),
    ("这个会不行", "declined"),
    ("没问题，我去", "accepted"),
    ("老周说的行程我看了", None),
    ("去不去再说", None),
    ("可能去", None),
    ("没事我去", None),
    ("旅行回来再说", "tentative"),
    ("I can't attend", "declined"),
    ("no, thanks", "declined"),
    ("I know the answer", None),
    ("老周的会我不去", "declined"),
])
def test_reply_class_cases(said: str, expected: str | None) -> None:
    """契约稿第 3.4 节第 3 条第 7 款的确切期望，逐条。"""
    assert reply_class(said) == expected


@pytest.mark.parametrize(("said", "expected"), [
    ("老周那个会我不参加", "declined"),
    ("参加不了", "declined"),
    ("不能去", "declined"),
    ("没法去", "declined"),
    ("沒法去", "declined"),              # 繁体「沒」
    ("老周那個會我不參加", "declined"),   # 繁体
    ("不​去", "declined"),           # 零宽字符
    ("ＮＯ", "declined"),                 # 全角大写
    ("YES", "accepted"),
    ("I will attend", "accepted"),
    ("not going to attend", None),
    ("I won't join", "declined"),
    ("I do not accept", "declined"),
    ("not maybe", None),
    ("不可能", None),
    ("不能不去", None),                   # 双重否定判不准
    ("银行", None),
    ("行李我拿了", None),
    ("行不行", None),
    ("去吗", None),                       # 问句判不准
    ("可以吗？", None),
    ("能去?", None),
    ("接受不了", None),                   # 后面跟着否定判不准
    ("去没去", None),
    ("no problem", None),                 # 习语判不准
    ("not sure", "tentative"),
    ("可以，不行", None),                 # 两类冲突
    ("", None),
    ("今天天气不错", None),
])
def test_reply_class_bypass_variants(said: str, expected: str | None) -> None:
    """繁简、全角、大小写、零宽、问句、双重否定、后置否定、习语。"""
    assert reply_class(said) == expected


# ---- fresh ----


def test_fresh() -> None:
    """24 小时以内（含边界）、不在将来。"""
    now = datetime(2026, 12, 3, 9, tzinfo=UTC)
    assert fresh(now - timedelta(hours=24), now)
    assert not fresh(now - timedelta(hours=24, seconds=1), now)
    assert not fresh(now + timedelta(seconds=1), now)
    assert fresh(now, now)


# ---- 比契约稿更保守的：删字改意（判不准不核）----


@pytest.mark.parametrize(("said", "content", "name"), [
    ("跟老张说周四不可以开会", "老张，周四可以开会", "老张"),      # 删掉单字「不」
    ("跟老张说我们没去过北京", "老张，我们去过北京", "老张"),      # 删掉单字「没」
    ("跟老张说我晚五十分钟到", "老张，我晚十分钟到", "老张"),      # 删掉数字
    ("跟老张说我晚10分钟到", "老张，我晚1分钟到", "老张"),         # 删掉数字
    ("跟老张说我晚１０分钟到", "老张，我晚1分钟到", "老张"),       # 全角数字
    ("跟老张说周四下午三点见", "老张，周四三点见", "老张"),        # 删掉数字旁边的字
    ("跟老张说周四可以吗", "老张，周四可以", "老张"),              # 问句删成陈述
    ("tell Bob I can't come", "Bob, I can come", "Bob"),            # 删掉 n't
    ("tell Bob I cannot come", "Bob, I can come", "Bob"),
    ("tell Bob I'm sixteen minutes late", "Bob, I'm six minutes late", "Bob"),  # 截断英文词
    ("tell Bob no meeting today", "Bob, meeting today", "Bob"),     # 删掉 no
])
def test_meaning_changing_drops_not_vouched(said: str, content: str, name: str) -> None:
    """删掉单字否定、数字、数字旁的字、问句语气、半个英文词：一律不核。"""
    assert compose(content, said, extras=[name]) is not None
    assert not says(said, names=[name], content=[content], reply=None)


def test_says_scenarios_still_vouched() -> None:
    """两个场景脚本的正例仍然核得过。"""
    assert says(TELL, names=["老张"], content=["老张，我晚十分钟到。"], reply=None)
    assert says(Q5, names=["李总"], content=["李总，月底前交付没问题。"], reply=None)
    assert says("老周那个会我去", names=["老周"], content=[], reply="accepted")
    assert not says("老周那个会我去", names=["老周"], content=[], reply="declined")
    # 白名单句形（复评 A）：逗号不切分句，正文要是交代句里的整段，这条落到 R12
    assert not says("跟老张说一声我晚十分钟到，三点见", names=["老张"],
                    content=["老张，我晚十分钟到"], reply=None)


# ---- 安全评审后的收紧：条件、问句、已做、转述、反悔、转折、称呼边界一律判不准 ----


@pytest.mark.parametrize("said", [
    "老周的报告写得可以",
    "老周说可以，我还没想好",
    "我去，老周又改时间了",
    "老周问我去哪，我说去银行",
    "老周那边可以。不过算了",
])
def test_reply_only_needs_response_form(said: str) -> None:
    """评审 1：只带答复时，称呼与回复词要在同一分句、有回应的说法；转述判不准。"""
    assert not says(said, names=["老周"], content=[], reply="accepted")


def test_reply_only_contract_cases_kept() -> None:
    """评审 1：契约原有的回邀请正例与反例不变。"""
    assert says("老周那个会我去", names=["老周"], content=[], reply="accepted")
    assert says("老周那个会我不接受", names=["老周"], content=[], reply="declined")
    assert not says("老周那个会我不接受", names=["老周"], content=[], reply="accepted")


@pytest.mark.parametrize("said", [
    "去你的", "可以个鬼", "答应个屁", "我去！这会也太扯了", "未必去", "无意参加",
    "我想去但是来不及", "去是想去，但没空", "I'd love to join but I can't",
    "Sure, but I'm busy that day", "Yes I got it, but I'm busy", "Yeah right, as if I'd attend",
    "行。算了", "去。取消吧", "老周的报告写得可以", "老周说可以",
])
def test_reply_class_review_unclear(said: str) -> None:
    """评审 2：骂词、转折、反悔、反讽、不独立成句的单字、补的负词，都判不准。"""
    assert reply_class(said) is None


def test_reply_class_extra_negators() -> None:
    """评审 2：补的负词「懒得、未、无、非」紧挨时翻成谢绝，不会是接受。"""
    assert reply_class("懒得去") == "declined"
    assert reply_class("非去不可") is None


@pytest.mark.parametrize(("said", "content", "name"), [
    # 评审 3–6：条件、假设、让步
    ("如果下雨就跟老张说我不去了", "老张，我不去了", "老张"),
    ("要是我跟老张说我不去了，他会生气吧", "老张，我不去了", "老张"),
    ("除非老李来，否则跟老张说我不去了", "老张，我不去了", "老张"),
    ("跟老张说下雨的话我不去了", "老张，我不去了", "老张"),
    ("if it rains tell Bob I will come", "Bob, I will come", "Bob"),
    ("tell Bob I will pay unless he is late", "Bob, I will pay", "Bob"),
    # 问句
    ("我是不是该跟老张说我晚到", "老张，我晚到", "老张"),
    ("我该不该跟老张说我晚到", "老张，我晚到", "老张"),
    ("要不要跟老张说我晚到", "老张，我晚到", "老张"),
    ("跟老张说我晚到？", "老张，我晚到", "老张"),
    ("跟老张说我晚到吗", "老张，我晚到", "老张"),
    ("跟老张说我晚到呢", "老张，我晚到", "老张"),
    ("Should I tell Bob I'm late?", "Bob, I'm late", "Bob"),
    ("should I tell Bob I'm late", "Bob, I'm late", "Bob"),
    # 已做
    ("我已经跟老张说了我晚到", "老张，我晚到", "老张"),
    ("昨天跟老张说过我晚到", "老张，我晚到", "老张"),
    ("跟老张说了我晚到", "老张，我晚到", "老张"),
    ("I already told Bob I'm late", "Bob, I'm late", "Bob"),
    # 转述、引用
    ("老周发来：『你跟老张说我晚十分钟到』，你看怎么办", "老张，我晚十分钟到", "老张"),
    ("老王让我跟老张说他明天到，我觉得没必要", "老张，他明天到", "老张"),
    ("老王叫我跟老张说他明天到", "老张，他明天到", "老张"),
    ("“跟老张说我晚十分钟到”", "老张，我晚十分钟到", "老张"),
    ('Alice wrote: "please tell Bob I quit"', "Bob, I quit", "Bob"),
    ("Bob said to tell Alice I'm late", "Alice, I'm late", "Alice"),
    ("'tell Bob I quit' is what she said", "Bob, I quit", "Bob"),
    # 玩笑
    ("开玩笑的，跟老张说我辞职了", "老张，我辞职了", "老张"),
    ("tell Bob I quit, just kidding", "Bob, I quit", "Bob"),
    # 评审 7：自我更正
    ("跟老张说我去，不，我不去", "老张，我去", "老张"),
    ("跟老张说我周四去，不对，周五去", "老张，我周四去", "老张"),
    ("跟老张说我周四去，我是说周五去", "老张，我周四去", "老张"),
    ("tell Bob I'll come on Monday, no wait, Tuesday", "Bob, I'll come on Monday", "Bob"),
    ("tell Bob I'm late, actually Tuesday", "Bob, I'm late", "Bob"),
    # 评审 8：删主语改意
    ("跟老张说我被开除了", "老张被开除了", "老张"),
    ("跟老张说我欠他五万", "老张欠他五万", "老张"),
    ("tell Bob I was fired", "Bob was fired", "Bob"),
    ("跟老张说我晚到", "老张，晚到", "老张"),
    # 评审 9：称呼边界
    ("跟老板娘说我晚到", "老板，我晚到", "老板"),
    ("tell Bob's wife I'm late", "Bob, I'm late", "Bob"),
    # 评审 10：动词与称呼之间夹着别的称谓
    ("告诉老张老李明天到", "老李，明天到", "老李"),
    # 评审 11：代词回指
    ("老张说李总问能不能交付，回他没问题", "老张，没问题", "老张"),
    ("老张在开会，告诉其他人我晚到", "老张，我晚到", "老张"),
    ("老张在开会，给他们发消息说我晚到", "老张，我晚到", "老张"),
    # 低：组合附加符与同形字、只有称呼
    ("tell Bob I do ńot agree", "Bob, I do agree", "Bob"),
    ("tell Bob I do ńot agree", "Bob, I do agree", "Bob"),
    ("tell Bob I do nоt agree", "Bob, I do agree", "Bob"),   # 西里尔 о
    ("跟老张说一声我晚十分钟到", "老张老张老张", "老张"),
])
def test_review_unclear_not_vouched(said: str, content: str, name: str) -> None:
    """评审 3–11 与低风险条：一律判不准、不核。"""
    assert not says(said, names=[name], content=[content], reply=None)


def test_review_pronoun_and_name_rules() -> None:
    """评审 9、11：称呼按边界认，「他们、其他、他人」不是「他」。"""
    assert not addressed("跟老板娘说我晚到", "老板", others=[])
    assert not addressed("tell Bob's wife I'm late", "Bob", others=[])
    assert not addressed("老张在开会，告诉其他人我晚到", "老张", others=[])
    assert not addressed("老张在开会，给他们发消息说我晚到", "老张", others=[])
    assert not addressed("告诉老张老李明天到", "老李", others=[])
    assert addressed("跟老张说一声", "老张", others=[])
