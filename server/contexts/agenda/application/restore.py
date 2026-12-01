"""撤回删除（与撤回「取消」「关闭」）用的 ``agenda.restore_item``：快照在撤回记录里。

删除是真删（设计稿 5.7、ADR 0035 第 5 条），30 天内的恢复靠撤回记录里的快照：删的那一刻把条目
存成 ``Snapshot``（JSON 文本）放进反向命令的入参。恢复时按种类交给各命令模块登记的
``Restorer``：本地条目放回同一个 id（已存在就覆盖），外部条目按正本规则重新建（新的外部引用）。
恢复本身也可撤回：撤回时调对应的删。

恢复会覆盖同一个 id 上已有的条目，所以命令声明 ``change="modify"``：外来内容引出的恢复被闸门按
R1 拒；撤回由主人本人发起，照常放行。待办与日程的同步字段（在等写进哪一家、失败几次）不信快照，
按当前正本重新定（见 ``sync.resettle``）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field

from server.contexts.agenda.application.commanding import (
    Input,
    as_input,
    label_for,
    make_spec,
    text,
    with_undo,
)
from server.contexts.agenda.application.store import AgendaStore, Emit, Put, commit, kind_of
from server.contexts.agenda.domain.errors import AgendaRuleError
from server.contexts.agenda.domain.records import weakest_label
from server.contexts.agenda.events import ItemKind, ItemRestored
from server.kernel.scope import Compartment, Label

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    from pydantic import BaseModel

    from server.contexts.agenda.application.ports import AgendaPorts, PortsFn
    from server.contexts.agenda.application.store import Kind
    from server.kernel.commands import CommandContext, CommandResult, CommandSpec
    from server.kernel.scope import Scope, Trust

_TRUSTS = ("owner", "verified", "inferred", "external")


@dataclass(frozen=True)
class Snapshot:
    """一条条目被删（或被取消、关闭）之前的样子。

    Attributes:
        origin: ``local`` 是本地文档的正文；``external`` 是正本那边的条目（只存重建要的字段）。
        body: 正文。
        trust: 原来的信任标签。
    """

    origin: Literal["local", "external"]
    body: dict[str, Any]
    trust: Trust

    def to_text(self) -> str:
        """存进反向命令入参的 JSON 文本。"""
        return json.dumps({"origin": self.origin, "body": self.body, "trust": self.trust},
                          ensure_ascii=False, sort_keys=True)

    @classmethod
    def parse(cls, raw: str) -> Snapshot:
        """读回快照；形状不对抛 ``AgendaRuleError``。"""
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AgendaRuleError("快照不是合法的 JSON") from exc
        if not isinstance(data, dict) or set(data) != {"origin", "body", "trust"}:
            raise AgendaRuleError("快照要有 origin、body、trust 三项")
        origin, body, trust = data["origin"], data["body"], data["trust"]
        if origin not in ("local", "external") or not isinstance(body, dict) \
                or trust not in _TRUSTS:
            raise AgendaRuleError("快照的 origin、body 或 trust 不合法")
        return cls(origin, body, trust)

    def label(self) -> Label:
        """原来的标签（第一版只有私人隔间）。"""
        return Label(Compartment.private(), self.trust)


@dataclass(frozen=True)
class Restored:
    """恢复的结果：条目的引用、视图（JSON）与撤回时调的删。"""

    ref: str
    item: dict[str, Any]
    inverse: str
    inverse_payload: dict[str, Any]


type Restorer = Callable[[AgendaPorts, Scope, str, Snapshot, Label], Awaitable[Restored]]
"""一种条目的恢复：（端口、作用域、原 id、快照、恢复后的标签）→ 结果。"""


def restored_emit(kind: ItemKind, item_id: str, label: Label) -> Emit:
    """``agenda.ItemRestored`` 事件。"""
    return Emit("agenda.ItemRestored", ItemRestored(kind=kind, item_id=item_id), label)


async def put_back(ports: AgendaPorts, scope: Scope, kind: Kind, item_id: str,
                   body: dict[str, Any], label: Label, emits: Sequence[Emit], *,
                   extra_puts: Sequence[Put] = ()) -> None:
    """把正文放回同一个 id：不存在就新建，已存在就覆盖（按当前版本）；``extra_puts`` 同一事务。

    覆盖已有条目是修改，所以 ``agenda.restore_item`` 声明 ``change="modify"``（外来内容引出的拒）。
    """
    existing = await AgendaStore(ports.storage).get(scope, kind, item_id)
    await commit(ports.storage, scope,
                 puts=[Put(kind, item_id, body, label,
                           None if existing is None else existing.version), *extra_puts],
                 emits=emits)


def _kind_of_id(item_id: str) -> str | None:
    """本地 id 的种类；认不出返回 None（由调用方报错）。"""
    try:
        return kind_of(item_id)
    except ValueError:
        return None


class RestoreItem(Input):
    """``agenda.restore_item`` 的入参。"""

    kind: ItemKind = Field(json_schema_extra=text("种类", "Kind"))
    item_id: str = Field(min_length=1, max_length=300, json_schema_extra=text("条目", "Item"))
    snapshot: str = Field(min_length=2, max_length=200_000,
                          json_schema_extra=text("快照（JSON）", "Snapshot (JSON)",
                                                 multiline=True))


def restore_spec(ports: PortsFn, restorers: Mapping[str, Restorer]) -> CommandSpec:
    """登记 ``agenda.restore_item``：按种类交给 ``restorers`` 里的恢复函数。"""

    async def handle(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """恢复一条：标签取快照原标签与这次来历里最弱的。"""
        x = as_input(RestoreItem, model)
        restorer = restorers.get(x.kind)
        if restorer is None:
            raise AgendaRuleError(f"{x.kind} 还不能恢复")
        snapshot = Snapshot.parse(x.snapshot)
        if snapshot.origin == "local" and _kind_of_id(x.item_id) != x.kind:
            raise AgendaRuleError(f"{x.item_id} 不是一条 {x.kind}")
        label = weakest_label([snapshot.label(), label_for(ctx)])
        try:
            done = await restorer(ports(), scope, x.item_id, snapshot, label)
        except KeyError as exc:
            raise AgendaRuleError(f"快照缺字段：{exc}") from exc
        return await with_undo(ports(), scope, data={"id": done.ref, "item": done.item},
                               inverse=done.inverse, payload=done.inverse_payload,
                               summary=f"恢复 {done.ref}")

    # change="modify"：恢复会覆盖同一个 id 上已有的条目，外来内容引出的恢复按 R1 一律拒；
    # 撤回由主人本人发起，照常放行
    return make_spec("agenda.restore_item", RestoreItem, handle, section="matters",
                     title=("恢复删掉的条目", "Restore a deleted item"), change="modify")


__all__ = ["Restored", "Restorer", "RestoreItem", "Snapshot", "put_back", "restore_spec",
           "restored_emit"]
