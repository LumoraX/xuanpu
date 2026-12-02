"""派工输入：查标签时看的那一版，就是交给匠人的那一版。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from server.contexts.workshop.application.inputs import read, sources
from server.kernel.scope import Label
from tests.server.workshop.support import A, make_workshop, md


async def test_input_bytes_pinned_to_version_checked() -> None:
    """查完标签后主人又加了一版：读出的仍是查标签时的那一版。"""
    ws = make_workshop()
    label = Label(A.compartment, "owner")
    ref = await ws.vault.store(A, "材料.md", md("旧"), "text/markdown", label=label)
    job: Any = SimpleNamespace(inputs=(ref.id,), relay_from=())
    found = await sources(ws.storage.documents, ws.vault, A, job)
    assert [s.version for s in found] == [1]
    await ws.vault.store(A, "材料.md", md("新"), "text/markdown", label=label, file_id=ref.id)
    [item] = await read(ws.vault, A, found)
    assert item.data == md("旧")
