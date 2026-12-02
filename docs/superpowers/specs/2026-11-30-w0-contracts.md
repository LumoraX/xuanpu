# W0b 契约与并行底座

> 属于[第一个版本总设计稿](2026-11-30-v1-program.md)的第 0 波。依据：[产品目标](../../product.md)、[目标架构第 2、3、7、10 节](../../target-architecture.md)、[ADR 0030](../../decisions/0030-owner-compartments-and-accounts.md)、[0033](../../decisions/0033-kernel-contexts-and-engineering.md)、[0035](../../decisions/0035-gates-labels-and-records.md)。日期 2026-11-30。
>
> 本线做完之后，第 1 波的 14 条线才开工；它们之间的全部依赖都经本文冻结的签名。**本文的签名在第 1 波里只能加，不能删改。**
>
> 2026-11-30 第二版：14 条线的设计稿写完后，各线第 8 节提出的契约变更（约 50 条，全是加法）已在冻结前并进本文；对应关系见第 12 节。各线设计稿与本文不一致时，以本文为准。

## 1. 范围

做：

- 第一版每条线都要用的类型与端口（`Protocol`）；
- 每个端口一份内存假实现（`tests/fakes/`）和一套契约测试（`tests/contracts/`）；
- 存储底座的三份真实现：通用文档存储与事件日志，内存、SQLite、Postgres 各一份，同一事务提交；
- 把公共热点文件改成「登记」形态：路由自动发现、命令行自动发现、组合根、按线分段的配置、按集合编号的迁移、控制面后端登记；
- 第一版开关 `product_v1.enabled`；
- import-linter 合约，先只报告；
- 第一版要用的依赖一次加好；`plugins/`、`evals/` 进打包与门禁。

不做：任何业务逻辑；替换任何旧路径；改旧的 `/v1/` 接口。

## 2. 作用域与标签

`server/kernel/scope.py`：

```python
OwnerId = NewType("OwnerId", str)          # "own_" + ULID


@dataclass(frozen=True)
class Compartment:
    """隔间：主人这边的一块。私人的，或某个组织的。"""
    kind: Literal["private", "realm"]
    realm_id: str | None = None             # kind="realm" 时必填

    @classmethod
    def private(cls) -> Compartment: ...


@dataclass(frozen=True)
class Actor:
    """谁在做：主人本人、管家、某位匠人、某个连接、系统。"""
    kind: Literal["owner", "butler", "artisan", "connection", "system"]
    id: str                                 # owner 时等于 owner_id；butler 固定 "butler"


@dataclass(frozen=True)
class Scope:
    """一次读写的作用域。没有它就调不了任何存储。"""
    owner_id: OwnerId
    compartment: Compartment
    actor: Actor

    def as_actor(self, actor: Actor) -> Scope: ...   # 同一主人、同一隔间，换执行者
        # 不能换成主人本人：actor.kind == "owner" 抛 ValueError


Trust = Literal["owner", "verified", "external", "inferred"]
Sensitivity = Literal["normal", "private", "secret"]


@dataclass(frozen=True)
class Label:
    """跟着数据走的标签。"""
    compartment: Compartment
    trust: Trust
    sensitivity: Sensitivity = "normal"


class ScopeIssuer(Protocol):
    """唯一能造 Scope 的地方（真实现归 L1）。"""
    async def owner(self, owner_id: OwnerId) -> Scope: ...              # actor=主人本人
    async def system(self, owner_id: OwnerId, *, actor_id: str) -> Scope: ...
        # actor.kind="system"，只给内核工作者与事件处理器用（到点、分发、投递），签发留痕
        # 主人不是 active 时两者都抛 OwnerInactive
```

规则：`Scope` 不可变；业务代码只能经 `ScopeIssuer` 或 `require_scope` 拿到 Scope；主人本人的作用域只能这样签发，`as_actor` 只用来把主人或系统的作用域换成管家、匠人、连接、系统，换成主人本人抛 `ValueError`（否则谁都能把自己抬成主人、绕过第 6 节的来源规则）；测试用 `tests/fakes/scope.py` 里的 `scope_for(owner, actor=None)` 与 `system_scope(owner, actor_id)`。第一版只有 `Compartment.private()`，`realm` 留给第 4 波；L1 把旧数据迁进私人隔间，并记下来源租户，第 4 波再挪。

## 3. 存储端口

`server/kernel/storage/ports.py`：

```python
@dataclass(frozen=True)
class Document:
    collection: str             # "<上下文>.<聚合>"，如 "agenda.todo"
    id: str
    version: int                # 乐观锁，从 1 开始
    body: dict[str, Any]        # JSON 可序列化
    label: Label
    updated_at: datetime


class DocumentStore(Protocol):
    async def get(self, scope: Scope, collection: str, id: str) -> Document | None: ...
    async def put(self, scope: Scope, collection: str, id: str, body: dict[str, Any], *,
                  label: Label, expected_version: int | None) -> Document: ...
        # expected_version=None 表示新建，已存在时抛 VersionConflict；否则版本不符抛 VersionConflict
    async def delete(self, scope: Scope, collection: str, id: str, *, expected_version: int) -> None: ...
    async def query(self, scope: Scope, collection: str, *, where: Mapping[str, Any] | None = None,
                    order_by: str | None = None, limit: int = 100, after: str | None = None
                    ) -> Page[Document]: ...
        # where 只支持顶层字段相等与 {"$in": [...]}、{"$lt"/"$lte"/"$gt"/"$gte": ...}
        # order_by 是顶层字段名，前面加 "-" 表示倒序


class BlobStore(Protocol):
    async def put(self, scope: Scope, key: str, data: bytes, *, content_type: str, label: Label) -> BlobRef: ...
    async def get(self, scope: Scope, ref: BlobRef) -> bytes: ...
    async def delete(self, scope: Scope, ref: BlobRef) -> None: ...


class TextIndex(Protocol):
    """全文检索；第一版用于搜以前的对话与记忆。"""
    async def upsert(self, scope: Scope, namespace: str, id: str, text: str, *, fields: Mapping[str, str]) -> None: ...
    async def search(self, scope: Scope, namespace: str, query: str, *, limit: int = 20) -> list[Hit]: ...
    async def remove(self, scope: Scope, namespace: str, id: str) -> None: ...


class UnitOfWork(Protocol):
    """一个事务：文档改动与它的事件一起提交。"""
    documents: DocumentStore
    events: EventAppender
    async def __aenter__(self) -> UnitOfWork: ...
    async def __aexit__(self, *exc: object) -> None: ...   # 无异常提交，有异常回滚


class Storage(Protocol):
    def unit_of_work(self, scope: Scope) -> UnitOfWork: ...
    documents: DocumentStore     # 只读查询用；写必须经 unit_of_work
    blobs: BlobStore
    index: TextIndex
    def owners(self) -> AsyncIterator[OwnerId]: ...
        # 只给内核用：有数据的主人。启动时重建定时器、分发对账用
    def on_commit(self, listener: Callable[[OwnerId, int], None]) -> None: ...
        # 事务提交后在进程内回调（主人，本次最大 seq）；只是提示，正确性以持久记录为准
```

规则：

- 所有读写按 `scope.owner_id` 隔离：查不到别的主人的文档，即使知道 `id`。契约测试必须覆盖「主人 A 写、主人 B 读不到、按 id 也读不到」。
- 删除是真删；「某时删过一条」的痕迹由 L6 的留痕写，不由存储保留。
- `OwnerInventory`（同在 `ports.py`）：列出一位主人有哪些集合、索引条目、对象，并能删掉该主人的事件；只给导出与注销（`DocumentExportable`）用，业务代码不用。三份存储都实现，以后新加的存储也必须实现。
- 查询、版本、删除的细则（空值排序、游标、JSON 类型比较、对缺项的删除、对别人 id 的写一律 `NotFound` 等）以 `server/kernel/storage/ports.py` 模块文档串里的编号约定为准；三份实现与 `tests/contracts/storage_suite.py` 都照它。
- `TextIndex` 要搜得到两个字的中文名字和中英混排：SQLite 用 FTS5 的 `trigram` 分词，查询不足三个字时退到 `LIKE`；Postgres 用 `pg_trgm`。契约测试里放这几种用例。
- 实现：`server/kernel/storage/memory.py`；`server/kernel/storage/sqlite/{__init__,documents,blobs}.py`（`aiosqlite`）；`server/kernel/storage/postgres/documents.py`（`asyncpg`，按 `owner_id` 开行级安全并 `FORCE`）。这几个文件归本线；L2 在 `server/kernel/storage/sqlite/` 下只新建别的文件，不改它们。
- 表在迁移集合 `core` 里（`core/0001_documents_and_events.{postgres,sqlite}.sql`，两种方言各一份），表名前缀 `xp_`：`xp_documents(owner_id, collection, id, version, body, label, updated_at)`、`xp_events(...)`（见第 4 节）、`xp_event_seq(owner_id, last_seq)`、`xp_text_docs`（全文索引条目；SQLite 另有 FTS5 虚表 `xp_text_index`，由触发器同步）、`xp_blobs`（对象元数据，字节在 SQLite 的对象目录或平台的对象存储里）；Postgres 另有安全定义函数 `xp_owner_ids()`（只返回有数据的主人 id，给 `owners()` 用）。
- Postgres 要两个角色：运行时角色（连接池登录用）不能是超级用户、不能有 `BYPASSRLS`，否则行级安全不起作用；`xp_owner_ids()` 的属主（跑迁移的角色）必须能绕过行级安全，否则 `owners()` 永远是空。`PostgresStorage.open` 与第一次 `owners()` 都核对，不满足抛 `RoleSetupError`（`server/kernel/storage/postgres/roles.py`），不悄悄放行。部署时的建法（含 `ALTER DEFAULT PRIVILEGES`，让以后各线迁移建的表自动授权给运行时角色）见运维手册「第一版配置」的 `v1.core`。从池里取连接带时限（`v1.core.pool_acquire_timeout_seconds`，缺省 10 秒），取不到抛 `PoolTimeout`（503），不挂住。

