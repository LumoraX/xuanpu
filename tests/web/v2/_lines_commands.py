"""第二版假路由的命令（N8 T9）：本线页面发的那十条命令改内存状态，别的命令交回第一版的命令总线。

行为照 ``tests/web/v2/v2_mock.cjs``（JS 假路由）：发、丢、撤回邀请，作废授权提议，取消查证，矛盾裁决，断开关系，
到点也别自己办。办成回 ``CommandResult``；对象不存在 404，状态不对 ``ok=false`` 带一句理由（同真服务）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from starlette.responses import JSONResponse

from tests.web.v1 import _mock_bus
from tests.web.v1._mock_state import MockError, command_result, json_object, mock_of
from tests.web.v2._lines_state import emit, lines_of

if TYPE_CHECKING:
    from collections.abc import Callable

    from starlette.requests import Request
    from starlette.responses import Response

    from tests.web.v1._mock_state import MockState
    from tests.web.v2._lines_state import Lines


@dataclass
class Call:
    """一次命令调用：假服务状态、第二版状态、请求与请求体。"""

    state: MockState
    lines: Lines
    request: Request
    body: dict[str, Any]

    def need(self, *keys: str) -> None:
        """必填键缺了 422（同命令总线的表单校验）。"""
        missing = [key for key in keys if self.body.get(key) in (None, "")]
        if missing:
            raise MockError(422, "invalid_input", f"{missing} required")


def _draft(call: Call) -> dict[str, Any]:
    """按 ``draft_id`` 找拟稿；没有 404。"""
    call.need("draft_id")
    draft = call.lines.drafts.get(str(call.body["draft_id"]))
    if draft is None:
        raise MockError(404, "draft_not_found", "draft not found")
    return draft


def send(call: Call) -> dict[str, Any]:
    """主人发一份 ``draft`` 态的拟稿；带了 ``draft_version`` 就须是当前版本。"""
    draft = _draft(call)
    version = call.body.get("draft_version")
    if draft["state"] != "draft" or (version is not None and version != draft["version"]):
        return command_result(False, {}, reason="this draft cannot be sent now")
    draft["state"] = "sent"
    emit(call.state, call.request, "outbound.Sent", {"draft_id": draft["id"]})
    return command_result(True, {"draft_id": draft["id"], "state": "sent"})


def discard(call: Call) -> dict[str, Any]:
    """丢掉一份还没发的拟稿。"""
    draft = _draft(call)
    if draft["state"] not in ("draft", "pending"):
        return command_result(False, {}, reason="only an unsent draft can be discarded")
    draft["state"] = "discarded"
    emit(call.state, call.request, "outbound.DraftDiscarded", {"draft_id": draft["id"]})
    return command_result(True, {"draft_id": draft["id"], "state": "discarded"})


def cancel_invite(call: Call) -> dict[str, Any]:
    """撤回已发出的邀请：与 N1 一致，拟稿仍是 ``sent``（视图里没有「已撤回」标记）。"""
    draft = _draft(call)
    if draft["state"] != "sent" or draft["channel"] != "invite":
        return command_result(False, {}, reason="only a sent invite can be withdrawn")
    emit(call.state, call.request, "outbound.InviteCancelled", {"draft_id": draft["id"]})
    return command_result(True, {"draft_id": draft["id"], "state": "sent"})


def discard_proposal(call: Call) -> dict[str, Any]:
    """作废一条授权提议：与 N2 一致，删掉那条、不发事件；只许 ``proposed``。"""
    call.need("grant_id")
    grant = call.lines.grants.get(str(call.body["grant_id"]))
    if grant is None:
        raise MockError(404, "grant_not_found", "grant not found")
    if grant["state"] != "proposed":
        raise MockError(409, "grant_state_conflict", "only a proposal can be discarded")
    del call.lines.grants[grant["id"]]
    return command_result(True, {"grant_id": grant["id"], "discarded": True})


def cancel_inquiry(call: Call) -> dict[str, Any]:
    """取消一件查证。"""
    call.need("inquiry_id")
    inquiry = call.lines.inquiries.get(str(call.body["inquiry_id"]))
    if inquiry is None:
        raise MockError(404, "inquiry_not_found", "inquiry not found")
    if inquiry["state"] not in ("open", "running"):
        return command_result(False, {}, reason="this inquiry is already closed")
    inquiry["state"] = "cancelled"
    emit(call.state, call.request, "steward.InquiryShelved", {"inquiry_id": inquiry["id"]})
    return command_result(True, {"inquiry_id": inquiry["id"], "state": "cancelled"})


def resolve_contradiction(call: Call) -> dict[str, Any]:
    """矛盾裁决：留一条（``keep_assertion_id``）或「都对」（``null``）；带撤回句柄，撤回后重开。"""
    call.need("contradiction_id")
    found = next((c for c in call.lines.contradictions if c["id"] == call.body["contradiction_id"]),
                 None)
    if found is None:
        raise MockError(404, "not_found", "contradiction not found")
    keep = call.body.get("keep_assertion_id")
    if keep is not None and keep not in found["assertion_ids"]:
        raise MockError(422, "invalid_input", "keep_assertion_id is not part of this contradiction")
    old = {"state": found["state"], "kept_assertion_id": found["kept_assertion_id"]}
    found.update({"state": "resolved", "kept_assertion_id": keep})
    undo = call.state.new_undo(f"contradiction {found['id']}", lambda: found.update(old))
    return command_result(True, {"contradiction_id": found["id"], "kept_assertion_id": keep},
                          undo=undo)


def unlink(call: Call) -> dict[str, Any]:
    """断开一条一跳关系（N5 不给撤回句柄）。"""
    call.need("relation_id")
    rows = call.lines.relations["relations"]
    kept = [r for r in rows if r["relation_id"] != call.body["relation_id"]]
    if len(kept) == len(rows):
        raise MockError(404, "not_found", "relation not found")
    call.lines.relations["relations"] = kept
    return command_result(True, {"relation_id": call.body["relation_id"]})


def hold(call: Call) -> dict[str, Any]:
    """到点也别自己办：在等的那件改成一直等主人定。"""
    call.need("decision_id")
    watch = next((w for w in call.lines.watches if w["decision_id"] == call.body["decision_id"]),
                 None)
    if watch is None:
        raise MockError(404, "not_found", "no waiting decision")
    watch.update({"state": "held", "held_reason": call.body.get("reason")})
    return command_result(True, {"decision_id": watch["decision_id"], "state": "held"})


COMMANDS: dict[str, Callable[[Call], dict[str, Any]]] = {
    "outbound.send_mail": send, "outbound.send_message": send, "outbound.send_invite": send,
    "outbound.discard_draft": discard, "outbound.cancel_invite": cancel_invite,
    "grants.discard_proposal": discard_proposal, "inquiry.cancel": cancel_inquiry,
    "memory.resolve_contradiction": resolve_contradiction, "memory.unlink": unlink,
    "silence.hold": hold,
}
"""本线页面会发的命令（稿第 3 节）。"""


async def run_command(request: Request) -> Response:
    """``POST /v2/commands/{name}``：本线的命令在这里办，其余交第一版命令总线（含表单校验）。"""
    name = request.path_params["name"]
    handler = COMMANDS.get(name)
    if handler is None:
        return await _mock_bus.run_command(request)
    lines = lines_of(request)
    body = await json_object(request)
    lines.commands.append({"name": name, "body": body,
                           "idempotency_key": request.headers.get("Idempotency-Key")})
    result = handler(Call(mock_of(request), lines, request, body))
    if result["ok"]:
        mock_of(request).record(name, name, result["undo"]["undo_id"] if result["undo"] else None)
    return JSONResponse(result)
