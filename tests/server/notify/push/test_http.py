"""推送的组合与 HTTP（N6 设计稿第 4、5.2 节；验收 9–14、16）。"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest

from server.api import create_app
from server.api.v2.push import SW_HEADERS
from server.composition import compose_all
from server.kernel.clock import WallClock
from server.kernel.commands import CommandBus
from server.kernel.config import ServerConfig
from server.kernel.errors import PermissionDeniedError
from server.kernel.gate.ports import Origin
from server.kernel.notify.ports import Notification, Notifier
from server.kernel.notify.push.service import PushHandle
from server.kernel.scope import OWNER_LABEL, Actor
from server.kernel.secrets import SecretVault
from server.kernel.storage.ports import Storage
from tests.fakes.scope import scope_for
from tests.server.notify.push.browsers import Browser
from tests.server.test_v1_wiring import KEY
from web import static_dir

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.composition import Composer

MODULES = ["server.composition.notify", "server.composition.push",
           "tests.server.notify.push.composition_fakes"]
A = {"X-Test-Owner": "own_a"}
B = {"X-Test-Owner": "own_b"}
FCM = "https://fcm.googleapis.com/fcm/send/"
NOON = datetime(2026, 12, 8, 4, tzinfo=UTC)
"""上海 12:00，不在静默时段。"""
V1_SETTINGS_KEYS = {"brief_time", "quiet_start", "quiet_end", "daily_limit", "email_enabled",
                    "self_message_enabled", "email_available", "self_message_available",
                    "remaining_today"}


def push_config(*, v2: bool = True, push: dict[str, Any] | None = None,
                public_url: str | None = None) -> ServerConfig:
    """第一版开着；第二版按参数；推送段缺省给联系地址。"""
    segment = {"vapid_subject": "mailto:ops@example.com"} if push is None else push
    data: dict[str, Any] = {
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY}, "primary_master_key": "k1",
        "v1": {"enabled": True, "test_auth": True}, "v2": {"enabled": v2, "push": segment}}
    if public_url is not None:
        data["public_url"] = public_url
    return ServerConfig.model_validate(data)


async def public_resolver(host: str, port: int) -> list[str]:
    """假解析：一律公网地址。"""
    return ["142.250.1.1"]


def _compose(cfg: ServerConfig) -> Composer:
    """组合本线两个真模块与假实现，钟钉在上海中午。"""
    return compose_all(cfg, modules=MODULES, overrides={WallClock: lambda: NOON})


@pytest.fixture
async def client(world: Any) -> AsyncIterator[httpx.AsyncClient]:
    """推送生效的应用；就绪回调跑过（钥匙已生成）；解析器换成假的。"""
    composer = _compose(push_config())
    async with composer.run():
        cast("PushHandle", composer.port(PushHandle)).get().subscriptions._resolve = (
            public_resolver)
        app = create_app(world.platform, composer=composer)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://xuanpu") as http:
            http.composer = composer  # type: ignore[attr-defined]
            yield http


def _composer(http: httpx.AsyncClient) -> Composer:
    """客户端背后的组合根。"""
    return cast("Composer", http.composer)  # type: ignore[attr-defined]


async def test_key_and_vault(client: httpx.AsyncClient) -> None:
    """验收 10：保管库空 → 就绪后有一把、``GET /v2/push/key`` 交回对应公钥。"""
    vault = cast("SecretVault", _composer(client).port(SecretVault))
    assert await vault.names("operator") == ["push-vapid-private"]
    got = await client.get("/v2/push/key", headers=A)
    assert got.status_code == 200, got.text
    assert got.json() == {"public_key": _composer(client).port(PushHandle).get().public_key,
                          "enabled": True}


async def test_subscribe_list_delete(client: httpx.AsyncClient) -> None:
    """验收 9、13、14：201 再 200 同一号；列出不含 endpoint；B 看不到删不了；主人删 204。"""
    browser = Browser(FCM + "http")
    first = await client.post("/v2/push/subscriptions", headers=A, json=browser.body())
    again = await client.post("/v2/push/subscriptions", headers=A, json=browser.body())
    assert (first.status_code, again.status_code) == (201, 200)
    sid = first.json()["id"]
    assert again.json() == {"id": sid}
    listed = (await client.get("/v2/push/subscriptions", headers=A)).json()
    assert [s["id"] for s in listed["subscriptions"]] == [sid]
    assert set(listed["subscriptions"][0]) == {"id", "endpoint_host", "ua_hint", "created_at",
                                               "last_ok_at"}
    assert (await client.get("/v2/push/subscriptions", headers=B)).json() == {
        "subscriptions": []}
    assert (await client.delete(f"/v2/push/subscriptions/{sid}", headers=B)).status_code == 404
    assert (await client.delete(f"/v2/push/subscriptions/{sid}", headers=A)).status_code == 204
    assert (await client.get("/v2/push/subscriptions", headers=A)).json() == {
        "subscriptions": []}


@pytest.mark.parametrize("endpoint", ["http://fcm.googleapis.com/x",
                                      "https://fcm.googleapis.com:8443/x",
                                      "https://push.example.com/x"])
async def test_subscribe_invalid_400(client: httpx.AsyncClient, endpoint: str) -> None:
    """验收 9：不合格 400 ``push_endpoint_invalid``；格式不对同样。"""
    got = await client.post("/v2/push/subscriptions", headers=A, json=Browser(endpoint).body())
    assert got.status_code == 400 and got.json()["error"]["code"] == "push_endpoint_invalid"
    bad = await client.post("/v2/push/subscriptions", headers=A, json={"endpoint": FCM})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "push_endpoint_invalid"


async def test_sw_js_bytes_and_headers(client: httpx.AsyncClient) -> None:
    """验收 11：内容与 ``web/static/v1/sw.js`` 字节相同，三个头逐字；不用登录；没有 fetch 处理器。"""
    got = await client.get("/v2/push/sw.js")
    source = (static_dir() / "v1" / "sw.js").read_bytes()
    assert got.status_code == 200 and got.content == source
    for name, value in SW_HEADERS.items():
        assert got.headers[name] == value
    assert b'addEventListener("fetch"' not in source


async def test_receipts(client: httpx.AsyncClient) -> None:
    """验收 12：回执 204、重复仍 204；别的主人 404；未登录 401。"""
    browser = Browser(FCM + "rcpt")
    sid = (await client.post("/v2/push/subscriptions", headers=A,
                             json=browser.body())).json()["id"]
    storage = cast("Storage", _composer(client).port(Storage))
    scope = scope_for("own_a")
    async with storage.unit_of_work(scope) as uow:
        await uow.documents.put(scope, "notify.delivery", "ntf_x:web_push", {
            "delivery_id": "ntf_x:web_push", "channel": "web_push", "state": "done",
            "targets": {sid: {"state": "ok", "accepted_at": None, "received_at": None}}},
            label=OWNER_LABEL,
            expected_version=None)
    body = {"d": "ntf_x:web_push", "s": sid}
    assert (await client.post("/v2/push/receipts", headers=A, json=body)).status_code == 204
    assert (await client.post("/v2/push/receipts", headers=A, json=body)).status_code == 204
    assert (await client.post("/v2/push/receipts", headers=B, json=body)).status_code == 404
    assert (await client.post("/v2/push/receipts", json=body)).status_code == 401


async def test_settings_view_and_update(client: httpx.AsyncClient) -> None:
    """验收 13：设置多三个键；``push_enabled=false`` 能改、能撤回。"""
    view = (await client.get("/v2/notifications/settings", headers=A)).json()
    assert set(view) == V1_SETTINGS_KEYS | {"push_enabled", "push_available", "push_devices"}
    assert view["push_enabled"] is True and view["push_available"] is True
    assert view["push_devices"] == 0
    put = await client.put("/v2/notifications/settings", headers=A, json={"push_enabled": False})
    assert put.status_code == 200, put.text
    assert put.json()["push_enabled"] is False
    assert (await client.get("/v2/push/key", headers=A)).json()["enabled"] is False
    undo = put.json()["undo"]
    assert undo["undo_id"]


async def test_butler_cannot_remove(client: httpx.AsyncClient) -> None:
    """验收 13：管家作用域调删订阅 → ``PermissionDeniedError``。"""
    bus = cast("CommandBus", _composer(client).port(CommandBus))
    butler = scope_for("own_a", Actor("butler", "butler"))
    with pytest.raises(PermissionDeniedError):
        await bus.dispatch(butler, "notify.remove_push_subscription",
                           {"subscription_id": "psub_x"}, labels=(OWNER_LABEL,),
                           origin=Origin.BUTLER_DRAFTED)


async def test_owner_removal_event(client: httpx.AsyncClient) -> None:
    """主人删：``PushUnsubscribed(reason="owner")``。"""
    browser = Browser(FCM + "owner")
    sid = (await client.post("/v2/push/subscriptions", headers=A,
                             json=browser.body())).json()["id"]
    await client.delete(f"/v2/push/subscriptions/{sid}", headers=A)
    storage = cast("Storage", _composer(client).port(Storage))
    events = [e.payload for e in await storage.read(scope_for("own_a"),
                                                     types={"notify.PushUnsubscribed"})]
    assert events == [{"subscription_id": sid, "reason": "owner"}]


async def test_restart_same_key(world: Any) -> None:
    """验收 10：同一个保管库，重启（再组合一次）后公钥相同。"""
    first = _compose(push_config())
    async with first.run():
        vault = cast("SecretVault", first.port(SecretVault))
        key = first.port(PushHandle).get().public_key
    second = compose_all(push_config(), modules=MODULES,
                         overrides={WallClock: lambda: NOON, SecretVault: vault})
    async with second.run():
        assert second.port(PushHandle).get().public_key == key


async def test_mismatched_config_fails_startup() -> None:
    """验收 10：配置里公私钥不配对 → 启动报错。"""
    from cryptography.hazmat.primitives.asymmetric import ec

    from server.kernel.notify.push.vapid import VapidConfigError, private_to_text, public_of
    key, other = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))
    composer = _compose(push_config(push={
        "vapid_subject": "mailto:a@b.c", "vapid_private_key": private_to_text(key),
        "vapid_public_key": public_of(other)}))
    with pytest.raises(VapidConfigError):
        async with composer.run():
            pass


async def test_no_subject_http_public_url_warns_and_404(
        world: Any, caplog: pytest.LogCaptureFixture) -> None:
    """验收 10：没有 ``vapid_subject``、``public_url`` 是 http → WARNING 1 条、``/v2/push/key`` 404、
    设置形状同第一版。"""
    with caplog.at_level(logging.WARNING):
        composer = _compose(push_config(push={}, public_url="http://192.168.1.5:8000"))
    assert [r.message for r in caplog.records if "推送缺联系地址" in r.message] == [
        "推送缺联系地址（v2.push.vapid_subject），先不开"]
    assert PushHandle not in composer.ports()
    https = _compose(push_config(push={}, public_url="https://xp.example.com"))
    assert PushHandle in https.ports()
    app = create_app(world.platform, composer=composer)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://xuanpu") as http:
        assert (await http.get("/v2/push/key", headers=A)).status_code == 404
        view = (await http.get("/v2/notifications/settings", headers=A)).json()
        assert set(view) == V1_SETTINGS_KEYS


@pytest.mark.parametrize(("v2", "segment"), [(False, True), (True, False)])
async def test_switch_off_zero_effect(world: Any, v2: bool, segment: bool) -> None:
    """验收 16：第二版关、或推送段关：``/v2/push/*`` 404；设置键同第一版；不收 ``push_enabled``；
    通知文档没有 ``web_push`` 键；在线时 0 份投递记录。"""
    push = {"enabled": segment, "vapid_subject": "mailto:a@b.c"}
    composer = _compose(push_config(v2=v2, push=push))
    assert PushHandle not in composer.ports()
    assert "notify.remove_push_subscription" not in composer.commands()
    app = create_app(world.platform, composer=composer)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://xuanpu") as http:
        for path in ("/v2/push/key", "/v2/push/subscriptions", "/v2/push/sw.js"):
            assert (await http.get(path, headers=A)).status_code == 404
        assert (await http.post("/v2/push/receipts", headers=A, json={})).status_code == 404
        view = (await http.get("/v2/notifications/settings", headers=A)).json()
        assert set(view) == V1_SETTINGS_KEYS
        put = await http.put("/v2/notifications/settings", headers=A,
                             json={"push_enabled": False})
        assert put.status_code == 422
    notifier = cast("Notifier", composer.port(Notifier))
    real = notifier.real  # type: ignore[attr-defined]
    real._presence.connect("own_a", NOON)
    outcome = await notifier.notify(scope_for("own_a"), Notification(
        kind="decision", urgency="interrupt", title="t", body="b", ref="dec_1",
        proactive=False))
    storage = cast("Storage", composer.port(Storage))
    doc = await storage.documents.get(scope_for("own_a"), "notify.notification",
                                      outcome.notification_id)
    assert doc is not None and "web_push" not in doc.body
    assert (await storage.documents.query(scope_for("own_a"), "notify.delivery")).items == []


def test_all_lane_modules_with_push_compose() -> None:
    """全部真组合模块加补齐模块、第二版与推送开着（有联系地址）：收尾成功，删订阅的命令有表单。"""
    from server.composition import lane_modules
    from tests.server.test_v2_wiring import FILLER
    composer = compose_all(push_config(), modules=[*lane_modules(), FILLER])
    bus = cast("CommandBus", composer.port(CommandBus))
    forms = {f.command: f for f in bus.forms("zh")}
    assert forms["notify.remove_push_subscription"].list_query == "notify.push_subscriptions"
    assert "push_enabled" in {f.name for f in forms["notify.update_settings"].fields}