## 4. 事件

`server/kernel/events/envelope.py`：

```python
@dataclass(frozen=True)
class EventEnvelope:
    event_id: str               # ULID
    owner_id: OwnerId
    seq: int                    # 每位主人从 1 递增，提交时分配
    type: str                   # "<上下文>.<事件名>"，如 "agenda.TodoCreated"
    actor: Actor
    label: Label
    at: datetime
    commission_id: str | None   # 属于哪个委托（舞台与概览靠它归组）
    causation_id: str | None    # 由哪条事件引起
    payload: dict[str, Any]     # 只放引用与摘要，不放外部内容原文


class EventAppender(Protocol):
    def append(self, type: str, payload: Mapping[str, Any], *, label: Label,
               commission_id: str | None = None, causation_id: str | None = None) -> None: ...
        # 在 UnitOfWork 里登记，提交时分配 seq 并落库
```

`server/kernel/events/ports.py`：

```python
class EventReader(Protocol):
    async def read(self, scope: Scope, *, after_seq: int = 0, limit: int = 500,
                   types: Collection[str] | None = None) -> list[EventEnvelope]: ...


class EventSubscriber(Protocol):
    def subscribe(self, scope: Scope, *, after_seq: int) -> AsyncIterator[EventEnvelope]: ...
        # 先补发 after_seq 之后的，再实时推；断开重连带上最后的 seq 不丢不重


class EventHandlerRegistry(Protocol):
    def on(self, type: str, handler: Callable[[EventEnvelope], Awaitable[None]], *, name: str) -> None: ...
        # 异步、至少一次、按主人内顺序；handler 要幂等（按 event_id 去重由框架做）
        # handler 要读写时用 ScopeIssuer.system(envelope.owner_id, actor_id=name)


class PresenceTracker(Protocol):
    """主人的页面开着没有（L11 据此决定发不发邮件）。真实现归 L3。"""
    async def online(self, scope: Scope) -> bool: ...
    async def last_seen(self, scope: Scope) -> datetime | None: ...
```

事件类型登记：每个上下文在自己的 `events.py` 里用 `@event_type("agenda.TodoCreated")` 装饰一个 pydantic 模型；`EventAppender.append` 校验 `payload` 合模型。载荷模型必须声明 `model_config = ConfigDict(extra="forbid")`，否则登记时报错；载荷按 `model_dump(mode="json", by_alias=True)` 存，读回时要能 `model_validate`（不要用与校验别名不同的序列化别名）。类型名形如 `<上下文>.<大写开头的事件名>`。委托的事件登记在 `server/contexts/steward/commission/events.py`，类型前缀仍是 `steward.`。W0b 只提供装饰器与校验，不定义任何业务事件。

W0b 提供内存版 `EventSubscriber`、`EventHandlerRegistry`、`PresenceTracker`（进程内、测试用）；持久的分发器、SSE 接口、在线状态的真实现归 L3。

## 5. 持久定时

`server/kernel/workflow/ports.py`：

```python
class Scheduler(Protocol):
    async def schedule(self, scope: Scope, *, key: str, at: datetime, topic: str,
                       payload: Mapping[str, Any]) -> None: ...
        # 同一 (owner, key) 再调一次就是改期；到点时以 "workflow.TimerFired" 事件投出，payload 带 topic
    async def cancel(self, scope: Scope, *, key: str) -> bool: ...
    async def pending(self, scope: Scope, *, topic: str | None = None) -> list[Timer]: ...
```

规则：跨重启不丢；错过的时点在重启后补发一次；每个时点只触发一次。到点投出的 `workflow.TimerFired`（登记在 `server/kernel/workflow/events.py`）载荷是 `{key, topic, payload, late_by_seconds}`：`payload` 是 `schedule` 时给的原样，`late_by_seconds` 是实际触发比约定晚了多少秒（准点为 0）。触发时用 `ScopeIssuer.system(owner_id, actor_id=...)` 取主人的作用域，不把 `schedule` 调用者的作用域存下来；主人不是 active（签发抛 `OwnerInactive`）时跳过这位主人、其余主人照常触发，他的定时留着，恢复后补发。内存版在 `tests/fakes/scheduler.py`，带可控时钟 `FakeClock`：`await clock.advance(seconds)`（异步，推进后让挂在它上面的定时器触发到点的）。真实现归 L3。

## 6. 命令与表单

`server/kernel/commands.py`：

```python
Change = Literal["create", "modify", "delete", "none"]
Protected = Literal["soul", "grant", "setting"]


@dataclass(frozen=True)
class CommandContext:
    """一次命令调用的来历，dispatch 交给处理函数的第三个参数。"""
    labels: tuple[Label, ...]          # 与交给闸门的 input_labels 相同；新记录据此打 trust
    origin: Origin                     # 与交给闸门的相同
    decision_id: str                   # 闸门的判定号
    idempotency_key: str | None        # 调用方给的幂等键


@dataclass(frozen=True)
class CommandSpec:
    name: str                          # "<上下文>.<动词>"，如 "agenda.create_todo"
    input_model: type[BaseModel]
    handler: Callable[[Scope, BaseModel, CommandContext], Awaitable[CommandResult]]
    form: FormSpec                     # 「更多」里的手动兜底；没有就登记失败
    effect: EffectClass                # 见第 7.1 节
    title: dict[str, str]              # {"zh": ..., "en": ...}
    change: Change = "modify"          # 原样带进 GateRequest
    touches: frozenset[Protected] = frozenset()
    target: Literal["self"] | None = None   # 对谁：固定发给主人自己时写 "self"
    target_field: str | None = None          # 或者：入参里哪个字段是对象（与 target 二选一）
    purpose: UsagePurpose | None = None      # MODEL_CALL、SEARCH 必填
    undoable: bool = True                    # False：有意不可撤回（如「忘掉」、撤回用的反向命令）


@dataclass(frozen=True)
class FormSpec:
    fields: tuple[FormField, ...]      # 由 input_model 自动导出，可覆盖控件与文案
    section: str                       # 「更多」里归哪一栏：files/matters/todos/calendar/reminders/
                                       # people/connections/grants/records/settings
    list_query: str | None = None      # 这一栏列表用的查询名


class CommandBus(Protocol):
    def register(self, spec: CommandSpec) -> None: ...
    def register_query(self, spec: QuerySpec) -> None: ...
    async def dispatch(self, scope: Scope, name: str, payload: Mapping[str, Any], *,
                       labels: Sequence[Label] | None = None,
                       origin: Origin | None = None,
                       idempotency_key: str | None = None) -> CommandResult: ...
    async def query(self, scope: Scope, name: str, params: Mapping[str, Any]) -> Any: ...
    def forms(self, locale: str) -> list[RenderedForm]: ...


@dataclass(frozen=True)
class CommandResult:
    ok: bool
    data: dict[str, Any]
    undo: UndoHandle | None = None     # 主人自己地盘里的改动都要带
    decision_id: str | None = None     # 停在闸门前时带
    reason: str | None = None          # 被拒时给主人看的一句话
```

`dispatch` 拼 `GateRequest` 的规则：

- 执行者是主人本人时 `origin` 恒为 `OWNER_SAID`，`labels` 缺省为 `(OWNER_LABEL,)`；
- 执行者不是主人本人时，`origin` 与 `labels` 必须如实传；没传 `labels` 的按含外部内容算（宁可多拒）；
- `effect`、`change`、`touches`、`purpose` 取自 `CommandSpec`；`target` 取 `CommandSpec.target`，或入参里 `target_field` 指的那个字段；都没声明时为 `None`；
- 非主人调用时 `labels` 传空序列，与不传同样按含外部内容算；来源检查先于入参校验。

处理函数 `handler(scope, input, ctx)`：`input` 是校验过的入参模型实例，`ctx` 是 `CommandContext`。处理函数要按 `ctx.labels` 给新记录定标签（R3：含外部内容的新建标 `trust="external"`、待核实），例如 `AgendaApi.create_todo(..., label=...)`。查询（`QuerySpec.handler(scope, params)`）不变。

