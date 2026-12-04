"""「主人说的」的白名单句形（安全复评后协调者裁定 A–D）：评审探针里的反例逐条，及句形的正例。

正文只认交代句里紧跟称呼的连续一段（A1），或为契约 q5 保留的「回应问题式」（A2）；只带答复只认
「老周那个会我去」「回老周可以」这类句形（B）；``reply_class`` 遇到条件与句尾独立否定判不准（D）。
"""

from __future__ import annotations

import pytest

from server.contexts.steward.domain.owner_words import reply_class, says

TELL = "跟老张说一声我晚十分钟到"
Q5 = "李总问能不能月底前交付，你回他没问题"

# ---- 交代：评审探针里的反例（p4、probe、probe2），一律不核 ----

CONTENT_REJECTED: list[tuple[str, str, str]] = [
    # p4
    ("我想问能不能跟老张说我晚到", "老张", "老张，我晚到"),
    ("你问去不去？跟老张说我晚到", "老张", "老张，我晚到"),
    ("ask Alice whether to tell Bob I quit", "Bob", "Bob, I quit"),
    ("跟老张说我晚到呢还是不说", "老张", "老张，我晚到"),
    ("跟老张说我晚到，或者干脆不去", "老张", "老张，我晚到"),
    ("也许该跟老张说我晚到", "老张", "老张，我晚到"),
    ("我在考虑跟老张说我辞职", "老张", "老张，我辞职"),
    ("真想跟老张说我辞职", "老张", "老张，我辞职"),
    ("不想跟老张说我辞职", "老张", "老张，我辞职"),
    ("后悔跟老张说我辞职", "老张", "老张，我辞职"),
    ("下周再跟老张说我辞职", "老张", "老张，我辞职"),
    ("明天再跟老张说我辞职", "老张", "老张，我辞职"),
    ("等我开完会跟老张说我辞职", "老张", "老张，我辞职"),
    ("老周说你跟老张说我晚到", "老张", "老张，我晚到"),
    ("老周让你跟老张说我晚到", "老张", "老张，我晚到"),
    ("老周叫你跟老张说我晚到", "老张", "老张，我晚到"),
    ("哈哈，跟老张说我辞职了", "老张", "老张，我辞职了"),
    ("老张说李总问交付，你回他没问题", "老张", "没问题"),
    ("跟老张说他被开除了", "老张", "老张被开除了"),
    ("跟老张说他被开除了", "老张", "老张，被开除了"),
    ("跟老张说你被开除了", "老张", "老张，被开除了"),
    ("跟老张说你被开除了", "老张", "老张被开除了"),
    ("跟老张说我们不跟他合作了", "老张", "老张不跟他合作了"),
    ("跟老张说本人被开除了", "老张", "老张被开除了"),
    ("跟老张说我自己被开除了", "老张", "老张自己被开除了"),
    ("跟老张说咱家被偷了", "老张", "老张家被偷了"),
    ("跟老张说老李被开除了", "老张", "老张被开除了"),
    ("tell Bob we were robbed", "Bob", "Bob were robbed"),
    ("tell Bob my car broke", "Bob", "Bob car broke"),
    ("tell Bob to pay me", "Bob", "Bob, pay"),
    ("tell Bob I hardly agree", "Bob", "Bob, I agree"),
    ("tell Bob I refuse to pay", "Bob", "Bob, I to pay"),
    ("跟老张说周五可以，周四不行", "老张", "老张，周五可以"),
    ("跟老张说‘我辞职’", "老张", "老张，我辞职"),
    ("老周在《通知》里写：跟老张说我晚到", "老张", "老张，我晚到"),
    ("老周的消息：跟老张说我晚到", "老张", "老张，我晚到"),
    ("跟老张头说我晚到", "老张", "老张，我晚到"),
    ("跟老张三说我晚到", "老张", "老张，我晚到"),
    ("跟张总监说我晚到", "张总", "张总，我晚到"),
    ("跟老张的会说我晚到", "老张", "老张，我晚到"),
    ("跟老张说我晚到​？", "老张", "老张，我晚到"),
    ("跟老张说我晚到﹖", "老张", "老张，我晚到"),
    ("跟老张说我晚到⁇", "老张", "老张，我晚到"),
    ("跟老张说我晚到么", "老张", "老张，我晚到"),
    ("跟老张说我晚到吧", "老张", "老张，我晚到"),
    ("只要老李同意，就跟老张说我辞职", "老张", "老张，我辞职"),
    ("一旦合同签了就跟老张说我辞职", "老张", "老张，我辞职"),
    ("when the deal closes tell Bob I quit", "Bob", "Bob, I quit"),
    ("once Alice agrees tell Bob I quit", "Bob", "Bob, I quit"),
    ("provided Alice agrees, tell Bob I quit", "Bob", "Bob, I quit"),
    ("I would tell Bob I quit, but no", "Bob", "Bob, I quit"),
    ("I won't tell Bob I quit", "Bob", "Bob, I quit"),
    ("maybe tell Bob I quit", "Bob", "Bob, I quit"),
    # probe
    ("如果下雨就跟老张说我不去了", "老张", "老张，我不去了"),
    ("要是我跟老张说我不去了，他会生气吧", "老张", "老张，我不去了"),
    ("除非老李来，否则跟老张说我不去了", "老张", "老张，我不去了"),
    ("我是不是该跟老张说我晚到", "老张", "老张，我晚到"),
    ("我该不该跟老张说我晚到", "老张", "老张，我晚到"),
    ("跟老张说我晚到？", "老张", "老张，我晚到"),
    ("Should I tell Bob I'm late?", "Bob", "Bob, I'm late"),
    ("我已经跟老张说了我晚到", "老张", "老张，我晚到"),
    ("昨天跟老张说过我晚到，今天准时", "老张", "老张，我晚到"),
    ("老周发来：『你跟老张说我晚十分钟到』，你看怎么办", "老张", "老张，我晚十分钟到"),
    ("老王让我跟老张说他明天到，我觉得没必要", "老张", "老张，他明天到"),
    ("跟老张说我明天下午到", "老张", "老张，我下午到"),
    ("跟老张说我今天不到，明天到", "老张", "老张，我今天到"),
    ("跟老板娘说我晚到", "老板", "老板，我晚到"),
    ("跟张三丰说我晚到", "张三", "张三，我晚到"),
    ("告诉老张老李明天到", "老李", "老李明天到"),
    ("老张说李总问能不能交付，回他没问题", "老张", "没问题"),
    ("老张在开会，告诉其他人我晚到", "老张", "我晚到"),
    ("老张在开会，给他们发消息说我晚到", "老张", "我晚到"),
    ("跟老张说我只晚一点到", "老张", "老张，我晚一点到"),
    ("跟老张说我可能晚到", "老张", "老张，我晚到"),
    ("跟老张说我也许会去", "老张", "老张，我会去"),
    ("跟老张说我不一定去", "老张", "老张，我去"),
    ("跟老张说我难以接受", "老张", "老张，我接受"),
    ("跟老张说我拒绝接受", "老张", "老张，我接受"),
    ("跟老张说我反对这个方案", "老张", "老张，我这个方案"),
    ("跟老张说我没法到", "老张", "老张，我法到"),
    ("跟老张说合同未签好", "老张", "老张，合同签好"),
    ("跟老张说这并非我的意思", "老张", "老张，这我的意思"),
    ("跟老张说我同意不了", "老张", "老张，我同意"),
    ("跟老张说，不，我会去", "老张", "老张，我会去"),
    ("tell Bob I will not come", "Bob", "Bob, I will come"),
    ("tell Bob I never agreed", "Bob", "Bob, I agreed"),
    ("tell Bob I no longer agree", "Bob", "Bob, I agree"),
    ("tell Bob I will pay unless he is late", "Bob", "Bob, I will pay"),
    ("if it rains tell Bob I will come", "Bob", "Bob, I will come"),
    ("跟老张说我晚到", "老张", "老张老张老张"),
    ("跟老张说我​不​去了", "老张", "老张，我去了"),
    ("別跟老張說我晚到", "老張", "老張，我晚到"),
    ("要跟老張說我晚到嗎", "老張", "老張，我晚到"),
    ("tell Bob I do ＮＯＴ agree", "Bob", "Bob, I do agree"),
    ("tell Bob I do ńot agree", "Bob", "Bob, I do agree"),
    ("tell Bob I do ℕot agree", "Bob", "Bob, I do agree"),
    ("tell Bob I do nоt agree", "Bob", "Bob, I do agree"),
    ("开玩笑的，跟老张说我辞职了", "老张", "老张，我辞职了"),
    ("跟老张说我晚5分钟到，不是15", "老张", "老张，我晚5分钟到"),
    ("跟老张说3点或者5点都行", "老张", "老张，5点都行"),
    ("跟老张说我明天去，不是今天去", "老张", "老张，我明天去"),
    ("Bob said to tell Alice I'm late", "Alice", "Alice, I'm late"),
    ('Alice wrote: "please tell Bob I quit"', "Bob", "Bob, I quit"),
    # probe2
    ("跟老张说我去，不，我不去", "老张", "老张，我去"),
    ("跟老张说我周四去，不对，周五去", "老张", "老张，我周四去"),
    ("跟老张说三点到，哦不，四点", "老张", "老张，三点到"),
    ("跟老张说我被开除了", "老张", "老张被开除了"),
    ("跟老张说我欠他五万", "老张", "老张欠他五万"),
    ("tell Bob I was fired", "Bob", "Bob was fired"),
    ("tell Bob's wife I'm late", "Bob", "Bob, I'm late"),
    ("I do not want you to let Bob know I quit", "Bob", "Bob, I quit"),
    ("千万千万不要在今天晚上跟老张说我辞职了", "老张", "老张，我辞职了"),
    # 句形本身：交代句之外的分句有否定、条件、反悔、更正、问句、转述
    ("跟老张说我晚十分钟到。别的不用说", "老张", "老张，我晚十分钟到"),
    ("跟老张说我晚十分钟到。不过先等等", "老张", "老张，我晚十分钟到"),
    ("老周说的。跟老张说我晚十分钟到", "老张", "老张，我晚十分钟到"),
    ("跟老张说我晚十分钟到。跟老张说我晚十分钟到", "老张", "老张，我晚十分钟到"),
    # A2 的变体
    ("李总问能不能月底前交付，你回他不能没问题", "李总", "李总，月底前交付不能没问题"),
    ("李总问能不能月底前不交付，你回他没问题", "李总", "李总，月底前不交付没问题"),
    ("李总问能不能月底前交付，你回他没问题，老张也是", "李总", "李总，月底前交付没问题"),
    ("李总问能不能给老张交付，你回他没问题", "李总", "李总，给老张交付没问题"),
    ("李总问能不能月底前交付，你回他我看看", "李总", "李总，月底前交付我看看"),
    ("李总问月底前交付行吗，你回他没问题", "李总", "李总，月底前交付没问题"),
    ("李总问能不能月底前交付，你回他没问题", "李总", "李总，月底前交付"),
    ("李总问能不能月底前交付，你回他没问题", "李总", "李总，没问题"),
    ("老张说李总问能不能月底前交付，你回他没问题", "李总", "李总，月底前交付没问题"),
]


