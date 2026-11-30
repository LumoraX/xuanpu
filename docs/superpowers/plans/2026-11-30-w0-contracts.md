# W0b 契约与并行底座 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 冻结第一版各条线共用的类型、端口与 HTTP 形状，给每个端口配上假实现与契约测试，并把公共热点文件改成登记形态，让第 1 波 14 条线能同时开工、互不改对方的文件。

**Architecture:** 端口一律是 `typing.Protocol`，放在 `server/kernel/**/ports.py` 与 `server/contexts/*/api.py`；存储底座（通用文档存储 + 事件日志，同一事务提交）有内存、SQLite、Postgres 三份真实现；其余端口只给内存假实现。组合根 `Composer` 按文件发现各线的 `compose()`，`/v2/` 路由与命令行子命令按文件发现，控制面后端按登记表打开，全部由开关 `product_v1.enabled` 关着。

**Tech Stack:** Python 3.12、pydantic 2、FastAPI、asyncpg、aiosqlite、python-ulid、pytest-asyncio（`asyncio_mode = "auto"`）、import-linter。

**Spec:** [`docs/superpowers/specs/2026-11-30-w0-contracts.md`](../specs/2026-11-30-w0-contracts.md)（签名以它为准，下文写「规范第 N 节」即指它）；总设计稿 [`2026-11-30-v1-program.md`](../specs/2026-11-30-v1-program.md)。

## Global Constraints

- 每个模块顶部 `from __future__ import annotations`；全部 module / class / function 写中文 docstring。
- 文件 ≤ 800 行（警戒 500），函数 ≤ 80 行，圈复杂度 ≤ 10。
- 业务代码禁止 `os.getenv`；配置经构造函数注入。
- 禁止 silent fallback：查不到、版本冲突、端口缺失都抛明确的异常。
- 规范里的签名一个字都不改；本计划只补规范没写的辅助类型（`Page`、`Hit`、`BlobRef`、`Timer`、`RenderedForm`、`ExportSink`、`ImportReport`）。
- 开关默认关：`V1Config.enabled = False`。关着时现有全部测试必须照常通过。
- 只碰总设计稿第 5 节 W0b 名下的文件。
- 完成定义：`uv run pytest`、`uv run ruff check --select F,S108,I,TC server web cli spec sdk finance tests`、`uv run mypy server web cli spec sdk finance` 全绿（Task 14 起门禁路径加 `plugins evals`）。

## Review Focus

1. **按 id 越权读**：主人 B 拿着主人 A 文档的 `id` 调 `get`、`delete`、`query(where={"id": ...})`，必须查不到、删不掉；三份实现都要测。（Task 3、4、5）
2. **Postgres 的行级安全被表的属主绕过**：平台用表的属主账号连库时 RLS 默认不生效，必须 `FORCE ROW LEVEL SECURITY` 并测「不设 `xp.owner_id` 时查不到任何行」。（Task 5）
3. **事务回滚后序号空洞或重复**：事务里 `append` 了事件后抛异常，下一个事务的 `seq` 必须紧接上一个已提交的号。（Task 3、4、5）
4. **旧库升级重跑迁移**：执行过 0001–0040 的库改成按集合之后不能重跑任何旧脚本，摘要不符要报错而不是覆盖。（Task 2）
5. **开关关着时漏出 `/v2/`**：关着时 `/v2/` 下任何路径（包括不存在的）都是 404，不是 401 或 405，免得暴露接口存在。（Task 12）

---

### Task 1: 作用域、标签与签发

**Files:**
- Create: `server/kernel/scope.py`
- Create: `tests/fakes/__init__.py`、`tests/fakes/scope.py`
- Test: `tests/contracts/test_scope.py`

**Interfaces:**
- Produces: 规范第 2 节的 `OwnerId`、`Compartment`、`Actor`、`Scope`、`Trust`、`Sensitivity`、`Label`、`ScopeIssuer`；`OwnerInactive(PlatformError)`；`new_owner_id() -> OwnerId`（`"own_" + ULID`）；`OWNER_LABEL = Label(Compartment.private(), "owner")`、`EXTERNAL_LABEL = Label(Compartment.private(), "external")`；`tests/fakes/scope.py` 里的 `scope_for(owner: str = "own_a", actor: Actor | None = None) -> Scope`、`system_scope(owner: str, actor_id: str) -> Scope`、`FakeScopeIssuer(inactive: set[str] = set())`。

- [ ] **Step 1: 写失败的测试**

