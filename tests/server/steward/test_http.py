"""``/v2/conversation``、``/v2/soul``、``/v2/butler/profile`` 的接口测试（验收 1、3、4、15，开关与上限）。

组合根接的是真的 ``server.composition.steward`` 加假实现（见 ``composed.py``），工作者在跑。
"""

from __future__ import annotations

import json
import time
from contextlib import asynccontextmanager
from itertools import count
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio
import httpx
import jsonschema

from server.api import create_app
from server.contexts.steward.adapters.documents import StewardDocuments
from server.contexts.steward.domain.messages import Message
from server.kernel.scope import OWNER_LABEL
from tests.fakes.models import CONFIGURED
from tests.fakes.scope import scope_for
from tests.server.steward.composed import OWNER_A, OWNER_B, composed, serving
from tests.server.steward.harness import model_reply
from tests.server.steward.turn_rig import answer, understand

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.kernel.models.ports import ModelRequest, ModelResponse, UsagePurpose
    from server.kernel.scope import Scope
    from tests.server.steward.harness import World

SCHEMA = json.loads((Path(__file__).resolve().parents[3]
                     / "spec/experience/v1/conversation-message.schema.json").read_text("utf-8"))
_ids = count(1)


class SlowModel:
    """每次调用都要 60 秒的模型（验收 1）。"""

    async def complete(self, scope: Scope, request: ModelRequest, *, purpose: UsagePurpose,
                       commission_id: str | None = None) -> ModelResponse:
        """一直不回。"""
        await anyio.sleep(60)
        raise AssertionError("不该等到这里")

    async def provider(self, scope: Scope) -> Any:
        """配好了。"""
        return CONFIGURED


@asynccontextmanager
async def running(world: Any) -> AsyncIterator[tuple[httpx.AsyncClient, World]]:
    """组合好的管家线跑起来，交回客户端与假实现（在用例自己的任务里进出，任务组不跨任务）。"""
    composer, w = composed()
    async with serving(world.platform, composer) as http:
        yield http, w


def _parts(request_id: str, text: str, files: int = 0, *,
           field: str = "files[]") -> list[tuple[str, Any]]:
    """multipart 的部件：``request_id``、``text`` 与若干文本文件（字段名缺省照 W0b 写 ``files[]``）。"""
    parts: list[tuple[str, Any]] = [("request_id", (None, request_id.encode())),
                                    ("text", (None, text.encode()))]
    parts += [(field, (f"f{i}.txt", b"x", "text/plain")) for i in range(files)]
    return parts


async def _write(w: World, owner: str, text: str) -> Message:
    """直接往某位主人的对话里写一条话（会进全文索引）。"""
    docs = StewardDocuments(lambda: w.storage, clock=lambda: w.clock.now)
    m = Message(id=f"msg_t{next(_ids)}", role="owner", text=text, at=w.clock.now,
                attachments=(), commission_ids=(), cards=(), label=OWNER_LABEL, n=0)
    return await docs.append_message(scope_for(owner), m)


async def test_post_message_shape(world: Any) -> None:
    """multipart 说一句：响应带主人的话与回复，都合消息的 schema，``state`` 是 done 或 working。"""
    async with running(world) as (http, w):
        w.model.script = [model_reply(understand()), answer("好的。")]
        got = await http.post("/v2/conversation/messages", headers=OWNER_A,
                              files=_parts("r1", "早上好"))
        assert got.status_code == 200, got.text
        body = got.json()
        assert set(body) == {"owner_message", "reply", "state"}
        assert body["state"] in {"done", "working"}
        for m in (body["owner_message"], body["reply"]):
            jsonschema.validate(m, SCHEMA)
        assert body["owner_message"]["text"] == "早上好"
        if body["state"] == "done":
            assert body["reply"]["text"].startswith("好的。")