登记时的检查（不合格的登记失败，`FormMissing` 或 `ValueError`）：没表单；没声明 `effect`；`title` 缺中文或英文；`change`、`touches` 不合法；`READ_EXTERNAL`、`MODEL_CALL`、`SEARCH` 只读不改，`change` 必须写 `"none"`；`target` 与 `target_field` 同时给、或 `target_field` 不在入参里；`MODEL_CALL`、`SEARCH` 没带 `purpose`；表单字段与入参模型对不上（多出字段、缺必填字段、可选值提交回来过不了入参校验）。

放行之后 `dispatch` 调处理函数，并用 `Gate.record` 记结果：

- 交回 `CommandResult`：`ok` 记 `done`，否则记 `failed`；
- 处理函数抛异常记 `failed`，异常照常抛出；但 `OUTWARD`、`MONEY`、`APPROVAL`、`COMMITMENT` 抛错时可能已经发出去了，记 `unknown`；
- 被取消、或交回的不是 `CommandResult`：做到哪一步不清楚，记 `unknown`（后者再抛 `TypeError`）；
- 撤回强制：`OWNER_DOMAIN` 且 `change` 是 `create` / `modify` / `delete` 的命令成功（`ok`）却没交回 `undo` 句柄，记 `failed` 并抛 `UndoMissing`（程序员的错）；`undoable=False` 的命令豁免。

表单控件：`text`、`textarea`、`number`、`bool`、`date`、`datetime`、`select`、`multiselect`、`file`、`secret`、`ref`。`secret` 输入时遮蔽，查询结果里永远不回显；含 `file` 字段的命令，`POST /v2/commands/{name}` 接受 `multipart/form-data`，文件先存进 `BlobStore`（主人名下 `uploads/` 下），以 `BlobRef` 交给处理函数；JSON 请求体里的文件字段只能引用 `uploads/` 下的 key，否则 400。

表单由入参模型导出：`form_from_model(model, *, section, overrides={})`（`server/kernel/forms.py`）。类型到控件：`str` → `text`（`json_schema_extra` 里 `"multiline": True` 或 `max_length` 超过 200 → `textarea`）；`int`、`float`、`Decimal` → `number`；`bool` → `bool`；`date` → `date`；`datetime` → `datetime`；`Literal`、`Enum` → `select`；`list[Literal/Enum]` → `multiselect`；`SecretStr` → `secret`；`BlobRef` → `file`；`json_schema_extra={"ref": "<集合>"}` → `ref`；可空类型按里面的类型算；没有默认值即必填。每个字段的文案**必须**中英都给，写在 `Field(json_schema_extra={"label": {"zh": ..., "en": ...}})` 里（或由 `overrides` 整条给出），缺一种在导出时就报错，不拿字段名凑数。选项只能是字符串（表单交回来的都是字符串）。认不出的类型报错。

规则：管家的工具与「更多」的表单调同一个 `dispatch`，权限、闸门、留痕只在 `dispatch` 里做一次。表单的 JSON 形状在 `spec/forms/v1.schema.json`，L12 只按它渲染，不认识任何具体命令。CI 检查：每个登记的命令都有表单、都声明了 `effect`。

## 7. 跨线端口

每个端口：协议在下面写明的文件里，内存假实现在 `tests/fakes/<名字>.py`，契约是 `tests/contracts/` 里一个可复用的 `XxxContract` 类（实现 `make_*` 等钩子即可），假实现在 `tests/contracts/test_*.py` 里跑它。各线做出真实现后，在自己的测试里继承同一个类再跑一遍——不另写一套：

| 端口 | 契约类（文件） | 要过的线 |
| --- | --- | --- |
| `Storage`、`EventReader`、`OwnerInventory` | `StorageContract`（`storage_suite.py`，含 `storage_values_suite.py`） | W0b 三份；以后新加的存储 |
| `Scheduler` | `SchedulerContract`（`scheduler_suite.py`） | L3 |
| `EventSubscriber` + `EventHandlerRegistry` | `EventBusContract`（`events_suite.py`） | L3 |
| `PresenceTracker` | `PresenceContract`（`events_suite.py`） | L3 |
| `Gate` | `GateContract`（`gate_suite.py`） | L6 |
| `UndoRegistry` | `UndoContract`（`undo_suite.py`） | L6 |
| `GovernanceApi` | `GovernanceContract`（`governance_suite.py`） | L6 |
| `UsageBudget` | `UsageBudgetContract`（`models_suite.py`） | L10 |
| `ModelGateway` | `ModelGatewayContract`（`models_suite.py`） | L10 |
| `Notifier` | `NotifierContract`（`notify_suite.py`） | L11 |
| `AgendaApi` | `AgendaContract`（`agenda_suite.py`） | L4 |
| `MemoryApi` | `MemoryContract`（`memory_suite.py`） | L7 |
| `CommissionApi` | `CommissionContract`（`commission_suite.py`） | L8 |
| `WorkshopApi` | `WorkshopContract`（`workshop_suite.py`） | L9 |
| `VaultApi` | `VaultContract`（`vault_suite.py`） | L9 |

来源（第 7.4 节）、主人（第 7.6 节）、事务邮件与用量计量的契约暂时只对假实现写在 `test_sources_port.py`、`test_owner_port.py`、`test_notify_port.py`、`test_models_port.py` 里；做真实现的线（L5、L1、L11、L10）开工时先把要过的用例抽成 `XxxContract`，再让假实现与真实现都跑它。

### 7.1 闸门与撤回（真实现：L6）

`server/kernel/gate/ports.py`：

```python
class EffectClass(StrEnum):
    OWNER_DOMAIN = "owner_domain"   # 主人自己地盘里的改动：直接办，可撤回
    OUTWARD = "outward"             # 对外发声、改到别人那边
    MONEY = "money"
    APPROVAL = "approval"
    COMMITMENT = "commitment"
    MODEL_CALL = "model_call"
    SEARCH = "search"
    READ_EXTERNAL = "read_external" # 经连接读主人在别处的东西


class Origin(StrEnum):
    OWNER_SAID = "owner_said"           # 主人自己说清了发什么、发给谁
    BUTLER_DRAFTED = "butler_drafted"
    EXTERNAL_DERIVED = "external_derived"  # 只由外面读来的内容引出


@dataclass(frozen=True)
class GateRequest:
    scope: Scope
    effect: EffectClass
    action: str                     # 命令名或连接动作名
    target: str | None              # 对谁：主人自己时为 "self"
    input_labels: tuple[Label, ...] # 这次动作用到的数据的标签
    origin: Origin
    summary: str                    # 给主人看的一句话，不含外部原文
    change: Change = "modify"
    touches: frozenset[Protected] = frozenset()
    purpose: UsagePurpose | None = None      # MODEL_CALL、SEARCH 必填
    idempotency_key: str | None = None       # 同一件事的再次判定用它认出来


@dataclass(frozen=True)
class GateDecision:
    verdict: Literal["allow", "confirm", "deny"]
    reason: str
    decision_id: str


class Gate(Protocol):
    async def decide(self, request: GateRequest) -> GateDecision: ...
    async def record(self, scope: Scope, decision_id: str, *,
                     outcome: Literal["done", "failed", "unknown"], receipt_ref: str | None) -> None: ...
    async def resolve(self, scope: Scope, decision_id: str, *, approved: bool) -> None: ...  # 主人拍板


@dataclass(frozen=True)
class UndoHandle:
    undo_id: str
    expires_at: datetime            # 产品目标：30 天


class UndoRegistry(Protocol):
    async def register(self, scope: Scope, *, command: str, inverse: Mapping[str, Any],
                       summary: str) -> UndoHandle: ...   # inverse 是反向命令的入参
    async def undo(self, scope: Scope, undo_id: str) -> CommandResult: ...
    async def discard(self, scope: Scope, undo_id: str) -> bool: ...
        # 丢弃句柄并删掉快照（「忘掉」时清掉还留着旧值的快照）
```

第一版的判定规则（L6 实现；契约测试按这张表逐行写，假实现与真实现都过）。下文「含外部内容」指 `input_labels` 里有 `trust="external"`：

| # | 条件 | 判定 |
| --- | --- | --- |
| R0 | 同一 `idempotency_key` 上一次结果不明、还在等主人看 | `deny`：上一次结果还不清楚，等你看过再办 |
| R1 | 含外部内容，且 `change` 是 `modify` / `delete`，或 `touches` 非空 | `deny`：外面读来的内容不能改动已有的东西、魂、授权和设置 |
| R2 | `origin == EXTERNAL_DERIVED`，且 `effect` 不是 `OWNER_DOMAIN`、`READ_EXTERNAL` | `deny`：外来内容不能引出对外动作 |
| R3 | `OWNER_DOMAIN` | `allow`；含外部内容的新建照常放行，新记录标 `trust="external"`、待核实 |
| R4 | `OUTWARD` 且 `target == "self"` | `allow` |
| R5 | `OUTWARD` 且 `target != "self"` | `deny`：第一版不替主人对外发送，邀请已拟好请主人自己发 |
| R6 | `MONEY`、`APPROVAL`、`COMMITMENT` | `deny` |
| R7 | `MODEL_CALL`、`SEARCH` | 问 `UsageBudget.admit(scope, purpose)`（第 7.2 节）；不放行就 `deny`，理由取它的 |
| R8 | `READ_EXTERNAL` | `allow`，结果打 `trust="external"` |
| R9 | 都不命中 | `deny`：闸门不认识这类动作 |