```python
def test_scope_is_frozen_and_hashable():
    s = scope_for("own_a")
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.owner_id = "own_b"  # type: ignore[misc]
    assert hash(s) == hash(scope_for("own_a"))

def test_realm_compartment_requires_id():
    with pytest.raises(ValueError):
        Compartment(kind="realm")

def test_as_actor_keeps_owner_and_compartment():
    s = scope_for("own_a").as_actor(Actor("artisan", "doc"))
    assert (s.owner_id, s.compartment, s.actor.kind) == ("own_a", Compartment.private(), "artisan")

def test_new_owner_id_shape():
    assert re.fullmatch(r"own_[0-9A-HJKMNP-TV-Z]{26}", new_owner_id())

async def test_issuer_system_scope_and_inactive_owner():
    issuer = FakeScopeIssuer(inactive={"own_x"})
    s = await issuer.system("own_a", actor_id="dispatcher")
    assert (s.actor.kind, s.actor.id) == ("system", "dispatcher")
    with pytest.raises(OwnerInactive):
        await issuer.owner("own_x")
```

- [ ] **Step 2:** 运行 `uv run pytest tests/contracts/test_scope.py -v`，预期 FAIL：`ModuleNotFoundError: server.kernel.scope`。
- [ ] **Step 3:** 实现；`Compartment.__post_init__` 校验 `realm_id` 与 `kind` 一致；`Actor` 的 `kind="butler"` 时 `id` 必须是 `"butler"`。
- [ ] **Step 4:** 再跑，预期 PASS。
- [ ] **Step 5:** 提交：`W0b：作用域、标签与签发协议`。

### Task 2: 迁移按集合

**Files:**
- Modify: `server/kernel/storage/controlplane/schema.py`
- Create: `server/kernel/storage/migrations/__init__.py`、`server/kernel/storage/migrations/runner.py`
- Move: `server/kernel/storage/controlplane/migrations/*.sql` → `server/kernel/storage/migrations/controlplane/NNNN_<名字>.postgres.sql`（`git mv`，内容不动）
- Create: 规范第 10 节列出的其余集合各一个目录，放 `README.md` 写明归哪条线、有哪几种方言
- Modify: `tests/server/plugins/test_final_audit_fixes.py`（迁移路径）
- Test: `tests/contracts/test_migration_sets.py`

**Interfaces:**
- Produces: `load_set(name: str, dialect: Literal["postgres", "sqlite"]) -> list[Migration]`；`all_sets() -> set[str]`；`async apply_postgres(conn, namespace, sets: Sequence[str]) -> list[Migration]`；`async apply_sqlite(conn: aiosqlite.Connection, sets: Sequence[str]) -> list[Migration]`；台账表 `schema_migrations(migration_set, version, name, checksum, applied_at)`，主键 `(migration_set, version)`。`schema.py` 的 `load_migrations()`、`latest_version()` 保留，改为读集合 `controlplane` 的 Postgres 方言。

- [ ] **Step 1: 写失败的测试**

```python
def test_each_set_is_contiguous_per_dialect():
    for name in all_sets():
        for dialect in ("postgres", "sqlite"):
            versions = [m.version for m in load_set(name, dialect)]
            assert versions == list(range(1, len(versions) + 1)), (name, dialect)

def test_two_dialect_sets_have_same_versions():
    for name in all_sets():
        pg, lite = load_set(name, "postgres"), load_set(name, "sqlite")
        if pg and lite:
            assert [m.version for m in pg] == [m.version for m in lite], name

def test_single_dialect_sets_are_declared():
    assert load_set("controlplane", "sqlite") == []      # SQLite 版由 L2 用 selfhost 集合补
    assert load_set("selfhost", "postgres") == []

async def test_legacy_ledger_upgrades_without_rerun(postgres_dsn):
    # 先用旧台账（没有 migration_set 列）执行全部旧脚本，再用新 runner 升级
    assert await apply_postgres(conn, ns, ["controlplane"]) == []

async def test_checksum_mismatch_raises(postgres_dsn):
    with pytest.raises(SchemaError, match="摘要不符"):
        ...
```

- [ ] **Step 2:** 运行，预期 FAIL（`load_set` 不存在）。
- [ ] **Step 3:** 实现 `runner.py`：脚本名 `^(\d{4})_([a-z0-9_]+)\.(postgres|sqlite)\.sql$`；旧台账没有 `migration_set` 列时，在同一事务里加列（默认 `'controlplane'`）并换主键；咨询锁沿用 `_lock_key`。
- [ ] **Step 4:** 跑 `uv run pytest tests/contracts/test_migration_sets.py tests/server/test_controlplane_migrations.py -v`，预期 PASS（没有 Postgres 时相关用例跳过）。
- [ ] **Step 5:** 提交：`W0b：迁移按集合编号，旧台账原样升级`。

### Task 3: 存储端口与内存实现

**Files:**
- Create: `server/kernel/storage/ports.py`、`server/kernel/storage/memory.py`
- Create: `server/kernel/events/__init__.py`、`server/kernel/events/envelope.py`
- Create: `tests/contracts/storage_suite.py`（三份实现共用的契约测试主体）
- Test: `tests/contracts/test_storage_memory.py`

