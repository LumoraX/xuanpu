"""文件待办补全使用明确来源，写入仅限补全说明。"""

from __future__ import annotations

import asyncio
from typing import Any

from .conftest import employee, enable


async def _file_todo(butler: dict[str, Any]) -> dict[str, Any]:
    """创建带本人、事项和起止时间的待办，再编辑文件到不同版本。"""
    world, alice, http = butler["world"], butler["alice"], butler["http"]
    workspace = world.platform.workspace
    person = await world.platform.people.create_person(alice, {"name": "王澄"}, "enrich-person")
    matter = await workspace.create(alice, "matter", {"title": "季度报价"}, "enrich-matter")
    file = await workspace.upload(
        alice, "报价会议", "先核对旧报价表，验收以已签清单为准。".encode(), "text/plain", "enrich-file",
    )
    response = await http.post(f"/v1/workspace/files/{file['id']}/todos", json={
        "request_id": "enrich-todo", "title": "核对报价", "description": "保留原说明",
        "start_at": 1_801_000_000, "due_at": 1_801_003_600,
        "matter_id": matter["id"], "person_ids": [person["id"]], "source_revision": 1,
    })
    assert response.status_code == 200, response.text
    await workspace.replace_content(alice, file["id"], "只出现在第二版".encode(), "text/plain", file["version"], "enrich-v2")
    return response.json()


async def test_todo_enrichment_uses_exact_source_and_preserves_user_fields(
    butler: dict[str, Any], step: Any,
) -> None:
    """工具拒绝越界和未读即改，补全可撤回且保留员工后续改动。"""
    world, alice, http = butler["world"], butler["alice"], butler["http"]
    todo = await _file_todo(butler)
    todo_id = todo["id"]
    file_id = todo["data"]["source_file_id"]
    args = {"action": "enrich_todo", "item_id": todo_id, "description": "以已签清单为验收依据。"}
    world.models.script(
        step(calls=[("wrong-version", "read_personal", {"kind": "file_content", "item_id": file_id, "revision": 2}),
                    ("unread", "act_personal", args)]),
        step(calls=[("read", "read_personal", {"kind": "file_content", "item_id": file_id})]),
        step(calls=[("wrong-action", "act_personal", {"action": "complete_todo", "item_id": todo_id}),
                    ("enrich", "act_personal", {**args, "title": "不可改写", "status": "done"})]),
        step(text="已补全待办背景。"),
    )
    body = {"request_id": "enrich-message", "text": "补全文件待办", "todo_enrichment_id": todo_id}
    response = await http.post("/v1/assistant/messages", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "done"
    assert response.json()["job_kind"] == "todo_enrichment"
    (action,) = response.json()["executed_actions"]
    assert action["action"] == "enrich_todo"
    assert "请先读取待办的来源文件版本" in str(world.models.requests[1])
    assert "待办补全只能读取该待办的来源文件版本" in str(world.models.requests[1])
    assert "先核对旧报价表" in str(world.models.requests[2])
    assert "只出现在第二版" not in str(world.models.requests[2])
    assert "本轮只能补全选中的待办" in str(world.models.requests[3])
    workspace = world.platform.workspace
    saved = await workspace.get(alice, todo_id)
    assert saved["data"] == {**todo["data"], "butler_context": args["description"]}
    replay = await http.post("/v1/assistant/messages", json=body)
    assert replay.json() == response.json()
    await workspace.update(alice, todo_id, {"description": "员工后来补写"}, saved["version"])
    undone = await http.post(f"/v1/assistant/actions/enrich-message/{action['action_id']}/undo")
    assert undone.status_code == 200, undone.text
    assert (await workspace.get(alice, todo_id))["data"] == {**todo["data"], "description": "员工后来补写"}
    status = await http.get("/v1/assistant/actions/enrich-message")
    assert status.json()["undone"] == [action["action_id"]]
    assert await workspace.messages(alice) == []


async def test_todo_enrichment_rejects_other_owner_and_disabled_butler(butler: dict[str, Any]) -> None:
    """权限或配置失败不让管家读取待办，也不修改已保存的任务。"""
    world, alice, http = butler["world"], butler["alice"], butler["http"]
    todo = await _file_todo(butler)
    body = {"request_id": "enrich-rejected", "text": "补全文件待办", "todo_enrichment_id": todo["id"]}
    butler["as"]["who"] = await employee(world, "usr_bob")
    assert (await http.post("/v1/assistant/messages", json=body)).status_code == 404
    butler["as"]["who"] = alice
    enable(world, butler=False)
    assert (await http.post("/v1/assistant/messages", json=body)).status_code == 503
    assert world.models.requests == []
    assert (await world.platform.workspace.get(alice, todo["id"])) == todo


async def test_background_enrichment_stays_outside_chat_queue(butler: dict[str, Any], step: Any) -> None:
    """后台补全和使用相同请求标识的聊天各自运行，聊天合并只读真正的话。"""
    world, alice, http = butler["world"], butler["alice"], butler["http"]
    enable(world, reply_window_seconds=1.0, serialize_user_turns=True)
    todo = await _file_todo(butler)
    gate = asyncio.Event()
    world.models.script_for("补全这条已保存的待办", step(text="文件没有更多关联细节。", wait=gate))
    world.models.script_for("请给我一句问候", step(text="你好。"))
    job = {"request_id": "shared-request", "text": "文件后台待办补全", "todo_enrichment_id": todo["id"]}
    try:
        pending = await http.post("/v1/assistant/messages", json=job)
        assert pending.json()["state"] == "running"
        chat = {"request_id": job["request_id"], "text": "请给我一句问候", "mode": "interrupt_merge"}
        direct = await http.post("/v1/assistant/messages", json=chat)
        assert direct.json()["state"] == "done" and direct.json()["message"] == "你好。"
        assert "文件后台待办补全" not in str(world.models.requests[-1])
    finally:
        gate.set()
    completed = await http.post("/v1/assistant/messages", json=job)
    assert completed.json()["job_kind"] == "todo_enrichment"
    assert completed.json()["trace_id"] == pending.json()["trace_id"]
    assert [m["text"] for m in await world.platform.workspace.messages(alice)] == [chat["text"], "你好。"]