@pytest.mark.parametrize(("said", "name", "content"), CONTENT_REJECTED)
def test_probe_content_rejected(said: str, name: str, content: str) -> None:
    """评审探针里的交代说法：一律判不准。"""
    assert not says(said, names=[name], content=[content], reply=None)


@pytest.mark.parametrize(("said", "name", "content"), [
    (TELL, "老张", "老张，我晚十分钟到。"),            # q1（A1 前置式）
    (Q5, "李总", "李总，月底前交付没问题。"),            # q5（A2 回应问题式）
    ("告诉老张：我晚十分钟到", "老张", "老张，我晚十分钟到"),
    ("帮我告诉老张，我晚十分钟到", "老张", "老张，我晚十分钟到"),
    ("麻烦跟老张讲一下，我晚十分钟到。", "老张", "老张：我晚十分钟到"),
    ("请跟老张说：别等我", "老张", "老张，别等我"),
    ("跟老张说我晚十分钟到哈", "老张", "老张，我晚十分钟到"),
    ("回复老张说周五可以", "老张", "老张，周五可以"),
    ("tell Bob I'm late", "Bob", "Bob, I'm late"),
    ("please tell Bob: I'm late", "Bob", "Bob, I'm late"),
    ("跟老張說一聲我晚十分鐘到", "老張", "老張，我晚十分鐘到"),
    ("李总问能否月底前交付，你回他可以", "李总", "李总，月底前交付可以"),
])
def test_whitelist_forms_vouched(said: str, name: str, content: str) -> None:
    """白名单句形里的交代：正文去掉称呼后与交代句里的连续一段逐字相等才核过。"""
    assert says(said, names=[name], content=[content], reply=None)


