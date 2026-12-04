"""对外发送的端到端（N1 稿第 6.2 节；总设计稿第 7 节 J1 第（1）（2）条与第（4）条本线的部分）。

整机见 ``e2e_world``：生产的组合根，只换模型（脚本）、外部平台（假发送器与假通讯录）与时钟。

1. 主人「跟老张说一声我晚十分钟到」，管家只用主人原话发：不弹确认、以主人名义发出、留痕 ``owner_said``；
2. 管家自己拟的「老张，我这边晚十分钟，九点十分到。」：拟稿卡与等我卡，一样都不发；主人经 HTTP
   ``PUT /v2/outbound/drafts/{id}`` 改一个字、``POST /v2/decisions/{id}`` 批准，发出的是改过的；
3. 久不回：管家拟的、打算到点照发的一条停在门前；以管家执行者调 ``Gate.settle(act=True)`` 后发出 1 条，
   署名逐字是「（陈明的管家代发，陈明还没有确认）」。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.outbound.adapters.directory import LedgerOutboundDirectory
from server.contexts.steward.application.acting import StewardOwnerWords
from server.contexts.steward.domain.messages import DecisionCard, DraftCard
from server.kernel.connectors.outbound import OutboundDirectory
from server.kernel.gate.ports import Gate, OwnerWords
from tests.server.outbound.e2e_world import HEADERS, OWNER_NAME, e2e_world

if TYPE_CHECKING:
    from tests.server.outbound.e2e_world import E2EWorld

SAID = "跟老张说一声我晚十分钟到"
OWN_WORDS = "老张，我这边晚十分钟，九点十分到。"


def _send(body: str, *, if_no_reply: str = "skip") -> tuple[str, dict[str, Any]]:
    """管家的 ``outbound_send`` 调用：发消息给老张。"""
    return ("outbound_send", {"channel": "message", "to": ["老张"], "body": body,
                              "if_no_reply": if_no_reply})


async def _decisions(w: E2EWorld, action: str) -> list[dict[str, Any]]:
    """某条命令的判定留痕（``governance.GateDecided``）。"""
    return [p for p in await w.events("governance.GateDecided") if p["action"] == action]


async def test_owner_said_sends_without_confirmation() -> None:
    """（1）正文全是主人原话：R10 放行、不弹确认、发出 1 条且不加署名，留痕与事件都记 ``owner_said``。"""
    async with e2e_world() as w:
        # 真实现：第二版闸门、管家上下文的「主人说的」核对、对外目录
        assert isinstance(w.composer.port(Gate), GovernedGate)
        assert isinstance(w.composer.port(OwnerWords), StewardOwnerWords)
        assert isinstance(w.composer.port(OutboundDirectory), LedgerOutboundDirectory)
        out = await w.say(SAID, _send("老张，我晚十分钟到。"), reply="跟老张说了。")
        [sent] = w.channels.message.sent
        assert (sent.text, sent.signature) == ("老张，我晚十分钟到。", "")
        assert sent.to.address.startswith("ou_")
        [decided] = await _decisions(w, "outbound.send_message")
        assert (decided["verdict"], decided["rule"], decided["basis"]) == (
            "allow", "R10", "owner_said")
        assert await w.events("governance.DecisionRequested") == []
        [made] = await w.events("outbound.Sent")
        assert (made["basis"], made["signed_as"]) == ("owner_said", "owner")
        assert not [c for c in out.reply.cards if isinstance(c, DecisionCard | DraftCard)]


async def test_butler_words_wait_then_owner_edits_and_approves(world: Any) -> None:
    """（2）管家补了自己的话：R12 出拟稿卡与等我卡、发出 0 条；主人改一个字再批准，发出的是第 2 版。"""
    async with e2e_world(world.platform) as w:
        assert w.http is not None
        out = await w.say(SAID, _send(OWN_WORDS), reply="给老张拟了一条，你看一眼。")
        assert w.channels.message.sent == []
        [draft_card] = [c for c in out.reply.cards if isinstance(c, DraftCard)]
        [decision_card] = [c for c in out.reply.cards if isinstance(c, DecisionCard)]
        assert (draft_card.sign_as, draft_card.to) == ("owner", ("老张",))
        [requested] = await w.events("governance.DecisionRequested")
        assert requested["draft_ref"] == draft_card.draft_id
        assert requested["decision_id"] == decision_card.decision_id
        [decided] = await _decisions(w, "outbound.send_message")
        assert (decided["verdict"], decided["rule"]) == ("confirm", "R12")

        edited = OWN_WORDS.replace("九点十分", "九点一刻")
        put = await w.http.put(f"/v2/outbound/drafts/{draft_card.draft_id}", headers=HEADERS,
                               json={"expected_version": 1, "body": edited})
        assert put.status_code == 200 and put.json()["data"]["version"] == 2, put.text
        assert w.channels.message.sent == []
        approve = await w.http.post(f"/v2/decisions/{decision_card.decision_id}",
                                    headers=HEADERS, json={"approved": True})
        assert approve.status_code == 200, approve.text
        await w.settle()
        [sent] = w.channels.message.sent
        assert (sent.text, sent.signature) == (edited, "")
        view = await w.http.get(f"/v2/outbound/drafts/{draft_card.draft_id}", headers=HEADERS)
        assert (view.json()["state"], view.json()["version"]) == ("sent", 2)
        [made] = await w.events("outbound.Sent")
        assert made["signed_as"] == "owner"


async def test_silence_settle_sends_with_unconfirmed_signature() -> None:
    """（3）久不回：管家拟的、到点照发（``if_no_reply=do``）的一条停在门前；以管家执行者
    ``settle(act=True)`` 后发出 1 条，署名逐字是「（陈明的管家代发，陈明还没有确认）」。"""
    async with e2e_world() as w:
        await w.say(SAID, _send(OWN_WORDS, if_no_reply="do"), reply="拟好了，你不回我到点就发。")
        assert w.channels.message.sent == []
        [requested] = await w.events("governance.DecisionRequested")
        assert requested["wait_until"] is not None
        # 拨到「24 小时后到点」之后，久不回（N3）才会以管家执行者来办
        await w.clock.advance(24 * 3600 + 60)
        await w.settle()
        assert w.channels.message.sent == []
        await w.gate.settle(w.butler, requested["decision_id"], act=True,
                            reason="到点主人没回，按约定照发")
        await w.settle()
        [sent] = w.channels.message.sent
        signature = f"（{OWNER_NAME}的管家代发，{OWNER_NAME}还没有确认）"
        # 署名由代码按依据加，交给发送器的是单独一栏（插件拼到正文末尾），正文是管家拟的原样
        assert (sent.text, sent.signature) == (OWN_WORDS, signature)
        [made] = await w.events("outbound.Sent")
        assert (made["basis"], made["signed_as"]) == ("silence_rule", "butler_unconfirmed")