按 R0 到 R9 的顺序取第一条命中的。第一版没有 `confirm`：要主人定的事都还在第 3 波（N1–N3）。

### 7.2 模型网关与用量（真实现：L10）

`server/kernel/models/ports.py`：

```python
class UsagePurpose(StrEnum):
    """用途决定快到上限时停不停（产品目标第 5 节）。"""
    OWNER_TASK = "owner_task"       # 主人交代的事，以及交代过的事的回报、对主人承诺的跟进、
                                    # 等主人定的事：永远不停（要带 commission_id）
    PROACTIVE = "proactive"         # 晨报、定时检查：快到上限先停
    VERIFICATION = "verification"   # 查证：快到上限先停
    ARTISAN = "artisan"
    ONBOARDING = "onboarding"


@dataclass(frozen=True)
class ModelRequest:
    tier: Literal["fast", "balanced", "deep"]
    messages: Sequence[Mapping[str, Any]]
    tools: Sequence[Mapping[str, Any]] = ()
    web_search: bool = False        # 用模型自带的联网搜索
    max_output_tokens: int | None = None
    input_labels: tuple[Label, ...] = ()   # 原样进 GateRequest；secret 的数据不发给模型


@dataclass(frozen=True)
class ProviderInfo:
    configured: bool                # 没配密钥时 False，provider() 不抛错
    provider: str | None
    display_name: str | None
    models: Mapping[str, str]       # 档位 → 模型名
    supports_web_search: bool
    key_hint: str | None            # 如 "sk-…a1b2"
    base_url_host: str | None


class ModelGateway(Protocol):
    async def complete(self, scope: Scope, request: ModelRequest, *, purpose: UsagePurpose,
                       commission_id: str | None = None) -> ModelResponse: ...
    async def provider(self, scope: Scope) -> ProviderInfo: ...


@dataclass(frozen=True)
class BudgetVerdict:
    allowed: bool
    state: Literal["normal", "near_cap", "over_cap"]
    reason: str


class UsageBudget(Protocol):
    async def admit(self, scope: Scope, purpose: UsagePurpose) -> BudgetVerdict: ...
        # near_cap 起 PROACTIVE、VERIFICATION 不放行；其余用途永远放行
    async def state(self, scope: Scope) -> Literal["normal", "near_cap", "over_cap"]: ...


class UsageMeter(Protocol):
    async def record_search(self, scope: Scope, *, purpose: UsagePurpose, provider: str,
                            calls: int = 1, cost_estimate: Decimal | None,
                            commission_id: str | None = None) -> None: ...   # 非模型的搜索计量


class MeteredModelClients(Protocol):
    def client(self, scope: Scope, *, tier: str, purpose: UsagePurpose,
               commission_id: str | None = None) -> taifeng.ModelClient: ...
        # 给 taifeng 引擎用：每次 stream 先过预算与闸门，结束后记用量
```

`ModelResponse` 带 `text`、`tool_calls`、`citations`（联网搜索的来源）、`usage{input_tokens, output_tokens, cost_estimate}`。错误共用基类 `ModelError`：`ModelNotConfigured`、`ModelKeyRejected`、`ModelProviderUnavailable`、`WebSearchUnsupported`、`BudgetExceeded(state)`、`SecretInputRefused`。

secret 不发给模型：`request.input_labels` 里只要有一个 `sensitivity="secret"`，`ModelGateway.complete`（与 `MeteredModelClients` 造的客户端）在问预算、过闸、调用之前就抛 `SecretInputRefused`，什么都不发、不记用量。各实现调 `server.kernel.models.ports.refuse_secret_inputs(request)` 做这一步。假实现 `tests/fakes/models.py`：`ScriptedModel`（按脚本回放）、`FakeBudget(state="normal")`、`FakeMeter`。

### 7.3 通知（真实现：L11）

`server/kernel/notify/ports.py`：

```python
@dataclass(frozen=True)
class Notification:
    kind: str                       # "brief"、"concern"、"result"、"reminder"、"decision"、"follow_up"……
    urgency: Literal["interrupt", "digest"]
    title: str
    body: str
    ref: str | None                 # 指向委托、事项或决定
    proactive: bool                 # 没人交代、管家自己要说的


@dataclass(frozen=True)
class NotifyOutcome:
    status: Literal["delivered", "deferred", "dropped"]
    notification_id: str
    reason: str                     # "quiet_hours"、"daily_limit"、"merged"、"budget"……


@dataclass(frozen=True)
class NotifySettings:
    brief_local_time: time          # 默认 08:00
    quiet_start: time               # 默认 22:00
    quiet_end: time                 # 默认 08:00
    daily_limit: int                # 默认 3


class Notifier(Protocol):
    async def notify(self, scope: Scope, notification: Notification) -> NotifyOutcome: ...
    async def remaining_today(self, scope: Scope) -> int: ...
    async def settings(self, scope: Scope) -> NotifySettings: ...


class TransactionalMail(Protocol):
    """注册验证、找回口令这类事务邮件；收信人可能还不是主人，所以不带 Scope，不计数。"""
    async def send(self, to: str, subject: str, body: str, *,
                   purpose: Literal["verify_email", "reset_password", "invite"]) -> None: ...
```

计数规则（产品目标第 4、5 节）：

- 每天三次的上限只数 `proactive=True` 且 `kind != "brief"` 的；
- 晨报不占这三次，但它是没人交代的主动工作，快到月上限时由管家不发（L8 先问 `UsageBudget`）；
- 主人自己设的提醒、交代过的事的回报、对主人承诺的跟进、等主人定的事，`proactive=False`，不计数，也不因月上限停；
- `proactive` 与 `kind` 不符（如 `kind="reminder"` 却说自己 `proactive=False` 而实际不是主人设的）由 L11 按 `kind` 校验，不信调用方。

「是否主动」的判定（L11 与假实现都照此，L4、L8 发通知时照此填）：只有 `result`（交代过的事的回报）、`decision`（等主人定的事）、`follow_up`（对主人承诺的跟进）、`reminder`（主人自己设的提醒）这四种，**并且带 `ref`**（指向那件委托、那条决定或那条提醒），才算主人交代过的、不算主动；缺了 `ref` 的一律按主动算；其余 kind（`brief`、`concern` 与不认识的）总算主动；调用方填了 `proactive=True` 就按主动算（只会更严）。

静默时段：主动的落在静默时段里推迟（`deferred`，`reason="quiet_hours"`），不占当天名额；主人交代过的（上面四种、带 `ref`）照常送达——主人设在 23 点的提醒就该 23 点响；晨报（`kind="brief"`）的时刻是主人自己选的，到点照常送达，不受静默时段影响，但仍算主动工作（月上限由 L8 先问 `UsageBudget`），也仍不占每天的名额。先判静默时段，再判每日上限：名额用完后进了静默时段，推迟理由是 `quiet_hours`。「今天」与静默时段都按主人的时区（`OwnerProfiles`）算。

### 7.4 外部来源（真实现：L5）

`server/kernel/connectors/sources.py`：

