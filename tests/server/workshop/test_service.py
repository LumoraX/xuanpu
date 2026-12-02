"""工坊服务的测试：派工校验、标签、取消与主人隔离。"""

from __future__ import annotations

import pytest

from server.contexts.workshop.api import JobId, JobSpec
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.scope import Compartment, Label
from tests.server.workshop.support import (
    PNG,
    A,
    B,
    ScriptedExecutor,
    deliver,
    idle,
    make_workshop,
    md,
)


async def test_dispatch_validates_artisan_expected_inputs_and_relay() -> None:
    """不在名册、要的成果匠人不产、输入文件不存在或已删、上游不是本主人的，都拒。"""
    ws = make_workshop()
    with pytest.raises(NotFoundError):
        await ws.service.dispatch(A, JobSpec("nobody", "x"))
    with pytest.raises(InvalidRequestError):
        await ws.service.dispatch(A, JobSpec("document", "x", expected=("xlsx",)))
    with pytest.raises(NotFoundError):
        await ws.service.dispatch(A, JobSpec("document", "x", inputs=("file_nope",)))
    ref = await ws.vault.store(A, "a.md", md("甲"), "text/markdown",
                               label=Label(A.compartment, "owner"))
    await ws.vault.delete(A, ref.id)
    with pytest.raises(NotFoundError):
        await ws.service.dispatch(A, JobSpec("document", "x", inputs=(ref.id,)))
    with pytest.raises(NotFoundError):
        await ws.service.dispatch(A, JobSpec("report", "x", relay_from=(JobId("job_nope"),)))
    realm = await ws.vault.store(A, "r.md", md("甲"), "text/markdown",
                                 label=Label(Compartment("realm", "rlm_1"), "owner"))
    with pytest.raises(NotFoundError):  # 别的隔间的文件当作看不见
        await ws.service.dispatch(A, JobSpec("document", "x", inputs=(realm.id,)))
    theirs = await ws.service.dispatch(B, JobSpec("sheet", "x"))
    with pytest.raises(NotFoundError):
        await ws.service.dispatch(A, JobSpec("report", "x", relay_from=(theirs,)))
    assert [t for t in await ws.event_types() if t.startswith("workshop.")] == []  # 派工不发事件


async def test_dispatch_writes_queued_with_strictest_label() -> None:
    """派工写 queued、第 1 次；标签取输入里最严的，没有输入就是本隔间主人标签。"""
    ws = make_workshop()
    plain = await ws.service.dispatch(A, JobSpec("document", "x", commission_id="com_1"))
    ref = await ws.vault.store(A, "a.png", PNG, "image/png",
                               label=Label(A.compartment, "external", "private"))
    strict = await ws.service.dispatch(A, JobSpec("report", "x", inputs=(ref.id,),
                                                  relay_from=(plain,)))
    doc_plain = await ws.storage.documents.get(A, "workshop.job", plain)
    doc_strict = await ws.storage.documents.get(A, "workshop.job", strict)
    assert doc_plain is not None and doc_strict is not None
    assert doc_plain.label == Label(A.compartment, "owner")
    assert doc_strict.label == Label(A.compartment, "external", "private")
    job = await ws.job(plain)
    assert (job.state, job.attempt, job.commission_id) == ("queued", 1, "com_1")
    assert [j.id for j in await ws.service.jobs(A, commission_id="com_1")] == [plain]
    assert [j.id for j in await ws.service.jobs(A, state="queued")] == [plain, strict]


async def test_cancel_queued_and_terminal_conflict() -> None:
    """排着的能取消并发 JobCancelled（调用者作用域）；终态再取消抛 ConflictError。"""
    ws = make_workshop()
    job = await ws.service.dispatch(A, JobSpec("document", "x", commission_id="com_9"))
    await ws.service.cancel(A, job)
    assert (await ws.service.status(A, job)).state == "cancelled"
    [ev] = await ws.storage.read(A, types={"workshop.JobCancelled"})
    assert (ev.payload, ev.commission_id, ev.actor.kind) == ({"job_id": job}, "com_9", "owner")
    with pytest.raises(ConflictError):
        await ws.service.cancel(A, job)


async def test_other_owner_cannot_see_or_cancel() -> None:
    """主人 B 查不到、取消不了、列不出主人 A 的派工。"""
    ws = make_workshop(executor=ScriptedExecutor(deliver(("a.md", "md", md("甲")))))
    job = await ws.service.dispatch(A, JobSpec("document", "x"))
    with pytest.raises(NotFoundError):
        await ws.service.status(B, job)
    with pytest.raises(NotFoundError):
        await ws.service.cancel(B, job)
    assert await ws.service.jobs(B) == []
    await idle(ws.runner, B)
    assert (await ws.service.status(A, job)).state == "queued"  # 跑 B 不碰 A
    await idle(ws.runner)
    assert (await ws.service.status(A, job)).state == "accepted"
