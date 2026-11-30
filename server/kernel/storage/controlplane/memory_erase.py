"""内存控制面的「删一个租户」：在各存储的内存结构里删掉属于这个租户的条目。

内存版的 21 个子存储各自用字典、列表、集合存数据，约定（各内存实现都照此写）是：

- 字典的键是租户 id，或以租户 id 打头的元组；或者值本身带 ``tenant_id``（记录对象或字典）；
- 列表里的记录带 ``tenant_id``；
- 集合里放以租户 id 打头的元组。

``scrub_tenant`` 按这三条在每个存储对象的属性（只看容器，递归进容器里的容器，不改记录对象本身）
里删掉这个租户的条目。新加的内存子存储若不按这个约定存，``tests/server/test_controlplane_contract.py``
里「删后整张对象图里找不到这个租户」的用例会报出来。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _key_owned(key: Any, tenant_id: str) -> bool:
    """键属于这个租户：就是租户 id，或以它打头的元组。"""
    if isinstance(key, tuple):
        return bool(key) and key[0] == tenant_id
    return isinstance(key, str) and key == tenant_id


def _value_owned(value: Any, tenant_id: str) -> bool:
    """值属于这个租户：记录对象或字典带的 ``tenant_id`` 是它。"""
    if isinstance(value, Mapping):
        return value.get("tenant_id") == tenant_id
    return getattr(value, "tenant_id", None) == tenant_id


class _Scrubber:
    """一次清理：记下走过的容器，防止环。"""

    def __init__(self, tenant_id: str) -> None:
        """要删的租户。"""
        self.tenant_id = tenant_id
        self._seen: set[int] = set()

    def walk(self, value: Any) -> None:
        """容器才处理；记录对象等其他值原样不动。"""
        if not isinstance(value, dict | list | set) or id(value) in self._seen:
            return
        self._seen.add(id(value))
        if isinstance(value, dict):
            self._dict(value)
        elif isinstance(value, list):
            value[:] = [item for item in value if not _value_owned(item, self.tenant_id)]
            for item in value:
                self.walk(item)
        else:
            for item in [i for i in value if _key_owned(i, self.tenant_id)]:
                value.discard(item)

    def _dict(self, table: dict[Any, Any]) -> None:
        """删掉属于租户的键；其余的值往里递归。"""
        for key in list(table):
            item = table[key]
            if _key_owned(key, self.tenant_id) or _value_owned(item, self.tenant_id):
                del table[key]
            else:
                self.walk(item)


def scrub_tenant(stores: list[object], tenant_id: str) -> None:
    """在每个存储对象的属性里删掉这个租户的条目。"""
    scrubber = _Scrubber(tenant_id)
    for store in stores:
        for attribute in vars(store).values():
            scrubber.walk(attribute)
