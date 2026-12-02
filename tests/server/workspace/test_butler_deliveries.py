"""整理请求、原件提交和来源回查在两个工作台后端一致。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from server.contexts.agenda.api import DeliveryRequest, delivery_receipt, delivery_route_input
from server.kernel.errors import ConflictError, NotFoundError

from .test_contract import env  # noqa: F401 —— 复用工作台双后端夹具


async def test_publish_original_sources_and_active_report(env: tuple[Any, ...]) -> None:  # noqa: F811
    """发布正本、任务结果和主对话消息都是本人同一事务的结果。"""
    workspace, who, _, _ = env
    deliveries = workspace.butler_deliveries
    item = await workspace.upload(who, "采购原文", b"old content", "text/plain", "source-upload")
    request = DeliveryRequest.model_validate({
        "request_id": "pins", "instructions": "整理", "sources": [
            {"file_id": item["id"], "revision": 1, "source_anchor": {"start": 0, "end": 3}},
        ],
    })
    inputs = delivery_route_input(request)
    accepted = await deliveries.create(who, request, inputs)
    assert accepted["sources"][0]["source_anchor"]["quote"] == "old"
    holder = await workspace.claim_route(who, "butler-delivery:pins", inputs)
    receipt = delivery_receipt("pins", "test-trace", state="done", content="第一版整理。")
    completed = await deliveries.publish(who, "pins", holder["token"], receipt)
    assert await deliveries.publish(who, "pins", holder["token"], receipt) == completed
    [saved] = await deliveries.list(who, source={"file_id": item["id"], "revision": 1}, limit=100, before=None)
    assert saved["state"] == "done"
    assert saved["file"]["data"]["butler_delivery_id"] == "pins"
    report = saved["file"]
    assert (await workspace.download(who, report["id"]))[0] == "第一版整理。".encode()
    assert (await workspace.messages(who))[0]["attachments"] == [report["id"]]
    later = await workspace.trash(who, item["id"], item["version"])
    assert later["trashed_at"] is not None
    [redacted] = (await deliveries.get(who, "pins"))["sources"]
    assert not redacted["available"] and "source_anchor" not in redacted

    other = replace(who, user_id="usr_b")
    assert await deliveries.list(other, source=None, limit=100, before=None) == []
    with pytest.raises(NotFoundError):
        await deliveries.get(other, "pins")
    with pytest.raises(ConflictError):
        await workspace.move_file(who, report["id"], report["version"], parent_id=None)


async def test_automatic_deliveries_transactionally_follow_new_revisions(env: tuple[Any, ...]) -> None:  # noqa: F811
    """一版只排队一次，关闭策略后再写不产生新的任务。"""
    workspace, who, _, _ = env
    deliveries = workspace.butler_deliveries
    item = await workspace.upload(who, "每周记录", b"v1", "text/plain", "auto-input")
    file_id = item["id"]
    enabled = await deliveries.set_automatic(who, file_id, version=item["version"], enabled=True)
    assert enabled["data"]["current_revision"] == 1
    changed = await workspace.replace_content(who, file_id, b"v2", "text/plain", enabled["version"], "auto-save")
    assert await workspace.replace_content(
        who, file_id, b"v2", "text/plain", enabled["version"], "auto-save",
    ) == changed
    [queued] = await deliveries.list(who, source={"file_id": file_id}, limit=100, before=None)
    assert queued["sources"][0]["revision"] == 2
    assert queued["state"] == "pending"
    before = queued["created_at"], queued["id"]
    assert await deliveries.list(who, source={"file_id": file_id}, limit=20, before=before) == []

    disabled = await deliveries.set_automatic(who, file_id, version=changed["version"], enabled=False)
    await workspace.replace_content(who, file_id, b"v3", "text/plain", disabled["version"], "auto-saving-disabled")
    assert await deliveries.list(who, source={"file_id": file_id}, limit=100, before=None) == [queued]
