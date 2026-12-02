"""原始资料发件箱、按日游标与正本回查的双后端契约。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from server.contexts.agenda.workspace.source_materials import SourceMaterials, day_window
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError

from .test_contract import env  # noqa: F401 — 内存与 PostgreSQL 共同夹具


def test_day_window_observes_timezone_and_dst() -> None:
    """两个本地午夜分别换算，春季一天可少一小时。"""
    utc = datetime(2026, 3, 8, 7, 59, tzinfo=UTC).timestamp()
    day, window = day_window("America/Los_Angeles", None, None, 8, utc)
    assert day.isoformat() == "2026-03-07"
    assert window.end - window.start == 24 * 3600
    day, window = day_window("America/Los_Angeles", "2026-03-08", None, 8, utc)
    assert day.isoformat() == "2026-03-08"
    assert window.end - window.start == 23 * 3600
    for invalid in ("NaN:message:1", "1773000000:unknown", "xxx:message:1"):
        with pytest.raises(InvalidRequestError):
            day_window("America/Los_Angeles", "2026-03-08", invalid, 8, utc)


async def test_materials_paginate_and_preserve_origin(env):  # noqa: F811 — pytest 夹具注入
    """同一时刻的不同输入可翻页，消息关联固定到对应的原件版本。"""
    service, who, _, _ = env
    materials = SourceMaterials(service, lambda: 1000.0)
    await service.update_settings(who, {"timezone": "America/Los_Angeles"}, 1)
    doc = await service.upload(who, "会议资料", b"document", "text/plain", "source-document")
    attachment = await service.upload(who, "原始数据", b"attachment", "text/plain", "source-attachment", source="attachment")
    audio = await service.upload(who, "录音", b"bytes", "audio/wav", "source-audio")
    link = await service.create(who, "file", {"name": "原平台", "source_url": "https://example.org/meeting"}, "source-external")
    changed = await service.replace_content(who, attachment["id"], b"updated", "text/plain", 1, "attachment-v2")
    message = await service.append_message(
        who, "user", "会议原话", "source-chat", [attachment["id"], link["id"]],
        attachment_versions={attachment["id"]: 1},
    )
    repeated = await service.append_message(
        who, "user", "会议原话", "source-chat", [attachment["id"], link["id"]],
        attachment_versions={attachment["id"]: 1},
    )
    assert repeated == message
    with pytest.raises(ConflictError):
        await service.append_message(
            who, "user", "会议原话", "source-chat", [attachment["id"], link["id"]],
            attachment_versions={attachment["id"]: 2},
        )
    await service.append_message(who, "assistant", "生成文字", "source-assistant")
    # 模拟受来源保护的既有共享消息，资料流按号打开也不能绕过。
    async with service.transaction(who) as state:
        protected_id = state.next_message_id
        state.messages.append({
            "id": protected_id, "created_at": 1000.0, "request_id": "source-protected", "role": "user",
            "source_context_id": "old-shared-context", "text": "共享原文", "attachments": [],
        })
        state.next_message_id += 1
    cursor, items = None, []
    for _page in range(3):
        page = await materials.page(who, day=None, before=cursor, limit=2)
        assert page["day"] == "1969-12-31"
        assert page["timezone"] == "America/Los_Angeles"
        cursor = page["next_before"]
        items.extend(page["items"])
    assert cursor is None
    assert len({item["id"] for item in items}) == 6
    assert {item["id"]: item["kind"] for item in items} == {
        f"file:{doc['id']}:1": "file",
        f"file:{attachment['id']}:1": "attachment",
        f"file:{attachment['id']}:2": "attachment",
        f"file:{audio['id']}:1": "attachment",
        f"file:{link['id']}:0": "external",
        f"message:{message['id']}": "message",
    }
    saved = await materials.message(who, message["id"])
    assert saved["text"] == "会议原话"
    assert saved["attachments"] == [
        {"file_id": attachment["id"], "revision": 1, "title": "原始数据"},
        {"file_id": link["id"], "revision": None, "title": "原平台"},
    ]
    assert (await service.download(who, saved["attachments"][0]["file_id"], 1))[0] == b"attachment"

    other = replace(who, user_id="usr_b", role="tenant_admin")
    assert (await materials.page(other, day=None, before=None, limit=100))["items"] == []
    with pytest.raises(NotFoundError):
        await materials.message(other, message["id"])
    with pytest.raises(NotFoundError):
        await materials.message(who, protected_id)
    trashed = await service.trash(who, attachment["id"], changed["version"])
    assert (await materials.message(who, message["id"]))["attachments"] == saved["attachments"][1:]
    assert not any(
        item.get("file_id") == attachment["id"]
        for item in (await materials.page(who, day=None, before=None, limit=100))["items"]
    )
    await service.restore(who, attachment["id"], trashed["version"])
    assert (await materials.message(who, message["id"]))["attachments"] == saved["attachments"]
    await service.clear_messages(who)
    assert not any(
        item["kind"] == "message" for item in (await materials.page(who, day=None, before=None, limit=100))["items"]
    )
    with pytest.raises(NotFoundError):
        await materials.message(who, message["id"])