**Interfaces:**
- Consumes: Task 1 的 `Scope`、`Label`。
- Produces: 规范第 3 节的 `Document`、`DocumentStore`、`BlobStore`、`TextIndex`、`UnitOfWork`、`Storage`（含 `owners()`、`on_commit()`）；第 4 节的 `EventEnvelope`、`EventAppender`；`Page[T](items: list[T], next_after: str | None)`、`Hit(id: str, score: float, fields: dict[str, str])`、`BlobRef(key: str, size: int, content_type: str)`；`VersionConflict`、`NotFound`；`MemoryStorage()`。`StorageContract` 是测试基类，子类只实现 `async def make_storage(self) -> Storage`。

- [ ] **Step 1: 写失败的测试**（在 `StorageContract` 里，A、B 分别是 `scope_for("own_a")`、`scope_for("own_b")`）

```python
async def test_owner_b_cannot_read_owner_a_by_id(self):
    doc = await put(storage, A, "agenda.todo", "t1", {"title": "x"})
    assert await storage.documents.get(B, "agenda.todo", "t1") is None
    assert (await storage.documents.query(B, "agenda.todo", where={"id": "t1"})).items == []
    with pytest.raises(NotFound):
        async with storage.unit_of_work(B) as uow:
            await uow.documents.delete(B, "agenda.todo", "t1", expected_version=doc.version)

async def test_new_put_conflicts_when_exists(self): ...      # expected_version=None 两次 → VersionConflict
async def test_stale_version_conflicts(self): ...            # 写成 2 后再用 1 → VersionConflict
async def test_rollback_drops_documents_and_events(self):
    with pytest.raises(RuntimeError):
        async with storage.unit_of_work(A) as uow:
            await uow.documents.put(A, "c", "x", {}, label=OWNER_LABEL, expected_version=None)
            uow.events.append("test.Happened", {}, label=OWNER_LABEL)
            raise RuntimeError
    assert await storage.documents.get(A, "c", "x") is None
    assert await reader.read(A) == []

async def test_seq_contiguous_after_rollback(self): ...      # 提交、回滚、提交 → seq == [1, 2]
async def test_concurrent_commits_get_unique_contiguous_seq(self):
    await asyncio.gather(*(commit_one_event(A) for _ in range(100)))
    assert [e.seq for e in await reader.read(A, limit=1000)] == list(range(1, 101))

async def test_query_where_ops_and_desc_order(self): ...     # $in、$lt、$gte；order_by="-due" 倒序
async def test_query_pages_with_after(self): ...             # limit=2 翻三页拿全 5 条，不重不漏
async def test_text_index_is_owner_scoped(self): ...         # A 建的索引 B 搜不到
@pytest.mark.parametrize("text,query", [("老张说预算口径要改", "老张"), ("和 Acme 的王总吃饭", "王总"), ("和 Acme 的王总吃饭", "acme")])
async def test_text_index_finds_chinese_and_mixed(self, text, query): ...
async def test_blob_roundtrip_and_isolation(self): ...
async def test_owners_lists_only_owners_with_data(self): ... # 只写过 A → [A]
async def test_on_commit_called_with_max_seq(self): ...      # 一次提交三条事件 → 回调 (A, 3)；回滚不回调
```

- [ ] **Step 2:** 运行 `uv run pytest tests/contracts/test_storage_memory.py -v`，预期 FAIL。
- [ ] **Step 3:** 实现端口与 `MemoryStorage`：`UnitOfWork` 把改动攒在本地，`__aexit__` 无异常时整体应用；`seq` 提交时按主人分配；`append` 先只校验名字形如 `"<ctx>.<Name>"`（Task 6 收紧）；`where` 用了规范以外的操作符抛 `ValueError`。
- [ ] **Step 4:** 再跑，预期 PASS。
- [ ] **Step 5:** 提交：`W0b：存储端口与内存实现`。

### Task 4: SQLite 实现

**Files:**
- Create: `server/kernel/storage/sqlite/__init__.py`、`documents.py`、`blobs.py`
- Create: `server/kernel/storage/migrations/core/0001_documents_and_events.sqlite.sql`
- Test: `tests/contracts/test_storage_sqlite.py`

**Interfaces:**
- Consumes: Task 2 的 `apply_sqlite`，Task 3 的 `StorageContract`。
- Produces: `async SqliteStorage.open(path: Path, *, blob_dir: Path) -> SqliteStorage`；`async close()`。

