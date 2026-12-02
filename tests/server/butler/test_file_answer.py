"""文件选区问答使用固定来源、可恢复的回执和独立的模型轮次。"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any

from .conftest import employee, enable

if TYPE_CHECKING:
    import pytest

PREFIX = "📌会议纪要\n"
QUOTE = "报价按签字清单🧪确认"
ORIGINAL = PREFIX + QUOTE + "\n补充材料在旧版正文。"


def _span() -> dict[str, int]:
    """返回浏览器会发送的 UTF-16 选区。"""
    return {
        "start": len(PREFIX.encode("utf-16-le")) // 2,
        "end": len((PREFIX + QUOTE).encode("utf-16-le")) // 2,
    }


async def _create_file(butler: dict[str, Any], request_id: str) -> dict[str, Any]:
    """创建本人可编辑的源文件。"""
    return await butler["world"].platform.workspace.upload(
        butler["alice"], "报价", ORIGINAL.encode(), "text/plain", request_id,
    )


async def _completed(butler: dict[str, Any], endpoint: str) -> dict[str, Any]:
    """从文件问答列表观察到被持久化的终态。"""
    async with asyncio.timeout(5):
        while True:
            response = await butler["http"].get(endpoint)
            assert response.status_code == 200, response.text
            [found] = response.json()["items"]
            if found["state"] != "pending":
                return found
            await asyncio.sleep(0.01)


async def test_file_answer_survives_edits_and_rejects_other_tools(
    butler: dict[str, Any], step: Any,
) -> None:
    """保存的选区和全文读取固定到原版本，拒绝写工具，主对话保持独立。"""
    world, alice, http = butler["world"], butler["alice"], butler["http"]
    file = await _create_file(butler, "file-answer-upload")
    file_id = file["id"]
    endpoint = f"/v1/workspace/files/{file_id}/answers"
    body = {
        "request_id": "ask-quote", "question": "以什么内容为验收依据？",
        "source_revision": 1, "source_anchor": _span(),
    }
    gate = asyncio.Event()
    world.models.script(
        step(calls=[
            ("wrong-version", "read_personal", {"kind": "file_content", "item_id": file_id, "revision": 2}),
            ("no-write", "act_personal", {"action": "create_todo", "title": "不能创建"}),
        ], wait=gate),
        step(calls=[("read", "read_personal", {"kind": "file_content", "item_id": file_id})]),
        step(text="验收以签字清单为准。"),
    )
    try:
        response = await http.post(endpoint, json=body)
        assert response.status_code == 200, response.text
        pending = response.json()
        assert pending["state"] == "pending"
        assert pending["source_anchor"]["quote"] == QUOTE
        assert (await http.post(endpoint, json=body)).json() == pending
        assert (await http.post(endpoint, json={**body, "question": "更换问题"})).status_code == 409
        assert (await http.post(
            endpoint, json={**body, "source_anchor": {**_span(), "start": _span()["start"] + 1}},
        )).status_code == 409
        workspace = world.platform.workspace
        await workspace.replace_content(
            alice, file_id, "只出现在新版本中的内容".encode(), "text/plain", file["version"], "file-answer-edited",
        )
    finally:
        gate.set()
    done = await _completed(butler, endpoint)
    assert done == {**pending, "state": "done", "answer": "验收以签字清单为准。"}
    requests = [str(request) for request in world.models.requests]
    assert QUOTE in requests[0] and body["question"] in requests[0]
    assert "文内问答只能读取选区所在的文件版本" in requests[1]
    assert "文内问答只读取这份文件并给出回答" in requests[1]
    assert "补充材料在旧版正文" in requests[2]
    assert all("只出现在新版本中的内容" not in request for request in requests)
    assert not await workspace.messages(alice)
    assert not await workspace.list(alice, kind="todo")
    assert (await workspace.download(alice, file_id))[0] == "只出现在新版本中的内容".encode()
    assert (await http.post(endpoint, json=body)).json() == done


async def test_file_answer_scopes_owner_and_persists_disabled_failure(butler: dict[str, Any]) -> None:
    """另一员工无法查看或发起问答，停用管家时文件保留失败回执。"""
    world, alice, http = butler["world"], butler["alice"], butler["http"]
    file = await _create_file(butler, "file-answer-disabled")
    endpoint = f"/v1/workspace/files/{file['id']}/answers"
    body = {
        "request_id": "ask-disabled", "question": "能回答吗？",
        "source_revision": 1, "source_anchor": _span(),
    }
    butler["as"]["who"] = await employee(world, "usr_bob")
    assert (await http.post(endpoint, json=body)).status_code == 404
    assert (await http.get(endpoint)).status_code == 404
    butler["as"]["who"] = alice
    enable(world, butler=False)
    assert (await http.post(endpoint, json=body)).json()["state"] == "pending"
    failed = await _completed(butler, endpoint)
    assert failed["state"] == "failed"
    assert "当前管家不可用" in failed["error"]
    assert failed["answer"] is None
    assert not world.models.requests
    assert not await world.platform.workspace.messages(alice)


async def test_file_answer_recovers_question_committed_before_task_started(
    butler: dict[str, Any], step: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模拟提交成功后进程退出，原问题可由租约恢复器捡回。"""
    world, alice = butler["world"], butler["alice"]
    file = await _create_file(butler, "file-answer-resume")
    file_id = file["id"]
    workspace = world.platform.workspace
    route_input = {
        "text": "恢复后回答什么？", "timezone": "Asia/Shanghai", "input_files": [], "file_answer_id": file_id,
    }
    pending = await workspace.file_answers.create(
        alice, file_id, "resume-question", route_input["text"], 1, **_span(), route_input=route_input,
    )
    assert pending["state"] == "pending"
    later = time.time() + 120
    monkeypatch.setattr(workspace, "_now", lambda: later)
    world.models.script(step(text="恢复后也能回答。"))
    assert await world.platform.butler.resume_stale("acme") == 1
    done = await _completed(butler, f"/v1/workspace/files/{file_id}/answers")
    assert done["state"] == "done" and done["answer"] == "恢复后也能回答。"
    assert not await workspace.messages(alice)


async def test_file_answer_reports_status_after_recovery_is_exhausted(
    butler: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """重复中断的问答以可查失败回执结束，不永久留在待处理状态。"""
    world, alice = butler["world"], butler["alice"]
    file = await _create_file(butler, "file-answer-exhausted")
    file_id = file["id"]
    workspace = world.platform.workspace
    route_input = {
        "text": "重复中断", "timezone": "Asia/Shanghai", "input_files": [], "file_answer_id": file_id,
    }
    request_id = "exhausted-question"
    await workspace.file_answers.create(
        alice, file_id, request_id, route_input["text"], 1, **_span(), route_input=route_input,
    )
    route_id = f"butler-file-answer:{request_id}"
    claim = await workspace.claim_route(alice, route_id, route_input)
    await workspace.annotate_route(alice, route_id, claim["token"], {"resumes": 1})
    later = time.time() + 120
    monkeypatch.setattr(workspace, "_now", lambda: later)
    assert await world.platform.butler.resume_stale("acme") == 0
    failed = await workspace.file_answers.get(alice, file_id, request_id)
    assert failed["state"] == "failed" and "回答中断" in failed["error"]
    assert not await workspace.messages(alice)
    assert not world.models.requests
