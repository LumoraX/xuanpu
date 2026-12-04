"""第二版假服务（N8 T9，稿第 6 节验收 1、3、25）：17 条路径逐条请求（少一条即失败）、两种模式各验一遍、
本线的十条命令、``/v2/decisions`` 两种形状、种子卡过 schema；http-api.md 第二版各节的路径假服务都有。

全部经 ``httpx.ASGITransport`` 调用，不监听端口。
"""

from __future__ import annotations

import json
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from jsonschema import Draft202012Validator, FormatChecker
from starlette.routing import Match, Route

from tests.web.v1.mock_v2 import DEMO_PASSWORD, create_app
from tests.web.v2.mock_lines import LINE_PATHS, extra_routes

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from starlette.applications import Starlette

ROOT = Path(__file__).resolve().parents[3]
HTTP_API = ROOT / "docs/architecture/http-api.md"
SCHEMA = ROOT / "spec/experience/v1/conversation-message.schema.json"
V1_FIXTURES = ROOT / "tests/web/v1/fixtures"
CSRF = {"X-Requested-By": "xuanpu"}
EMAIL = json.loads((V1_FIXTURES / "me.json").read_text(encoding="utf-8"))["email"]
NEW_KINDS = {"draft", "grant", "inquiry", "consult"}
DECISION_V1 = {"decision_id", "summary", "created_at", "commission_id"}
WAIT_KEYS = {"wait_until", "on_silence", "basis", "draft_ref", "action"}

# 17 条路径各一个具体请求：（方法、路径模板）→（地址、请求体、第二版下期望的状态码、响应里应有的键）
REQUESTS: dict[tuple[str, str], tuple[str, dict[str, Any] | None, int, set[str]]] = {
    ("GET", "/v2/outbound/drafts"): ("/v2/outbound/drafts?state=all&limit=10", None, 200, {"drafts"}),
    ("GET", "/v2/outbound/drafts/{draft_id}"): ("/v2/outbound/drafts/drf_1", None, 200, {"id", "version"}),
    ("PUT", "/v2/outbound/drafts/{draft_id}"): (
        "/v2/outbound/drafts/drf_3", {"expected_version": 1, "body": "x"}, 200, {"ok", "undo"}),
    ("GET", "/v2/grants"): ("/v2/grants?state=all", None, 200, {"grants"}),
    ("GET", "/v2/grants/{grant_id}"): ("/v2/grants/g1", None, 200, {"id", "state"}),
    ("POST", "/v2/grants/{grant_id}/confirm"): ("/v2/grants/g1/confirm", None, 200, {"ok", "data"}),
    ("POST", "/v2/grants/{grant_id}/extend"): (
        "/v2/grants/g4/extend", {"until": "2027-03-01"}, 200, {"ok", "data"}),
    ("DELETE", "/v2/grants/{grant_id}"): ("/v2/grants/g2", None, 200, {"ok", "data"}),
    ("GET", "/v2/grants/{grant_id}/uses"): ("/v2/grants/g2/uses?limit=5", None, 200, {"uses"}),
    ("GET", "/v2/silence/settings"): ("/v2/silence/settings", None, 200, {"enabled", "hours", "updated_at"}),
    ("PUT", "/v2/silence/settings"): ("/v2/silence/settings", {"hours": 12}, 200, {"ok", "data", "undo"}),
    ("GET", "/v2/inquiries"): ("/v2/inquiries?state=open", None, 200, {"inquiries"}),
    ("GET", "/v2/inquiries/{inquiry_id}"): ("/v2/inquiries/inq_1", None, 200, {"id", "findings"}),
    ("GET", "/v2/workshop/consults/{consult_id}"): (
        "/v2/workshop/consults/cns_1", None, 200, {"consult_id", "disagreements"}),
    ("GET", "/v2/memory/related"): ("/v2/memory/related?entity_id=ent_chen&hops=3", None, 200,
                                    {"relations", "semantic"}),
    ("GET", "/v2/memory/contradictions"): ("/v2/memory/contradictions?state=open", None, 200,
                                           {"contradictions"}),
    ("GET", "/v2/memory/semantic"): ("/v2/memory/semantic", None, 200, {"mode", "reason"}),
}


def _app(mode: str | None) -> Starlette:
    """第一版夹具的假服务；mode 给了就经 ``extra_routes`` 挂上第二版假路由。"""
    return create_app(ack_delay=0.01, reply_delay=0.01, messages=50, keepalive=0.1,
                      stream_idle_exit=0.2, extra_routes=extra_routes(mode) if mode else None)


