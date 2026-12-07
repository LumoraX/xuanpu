"""「主人说的」的戳：命令总线盖、闸门验（W3-0 契约稿第 3.1、3.4 节；开工前评审 R3）。

R10 让 ``owner_said`` 直接放行对外，所以闸门不信请求里的 ``origin``：执行者不是主人本人却声称
``OWNER_SAID`` 的，只有「执行者是管家、``owner_seal`` 由同一把 ``SealKey`` 对这份请求算出」才算
核过。命令总线用 ``OwnerWords.vouch`` 核过、请求拼齐之后，最后一步盖戳；闸门判定前调
``screen_owner_said`` 验戳，验不过就自己降级成 ``BUTLER_DRAFTED``，并把原来声称的记进
``claimed_origin``。

戳是 ``HMAC-SHA256(钥匙, seal_digest(请求))``：摘要覆盖除 ``owner_seal`` 外的整份请求（含作用域、
``facts`` 的全部字段、标签、幂等键、暂存号、久不回打算），改了对方、内容、动作、作用域任何一处
都验不过，也挪不到别的请求上。钥匙只在进程里：组合根造一把，只交给命令总线与闸门两处，不进端口表、
不落库、不进日志与配置；戳本身也不落库、不进事件与留痕。

本模块只依赖标准库与 ``server.kernel.gate.ports``；``owner_actor`` 定义在这里，由
``server.kernel.gate.policy`` 转出（判定表 R10 与验戳用同一个判断）。

第三版（W4-0 契约稿第 4.1 节）：``owner_actor(..., allow_org_admin=True)`` 还认经 ``ScopeIssuer`` 签发的
组织管理员作用域；``is_cross_compartment`` 算这次动作是否把别的隔间的数据带过去（判定表 R14 用）。
摘要不编码 ``owner_seal`` 与 ``seat_seal`` 两枚戳：戳盖在摘要上，不能覆盖自己。
"""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import json
import secrets
from collections.abc import Mapping
from datetime import UTC, datetime
from enum import Enum
from typing import TYPE_CHECKING

from server.kernel.gate.ports import EffectClass, GateRequest, Origin, OwnerSaidSeal

if TYPE_CHECKING:
    from server.kernel.scope import Compartment

_KEY_BYTES = 32
"""钥匙长度：32 字节随机数。"""

_SEAL_FIELDS = frozenset({"owner_seal", "seat_seal"})
"""摘要里不编码的字段：两枚戳本身（「主人说的」戳与第三版的席位验收章）。"""


def owner_actor(request: GateRequest, *, allow_org_admin: bool = False) -> bool:
    """执行者是不是主人本人。

    ``allow_org_admin=False``（第一、二版）：``actor.kind == "owner"`` 且 ``actor.id == scope.owner_id``。
    ``allow_org_admin=True``（第三版）：``actor.kind == "owner"`` 且 ``actor.id`` 非空——``Scope.as_actor``
    造不出 ``owner`` 执行者，拿到它的唯一途径是 ``ScopeIssuer.owner`` 或 ``ScopeIssuer.org_admin``，
    所以组织作用域里 id 是管理员个人 ``owner_id`` 的也算。
    """
    actor = request.scope.actor
    if actor.kind != "owner":
        return False
    if allow_org_admin:
        return bool(actor.id)
    return actor.id == request.scope.owner_id


def is_cross_compartment(request: GateRequest) -> tuple[bool, tuple[Compartment, ...]]:
    """这次动作是否跨隔间，以及数据来自哪些别的隔间。

    目标隔间 ``dest = request.target_compartment or request.scope.compartment``；收集
    ``input_labels`` 与 ``facts.carried_labels`` 里 ``label.compartment != dest`` 的隔间（去重、保序），
    非空即算跨隔间。
    """
    dest = request.target_compartment or request.scope.compartment
    labels = request.input_labels
    if request.facts is not None:
        labels = labels + request.facts.carried_labels
    sources: list[Compartment] = []
    for label in labels:
        if label.compartment != dest and label.compartment not in sources:
            sources.append(label.compartment)
    return bool(sources), tuple(sources)