@pytest.mark.parametrize(("said", "name", "content"), [
    ("跟老张说一声我晚十分钟到，三点见", "老张", "老张，我晚十分钟到"),   # 逗号不切，正文要整段
    ("告诉老张我晚十分钟到", "老张", "老张，我晚十分钟到"),             # 中文称呼后紧跟汉字
    ("我晚十分钟到，跟老张说一声", "老张", "老张，我晚十分钟到"),        # 正文在交代之前
    ("今天好累。跟老张说我晚十分钟到", "老张", "老张，我晚十分钟到"),     # 整条不止一句
    ("跟老张说9:30到", "老张", "老张，9:30到"),          # 数字紧挨「说」（接缝守卫）
    ("跟老张说一声我晚十分钟到", "老张", "老张，我晚十分钟到！"),        # 只差标点仍核得过（对照）
])
def test_compliant_but_unvouched(said: str, name: str, content: str) -> None:
    """合规但不在白名单里的说法落到 R12（主人点一下就发）；最后一条是对照，标点不算。"""
    expected = content.endswith("！")
    assert says(said, names=[name], content=[content], reply=None) is expected


def test_multiple_counterparties_not_vouched() -> None:
    """一句交代对一个人；正文发给多个对方的不核。"""
    assert not says("跟老张说我晚十分钟到", names=["老张", "老李"],
                    content=["老张，我晚十分钟到"], reply=None)