@asynccontextmanager
async def _client(mode: str) -> AsyncIterator[httpx.AsyncClient]:
    """登录好的客户端。"""
    transport = httpx.ASGITransport(app=_app(mode))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver",
                                 headers=CSRF) as http:
        login = await http.post("/v2/auth/login", json={"email": EMAIL, "password": DEMO_PASSWORD})
        assert login.status_code == 200, login.text
        yield http


@pytest.fixture
async def v2() -> AsyncIterator[httpx.AsyncClient]:
    """第二版模式。"""
    async with _client("v2") as http:
        yield http


@pytest.fixture
async def v1() -> AsyncIterator[httpx.AsyncClient]:
    """第一版模式（第二版关着）。"""
    async with _client("v1") as http:
        yield http


async def _call(http: httpx.AsyncClient, method: str, url: str,
                body: dict[str, Any] | None) -> httpx.Response:
    """发一个请求（有体时用 JSON）。"""
    return await http.request(method, url, json=body) if body is not None else await http.request(method, url)


def _all_messages_cards(page: dict[str, Any]) -> list[dict[str, Any]]:
    """一页消息里的全部卡。"""
    return [card for message in page["items"] for card in message["cards"]]


def test_seventeen_paths_are_the_documented_ones() -> None:
    """登记的路径正好 17 条，测试为每条准备了一个请求（少一条即失败）。"""
    templates = {(method, path) for method, path, _ in LINE_PATHS}
    assert len(LINE_PATHS) == 17 == len(templates)
    assert templates == set(REQUESTS)


def _doc_paths() -> set[tuple[str, str]]:
    """http-api.md「长期授权（N2）」「久不回（N3）」「第二版接口（第 3 波）」各节的「方法 路径」（具体化路径参数）。"""
    text = HTTP_API.read_text(encoding="utf-8")
    start = text.index("## 长期授权（N2")
    end = text.find("\n## ", text.index("## 第二版接口（第 3 波）") + 1)
    section = re.sub(r"```.*?```", "", text[start:end if end > 0 else None], flags=re.S)
    found: set[tuple[str, str]] = set()
    for span in re.findall(r"`([^`]+)`", section):
        match = re.match(r"(GET|POST|PUT|PATCH|DELETE) (/v2/[^\s?`]*)", span)
        if match:
            found.add((match.group(1), re.sub(r"\{[^}]*\}", "x1", match.group(2))))
    return found


def test_mock_covers_every_second_version_path_in_http_api() -> None:
    """文档第二版各节里的每条「方法 路径」，第二版假服务都有路由接得住。"""
    app = _app("v2")
    documented = _doc_paths()
    assert ("GET", "/v2/memory/semantic") in documented and len(documented) >= 20
    routes = [r for r in app.routes if isinstance(r, Route)]
    missing = [(m, p) for m, p in sorted(documented)
               if not any(r.matches({"type": "http", "path": p, "method": m})[0] == Match.FULL
                          for r in routes)]
    assert missing == []


@pytest.mark.anyio
@pytest.mark.parametrize(("method", "template"), sorted(REQUESTS))
async def test_each_path_in_second_version(v2: httpx.AsyncClient, method: str, template: str) -> None:
    """第二版模式：每条路径回期望的状态码与键。"""
    url, body, status, keys = REQUESTS[(method, template)]
    response = await _call(v2, method, url, body)
    assert response.status_code == status, response.text
    assert keys <= set(response.json()), response.json()


@pytest.mark.anyio
@pytest.mark.parametrize(("method", "template"), sorted(REQUESTS))
async def test_each_path_is_404_in_first_version(v1: httpx.AsyncClient, method: str,
                                                 template: str) -> None:
    """第一版模式：每条新路径一律 404 ``not_found``（不回 405）。"""
    url, body, _, _ = REQUESTS[(method, template)]
    response = await _call(v1, method, url, body)
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "not_found"


@pytest.mark.anyio
async def test_first_version_mode_has_no_new_keys_cards_or_commands(v1: httpx.AsyncClient) -> None:
    """第一版模式：``/v2/decisions`` 只有四个键，对话里没有新卡，本线命令与 ``silence.watches`` 都 404。"""
    decisions = (await v1.get("/v2/decisions")).json()["decisions"]
    assert decisions and all(set(d) == DECISION_V1 for d in decisions)
    page = (await v1.get("/v2/conversation/messages", params={"limit": 200})).json()
    assert not {c["kind"] for c in _all_messages_cards(page)} & NEW_KINDS
    held = await v1.post("/v2/commands/silence.hold", json={"decision_id": "dec_1", "reason": "r"})
    assert held.status_code == 404
    assert (await v1.get("/v2/queries/silence.watches")).status_code == 404
    forms = (await v1.get("/v2/forms")).json()["forms"]
    assert not any(f["command"].startswith(("grants.", "outbound.")) for f in forms)