def _stamp(value: datetime) -> str:
    """时间换成 UTC 后编码成微秒精度的 ISO 字串；同一时刻的不同时区表示编码相同。

    Raises:
        ValueError: 不带时区的时间（分不清是哪个时刻，不能进摘要）。
    """
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"盖戳的请求里有不带时区的时间：{value.isoformat()}")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _canon_collection(value: object) -> object:
    """编码元组、列表、集合与映射；不是这几种交回 ``NotImplemented``。"""
    if isinstance(value, (tuple, list)):
        return [_canon(item) for item in value]
    if isinstance(value, (frozenset, set)):
        # 集合没有顺序：按各元素的规范编码排序，保证同一集合编码唯一
        items = [_canon(item) for item in value]
        return sorted(items, key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False))
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise TypeError("盖戳的请求里有键不是字符串的映射，编码不唯一")
        return {key: _canon(item) for key, item in value.items()}
    return NotImplemented


def _canon(value: object) -> object:
    """把请求里的值换成只含 JSON 原生类型的规范形式。

    枚举取值，时间换成 UTC 微秒 ISO，dataclass 按字段名展开（嵌套的照样展开），元组、列表保持顺序，
    集合排序成列表。不认识的类型抛错，不猜（猜错了两边编码不一致，戳就成了摆设）。

    Raises:
        ValueError: 不带时区的时间。
        TypeError: 不认识的类型，或键不是字符串的映射。
    """
    if isinstance(value, Enum):
        return _canon(value.value)
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, datetime):
        return _stamp(value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _canon(getattr(value, f.name)) for f in dataclasses.fields(value)}
    collection = _canon_collection(value)
    if collection is NotImplemented:
        raise TypeError(f"盖戳的请求里有不认识的类型：{type(value).__name__}")
    return collection


def seal_digest(request: GateRequest) -> bytes:
    """请求除 ``owner_seal``、``seat_seal`` 外全部字段的规范 JSON 编码（UTF-8 字节）。

    ``json.dumps(sort_keys=True, ensure_ascii=False, separators=(",", ":"))``；嵌套的作用域、
    ``facts``、标签一并展开。字段是按 ``GateRequest`` 的定义逐个取的，以后加的字段自动进摘要。

    Raises:
        ValueError: 请求里有不带时区的时间。
        TypeError: 请求里有不认识的类型。
    """
    body = {f.name: _canon(getattr(request, f.name))
            for f in dataclasses.fields(request) if f.name not in _SEAL_FIELDS}
    text = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return text.encode("utf-8")


class SealKey:
    """进程内的盖戳钥匙：构造时 ``secrets.token_bytes(32)``，不出进程、不落库、不进日志与配置。"""

    __slots__ = ("_key",)

    def __init__(self) -> None:
        """造一把新钥匙；同一进程里组合根只造一把，交给命令总线与闸门。"""
        self._key = secrets.token_bytes(_KEY_BYTES)

    def __repr__(self) -> str:
        """不在任何表示里露出钥匙。"""
        return "SealKey(<hidden>)"

    def _mac(self, request: GateRequest) -> bytes:
        """``HMAC-SHA256(钥匙, seal_digest(request))``。"""
        return hmac.new(self._key, seal_digest(request), hashlib.sha256).digest()

    def _seat_mac(self, request: GateRequest) -> bytes:
        """席位验收章的 MAC：加独立域前缀 ``b"seat\\x00"``，与 ``owner_seal`` 隔离，不能互相冒充。"""
        return hmac.new(self._key, b"seat\x00" + seal_digest(request), hashlib.sha256).digest()

    def seal(self, request: GateRequest) -> OwnerSaidSeal:
        """给这份请求盖戳；请求之后任何字段（除戳外）改了，戳就验不过。"""
        return OwnerSaidSeal(mac=self._mac(request))

    def verify(self, request: GateRequest) -> bool:
        """``owner_seal`` 非空、是字节，且与这把钥匙对这份请求算出的戳常数时间比较相等。"""
        seal = request.owner_seal
        if seal is None or not isinstance(seal.mac, bytes):
            return False
        return hmac.compare_digest(seal.mac, self._mac(request))

    def seal_seat(self, request: GateRequest) -> OwnerSaidSeal:
        """给组织审批席位验收后的请求盖章（第三版 R15）。"""
        return OwnerSaidSeal(mac=self._seat_mac(request))

    def verify_seat(self, request: GateRequest) -> bool:
        """``seat_seal`` 非空、是字节，且与这把钥匙对这份请求算出的席位章常数时间比较相等。"""
        seal = request.seat_seal
        if seal is None or not isinstance(seal.mac, bytes):
            return False
        return hmac.compare_digest(seal.mac, self._seat_mac(request))