async def test_post_message_slow_model_acks(world: Any) -> None:
    """验收 1：模型要 60 秒时，5 秒内交回 ``working`` 与一条回执；同一 request_id 重发还是它。"""
    composer, _ = composed(model=SlowModel(), ack_window_seconds=3.0)
    async with serving(world.platform, composer) as http:
        started = time.monotonic()
        got = await http.post("/v2/conversation/messages", headers=OWNER_A,
                              files=_parts("slow", "帮我整理一下合同"))
        assert time.monotonic() - started < 5.0
        assert got.status_code == 200, got.text
        body = got.json()
        assert body["state"] == "working" and body["reply"]["role"] == "butler"
        again = (await http.post("/v2/conversation/messages", headers=OWNER_A,
                                 files=_parts("slow", "帮我整理一下合同"))).json()
        assert again["reply"]["id"] == body["reply"]["id"]
        assert again["owner_message"]["id"] == body["owner_message"]["id"]


async def test_history_pages(world: Any) -> None:
    """验收 3：200 条按 ``before`` 翻完，不重不漏、正序；超过页上限 400，不认识的 before 404。"""
    async with running(world) as (http, w):
        written = [(await _write(w, "own_a", f"第 {i} 句")).id for i in range(200)]
        seen: list[str] = []
        before: str | None = None
        while True:
            params: dict[str, Any] = {"limit": 50}
            if before is not None:
                params["before"] = before
            page = (await http.get("/v2/conversation/messages", headers=OWNER_A,
                                   params=params)).json()
            seen = [m["id"] for m in page["items"]] + seen
            before = page["next_before"]
            if before is None:
                break
        assert seen == written
        default = (await http.get("/v2/conversation/messages", headers=OWNER_A)).json()
        assert len(default["items"]) == 50
        too_many = await http.get("/v2/conversation/messages", headers=OWNER_A,
                                  params={"limit": 201})
        assert too_many.status_code == 400
        unknown = await http.get("/v2/conversation/messages", headers=OWNER_A,
                                 params={"before": "msg_nope"})
        assert unknown.status_code == 404
        other = (await http.get("/v2/conversation/messages", headers=OWNER_B)).json()
        assert other == {"items": [], "next_before": None}


async def test_search_isolated(world: Any) -> None:
    """验收 4：A 说过「预算口径要改」，A 搜得到，B 搜不到；空查询与超长查询 400。"""
    async with running(world) as (http, w):
        await _write(w, "own_a", "预算口径要改")
        hit = (await http.get("/v2/conversation/search", headers=OWNER_A,
                              params={"q": "预算口径"})).json()
        assert [m["text"] for m in hit["items"]] == ["预算口径要改"]
        miss = (await http.get("/v2/conversation/search", headers=OWNER_B,
                               params={"q": "预算口径"})).json()
        assert miss == {"items": []}
        for bad in ("", "字" * 201):
            got = await http.get("/v2/conversation/search", headers=OWNER_A, params={"q": bad})
            assert got.status_code == 400


async def test_no_new_session_route(world: Any) -> None:
    """验收 3 后半：``/v2/conversation`` 下只有三条路由，``/v2`` 下没有带 session、new 的路径。"""
    composer, _ = composed()
    app = create_app(world.platform, composer=composer)
    # 挂上的路由按 OpenAPI 描述数（新版 FastAPI 的 include_router 不再把路由摊平进 app.routes）
    paths: dict[str, dict[str, Any]] = app.openapi()["paths"]
    pairs = {(method.upper(), path) for path, ops in paths.items()
             if path.startswith("/v2/conversation") for method in ops}
    assert pairs == {("POST", "/v2/conversation/messages"),
                     ("GET", "/v2/conversation/messages"),
                     ("GET", "/v2/conversation/search")}
    v2 = [p for p in paths if p.startswith("/v2")]
    assert "/v2/soul" in v2 and "/v2/butler/profile" in v2
    assert not [p for p in v2 if "session" in p or "/new" in p]


