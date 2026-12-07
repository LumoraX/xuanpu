"""用假实现跑组织与隔间的契约套件（W4-0 契约稿第 6 节），外加两处新事件的载荷。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from server.composition import import_event_modules
from server.kernel.events.registry import registered
from tests.contracts.compartments_suite import CompartmentsContract, CompartmentsHarness
from tests.contracts.organization_suite import OrganizationContract
from tests.fakes.compartments import FakeCompartmentsApi
from tests.fakes.organization import FakeOrganizationApi

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from server.contexts.governance.compartments_api import CompartmentCleaner
    from server.contexts.organization.api import OrganizationApi


class TestFakeOrganization(OrganizationContract):
    """``FakeOrganizationApi`` 过组织契约。"""

    def make_organization_api(self) -> OrganizationApi:
        """一份新的假实现（假资料里谁都是个人）。"""
        return FakeOrganizationApi()


class TestFakeCompartments(CompartmentsContract):
    """``FakeCompartmentsApi`` 过隔间契约。"""

    def make_compartments(self, clock: Callable[[], datetime], *,
                          cleaners: Sequence[CompartmentCleaner],
                          organizations: Sequence[str]) -> CompartmentsHarness:
        """同一个假对象当两个端口。"""
        fake = FakeCompartmentsApi(clock, cleaners=cleaners, organizations=set(organizations))
        return CompartmentsHarness(api=fake, access=fake)


SAMPLES: list[tuple[str, dict[str, Any]]] = [
    ("organization.OrganizationCreated", {"org_owner_id": "own_o", "creator_owner_id": "own_a",
                                          "display_name": "某组织"}),
    ("organization.SeatUpserted", {"seat_id": "seat_1", "name": "报销审核",
                                   "holder_kind": "member"}),
    ("organization.SeatHandedOver", {"seat_id": "seat_1", "name": "报销审核",
                                     "holder_kind": "artisan"}),
    ("organization.GoalSet", {"goal_id": "goal_1", "title": "季度营收", "priority": 1}),
    ("organization.GoalRetired", {"goal_id": "goal_1", "title": "季度营收", "priority": 5}),
    ("organization.AssignmentDispatched", {"assignment_id": "asg_1", "seat_id": "seat_1",
                                           "state": "dispatched"}),
    ("organization.AssignmentUpdated", {"assignment_id": "asg_1", "seat_id": "seat_1",
                                        "state": "reschedule_requested"}),
    ("organization.AssignmentAccepted", {"assignment_id": "asg_1", "seat_id": "seat_1",
                                         "state": "completed"}),
    ("governance.CompartmentOpened", {"realm_id": "rlm_1", "display_name": "某组织"}),
    ("governance.CompartmentExited", {"realm_id": "rlm_1", "display_name": "某组织"}),
    ("governance.CrossCompartmentRequested", {"decision_id": "dec_1",
                                              "from_compartments": ["realm:rlm_1"],
                                              "to_compartment": "private"}),
]
"""十一个新事件各一条合法载荷。"""


@pytest.mark.parametrize(("name", "payload"), SAMPLES)
def test_new_event_payloads(name: str, payload: dict[str, Any]) -> None:
    """合法载荷原样能过；多一个键被拒。"""
    import_event_modules()
    model = registered(name)
    assert model.model_validate(payload).model_dump(mode="json") == payload
    with pytest.raises(ValidationError):
        model.model_validate({**payload, "extra": 1})


@pytest.mark.parametrize(("name", "payload"), [
    ("organization.SeatUpserted", {**SAMPLES[1][1], "holder_kind": "robot"}),
    ("organization.GoalSet", {**SAMPLES[3][1], "priority": 6}),
    ("organization.GoalSet", {**SAMPLES[3][1], "title": "长" * 121}),
    ("organization.AssignmentUpdated", {**SAMPLES[6][1], "state": "lost"}),
    ("governance.CompartmentOpened", {**SAMPLES[8][1], "display_name": "名" * 201}),
])
def test_new_event_values_checked(name: str, payload: dict[str, Any]) -> None:
    """取值类字段只收契约稿列出的取值，长度与范围有上限。"""
    import_event_modules()
    with pytest.raises(ValidationError):
        registered(name).model_validate(payload)