```python
@dataclass(frozen=True)
class Observation:
    """从外面读来的一样东西：一律 trust=external。"""
    source: str                     # "google.calendar"、"feishu.message"……
    external_id: str
    kind: str
    summary: str                    # 摘要，进模型与记忆
    ref: str                        # 回到原处的链接或句柄；原文不落库
    fetched_at: datetime
    label: Label


@dataclass(frozen=True)
class ExternalEvent:
    source_id: str
    external_id: str
    title: str
    start: datetime
    end: datetime
    all_day: bool
    attendees: tuple[str, ...]
    organizer_is_owner: bool
    busy: bool = True               # 主人标为空闲的不算撞车
    ref: str = ""
    label: Label = EXTERNAL_LABEL


@dataclass(frozen=True)
class ExternalTodo:
    source_id: str
    external_id: str
    title: str
    due: datetime | None
    done: bool
    assigned_to_owner_only: bool
    ref: str = ""
    label: Label = EXTERNAL_LABEL


# EventDraft、EventPatch、TodoDraft、TodoPatch：字段同上（去掉来源与外部 id），都带 label: Label | None = None
# Contact(source_id, external_id, name, emails, phones, org, ref, label)


class CalendarSource(Protocol):
    source_id: str
    async def list_events(self, scope: Scope, *, start: datetime, end: datetime) -> list[ExternalEvent]: ...
    async def create_event(self, scope: Scope, draft: EventDraft) -> ExternalEvent: ...
        # 第一版只允许参与人只有主人自己；否则抛 OutwardNotAllowed
    async def update_event(self, scope: Scope, external_id: str, patch: EventPatch) -> ExternalEvent: ...
        # 只改主人一个人的日程；否则抛 OutwardNotAllowed
    async def delete_event(self, scope: Scope, external_id: str) -> None: ...


class TodoSource(Protocol):
    source_id: str
    async def list_todos(self, scope: Scope, *, include_done: bool = False) -> list[ExternalTodo]: ...
    async def create_todo(self, scope: Scope, draft: TodoDraft) -> ExternalTodo: ...
    async def update_todo(self, scope: Scope, external_id: str, patch: TodoPatch) -> ExternalTodo: ...
    async def complete_todo(self, scope: Scope, external_id: str) -> ExternalTodo: ...
    async def delete_todo(self, scope: Scope, external_id: str) -> None: ...
        # 只碰 assigned_to_owner_only 的；否则抛 OutwardNotAllowed


class ContactSource(Protocol):
    source_id: str
    async def list_contacts(self, scope: Scope, *, query: str | None = None, limit: int = 100) -> list[Contact]: ...
    async def get_contact(self, scope: Scope, external_id: str) -> Contact | None: ...


class MailReader(Protocol):
    source_id: str
    async def search(self, scope: Scope, query: str, *, limit: int = 20) -> list[Observation]: ...
    async def get_summary(self, scope: Scope, external_id: str) -> Observation: ...


class DocReader(Protocol):                       # 同 MailReader：search、get_summary
class MessageReader(Protocol):
    source_id: str
    async def list_recent(self, scope: Scope, *, since: datetime, limit: int = 50) -> list[Observation]: ...
    async def get_summary(self, scope: Scope, external_id: str) -> Observation: ...


class SelfMessenger(Protocol):
    source_id: str
    async def send_to_self(self, scope: Scope, text: str) -> str: ...   # 只发给主人自己


class WebSearch(Protocol):
    async def search(self, scope: Scope, query: str, *, purpose: UsagePurpose,
                     labels: Sequence[Label] | None = None) -> list[Observation]: ...
    # labels 是第 1 波加法（L5 契约变更请求 1）：引出这次搜索的输入带的标签，调用方如实传；不传＝来源不明


SourceKind = Literal["calendar", "todo", "contact", "mail", "doc", "message", "self_message"]


class SourceDirectory(Protocol):
    """主人连了哪些来源，各类数据以哪一家为准。"""
    async def primary(self, scope: Scope, kind: Literal["calendar", "todo", "contact"]) -> str | None: ...
        # None 表示没连，用玄圃自己的一份
    async def sources(self, scope: Scope, kind: SourceKind) -> list[str]: ...   # 这一类全部打开着的来源
    def get(self, source_id: str) -> object: ...   # 取具体来源；类型由调用方按 kind 断言
```

错误：`OutwardNotAllowed`、`SourceNotConnected(kind)`、`ReauthRequired(connection_id)`、`SourceWriteFailed(retryable: bool)`、`SearchUnavailable(reason: Literal["off", "model_lacks_search", "no_provider"])`。

### 7.5 导出、注销与旧数据（各线实现，L1 编排）

`server/kernel/export.py`：

```python
class Exportable(Protocol):
    name: str                                         # "agenda"、"memory"……
    async def export(self, scope: Scope, sink: ExportSink) -> None: ...   # 写 JSONL 与文件
    async def erase(self, scope: Scope) -> None: ...                      # 删干净本线的全部数据


@dataclass(frozen=True)
class LegacyLink:
    owner_id: OwnerId
    tenant_id: str
    user_id: str


class LegacyImportable(Protocol):
    """把旧的「租户 → 员工」数据搬进主人名下；各线按需实现。"""
    name: str
    async def import_legacy(self, scope: Scope, link: LegacyLink) -> ImportReport: ...
    async def erase_legacy(self, link: LegacyLink) -> None: ...
```

导出包格式：`manifest.json` + `events.jsonl` + `<name>/*.jsonl` + `files/`。`DocumentStore` 与事件日志由 W0b 自己实现一个 `Exportable`，所以只存文档的线不用另写。旧数据的删除按存储各管各的：控制面 `ControlPlaneStore` 加 `erase_tenant_data(tenant_id)` 与 `erase_tenant(tenant_id)`，身份存储与凭据存储各加 `erase_tenant(tenant_id)`；内存与 Postgres 版本线加，SQLite 版归 L2。因为 Postgres 里外键成环，注销影子租户（L1 设计稿第 5 节）必须按这个顺序调：`control.erase_tenant_data` → `identity.erase_tenant`（先删凭据）→ `control.erase_tenant`；顺序错就抛 `ConflictError`，什么都不删。不删 taifeng 的按租户状态表，也不删对象存储里的文件。

### 7.6 主人

`server/kernel/owner/ports.py`（真实现：L1）：

```python
@dataclass(frozen=True)
class OwnerProfile:
    owner_id: OwnerId
    display_name: str
    email: str | None
    locale: str                     # "zh-CN"、"en"……
    timezone: str                   # IANA 名，如 "Asia/Shanghai"


class OwnerProfiles(Protocol):
    async def profile(self, scope: Scope) -> OwnerProfile: ...


class OwnerBootstrap(Protocol):
    """只在本机进程里用（xuanpu up），不开 HTTP。"""
    async def setup_link(self) -> str | None: ...       # 已有主人时 None
    async def reset_link(self, email: str) -> str: ...
```

时区、语言一律从 `OwnerProfiles` 读，各线不另存。

### 7.7 各上下文的 `api.py`

W0b 只写协议、值类型与假实现；真实现归各线。值类型一律冻结 dataclass。

| 文件 | 协议 | 方法 |
| --- | --- | --- |
| `server/contexts/memory/api.py` | `MemoryApi` | `record(scope, AssertionDraft) -> Assertion`；`find(scope, *, subject=None, text=None, limit=20)`；`correct(scope, assertion_id, new_value) -> Assertion`；`forget(scope, assertion_id)`；`preferences(scope) -> list[Assertion]`；`entities(scope, *, kind=None, q=None, limit=20) -> list[Entity]`；`entity(scope, entity_id) -> Entity \| None` |
| `server/contexts/agenda/api.py` | `AgendaApi` | `create_todo(scope, title, *, due=None, matter_id=None, source="owner", label=OWNER_LABEL)`、`update_todo(scope, todo_id, *, title=UNSET, due=UNSET, matter_id=UNSET, labels=None, origin=None)`、`complete_todo(scope, todo_id, *, labels=None, origin=None)`、`list_todos(scope, *, due_before=None, status=None)`；`create_event(scope, title, start, end, *, attendees=(), source="owner", label=OWNER_LABEL)`、`update_event(scope, event_id, *, title=UNSET, start=UNSET, end=UNSET, attendees=UNSET, labels=None, origin=None)`、`list_events(scope, start, end)`；`set_reminder(scope, at, text, *, matter_id=None, label=OWNER_LABEL)`；`conflicts(scope, start, end) -> list[Conflict]`；`today(scope) -> TodaySummary` |
| `server/contexts/workshop/api.py` | `WorkshopApi` | `dispatch(scope, JobSpec) -> JobId`；`status(scope, job_id) -> JobStatus`；`cancel(scope, job_id)`；`artisans(scope) -> list[ArtisanInfo]` |
| `server/contexts/vault/api.py` | `VaultApi` | `store(scope, name, data, content_type, *, label, matter_id=None, file_id=None) -> FileRef`（给了 `file_id` 就加一个新版本）；`get(scope, file_id, *, version=None)`；`versions(scope, file_id)`；`list(scope, matter_id=None)` |
| `server/contexts/steward/commission/api.py` | `CommissionApi` | `open(scope, brief, *, source_message_id) -> Commission`；`get(scope, commission_id) -> Commission \| None`；`advance(scope, commission_id, CommissionStep)`；`block(scope, commission_id, Blocker)`；`close(scope, commission_id, outcome)`；`open_commissions(scope)` |
| `server/contexts/governance/api.py` | `GovernanceApi` | `pending_decisions(scope)`；`records(scope, *, after=None, limit=50)`；`undo(scope, undo_id) -> CommandResult`（与 `UndoRegistry.undo` 一样交回反向命令的结果） |

值类型：