@pytest.mark.anyio
async def test_second_version_decisions_seed_cards_and_forms(v2: httpx.AsyncClient) -> None:
    """第二版模式：判定每项带五个新键；种子消息含四种新卡并过 schema；「更多」多出各线表单；概览的 due_at 取 wait_until。"""
    decisions = {d["decision_id"]: d for d in (await v2.get("/v2/decisions")).json()["decisions"]}
    assert all(set(d) == DECISION_V1 | WAIT_KEYS for d in decisions.values())
    assert decisions["dec_1"]["draft_ref"] == "drf_1" and decisions["dec-201"]["wait_until"] is None
    page = (await v2.get("/v2/conversation/messages", params={"limit": 200})).json()
    assert NEW_KINDS <= {c["kind"] for c in _all_messages_cards(page)}
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    for message in page["items"]:
        if message["id"].startswith("m-v2-"):
            assert [e.message for e in validator.iter_errors(message)] == [], message["id"]
    forms = {f["command"] for f in (await v2.get("/v2/forms", params={"locale": "en"})).json()["forms"]}
    assert {"grants.confirm", "silence.hold", "agenda.create_todo"} <= forms
    waiting = {i["ref"]: i for i in (await v2.get("/v2/overview")).json()["waiting"]}
    assert waiting["dec_1"]["due_at"] == "2026-12-08T12:00:00Z"
    watches = (await v2.get("/v2/queries/silence.watches", params={"state": "waiting"})).json()
    assert {w["decision_id"] for w in watches["data"]["watches"]} == {"dec_1", "dec_2"}


@pytest.mark.anyio
async def test_draft_edit_conflict_and_decision_sends(v2: httpx.AsyncClient) -> None:
    """改稿：版本对了加一，再用旧版本 409，多余键 400；在等的拟稿拍板批了变 ``sent``，流里有 ``outbound.Sent``。"""
    edited = (await v2.put("/v2/outbound/drafts/drf_1", json={"expected_version": 3, "body": "改"})).json()
    assert edited["ok"] and edited["data"]["version"] == 4
    stale = await v2.put("/v2/outbound/drafts/drf_1", json={"expected_version": 3, "body": "再改"})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "draft_conflict"
    extra = await v2.put("/v2/outbound/drafts/drf_1", json={"expected_version": 4, "state": "sent"})
    assert extra.status_code == 400
    assert (await v2.post("/v2/decisions/dec_1", json={"approved": True})).status_code == 200
    draft = (await v2.get("/v2/outbound/drafts/drf_1")).json()
    assert (draft["state"], draft["body"], draft["edited_by"]) == ("sent", "改", "owner")
    sent = (await v2.get("/v2/outbound/sent")).json()["sent"]
    assert {s["draft_id"] for s in sent} == {"drf_1", "drf_4"}
    assert "dec_1" not in {d["decision_id"] for d in (await v2.get("/v2/decisions")).json()["decisions"]}


@pytest.mark.anyio
async def test_grant_transitions(v2: httpx.AsyncClient) -> None:
    """授权：确认后 active；已 active 再确认 409；延期超过 365 天 400；收回后 revoked；列表按状态筛。"""
    assert (await v2.post("/v2/grants/g1/confirm")).json()["data"]["state"] == "active"
    again = await v2.post("/v2/grants/g1/confirm")
    assert again.status_code == 409 and again.json()["error"]["code"] == "grant_state_conflict"
    far = await v2.post("/v2/grants/g2/extend", json={"until": "2029-01-01"})
    assert far.status_code == 400 and far.json()["error"]["code"] == "grant_invalid"
    extended = (await v2.post("/v2/grants/g2/extend", json={"until": "2027-06-30"})).json()
    assert extended["data"]["until"] == "2027-06-30T15:59:59Z"
    assert (await v2.delete("/v2/grants/g1")).json()["data"]["state"] == "revoked"
    active = (await v2.get("/v2/grants", params={"state": "active"})).json()["grants"]
    assert [g["id"] for g in active] == ["g2"]
    assert (await v2.get("/v2/grants/nope")).status_code == 404
    assert (await v2.get("/v2/grants", params={"state": "bogus"})).status_code == 400


