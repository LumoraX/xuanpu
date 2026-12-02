"""通讯录名片 → 记忆断言的（谓词，值）：导入 vCard / CSV 时用，纯函数。

解析器交出的是旧人物的 ``PersonProfile`` 字典；这里把它的字段对到 ``predicates.py`` 的谓词表上。
"""

from __future__ import annotations

import re
from typing import Any

__all__ = ["profile_facts"]

_IM_KINDS = frozenset({"wechat", "feishu", "qq"})
"""记成 ``contact.im`` 的即时通讯种类。"""
_KEY = re.compile(r"[a-z0-9_]+")
"""扩展字段的键能直接做谓词后缀的形状。"""



def _birthday(birth: dict[str, Any]) -> str:
    """生日写成 ISO 风格：缺年份用 ``--MM-DD``，只知年份或年月就写到那一位；农历加前缀。"""
    year = f"{birth['year']:04d}" if birth["year"] is not None else "-"
    if birth["month"] is None:
        text = year
    elif birth["day"] is None:
        text = f"{year}-{birth['month']:02d}"
    else:
        text = f"{year}-{birth['month']:02d}-{birth['day']:02d}"
    return f"农历 {text}" if birth["calendar"] == "lunar" else text


def _contact_fact(entry: dict[str, Any]) -> tuple[str, str]:
    """一条联系方式：电话、邮箱各一个谓词；即时通讯记 ``contact.im``（值带种类）；其余记备注。"""
    kind, value = entry["kind"], str(entry["value"])
    if kind in ("phone", "email"):
        return f"contact.{kind}", value
    if kind in _IM_KINDS:
        return "contact.im", f"{kind}:{value}"
    return "note.contact", value


def _extra_text(raw: Any) -> str:
    """扩展字段的值转文字：列表用顿号连，布尔写 true / false。"""
    if isinstance(raw, list):
        return "、".join(str(x) for x in raw)
    if isinstance(raw, bool):
        return "true" if raw else "false"
    return str(raw)


def _extra_fact(key: str, raw: Any) -> tuple[str, str]:
    """扩展字段：住址记 ``contact.address``；键能做谓词后缀就 ``note.extra.<键>``，否则键写进值。"""
    value = _extra_text(raw)
    slug = key.strip().casefold()
    if slug == "address":
        return "contact.address", value
    if _KEY.fullmatch(slug):
        return f"note.extra.{slug}", value
    return "note.extra", f"{key}：{value}"


def profile_facts(profile: dict[str, Any]) -> list[tuple[str, str]]:
    """解析器交出的名片（``PersonProfile`` 字典）→（谓词，值）列表；不含组织（要先解析成实体）。

    空值原样留在列表里，由调用方跳过（字段没填不算跳过）。
    """
    facts = [("title", profile["title"]), ("department", profile["department"]),
             ("city", profile["city"])]
    if profile["gender"] != "unknown":
        facts.append(("gender", profile["gender"]))
    if profile["birth"] is not None:
        facts.append(("birthday", _birthday(profile["birth"])))
    facts.extend(_contact_fact(e) for e in profile["contacts"])
    facts.extend(_extra_fact(k, v) for k, v in profile["extra"].items())
    facts.append(("note.summary", profile["summary"]))
    facts.extend(("note.tags", tag) for tag in profile["tags"])
    return facts
