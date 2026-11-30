"""事件类型登记：每种事件一个 pydantic 模型，``EventAppender.append`` 按它校验 payload。

各上下文在自己的 ``events.py`` 里用 ``@event_type("agenda.TodoCreated")`` 装饰模型；导入该模块
即登记。登记表是进程级的：同一个名字只能对应一个模型（同一个模型重复登记无妨，换模型抛错）。

落库的 payload 是模型的 JSON 形状（``model_dump(mode="json", by_alias=True)``）：缺省值补齐、
宽松输入按模型规整，读的一方用 ``registered(type).model_validate(envelope.payload)`` 还原，
所以模型的序列化别名不能与校验别名不同（否则存下的形状读不回来）。事件是跨线契约，payload 的每个
字段都要经模型校验：登记时要求 ``model_config = ConfigDict(extra="forbid")``，否则抛 ``TypeError``
（默认的 ``"ignore"`` 会悄悄丢掉多余字段，``"allow"`` 会让没校验过的字段落库）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.kernel.events.envelope import check_event_type

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from pydantic import BaseModel

_REGISTRY: dict[str, type[BaseModel]] = {}
"""事件名 → 模型。"""


class UnknownEventType(ValueError):  # noqa: N818 —— 名字由计划定
    """事件名没有登记（多半是拼错了，或定义事件的 ``events.py`` 没被导入）。"""


def event_type[M: BaseModel](name: str) -> Callable[[type[M]], type[M]]:
    """装饰器：把 pydantic 模型登记为事件 ``name`` 的 payload 模型。

    名字不合 ``<上下文>.<事件名>`` 抛 ``ValueError``；同名已登记为别的模型抛 ``ValueError``；
    模型的 ``extra`` 不是 ``"forbid"`` 抛 ``TypeError``。
    """
    check_event_type(name)

    def register(model: type[M]) -> type[M]:
        """登记并原样返回模型。"""
        extra = model.model_config.get("extra")
        if extra != "forbid":
            raise TypeError(
                f"事件 {name!r} 的模型 {model.__module__}.{model.__qualname__} 的 extra 是 "
                f"{extra!r}：事件 payload 的每个字段都要经模型校验，请在模型里写 "
                "model_config = ConfigDict(extra=\"forbid\")")
        existing = _REGISTRY.get(name)
        if existing is not None and existing is not model:
            raise ValueError(
                f"事件 {name!r} 已登记为 {existing.__module__}.{existing.__qualname__}，"
                f"不能再登记为 {model.__module__}.{model.__qualname__}")
        _REGISTRY[name] = model
        return model

    return register


def registered(name: str) -> type[BaseModel]:
    """查事件 ``name`` 的模型；没登记抛 ``UnknownEventType``。"""
    model = _REGISTRY.get(name)
    if model is None:
        raise UnknownEventType(f"事件 {name!r} 没有登记：先导入定义它的 events.py")
    return model


def validate_payload(name: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """按登记的模型校验 payload，返回要落库的 JSON 形状。

    名字不合规抛 ``ValueError``，没登记抛 ``UnknownEventType``，不合模型抛
    ``pydantic.ValidationError``。
    """
    check_event_type(name)
    model = registered(name)
    return model.model_validate(dict(payload)).model_dump(mode="json", by_alias=True)