@pytest.mark.anyio
async def test_silence_settings_validation(v2: httpx.AsyncClient) -> None:
    """久不回：hours 0、169、字符串 400；改了之后 GET 看得到，``pending_with_wait`` 是在等的件数。"""
    for bad in ({"hours": 0}, {"hours": 169}, {"hours": "3"}, {"enabled": "yes"}, {"other": 1}):
        assert (await v2.put("/v2/silence/settings", json=bad)).status_code == 400, bad
    changed = (await v2.put("/v2/silence/settings", json={"enabled": False, "hours": 6})).json()
    assert changed["data"]["pending_with_wait"] == 2
    got = (await v2.get("/v2/silence/settings")).json()
    assert (got["enabled"], got["hours"]) == (False, 6) and got["updated_at"]


@pytest.mark.anyio
async def test_line_commands(v2: httpx.AsyncClient) -> None:
    """本线的十条命令各办一次：结果、状态变化与 404、ok=false 的情形。"""
    async def run(name: str, body: dict[str, Any]) -> httpx.Response:
        return await v2.post(f"/v2/commands/{name}", json=body,
                             headers={"Idempotency-Key": f"k-{name}"})

    sent = (await run("outbound.send_mail", {"draft_id": "drf_3", "draft_version": 1})).json()
    assert sent["ok"] and sent["data"]["state"] == "sent"
    assert not (await run("outbound.send_message", {"draft_id": "drf_3"})).json()["ok"]
    assert not (await run("outbound.send_invite", {"draft_id": "drf_1", "draft_version": 3})).json()["ok"]
    assert (await run("outbound.discard_draft", {"draft_id": "drf_1"})).json()["data"]["state"] == "discarded"
    assert (await run("outbound.discard_draft", {"draft_id": "nope"})).status_code == 404
    assert (await run("outbound.cancel_invite", {"draft_id": "drf_4"})).json()["ok"]
    assert not (await run("outbound.cancel_invite", {"draft_id": "drf_3"})).json()["ok"]
    assert (await run("grants.discard_proposal", {"grant_id": "g1"})).json()["data"]["discarded"]
    assert (await v2.get("/v2/grants/g1")).status_code == 404
    assert (await run("inquiry.cancel", {"inquiry_id": "inq_2"})).json()["data"]["state"] == "cancelled"
    resolved = (await run("memory.resolve_contradiction",
                          {"contradiction_id": "ctr_1", "keep_assertion_id": "a2"})).json()
    assert resolved["ok"] and resolved["undo"]
    assert (await v2.get("/v2/memory/contradictions")).json()["contradictions"] == []
    assert (await v2.post(f"/v2/undo/{resolved['undo']['undo_id']}")).status_code == 200
    assert len((await v2.get("/v2/memory/contradictions")).json()["contradictions"]) == 1
    assert (await run("memory.unlink", {"relation_id": "rel_1"})).json()["ok"]
    assert (await run("memory.unlink", {"relation_id": "rel_1"})).status_code == 404
    held = (await run("silence.hold", {"decision_id": "dec_1", "reason": "wait"})).json()
    assert held["data"]["state"] == "held"
    watches = (await v2.get("/v2/queries/silence.watches", params={"state": "waiting"})).json()
    assert [w["decision_id"] for w in watches["data"]["watches"]] == ["dec_2"]
    assert (await run("silence.hold", {})).status_code == 422
    # 不是本线的命令照第一版命令总线走
    todo = await v2.post("/v2/commands/agenda.create_todo", json={"title": "x"})
    assert todo.status_code == 200 and todo.json()["ok"]


@pytest.mark.anyio
async def test_memory_patch_verifies_the_inquiry_finding(v2: httpx.AsyncClient) -> None:
    """查证结论引用的断言 ``a1`` 能经第一版的 ``PATCH /v2/memory/{id}`` 记成已证实。"""
    done = (await v2.patch("/v2/memory/a1", json={"state": "verified"})).json()
    assert done["ok"] and done["data"]["provenance"] == "verified" and done["undo"]


@pytest.mark.anyio
async def test_queries_and_relations(v2: httpx.AsyncClient) -> None:
    """列表查询的外层键照各线；关系 entity_id 与 q 都给或都不给 400，hops 截得住。"""
    for name, key in (("grants.list", "grants"), ("outbound.drafts", "drafts"),
                      ("inquiry.list", "inquiries"), ("memory.contradictions", "contradictions")):
        assert key in (await v2.get(f"/v2/queries/{name}")).json()["data"], name
    assert (await v2.get("/v2/queries/memory.related")).status_code == 400
    assert (await v2.get("/v2/memory/related")).status_code == 400
    assert (await v2.get("/v2/memory/related", params={"q": "a", "entity_id": "b"})).status_code == 400
    one = (await v2.get("/v2/memory/related", params={"q": "陈", "hops": 1})).json()["relations"]
    assert one and all(r["hops"] == 1 for r in one)
    assert (await v2.get("/v2/inquiries", params={"limit": 51})).status_code == 400