- 记忆：`SubjectRef(kind: Literal["self","person","organization","matter"], name: str)`；`AssertionDraft(subject: str | SubjectRef, predicate: str, value: str, provenance: Literal["owner_said","verified","pending","inferred"], source_kind: str, source_ref: str | None, label: Label, confidence: float = 1.0, valid_from: datetime | None = None, valid_to: datetime | None = None, applies_to: EffectClass | None = None)`；`Assertion` = 草稿字段 + `id`、`recorded_at`、`state: Literal["active","corrected","retracted"]`、`revision_id`；`Entity(id, kind, name, aliases: tuple[str, ...], label)`。`provenance` 的四个值对应产品目标的「主人说的」「已证实」「待核实」「推演的」；含外部内容的只能以 `pending` 进来。
- 事务：`Todo(id, title, due: datetime | None, status: Literal["open","done"], matter_id: str | None, source: str, label: Label | None = None)`；`CalendarEvent(id, title, start, end, attendees: tuple[str, ...], source: str, label: Label | None = None)`；`Conflict(kind: Literal["overlap","tight"], first_ref: str, second_ref: str, gap_minutes: int | None)`；`TodaySummary(date, timezone, events, reminders, todos_due, commitments_due, conflicts, unavailable_sources: tuple[str, ...])`。
  - `Reminder(id, at, text, matter_id: str | None, status: Literal["scheduled","fired","cancelled"])`；`CommitmentDue(id, title, due_at, counterparty: str | None, label: Label | None = None)`，`commitments_due` 是它的元组。三者的 `label` 是存着的标签（外部条目是来源条目的标签）；`None` 表示实现没交回，调用方按「来路不明」降级（第 2 波 I1 加）。时间一律带时区，不带的抛 `ValueError`。
  - `conflicts(scope, start, end, *, tight_minutes=30)`：日程按（开始时间，id）排序后两两比较，不只比相邻的；后一个在前一个结束前开始算 `overlap`（`gap_minutes` 为 `None`）；否则间隔不足 `tight_minutes` 算 `tight`，首尾相接（间隔 0）也算；分钟向下取整；`first_ref` 是开始得早的那个。
  - `update_todo`、`update_event` 的各字段默认是本模块的哨兵 `UNSET`（不改）；传 `None` 是清空可空字段。
  - `update_todo`、`update_event`、`complete_todo` 的 `labels: Sequence[Label] | None = None`、`origin: Origin | None = None` 是这次修改的来历，原样交给命令总线（第 2 波 I1 加）：非主人执行者没给 `origin` 时按标签定（含外部内容为 `external_derived`，否则 `butler_drafted`），没给 `labels` 时命令总线按含外部内容算；外部内容引出的修改被闸门 R1 拒。
  - `today(scope)` 按这位主人的时区（`OwnerProfiles`）算「今天」。
  - 新建待办、日程、提醒时的 `label` 跟着记录存下：命令处理函数按 `CommandContext.labels` 给（含外部内容的标 `trust="external"`），缺省是主人标签。
- 工坊：`JobSpec(artisan_id: str, brief: str, inputs: tuple[str, ...] = (), relay_from: tuple[JobId, ...] = (), commission_id: str | None = None, matter_id: str | None = None, expected: tuple[str, ...] = (), required_sections: tuple[str, ...] = (), labels: tuple[Label, ...] = ())`（`labels` 是交代本身的标签，工坊与输入、上游的标签合并后取最严的给派工与成果；第 2 波 I1 加）；`JobStatus(job_id, state: Literal["queued","running","accepting","blocked","accepted","failed","cancelled"], attempt: int, artifact_ids: tuple[str, ...], blocker: str | None)`；`ArtisanInfo(id, name, specialty, accepts: tuple[str, ...], produces: tuple[str, ...], version)`。
- 资料库：`FileRef(id, name, version: int, content_type, size)`；`get` 返回 `FileContent(ref: FileRef, data: bytes, label: Label | None = None)`（`label` 是文件存着的标签，各版本合并后最严的；`None` 表示实现没交回；第 2 波 I1 加）。
- 委托：`Commission(id, brief, state: Literal["opened","dispatched","accepted","blocked","closed"], source_message_id, opened_at, updated_at, last_step: CommissionStep | None, blocker: Blocker | None, outcome: str | None)`；`CommissionStep(kind: Literal["dispatched","progress","accepted"], summary: str, ref: str | None = None, expect_by: datetime | None = None)`；`Blocker(reason: str, alternatives: tuple[str, ...], needs_from_owner: str)`，三项都不能为空（产品目标：卡点、备选路径、需要主人补的最少信息）。状态迁移（不合法的抛 `ConflictError`）：opened→dispatched（`dispatched` 步）；dispatched→accepted（`accepted` 步）；opened 或 dispatched→blocked（`block`）；blocked→dispatched（`dispatched` 或 `progress` 步，清掉 blocker）；任何未关闭的都能 `close`；closed 是终态，之后的任何操作都抛错。
- 治理：`PendingDecision(decision_id, summary, created_at, commission_id)`；`Record(id, at, actor: Actor, action, summary, undo_id: str | None, effect: str | None = None, target: str | None = None, origin: str | None = None, outcome: str | None = None, decision_id: str | None = None)`（后五个是加法，过闸留痕行才有值）；事件 `governance.GateDecided` 载荷加可选 `origin`、`change`，新增 `governance.GateDenied`（`decision_id, rule, reason, effect, action, origin`，判 deny 时与 `GateDecided` 同一事务追加）。`records` 新的在前（按 `at` 再按 `id` 倒序），`after` 是上一页最后一条的 `id`，不认识的 `after` 抛 `NotFoundError`。

## 8. 体验投影的形状

`spec/experience/v1/`：

- `stage-event.schema.json`：`{actor, action, commission_id, at, event_ref, waiting_for_owner: bool}`；`event_ref` 必填，指向一条真实事件（产品目标：舞台不编造）。
- `overview.schema.json`：`{today: [...], waiting: [...], in_progress: [...], notifications: [...], unavailable?: string[]}`，每项 `{id, kind, title, due_at?, ref}`；`unavailable` 列出这次没取到的块。
- `conversation-message.schema.json`：`{id, role: owner|butler, text, at, attachments[], commission_ids[], cards[]}`；卡片种类先有 `result`、`decision`、`concern`、`undo`。

## 9. 第一版 HTTP 接口表

都在 `/v2/` 下，除注册、登录、找回口令外都要登录，都由 `product_v1.enabled` 控制。L12 对着这张表开发；各线实现时形状不能改，要改走契约变更。

| 方法与路径 | 线 | 用途 |
| --- | --- | --- |
| `POST /v2/auth/signup`、`POST /v2/auth/login`、`GET /v2/auth/oauth/{provider}/start`、`GET /v2/auth/oauth/{provider}/callback`、`POST /v2/auth/logout` | L1 | 注册与登录（邮箱、Google、飞书） |
| `POST /v2/auth/verify-email {token}`、`POST /v2/auth/password/forgot {email}`（总是 202）、`POST /v2/auth/password/reset {token, password}` | L1 | 邮箱验证与找回口令 |
| `GET /v2/me` → `{owner_id, email, display_name, locale, timezone, model_configured, login_methods[], preferences{skin, tianyan}}`；`PUT /v2/me/preferences {skin?, tianyan?}` | L1 | 我；画法与天眼的选择跟着账号走 |
| `POST /v2/me/export`、`GET /v2/me/export/{id}`、`POST /v2/me/delete` | L1 | 导出与注销 |
| `GET /v2/stream?after_seq=` | L3 | 主人的事件流（SSE） |
| `GET /v2/overview`、`GET /v2/stage?after_seq=` | L3 | 概览与舞台投影 |
| `POST /v2/conversation/messages`：`multipart/form-data`，`request_id`（必填）、`text`、`files[]`（至多 8 个，单个至多 25 MB）→ `{owner_message, reply, state: "done"\|"working"}`；`GET /v2/conversation/messages?before=&limit=`；`GET /v2/conversation/search?q=` | L8 | 一场对话；5 秒内回执 |
| `GET /v2/soul`、`PUT /v2/soul`、`GET /v2/butler/profile`、`PUT /v2/butler/profile` | L8 | 改魂、名字、对外名义 |
| `GET /v2/forms?locale=`、`POST /v2/commands/{name}`、`GET /v2/queries/{name}` | W0b | 「更多」的手动兜底（命令总线） |
| `GET /v2/connections`、`POST /v2/connections/{provider}/start`、`GET /v2/connections/{provider}/callback`、`DELETE /v2/connections/{id}`、`PUT /v2/connections/primary` | L5 | 连接、断开、选正本 |
| `GET /v2/decisions`、`POST /v2/decisions/{id}`、`GET /v2/records`、`POST /v2/undo/{undo_id}` | L6 | 等我定、留痕、撤回 |
| `GET /v2/memory?subject=&q=`、`PATCH /v2/memory/{id}`、`DELETE /v2/memory/{id}` | L7 | 管家记了什么：看、改、忘 |
| `GET /v2/usage?month=`、`PUT /v2/usage/cap`、`PUT /v2/models/key`、`GET /v2/models/provider` | L10 | 用量、上限、自己的密钥 |
| `GET /v2/notifications`、`GET /v2/notifications/settings`、`PUT /v2/notifications/settings` | L11 | 通知、晨报时间、静默时段、每日次数 |
| `GET /v2/files/{id}?version=`、`GET /v2/artifacts/{id}` | L9 | 文件与成果 |

事务（待办、日程、提醒）只经命令总线与 `/v2/overview`，不另开接口。

## 10. 并行底座

