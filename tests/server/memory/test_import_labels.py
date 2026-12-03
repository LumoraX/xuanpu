"""从资料库文件导入的标签（第 2 波 I1）：资料库交回文件的标签时，管家也能导入，按文件标签记、
不抬可信度；资料库不交回标签（``FileContent.label is None``）时仍只许主人本人。"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest

from server.contexts.memory.api import ProvenanceViolation
from server.kernel.gate.ports import Origin
from server.kernel.scope import OWNER_LABEL, Label

from ._env import BUTLER, A, Env

if TYPE_CHECKING:
    from server.contexts.vault.api import FileContent

DRAFTED: dict[str, Any] = {"origin": Origin.BUTLER_DRAFTED, "labels": [OWNER_LABEL]}
"""管家自己拟的（本轮没有外部内容）。"""
INFERRED = Label(A.compartment, "inferred", "private")
"""附件收进资料库时的标签：不是主人亲口说的。"""
VCARD = "BEGIN:VCARD\nVERSION:3.0\nFN:张三\nORG:甲公司\nTEL:13800138000\nEND:VCARD\n"


def _strip_labels(env: Env) -> None:
    """让资料库不交回标签（模拟还不带标签的实现）。"""
    original = env.vault.get

    async def get(scope: Any, file_id: str, *, version: int | None = None) -> FileContent:
        """原样取内容，去掉标签。"""
        return replace(await original(scope, file_id, version=version), label=None)

    env.vault.get = get  # type: ignore[method-assign]


async def test_butler_imports_labelled_contacts_with_file_label() -> None:
    """管家导入带标签的 vCard：照办，实体与断言标文件的标签，断言不是「主人说的」。"""
    env = Env()
    fid = await env.file(VCARD, name="c.vcf", content_type="text/vcard", label=INFERRED)
    result = await env.ok("memory.import_contacts", {"source": "file", "file_id": fid},
                          BUTLER, **DRAFTED)
    assert result.data["entities"] == 2
    entities = await env.mem.entities(A)
    assert {e.label for e in entities} == {INFERRED}
    person = next(e for e in entities if e.name == "张三")
    facts = await env.mem.find(A, subject=person.id)
    assert facts and all(f.label == INFERRED and f.provenance != "owner_said" for f in facts)


async def test_butler_import_of_owner_file_is_pending() -> None:
    """管家导入主人上传的（主人标签）vCard：标签照旧是主人的，出处记待核实，一项都不丢。"""
    env = Env()
    fid = await env.file(VCARD, name="c.vcf", content_type="text/vcard")
    result = await env.ok("memory.import_contacts", {"source": "file", "file_id": fid},
                          BUTLER, **DRAFTED)
    assert result.data["skipped"] == 0
    person = next(e for e in await env.mem.entities(A) if e.name == "张三")
    facts = await env.mem.find(A, subject=person.id)
    assert facts and all(f.label == OWNER_LABEL and f.provenance == "pending" for f in facts)


async def test_butler_imports_labelled_notes_with_file_label() -> None:
    """管家导入带标签的笔记：照办，能搜到。"""
    env = Env()
    fid = await env.file("下季度把仓库搬到西溪园区。", name="n.md",
                         content_type="text/markdown", label=INFERRED)
    await env.ok("memory.import_notes", {"file_id": fid}, BUTLER, **DRAFTED)
    hits = await env.query("memory.notes", {"q": "西溪园区"})
    assert [h["file_id"] for h in hits["notes"]] == [fid]


@pytest.mark.parametrize("name", ["memory.import_contacts", "memory.import_notes"])
async def test_butler_refused_when_vault_gives_no_label(name: str) -> None:
    """资料库不交回标签：分不清文件来路，管家导入被拒，什么都不写；主人本人照常。"""
    env = Env()
    _strip_labels(env)
    fid = await env.file(VCARD if "contacts" in name else "西溪园区", name="c.vcf"
                         if "contacts" in name else "n.md",
                         content_type="text/vcard" if "contacts" in name else "text/markdown")
    payload: dict[str, Any] = ({"source": "file", "file_id": fid} if "contacts" in name
                               else {"file_id": fid})
    with pytest.raises(ProvenanceViolation):
        await env.run(name, payload, BUTLER, **DRAFTED)
    assert env.undo.entries == {}
    await env.ok(name, payload)


EXTERNAL = Label(A.compartment, "external", "private")
"""从外面存进资料库的文件（如邮件附件）的标签。"""


async def test_owner_import_of_external_file_stays_external() -> None:
    """主人本人导入外来文件：标签取主人标签与文件标签里最严的一个（不抬可信度），出处记待核实，
    不记成「主人说的」。"""
    env = Env()
    fid = await env.file(VCARD, name="c.vcf", content_type="text/vcard", label=EXTERNAL)
    await env.ok("memory.import_contacts", {"source": "file", "file_id": fid})
    person = next(e for e in await env.mem.entities(A) if e.name == "张三")
    assert person.label == EXTERNAL
    facts = await env.mem.find(A, subject=person.id)
    assert facts and all(f.label == EXTERNAL and f.provenance == "pending" for f in facts)

