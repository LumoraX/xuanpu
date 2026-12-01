"""给 taifeng 引擎用的计量客户端：造出的每个流都过预算、闸门与计量（规范第 5.3 节）。

``OwnerMeteredClients`` 是 ``MeteredModelClients`` 的真实现，把每次 ``stream`` 委托给
``OwnerModelGateway.metered_stream``。``input_labels`` 里有 ``sensitivity="secret"`` 时，每次
``stream`` 都在问预算、过闸、调用供应商之前就抛 ``SecretInputRefused``：什么都不发，也不记用量
（W0b 第 7.2 节）。客户端不声明 ``capabilities``（taifeng 按纯文本处理）：
造客户端时还不知道主人配的是哪家服务商。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.models.providers import TIERS

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import taifeng

    from server.kernel.models.gateway import OwnerModelGateway
    from server.kernel.models.ports import MeteredModelClients, UsagePurpose
    from server.kernel.scope import Label, Scope


class _MeteredSession:
    """一次会话：``stream`` 委托网关；进出会话不做 IO。"""

    def __init__(self, gateway: OwnerModelGateway, scope: Scope, tier: str,
                 purpose: UsagePurpose, commission_id: str | None,
                 labels: tuple[Label, ...], cancel: taifeng.CancellationToken) -> None:
        """记下这次会话的上下文。"""
        self._gateway = gateway
        self._scope = scope
        self._tier = tier
        self._purpose = purpose
        self._commission_id = commission_id
        self._labels = labels
        self._cancel = cancel

    async def __aenter__(self) -> _MeteredSession:
        """进入会话（不做 IO）。"""
        return self

    async def __aexit__(self, *exc: object) -> None:
        """退出会话；没有要释放的资源。"""

    def stream(self, request: taifeng.ApiRequest) -> AsyncIterator[taifeng.ResponseEvent]:
        """过预算、闸门与计量后逐条交出模型事件；secret 输入在最前面就拒。"""
        return self._gateway.metered_stream(
            self._scope, request, tier=self._tier, purpose=self._purpose,
            commission_id=self._commission_id, labels=self._labels, cancel=self._cancel)


class _MeteredClient:
    """一位主人、一个档位、一种用途的客户端。"""

    def __init__(self, gateway: OwnerModelGateway, scope: Scope, tier: str,
                 purpose: UsagePurpose, commission_id: str | None,
                 labels: tuple[Label, ...]) -> None:
        """记下造客户端时给定的上下文。"""
        self._gateway = gateway
        self._scope = scope
        self._tier = tier
        self._purpose = purpose
        self._commission_id = commission_id
        self._labels = labels

    def session(self, *, cancel: taifeng.CancellationToken,
                model: str | None = None) -> _MeteredSession:
        """开会话（不做 IO）；``model`` 是档位名就用它，否则用 ``client()`` 给的档位。"""
        tier = model if model in TIERS else self._tier
        return _MeteredSession(self._gateway, self._scope, tier, self._purpose,
                               self._commission_id, self._labels, cancel)


class OwnerMeteredClients:
    """``MeteredModelClients`` 的真实现：造出的客户端每个流都过预算、闸门与计量。

    造客户端时给的 ``input_labels`` 里有 ``sensitivity="secret"`` 的标签，则造出的客户端每次
    ``stream`` 都抛 ``SecretInputRefused``，且在问预算、过闸、调用供应商之前：什么都不发，
    也不记用量（W0b 第 7.2 节）。
    """

    def __init__(self, gateway: OwnerModelGateway) -> None:
        """
        Args:
            gateway: 做预算、闸门、出口与计量的主人模型网关。
        """
        self._gateway = gateway

    def client(self, scope: Scope, *, tier: str, purpose: UsagePurpose,
               commission_id: str | None = None,
               input_labels: tuple[Label, ...] = ()) -> taifeng.ModelClient:
        """造一个计量过的客户端；``tier`` 不在 ``TIERS`` 抛 ``ValueError``。

        ``input_labels`` 里有 ``sensitivity="secret"`` 的标签时，造出的客户端每次 ``stream``
        都在问预算、过闸、调用供应商之前就抛 ``SecretInputRefused``：什么都不发，也不记用量
        （W0b 第 7.2 节）。多出的 ``input_labels`` 是对冻结协议的加法。
        """
        if tier not in TIERS:
            raise ValueError(f"未知档位：{tier!r}，只能是 {TIERS}")
        return _MeteredClient(self._gateway, scope, tier, purpose, commission_id,
                              input_labels)


if TYPE_CHECKING:

    def _conforms(clients: OwnerMeteredClients) -> MeteredModelClients:
        """静态检查：满足 ``MeteredModelClients``。"""
        return clients


__all__ = ["OwnerMeteredClients"]
