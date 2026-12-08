"""主人资料文档的读写：``ProfileStore`` 与实现 ``OwnerProfiles`` 的 ``DocumentOwnerProfiles``。

资料与偏好存在一份文档里（集合 ``owner.profile``、id ``profile``），标签 ``OWNER_LABEL``。
改动与事件在同一个 ``UnitOfWork`` 里提交；版本冲突照常抛 ``VersionConflict``。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from server.kernel.errors import InvalidRequestError, NotFoundError
from server.kernel.owner.deferred import Deferred, resolve
from server.kernel.owner.domain import parse_owner_kind
from server.kernel.owner.ports import OwnerProfile
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.owner.domain import OwnerKind
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, Storage, UnitOfWork

PROFILE_COLLECTION = "owner.profile"
PROFILE_ID = "profile"
DEFAULT_LOCALE = "zh-CN"
DEFAULT_TIMEZONE = "Asia/Shanghai"
DEFAULT_SKIN = "courtyard"

_LOCALE = re.compile(r"^[a-z]{2}(-[A-Z]{2})?$")
_SKIN = re.compile(r"^[a-z][a-z0-9._:-]{0,62}$")
_PROFILE_FIELDS = frozenset({"display_name", "email", "locale", "timezone"})
_PREF_FIELDS = frozenset({"skin", "tianyan", "skin_prefs"})
_MAX_SKIN_PREFS_BYTES = 16384


@dataclass(frozen=True)
class Preferences:
    """主人的偏好：界面皮肤、是否开天眼、按皮肤存放的跨设备皮肤偏好。"""

    skin: str = DEFAULT_SKIN
    tianyan: bool = False
    skin_prefs: dict[str, Any] = field(default_factory=dict)


def validate_timezone(tz: str) -> str:
    """时区必须是 ``ZoneInfo`` 认得的 IANA 名，否则抛 ``InvalidRequestError``。"""
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError, OSError) as e:
        raise InvalidRequestError(f"不认得的时区：{tz!r}") from e
    return tz


def validate_locale(loc: str) -> str:
    """语言形如 ``zh``、``zh-CN``，否则抛 ``InvalidRequestError``。"""
    if not _LOCALE.match(loc):
        raise InvalidRequestError(f"语言格式不对：{loc!r}（形如 zh-CN）")
    return loc


def validate_skin(s: str) -> str:
    """皮肤名小写字母开头，只含小写字母、数字、连字符，至多 63 字符。"""
    if not _SKIN.match(s):
        raise InvalidRequestError(f"皮肤名格式不对：{s!r}")
    return s


def validate_skin_prefs(raw: object) -> dict[str, Any]:
    """皮肤偏好必须是可 JSON 序列化、键为字符串、体积 ≤ 16 KiB 的字典。"""
    if not isinstance(raw, dict) or not all(isinstance(k, str) for k in raw):
        raise InvalidRequestError("skin_prefs 必须是字符串键字典")
    try:
        encoded = json.dumps(raw, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as e:
        raise InvalidRequestError("skin_prefs 必须可 JSON 序列化") from e
    if len(encoded) > _MAX_SKIN_PREFS_BYTES:
        raise InvalidRequestError(f"skin_prefs 超过上限 {_MAX_SKIN_PREFS_BYTES} 字节")
    return dict(raw)


def _body(profile: OwnerProfile, prefs: Preferences) -> dict[str, Any]:
    """资料与偏好合成文档正文（主人 id 在作用域里，不入正文）。

    个人资料的正文不写 ``kind`` 键，与第一版逐字相同；只有组织资料写 ``kind: organization``。
    ``skin_prefs`` 为空时不写入正文，保证第一版文档格式不变。
    """
    pref_body: dict[str, Any] = {"skin": prefs.skin, "tianyan": prefs.tianyan}
    if prefs.skin_prefs:
        pref_body["skin_prefs"] = dict(prefs.skin_prefs)
    body: dict[str, Any] = {
        "display_name": profile.display_name, "email": profile.email,
        "locale": profile.locale, "timezone": profile.timezone,
        "prefs": pref_body,
    }
    if profile.kind != "person":
        body["kind"] = profile.kind
    return body


def _kind(body: Mapping[str, Any]) -> OwnerKind:
    """正文里的主人类型：没有 ``kind`` 键就是个人（第一版只写个人资料）；不认得的取值抛 ``ValueError``。"""
    if "kind" not in body:
        return "person"
    return parse_owner_kind(body["kind"])


def _parse(scope: Scope, doc: Document) -> tuple[OwnerProfile, Preferences]:
    """文档还原成资料与偏好；缺字段就是坏数据，直接抛 ``KeyError``。"""
    b = doc.body
    profile = OwnerProfile(owner_id=scope.owner_id, display_name=b["display_name"],
                           email=b["email"], locale=b["locale"], timezone=b["timezone"],
                           kind=_kind(b))
    p = b["prefs"]
    raw_skin_prefs = p.get("skin_prefs")
    skin_prefs = dict(raw_skin_prefs) if isinstance(raw_skin_prefs, dict) else {}
    return profile, Preferences(skin=p["skin"], tianyan=p["tianyan"], skin_prefs=skin_prefs)


def _apply(profile: OwnerProfile, prefs: Preferences, changes: Mapping[str, Any],
           pref_changes: Mapping[str, Any]) -> tuple[OwnerProfile, Preferences]:
    """校验并套用改动；不认得的字段、不合规的取值抛 ``InvalidRequestError``。"""
    bad = (set(changes) - _PROFILE_FIELDS) | (set(pref_changes) - _PREF_FIELDS)
    if bad:
        raise InvalidRequestError(f"不认得的字段：{sorted(bad)}")
    if "timezone" in changes:
        validate_timezone(changes["timezone"])
    if "locale" in changes:
        validate_locale(changes["locale"])
    normalized_prefs = dict(pref_changes)
    if "skin" in normalized_prefs:
        validate_skin(normalized_prefs["skin"])
    if "tianyan" in normalized_prefs and not isinstance(normalized_prefs["tianyan"], bool):
        raise InvalidRequestError("tianyan 必须是布尔值")
    if "skin_prefs" in normalized_prefs:
        normalized_prefs["skin_prefs"] = validate_skin_prefs(normalized_prefs["skin_prefs"])
    return replace(profile, **changes), replace(prefs, **normalized_prefs)


class ProfileStore:
    """资料文档的存取。"""

    def __init__(self, storage: Deferred[Storage] | Storage) -> None:
        """存储可以是组合根的 ``Deferred`` 或现成的对象。"""
        self._storage = storage

    def _st(self) -> Storage:
        """取存储：``Deferred`` 就现取。"""
        s = self._storage
        return resolve(s)

    async def _read_doc(self, scope: Scope) -> Document:
        """读资料文档；没有抛 ``NotFoundError``。"""
        doc = await self._st().documents.get(scope, PROFILE_COLLECTION, PROFILE_ID)
        if doc is None:
            raise NotFoundError("没有这位主人的资料")
        return doc

    async def read(self, scope: Scope) -> tuple[OwnerProfile, Preferences, int]:
        """读资料、偏好与文档版本；没有文档抛 ``NotFoundError``。"""
        doc = await self._read_doc(scope)
        profile, prefs = _parse(scope, doc)
        return profile, prefs, doc.version

    async def create(self, uow: UnitOfWork, scope: Scope, profile: OwnerProfile,
                     prefs: Preferences) -> None:
        """在调用方的事务里新建资料文档（已存在则版本冲突）。"""
        validate_timezone(profile.timezone)
        validate_locale(profile.locale)
        validate_skin(prefs.skin)
        await uow.documents.put(scope, PROFILE_COLLECTION, PROFILE_ID, _body(profile, prefs),
                                label=OWNER_LABEL, expected_version=None)

    async def append_event(self, scope: Scope, event_type: str, payload: dict[str, Any]) -> None:
        """单独追加一条主人事件（不改文档）。"""
        async with self._st().unit_of_work(scope) as uow:
            uow.events.append(event_type, payload, label=OWNER_LABEL)

    async def update(self, scope: Scope, *, changes: Mapping[str, Any],
                     prefs: Mapping[str, Any],
                     event: tuple[str, dict[str, Any]]) -> tuple[OwnerProfile, Preferences]:
        """一个事务里改文档并追加事件；与读之后的并发改动撞了抛版本冲突。"""
        async with self._st().unit_of_work(scope) as uow:
            doc = await uow.documents.get(scope, PROFILE_COLLECTION, PROFILE_ID)
            if doc is None:
                raise NotFoundError("没有这位主人的资料")
            profile, cur = _parse(scope, doc)
            new_profile, new_prefs = _apply(profile, cur, changes, prefs)
            await uow.documents.put(scope, PROFILE_COLLECTION, PROFILE_ID,
                                    _body(new_profile, new_prefs), label=OWNER_LABEL,
                                    expected_version=doc.version)
            uow.events.append(event[0], event[1], label=OWNER_LABEL)
        return new_profile, new_prefs


class DocumentOwnerProfiles(ProfileStore):
    """``OwnerProfiles`` 的真实现：读资料文档。"""

    async def profile(self, scope: Scope) -> OwnerProfile:
        """作用域里那位主人的资料；没有抛 ``NotFoundError``。"""
        return (await self.read(scope))[0]
