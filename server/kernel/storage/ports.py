"""存储端口：通用文档存储、二进制对象、全文检索与事务。

所有读写按 ``scope.owner_id`` 隔离：查不到别的主人的数据，即使知道 ``id``。写必须经
``Storage.unit_of_work``，文档改动与它的事件同一个事务提交。实现有内存、SQLite、Postgres
三份，共用 ``tests/contracts/storage_suite.py`` 的契约测试。

规范之外补的约定（三份实现一致，``tests/contracts/storage_suite.py`` 逐条有用例）：

1. 隔离到主人：文档的唯一键是（主人，集合，id），索引是（主人，命名空间，id），对象是（主人，key）。
   两位主人可以用同一个 id / key 各存各的，互不影响，也不因唯一约束泄露对方的存在。
2. 带 ``expected_version`` 去改或删一条（本主人名下）不存在的文档抛 ``NotFound``；别的主人的
   同 id 文档一律当作不存在，所以是 ``NotFound`` 而不是 ``VersionConflict``。
3. ``where`` 里的 ``"id"`` 指文档 id；其余字段是 ``body`` 的顶层字段（标识符形状，不支持嵌套路径）；
   规范以外的操作符、嵌套字段、形状不对的比较值抛 ``ValueError``。
4. JSON null 等同缺失：``{"f": None}`` 匹配缺失或为 null 的字段；字段缺失或为 null 时不满足
   任何其他条件（Postgres 要把 jsonb 的 ``null`` 当 SQL NULL，即 ``NULLIF(body->'f', 'null')``）。
5. 按 JSON 值比较，不按文本比较：只有同一种 JSON 类型的值之间才相等或可比；布尔不是数字
   （``true`` 不等于 ``1``），字符串不和数字比（``"2"`` 不大于 ``1``）；整数与小数同属数字。
   字段值是数组或对象时不满足任何条件。
6. 排序字段缺失或为 null 的文档视为最大（正序在最后，倒序在最前）；同值总按文档 id 正序定序
   （倒序时是 ``ORDER BY v DESC, id ASC``）。满足 ``where`` 的文档里，排序字段的值（不算缺失与
   null）不是同一种 JSON 标量时抛 ``ValueError``。
7. ``Page.next_after`` 是不透明游标（格式见 ``server.kernel.storage.query``），恰好翻完时为
   ``None``；游标坏了或与本次 ``order_by`` 不符抛 ``ValueError``。
8. ``BlobStore.get`` / ``delete`` 对象不存在抛 ``NotFound``；``TextIndex.remove`` 条目不存在是
   空操作（索引是派生数据，事件处理器要能重复执行）。
9. ``TextIndex.search`` 只搜正文 ``text``，不搜 ``fields``；不分大小写；按空白切词，每个词都要
   命中；空查询抛 ``ValueError``。
10. ``body`` 与事件 ``payload`` 必须能 JSON 序列化（不允许 NaN/Infinity），否则写入时就报错；
    读出来的是副本，改它不影响存着的。
11. 写必须经 ``unit_of_work``：直接调 ``Storage.documents.put`` / ``delete`` 抛 ``RuntimeError``；
    事务里只能用事务主人的作用域，换了主人抛 ``ValueError``；事务里读得到本事务没提交的写，
    事务外在提交前读不到。
12. 版本冲突不丢更新：并发事务读改写同一条文档，要么被串行，要么在写或提交时抛
    ``VersionConflict``（整个事务回滚，事件也不落）。
13. ``on_commit`` 只在本次提交至少落了一条事件时回调（主人，本次最大 seq）；回滚与没有事件的
    提交不回调。``seq`` 提交时按主人分配、从 1 起连续，回滚不占号。
14. 事务里（包括事务里派生的子任务）的索引与对象写属于这个事务：提交后可见，回滚则作废；
    事务外的索引与对象写立刻生效。对象的读以元数据为准，事务里读得到本事务没提交的对象改动，
    索引检索只看已提交的。同一上下文里事务开着时再开 ``unit_of_work`` 抛 ``RuntimeError``。
    事务里用别的主人的作用域写索引或对象（``upsert`` / ``remove`` / ``put`` / ``delete``）抛
    ``ValueError``，与第 11 条的文档写一致。并入事务的任务的写在事务结束时还没做完（跨过了
    提交或回滚）：SQLite 与 Postgres 抛 ``RuntimeError("事务已结束…")``，这次写不生效，也不落进
    别的事务；内存实现的索引与对象写中间没有 ``await``，不会跨过事务结束。事务结束之后才发起的写
    按「事务外」处理，三种实现都立刻生效。事务里的对象写被取消（含调用方吞掉取消、事务照常提交）
    时，已提交的元数据行仍总指向存在的文件。Postgres 另有一条：事务里任何一条语句在库里失败，
    整个事务就已中止，之后的语句与提交都抛 ``RuntimeError``（不会假装提交成功）；预期之内的结果
    （已存在、版本不符、不存在、含 NUL 的值）都在发给库之前或不靠库报错来判定，不会中止事务。
15. 事件：``append`` 当场按 ``server.kernel.events.registry`` 登记的模型校验——名字不合形状抛
    ``ValueError``，没登记抛 ``UnknownEventType``，payload 不合模型抛 ``pydantic.ValidationError``；
    异常从 ``async with`` 块里抛出，整个事务回滚。事件 payload 模型必须设
    ``model_config = ConfigDict(extra="forbid")``（否则登记时抛 ``TypeError``）；payload 按
    ``model_dump(mode="json", by_alias=True)`` 落库（缺省值补齐），且必须能经 ``model_validate``
    原样读回（不得用与校验别名不同的 ``serialization_alias``）。
    三份存储都实现 ``EventReader.read``：只读事务主人自己的已提交事件；``types`` 必须是字符串的
    集合，直接传字符串抛 ``TypeError``，空集合返回空列表。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from server.kernel.errors import ConflictError, NotFoundError

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Mapping
    from datetime import datetime

    from server.kernel.events.envelope import EventAppender
    from server.kernel.scope import Label, OwnerId, Scope


class VersionConflict(ConflictError):  # noqa: N818 —— 名字由规范定
    """乐观锁冲突：新建时已存在，或版本号与存着的不符。"""

    code = "version_conflict"


class NotFound(NotFoundError):  # noqa: N818 —— 名字由规范定
    """要改、删或读的东西在这位主人名下不存在（别的主人的同样报这个，不泄露存在与否）。"""


@dataclass(frozen=True)
class Document:
    """一条文档。"""

    collection: str
    id: str
    version: int
    body: dict[str, Any]
    label: Label
    updated_at: datetime


@dataclass(frozen=True)
class Page[T]:
    """一页查询结果；``next_after`` 传回 ``query(after=...)`` 取下一页，没有下一页时为 None。"""

    items: list[T]
    next_after: str | None


@dataclass(frozen=True)
class Hit:
    """一条检索命中。"""

    id: str
    score: float
    fields: dict[str, str]


@dataclass(frozen=True)
class BlobRef:
    """二进制对象的引用。"""

    key: str
    size: int
    content_type: str


class DocumentStore(Protocol):
    """通用文档存储。"""

    async def get(self, scope: Scope, collection: str, id: str) -> Document | None:
        """按 id 读一条；不存在（或属于别的主人）返回 None。"""
        ...

    async def put(self, scope: Scope, collection: str, id: str, body: dict[str, Any], *,
                  label: Label, expected_version: int | None) -> Document:
        """新建或改写。expected_version=None 表示新建，已存在抛 VersionConflict；否则版本不符抛。"""
        ...

    async def delete(self, scope: Scope, collection: str, id: str, *,
                     expected_version: int) -> None:
        """真删；版本不符抛 VersionConflict，不存在抛 NotFound。"""
        ...

    async def query(self, scope: Scope, collection: str, *,
                    where: Mapping[str, Any] | None = None, order_by: str | None = None,
                    limit: int = 100, after: str | None = None) -> Page[Document]:
        """按条件查一页。

        where 只支持顶层字段相等与 ``{"$in": [...]}``、``{"$lt"/"$lte"/"$gt"/"$gte": ...}``；
        order_by 是顶层字段名，前面加 "-" 表示倒序。
        """
        ...


class BlobStore(Protocol):
    """二进制对象存储。"""

    async def put(self, scope: Scope, key: str, data: bytes, *, content_type: str,
                  label: Label) -> BlobRef:
        """存一个对象；同一主人同名覆盖。"""
        ...

    async def get(self, scope: Scope, ref: BlobRef) -> bytes:
        """读一个对象；不存在抛 NotFound。"""
        ...

    async def delete(self, scope: Scope, ref: BlobRef) -> None:
        """删一个对象；不存在抛 NotFound。"""
        ...


class TextIndex(Protocol):
    """全文检索；第一版用于搜以前的对话与记忆。"""

    async def upsert(self, scope: Scope, namespace: str, id: str, text: str, *,
                     fields: Mapping[str, str]) -> None:
        """建或替换一条索引。"""
        ...

    async def search(self, scope: Scope, namespace: str, query: str, *,
                     limit: int = 20) -> list[Hit]:
        """检索，按相关度从高到低。"""
        ...

    async def remove(self, scope: Scope, namespace: str, id: str) -> None:
        """删一条索引；不存在是空操作。"""
        ...


class UnitOfWork(Protocol):
    """一个事务：文档改动与它的事件一起提交。"""

    documents: DocumentStore
    events: EventAppender

    async def __aenter__(self) -> UnitOfWork:
        """开始事务。"""
        ...

    async def __aexit__(self, *exc: object) -> None:
        """无异常提交，有异常回滚。"""
        ...


class Storage(Protocol):
    """存储底座：事务、只读文档查询、二进制对象、全文检索。"""

    documents: DocumentStore
    blobs: BlobStore
    index: TextIndex

    def unit_of_work(self, scope: Scope) -> UnitOfWork:
        """开一个事务；写必须经它。"""
        ...

    def owners(self) -> AsyncIterator[OwnerId]:
        """只给内核用：有数据（文档或事件）的主人。启动时重建定时器、分发对账用。"""
        ...

    def on_commit(self, listener: Callable[[OwnerId, int], None]) -> None:
        """登记提交回调：带事件的事务提交后在进程内回调（主人，本次最大 seq）；只是提示。"""
        ...


@dataclass(frozen=True)
class StoredBlob:
    """清单里的一个对象：引用与标签。"""

    ref: BlobRef
    label: Label


class OwnerInventory(Protocol):
    """一位主人在存储里有什么：只给导出与注销（``server.kernel.export.DocumentExportable``）用。

    三份存储都实现；业务代码不用它（按集合查文档走 ``DocumentStore``）。
    """

    async def collections(self, scope: Scope) -> list[str]:
        """有文档的集合，按名字（码位序）升序。"""
        ...

    async def index_entries(self, scope: Scope) -> list[tuple[str, str]]:
        """全部索引条目（命名空间，id），升序。"""
        ...

    async def stored_blobs(self, scope: Scope) -> list[StoredBlob]:
        """全部对象，按 key 升序。"""
        ...

    async def erase_events(self, scope: Scope) -> None:
        """删掉这位主人的全部事件与序号（注销用；之后再写从 1 起）。"""
        ...