- [ ] **Step 1:** 写 `class TestSqlite(StorageContract)`，`make_storage` 在 `tmp_path` 下开库；另加 `test_reopen_keeps_data_and_seq`：关库重开后文档还在，下一条事件的 `seq` 接着上一条。
- [ ] **Step 2:** 运行，预期 FAIL。
- [ ] **Step 3:** 实现：表 `xp_documents`（主键 `owner_id, collection, id`）、`xp_events`（主键 `owner_id, seq`，`event_id` 唯一）、`xp_event_seq`、FTS5 虚表 `xp_text_index`（`tokenize="trigram"`；查询不足三个字时退到对 `text` 列的 `LIKE`）。写事务用 `BEGIN IMMEDIATE`；JSON 列存文本，`where` 翻译成 `json_extract`。`BlobStore` 落在 `blob_dir/<owner_id>/<key>`，`key` 含 `..` 或是绝对路径直接拒绝。
- [ ] **Step 4:** 再跑，预期 PASS。
- [ ] **Step 5:** 提交：`W0b：文档存储与事件日志的 SQLite 实现`。

### Task 5: Postgres 实现

**Files:**
- Create: `server/kernel/storage/postgres/__init__.py`、`documents.py`
- Create: `server/kernel/storage/migrations/core/0001_documents_and_events.postgres.sql`
- Create: `tests/support/__init__.py`、`tests/support/postgres.py`（把 `tests/server/conftest.py` 里的 `_start_postgres` 与 `postgres_dsn` 挪来）
- Modify: `tests/server/conftest.py`（改为从 `tests.support.postgres` 引入，行为不变）
- Create: `tests/contracts/conftest.py`
- Test: `tests/contracts/test_storage_postgres.py`

**Interfaces:**
- Produces: `PostgresStorage(pool: asyncpg.Pool, namespace: SqlNamespace, *, blobs: ObjectStore, clock=None)`，以及打开时核对角色的 `PostgresStorage.open(...)`（2026-11-30 执行时定：对象元数据要进同一事务，所以接字节后端 `ObjectStore` 而不是 `BlobStore`）。

- [ ] **Step 1:** 写 `class TestPostgres(StorageContract)`，另加：

```python
async def test_rls_hides_rows_without_owner_setting(pool):
    await put(storage, A, "c", "x", {})
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM xp_documents") == 0
```

- [ ] **Step 2:** 运行，预期 FAIL（没有 Postgres 时整组跳过，原因写「没有可用的 Postgres」）。
- [ ] **Step 3:** 实现：每个事务开头 `SELECT set_config('xp.owner_id', $1, true)`；三张表 `ENABLE` 并 `FORCE ROW LEVEL SECURITY`，策略 `owner_id = current_setting('xp.owner_id', true)`；`seq` 用 `INSERT ... ON CONFLICT (owner_id) DO UPDATE SET last_seq = xp_event_seq.last_seq + $n RETURNING last_seq`；`TextIndex` 用 `pg_trgm`（迁移里 `CREATE EXTENSION IF NOT EXISTS pg_trgm`）；`owners()` 用一个不受 RLS 约束的安全定义函数只返回 `owner_id`。
- [ ] **Step 4:** `XUANPU_TEST_PG_DSN=... uv run pytest tests/contracts -v`，预期 PASS。
- [ ] **Step 5:** 提交：`W0b：文档存储与事件日志的 Postgres 实现，按主人开行级安全`。

### Task 6: 事件类型登记、读取、订阅与在线状态

**Files:**
- Create: `server/kernel/events/registry.py`、`server/kernel/events/ports.py`、`server/kernel/events/memory.py`
- Modify: Task 3–5 的三份存储（`append` 改为校验登记）
- Create: `tests/fakes/events.py`
- Test: `tests/contracts/test_events.py`

**Interfaces:**
- Produces: `event_type(name: str) -> Callable[[type[M]], type[M]]`；`registered(name) -> type[BaseModel]`；`UnknownEventType`；规范第 4 节的 `EventReader`、`EventSubscriber`、`EventHandlerRegistry`、`PresenceTracker`；三份存储都实现 `EventReader`；`InMemoryEventBus` 实现 `EventSubscriber` 与 `EventHandlerRegistry`；`FakePresence(online: set[str] = set())`。

- [ ] **Step 1: 写失败的测试**

```python
def test_unregistered_type_rejected(): ...       # append("nope.X", ...) → UnknownEventType
def test_payload_validated(): ...                # 不合模型 → pydantic.ValidationError，事务回滚
async def test_subscribe_replays_then_streams(): # after_seq=2 先收到 3..5，再收到新提交的 6
async def test_handler_dedup_by_event_id():      # 同一事件投两次，handler 只执行一次
async def test_handler_order_within_owner():     # 同一主人的事件按 seq 顺序交给 handler
async def test_fake_presence(): ...              # online / last_seen 按主人分开
```

- [ ] **Step 2–4:** 跑失败 → 实现（测试专用类型 `test.Happened` 在 `tests/fakes/events.py` 登记）→ 跑通过；再跑 Task 3–5 的契约测试，仍 PASS。
- [ ] **Step 5:** 提交：`W0b：事件类型登记、读取、进程内订阅与在线状态`。

### Task 7: 持久定时端口与假时钟