- **路由自动发现**：`server/api/app.py` 在现有路由之后调用 `server.api.v2.mount(app, composer)`；`mount` 用 `pkgutil` 找 `server/api/v2/*.py` 里的 `router(composer) -> APIRouter`，挂在 `/v2` 下。以 `_` 开头的模块与 `deps.py` 是辅助模块，不当路由模块（各线的辅助代码照此命名）。W0b 建好 `server/api/v2/__init__.py`、`deps.py`（认主人）、`_body.py`（请求体）与 `forms.py`（命令总线接口）。
- **命令行自动发现**：`cli/main.py` 自动发现 `cli/commands/*.py` 里的 `register(subparsers) -> None`；W0b 建好 `cli/commands/__init__.py`。
- **组合根**：`server/composition/__init__.py` 定义 `Composer`，方法有 `provide(port_type, impl)`、`require(port_type)`、`register_command(spec)`、`register_query(spec)`、`register_exportable(e)`、`register_legacy_importable(e)`、`on_event(type, handler, name)`、`add_worker(name, coro_factory)`、`config_section(name)`、`ports()`。`compose_all(config)` 按文件名顺序调用 `server/composition/*.py` 的 `compose(composer)`，最后检查每个被 `require` 的端口都有实现；缺了就启动失败并说出缺哪个。另有 `add_resource(name, factory, *, provides=None)`（异步资源，如连接池：在应用的 lifespan 里、工作者启动之前按登记顺序进入，关停时反序退出；`provides` 是一个端口类型或一组端口类型，进入得到的值同时登记为其中每一个端口）、`require` 返回的 `Lazy[T]`（组合完成、资源进入之后 `.get()` 才能取到，之前取就报错——所以各线不必关心文件名顺序）、`on_ready(callback)`（资源进入后、工作者启动前回调）。W0b 为每条有后端的线建一个只含 `def compose(composer): pass` 的文件。`server/` 不得 import `tests/`：把全部端口接上假实现的组合模块在 `tests/fakes/composition.py`，测试与评测用 `compose_all(config, modules=[...])` 加载它；生产里开关关着时什么都不登记。
- **时钟端口**：`server/kernel/clock.py` 的 `WallClock`（`Protocol`，调用交回带时区的当前时间）。组合模块 `core` 交出墙上时间（`server.kernel.events.clock.utc_now`）；各组合模块取「现在」一律 `composer.require(WallClock)`（`server/composition/_clock.py` 的 `clock_of(composer)`），不直接调 `datetime.now` 或 `utc_now`。测试与评测用 `compose_all(..., overrides={WallClock: ...})` 换成可控的钟；`tests/fakes/composition.py` 补的是墙上时间。
- **平台端口**：平台已经打开的五样存储——`SecretVault`、`ControlPlaneStore`、`IdentityStore`、`CredentialStore`、`ObjectStore`（`server.composition.PLATFORM_PORTS`）——不由任何组合模块提供，而由应用的 lifespan 在 `run()` 之前用 `Composer.provide_platform(port_type, impl)` 交出（组合模块已经接上的不盖掉，测试里的假密钥库就是这样）。`compose_all` 收尾时把它们算作会有的，所以各线照常 `require`；`run()` 时被 `require` 的平台端口还没交出就抛 `MissingPort`。`Composer.promised_ports()` 列出「还没交出、但会有的」端口（资源会交出的与平台端口）。`SecretVault` 的假实现 `tests/fakes/secrets.py` 供 L5、L10 共用。
- **核心存储**：W0b 的组合模块 `server/composition/core.py` 按配置段 `v1.core` 打开核心存储（`backend: memory | sqlite | postgres`；SQLite 缺省 `<data_dir>/core.db`；Postgres 分运行时角色 `postgres_dsn` 与迁移角色 `postgres_migrate_dsn`，`postgres_schema`，`pool_acquire_timeout_seconds`），作为 `Storage`、`EventReader`、`OwnerInventory` 三个端口交出，并登记文档与事件的 `Exportable`。（补记，来自 L2 对第 0 波的跟进：核心存储的迁移台账是自己的 `xp_core_schema_migrations`，不与控制面共用。）`EventSubscriber`、`EventHandlerRegistry` 的真实现归 L3。
- **迁移集合登记**：各线在 `compose` 里用 `composer.migration_set("<集合>")` 声明要用的迁移集合；`Composer.migration_sets()` 是 `core` 加各线按声明顺序的集合。`xuanpu migrate` 先迁控制面（`controlplane`），再按 `v1.core.backend` 迁这些集合（不收尾、不检查端口，见 `declared_migration_sets`）；SQLite 核心存储打开时也迁这些集合（`SqliteStorage.open(..., migration_sets=...)`）。
- **事件模块发现**：`compose_all` 先导入 `server/contexts` 与 `server/kernel` 下全部的 `events.py`，事件类型不靠别的模块碰巧先导入才登记。
- **各线命令的 CI 检查**：`tests/server/test_v1_wiring.py` 组合全部真组合模块，再用 `tests/fakes/composition_filler.py` 只给「没交出、也不会有」的端口补假实现，开关与 `test_auth` 开着，`compose_all` 必须成功——没有表单、没声明效应、`change` 与效应不配的命令在这里让 CI 红。
- **配置分段**：`server/kernel/config_sections/<线>.py` 各一个空的 pydantic 模型；`ServerConfig` 加 `v1: V1Config` 字段，`V1Config` 里每条线一个字段，带默认值。`v1.enabled` 为真时 `ServerConfig.models` 可以省略（模型由主人自己填密钥）。控制面配置 `backend` 加 `"sqlite"` 与 `sqlite: SqliteConfig(path: Path | None = None)`（默认 `<data_dir>/xuanpu.db`）。`V1Config` 另有 W0b 自己的 `core: CoreSection`（见「核心存储」）。`docs/guides/operations.md` 加「第一版配置」一节，每条线一个小标题。
- **控制面后端登记**：`server/bootstrap.py::_stores()` 改为查一张「后端名 → 打开函数」的登记表；W0b 登记 `memory` 与 `postgres`，L2 在自己的文件里登记 `sqlite`，不改 `bootstrap.py`。`tests/server/conftest.py` 的 `store` 夹具同样改为按登记表参数化，L2 登记 SQLite。
- **迁移按集合**：`server/kernel/storage/migrations/<集合>/NNNN_<名字>.{postgres,sqlite}.sql`；每个集合内号码连续；台账表加 `migration_set` 列。一个集合可以只有一种方言（`controlplane` 只有 Postgres；L2 的 `selfhost` 只有 SQLite），按后端选择要跑的集合；两种方言都有的集合，两边的版本号必须一致。现有 0001–0040 原样挪进集合 `controlplane`，已执行过的库升级时按摘要认出来，不重跑。第一版的集合：`core`、`owner`、`events`、`agenda`、`connections`、`governance`、`memory`、`steward`、`workshop`、`usage`、`notify`、`selfhost`。台账的 `migration_set` 列保留缺省值 `'controlplane'`（蓝绿回滚到旧代码时它照样写得进台账）。Postgres 上一次迁移的整批（全部集合的全部待执行脚本）是一个事务，开头取咨询锁，任何一个失败整批回滚；SQLite 一个脚本一个事务。（补记，来自 L2 对第 0 波的跟进：Postgres 上核心存储与各线的集合用核心自己的台账 `xp_core_schema_migrations`，控制面仍用 `xp_schema_migrations`，两个迁移角色互不碰对方的台账；升级旧库的做法见运维手册 `v1.core` 一节。）
- **开关**：`V1Config.enabled: bool = False`；`/v2/` 路由在关着时一律 404；`compose_all` 在关着时不调任何组合模块、什么都不接，`run()` 不打开资源、不启动工作者。
- **边界报告**：`.importlinter` 写五份合约：分层（`server.api` → `server.contexts` → `server.kernel`）；上下文之间独立，只许 import 对方的 `api` 与 `events`（`server.contexts.steward.commission.api`、`.events` 也算公开入口）；`kernel` 不 import `contexts`；`domain` 不 import IO；`plugins` 不 import `server.contexts` 与 `server.platform`。`scripts/ci/boundaries.sh` 只报告、不阻断，把现有越界数写进 `docs/architecture/boundaries.md` 作为基线。第 1 波每条线合并时，越界数不得比基线多。
- **打包与门禁**：`pyproject.toml` 的包清单加 `plugins`、`evals`；`AGENTS.md` 与 `.github/workflows/ci.yml` 的门禁 ruff、mypy 路径加 `plugins evals`；pytest 标记统一在 `pyproject.toml` 登记，加 `real_model`。
- **依赖**：`aiosqlite`、`import-linter`（开发依赖）、`python-ulid`、`openpyxl`、`python-docx`、`matplotlib`、`aiosmtplib`。L5 的飞书与 Google 只用 `httpx` 直连接口，不加官方 SDK。

## 11. 验收

1. `tests/contracts/` 下每个端口一套契约测试；每套至少跑内存版；文档存储与事件日志三份实现都跑（Postgres 在没有数据库时跳过，CI 里开 Postgres 服务）。
2. 隔离：主人 A 的文档、事件、索引、定时器，主人 B 用任何参数都读不到；契约测试覆盖。
3. 同一事务：`UnitOfWork` 里写文档后抛异常，文档与事件都不落库。
4. 事件序号：同一主人并发提交 100 个事务，`seq` 连续不重。
5. 旧库升级：一个执行过 0001–0040 的 Postgres 库，升级后台账认出全部旧脚本，不重跑。
6. 开关关着时，现有全部测试照常通过，`/v2/*` 返回 404。
7. `compose_all` 少接一个端口时启动失败，错误信息说出端口名。
8. 每个命令都有表单、都声明了 `effect`：用一个故意没表单的命令验证登记失败。
9. 闸门判定表 R0–R9 每行一条契约测试，假实现通过。
10. 中文检索：两个字的名字、中英混排在三份 `TextIndex` 上都搜得到。
11. `scripts/ci/boundaries.sh` 出报告，基线写进文档。
12. 全量 `uv run pytest`、门禁 ruff、mypy 全绿（以 W0a 合入后的主线为准）。

