"""管家的文档适配器在 SQLite 上跑一遍：翻页、检索隔离与请求幂等。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from server.contexts.steward.adapters.documents import StewardDocuments
from server.contexts.steward.domain.messages import Message
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.sqlite import SqliteStorage
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from pathlib import Path

A = scope_for("own_a")
B = scope_for("own_b")
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def msg(i: int, text: str = "你好") -> Message:
    """造一条主人消息。"""
    return Message(f"m{i}", "owner", text, T0, (), (), (), OWNER_LABEL, 0)


async def test_paging_search_and_claim_on_sqlite(tmp_path: Path) -> None:
    """翻页无重复、检索按主人隔离、同一 request_id 只认领一次。"""
    st = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "blobs")
    try:
        docs = StewardDocuments(lambda: st, clock=lambda: T0)
        for i in range(1, 101):
            await docs.append_message(A, msg(i, "预算口径要改" if i == 7 else "闲聊"))
        seen: list[Message] = []
        before: str | None = None
        while True:
            page = await docs.page(A, before=before, limit=13)
            seen = list(page.items) + seen
            if page.next_before is None:
                break
            before = page.next_before
        assert [m.n for m in seen] == list(range(1, 101))
        assert [m.id for m in await docs.search(A, "预算口径")] == ["m7"]
        assert await docs.search(B, "预算口径") == []
        _, first_msg, won = await docs.claim_request(A, "r", msg(200))
        _, second_msg, won_again = await docs.claim_request(A, "r", msg(201))
        assert (won, won_again) == (True, False)
        assert first_msg.id == second_msg.id == "m200"
    finally:
        await st.close()
