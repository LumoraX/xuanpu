"""读网页的假实现（契约稿第 8.1 节）：``FakeSearchSwitch`` 与 ``FakeWebReader``。

``FakeWebReader`` 的顺序与真实现一致：

1. 给了 ``switch`` 且 ``is_on`` 为假 → ``WebReadRefused("off")``（不过闸、不记 ``.reads``）；
2. 非 ``http(s)`` → ``scheme``；字面地址落在内网、回环、链路本地、云元数据 → ``private_address``；
3. 给了 ``gate`` 时过闸（``SEARCH``、``action="web.read"``、``change="none"``、``purpose``、``labels``
   原样；没传标签按来源不明，输入标签留空），不放行 → ``gate_denied``；
4. 查页面（记进 ``.reads``）：查不到 → ``WebReadRefused("http_error", http_status=404)``；预设的是拒绝就
   抛它；否则交回预设的 ``Observation``。放行之后的结果都 ``Gate.record``（读不到记 ``failed``）。

重定向在假实现里不走：调用方（契约套件的翻译）把「跳到内网」预先翻成 ``private_address`` 的拒绝。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

from server.kernel.connectors.web import ALLOWED_SCHEMES, WebReadRefused, is_private_host
from server.kernel.gate.ports import EffectClass, GateRequest, Origin

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from server.kernel.connectors.sources import Observation
    from server.kernel.connectors.web import SearchSwitch
    from server.kernel.gate.ports import Gate
    from server.kernel.models.ports import UsagePurpose
    from server.kernel.scope import Label, Scope


class FakeSearchSwitch:
    """假搜索开关：``.on`` 可改。"""

    def __init__(self, on: bool = True) -> None:
        """缺省开着。"""
        self.on = on

    async def is_on(self, scope: Scope) -> bool:
        """交回 ``.on``。"""
        return self.on


def check_url(url: str) -> None:
    """协议与字面地址的检查：非 http(s) 抛 ``scheme``，落在内网抛 ``private_address``。"""
    parts = urlsplit(url)
    if parts.scheme.casefold() not in ALLOWED_SCHEMES:
        raise WebReadRefused("scheme")
    if is_private_host(parts.hostname or ""):
        raise WebReadRefused("private_address")


def _origin(scope: Scope, labels: tuple[Label, ...]) -> Origin:
    """标签里有外部内容 → 外来引出；主人本人 → 主人说的；其余 → 管家拟的。"""
    if any(label.trust == "external" for label in labels):
        return Origin.EXTERNAL_DERIVED
    actor = scope.actor
    owner = actor.kind == "owner" and actor.id == scope.owner_id
    return Origin.OWNER_SAID if owner else Origin.BUTLER_DRAFTED


class FakeWebReader:
    """假读网页器：网址 → 预设的观测或拒绝。"""

    def __init__(self, pages: Mapping[str, Observation | WebReadRefused], *,
                 gate: Gate | None = None, switch: SearchSwitch | None = None) -> None:
        """``switch`` 为空当作开着；``gate`` 为空不过闸。"""
        self._pages = dict(pages)
        self._gate = gate
        self._switch = switch
        self.reads: list[str] = []

    async def read(self, scope: Scope, url: str, *, purpose: UsagePurpose,
                   labels: Sequence[Label] | None = None) -> Observation:
        """按模块说明的顺序读一次。"""
        if self._switch is not None and not await self._switch.is_on(scope):
            raise WebReadRefused("off")
        check_url(url)
        decision_id = await self._admit(scope, url, purpose, labels)
        try:
            found = self._lookup(url)
        except WebReadRefused:
            await self._record(scope, decision_id, "failed")
            raise
        await self._record(scope, decision_id, "done")
        return found

    def _lookup(self, url: str) -> Observation:
        """查预设的页面；查不到 404，预设的是拒绝就抛它。"""
        self.reads.append(url)
        page = self._pages.get(url)
        if page is None:
            raise WebReadRefused("http_error", http_status=404)
        if isinstance(page, WebReadRefused):
            raise page
        return page

    async def _admit(self, scope: Scope, url: str, purpose: UsagePurpose,
                     labels: Sequence[Label] | None) -> str | None:
        """过闸；没给闸门交回 ``None``，不放行抛 ``gate_denied``。"""
        if self._gate is None:
            return None
        input_labels = () if labels is None else tuple(labels)
        host = urlsplit(url).hostname or ""
        decision = await self._gate.decide(GateRequest(
            scope=scope, effect=EffectClass.SEARCH, action="web.read", target=None,
            input_labels=input_labels, origin=_origin(scope, input_labels),
            summary=f"读网页（{host}）", change="none", purpose=purpose))
        if decision.verdict != "allow":
            raise WebReadRefused("gate_denied", message=decision.reason)
        return decision.decision_id

    async def _record(self, scope: Scope, decision_id: str | None,
                      outcome: Literal["done", "failed"]) -> None:
        """放行过的判定记下结果。"""
        if self._gate is None or decision_id is None:
            return
        await self._gate.record(scope, decision_id, outcome=outcome, receipt_ref=None)