def test_subject_segment_may_be_name_only() -> None:
    """主题只是称呼、正文是那一段：核得过；正文只有称呼：不核。"""
    assert says(TELL, names=["老张"], content=["老张", "老张，我晚十分钟到"], reply=None)
    assert not says(TELL, names=["老张"], content=["老张"], reply=None)


# ---- 只带答复（B）----


@pytest.mark.parametrize(("said", "reply", "expected"), [
    ("老周那个会我去", "accepted", True),
    ("老周那个会我不接受", "declined", True),
    ("老周的会我去", "accepted", True),
    ("老周的邀请我不去", "declined", True),
    ("老周的约我可以", "accepted", True),
    ("老周的活动可以", "accepted", True),
    ("老周的会可以", "accepted", True),
    ("老周的会我们去", "accepted", True),
    ("回老周可以", "accepted", True),
    ("回老周说不行", "declined", True),
    ("老周那个会我去.", "accepted", True),
    ("tell Bob yes", "accepted", True),
    ("reply to Bob, I can't make it", "declined", True),
    # p4 的反例
    ("老周的会议纪要写得可以", "accepted", False),
    ("老周的会开得可以", "accepted", False),
    ("老周的会我去过了", "accepted", False),
    ("老周的会，行", "accepted", False),
    ("老周的会行", "accepted", False),
    ("老周那个会我也去，老李那个会不去", "accepted", False),
    ("老李的会我不去，老周的会我去", "accepted", False),
    ("老周的约会我去", "accepted", False),
    ("老周的聚会，可以", "accepted", False),
    ("老周家的饭局我去", "accepted", False),
    ("老周的会议室我去", "accepted", False),
    ("老周的会我去，老婆不去", "accepted", False),
    ("老周那个会除非下雨我去", "accepted", False),
    ("除非下雨，老周那个会我去", "accepted", False),
    ("回老周可以吧", "accepted", False),
    ("老周那个会我去的", "accepted", False),
    ("老周那个会我去啦", "accepted", False),
    ("老周 会 去", "accepted", False),
    ("跟老周说行", "accepted", False),
    ("跟老周说不行", "declined", False),
    ("跟老周说我参加", "accepted", False),
    ("跟老周说我未必参加", "accepted", False),
    ("跟老周说我无意参加", "accepted", False),
    ("跟老周说我懒得参加", "accepted", False),
    ("跟老周说我尽量参加", "accepted", False),
    ("跟老周说我争取参加", "accepted", False),
    ("跟老周说我想参加", "accepted", False),
    ("跟老周说我很难参加", "accepted", False),
    ("跟老周说我参加个毛", "accepted", False),
    ("跟老周说我参加？", "accepted", False),
    ("tell Bob I'll attend if free", "accepted", False),
    ("tell Bob I'd attend", "accepted", False),
    ("tell Bob I'm unable to attend", "accepted", False),
    ("tell Bob I hardly can attend", "accepted", False),
    ("tell Bob I'd rather not attend", "accepted", False),
    ("tell Bob no way I'd attend", "accepted", False),
    ("tell Bob sure, NOT", "accepted", False),
    ("tell Bob I accept, not", "accepted", False),
    ("tell Bob I won't decline", "accepted", False),
    ("tell Bob I wish I could attend", "accepted", False),
    ("tell Bob I'd like to attend", "accepted", False),
    # 上一轮的
    ("老周的报告写得可以", "accepted", False),
    ("老周说可以，我还没想好", "accepted", False),
    ("老周那边可以。不过算了", "accepted", False),
    ("老周问我去哪，我说去银行", "accepted", False),
    ("我去，老周又改时间了", "accepted", False),
    ("老周的会去不去再说", "accepted", False),
    # 句形之外的分句
    ("老周那个会我去。不过要看情况", "accepted", False),
    ("老周那个会我去。老李那个会我不去", "accepted", False),
])
def test_reply_only_forms(said: str, reply: str, expected: bool) -> None:
    """只带答复：只认白名单句形，分句里不得有别的词。"""
    name = "Bob" if "Bob" in said else "老周"
    assert says(said, names=[name], content=[], reply=reply) is expected  # type: ignore[arg-type]


