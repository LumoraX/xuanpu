"""同一句话再跑一轮不重复动手；事实只在主人原话里有才记成 owner_said（终审修正 4、5）。"""

from __future__ import annotations

from typing import Any

from server.contexts.memory.api import SubjectRef
from server.contexts.steward.application.planner import DISPATCH_ARTISAN, REPLY
from server.contexts.steward.application.progress import TurnProgress
from server.contexts.steward.domain.intent import FactDraft
from server.contexts.steward.domain.labels import UNVERIFIED_LABEL
from server.contexts.workshop.api import ArtisanInfo
from server.kernel.scope import OWNER_LABEL
from tests.server.steward.harness import model_reply, tool_call
from tests.server.steward.test_turn_filing import (
    DOCX,
    A,
    filed,
    matters,
    rig,
    say,
    understand,
)

ARTISAN = ArtisanInfo("art_sheet", "报表匠", "报表", ("text",), ("xlsx",), "1")


def _script(text: str) -> list[Any]:
    """领会（事项、事实、约定、开委托）→ 派工 → 回复。"""
    return [
        model_reply(understand(
            literal=text, goal="整理老张的报表", matter_hint="老张的报表", is_commission=True,
            facts=[{"subject": "老张", "subject_kind": "person",
                    "predicate": "电话", "value": "13800000000"}],
            commitments=[{"title": "给老张回电", "due_at": "2026-12-09T18:00:00+08:00"}])),
        model_reply(tool_call(DISPATCH_ARTISAN, artisan_id="art_sheet", brief="整理报表")),
        model_reply(tool_call(REPLY, text="收好了，交给报表匠。", claims=[])),
    ]


async def test_rerun_same_message_has_no_duplicate_side_effects() -> None:
    """回复没写下、重启补办同一条话：事项、附件、事实、约定、委托、派工都不重复。"""
    r = rig(artisans=[ARTISAN])
    text = "老张的电话 138-0000-0000，下周三前给他回电，报表也整理一下"
    msg = await say(r, text, [("报表.docx", DOCX, b"PK")])
    jobs: list[str] = []
    dispatch = r.workshop.dispatch

    async def counting(scope: Any, spec: Any) -> Any:
        """数派了几次工。"""
        job = await dispatch(scope, spec)
        jobs.append(job)
        return job

    r.workshop.dispatch = counting  # type: ignore[method-assign]
    r.w.model.script = _script(text)
    first = await r.runner.run(A, msg)
    r.w.model.script = _script(text)
    second = await r.runner.run(A, msg)

    assert len(await matters(r.w)) == 1
    assert len(await r.w.vault.list(A)) == 1
    assert len(await r.w.memory.find(A, subject="老张")) == 1
    opened = await r.w.commission.open_commissions(A)
    assert len(opened) == 1
    assert first.commission_ids == second.commission_ids == (opened[0].id,)
    assert len(jobs) == 1
    kinds = sorted(e.payload["ref_kind"] for e in await filed(r.w))
    assert kinds == ["assertion", "commitment", "file", "matter"]


async def test_fact_not_in_owner_words_is_not_owner_said() -> None:
    """值在原话里（去掉空白标点后）才记 owner_said；不在的记 inferred，标签不是主人。"""
    r = rig()
    msg = await say(r, "老王的电话是 138-0000-0000。")
    r.w.model.script = [
        model_reply(understand(facts=[
            {"subject": "老王", "subject_kind": "person",
             "predicate": "电话", "value": "13800000000"},
            {"subject": "老王", "subject_kind": "person",
             "predicate": "爱好", "value": "喜欢喝茶"}])),
        model_reply(tool_call(REPLY, text="记下了。", claims=[])),
    ]
    await r.runner.run(A, msg)
    # 谓词由记忆归到谓词表：「电话」是 contact.phone，「爱好」落成 note.爱好
    found = {a.predicate: a for a in await r.w.memory.find(A, subject=SubjectRef("person", "老王"))}
    assert found["contact.phone"].provenance == "owner_said"
    assert found["contact.phone"].label == OWNER_LABEL
    assert found["note.爱好"].provenance == "inferred"
    assert found["note.爱好"].label == UNVERIFIED_LABEL


async def test_tainted_turn_never_owner_said() -> None:
    """本轮碰过外来内容：哪怕值在原话里，也不记 owner_said。"""
    r = rig()
    msg = await say(r, "老王的电话是 13800000000")
    filing = r.runner._tools._filing
    progress = TurnProgress(r.docs, A, msg.id)
    ids = await filing.file_facts(A, msg, [FactDraft(subject="老王", subject_kind="person",
                                                     predicate="电话",
                                                     value="13800000000")], tainted=True,
                                  progress=progress)
    assert ids == []  # 不算主人说的，不进出处核对的已知断言
    [a] = await r.w.memory.find(A, subject="老王")
    assert a.provenance != "owner_said" and a.label.trust != "owner"
