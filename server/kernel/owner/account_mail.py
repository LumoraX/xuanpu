"""账号服务发的三种信：确认邮箱、重置口令、你已经有账号了。

正文中英各一句加链接；链接里的令牌放在片段（``#token=``）里，浏览器不会把它发给服务端，也不进
Referer。正文里只有链接，不写口令或别的个人信息。
"""

from __future__ import annotations

VERIFY_SUBJECT = "确认你的玄圃邮箱"
"""确认邮箱的信的标题。"""
RESET_SUBJECT = "重置玄圃口令"
"""重置口令的信的标题。"""
ALREADY_SUBJECT = "你已经有玄圃账号了"
"""已注册的邮箱又来注册时，那封找回信的标题。"""


def verify_mail(link: str) -> tuple[str, str]:
    """确认邮箱的信：``(标题, 正文)``。"""
    body = (
        "点下面的链接确认邮箱、完成注册（24 小时内有效；不是你本人注册的请忽略这封信）。\n"
        "Open the link below to confirm your email and finish signing up "
        "(valid for 24 hours; ignore this mail if you did not sign up).\n"
        f"{link}\n"
    )
    return VERIFY_SUBJECT, body


def reset_mail(link: str) -> tuple[str, str]:
    """重置口令的信：``(标题, 正文)``。"""
    body = (
        "点下面的链接设置新口令（1 小时内有效；不是你本人申请的请忽略这封信）。\n"
        "Open the link below to set a new password "
        "(valid for 1 hour; ignore this mail if you did not ask for it).\n"
        f"{link}\n"
    )
    return RESET_SUBJECT, body


def already_registered_mail(link: str) -> tuple[str, str]:
    """已有账号的邮箱又来注册：提示直接登录，附一条重置口令的链接。"""
    body = (
        "这个邮箱已经注册过玄圃，直接登录即可；忘了口令可以用下面的链接重设（1 小时内有效）。\n"
        "This email already has a Xuanpu account: just sign in, or reset your password "
        "with the link below (valid for 1 hour).\n"
        f"{link}\n"
    )
    return ALREADY_SUBJECT, body


__all__ = [
    "ALREADY_SUBJECT", "RESET_SUBJECT", "VERIFY_SUBJECT",
    "already_registered_mail", "reset_mail", "verify_mail",
]
