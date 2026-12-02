"""纯个人空间「人物与关系（People）」领域包。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.memory.people.models import (
    ALLOWED_AVATAR_MIMES,
    MAX_AVATAR_BYTES,
    MAX_NOTES,
    MAX_PEOPLE,
    MAX_RELATIONS,
    SYMMETRIC_TYPES,
    AvatarMeta,
    BirthInfo,
    ContactEntry,
    MergeInput,
    NoteData,
    PeopleBundleInput,
    PersonProfile,
    RelationData,
    UnmergeInput,
)

if TYPE_CHECKING:
    from server.contexts.memory.people.service import PeopleService
    from server.contexts.memory.people.store import PeopleStore


def __getattr__(name: str) -> Any:
    """按需导入服务与存储：记忆的 ``domain`` 只用本包的纯模型与解析，不该连带装上旧服务的存储栈。"""
    if name == "PeopleService":
        from server.contexts.memory.people.service import PeopleService

        return PeopleService
    if name == "PeopleStore":
        from server.contexts.memory.people.store import PeopleStore

        return PeopleStore
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    "ALLOWED_AVATAR_MIMES",
    "AvatarMeta",
    "BirthInfo",
    "ContactEntry",
    "MAX_AVATAR_BYTES",
    "MAX_NOTES",
    "MAX_PEOPLE",
    "MAX_RELATIONS",
    "MergeInput",
    "NoteData",
    "PeopleBundleInput",
    "PeopleService",
    "PeopleStore",
    "PersonProfile",
    "RelationData",
    "SYMMETRIC_TYPES",
    "UnmergeInput",
]