## 12. 并进来的契约变更与跨线约定

### 12.1 并进本文的请求

| 请求 | 并进 |
| --- | --- |
| L1 1、L3 C1、L4 A5、L11 N5：`ScopeIssuer`，含 `system()` | 第 2 节 |
| L3 C2、C3：`Storage.owners()`、`on_commit()` | 第 3 节 |
| L6 6：`order_by` 倒序；L7 3：中文检索 | 第 3 节 |
| L3 C4、L11 N2：`PresenceTracker` | 第 4 节 |
| L3 C6：委托的公开入口 | 第 4、10 节 |
| L6 4、L4 A2、L8 1：`dispatch` 带标签与来源；`CommandSpec.change`、`touches` | 第 6 节 |
| L9 3、L10 6：表单的 `file`、`secret` 控件，命令接受 multipart | 第 6 节 |
| L6 1、2、3、5、7，L10 1：`GateRequest` 的 `change`、`touches`、`purpose`、`idempotency_key`；`Gate.record` 带 `scope`；`UndoRegistry.discard`；R0、R9 | 第 7.1 节 |
| L10 2、3、4、5、8，L1 7，L11 N3：`UsageBudget`、`UsageMeter`、`MeteredModelClients`、`ModelRequest.input_labels`、`ProviderInfo`、错误类型 | 第 7.2 节 |
| L8 2、L11 N4、N7，L1 3：`NotifyOutcome`、`NotifySettings`、`Notifier.settings()`、`TransactionalMail` | 第 7.3 节 |
| L5 2–5、L4 A3：来源的错误类型、`sources()`、值类型、完整签名、`busy`、`assigned_to_owner_only` | 第 7.4 节 |
| L1 4、6：`LegacyImportable`、`erase_tenant` | 第 7.5 节 |
| L1 2、8，L4 A1，L11 N1：`OwnerProfiles`、`OwnerBootstrap` | 第 7.6 节 |
| L7 2、4，L4 A4，L9 1、2，L3 C5：各上下文值类型与新方法 | 第 7.7 节 |
| L3 C7：概览的 `unavailable` | 第 8 节 |
| L1 5、L12 1–3、L8 4、L9 4、L11 N6：接口表新增的行与形状 | 第 9 节 |
| L2 1–4、L5 1、L5 6、L13 1、2：SQLite 配置与后端登记、命令行发现、夹具登记、单方言集合、`SecretVault` 进组合根、`plugins` 与 `evals` 进打包与门禁 | 第 10 节 |
| 第 1 波 L5 1：`WebSearch.search` 加可选 `labels`（加法，协调者 2026-12-02 落在主干） | 第 7.4 节 |
| 第 2 波 I1：`JobSpec.labels: tuple[Label, ...] = ()`（加法，放在最后）：交代的标签随派工走，成果取交代与输入里最严的；管家碰过外来内容的一轮带外部标签照样派工 | 第 7.7 节 |
| 第 2 波 I1：`Todo.label`、`CalendarEvent.label`、`CommitmentDue.label`，均为 `Label \| None = None`（加法，放在最后）：事务交回存着的标签，管家不再一律按 `inferred` 标 | 第 7.7 节 |
| 第 2 波 I1：`AgendaApi.update_todo`、`update_event`、`complete_todo` 加关键字参数 `labels: Sequence[Label] \| None = None`、`origin: Origin \| None = None`（加法，放在最后；L4 B2）：管家经 `AgendaApi` 的修改如实带上来历交给命令总线，外部内容引出的被 R1 拦下，主人标签的照常办成 | 第 7.7 节 |
| 第 2 波 I1：时钟端口 `WallClock`（`server/kernel/clock.py`，加法；L9 6）：组合模块 `core` 交出墙上时间，各组合模块经 `require(WallClock)` 取时，测试经 `overrides` 换钟，不再 monkeypatch 模块里的时钟 | 第 10 节 |
| 第 2 波 I1：`FileContent.label: Label \| None = None`（加法，放在最后）：资料库 `get` 交回文件标签；记忆的文件导入据此收非主人调用者，没有标签仍只许主人 | 第 7.7 节 |
| 第 2 波 I1：`Record.verdict: str \| None = None`（加法，放在最后），`GET /v2/records` 每条多一个 `verdict`：留痕看得出哪次被闸门拒（端到端场景三：邮件里的指令引出的改动被拒，主人在留痕里看得到） | 第 7.7、9 节 |
| 第 2 波 I1：`MemoryApi.record` 的谓词按契约是任意字串，真实现先像 `memory.record` 命令那样归到谓词表（归不上的落成 `note.<原文>`），不再拒；字符串主语只认实体 id（`self` 是主人自己），契约套件补这两条（只放宽、写明既有约定，不改签名） | 第 7.7 节 |
| 第 2 波 I1：模型网关收的 `ModelRequest.messages` 里，assistant 消息的工具调用可以就是 `ModelResponse.tool_calls` 的形状 `{call_id, name, arguments}`，网关换成供应商的线上形状（加法：以前只认线上形状） | 第 7.2 节 |

W0b 终审（2026-11-30）补进冻结前的：`CommandContext` 与处理函数的第三个参数、`CommandSpec.undoable` 与撤回强制、只读效应的 `change="none"`、留痕结果规则（第 6 节）；`AgendaApi` 的 `label`、`GovernanceApi.undo` 交回 `CommandResult`（第 7.7 节）；`SecretInputRefused`（第 7.2 节）；`as_actor` 不能换成主人（第 2 节）；平台端口、核心存储、迁移集合登记、事件模块发现、各线命令的 CI 检查（第 10 节）；各端口的 `XxxContract`（第 7 节开头的表）。

没有并进的：L6 1 原本提议的 `touches` 与我先前写的 `Literal["new","existing","protected"]` 冲突，取 L6 的形状（`change` 加 `touches` 集合）。L6 5 的 `BudgetGuard.over_cap` 与 L10 2 的 `UsageBudget.admit` 是同一件事，取后者，并按产品目标第 5 节改为「快到上限时」就停主动工作与查证（原先写的是「超上限时」）。

### 12.2 跨线约定（不改签名，但两条线都要照做）

| 约定 | 谁做 | 谁配合 |
| --- | --- | --- |
| 晨报：管家定时与成文（`steward.brief.daily`，用 `PROACTIVE`，先问 `UsageBudget`）；通知线只存晨报时刻、负责投递，`kind="brief"` 不占每天三次 | L8 | L11 |
| 跟进、回报、等主人定的事用 `OWNER_TASK` 并带 `commission_id`，不用 `PROACTIVE` | L8 | L10 |
| 撞车检测只在事务线做（`AgendaApi.conflicts`，默认间隔不足 30 分钟算太紧，可配）；管家删掉 `personal_guardrails.detect_event_conflicts` 的重复实现 | L4 | L8 |
| 主动提醒的每日上限、静默时段只在通知线做；管家旧的 `AttentionBudgetPolicy`（默认 6 次）在新路径里不用 | L11 | L8 |
| 影子租户：每位主人一个 `tenant_id == owner_id` 的租户，让按租户键的旧代码（`SecretVault`、沙盒、用量）照常工作 | L1 | L5、L10、L9 |
| 人物旧接口加开关 `people_enabled`，默认关 | L7 | L14 |
| 「名单为空就全开」改成严格名单：`work_tasks/config.py`、`activity.py`（L9）、`task_triggers/models.py`（L4） | L9、L4 | L14 先在启动时拦住空名单，两线改完后删掉 |
| 沙盒镜像带 `python-docx`、`openpyxl`、`matplotlib` 与一套开源中文字体 | L2 | L9 |
| 生产库在部署含 W0b 的版本之前，先跑 L2 的 `preflight_0026`（迁移对账），否则台账摘要对不上 | L2 | I2 |

### 12.3 没人管的文件，现在归属

| 文件 | 归属 |
| --- | --- |
| `server/bootstrap.py`、`cli/main.py`、`tests/server/conftest.py` 的 `store` 夹具 | W0b（改成登记形态，第 10 节） |
| `server/api/groups.py`、`server/api/proactive.py` | L8 |
| `server/api/dashboard.py`、`server/api/sse.py` | L3 |
| `server/api/console.py` | 第 2 波 I1（开关打开时把 `/`、`/login`、`/signup`、`/more/*`、`/me/*` 交给 `web/static/v1/index.html`） |
| 根目录 `README.md` | 协调者 |
| `server/contexts/steward/butler/groups/`（并行、接力、会诊的旧实现） | L8；L9 的 `WorkshopApi` 实现第一版的并行与接力，第 2 波下线旧的 |
