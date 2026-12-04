"""派工文档第二版字段、参与派工的信封、名片 ``tools``/``since`` 与派工的联网工具校验。"""

from __future__ import annotations

import shutil
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from server.composition.workshop import ARTISANS_DIR
from server.contexts.workshop.adapters.jobs import JobDocuments
from server.contexts.workshop.adapters.roster import PackageRoster
from server.contexts.workshop.api import ArtisanInfo, JobId, JobSpec
from server.contexts.workshop.domain.errors import WorkshopRequestError
from server.contexts.workshop.domain.job import Job
from server.contexts.workshop.events import JobCancelled
from server.kernel.errors import InvalidRequestError
from server.kernel.scope import Label
from tests.server.workshop.support import ARTISANS, T0, A, make_workshop

if TYPE_CHECKING:
    from pathlib import Path

RESEARCHER = ArtisanInfo("researcher", "调研", "查", ("text",), ("md", "html", "docx", "json"),
                         "1", ("web_search", "web_read"))


def _job(**changes: object) -> Job:
    """一件第一版形状的派工。"""
    job = Job(JobId("job_1"), "report", "写", (), (), "c1", None, (), (), "queued", 1, 0, (),
              None, None, None, T0, T0)
    return replace(job, **changes)  # type: ignore[arg-type]


def test_job_body_v1_and_unknown_schema() -> None:
    """新文档写 schema 2；没有 schema 键按第一版形状读；别的 schema 抛 KeyError。"""
    job = _job(tools=("web_read",), consult_id="cns_1", consult_role="participant")
    body = job.to_body()
    assert body["schema"] == 2
    assert Job.from_body(job.id, body) == job
    v1 = {k: v for k, v in body.items() if k not in {"schema", "tools", "consult_id",
                                                     "consult_role"}}
    assert Job.from_body(job.id, v1) == _job()
    with pytest.raises(KeyError):
        Job.from_body(job.id, {**body, "schema": 3})
    with pytest.raises(KeyError):
        Job.from_body(job.id, {k: v for k, v in body.items() if k != "tools"})


async def test_participant_envelope_has_no_commission() -> None:
    """参与派工的事件信封不带委托号；比对与普通派工的带。"""
    ws = make_workshop()
    for i, role in enumerate(("participant", "compare", None)):
        job = _job(id=JobId(f"job_{i}"), consult_role=role)
        await JobDocuments().write(ws.storage, A, job, label=Label(A.compartment, "owner"),
                                   expected_version=None,
                                   event=("workshop.JobCancelled", JobCancelled(job_id=job.id)))
    envelopes = await ws.storage.read(A)
    assert [e.commission_id for e in envelopes] == [None, "c1", "c1"]


def _with_v2_package(tmp_path: Path) -> Path:
    """名册目录：第一版三位 + 一位 ``since: v2``、带联网工具的匠人。"""
    root = tmp_path / "artisans"
    shutil.copytree(ARTISANS_DIR, root, ignore=shutil.ignore_patterns("researcher"))
    extra = root / "zz-web"
    shutil.copytree(ARTISANS_DIR / "report", extra)
    card = (extra / "artisan.yaml").read_text(encoding="utf-8").replace("id: report", "id: zz-web")
    (extra / "artisan.yaml").write_text(
        card + "tools:\n  - web_search\n  - web_read\nsince: v2\n", encoding="utf-8")
    return root


def test_roster_hides_since_v2_when_off(tmp_path: Path) -> None:
    """段不生效：第二版的匠人看不到，名册与第一版三位逐字相同；生效时看得到、带 tools。"""
    root = _with_v2_package(tmp_path)
    off = PackageRoster(root).artisans()
    assert off == PackageRoster(ARTISANS_DIR).artisans()
    assert [a.id for a in off] == ["document", "report", "sheet"]
    on = {a.id: a for a in PackageRoster(root, research=True).artisans()}
    assert on["zz-web"].tools == ("web_search", "web_read")


async def test_dispatch_tools_rules() -> None:
    """段关着带工具 → 拒；开着不是名片子集 → 拒（既是 InvalidRequestError 也是 ValueError）；子集照派。"""
    off = make_workshop((*ARTISANS, RESEARCHER))
    with pytest.raises(WorkshopRequestError):
        await off.service.dispatch(A, JobSpec("researcher", "查", tools=("web_read",)))
    on = make_workshop((*ARTISANS, RESEARCHER), research=True)
    for spec in (JobSpec("report", "查", tools=("web_read",)),):
        with pytest.raises(InvalidRequestError):
            await on.service.dispatch(A, spec)
        with pytest.raises(ValueError):
            await on.service.dispatch(A, spec)
    job_id = await on.service.dispatch(A, JobSpec("researcher", "查", tools=("web_search",)))
    assert (await on.job(job_id)).tools == ("web_search",)
    plain = await on.service.dispatch(A, JobSpec("report", "写"))
    assert (await on.job(plain)).tools == ()