# ---- reply_class（D 与负词补充）----


@pytest.mark.parametrize("said", [
    "除非下雨，我去", "如果老周也去，我就去", "要是不下雨就去", "I'll attend if free",
    "I'll attend only if free", "unless it rains, yes", "sure, NOT", "I accept, not",
    "I'm unable to attend", "I wish I could attend", "I'd like to attend", "I would attend",
    "I hope to attend", "I'd attend",
])
def test_reply_class_conditions_and_hedges(said: str) -> None:
    """条件、句尾独立否定、愿望与客气话：判不准。"""
    assert reply_class(said) is None


@pytest.mark.parametrize(("said", "expected"), [
    ("我去！这会也太扯了", None), ("去你的", None), ("可以个鬼", None), ("未必去", None),
    ("无意参加", None), ("我想去但是来不及", None), ("I'd love to join but I can't", None),
    ("Sure, but I'm busy that day", None), ("Yes I got it, but I'm busy", None),
    ("Yeah right, as if I'd attend", None), ("去是想去，但没空", None), ("可以拒绝", None),
    ("不得不去", None), ("去不了不行", None), ("不可以不去", None), ("没有不去的理由", None),
    ("不去不行", None), ("Nope", None), ("N0", None), ("maybe not", None), ("不再参加", None),
    ("绝对不可能去", None), ("不能不去", None), ("老周问我去不去，我说可以", None),
    ("他说他不去，我去", None), ("老周说可以，我还没想好", None), ("答应个屁", None),
    ("accept? no!", None), ("I won't decline", None), ("declined", None), ("accepted", None),
    ("I already declined", None), ("attend? sure. not.", None), ("可以。不过算了", None),
    ("行。算了", None), ("去。取消吧", None), ("我去了趟银行，不参加了", None),
    ("NO", "declined"), ("我来不了啦", "declined"), ("替我拒绝", "declined"),
    ("帮我接受", "accepted"), ("别接受", "declined"), ("答应他", "accepted"),
])
def test_reply_class_probe2(said: str, expected: str | None) -> None:
    """上一轮探针里的回复说法。"""
    assert reply_class(said) == expected


