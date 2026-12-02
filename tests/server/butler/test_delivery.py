"""记录整理作业的注册、授权、再处理和独立产物。"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

import taifeng

from server.contexts.agenda.api import DeliveryRequest

from .conftest import employee, enable

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import pytest

PATH = "/v1/workspace/butler-deliveries"
SOURCE = "采购纪要\n按首批报价 128 元核验。"


async def _inputs(butler: dict[str, Any], request_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """创建固定来源和有效的整理请求。"""
    workspace = butler["world"].platform.workspace
    file = await workspace.upload(butler["alice"], "采购纪要", SOURCE.encode(), "text/plain", request_id + "-upload")
    body = {"request_id": request_id, "instructions": "列出明确事实和待核实事项",
            "sources": [{"file_id": file["id"], "revision": 1}]}
    return file, body


async def _finished(butler: dict[str, Any], request_id: str) -> dict[str, Any]:
    """从 HTTP 按标识等待作业的持久终态。"""
    async with asyncio.timeout(8):
        while True:
            reply = await butler["http"].get(PATH + "/" + request_id)
            assert reply.status_code == 200, reply.text
            item = reply.json()
            if item["state"] not in ("pending", "running"):
                return item
            await asyncio.sleep(0.01)


async def test_deliver_fixed_version_into_editable_output(butler: dict[str, Any], step: Any) -> None:
    """真实模型轮拒绝写工具，生成的产物与交付回执原子完成。"""
    world, alice, http = butler["world"], butler["alice"], butler["http"]
    workspace = world.platform.workspace
    file, body = await _inputs(butler, "fixed")
    gate = asyncio.Event()
    world.models.script(step(calls=[("no-write", "act_personal", {"action": "create_todo", "title": "不允许写入"})],
                             wait=gate), step(text="首批价格为 128 元；交货条件待核实。"))
    try:
        submitted = await http.post(PATH, json=body)
        assert submitted.status_code == 200, submitted.text
        assert submitted.json()["sources"][0]["revision"] == 1
        await workspace.replace_content(
            alice, file["id"], "新版本改为 156 元".encode(), "text/plain", file["version"], "new-revision",
        )
        assert (await http.post(PATH, json=body)).status_code == 200
        assert (await http.post(PATH, json={**body, "instructions": "别的要求"})).status_code == 409
    finally:
        gate.set()
    finished = await _finished(butler, body["request_id"])
    assert finished["state"] == "done", finished
    assert "128 元" in str(world.models.requests[0])
    assert all("156 元" not in str(request) for request in world.models.requests)
    assert "后台整理只使用已授权的来源" in str(world.models.requests[-1])
    assert not await workspace.list(alice, kind="todo")
    artifact = finished["file"]
    assert artifact["data"]["butler_delivery_id"] == body["request_id"]
    [message] = await workspace.messages(alice)
    assert message["attachments"] == [artifact["id"]]
    assert (await workspace.download(alice, artifact["id"]))[0].decode().startswith("首批价格")
    changed = await workspace.replace_content(
        alice, artifact["id"], b"edited report", "text/plain", artifact["version"], "owner-edited",
    )
    assert (await http.post(PATH, json=body)).json()["file"] == changed
    assert (await http.post(f"/v1/workspace/items/{artifact['id']}/move", json={
        "version": changed["version"], "parent_id": file["id"],
    })).status_code == 409
    assert (await http.get(PATH, params={"file_id": file["id"], "revision": 1})).json()["items"] == [
        {**finished, "file": changed},
    ]
    assert (await http.get(PATH, params={"file_id": file["id"], "revision": 2})).json()["items"] == []


async def test_delivery_cancel_retry_and_owner_scope(butler: dict[str, Any], step: Any) -> None:
    """取消令牌立即失效，重试使用稳定标识，其他员工无法读取来源或产物。"""
    http, world = butler["http"], butler["world"]
    file, body = await _inputs(butler, "cancel")
    gate = asyncio.Event()
    world.models.script(step(text="迟到的结果", wait=gate), step(text="重试完成"))
    try:
        assert (await http.post(PATH, json=body)).status_code == 200
        async with asyncio.timeout(5):
            while not world.models.requests:
                await asyncio.sleep(0.01)
        butler["as"]["who"] = await employee(world, "usr_delivery_bob")
        assert (await http.get(PATH + "/cancel")).status_code == 404
        assert (await http.post(PATH + "/cancel/cancel")).status_code == 404
        assert (await http.post(PATH, json=body)).status_code == 404
        assert (await http.get(PATH)).json()["items"] == []
        butler["as"]["who"] = butler["alice"]
        assert (await http.post(PATH + "/cancel/cancel")).json()["state"] == "cancelled"
    finally:
        gate.set()
    cancelled = await _finished(butler, "cancel")
    assert cancelled["file"] is None
    started = (await http.post(PATH + "/cancel/retry")).json()
    assert started["retry_of"] == "cancel"
    assert (await http.post(PATH + "/cancel/retry")).json()["id"] == started["id"]
    job = await _finished(butler, started["id"])
    assert job["state"] == "done"
    assert job["file"]["id"] != file["id"]
    assert len(await world.platform.workspace.messages(butler["alice"])) == 1


async def test_delivery_recovers_and_marks_missing_connection(
    butler: dict[str, Any], step: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """进程在登记后退出时能按原标识恢复，模型无搜索能力时复用内部资料。"""
    world, alice = butler["world"], butler["alice"]
    _, body = await _inputs(butler, "resume")
    request = DeliveryRequest.model_validate({**body, "research_query": "公开行业统计"})
    workspace = world.platform.workspace
    payload = {"text": request.instructions, "timezone": "Asia/Shanghai", "input_files": [],
               "delivery_request": request.model_dump(exclude={"request_id"}, exclude_none=True)}
    await workspace.butler_deliveries.create(alice, request, payload)
    later = time.time() + 120
    monkeypatch.setattr(workspace, "_now", lambda: later)
    world.models.script(step(text="内部资料可用，公开查证待处理。"))
    assert await world.platform.butler.resume_stale("acme") == 1
    finished = await _finished(butler, request.request_id)
    assert finished["state"] == "done", finished
    assert finished["research_status"] == "unavailable"
    assert not finished["external_evidence"]


async def test_delivery_external_pass_uses_public_query_only(
    butler: dict[str, Any], step: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """公开查证与私人材料物理隔开，外部出处只来自受控事件并标记待核实。"""
    file, body = await _inputs(butler, "research")
    await butler["world"].platform.workspace.update(
        butler["alice"], file["id"], {"document_date": "2004-02-29"}, file["version"],
    )
    model = butler["world"].models
    original = model.session
    monkeypatch.setattr(model, "capabilities", taifeng.ModelCapabilities(
        input_modalities=frozenset({"text"}), provider="test", protocol="responses", supports_web_search=True,
    ), raising=False)

    class ProviderEvents:
        """测试替身在搜索打开时发出规范的原生搜索事件。"""

        def __init__(self, inner: Any) -> None:
            """沿用延迟、采样与用量的其他测试桩逻辑。"""
            self.inner = inner

        async def stream(self, request: taifeng.ApiRequest) -> AsyncIterator[taifeng.ResponseEvent]:
            """仿真上游模型的网页出处，不由生成文字猜测出处。"""
            parts: list[str] = []
            async for event in self.inner.stream(request):
                if event.kind == "text_delta":
                    parts.append(str(event.data["text"]))
                if event.kind == "completed":
                    yield taifeng.ResponseEvent(kind="normalized_output", data={
                        "items": [{"type": "message", "output_index": 0, "text": "".join(parts)}],
                    })
                yield event
                if request.web_search is not None and event.kind == "created":
                    yield taifeng.ResponseEvent(kind="web_search_call", data={
                        "status": "completed", "call_id": "search-test", "action": {
                            "query": "公开行业统计", "sources": [
                                {"url": "https://example.test/survey", "title": "公开统计"},
                                {"url": "javascript:alert(1)", "title": "无效出处"},
                            ],
                        },
                    })

    @asynccontextmanager
    async def session_factory(*, cancel: taifeng.CancellationToken, model: str | None = None) -> AsyncIterator[ProviderEvents]:
        """向现有真实引擎提供带原生搜索事件的模型会话。"""
        async with original(cancel=cancel, model=model) as wrapped:
            yield ProviderEvents(wrapped)

    monkeypatch.setattr(model, "session", session_factory)
    model.script(step(text="公开统计只能作为线索。"), step(text="整理结果，外部证据待核实。"))
    assert (await butler["http"].post(PATH, json={**body, "research_query": "公开行业统计"})).status_code == 200
    result = await _finished(butler, body["request_id"])
    public, private = model.requests
    assert public.web_search is not None and private.web_search is None
    public_payload = json.dumps(public.model_dump(), ensure_ascii=False)
    private_payload = json.dumps(private.model_dump(), ensure_ascii=False)
    assert "公开行业统计" in public_payload and "128 元" not in public_payload and "采购纪要" not in public_payload
    assert "128 元" in private_payload and "公开统计只能作为线索" in private_payload
    assert "2004-02-29" in private_payload and "file_created_at" in private_payload
    assert "2004-02-29" not in public_payload and "file_created_at" not in public_payload
    assert result["research_status"] == "unverified"
    assert result["external_evidence"] == [
        {"url": "https://example.test/survey", "title": "公开统计", "trust": "external", "status": "unverified"},
    ]


async def test_disabled_butler_retains_failed_job(butler: dict[str, Any]) -> None:
    """模型关闭时仍能手动编辑文件，并收到明确的后台失败状态。"""
    enable(butler["world"], butler=False)
    _, body = await _inputs(butler, "disabled")
    assert (await butler["http"].post(PATH, json=body)).status_code == 200
    failed = await _finished(butler, body["request_id"])
    assert failed["state"] == "failed" and "当前管家不可用" in failed["error"]
