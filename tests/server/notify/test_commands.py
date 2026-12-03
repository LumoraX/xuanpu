"""设置与已读命令、查询、组合接线测试（L11 设计稿第 6 节验收 3、11）。"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING, Any, cast

import pytest

from server.composition import Composer, compose_all
from server.kernel.clock import WallClock
from server.kernel.commands import CommandBus
from server.kernel.config import ServerConfig
from server.kernel.connectors.sources import SourceDirectory
from server.kernel.errors import InvalidRequestError
from server.kernel.events.registry import registered
from server.kernel.gate.ports import EffectClass, UndoRegistry
from server.kernel.notify.email import EmailNotConfiguredError
from server.kernel.notify.notifier import OwnerNotifier
from server.kernel.notify.ports import Notification, Notifier, TransactionalMail
from server.kernel.storage.ports import Storage
from tests.fakes.notify import RecordingNotifier
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeSelfMessenger, FakeSourceDirectory
from tests.server.notify.conftest import START
from tests.server.test_v1_wiring import config

if TYPE_CHECKING:
    from server.kernel.events.ports import EventReader

A = scope_for("own_a")
MODULES = ["server.composition.notify", "tests.fakes.composition_filler"]


def build(**notify: Any) -> Composer:
    """组合：本线真组合模块，其余补假实现。"""
    cfg = config()
    if notify:
        raw = cfg.model_dump(mode="json")
        raw["v1"]["notify"] = notify
        cfg = ServerConfig.model_validate(raw)
    return compose_all(cfg, modules=MODULES, overrides={WallClock: lambda: START})


@pytest.fixture
def composer() -> Composer:
    """默认配置（没配发信）的组合根。"""
    return build()


def _bus(composer: Composer) -> CommandBus:
    """命令总线。"""
    return cast("CommandBus", composer.port(CommandBus))


async def _changed(composer: Composer) -> list[dict[str, Any]]:
    """A 名下的 ``notify.SettingsChanged`` 载荷。"""
    reader = cast("EventReader", composer.port(Storage))
    return [e.payload for e in await reader.read(A, types={"notify.SettingsChanged"})]


def test_real_notifier_wired_and_notify_events_registered(composer: Composer) -> None:
    """交出的是本线的真实现（外壳），事件类型都登记了，两条命令都有表单。"""
    notifier = composer.port(Notifier)
    assert not isinstance(notifier, RecordingNotifier)
    assert isinstance(notifier.real, OwnerNotifier)
    for name in ("NotificationPosted", "NotificationMerged", "NotificationRead",
                 "DeliveryFinished", "SettingsChanged"):
        registered(f"notify.{name}")
    specs = composer.commands()
    update = specs["notify.update_settings"]
    assert (update.effect, update.change, update.touches, update.undoable) == (
        EffectClass.OWNER_DOMAIN, "modify", frozenset({"setting"}), True)
    assert update.form.section == "settings"
    mark = specs["notify.mark_read"]
    assert (mark.change, mark.undoable, mark.form.list_query) == ("modify", False, "notify.list")


async def test_update_settings_has_undo_for_thirty_days(composer: Composer) -> None:
    """验收 11：改设置带 30 天撤回句柄。"""
    result = await _bus(composer).dispatch(A, "notify.update_settings", {"daily_limit": 5})
    assert result.ok and result.undo is not None
    assert result.data["daily_limit"] == 5 and result.data["remaining_today"] == 5
    span = result.undo.expires_at - datetime(2026, 12, 1, 9, tzinfo=UTC)
    assert abs(span - timedelta(days=30)) < timedelta(minutes=1)


async def test_put_0730_then_undo(composer: Composer) -> None:
    """验收 3：改成 07:30 后返回 07:30、发一条 SettingsChanged；撤回回到 08:00 再发一条。"""
    result = await _bus(composer).dispatch(A, "notify.update_settings", {"brief_time": "07:30"})
    notifier = cast("Notifier", composer.port(Notifier))
    assert (await notifier.settings(A)).brief_local_time == time(7, 30)
    assert [c["brief_time"] for c in await _changed(composer)] == ["07:30"]
    undo = cast("UndoRegistry", composer.port(UndoRegistry))
    assert result.undo is not None
    restored = await undo.undo(A, result.undo.undo_id)
    assert restored.ok
    assert (await notifier.settings(A)).brief_local_time == time(8)
    assert [c["brief_time"] for c in await _changed(composer)] == ["07:30", "08:00"]


@pytest.mark.parametrize("bad", [{"daily_limit": 21}, {"brief_time": "25:00"},
                                 {"quiet_start": "7:00"}, {"daily_limit": -1}])
async def test_invalid_settings_rejected(composer: Composer, bad: dict[str, Any]) -> None:
    """验收 11：越界与不合格式的被拒，设置不变。"""
    result = await _bus(composer).dispatch(A, "notify.update_settings", bad)
    assert not result.ok and result.reason is not None and "入参不合法" in result.reason
    assert await _changed(composer) == []


async def test_nothing_to_change_refused(composer: Composer) -> None:
    """什么都没给：拒绝，不登记撤回。"""
    result = await _bus(composer).dispatch(A, "notify.update_settings", {})
    assert not result.ok and result.data["error"] == "nothing_to_change"


async def test_self_message_requires_connection(composer: Composer) -> None:
    """没连飞书时打不开；连上之后能打开。"""
    refused = await _bus(composer).dispatch(A, "notify.update_settings",
                                            {"self_message_enabled": True})
    assert not refused.ok and refused.data["error"] == "self_message_unavailable"
    sources = cast("FakeSourceDirectory", composer.port(SourceDirectory))
    sources.connect("own_a", "self_message", FakeSelfMessenger())
    ok = await _bus(composer).dispatch(A, "notify.update_settings",
                                       {"self_message_enabled": True})
    assert ok.ok and ok.data["self_message_enabled"] is True
    assert ok.data["self_message_available"] is True


async def test_mark_read_and_list_via_bus(composer: Composer) -> None:
    """经总线发通知、列出、标已读；二选一不对被拒。"""
    notifier = cast("Notifier", composer.port(Notifier))
    sent = await notifier.notify(A, Notification("concern", "interrupt", "标题", "正文", None,
                                                 True))
    deferred = await notifier.notify(A, Notification("concern", "digest", "攒着", "正文", None,
                                                     True))
    bus = _bus(composer)
    listed = await bus.query(A, "notify.list", {"state": "deferred"})
    assert [i["notification_id"] for i in listed["items"]] == [deferred.notification_id]
    bad = await bus.dispatch(A, "notify.mark_read", {})
    assert not bad.ok and bad.data["error"] == "invalid_target"
    one = await bus.dispatch(A, "notify.mark_read", {"notification_id": sent.notification_id})
    assert one.ok and one.data["notification_ids"] == [sent.notification_id]
    rest = await bus.dispatch(A, "notify.mark_read", {"all_unread": True})
    assert rest.data["notification_ids"] == [deferred.notification_id]
    assert (await bus.query(A, "notify.list", {"unread": True}))["items"] == []


async def test_settings_query_shape(composer: Composer) -> None:
    """查询的形状：六项设置加可用性与今天还剩几次；没配发信时 email_available 为假。"""
    view = await _bus(composer).query(A, "notify.settings", {})
    assert view == {"brief_time": "08:00", "quiet_start": "22:00", "quiet_end": "08:00",
                    "daily_limit": 3, "email_enabled": True, "self_message_enabled": False,
                    "email_available": False, "self_message_available": False,
                    "remaining_today": 3}


async def test_transactional_mail_without_smtp_raises(composer: Composer) -> None:
    """没配发信：事务邮件抛 EmailNotConfiguredError。"""
    mail = cast("TransactionalMail", composer.port(TransactionalMail))
    with pytest.raises(EmailNotConfiguredError):
        await mail.send("a@example.com", "s", "b", purpose="verify_email")



async def test_list_rejects_naive_since(composer: Composer) -> None:
    """``since`` 不带时区：按入参不合法拒收，不在比较时出错。"""
    with pytest.raises(InvalidRequestError, match="since"):
        await _bus(composer).query(A, "notify.list", {"since": "2026-12-01T08:00:00"})


def test_mail_link_defaults_to_server_public_url() -> None:
    """邮件链接没单独配时用 ``server.public_url``，那也没配用本机地址；单独配了用配的。"""
    from server.composition.notify import LOCAL_URL, _server_url

    plain = config()
    assert _server_url(Composer(plain.v1, server=plain)) == LOCAL_URL
    assert _server_url(Composer(plain.v1)) == LOCAL_URL
    public = plain.model_copy(update={"public_url": "https://xp.example"})
    assert _server_url(Composer(public.v1, server=public)) == "https://xp.example"


@pytest.mark.parametrize(("at", "status"), [
    (datetime(2026, 12, 1, 2, tzinfo=UTC), "delivered"),   # 上海 10:00
    (datetime(2026, 12, 1, 15, tzinfo=UTC), "deferred"),   # 上海 23:00，静默时段
])
async def test_notify_composition_uses_clock_port(at: datetime, status: str) -> None:
    """真通知模块用组合根的 ``WallClock``：经 ``overrides`` 给的钟决定静默时段，不看墙上时间。"""
    composer = compose_all(config(), modules=MODULES, overrides={WallClock: lambda: at})
    notifier = cast("Notifier", composer.port(Notifier))
    outcome = await notifier.notify(A, Notification("concern", "interrupt", "撞车了", "正文",
                                                    None, True))
    assert outcome.status == status
