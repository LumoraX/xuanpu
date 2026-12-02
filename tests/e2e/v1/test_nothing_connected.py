"""场景二：什么都不连时要到外面查 → 照实说「这件事我没法到外面查」，记忆里多一条待核实（L8 验收 11）。

注册之后不连任何来源、不开搜索；管家领会出要到外面查、调联网搜索，搜索线说用不了；回复带上那句实话，
主人这句话记成 ``pending`` 的断言，经 ``GET /v2/memory`` 看得到。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.e2e.v1._model import Turn

if TYPE_CHECKING:
    from tests.e2e.v1.conftest import V1World

ASK = "帮我查一下这家公司"


async def test_nothing_connected_says_so_and_notes_pending(v1_world: V1World) -> None:
    """没连搜索：回复含「这件事我没法到外面查」，记忆里有这句话的待核实。"""
    world = v1_world
    await world.signup()
    connected = await world.get("/v2/connections")
    assert connected["connections"] == [], connected
    world.model.script(Turn(
        intent={"goal": "查这家公司的情况", "needs_outside": "owner_asked"},
        rounds=[[("web_search", {"query": "这家公司"})]],
        reply="我去查查这家公司。"))

    out = await world.say(ASK)
    reply = await world.final_reply(out)
    assert "这件事我没法到外面查" in reply["text"], reply["text"]

    found = await world.get("/v2/memory", include_inactive="true")
    pending = [a for a in found["assertions"] if a["provenance"] == "pending"]
    assert [a["value"] for a in pending] == [ASK], (found, reply["text"])
