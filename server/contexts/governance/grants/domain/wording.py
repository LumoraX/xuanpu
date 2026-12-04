"""由授权的结构生成复述与条件说法（设计稿第 5.2 节第 6 条）。

卡上写的就是机器会怎么判：复述只由结构生成，不收调用方（模型）的措辞，所以措辞改不了范围。
复述至多 120 字，含对象、动作、条件与到期日；太长时先把对象缩成「某某等 N 位」，再去掉时间表的交代。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.governance.grants.domain.model import parse_weekdays

if TYPE_CHECKING:
    from datetime import tzinfo

    from server.contexts.governance.api import GrantCondition, GrantSchedule, GrantScope

SUMMARY_MAX = 120
"""复述的字数上限（契约稿第 5 节）。"""

_ACTIONS_ZH = {
    "outbound.respond_invite": "回复会议邀请",
    "outbound.send_invite": "发会议邀请",
    "outbound.send_mail": "发邮件",
    "outbound.send_message": "发消息",
}
_ACTIONS_EN = {
    "outbound.respond_invite": "reply to meeting invites",
    "outbound.send_invite": "send meeting invites",
    "outbound.send_mail": "send email",
    "outbound.send_message": "send messages",
}
_DAYS_ZH = "一二三四五六日"
_DAYS_EN = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def action_text(name: str, locale: str = "zh") -> str:
    """一个动作的说法；不认识的命令照写命令名。"""
    table = _ACTIONS_EN if locale.startswith("en") else _ACTIONS_ZH
    return table.get(name, name)


def _weekdays_text(text: str, locale: str) -> str:
    """``1-5`` → 「周一至周五」；``1,3,5`` → 「周一、周三、周五」。"""
    days = sorted(parse_weekdays(text))
    en = locale.startswith("en")
    names = [_DAYS_EN[d - 1] if en else f"周{_DAYS_ZH[d - 1]}" for d in days]
    contiguous = len(days) > 2 and days == list(range(days[0], days[-1] + 1))
    if contiguous:
        return f"{names[0]}–{names[-1]}" if en else f"{names[0]}至{names[-1]}"
    return ", ".join(names) if en else "、".join(names)


def condition_text(cond: GrantCondition, locale: str = "zh") -> str:
    """一条条件的说法（卡片、「更多」与复述共用）。"""
    en = locale.startswith("en")
    params = cond.params
    if cond.kind == "no_conflict":
        return "no clash with my calendar" if en else "不和已有日程冲突"
    if cond.kind == "working_hours":
        days = _weekdays_text(params["weekdays"], locale)
        return f"{days} {params['start']}–{params['end']}"
    n = params["n"]
    return f"at most {n} per week" if en else f"每周至多 {n} 次"


def schedule_text(schedule: GrantSchedule, *, brief: bool = True) -> str:
    """时间表的说法：「每周一 09:00 办『…』」；``brief`` 为假时不带交代。"""
    if schedule.kind == "weekly":
        when = f"每周{_DAYS_ZH[schedule.day - 1]} {schedule.at}"
    elif schedule.kind == "monthly":
        when = f"每月 {schedule.day} 日 {schedule.at}"
    else:
        when = f"{schedule.on.isoformat() if schedule.on else ''} {schedule.at}"
    if not brief:
        return f"{when}到点办"
    short = schedule.brief if len(schedule.brief) <= 20 else schedule.brief[:19] + "…"
    return f"{when}办「{short}」"


def _people(labels: list[str], *, short: bool) -> str:
    """对象的说法；``short`` 时缩成「某某等 N 位」。"""
    if short and len(labels) > 1:
        return f"{labels[0]}等 {len(labels)} 位"
    return "、".join(labels)


def summarize(scope: GrantScope, tz: tzinfo) -> str:
    """按结构生成复述（≤120 字）：对谁、什么条件下直接做什么、到哪天。

    例：「老周：周一至周五 09:00–18:00、不和已有日程冲突时直接回复会议邀请，到 2027-03-01」。
    """
    labels = [r.label for r in scope.counterparty_rules]
    actions = "、".join(action_text(a) for a in scope.actions)
    conds = "、".join(condition_text(c) for c in scope.conditions)
    until = scope.until.astimezone(tz).date().isoformat()
    for short, with_brief in ((False, True), (True, True), (True, False)):
        text = f"{_people(labels, short=short)}：{conds + '时' if conds else ''}直接{actions}"
        if scope.schedule is not None:
            text += f"；{schedule_text(scope.schedule, brief=with_brief)}"
        text += f"，到 {until}"
        if len(text) <= SUMMARY_MAX:
            return text
    # 极端情况（六个动作加三种条件）：去掉条件说法，保住对象、动作与到期日
    text = f"{_people(labels, short=True)}：按条件直接{actions}，到 {until}"
    return text[:SUMMARY_MAX]


__all__ = ["SUMMARY_MAX", "action_text", "condition_text", "schedule_text", "summarize"]