**Files:**
- Create: `server/kernel/workflow/__init__.py`、`ports.py`、`events.py`
- Create: `tests/fakes/scheduler.py`、`tests/contracts/scheduler_suite.py`
- Test: `tests/contracts/test_scheduler.py`

**Interfaces:**
- Produces: 规范第 5 节的 `Scheduler`；`Timer(key: str, at: datetime, topic: str, payload: dict[str, Any])`；事件类型 `workflow.TimerFired`（payload `{key, topic, payload, late_by_seconds}`）；`FakeClock(now: datetime)` 带 `advance(seconds: float)`；`FakeScheduler(clock, storage)`；`SchedulerContract`（L3 的真实现也要过）。

- [ ] **Step 1: 写失败的测试**

```python
async def test_reschedule_same_key_replaces(): ...    # 同 key 调两次，只触发一次，时间以后一次为准
async def test_cancel_returns_false_when_absent(): ...
async def test_fires_once_with_late_by(): ...          # 时钟跳过 90 秒 → 一条事件，late_by_seconds == 90
async def test_pending_is_owner_scoped(): ...
```

- [ ] **Step 2–4:** 跑失败 → 实现 → 跑通过。
- [ ] **Step 5:** 提交：`W0b：持久定时端口与假实现`。

### Task 8: 命令总线与表单

**Files:**
- Create: `server/kernel/commands.py`、`server/kernel/forms.py`
- Create: `server/kernel/gate/ports.py` 里命令总线要用的 `EffectClass`、`Origin`、`UndoHandle`（Task 9 补全该文件）
- Create: `spec/forms/v1.schema.json`
- Test: `tests/contracts/test_commands.py`、`tests/spec/test_forms_schema.py`

**Interfaces:**
- Produces: 规范第 6 节的 `Change`、`Protected`、`CommandSpec`、`FormSpec`、`CommandBus`、`CommandResult`、`QuerySpec`；`FormField(name: str, kind: <规范第 6 节的十一种控件>, label: dict[str, str], required: bool, options: tuple[str, ...] = (), ref: str | None = None)`；`form_from_model(model: type[BaseModel], *, section: str, overrides: Mapping[str, FormField] = {}) -> FormSpec`（`SecretStr` 字段导出为 `secret`，`BlobRef` 字段导出为 `file`）；`RenderedForm`（`as_json()` 合 `spec/forms/v1.schema.json`）；`InMemoryCommandBus(gate: Gate)`；`CommandNotFound`、`FormMissing`。

- [ ] **Step 1: 写失败的测试**

```python
def test_register_without_form_fails(): ...            # form=None → FormMissing
def test_form_from_model_maps_types():
    form = form_from_model(TodoInput, section="todos")
    assert [(f.name, f.kind, f.required) for f in form.fields] == [("title", "text", True), ("due", "datetime", False)]
def test_secret_and_file_fields(): ...                  # SecretStr → "secret"，BlobRef → "file"
async def test_owner_dispatch_is_owner_said(): ...      # 主人本人调用，记录到的 GateRequest.origin == OWNER_SAID，labels == (OWNER_LABEL,)
async def test_butler_dispatch_without_labels_counts_as_external(): ...   # actor=butler 不传 labels → input_labels 含 EXTERNAL_LABEL
async def test_change_and_touches_flow_into_gate(): ... # CommandSpec(change="delete", touches={"soul"}) → GateRequest 同值
async def test_denied_command_does_not_run(): ...       # 假闸门 deny → handler 未调用，ok=False，reason 非空
async def test_dispatch_unknown_command(): ...          # CommandNotFound
def test_rendered_forms_match_schema(): ...             # 每个 bus.forms("en") 都过 jsonschema
def test_section_must_be_known(): ...                   # section 不在十栏里 → ValueError
```

- [ ] **Step 2–4:** 跑失败 → 实现 → 跑通过。`dispatch` 顺序：找命令 → 校验入参 → 按规范第 6 节的规则拼 `GateRequest` → `deny` 时返回 `ok=False` 带理由 → `allow` 时调 handler。
- [ ] **Step 5:** 提交：`W0b：命令总线与声明式表单`。

### Task 9: 跨线端口与假实现

**Files:**
- Create/Modify: `server/kernel/gate/ports.py`、`server/kernel/models/ports.py`、`server/kernel/notify/__init__.py`、`server/kernel/notify/ports.py`、`server/kernel/connectors/sources.py`、`server/kernel/export.py`、`server/kernel/owner/ports.py`
- Modify: `server/kernel/storage/controlplane/{store,memory,postgres}.py`（加 `erase_tenant`）
- Create: `tests/fakes/{gate,models,notify,sources,export,owner,secrets}.py`、`tests/contracts/gate_suite.py`
- Test: `tests/contracts/test_gate_table.py`、`test_models_port.py`、`test_notify_port.py`、`test_sources_port.py`、`test_export.py`、`test_owner_port.py`；`tests/server/test_controlplane_contract.py` 加 `erase_tenant` 用例