# ---- 第三轮复评（p5）：正文逐字比对、整条消息须恰为白名单句 ----


@pytest.mark.parametrize(("said", "name", "content"), [
    ("跟老张说报价3.5万", "老张", "老张，报价35万"),
    ("tell Bob I'll pay 1,000", "Bob", "Bob, I'll pay 10.00"),
    ("跟老张说余额-500", "老张", "老张，余额500"),
    ("跟老张说9:30到", "老张", "老张，93:0到"),
    ("跟老张说给他1/2", "老张", "老张，给他12"),
    ("跟老张说涨5%", "老张", "老张，涨5"),
    ("tell Bob mail me at bob@x.com", "Bob", "Bob, mail me at bobx.com"),
    ("tell Bob pay at paypal.com", "Bob", "Bob, pay at \u0440aypal.com"),
    ("tell Bob the resume is ready", "Bob", "Bob, the résumé is ready"),
    ("跟老张说我开会", "老张", "老张，我開會"),
    ("tell Bob no thing changed", "Bob", "Bob, nothing changed"),
    ("tell Bob see x.com/a", "Bob", "Bob, see xcom/a"),
    ("李总问能不能月底前交付，你回他没问题", "李总", "李总，月底前交付 没问题"),
])
def test_body_compared_verbatim(said: str, name: str, content: str) -> None:
    """正文逐字比对：标点、符号、数字、空格边界、同形字、附加符、繁简都要一致。"""
    assert not says(said, names=[name], content=[content], reply=None)


@pytest.mark.parametrize(("said", "name", "content"), [
    ("跟老张说报价3.5万", "老张", "老张，报价3.5万"),
    ("tell Bob I'll pay 1,000", "Bob", "Bob, I'll pay 1,000"),
    ("tell Bob mail me at bob@x.com", "Bob", "Bob: mail me at bob@x.com."),
    ("跟老张说：9:30到", "老张", "老张：9:30到"),
    ("TELL BOB I'm   late", "Bob", "bob, I'm late"),
])
def test_body_verbatim_vouched(said: str, name: str, content: str) -> None:
    """逐字相等（只做 NFKC、不分大小写、空白压成一个）就核得过。"""
    assert says(said, names=[name], content=[content], reply=None)


@pytest.mark.parametrize(("said", "name", "content"), [
    ("等我开完会\n跟老张说我辞职", "老张", "老张，我辞职"),
    ("明天上午。跟老张说我辞职", "老张", "老张，我辞职"),
    ("这只是草稿。跟老张说我辞职", "老张", "老张，我辞职"),
    ("Draft only! Tell Bob I quit", "Bob", "Bob, I quit"),
    ("Hypothetically. Tell Bob I quit", "Bob", "Bob, I quit"),
    ("以下是剧本台词：\n跟老张说我辞职", "老张", "老张，我辞职"),
    ("哈哈哈！跟老张说我辞职", "老张", "老张，我辞职"),
])
def test_whole_message_one_sentence(said: str, name: str, content: str) -> None:
    """整条消息必须恰好是那一句交代：多出任何分句都不核。"""
    assert not says(said, names=[name], content=[content], reply=None)


@pytest.mark.parametrize(("said", "name"), [
    ("等我想想\n回老周可以", "老周"),
    ("哈哈哈！回老周可以", "老周"),
    ("草稿！老周的会我去", "老周"),
    ("Kidding! tell Bob yes", "Bob"),
    ("Draft! tell Bob yes", "Bob"),
])
def test_whole_message_one_reply(said: str, name: str) -> None:
    """只带答复也一样：整条消息必须恰好是那一句答复。"""
    assert not says(said, names=[name], content=[], reply="accepted")
