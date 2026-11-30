"""``VaultApi`` 的契约（规范第 7.7 节）：假实现与 L9 的真实现都过同一套。

用法：继承 ``VaultContract``，实现 ``make_vault()``。
本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.kernel.errors import NotFoundError
from server.kernel.scope import OWNER_LABEL
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.contexts.vault.api import VaultApi

A = scope_for("own_a")
B = scope_for("own_b")


class VaultContract:
    """``VaultApi`` 的契约用例。"""

    def make_vault(self) -> VaultApi:
        """造一个空的资料库实现。"""
        raise NotImplementedError

    @pytest.fixture(autouse=True)
    def _env(self) -> None:
        """每条用例一个新实现。"""
        self.vault = self.make_vault()

    async def test_store_with_file_id_adds_version(self) -> None:
        """给 file_id 加新版本，不给就新建；旧版本仍可取；list 按事项过滤、只给最新版。"""
        v1 = await self.vault.store(A, "a.txt", b"one", "text/plain", label=OWNER_LABEL,
                                    matter_id="m1")
        v2 = await self.vault.store(A, "a.txt", b"three", "text/plain", label=OWNER_LABEL,
                                    file_id=v1.id)
        other = await self.vault.store(A, "b.txt", b"x", "text/plain", label=OWNER_LABEL)
        assert (v1.version, v2.version, v2.id, other.id != v1.id) == (1, 2, v1.id, True)
        assert (v2.size, v2.content_type) == (5, "text/plain")
        assert [r.version for r in await self.vault.versions(A, v1.id)] == [1, 2]
        latest = await self.vault.get(A, v1.id)
        assert (latest.data, latest.ref.version) == (b"three", 2)
        old = await self.vault.get(A, v1.id, version=1)
        assert (old.data, old.ref.version) == (b"one", 1)
        assert [(r.id, r.version) for r in await self.vault.list(A, "m1")] == [(v1.id, 2)]

    async def test_unknown_file_or_version(self) -> None:
        """不存在的文件与版本抛 NotFoundError。"""
        ref = await self.vault.store(A, "a", b"x", "text/plain", label=OWNER_LABEL)
        with pytest.raises(NotFoundError):
            await self.vault.get(A, "nope")
        with pytest.raises(NotFoundError):
            await self.vault.get(A, ref.id, version=9)

    async def test_isolates_owners(self) -> None:
        """主人 B 取不到主人 A 的文件，也不能给它加版本。"""
        ref = await self.vault.store(A, "a", b"x", "text/plain", label=OWNER_LABEL)
        assert await self.vault.list(B) == []
        with pytest.raises(NotFoundError):
            await self.vault.get(B, ref.id)
        with pytest.raises(NotFoundError):
            await self.vault.versions(B, ref.id)
        with pytest.raises(NotFoundError):
            await self.vault.store(B, "a", b"y", "text/plain", label=OWNER_LABEL, file_id=ref.id)