async def test_put_soul_owner_ok(world: Any) -> None:
    """验收 15 第一句：主人 PUT 魂成功、带撤回；GET 读回；B 的魂还是默认。"""
    async with running(world) as (http, w):
        before = (await http.get("/v2/soul", headers=OWNER_A)).json()
        assert before["version"] == 0 and before["is_default"] is True and before["text"]
        put = await http.put("/v2/soul", headers=OWNER_A, json={"text": "说话简短。"})
        assert put.status_code == 200, put.text
        assert put.json()["version"] == 1 and put.json()["undo"]["undo_id"]
        after = (await http.get("/v2/soul", headers=OWNER_A)).json()
        assert after == {"text": "说话简短。", "version": 1, "is_default": False}
        assert (await http.get("/v2/soul", headers=OWNER_B)).json()["is_default"] is True
        for bad in ({}, {"text": ""}, {"text": "x", "extra": 1}):
            assert (await http.put("/v2/soul", headers=OWNER_A, json=bad)).status_code == 400


async def test_profile_put_and_get(world: Any) -> None:
    """改名字与对外名义：各走一条命令，GET 读回；什么都不给或多给字段 400。"""
    async with running(world) as (http, w):
        initial = (await http.get("/v2/butler/profile", headers=OWNER_A)).json()
        assert set(initial) == {"name", "outward_mode", "outward_asked", "onboarding"}
        assert initial["name"] is None
        put = await http.put("/v2/butler/profile", headers=OWNER_A,
                             json={"name": "阿福", "outward_mode": "always_as_butler"})
        assert put.status_code == 200, put.text
        assert len(put.json()["undo"]) == 2
        got = (await http.get("/v2/butler/profile", headers=OWNER_A)).json()
        assert (got["name"], got["outward_mode"]) == ("阿福", "always_as_butler")
        assert set(put.json()) - {"undo"} == set(got)
        assert (await http.get("/v2/butler/profile", headers=OWNER_B)).json()["name"] is None
        for bad in ({}, {"nick": "x"}, {"outward_mode": "loud"}):
            assert (await http.put("/v2/butler/profile", headers=OWNER_A,
                                   json=bad)).status_code == 400


async def test_v2_off_404(world: Any) -> None:
    """开关关着：七条接口全部 404。"""
    transport = httpx.ASGITransport(app=create_app(world.platform))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        for method, path in (("POST", "/v2/conversation/messages"),
                             ("GET", "/v2/conversation/messages"),
                             ("GET", "/v2/conversation/search?q=x"), ("GET", "/v2/soul"),
                             ("PUT", "/v2/soul"), ("GET", "/v2/butler/profile"),
                             ("PUT", "/v2/butler/profile")):
            got = await http.request(method, path, headers=OWNER_A)
            assert got.status_code == 404, (method, path)


async def test_files_field_names_accepted(world: Any) -> None:
    """文件字段照 W0b 叫 ``files[]``（L12 这么发），也认 ``files``；附件都收下。"""
    async with running(world) as (http, w):
        for i, field in enumerate(("files[]", "files")):
            w.model.script = [model_reply(understand()), answer("收到。")]
            got = await http.post("/v2/conversation/messages", headers=OWNER_A,
                                  files=_parts(f"rf{i}", "收一下", files=2, field=field))
            assert got.status_code == 200, got.text
            assert len(got.json()["owner_message"]["attachments"]) == 2, field


async def test_too_many_files_400(world: Any) -> None:
    """一次 9 个文件 400；不是 multipart、缺 request_id 也是 400；什么都没存下。"""
    async with running(world) as (http, w):
        got = await http.post("/v2/conversation/messages", headers=OWNER_A,
                              files=_parts("r9", "九个文件", files=9))
        assert got.status_code == 400, got.text
        as_json = await http.post("/v2/conversation/messages", headers=OWNER_A,
                                  json={"request_id": "r", "text": "x"})
        assert as_json.status_code == 400
        no_id = await http.post("/v2/conversation/messages", headers=OWNER_A,
                                files=[("text", (None, b"x"))])
        assert no_id.status_code == 400
        page = (await http.get("/v2/conversation/messages", headers=OWNER_A)).json()
        assert page["items"] == []
