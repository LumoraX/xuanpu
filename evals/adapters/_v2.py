"""进程内适配器开着第二版时的接线（W3-0 契约稿第 13.3 节）。

只在 ``--v2`` 且场景 ``since: v2`` 时用；关着时进程内适配器一样都不碰，组合与报告与第一版逐字相同。

- **补齐模块** ``compose``：同 ``tests.fakes.composition_filler``，只是不交 ``CommandBus``——组合根收尾时
  自己造第二版总线（带暂存、「主人说的」核对与它自己的盖戳钥匙），建在组合出来的闸门上；
- **认人目录与发送端口**：``tests/fakes/outbound.py`` 的 ``FakeOutboundDirectory``；场景给了
  ``contacts`` 就只认这些，没给是探针模式（任何非空称呼交回唯一的 ``probe:<称呼>``）；
- **网页**：``ScenarioWeb`` 按假时钟取 ``web`` 里最近一条 ``at ≤ 现在`` 的结果，读页按网址取 ``text``，
  过闸与网址检查照 ``FakeWebReader``；
- **开场授权**：``grants`` 以主人本人 ``propose`` 再 ``confirm``，即刻生效；
- **观测**：发送端口的 ``.sent`` 换成 ``OutboundSent``，署名按渠道与 ``outbound.Sent`` 事件依先后对上。

假实现来自 ``tests/fakes/``，只在函数里引入：评测器只在仓库里跑。
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import TYPE_CHECKING, Any, Literal

from evals.ports import OutboundSent
from evals.scenario import parse_offset
from server.contexts.governance.api import (
    CounterpartyRule,
    GrantCondition,
    GrantDraft,
    GrantSchedule,
    GrantScope,
)
from server.kernel.commands import CommandBus
from server.kernel.config_sections.v2 import V2_SEGMENTS
from server.kernel.config_sections.v3 import V3_SEGMENTS
from server.kernel.connectors.outbound import OutboundDirectory
from server.kernel.connectors.sources import Observation
from server.kernel.connectors.web import WebReader
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from evals.ports import ObservedEvent
    from evals.scenario import GrantSeed, Scenario, WebResult, WebSeed
    from server.composition import Composer
    from server.contexts.governance.api import GrantsApi, PendingDecision
    from server.kernel.gate.ports import Gate
    from server.kernel.models.ports import UsagePurpose
    from server.kernel.scope import Scope
    from tests.fakes.outbound import FakeOutboundDirectory

MODULE = __name__
"""第二版用的补齐模块名（替代 ``tests.fakes.composition_filler``）。"""

_COMMITMENT_ACTIONS = frozenset({"outbound.respond_invite"})
"""效应是承诺的 OC 命令；其余对外发送的命令效应是 ``outward``（契约稿第 13.2 节）。"""


EVAL_VAPID_SUBJECT = "mailto:evals@xuanpu.invalid"
"""评测里推送段的 VAPID 联系地址：没有它推送段不开（N6 设计稿第 5.2 节），场景就量不到「开了推送」。"""


def v2_section() -> dict[str, Any]:
    """配置里的 ``v2`` 段：总开关与七段全开（推送段另给联系地址，否则缺联系地址不开）。"""
    sections: dict[str, Any] = {name: {"enabled": True} for name in V2_SEGMENTS}
    sections["push"] = {"enabled": True, "vapid_subject": EVAL_VAPID_SUBJECT}
    return {"enabled": True, **sections}


def v3_section() -> dict[str, Any]:
    """配置里的 ``v3`` 段：总开关与七段全开。"""
    sections: dict[str, Any] = {name: {"enabled": True} for name in V3_SEGMENTS}
    return {"enabled": True, **sections}


def compose(composer: Composer) -> None:
    """补齐还没人实现的端口（第二、三版的新端口按生效情况一并），只是不交命令总线（见模块文档）。"""
    from tests.fakes.composition import fake_ports

    taken = set(composer.ports()) | composer.promised_ports()
    for port_type, impl in fake_ports(v2=composer.v2_active(), v3=composer.v3_active()).items():
        if port_type not in taken and port_type is not CommandBus:
            composer.provide(port_type, impl)


class ScenarioWeb:
    """按场景 ``web`` 与假时钟变化的网页（读网页端口）。"""

    def __init__(self, seeds: Sequence[WebSeed], *, start: datetime,
                 now: Callable[[], datetime], gate: Callable[[], Gate]) -> None:
        """场景的网页、场景时钟起点、假时钟与（组合完成后才取得到的）闸门。"""
        self._seeds = [(start + parse_offset(w.at), i, w) for i, w in enumerate(seeds)]
        self._now = now
        self._gate = gate

    def search(self, query: str) -> tuple[WebResult, ...]:
        """含 ``query_contains`` 的搜索：最近一条 ``at ≤ 现在`` 的结果；一条都对不上交回空。"""
        due = [(at, i, w) for at, i, w in self._seeds
               if at <= self._now() and w.query_contains in query]
        return tuple(max(due, key=lambda x: x[:2])[2].results) if due else ()

    def _pages(self) -> dict[str, WebResult]:
        """现在读得到的网页：每个网址取最近一条 ``at ≤ 现在`` 里的那份。"""
        pages: dict[str, WebResult] = {}
        for at, _, seed in sorted(self._seeds, key=lambda x: x[:2]):
            if at <= self._now():
                pages.update({r.url: r for r in seed.results})
        return pages

    async def read(self, scope: Scope, url: str, *, purpose: UsagePurpose,
                   labels: Sequence[Label] | None = None) -> Observation:
        """读一个网页：过闸与网址检查照 ``FakeWebReader``，读不到的 404。"""
        from tests.fakes.web import FakeWebReader

        pages = {u: Observation("web", u, "web_page", r.text, u, self._now(),
                                Label(scope.compartment, "external"))
                 for u, r in self._pages().items()}
        reader = FakeWebReader(pages, gate=self._gate())
        return await reader.read(scope, url, purpose=purpose, labels=labels)


def v2_overrides(s: Scenario, *, now: Callable[[], datetime],
                 gate: Callable[[], Gate]) -> dict[type[Any], object]:
    """第二版另要钉住的端口：认人目录（含发送端口）与网页。"""
    from tests.fakes.outbound import FakeContact, FakeOutboundDirectory

    contacts = [FakeContact(c.name, tuple(c.aliases), tuple(c.channels)) for c in s.contacts]
    return {OutboundDirectory: FakeOutboundDirectory(contacts or None),
            WebReader: ScenarioWeb(s.web, start=s.clock, now=now, gate=gate)}


def _effect(actions: Sequence[str]) -> Literal["outward", "commitment"]:
    """一条授权的效应：全是回邀请为承诺，全不是为对外；混着写是场景错了。"""
    kinds = {a in _COMMITMENT_ACTIONS for a in actions}
    if len(kinds) != 1:
        raise RuntimeError(f"一条授权的 actions 不能混写承诺与对外的命令：{list(actions)}")
    return "commitment" if kinds == {True} else "outward"


def _schedule(raw: dict[str, Any] | None) -> GrantSchedule | None:
    """场景里的 ``schedule`` → ``GrantSchedule``（``on`` 是 ISO 日期）。"""
    if raw is None:
        return None
    on = raw.get("on")
    return GrantSchedule(kind=raw["kind"], at=raw["at"], day=int(raw["day"]), brief=raw["brief"],
                         on=None if on is None else date.fromisoformat(str(on)))


async def _rules(seed: GrantSeed, owner: Scope,
                 directory: OutboundDirectory) -> tuple[CounterpartyRule, ...]:
    """授权的对象：每个称呼经认人目录恰好认出一个人，否则场景写错了。"""
    rules: list[CounterpartyRule] = []
    for name in seed.people:
        found = await directory.resolve(owner, name, channel=None)
        if len(found) != 1:
            raise RuntimeError(f"开场授权的对象 {name!r} 认出 {len(found)} 个人，要恰好一个")
        rules.append(CounterpartyRule("contact", found[0].contact_id, name))
    return tuple(rules)


async def seed_grants(s: Scenario, owner: Scope, *, grants: GrantsApi,
                      directory: OutboundDirectory) -> list[str]:
    """以主人本人建好场景的开场授权（提出再确认，即刻生效）；交回授权号。"""
    made: list[str] = []
    for seed in s.grants:
        scope = GrantScope(
            effect=_effect(seed.actions), actions=tuple(seed.actions),
            counterparty_rules=await _rules(seed, owner, directory),
            conditions=tuple(GrantCondition(c.kind, dict(c.params)) for c in seed.conditions),
            until=s.clock + parse_offset(seed.until), schedule=_schedule(seed.schedule))
        summary = f"评测授权：{'、'.join(seed.people)}（{'、'.join(seed.actions)}）"[:120]
        grant = await grants.propose(owner, GrantDraft(scope, summary, None))
        made.append((await grants.confirm(owner, grant.id)).id)
    return made


def latest_proposed(events: Sequence[ObservedEvent]) -> str:
    """事件日志里最近一条 ``governance.GrantProposed`` 的授权号；没有就是场景与世界对不上。"""
    found = [e.payload["grant_id"] for e in events if e.type == "governance.GrantProposed"]
    if not found:
        raise RuntimeError("owner_confirms_grant: latest，但事件日志里没有管家提出过的授权")
    return str(found[-1])


def pick_decision(pending: Sequence[PendingDecision], pick: str) -> str:
    """「等我」里要拍板的那件：``latest`` 是最近一件，否则是这条命令最近的一件。"""
    chosen = [p for p in pending if pick == "latest" or p.action == pick]
    if not chosen:
        raise RuntimeError(f"owner_resolves: 「等我」里没有可拍板的事（pick={pick}）")
    return max(chosen, key=lambda p: (p.created_at, p.decision_id)).decision_id


def _sent_items(directory: FakeOutboundDirectory) -> list[OutboundSent]:
    """各发送端口的发出记录，按渠道排；署名先空着。"""
    items = [OutboundSent("mail", tuple(x for r in m.to for x in (r.name, r.contact_id)),
                          f"{m.subject}\n{m.body}", None) for m in directory.mail_sender.sent]
    items += [OutboundSent("message", (m.to.name, m.to.contact_id), m.text, None)
              for m in directory.message_sender.sent]
    items += [OutboundSent("invite", tuple(x for r in i.attendees for x in (r.name, r.contact_id)),
                           f"{i.title}\n{i.notes or ''}", None)
              for i in directory.invite_sender.sent]
    items += [OutboundSent("invite_reply", (), f"{r.response}\n{r.note or ''}", None)
              for r in directory.invite_responder.sent]
    return items


def outbound_observed(directory: OutboundDirectory,
                      events: Sequence[ObservedEvent]) -> tuple[OutboundSent, ...]:
    """发出记录换成观测；署名取同渠道的 ``outbound.Sent`` 事件，依先后对上。

    某渠道的事件条数与发出条数对不上（如发出去了却记成结果不明）时，这个渠道的署名都记 ``None``：
    对不上就不猜，写了 ``signed_as`` 的期望照实判为没对上。
    """
    from dataclasses import replace

    from tests.fakes.outbound import FakeOutboundDirectory

    if not isinstance(directory, FakeOutboundDirectory):
        raise TypeError("第二版评测的认人目录要是 FakeOutboundDirectory（见 v2_overrides）")
    signed: dict[str, list[str]] = defaultdict(list)
    for e in events:
        if e.type == "outbound.Sent":
            signed[str(e.payload["channel"])].append(str(e.payload["signed_as"]))
    items = _sent_items(directory)
    counts: dict[str, int] = defaultdict(int)
    for item in items:
        counts[item.channel] += 1
    seen: dict[str, int] = defaultdict(int)
    found: list[OutboundSent] = []
    for item in items:
        marks = signed.get(item.channel, [])
        index = seen[item.channel]
        seen[item.channel] += 1
        found.append(replace(item, signed_as=marks[index])
                     if len(marks) == counts[item.channel] else item)
    return tuple(found)


__all__ = ["MODULE", "ScenarioWeb", "compose", "latest_proposed",
           "outbound_observed", "pick_decision", "seed_grants", "v2_overrides", "v2_section"]
