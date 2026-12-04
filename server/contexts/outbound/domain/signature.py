"""署名（N1 稿第 5.4 节；契约稿第 11.4 节）：按判定的依据与主人的对外名义定署名身份与文案。

署名是代码按依据加的固定句子，不是管家的话，所以不进 ``GateFacts.content``。

| 依据 | 默认 | ``always_as_owner`` | ``always_as_butler`` |
| --- | --- | --- | --- |
| ``owner_said``（含主人批准的） | ``owner`` | ``owner`` | ``butler`` |
| ``grant`` | ``butler`` | ``owner`` | ``butler`` |
| ``silence_rule`` | ``butler_unconfirmed`` | 同左 | 同左 |

久不回办的一律注明主人还没确认（裁定 N3-5），设置改不了它。
"""

from __future__ import annotations

from typing import Literal, get_args

from server.kernel.gate.ports import Basis  # noqa: TC001 —— 公开签名里的类型

OutwardMode = Literal["owner_confirmed_as_owner;grant_as_butler", "always_as_owner",
                      "always_as_butler"]
"""主人的对外名义设置（与管家魂的 ``OUTWARD_MODES`` 同值；本上下文不 import 管家）。"""

OUTWARD_MODES: tuple[OutwardMode, ...] = get_args(OutwardMode)
"""三种对外名义，默认在前。"""

DEFAULT_OUTWARD_MODE: OutwardMode = "owner_confirmed_as_owner;grant_as_butler"
"""产品目标的默认：主人确认过的用主人的名义，凭长期授权的署管家。"""

SignAs = Literal["owner", "butler", "butler_unconfirmed"]
"""署名身份：主人的名义（不加署名）、管家、管家代发且主人还没确认。"""

Locale = Literal["zh", "en"]
"""署名文案的语言。"""

_TABLE: dict[tuple[str, str], SignAs] = {
    ("owner_said", "owner_confirmed_as_owner;grant_as_butler"): "owner",
    ("owner_said", "always_as_owner"): "owner",
    ("owner_said", "always_as_butler"): "butler",
    ("grant", "owner_confirmed_as_owner;grant_as_butler"): "butler",
    ("grant", "always_as_owner"): "owner",
    ("grant", "always_as_butler"): "butler",
}
"""``owner_said``、``grant`` 两种依据按设置查表；``silence_rule`` 不查表。"""

_TEXT: dict[tuple[SignAs, Locale], str] = {
    ("butler", "zh"): "——{name}的管家",
    ("butler", "en"): "— {name}'s butler",
    ("butler_unconfirmed", "zh"): "（{name}的管家代发，{name}还没有确认）",
    ("butler_unconfirmed", "en"): "(Sent by {name}'s butler; {name} hasn't confirmed yet)",
}
"""署名文案模板（稿第 5.4 节逐字）；主人的名义不加署名。"""


def sign_as(basis: Basis | None, mode: OutwardMode) -> SignAs:
    """按依据与对外名义定署名身份。

    Raises:
        ValueError: 没有依据（不猜，稿第 8 节第 4 条），或不认识的对外名义。
    """
    if basis is None:
        raise ValueError("没有判定依据，定不了署名：不猜")
    if mode not in OUTWARD_MODES:
        raise ValueError(f"不认识的对外名义 {mode!r}")
    if basis == "silence_rule":
        return "butler_unconfirmed"
    return _TABLE[(basis, mode)]


def signature_text(sign: SignAs, *, locale: Locale, name: str) -> str:
    """署名的文案；主人的名义交回空串。``name`` 是主人的称呼（``OwnerProfiles.display_name``）。"""
    if sign == "owner":
        return ""
    return _TEXT[(sign, locale)].format(name=name)


__all__ = [
    "DEFAULT_OUTWARD_MODE",
    "OUTWARD_MODES",
    "Locale",
    "OutwardMode",
    "SignAs",
    "sign_as",
    "signature_text",
]
