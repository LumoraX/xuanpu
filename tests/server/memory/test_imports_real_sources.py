"""通讯录导入接 L5 的真来源：Google、飞书的 ``ContactSource`` 实现（对方由假 HTTP 服务代替）。

与 ``test_imports.py`` 用 ``FakeContacts`` 的用例对照：真来源返回的联系人照样只建人物实体（名字与
``external_refs``），电话、邮箱哪里都找不到；B 主人看不到 A 导入的人。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from plugins.connections.feishu.reads import FeishuContacts
from plugins.connections.google.reads import GoogleContacts
from tests.plugins.connections import test_feishu_sources as feishu_tests
from tests.plugins.connections import test_google_sources as google_tests

from .test_imports import A, B, World

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.connectors.sources import ContactSource


def _google() -> tuple[ContactSource, Callable[[str, str], Any]]:
    """真 GoogleContacts 接假 Google；交回来源与「往 A 的通讯录放一个人」。"""
    env = google_tests._Env()
    source = GoogleContacts(*env.args(), clock=google_tests._clock)
    owner = google_tests.ACCOUNTS["own_a"][1]
    return source, lambda name, email: env.fake.put_person(owner, name, email)["resourceName"]


def _feishu() -> tuple[ContactSource, Callable[[str, str], Any]]:
    """真 FeishuContacts 接假飞书；交回来源与「往 A 的通讯录放一个人」。"""
    env = feishu_tests._Env()
    source = FeishuContacts(*env.args(), clock=feishu_tests._clock)
    owner = feishu_tests.ACCOUNTS["own_a"][1]
    return source, lambda name, email: env.fake.put_person(owner, name, email)["open_id"]


@pytest.mark.parametrize("make", [_google, _feishu], ids=["google", "feishu"])
async def test_real_contact_source_import(make: Callable[[], Any]) -> None:
    """验收 10（真来源）：只建名字与 external_refs，邮箱不进记忆；B 看不到。"""
    source, put = make()
    w = World()
    w.directory.connect("own_a", "contact", source, primary=True)
    zs = put("张三", "zs@corp.example")
    put("李四", "ls@corp.example")
    result = await w.imports.contacts_from_source(A, batch_id="imp_1", undo_id="und_1")
    assert (result.entities, result.skipped) == (2, 0)
    people = await w.mem.entities_svc.find(A, kind="person")
    assert {p.name for p in people} == {"张三", "李四"}
    one = next(p for p in people if p.name == "张三")
    assert one.external_refs == (f"{source.source_id}:{zs}",)
    assert one.label.trust == "external"
    dump = await w.dump()
    assert "zs@corp.example" not in dump and "ls@corp.example" not in dump
    assert await w.mem.entities_svc.find(B, kind="person") == []
    again = await w.imports.contacts_from_source(A, batch_id="imp_2")
    assert again.entities == 0