def _verifies(key: SealKey, request: GateRequest) -> bool:
    """验戳；请求编码不出摘要时按验不过算。

    编码出错（不带时区的时间、孤立代理字符、不认识的类型）说明这份请求不可能是命令总线盖过戳的
    ——总线盖戳时 ``seal`` 对同样的输入会抛错、盖不出来。所以这里交回假、由调用方降级成管家拟的，
    这是验戳规则的结论，不是吞错；``seal`` 本身遇到这类输入照常抛。
    """
    try:
        return key.verify(request)
    except (ValueError, TypeError):  # UnicodeEncodeError 是 ValueError 的子类
        return False


def _verifies_seat(key: SealKey, request: GateRequest) -> bool:
    """验席位验收章；请求编码不出摘要时按验不过算。"""
    try:
        return key.verify_seat(request)
    except (ValueError, TypeError):
        return False


def screen_owner_said(request: GateRequest, key: SealKey | None, *,
                      allow_org_admin: bool = False) -> tuple[GateRequest, bool]:
    """闸门判定前验「主人说的」：交回之后要用的请求，以及它算不算核过（``PolicyContext.vouched``）。

    ``origin == OWNER_SAID`` 且执行者不是主人本人时：只有「执行者是管家、``key`` 非空、
    ``key.verify(request)``」才原样交回并交回真；否则改成 ``BUTLER_DRAFTED``、``claimed_origin``
    记 ``OWNER_SAID``（已有则不动）、``owner_seal`` 清空，交回假。其余请求原样交回、交回假。
    ``allow_org_admin=True``（第三版）时，经 ``ScopeIssuer.org_admin`` 签发的组织管理员也算主人本人。
    """
    if request.origin != Origin.OWNER_SAID or owner_actor(request, allow_org_admin=allow_org_admin):
        return request, False
    if request.scope.actor.kind == "butler" and key is not None and _verifies(key, request):
        return request, True
    demoted = dataclasses.replace(
        request, origin=Origin.BUTLER_DRAFTED,
        claimed_origin=request.claimed_origin or Origin.OWNER_SAID, owner_seal=None)
    return demoted, False


def screen_seat_seal(request: GateRequest, key: SealKey | None) -> tuple[GateRequest, bool]:
    """第三版闸门判定前验席位验收章：交回清掉 ``seat_seal`` 的请求与是否验过（``PolicyContext.seat_vouched``）。

    只有 ``APPROVAL`` 效应、执行者是管家、``key`` 非空且 ``key.verify_seat(request)`` 为真时交回真；
    无论过不过都清掉 ``seat_seal``，避免戳流进端口、文档、事件或留痕。
    """
    vouched = (
        request.effect == EffectClass.APPROVAL
        and request.scope.actor.kind == "butler"
        and key is not None
        and _verifies_seat(key, request)
    )
    cleaned = request if request.seat_seal is None else dataclasses.replace(request, seat_seal=None)
    return cleaned, vouched


__all__ = ["SealKey", "is_cross_compartment", "owner_actor", "screen_owner_said",
           "screen_seat_seal", "seal_digest"]
