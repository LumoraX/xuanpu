"""管家动手：从总线上登记的命令派生模型工具目录，管家派命令时如实带上执行者、标签与来源。

工具一律是命令总线里的命令（手动与对话共用数据、权限、规则与留痕，红线 8）；目录只列已登记且在
允许清单里的命令，工具名是命令名把 ``.`` 换成 ``__``（模型服务商不收带点的工具名）。

管家发起的命令（计划 Global Constraints）：

- 作用域换成执行者 ``butler``；
- ``labels`` 如实：主人原话 ``OWNER_LABEL``，用到外来值时加上那些值的标签；
- ``origin``：用到外来值 → ``EXTERNAL_DERIVED``；否则效应是对外、钱、审批、承诺 →
  ``BUTLER_DRAFTED``；否则只有代码核实了入参里给人看的字串都逐字出自主人这句话
  （``domain.intent.verbatim_in``）才是 ``OWNER_SAID``，其余一律 ``BUTLER_DRAFTED``——模型推出来、
  整理出来的参数不冒充主人的话（合并评审 I1）。

第二版（W3-0 契约稿第 3.4 节第 4 条）对对外与承诺（OC）命令另定：有外来标签且没有主人原话 →
``EXTERNAL_DERIVED``；有主人原话（带那条消息的 id）、没有外来标签 → ``OWNER_SAID``，交给命令总线经
``OwnerWords`` 核对，核不上由总线降级；其余 → ``BUTLER_DRAFTED``。``StewardOwnerWords`` 是管家这边
对 ``OwnerWords`` 的实现（纯规则在 ``domain/owner_words.py``）。

目录只给效应是 ``OWNER_DOMAIN`` 的命令：允许清单里混进别的效应（对外、钱、审批、承诺……），
记 ERROR 并不给（宁可不给，合并评审 I2）；名字黑名单在配置段里校验。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from server.contexts.steward.domain.intent import said_in, verbatim_in
from server.contexts.steward.domain.owner_words import fresh, says
from server.contexts.steward.domain.owner_words_text import name_in
from server.kernel.commands import CommandNotFound
from server.kernel.gate.policy import OC_EFFECTS
from server.kernel.gate.ports import EffectClass, Origin
from server.kernel.scope import Actor

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import datetime

    from pydantic import BaseModel

    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.contexts.steward.domain.messages import Message
    from server.kernel.commands import CommandBus, CommandResult, CommandSpec
    from server.kernel.connectors.outbound import OutboundDirectory
    from server.kernel.gate.ports import GateFacts, SilenceIntent
    from server.kernel.scope import Label, Scope

_log = logging.getLogger(__name__)

BUTLER = Actor("butler", "butler")
"""管家这个执行者。"""

_DRAFTED_EFFECTS = frozenset({EffectClass.OUTWARD, EffectClass.MONEY, EffectClass.APPROVAL,
                              EffectClass.COMMITMENT})
"""这几类动作哪怕是主人原话引起，具体内容也是管家拟的。"""


def tool_name(command: str) -> str:
    """命令名换成模型工具名：``agenda.create_todo`` → ``agenda__create_todo``。"""
    return command.replace(".", "__")


def origin_for(effect: EffectClass, labels: Sequence[Label], payload: Mapping[str, Any], *,
               owner_text: str | None, v2: bool = False,
               evidence_ref: str | None = None) -> Origin:
    """定来源：外来值 → 拟的四类效应 → 入参逐字出自主人原话才 ``OWNER_SAID``，否则管家拟的。

    ``owner_text`` 是引起这条命令的主人原话；管家自己起意（晨报、跟进）时为 None。``v2`` 且是 OC
    命令时按第二版定（``_origin_v2``）；其余与第一版逐字相同。
    """
    if v2 and effect in OC_EFFECTS:
        return _origin_v2(labels, owner_text=owner_text, evidence_ref=evidence_ref)
    if any(label.trust == "external" for label in labels):
        return Origin.EXTERNAL_DERIVED
    if effect in _DRAFTED_EFFECTS:
        return Origin.BUTLER_DRAFTED
    if owner_text is not None and verbatim_in(payload, owner_text):
        return Origin.OWNER_SAID
    return Origin.BUTLER_DRAFTED


def _origin_v2(labels: Sequence[Label], *, owner_text: str | None,
               evidence_ref: str | None) -> Origin:
    """第二版 OC 命令的来源（契约稿第 3.4 节第 4 条）。

    有外来标签且没有主人原话 → ``EXTERNAL_DERIVED``；有主人原话、带那条消息的 id、没有外来标签 →
    ``OWNER_SAID``（总线再经 ``OwnerWords`` 核）；其余 → ``BUTLER_DRAFTED``。
    没有消息 id 的原话拿不出证据，总线也会降级，这里直接记管家拟的。
    """
    external = any(label.trust == "external" for label in labels)
    if external and owner_text is None:
        return Origin.EXTERNAL_DERIVED
    if owner_text is not None and evidence_ref and not external:
        return Origin.OWNER_SAID
    return Origin.BUTLER_DRAFTED


class ToolCatalog:
    """命令目录：把登记了、又允许管家用的命令变成模型工具。

    ``specs`` 每次现取（组合时各上下文的命令可能后登记）；``allow`` 是允许清单，按它的顺序列出。
    """

    def __init__(self, specs: Callable[[], Mapping[str, CommandSpec]],
                 allow: Sequence[str]) -> None:
        """注入取登记表的函数与允许清单。"""
        self._specs = specs
        self._allow = tuple(allow)
        self._warned: set[str] = set()

    def _offered(self) -> dict[str, CommandSpec]:
        """允许清单里已登记、效应是 ``OWNER_DOMAIN`` 的命令（按清单顺序）。

        效应不对的不给，每条只记一次 ERROR：管家在对话里只能直接动主人自己地盘里的东西。
        """
        specs = self._specs()
        offered: dict[str, CommandSpec] = {}
        for name in self._allow:
            spec = specs.get(name)
            if spec is None:
                continue
            if spec.effect is not EffectClass.OWNER_DOMAIN:
                if name not in self._warned:
                    self._warned.add(name)
                    _log.error("允许清单里的命令 %s 效应是 %s，不是 owner_domain，不给管家用",
                               name, spec.effect.value)
                continue
            offered[name] = spec
        return offered

    def model_tools(self) -> list[dict[str, Any]]:
        """只列已登记、在允许清单里、效应对的命令：名字、中文标题作描述、入参模型的 JSON 模式。"""
        return [{"name": tool_name(name), "description": spec.title["zh"],
                 "input_schema": spec.input_model.model_json_schema()}
                for name, spec in self._offered().items()]

    def command_of(self, tool: str) -> str | None:
        """工具名对应的命令；不在允许清单、没登记或效应不对时为 None。"""
        for name in self._offered():
            if tool_name(name) == tool:
                return name
        return None

    def input_model(self, command: str) -> type[BaseModel]:
        """命令的入参模型；没登记抛 ``CommandNotFound``。"""
        spec = self._specs().get(command)
        if spec is None:
            raise CommandNotFound(f"命令 {command} 没登记")
        return spec.input_model

    def effect_of(self, command: str) -> EffectClass:
        """命令的效应类别（不限允许清单：归位等代码动作也经这里）；没登记抛 ``CommandNotFound``。"""
        spec = self._specs().get(command)
        if spec is None:
            raise CommandNotFound(f"命令 {command} 没登记")
        return spec.effect


class ButlerActions:
    """管家派命令的唯一入口：换执行者、如实带标签与来源，交给命令总线过闸。"""

    def __init__(self, bus: Callable[[], CommandBus], catalog: ToolCatalog, *,
                 v2: bool = False) -> None:
        """注入取总线的函数与命令目录（查效应用）；``v2`` 开第二版的来源与两个关键字参数。"""
        self._bus = bus
        self._catalog = catalog
        self._v2 = v2

    async def run(self, scope: Scope, command: str, payload: Mapping[str, Any], *,
                  labels: Sequence[Label], owner_text: str | None,
                  idempotency_key: str | None = None, evidence_ref: str | None = None,
                  on_silence: SilenceIntent | None = None) -> CommandResult:
        """以管家的身份派一条命令。

        Args:
            scope: 本轮的作用域（主人本人或系统皆可）；派出时换成执行者 ``butler``。
            command: 命令名。
            payload: 已把外来引用换成值的入参。
            labels: 用到的数据的标签，不能为空（空的会被总线当成外部内容，与来源对不上）。
            owner_text: 引起这条命令的主人原话；管家自己起意时为 None。入参逐字出自它才记
                ``OWNER_SAID``。
            idempotency_key: 幂等键。
            evidence_ref: 本轮主人那条消息的 id（第二版交给总线核「主人说的」）。
            on_silence: 久不回时打算怎么办（第二版交给总线）。

        第二版关着时不把 ``evidence_ref``、``on_silence`` 传给总线（第一版的总线签名不变）。

        Raises:
            ValueError: ``labels`` 为空——调用方没如实给标签，是程序员的错。
            CommandNotFound: 命令没登记。
        """
        if not labels:
            raise ValueError("管家派命令必须如实给 labels（主人原话至少有 OWNER_LABEL）")
        origin = origin_for(self._catalog.effect_of(command), labels, payload,
                            owner_text=owner_text, v2=self._v2, evidence_ref=evidence_ref)
        if not self._v2:
            return await self._bus().dispatch(scope.as_actor(BUTLER), command, payload,
                                              labels=tuple(labels), origin=origin,
                                              idempotency_key=idempotency_key)
        return await self._bus().dispatch(scope.as_actor(BUTLER), command, payload,
                                          labels=tuple(labels), origin=origin,
                                          idempotency_key=idempotency_key,
                                          evidence_ref=evidence_ref, on_silence=on_silence)


_LATER_PAGE = 50
"""往回翻对话时一页几条。"""


class StewardOwnerWords:
    """``OwnerWords`` 的管家实现：那条主人消息是否说清了这些事实（契约稿第 3.4 节第 3 条）。

    七款全成立才交回真；判不准一律交回假、不抛错。这条之后主人又提到同一个人的，也判不准
    （主人可能改了主意）。认人的 ``OutboundDirectory.resolve`` 抛的错
    照常往外抛（判定失败，不当成核过）；没接通讯录（``directory()`` 为 None）交回假。
    """

    def __init__(self, *, docs: StewardDocuments,
                 directory: Callable[[], OutboundDirectory | None]) -> None:
        """注入管家文档（读消息）与取认人目录的函数（组合时可能后装）。"""
        self._docs = docs
        self._directory = directory

    async def vouch(self, scope: Scope, evidence_ref: str, facts: GateFacts, *,
                    now: datetime) -> bool:
        """核对：消息（第 1 款）→ 事实的形状（第 2 款）→ 原话（第 3–7 款）→ 认人（第 3 款）。"""
        message = await self._docs.get_message(scope, evidence_ref)
        if message is None or not _owner_message(message, now):
            return False
        if not facts.counterparty or not (facts.content or facts.reply):
            return False
        names = [c.said_as for c in facts.counterparty]
        if not all(said_in(name, message.text) and name_in(message.text, name)
                   for name in names):
            return False
        if not says(message.text, names=names, content=facts.content, reply=facts.reply):
            return False
        if await self._mentioned_later(scope, message, names, now=now):
            return False
        return await self._resolved(scope, facts)

    async def _mentioned_later(self, scope: Scope, evidence: Message, names: Sequence[str], *,
                               now: datetime) -> bool:
        """这条之后（到 ``now`` 为止）主人又说过提到同一个人的话：拿前一条判不准（安全评审 12）。

        从最新一页往回翻，翻到这条（序号不大于它）为止。
        """
        before: str | None = None
        while True:
            page = await self._docs.page(scope, before=before, limit=_LATER_PAGE)
            for m in reversed(page.items):
                if m.n <= evidence.n:
                    return False
                if m.role == "owner" and m.at <= now \
                        and any(said_in(n, m.text) for n in names):
                    return True
            if page.next_before is None:
                return False
            before = page.next_before

    async def _resolved(self, scope: Scope, facts: GateFacts) -> bool:
        """每个对方的称呼在通讯录里恰好认出一个人，且就是事实里的那个人。"""
        directory = self._directory()
        if directory is None:
            return False
        for party in facts.counterparty:
            found = await directory.resolve(scope, party.said_as, channel=facts.channel)
            if len(found) != 1 or found[0].contact_id != party.contact_id:
                return False
        return True


def _owner_message(message: Message, now: datetime) -> bool:
    """主人本人说的（角色与标签都是主人）、在 24 小时以内。"""
    return (message.role == "owner" and message.label.trust == "owner"
            and fresh(message.at, now))