**Interfaces:**
- Produces: 规范第 7.1–7.6 节全部签名与错误类型。辅助类型：`ModelResponse(text: str, tool_calls: list[dict[str, Any]], citations: list[str], usage: Usage)`、`Usage(input_tokens: int, output_tokens: int, cost_estimate: Decimal)`、`ExportSink`（`write_jsonl(name: str, rows: Iterable[dict[str, Any]]) -> None`、`write_file(path: str, data: bytes) -> None`）、`ImportReport(imported: int, skipped: int, notes: tuple[str, ...])`。假实现：`TableGate(budget: UsageBudget)`（按规范 R0–R9 判定）、`FakeUndo(clock)`、`ScriptedModel`、`FakeBudget(state="normal")`、`FakeMeter`、`RecordingNotifier(settings=NotifySettings(time(8), time(22), time(8), 3))`、`FakeTransactionalMail`、`FakeCalendar`、`FakeTodos`、`FakeContacts`、`FakeMail`、`FakeDocs`、`FakeMessages`、`FakeSelfMessenger`、`FakeWebSearch`、`FakeSourceDirectory`、`ZipExportSink`、`FakeOwnerProfiles(timezone="Asia/Shanghai", locale="zh-CN")`、`FakeOwnerBootstrap`、`MemorySecretVault`；`DocumentExportable`（导出与删除某位主人的全部文档与事件，三份存储都可用）。`GateContract`：L6 的真实现必须过同一套。

- [ ] **Step 1: 写失败的测试**——闸门表每行一个用例：

```python
@pytest.mark.parametrize(("rule", "effect", "target", "labels", "origin", "change", "touches", "purpose", "budget", "verdict"), [
    ("R1", EffectClass.OWNER_DOMAIN, None, (EXTERNAL_LABEL,), Origin.BUTLER_DRAFTED, "modify", frozenset(), None, "normal", "deny"),
    ("R1", EffectClass.OWNER_DOMAIN, None, (EXTERNAL_LABEL,), Origin.BUTLER_DRAFTED, "create", frozenset({"soul"}), None, "normal", "deny"),
    ("R2", EffectClass.OUTWARD, "self", (OWNER_LABEL,), Origin.EXTERNAL_DERIVED, "create", frozenset(), None, "normal", "deny"),
    ("R3", EffectClass.OWNER_DOMAIN, None, (OWNER_LABEL,), Origin.OWNER_SAID, "delete", frozenset(), None, "normal", "allow"),
    ("R3", EffectClass.OWNER_DOMAIN, None, (EXTERNAL_LABEL,), Origin.EXTERNAL_DERIVED, "create", frozenset(), None, "normal", "allow"),
    ("R4", EffectClass.OUTWARD, "self", (OWNER_LABEL,), Origin.BUTLER_DRAFTED, "create", frozenset(), None, "normal", "allow"),
    ("R5", EffectClass.OUTWARD, "zhang@example.com", (OWNER_LABEL,), Origin.OWNER_SAID, "create", frozenset(), None, "normal", "deny"),
    ("R6", EffectClass.MONEY, None, (OWNER_LABEL,), Origin.OWNER_SAID, "create", frozenset(), None, "normal", "deny"),
    ("R7", EffectClass.MODEL_CALL, None, (OWNER_LABEL,), Origin.BUTLER_DRAFTED, "none", frozenset(), UsagePurpose.PROACTIVE, "near_cap", "deny"),
    ("R7", EffectClass.MODEL_CALL, None, (OWNER_LABEL,), Origin.OWNER_SAID, "none", frozenset(), UsagePurpose.OWNER_TASK, "over_cap", "allow"),
    ("R8", EffectClass.READ_EXTERNAL, None, (OWNER_LABEL,), Origin.BUTLER_DRAFTED, "none", frozenset(), None, "normal", "allow"),
])
async def test_v1_gate_table(gate_factory, rule, effect, target, labels, origin, change, touches, purpose, budget, verdict): ...

async def test_r0_blocks_repeat_after_unknown_outcome(gate): ...   # record(unknown) 后同 idempotency_key → deny
async def test_r9_unknown_effect_denied(gate): ...
async def test_outward_deny_reason_mentions_draft(gate):
    assert "邀请已拟好" in (await gate.decide(req(EffectClass.OUTWARD, target="zhang@example.com"))).reason
async def test_undo_handle_expires_in_30_days_and_discard(undo, clock): ...   # expires_at - now == 30 天；discard 后 undo 抛 NotFound
async def test_budget_admit_by_purpose(): ...       # near_cap：PROACTIVE、VERIFICATION 不放行，OWNER_TASK、ARTISAN、ONBOARDING 放行
async def test_provider_unconfigured_does_not_raise(): ...   # ProviderInfo(configured=False)
async def test_notifier_daily_limit_excludes_brief(): ...    # 第 4 条 proactive 非 brief → deferred/daily_limit；kind="brief" 不计数；proactive=False 不计数
async def test_fake_calendar_rejects_other_attendees(): ...  # create/update 含别人 → OutwardNotAllowed
async def test_fake_todos_only_owner_assigned(): ...
async def test_source_directory_primary_and_sources(): ...
async def test_document_exportable_roundtrip_and_erase(): ...   # 包含 manifest.json 与 events.jsonl；erase 后 A 为空，B 不受影响
async def test_erase_tenant_removes_all_rows(store): ...        # 内存与 Postgres 两种控制面
async def test_owner_profiles_fake_defaults(): ...
```

