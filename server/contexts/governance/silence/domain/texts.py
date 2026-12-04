"""通知、提醒、回报与结论理由的中英文模板（设计稿第 5.4–5.6 节）。

只拼字，不做 IO。``lang`` 只认 ``"zh"``、``"en"``；``lang_of(locale)`` 把主人的语言设置换成它。
正文里的事由一律是判定的 ``summary``（闸门已查过不含外部原文），不放任何外来内容。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from datetime import datetime, tzinfo

Lang = Literal["zh", "en"]
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

NOTICE = {
    "do": {"zh": "{summary}。到 {when} 你还没回，我就照这份发出去，署名会注明你还没确认。",
           "en": "{summary}. If I haven't heard from you by {when}, I'll send it as drafted, "
                 "signed as sent by your butler without your confirmation."},
    "skip": {"zh": "{summary}。到 {when} 你还没回，这件我就先不办了。",
             "en": "{summary}. If I haven't heard from you by {when}, I'll hold off on this one."},
    "tainted": {"zh": "{summary}。这件碰过外面读来的内容，我不会自己办，一直等你定。",
                "en": "{summary}. This touched content read from outside, so I won't act on "
                      "it myself; it waits for you."},
    "answers": {"zh": "{summary}。这是在回应外面来的{item}，我不会自己回，一直等你定。",
                "en": "{summary}. This answers an incoming {item}, so I won't reply on my own; "
                      "it waits for you."},
    "off": {"zh": "{summary}。久不回自己判断已关，这件一直等你定。",
            "en": "{summary}. Acting when you don't reply is turned off, so this waits for you."},
}
"""「等我」通知的正文（第 5.4 节）。"""

ITEM = {"invite": {"zh": "邀请", "en": "invitation"}, "message": {"zh": "消息", "en": "message"}}

REMIND_TITLE = {"zh": "还没等到你回", "en": "Still waiting on you"}
REMIND = {"do": {"zh": "还没等到你回：{summary}。{when} 我会照这份发出去。",
                 "en": "Still waiting on you: {summary}. At {when} I'll send it as drafted."},
          "skip": {"zh": "还没等到你回：{summary}。{when} 我会先不办。",
                   "en": "Still waiting on you: {summary}. At {when} I'll hold off."}}
REMIND_EDITED = {"zh": "会发你改过的这一版。", "en": "I'll send the version you edited."}

RESULT_TITLE = {"zh": "你没回时我办的事", "en": "While you were away"}
REPORT_SKIP = {"zh": "你没回，{summary}这件先没办：{reason}。需要的话跟我说一声，我重新拟。",
               "en": "You didn't reply, so I held off on {summary}: {reason}. "
                     "Tell me if you want me to redraft it."}
REPORT_DROPPED = {"zh": "{summary}没有办：{reason}。", "en": "{summary} wasn't done: {reason}."}
REPORT_DONE = {"zh": "你到 {when} 没回，{summary}已按说好的发出，署名注明你还没确认。",
               "en": "You hadn't replied by {when}, so {summary} went out as agreed, marked as "
                     "not yet confirmed by you."}
REPORT_DONE_TAIL = {
    "message": {"zh": "发出去的撤不回，要补一句可以跟我说。",
                "en": "It can't be unsent; tell me if you want to follow up."},
    "invite": {"zh": "要撤回，在『更多』的日程里点撤回。",
               "en": "To withdraw it, use Withdraw in the calendar under More."},
}
REPORT_FAILED = {"zh": "{summary}到点去办了，没办成。", "en": "{summary}: I tried at the agreed "
                                                          "time, but it didn't go through."}

REASON = {
    "D1": {"zh": "期限快到或已过，现在办没有意义，收回不办",
           "en": "the deadline is too close or has passed, so I withdrew it"},
    "D2": {"zh": "我这边耽搁了，比说好的时间晚太多，先不办",
           "en": "I was delayed well past the agreed time, so I held off"},
    "D3": {"zh": "到点前说好了没回就先不办", "en": "we agreed to hold off if there was no reply"},
    "D4": {"zh": "拟稿在等你时我又改过，你没看过新的，先不发",
           "en": "I revised the draft while waiting and you haven't seen it, so I held off"},
    "D5": {"zh": "你到 {when} 没回，按说好的办了",
           "en": "you hadn't replied by {when}, so I went ahead as agreed"},
}
"""到点结论的理由（第 5.5 节），进 ``Gate.settle``、留痕与回报。"""

HOLD_DONE = {"zh": "好，{summary}到点不会自己办，一直等主人定。",
             "en": "OK, {summary} won't go out on its own; it waits for the owner."}


def lang_of(locale: str) -> Lang:
    """主人语言是中文用中文，否则用英文（与「等我」通知同一规则）。"""
    return "zh" if locale.lower().startswith("zh") else "en"


def when_text(at: datetime, *, tz: tzinfo, now: datetime, lang: Lang) -> str:
    """时刻的写法：与现在同一本地日只写「15:00」，否则「12月9日 15:00」/「Dec 9 15:00」。"""
    local = at.astimezone(tz)
    clock = local.strftime("%H:%M")
    if local.date() == now.astimezone(tz).date():
        return clock
    if lang == "zh":
        return f"{local.month}月{local.day}日 {clock}"
    return f"{_MONTHS[local.month - 1]} {local.day} {clock}"


def channel_of(action: str) -> Literal["message", "invite"]:
    """命令名 → 回报尾句按哪种渠道写：邀请类算 ``invite``，其余（邮件、消息）算 ``message``。"""
    return "invite" if "invite" in action else "message"


__all__ = ["HOLD_DONE", "ITEM", "NOTICE", "REASON", "REMIND", "REMIND_EDITED", "REMIND_TITLE",
           "REPORT_DONE", "REPORT_DONE_TAIL", "REPORT_DROPPED", "REPORT_FAILED", "REPORT_SKIP",
           "RESULT_TITLE", "Lang", "channel_of", "lang_of", "when_text"]
