"""存储契约里关于 JSON 值的两条用例（``server/kernel/storage/ports.py`` 约定 5、10）。

``StorageContract`` 继承本类，所以三份存储都跑；单放一个文件是为了让 ``storage_suite.py`` 不超长。
用到 ``StorageContract`` 的 ``new_storage``。本模块不以 ``test_`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.scope import OWNER_LABEL
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.storage.ports import Storage

A = scope_for("own_a")


async def _ids(storage: Storage, where: dict[str, Any]) -> list[str]:
    """按条件查集合 ``c``，只取 id。"""
    page = await storage.documents.query(A, "c", where=where)
    return [doc.id for doc in page.items]


class StorageValueCases:
    """约定 5（数组、对象字段不满足任何条件）与约定 10（不允许 NaN/Infinity）。"""

    async def new_storage(self) -> Storage:
        """由 ``StorageContract`` 提供。"""
        raise NotImplementedError

    @pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
    async def test_nan_and_infinity_rejected_on_write(self, bad: float) -> None:
        """body 里有 NaN / Infinity（顶层或嵌套）：写入时就抛 ValueError，事务回滚、什么都不落。"""
        storage = await self.new_storage()
        for body in ({"v": bad}, {"nested": {"list": [1, bad]}}):
            with pytest.raises(ValueError):
                async with storage.unit_of_work(A) as uow:
                    await uow.documents.put(A, "c", "x", body, label=OWNER_LABEL,
                                            expected_version=None)
            assert await storage.documents.get(A, "c", "x") is None

    async def test_array_and_object_values_match_no_condition(self) -> None:
        """字段值是数组或对象的文档不满足任何条件：相等、$in、比较、等于 null 都不命中。"""
        storage = await self.new_storage()
        async with storage.unit_of_work(A) as uow:
            for id_, value in (("arr", [1]), ("obj", {"a": 1}), ("empty", []), ("num", 1)):
                await uow.documents.put(A, "c", id_, {"v": value}, label=OWNER_LABEL,
                                        expected_version=None)
        assert await _ids(storage, {"v": 1}) == ["num"]
        assert await _ids(storage, {"v": {"$in": [1, 2]}}) == ["num"]
        assert await _ids(storage, {"v": {"$gte": 0}}) == ["num"]
        assert await _ids(storage, {"v": {"$lt": 9}}) == ["num"]
        assert await _ids(storage, {"v": None}) == []
        assert await _ids(storage, {"v": {"$gt": "a"}}) == []