- [ ] **Step 2–4:** 跑失败 → 实现 → 跑通过。
- [ ] **Step 5:** 提交：`W0b：闸门、模型与用量、通知、外部来源、导出、主人端口与假实现`。

### Task 10: 各上下文的 api 协议与假实现

**Files:**
- Create: `server/contexts/memory/api.py`、`server/contexts/agenda/api.py`、`server/contexts/workshop/api.py`、`server/contexts/vault/api.py`、`server/contexts/steward/commission/__init__.py`、`server/contexts/steward/commission/api.py`、`server/contexts/governance/__init__.py`、`server/contexts/governance/api.py`
- Create: `tests/fakes/{memory,agenda,workshop,vault,commission,governance}.py`
- Test: `tests/contracts/test_context_apis.py`

**Interfaces:**
- Produces: 规范第 7.7 节表里的六个协议、方法与值类型（照抄字段，不增不减）。假实现全部按主人隔离，内部用 `MemoryStorage`。

- [ ] **Step 1:** 每个假实现一组最小行为测试：`test_fake_agenda_conflicts_reports_tight`（8:30–8:50 与 9:00 两个日程、阈值 30 分钟 → `Conflict("tight", gap_minutes=10)`）、`test_blocker_requires_three_parts`（任一为空 → `ValueError`）、`test_external_assertion_only_pending`（含 `EXTERNAL_LABEL` 的草稿用 `owner_said` → `ValueError`）、`test_fake_memory_forget_removes_value`、`test_vault_store_with_file_id_adds_version`、`test_commission_get_and_open_list`。
- [ ] **Step 2–4:** 跑失败 → 实现 → 跑通过。
- [ ] **Step 5:** 提交：`W0b：各上下文 api 协议与假实现`。

### Task 11: 体验投影的数据形状

**Files:**
- Create: `spec/experience/v1/stage-event.schema.json`、`overview.schema.json`、`conversation-message.schema.json`
- Create: `tests/fakes/experience_samples.py`（每种形状两份合法样本、两份非法样本，L12 的假服务端也用它）
- Test: `tests/spec/test_experience_schemas.py`

- [ ] **Step 1:** 测试：合法样本通过；`stage-event` 缺 `event_ref` 不通过；`conversation-message.role` 不是 `owner` / `butler` 不通过；`overview` 缺四块中任一块不通过、带 `unavailable` 的通过。
- [ ] **Step 2–4:** 跑失败 → 写 schema（draft 2020-12，`additionalProperties: false`）→ 跑通过。确认 `spec/` 不 import 任何别的组件（红线 9）。
- [ ] **Step 5:** 提交：`W0b：体验投影的数据形状`。

### Task 12: 组合根、配置、开关、发现与登记

**Files:**
- Create: `server/composition/__init__.py`、`server/composition/fakes.py`，以及 `server/composition/{owner,selfhost,events,agenda,connections,gate,memory,steward,workshop,usage,notify,baseline}.py`（各只含空的 `compose`）
- Create: `server/kernel/config_sections/__init__.py` 与同名 12 个空段落；`V1Config`
- Modify: `server/kernel/config.py`（`ServerConfig.v1`；`v1.enabled` 时 `models` 可省略；控制面 `backend` 加 `"sqlite"` 与 `SqliteConfig`）
- Modify: `server/bootstrap.py`（`_stores()` 改为查后端登记表 `register_control_plane_backend(name, opener)`，登记 `memory`、`postgres`）
- Modify: `cli/main.py`；Create: `cli/commands/__init__.py`（`discover(subparsers)`）
- Modify: `tests/server/conftest.py`（`store` 夹具按登记表参数化）
- Create: `server/api/v2/__init__.py`（`mount`）、`server/api/v2/deps.py`（`require_scope` 假版：读请求头 `X-Test-Owner`，只在 `V1Config.test_auth` 为真时可用）、`server/api/v2/forms.py`（`GET /v2/forms`、`POST /v2/commands/{name}`（含 multipart）、`GET /v2/queries/{name}`）
- Modify: `server/api/app.py`（现有路由之后调用 `mount`）
- Modify: `examples/xuanpu.yaml`、`docs/guides/operations.md`（「第一版配置」一节）
- Test: `tests/server/test_v1_composition.py`、`tests/cli/test_command_discovery.py`

