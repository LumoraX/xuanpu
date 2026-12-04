"""推送里放什么（N6 设计稿第 5.4 节）：纯函数，没有 IO。

推送正文虽经 ``aes128gcm`` 端到端加密，解开后的那句话会出现在锁屏与系统通知中心，所以只放：
固定的标题、按种类定死的一句话（带条数）、回到玄圃某页的相对链接、系统通知的 ``tag``、是否再响、
投递号与订阅号（回执用），再用空格补齐到 512 字节，推送服务从密文长度看不出是哪种。
**不用通知的 ``title``、``body``**，也不放人名、事项名。
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

PAYLOAD_BYTES = 512
"""明文恒定的字节数。"""
LINKS = frozenset({"/", "/#waiting", "/#notifications"})
"""点开推送能去的地方（只有这几个相对路径）。"""
TAG_CHARS = 22
"""``tag`` 取哈希的前几个字符。"""

_TITLE = {"zh": "玄圃", "en": "Xuanpu"}
_RESULT = ("交代的事有回音了", "An update on something you asked for", "/#notifications")
_TEXTS: dict[str, tuple[str, str, str]] = {
    "result": _RESULT,
    "follow_up": _RESULT,
    "reminder": ("你设的提醒到了", "A reminder you set is due", "/#notifications"),
    "brief": ("晨报到了", "Your morning brief is ready", "/"),
}
"""种类 → （中文、英文、链接）；``decision`` 与批量句带条数，单独写。"""
_OTHER = ("管家有件要紧的事找你", "Your butler needs you", "/#notifications")
"""其余种类（``concern`` 与不认识的）。"""


def _english(locale: str) -> bool:
    """不是中文就说英文（同邮件的取法）。"""
    return not locale.lower().startswith("zh")


def message_for(kinds: Sequence[str], *, batch: bool, locale: str) -> tuple[str, str]:
    """这次推送说的那句话与链接。

    Args:
        kinds: 这次投递里各条通知的种类（按投递记录里的顺序）。
        batch: 是不是静默结束后的合并批。
        locale: 主人的语言。
    """
    en = _english(locale)
    n = len(kinds)
    if batch and n > 1:
        text = f"{n} things came in during quiet hours" if en else f"静默时段里攒了 {n} 件事"
        return text, "/#notifications"
    kind = kinds[0] if kinds else ""
    if kind == "decision":
        if en:
            text = "1 thing needs your call" if n == 1 else f"{n} things need your call"
        else:
            text = f"有 {n} 件事等你定"
        return text, "/#waiting"
    zh, english, link = _TEXTS.get(kind, _OTHER)
    return (english if en else zh), link


def tag_for(owner_id: str, kind: str, ref: str | None, delivery_id: str) -> str:
    """系统通知的 ``tag``：同一件事（同主人、同种类、同 ``ref``）相同，后一条顶替前一条。

    哈希里带主人号：不同主人的同号事项不会互相顶替。没有 ``ref`` 时用投递号（各管各的）。
    """
    if not ref:
        return delivery_id
    digest = hashlib.sha256(f"{owner_id}\x00{kind}\x00{ref}".encode()).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii")[:TAG_CHARS]


def delivery_tag(owner_id: str, delivery_id: str, items: Sequence[Mapping[str, Any]]) -> str:
    """一次投递的 ``tag``：静默后的合并批用投递号；单条按第一条通知的种类与 ``ref``。"""
    if delivery_id.startswith("quiet-") or not items:
        return delivery_id
    first = items[0]
    return tag_for(owner_id, str(first.get("kind", "")), first.get("ref"), delivery_id)


def build_payload(*, owner_id: str, delivery_id: str, subscription_id: str,
                  items: Sequence[Mapping[str, Any]], locale: str) -> bytes:
    """一台设备要收的明文：白名单的键，补齐到 ``PAYLOAD_BYTES`` 字节。

    ``items`` 是这次投递里还没读的通知文档；只读它们的 ``kind``、``ref`` 与 ``merge``。
    """
    batch = delivery_id.startswith("quiet-")
    text, link = message_for([str(i["kind"]) for i in items], batch=batch, locale=locale)
    tag = delivery_tag(owner_id, delivery_id, items)
    data: dict[str, Any] = {
        "v": 1, "d": delivery_id, "s": subscription_id,
        "t": _TITLE["en" if _english(locale) else "zh"], "b": text, "u": link, "g": tag,
        # merge=False 的通知（到点前提醒）：顶替同一件事的旧通知时也再响一次
        "r": any(i.get("merge", True) is False for i in items), "p": ""}
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > PAYLOAD_BYTES:
        raise ValueError("推送明文超过 512 字节")
    data["p"] = " " * (PAYLOAD_BYTES - len(raw))
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


__all__ = ["LINKS", "PAYLOAD_BYTES", "TAG_CHARS", "build_payload", "delivery_tag", "message_for", "tag_for"]
