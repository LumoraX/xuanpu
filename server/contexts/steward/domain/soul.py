"""魂、名字与管家档案；系统提示只有名字那一行随主人变。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

OUTWARD_MODES = ("owner_confirmed_as_owner;grant_as_butler", "always_as_owner", "always_as_butler")
DEFAULT_OUTWARD_MODE = OUTWARD_MODES[0]
# 默认魂的文本路径：只算路径、不读文件（导入时不做 IO）
DEFAULT_SOUL_PATH = Path(__file__).resolve().parents[1] / "butler" / "skills" / "butler" / "SOUL.md"


@dataclass(frozen=True)
class Soul:
    """管家的魂：一段文字，带版本与最后编辑者。"""

    text: str
    version: int
    edited_by: str


@dataclass(frozen=True)
class ButlerProfile:
    """管家档案：名字、对外名义与头几天的进度。"""

    name: str | None
    outward_mode: str
    outward_asked_at: datetime | None
    onboarding_started_at: datetime | None
    onboarding_asked: tuple[str, ...]
    version: int

    @classmethod
    def initial(cls) -> ButlerProfile:
        """全新主人的初始档案。"""
        return cls(
            name=None,
            outward_mode=DEFAULT_OUTWARD_MODE,
            outward_asked_at=None,
            onboarding_started_at=None,
            onboarding_asked=(),
            version=0,
        )


def name_line(name: str | None) -> str:
    """告诉模型主人给它起的名字；这是名字唯一出现的地方。"""
    if name:
        return f"主人叫你「{name}」。"
    return "主人还没给你起名字。"


def system_prompt(soul_text: str, name: str | None, *, rules: str) -> str:
    """魂、名字行、规则三段相连，段间空一行。"""
    return f"{soul_text}\n\n{name_line(name)}\n\n{rules}"