**Interfaces:**
- Produces: 规范第 10 节的 `Composer`；`compose_all(config: ServerConfig, *, modules: Sequence[str] | None = None) -> Composer`；`MissingPort`；`V1Config`；`SqliteConfig(path: Path | None = None)`；`register_control_plane_backend(name: str, opener: Callable[[ServerConfig], Awaitable[Stores]]) -> None`；`register_store_fixture(name: str, factory)`（`tests/support/stores.py`）；`mount(app: FastAPI, composer: Composer) -> None`；`require_scope(request: Request) -> Scope`；`cli.commands.discover(subparsers) -> None`。`SecretVault` 作为端口登记进组合根。

- [ ] **Step 1: 写失败的测试**

```python
def test_v2_returns_404_when_disabled(client_disabled):
    for path in ("/v2/forms", "/v2/does-not-exist", "/v2/commands/agenda.create_todo"):
        assert client_disabled.get(path).status_code == 404
        assert client_disabled.post(path).status_code == 404

def test_missing_port_names_it():
    with pytest.raises(MissingPort, match="Notifier"):
        compose_all(enabled_config(), modules=["tests.fakes.composition_without_notifier"])

def test_forms_endpoint_lists_registered_commands(client_enabled): ...
def test_multipart_command_receives_blob_ref(client_enabled): ...   # 含 file 字段的测试命令收到 BlobRef
def test_every_lane_has_composition_and_config_section():
    assert {m.name for m in pkgutil.iter_modules(server.composition.__path__)} >= LANES
    assert set(V1Config.model_fields) >= LANES | {"enabled", "test_auth"}
def test_models_optional_only_when_v1_enabled(): ...
def test_unknown_control_plane_backend_fails_clearly(): ...
def test_cli_discovers_commands(tmp_path): ...   # cli/commands 下一个带 register 的测试模块出现在 --help 里
```

- [ ] **Step 2–4:** 跑失败 → 实现 → 跑通过；再跑 `tests/cli/test_examples_and_docs.py::test_every_config_key_is_documented` 与 `tests/server/` 全部，PASS。
- [ ] **Step 5:** 提交：`W0b：组合根、按线分段的配置、第一版开关、路由与命令行发现、控制面后端登记`。

### Task 13: 边界报告

**Files:**
- Create: `.importlinter`、`scripts/ci/boundaries.sh`、`docs/architecture/boundaries.md`
- Modify: `.github/workflows/ci.yml`（加一个只报告的步骤）
- Test: `tests/server/test_boundaries_report.py`

**Interfaces:**
- Produces: 规范第 10 节的五份合约；`scripts/ci/boundaries.sh` 最后一行打印 `BROKEN_CONTRACTS=<n> VIOLATIONS=<m>`，退出码恒为 0。

- [ ] **Step 1:** 测试：脚本存在、可执行、最后一行合 `^BROKEN_CONTRACTS=\d+ VIOLATIONS=\d+$`；`.importlinter` 里五份合约的名字与规范一致。
- [ ] **Step 2–4:** 跑失败 → 写配置与脚本 → 跑通过；把实际数字写进 `boundaries.md`。
- [ ] **Step 5:** 提交：`W0b：边界合约，先只报告并记基线`。

### Task 14: 依赖、打包、门禁与文档

**Files:**
- Modify: `pyproject.toml`（规范第 10 节的依赖；`import-linter` 进 `dev`；包清单加 `plugins`、`evals`；标记加 `real_model`）、`uv.lock`
- Create: `plugins/__init__.py`、`evals/__init__.py`（空包，各带一句中文 docstring）
- Modify: `AGENTS.md`、`.github/workflows/ci.yml`（门禁 ruff、mypy 路径加 `plugins evals`）
- Modify: `docs/architecture/README.md`（「第一版底座」一段）、`docs/roadmap.md`（第 1 阶段写明 W0b 完成的部分）

- [ ] **Step 1:** `uv sync --all-extras`，锁文件更新。
- [ ] **Step 2:** `uv run pytest`，预期全绿（以 W0a 合入后的主线为准；没合入时，红的只能是 W0a 设计稿第 2 节列出的那些）。
- [ ] **Step 3:** `uv run ruff check --select F,S108,I,TC server web cli spec sdk finance tests plugins evals`、`uv run mypy server web cli spec sdk finance plugins evals`，全绿。
- [ ] **Step 4:** `scripts/ci/boundaries.sh`，数字与 `boundaries.md` 一致。
- [ ] **Step 5:** 提交：`W0b：第一版依赖、打包与门禁路径`，合并说明里贴三条命令的实际输出。
