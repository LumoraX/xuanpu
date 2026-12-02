"""``DirectoryScopeIssuer`` 与 ``erasure_scope``、事件登记、资料存取。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.kernel.errors import InvalidRequestError, NotFoundError
from server.kernel.events.registry import registered
from server.kernel.owner import events  # noqa: F401 —— 导入即登记
from server.kernel.owner.directory_memory import MemoryOwnerDirectory
from server.kernel.owner.domain import Owner
from server.kernel.owner.ports import OwnerProfile
from server.kernel.owner.profiles import (
    Preferences,
    ProfileStore,
    validate_locale,
    validate_skin,
    validate_timezone,
)
from server.kernel.owner.scope_issuer import DirectoryScopeIssuer, erasure_scope
from server.kernel.scope import Actor, OwnerId, OwnerInactive
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import VersionConflict
from tests.fakes.scope import scope_for

A = OwnerId("own_a")


async def _dir(**statuses: str) -> MemoryOwnerDirectory:
    """按 名字=状态 建目录。"""
    d = MemoryOwnerDirectory()
    for name, st in statuses.items():
        await d.create_owner(Owner(OwnerId(name), st, None), None)  # type: ignore[arg-type]
    return d


async def test_unknown_owner_is_inactive() -> None:
    """目录里没有的主人两种签发都拒。"""
    issuer = DirectoryScopeIssuer(await _dir())
    with pytest.raises(OwnerInactive):
        await issuer.owner(A)
    with pytest.raises(OwnerInactive):
        await issuer.system(A, actor_id="x")


async def test_erasing_owner_refused_by_both() -> None:
    """注销中与已注销的主人，owner 与 system 都拒。"""
    issuer = DirectoryScopeIssuer(await _dir(own_e="erasing", own_g="erased"))
    for o in ("own_e", "own_g"):
        with pytest.raises(OwnerInactive):
            await issuer.owner(OwnerId(o))
        with pytest.raises(OwnerInactive):
            await issuer.system(OwnerId(o), actor_id="x")


async def test_erasure_scope_only_for_erasing() -> None:
    """active 的主人拿不到注销作用域；erasing 的拿到系统执行者。"""
    d = await _dir(own_a="active", own_e="erasing")
    with pytest.raises(OwnerInactive):
        await erasure_scope(d, A)
    with pytest.raises(OwnerInactive):
        await erasure_scope(d, OwnerId("own_none"))
    s = await erasure_scope(d, OwnerId("own_e"))
    assert s.actor == Actor("system", "owner.erasure")


async def test_system_issue_is_counted() -> None:
    """系统签发按 actor_id 计数；空 actor_id 抛 ValueError。"""
    issuer = DirectoryScopeIssuer(await _dir(own_a="active"))
    await issuer.system(A, actor_id="l3.dispatch")
    await issuer.system(A, actor_id="l3.dispatch")
    await issuer.system(A, actor_id="other")
    assert issuer.issued_counts()["l3.dispatch"] == 2
    with pytest.raises(ValueError):
        await issuer.system(A, actor_id="")


def test_events_registered() -> None:
    """七个事件都登记且拒绝多余字段。"""
    for name in ("Registered", "ProfileChanged", "LoginMethodLinked", "LoginMethodRemoved",
                 "ExportRequested", "ExportReady", "ErasureStarted"):
        model = registered(f"owner.{name}")
        assert model.model_config["extra"] == "forbid"
    assert registered("owner.Registered").model_validate({"method": "password"})
    with pytest.raises(ValidationError):
        registered("owner.Registered").model_validate({"method": "password", "x": 1})
    with pytest.raises(ValidationError):
        registered("owner.ExportReady").model_validate({"export_id": "e", "status": "queued"})


def test_validators() -> None:
    """时区、语言、皮肤校验。"""
    assert validate_timezone("Asia/Shanghai") == "Asia/Shanghai"
    for f, bad in ((validate_timezone, "Mars/X"), (validate_locale, "zh_CN"),
                   (validate_locale, "ZH"), (validate_skin, "Bad Skin"), (validate_skin, "1a")):
        with pytest.raises(InvalidRequestError):
            f(bad)
    assert validate_locale("en") == "en" and validate_skin("courtyard") == "courtyard"


async def _store_with_profile() -> tuple[MemoryStorage, ProfileStore]:
    """建好 own_a 资料的存储。"""
    storage = MemoryStorage()
    store = ProfileStore(storage)
    scope = scope_for("own_a")
    async with storage.unit_of_work(scope) as uow:
        await store.create(uow, scope, OwnerProfile(A, "甲", "a@example.com", "zh-CN",
                                                    "Asia/Shanghai"), Preferences())
    return storage, store


async def test_profile_update_changes_doc_and_appends_event() -> None:
    """update 一个事务里改文档并写事件；版本加一；不合规取值不落库。"""
    storage, store = await _store_with_profile()
    scope = scope_for("own_a")
    profile, prefs, v1 = await store.read(scope)
    assert (profile.timezone, prefs.skin, prefs.tianyan) == ("Asia/Shanghai", "courtyard", False)
    p2, pr2 = await store.update(scope, changes={"timezone": "Europe/Berlin"},
                                 prefs={"tianyan": True},
                                 event=("owner.ProfileChanged", {"fields": ["timezone", "tianyan"]}))
    assert (p2.timezone, pr2.tianyan) == ("Europe/Berlin", True)
    _, _, v2 = await store.read(scope)
    assert v2 == v1 + 1
    with pytest.raises(InvalidRequestError):
        await store.update(scope, changes={"timezone": "Mars/X"}, prefs={},
                           event=("owner.ProfileChanged", {"fields": ["timezone"]}))
    with pytest.raises(InvalidRequestError):
        await store.update(scope, changes={"owner_id": "x"}, prefs={},
                           event=("owner.ProfileChanged", {"fields": []}))
    assert (await store.read(scope))[2] == v2


async def test_profile_update_event_rolls_back_with_doc() -> None:
    """事件不合模型时整个事务回滚，文档不变。"""
    _, store = await _store_with_profile()
    scope = scope_for("own_a")
    before = await store.read(scope)
    with pytest.raises(Exception):  # noqa: B017 —— 事件校验错的具体类型不是本测试要钉的
        await store.update(scope, changes={"display_name": "乙"}, prefs={},
                           event=("owner.ProfileChanged", {"bogus": 1}))
    assert await store.read(scope) == before


async def test_missing_profile_and_duplicate_create() -> None:
    """没有文档读抛 NotFoundError；重复新建版本冲突。"""
    storage = MemoryStorage()
    store = ProfileStore(storage)
    scope = scope_for("own_a")
    with pytest.raises(NotFoundError):
        await store.read(scope)
    profile = OwnerProfile(A, "甲", None, "zh-CN", "Asia/Shanghai")
    async with storage.unit_of_work(scope) as uow:
        await store.create(uow, scope, profile, Preferences())
    with pytest.raises(VersionConflict):
        async with storage.unit_of_work(scope) as uow:
            await store.create(uow, scope, profile, Preferences())
