# L2 单人存储与部署 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 玄圃不靠 Postgres 与 Docker 就能在一个人的机器上 `xuanpu up` 跑起来；能发版、能上 Google Cloud 的测试服务器；许可证与 Google / 飞书应用验证的材料备齐；顺手修掉第 0 波留下的核心存储台账与连接池问题。

**Architecture:** 旧控制面的 A 层（租户、key、包、密钥、会话、用量、留痕，加四个内核子存储）写真的 SQLite 实现，与 W0b 的 SQLite 核心存储共用 `<data_dir>/xuanpu.db`；B 层 17 个上下文子存储沿用内嵌的 `InMemoryControlPlane`，并对它们的异步调用计数。`xuanpu up` 是 `cli/commands/up.py` 里的子命令，自己初始化数据目录、写配置、迁移、起服务。部署物（安装脚本、GCP 脚本、迁移对账、许可证）都是仓库里的文件，用假 `gcloud`/`docker`/`uv` 的测试核对行为；真云上的步骤留给有凭据的人。

**Tech Stack:** Python 3.12、`aiosqlite`（W0b 已加）、`asyncpg`、argparse、bash、gcloud、Caddy、launchd / systemd --user。

**Spec:** [`docs/superpowers/specs/2026-11-30-v1-l02-selfhost-deploy.md`](../specs/2026-11-30-v1-l02-selfhost-deploy.md)（含「第 0 波留下的事」）；契约以 [W0b 设计稿](../specs/2026-11-30-w0-contracts.md)为准。

## Global Constraints

- 只改总设计稿第 5 节 L2 名下的文件：`server/kernel/storage/sqlite/` 下 W0b 文件以外的新文件、`server/kernel/storage/controlplane/sqlite*.py` 与 `controlplane/backends/sqlite.py`、`docker/**`、`deploy/**`、`cli/commands/up.py`（及同目录 `_up_*.py` 辅助模块，发现机制跳过 `_` 开头）、`scripts/acceptance/**`、`LICENSE`、`NOTICE`、`server/kernel/config_sections/selfhost.py`、`server/composition/selfhost.py`、`server/kernel/storage/migrations/selfhost/`、对应测试与文档段落。协调者另外交给本线：迁移执行器的台账参数（`migrations/runner.py`，只加不改）、`opening.py` 与 `config_sections/core.py` 的连接池上限、`pyproject.toml` 的 `license`。
- W0b 文件 `server/kernel/storage/sqlite/{__init__,documents,blobs,connection,index,inventory,where}.py` 的行为不改；要用它们的东西就 import。
- 不新增 `server.kernel` → `server.contexts` 的 import（B 层子存储经内嵌的 `InMemoryControlPlane` 拿到）；`scripts/ci/boundaries.sh` ≤ `BROKEN_CONTRACTS=3 VIOLATIONS=389`。
- 驱动在打开函数里 import（`backends/` 包的约定）。
- 每个模块顶部 `from __future__ import annotations`；全部 module/class/function 写中文 docstring；文件 ≤ 800 行、函数 ≤ 80 行；禁止 silent fallback；业务代码禁止 `os.getenv`（命令行入口里读环境变量可以，像 `cli/main.py`）。
- SQLite 表与 `controlplane` 集合的 Postgres 表逐列对应：`JSONB`→`TEXT`（JSON 文本），`BYTEA`→`BLOB`，`TIMESTAMPTZ`/`DOUBLE PRECISION`→`REAL`；表名同样带 `xp_` 前缀。
- 默认端口 `8420`、默认主机 `127.0.0.1`、默认数据目录 `~/.xuanpu`（0700）、`root.key` 0600、库文件 `<data_dir>/xuanpu.db`。
- 开机自启：macOS `~/Library/LaunchAgents/ai.xuanpu.up.plist`（launchd 用户代理），Linux `~/.config/systemd/user/xuanpu.service`（`systemd --user`）。
- GCP：`e2-standard-2`、Debian 12、默认区域 `asia-east1`；只开 80、443；SSH 只经 IAP + OS Login；备份每晚、GCS 保留 30 天；可用性检查打 `/healthz`。
- 许可证正文英文；「待律师审」只写进 `NOTICE`，不写进条款正文；版权行 `Copyright 2026 LumoraX`（第 7 节第 2 问的默认，待产品负责人确认）。
- Python 工具用 `/Volumes/ExternalSSD/Codes/LuramoX/xuanpu/.venv/bin/{python,ruff,mypy}`；要 Postgres 的用例用 `XUANPU_TEST_PG_DSN='postgresql://postgres@/test?host=/private/tmp/claude-501/pgsock&port=55432'`，沙盒外跑并加 `-p no:cacheprovider`；git commit 在沙盒外。commit message 中文，末尾 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。

## Review Focus

1. **同一个库文件两条写连接**：核心存储（W0b `SqliteDb`）与控制面各开一条写连接写 `xuanpu.db`，并发写时一方要等对方的 `BEGIN IMMEDIATE`，而不是报 `database is locked`。Task 2 加一条「两者同库并发写各 50 次都成功」的用例。
2. **`kill -9` 后 WAL 里已提交的数据都在、没提交的不在**：Task 4 的用例在子进程里提交后被 SIGKILL，父进程重开读回。
3. **数据目录已存在但是半截初始化**（上次 `xuanpu up` 中途被打断：有 `config.yaml` 没有 `root.key`，或反过来）：期望说清哪个文件缺了、怎么办，不悄悄覆盖主密钥（覆盖主密钥会让已加密的密钥全部读不出）。Task 5 加用例。
4. **端口被占、`--host 0.0.0.0` 没给 `--public-url`**：前者 `--check` 报出端口与占用提示；后者照常起，但打印的设置链接用 `http://<host>:<port>`，提示对外地址要配 `--public-url`。Task 5 加用例。
5. **生产台账已被 W0b 的执行器转换过（有 `migration_set` 列）再跑对账**：`preflight_0026.py` 两种台账形态都要认得，按 `(controlplane, 26)` 判断。Task 8 两种形态各一条用例。

---

## 文件结构

| 文件 | 职责 |
| --- | --- |
| `server/kernel/storage/migrations/runner.py`（改，只加参数） | `apply_postgres(..., ledger=...)`：核心存储用自己的台账表 |
| `server/kernel/storage/opening.py`、`server/kernel/config_sections/core.py`（改） | 核心台账名 `CORE_LEDGER`；`v1.core.pool_max_size` |
| `server/kernel/storage/migrations/selfhost/0001_controlplane_core.sqlite.sql` | A 层七组表 |
| `server/kernel/storage/migrations/selfhost/0002_kernel_substores.sqlite.sql` | 四个内核子存储的表 |
| `server/kernel/storage/sqlite/plane_db.py` | `open_plane_db`：不要求 `core` 集合的 `SqliteDb` 打开函数 |
| `server/kernel/storage/controlplane/sqlite.py` | `SqliteControlPlane` 主类、B 层委托与调用计数、租户镜像 |
| `server/kernel/storage/controlplane/sqlite_tables.py` | 租户、key、包、密钥、会话（含租约）的 SQL |
| `server/kernel/storage/controlplane/sqlite_audit.py` | 用量与留痕的 SQL；按租户删数据 |
| `server/kernel/storage/controlplane/sqlite_kernel_subs.py` | `SqliteReceiptStore`、`SqliteSpanStore`、`SqliteTranscriptIndexStore`、`SqlitePluginCollectionBackend` |
| `server/kernel/storage/controlplane/backends/sqlite.py` | 后端 `sqlite` 的打开函数 `open_sqlite_control_plane(config)`；旧功能拦截 |
| `tests/support/store_backends/sqlite.py` | `store` / `identity_stores` 夹具的 `sqlite` 支 |
| `cli/commands/up.py`、`cli/commands/_up_checks.py`、`cli/commands/_up_init.py`、`cli/commands/_up_service.py`、`cli/commands/_up_run.py` | `xuanpu up` |
| `deploy/install.sh` | 一条命令安装 |
| `deploy/gcp/{provision.sh,deploy.sh,backup.sh,restore.sh,lib.sh}`、`deploy/gcp/files/{Caddyfile,compose.gcp.yml,xuanpu-config.service,xuanpu-backup.service,xuanpu-backup.timer,render_config.sh}` | 测试服务器 |
| `deploy/prod/preflight_0026.py` | 生产 0026 对账 |
| `deploy/legal/{privacy.md,terms.md}` | 隐私政策与服务条款草稿 |
| `docker/deploy.sh`、`docker/finance/{Dockerfile,build_image.py}`、`docker/office-sandbox.Dockerfile`、`docker/office-requirements.in` | 发版修复与办公沙盒依赖 |
| `LICENSE`、`NOTICE`、`pyproject.toml` 的 `license` | 许可证 |
| `scripts/acceptance/selfhost_up.py` | 验收第 1 条的计时脚本 |
| `docs/guides/selfhost.md`（新）、`docs/guides/test-server.md`（新）、`docs/guides/app-verification.md`（新）、`docs/guides/operations.md`、`docs/architecture/deployment.md`、`docs/guides/README.md` | 文档 |

---

### Task 1: 核心存储独立台账与可配的连接池上限（第 0 波 N1）

**Files:**
- Modify: `server/kernel/storage/migrations/runner.py`（`apply_postgres`、`_ensure_ledger`、`ledger_has_set_column` 加 `ledger` 参数，缺省不变）
- Modify: `server/kernel/storage/opening.py`、`server/kernel/config_sections/core.py`
- Modify: `docs/guides/operations.md`「第一版配置」的 `v1.core` 一节
- Test: `tests/contracts/test_storage_postgres_core.py`（加用例）、`tests/contracts/test_migration_sets.py`（如有断言核心集合写进 `xp_schema_migrations` 的，随之改）

**Interfaces:**
- Produces: `apply_postgres(conn, namespace, sets, *, loader=None, ledger: str = "schema_migrations") -> list[Migration]`；`opening.CORE_LEDGER = "core_schema_migrations"`（表 `<schema>.xp_core_schema_migrations`）；`CoreSection.pool_max_size: int = Field(default=10, ge=1)`；`POOL_MAX_SIZE` 保留为缺省值常量。

- [ ] **Step 1: 写失败的用例** `test_core_ledger_is_separate_from_control_plane_owned_by_other_role(postgres_dsn, tmp_path)`：建 schema、两个迁移角色 `cp_<t>`（`GRANT CREATE, USAGE ON SCHEMA`）与 `core_<t>`（同样授权，`BYPASSRLS`），按运维手册的做法建运行时角色与默认权限；`cp` 角色用 `server.kernel.storage.controlplane.schema.apply_migrations` 迁 `controlplane`；`core` 角色 `migrate_core(section, migration_sets=("core",))` → 断言执行了 `[("core", 1)]`；断言 `xp_core_schema_migrations` 只有 `core` 的行、`xp_schema_migrations` 里没有 `core` 的行；再跑一次两者都返回 `[]`。另一条 `test_pool_max_size_is_configurable`：`CoreSection(backend="postgres", postgres_dsn=..., pool_max_size=1)` 打开后一个事务占住，再开事务在 `pool_acquire_timeout_seconds=0.2` 内报 `PoolTimeout`；`CoreSection(pool_max_size=0)` 抛 `ValidationError`。
- [ ] **Step 2: 跑，确认第一条以 `must be owner of table xp_schema_migrations` 失败**（沙盒外）：`XUANPU_TEST_PG_DSN=... .venv/bin/python -m pytest tests/contracts/test_storage_postgres_core.py -p no:cacheprovider -q`
- [ ] **Step 3: 实现**：`runner` 的台账表名由 `ledger` 决定（`namespace.table(ledger)`、`namespace.object_name(ledger)`）；`migrate_core` 传 `ledger=CORE_LEDGER`；`_postgres` 用 `section.pool_max_size`。模块文档写明：核心存储与控制面各有台账，两个迁移角色互不碰对方的台账。SQLite 不变（一个库一个进程，没有角色）。
- [ ] **Step 4: 跑通**本文件与 `tests/contracts/test_migration_sets.py`、`tests/contracts/test_storage_postgres*.py`（沙盒外）与沙盒内 `tests/contracts`。
- [ ] **Step 5: 运维手册**：`v1.core` 一节加 `pool_max_size` 一行，并写「核心存储的台账是 `xp_core_schema_migrations`，控制面的是 `xp_schema_migrations`；两者可以由不同的迁移角色执行」。
- [ ] **Step 6: Commit** `核心存储用独立台账、连接池上限可配：修第 0 波留下的双角色迁移冲突`

### Task 2: SQLite 控制面 A 层、后端登记与夹具

**Files:**
- Create: `server/kernel/storage/migrations/selfhost/0001_controlplane_core.sqlite.sql`
- Create: `server/kernel/storage/sqlite/plane_db.py`
- Create: `server/kernel/storage/controlplane/sqlite.py`、`sqlite_tables.py`、`sqlite_audit.py`
- Create: `server/kernel/storage/controlplane/backends/sqlite.py`
- Create: `tests/support/store_backends/sqlite.py`
- Test: `tests/server/test_controlplane_sqlite.py`（新）；既有 `tests/server/test_controlplane_contract.py` 自动多出 `sqlite` 参数

**Interfaces:**
- Consumes: W0b `SqliteDb`（`server/kernel/storage/sqlite/connection.py`：`write()` 事务、`reader` 只读连接）、`apply_sqlite`、`register_control_plane_backend`、`Stores`、`register_store_fixture`。
- Produces:
  - `async def open_plane_db(path: Path, *, migration_sets: Sequence[str]) -> SqliteDb`（与 `SqliteDb.open` 相同的 PRAGMA 与迁移，不要求 `core`）。
  - `class SqliteControlPlane`：`@classmethod async def open(cls, path: Path, *, legacy: InMemoryControlPlane | None = None) -> SqliteControlPlane`（迁 `selfhost` 集合，把库里的租户镜像进 `legacy`）；`async def close() -> None`；属性 `legacy: InMemoryControlPlane`；`legacy_calls: collections.Counter[str]`（键 `"<子存储名>.<方法名>"`）；`LEGACY_SUB_STORES: tuple[str, ...]`（17 个，见设计稿 5.1 表）、`KERNEL_SUB_STORES`（4 个）。实现 `ControlPlaneStore` 的全部 30 个方法。
  - `async def open_sqlite_control_plane(config: ServerConfig) -> Stores`（在 `backends/sqlite.py`；身份存储 `InMemoryIdentityStore(control.legacy)`）；`LEGACY_FEATURES: tuple[str, ...] = ("butler", "knowledge", "connections", "organization", "shared_matters", "handoffs", "approvals", "capability_delivery", "durable_execution", "task_triggers", "task_activity", "google_contacts")`；`def check_legacy_features(config: ServerConfig) -> None`（任何一项 `.enabled` 为真抛 `ConfigError`，消息含字段名与「SQLite 自托管不支持旧功能 <名字>」）。

设计要点（实现者照做）：

- B 层：`self.legacy = legacy or InMemoryControlPlane()`；17 个 B 层属性返回 `legacy` 上的同名子存储。打开后给这 17 个实例的每个公开 `async def` 方法装计数包装（实例属性覆盖，`isinstance` 不变），每次调用 `legacy_calls[...] += 1`；同步方法（`bind_identity`、`holds_tenant` 等）不计。打开时 `logger.warning` 一行列出 17 个子存储名，说明「SQLite 模式下这些旧子存储是内存实现，不跨重启」。
- 租户镜像：B 层内存子存储要查租户是否在、是否 active，所以 `create_tenant`/`update_tenant` 在 SQLite 提交后对 `legacy` 调同名方法；`open` 时把库里的全部租户 `create_tenant` 进 `legacy`。
- 内核子存储四个属性本任务先返回 `legacy` 的内存版（Task 3 换掉）。
- 写都经 `db.write()`；`acquire_lease` 在一个写事务里先读后写；`add_usage` 用 `INSERT … ON CONFLICT(tenant_id, day) DO UPDATE SET x = x + excluded.x RETURNING …`；留痕 `UNIQUE(tenant_id, stream, seq)` 加 `INSERT OR IGNORE`，返回实际写入条数；读走 `db.reader`。语义逐条照 `memory.py` 与 `postgres.py`（排序、`scan_user_sessions` 的参数校验、`revoke_api_key` 的返回值、`ConflictError`/`NotFoundError`/`SessionBusyError`）。
- `erase_tenant_data(t)`：`await legacy.erase_tenant_data(t)`，再在一个写事务里删 A 层与内核子存储表里这个租户除租户行外的全部行。`erase_tenant(t)`：先 `await legacy.erase_tenant(t)`（身份存储绑在 `legacy` 上：还有身份数据就在这里抛 `ConflictError`，什么都没删），再在一个写事务里删 SQLite 里这个租户的数据与租户行；SQLite 这步失败时把租户重新镜像回 `legacy` 后再抛。
- 迁移脚本列：取 `controlplane` 集合 0001–0040 里这七组表的最终形态（`postgres.py`、`postgres_audit.py` 实际读写的列为准）。

- [ ] **Step 1: 夹具**：`tests/support/store_backends/sqlite.py` 登记 `"sqlite"`：在 `tmp_path_factory` 的临时目录开 `SqliteControlPlane`，交出 `(control, InMemoryIdentityStore(control.legacy))`，退出时 `close()`。
- [ ] **Step 2: 写失败的用例**（`tests/server/test_controlplane_sqlite.py`）：
  - `test_every_protocol_method_is_sqlite_backed`：`ControlPlaneStore` 的每个非属性方法都在 `SqliteControlPlane.__dict__` 里定义（防止漏写落到别处）。
  - `test_reopen_keeps_a_layer`：建租户、key、包与生效版本、密钥、会话、租约、用量、留痕后 `close()` 再 `open()` 同一文件，逐项读回相等；租户也镜像回了 `legacy`。
  - `test_lease_race_50_one_winner`：50 个并发 `acquire_lease` 恰好一个成功；`test_usage_race_100_not_lost`：100 个并发 `add_usage(…, total_tokens=5, turns=1)` 后 `total_tokens == 500`、`turns == 100`（验收 5）。
  - `test_shares_file_with_core_storage`：同一个 `xuanpu.db` 上开 `SqliteStorage`（集合 `("core",)`）与 `SqliteControlPlane`，并发各写 50 次（文档 put 与 `add_usage`），全部成功（Review Focus 1）。
  - `test_legacy_calls_counted_and_warned(caplog)`：开库时警告里有 `reminder_store` 与「不跨重启」；调一次 `legacy` 上某个异步方法（如 `control.task_board_store` 的一个读方法）后 `legacy_calls` 有对应键。
  - `test_legacy_features_rejected`：参数化 `LEGACY_FEATURES` 每一项：配置 `control_plane.backend="sqlite"` 且该项 `enabled: true`（有 `tenants` 字段的给一个租户名）→ `open_sqlite_control_plane` 抛 `ConfigError`，消息含该名字（验收 4）。
  - `test_backend_registered`：`"sqlite" in registered_backends()`；`opener_for("sqlite")(config)` 打开默认路径 `<data_dir>/xuanpu.db`，配置给了 `control_plane.sqlite.path` 就用它。
  - `test_erase_order_with_identity`：身份存储里还有员工时 `erase_tenant` 抛 `ConflictError` 且 SQLite 行都在；按 `erase_tenant_data` → `identity.erase_tenant` → `erase_tenant` 顺序删完，这个租户在每张 SQLite 表都没有行，另一个租户原样。
- [ ] **Step 3: 跑，确认失败**：`.venv/bin/python -m pytest tests/server/test_controlplane_sqlite.py -q -p no:cacheprovider`
- [ ] **Step 4: 写迁移脚本与实现**，按上面的接口与要点。
- [ ] **Step 5: 跑通** 新文件与 `tests/server/test_controlplane_contract.py -k sqlite`；B 层（如 `_populate_tenant` 用到的子存储）的用例若在 sqlite 下失败，查清原因：是镜像/计数的错就修；确属 B 层「内存、不跨重启」的固有差异才在夹具里按用例跳过，原因写明 `[sqlite] …`。
- [ ] **Step 6: ruff、mypy 本任务文件**；Commit `SQLite 控制面 A 层：租户、凭据、包、密钥、会话、用量、留痕，后端登记与夹具`

### Task 3: 四个内核子存储的 SQLite 实现

**Files:**
- Create: `server/kernel/storage/migrations/selfhost/0002_kernel_substores.sqlite.sql`
- Create: `server/kernel/storage/controlplane/sqlite_kernel_subs.py`（超过 500 行就按子存储拆成 `sqlite_receipts.py`、`sqlite_spans.py` 等）
- Modify: `server/kernel/storage/controlplane/sqlite.py`（四个属性换成 SQLite 版；`erase_tenant_data` 覆盖它们的表）
- Test: 既有 `tests/server/test_operation_receipts.py`、`tests/server/tracing/test_span_store.py`、`tests/server/tracing/test_sources.py` 等用 `store` 夹具的自动多出 `sqlite`；`tests/server/test_controlplane_sqlite.py` 加用例

**Interfaces:**
- Consumes: Task 2 的 `SqliteDb` 与审计写入（回执的 `settle` 在同一事务里追加审计）。
- Produces: `SqliteReceiptStore(db)`、`SqliteSpanStore(db, *, max_spans_per_trace=2048, max_attempts_per_span=64)`、`SqliteTranscriptIndexStore(db)`、`SqlitePluginCollectionBackend(db)`，各自满足 `ReceiptStore`、`SpanStore`、`TranscriptIndexStore`、`PluginCollectionBackend` 协议（`is_shared = True`，与 Postgres 版一致）；四者都有 `async erase_tenant(tenant_id)`（由 `SqliteControlPlane.erase_tenant_data` 在同一事务里调用，或直接给出删表 SQL）。

- [ ] **Step 1: 写失败的用例**：`test_kernel_substores_are_sqlite_and_survive_reopen`：四个属性的类型是上面四个类；回执 claim→submitted→settle（带审计）、一条 trace 应用两条事实、一条转写索引、一条插件记录；`close()` 再 `open()` 全部读回；`settle` 的审计在 `query_audit` 里查得到。
- [ ] **Step 2: 跑，确认失败。**
- [ ] **Step 3: 实现**：语义逐条照各自的 Postgres 版（`server/kernel/gate/`、`server/kernel/telemetry/tracing/postgres.py`、`server/kernel/telemetry/transcripts/store.py`、`server/kernel/plugins/collection_backend.py`）；span 的合并用 `server.kernel.telemetry.tracing.apply.apply_batch`，与内存版一样在一个写事务里读出、合并、写回；JSON 列存 `model_dump_json()` 文本。
- [ ] **Step 4: 跑通**新用例与 `tests/server -k sqlite`（沙盒内）。
- [ ] **Step 5: Commit** `SQLite 控制面的四个内核子存储：审批回执、执行追踪、转写索引、插件集合`

### Task 4: 全量回归与验收 2、3

**Files:**
- Modify: `tests/support/store_backends/sqlite.py`（只在查清原因后加跳过规则）
- Test: `tests/server/test_selfhost_durability.py`（新）、`tests/server/test_selfhost_legacy_untouched.py`（新）

**Interfaces:**
- Consumes: Task 2、3；W0b `SqliteStorage`、`tests/fakes/composition.py`、`compose_all(config, modules=[...])`、`server.bootstrap.open_platform`、`server.api.create_app`。

- [ ] **Step 1: 全量看 sqlite 支**：`.venv/bin/python -m pytest tests -k sqlite -q -p no:cacheprovider -x` 之外再跑一遍不带 `-x`，把失败分成「实现的错」（修在 Task 2/3 的文件里）与「B 层内存固有差异」（夹具里按模块跳过，原因写明）。
- [ ] **Step 2: 验收 2 用例** `test_kill_9_keeps_everything`：子进程（`sys.executable -c` 跑一段脚本）在 `<tmp>/xuanpu.db` 上开 `SqliteStorage(("core","selfhost"))` 与 `SqliteControlPlane`，写租户、会话、密钥（`EncryptedVault` 加密后 `put_secret`）、用量、一份文档加一条事件，打印 `READY` 后 `time.sleep(60)`；父进程读到 `READY` 就 `os.kill(pid, SIGKILL)`，重开两者，逐项读回；再开一个在事务中途被杀的子进程（写到一半 `sleep`），重开后那次写不在。
- [ ] **Step 3: 验收 3 用例** `test_v1_flow_never_touches_legacy_sub_stores`：`v1.enabled=true`、`v1.test_auth=true`、`control_plane.backend=sqlite`、`v1.core.backend=sqlite`（同一个 `xuanpu.db`），`compose_all(config, modules=["tests.fakes.composition"])`，`open_platform` + `create_app`，用 `httpx.ASGITransport` 驱动 lifespan：`GET /v2/forms`、`POST /v2/commands/<假实现里登记的一个命令>`、`GET /v2/queries/<一个查询>`（以 `tests/fakes/composition.py` 实际登记的为准），并让平台的后台工作者至少跑过一轮（等 `proactive_scan_seconds` 的最小值或直接 `await asyncio.sleep(1.5)` 配合 `proactive_scan_seconds=1`）；断言 `sum(control.legacy_calls.values()) == 0`，失败时把计数打出来。如果平台自己的后台循环会调 B 层：查清是哪个、为何在旧功能全关时仍调用，在报告里列出，用例对这些调用按名字断言「只读、且只有列出的这几个」，不放宽成「随便」。
- [ ] **Step 4: 跑通**两个新文件。
- [ ] **Step 5: Commit** `SQLite 模式验收：kill -9 不丢、第一版流程不碰旧子存储、全量 sqlite 支回归`

### Task 5: `xuanpu up`

**Files:**
- Create: `cli/commands/up.py`（`register(subparsers)`、`cmd_up(args) -> int`）
- Create: `cli/commands/_up_checks.py`、`cli/commands/_up_init.py`、`cli/commands/_up_service.py`、`cli/commands/_up_run.py`
- Test: `tests/cli/test_up.py`（新）

**Interfaces:**
- Consumes: `server.kernel.config.load_config`、`generate_root_key()`（`server.kernel.owner.tenancy`）、`generate_master_key()`（`server.kernel.secrets`）、`migrate_core`、`declared_migration_sets`、`SqliteControlPlane.open`、`compose_all`、`open_platform`、`create_app`、`platform_port_impls`、`OwnerBootstrap`、`cli.main.uvicorn_config`。
- Produces:
  - `_up_checks.Problem(name: str, detail: str, fix: str)`（frozen dataclass）；`def run_checks(*, host: str, port: int, platform: str = sys.platform, which: Callable[[str], str | None] = shutil.which, bind: Callable[[str, int], None] = _try_bind) -> list[Problem]`：Python ≥ 3.12；`sqlite3` 有 FTS5 且支持 `trigram` 分词（建内存虚表试一下）；Linux 有 `bwrap`、macOS 有 `sandbox-exec`；端口能绑。
  - `_up_init.InitResult(config_path: Path, root_key_path: Path, created: bool)`；`def ensure_initialized(data_dir: Path, *, host: str, port: int, public_url: str | None) -> InitResult`：目录 0700；首次写 `root.key`（0600，根凭据明文）、`config.yaml`（`data_dir`、`root_key_hash`、`master_keys`/`primary_master_key`、`listen`、`public_url`（没给时 `http://<host>:<port>`，`0.0.0.0` 时用 `127.0.0.1`）、`control_plane.backend: sqlite`、`state.backend: local`、`sandbox.backend: local`、`object_store.backend: local`、`v1.enabled: true`、`v1.core.backend: sqlite`、`v1.core.sqlite_path: <data_dir>/xuanpu.db`；若 `OwnerSection.model_fields` 里有 `signup`，写 `v1.owner.signup: closed`——L1 合入前没有这个字段）；已初始化（两个文件都在）时什么都不写、`created=False`；只有其一时抛 `ConfigError`，说出缺哪个、为什么不自动补（Review Focus 3）。
  - `_up_service.render_launchd(argv: Sequence[str], *, log_dir: Path) -> str`、`render_systemd(argv: Sequence[str]) -> str`、`def install_service(argv: Sequence[str], *, platform: str, home: Path, run: Callable[[Sequence[str]], None]) -> Path`（写文件后 `launchctl bootstrap gui/<uid> <plist>` 或 `systemctl --user daemon-reload` + `systemctl --user enable --now xuanpu.service`；返回单元文件路径）。`argv` 是 `xuanpu up --data-dir … --host … --port …`（不含 `--service`）。
  - `_up_run.async def serve(config: ServerConfig, *, modules: Sequence[str] | None = None, announce: Callable[[str], None] = print) -> int`：迁移（SQLite 控制面打开即迁 `selfhost`；`migrate_core` 迁 `core` 与声明的集合）→ `compose_all` → `open_platform` → `create_app` → 在 `composer.on_ready` 里取 `OwnerBootstrap`，`setup_link()` 不为 None 就打印「首位主人的设置链接：…」→ 打印地址与「装在自己电脑上时，电脑合上就停，再打开接着办」→ uvicorn 前台跑。`async def reset_link(config, email, *, modules=None) -> str`：同样组合、交出平台端口、`composer.run()`，不起 HTTP，调 `reset_link(email)`。
  - 参数：`--data-dir`（缺省 `~/.xuanpu`）、`--host`（`127.0.0.1`）、`--port`（`8420`）、`--public-url`、`--service`、`--check`、`--reset-password 邮箱`。命令行的 `--host`/`--port`/`--public-url` 只在首次初始化时写进配置；之后给了就覆盖本次运行（不改文件）。

- [ ] **Step 1: 写失败的用例**（`tests/cli/test_up.py`，全部不绑端口、不起服务）：
  - `test_check_reports_each_problem`：注入 `which` 返回 None、`bind` 抛 `OSError(48)`：结果里有 `bwrap`（`platform="linux"`）/`sandbox-exec`（`"darwin"`）与 `8420` 端口两条，各有 `fix`；`cmd_up(--check)` 返回 1 并把它们打到 stderr。
  - `test_first_init_writes_files_with_modes`：`ensure_initialized(tmp/"x", host="127.0.0.1", port=8420, public_url=None)` → 目录 0700、`root.key` 0600、`load_config(config.yaml)` 成功且各键如上；`root_key_hash` 等于 `root.key` 内容的摘要；第二次调用 `created=False` 且文件 mtime 不变。
  - `test_half_initialized_refuses`：只有 `config.yaml` 时抛 `ConfigError` 且消息含 `root.key`；只有 `root.key` 时同理含 `config.yaml`。
  - `test_public_url_for_any_host`：`host="0.0.0.0"` 无 `public_url` → 配置里是 `http://127.0.0.1:8420`，并且 `cmd_up` 打印一行提示「对外访问请用 --public-url」（Review Focus 4）。
  - `test_service_units`：`render_launchd` 含 `<key>RunAtLoad</key><true/>` 与 `KeepAlive`、`ProgramArguments` 逐项等于 `argv`；`render_systemd` 含 `Restart=on-failure`、`WantedBy=default.target`、`ExecStart=` 后为 `shlex.join(argv)`；`install_service` 用假的 `run` 收集命令：darwin 是 `launchctl bootstrap gui/<uid> …`，linux 是 `systemctl --user daemon-reload` 与 `systemctl --user enable --now xuanpu.service`。
  - `test_serve_announces_setup_link`（假 uvicorn：`monkeypatch` `uvicorn.Server.serve` 为立即返回的协程，但要先让 lifespan 跑完——用 `httpx.ASGITransport` 驱动 `create_app` 的 lifespan 代替 uvicorn 的做法以实现为准）：`modules=["tests.fakes.composition"]`，假 `OwnerBootstrap` 返回 `"http://127.0.0.1:8420/setup?token=t"`，`announce` 收到含该链接与「电脑合上就停」的两行。
  - `test_reset_password_prints_link`：`cmd_up(["--data-dir", d, "--reset-password", "a@b.c"])` 打出假实现给的链接，返回 0，不起 HTTP。
  - `test_up_is_discovered`：`cli.main.build_parser().parse_args(["up", "--check"])` 的 `handler` 是 `cmd_up`。
- [ ] **Step 2: 跑，确认失败。**
- [ ] **Step 3: 实现**。`cmd_up` 是命令行入口，可以读 `HOME`；业务函数都由参数注入。`--service` 先确保初始化，再装服务并打印单元文件路径与「重启电脑后会自己起来」，不前台跑。`modules` 只给测试用，不做成命令行参数。
- [ ] **Step 4: 跑通**；ruff、mypy。
- [ ] **Step 5: Commit** `xuanpu up：检查、首次初始化、迁移、起服务与开机自启、本机找回口令`

### Task 6: 一条命令安装与验收计时脚本

**Files:**
- Create: `deploy/install.sh`
- Create: `scripts/acceptance/selfhost_up.py`
- Test: `tests/deploy/test_install_script.py`（新）、`tests/deploy/test_selfhost_up_script.py`（新）

**Interfaces:**
- Produces: `install.sh` 认环境变量 `XUANPU_RELEASE_URL`（缺省 `https://github.com/LumoraX/xuanpu/releases/latest/download`）、`XUANPU_UP_ARGS`（透传给 `xuanpu up`）；`selfhost_up.py` 的 `StepTimer`（`with timer.step("名字"):` 记秒数，`timer.report() -> dict[str, float]`）与 `main(argv) -> int`。

- [ ] **Step 1: 写失败的用例**（假的 `curl`、`uv`、`xuanpu` 放进临时 `PATH`，每个把参数追加进一个日志文件）：没有 `uv` 时先 `curl -LsSf https://astral.sh/uv/install.sh | sh`（假 curl 输出一段创建假 `uv` 的脚本）；然后 `uv tool install` 的参数里有 `xuanpu`、`taifeng`、`taifeng-sandbox`、`taifeng-stores` 四个来自 `XUANPU_RELEASE_URL` 的轮子（先下载 `wheels.txt` 清单）；最后执行 `xuanpu up`；已有 `uv` 时不调安装器；`uv` 失败时脚本非零退出、不执行 `xuanpu up`。`bash -n deploy/install.sh` 通过。`selfhost_up.py` 的 `StepTimer` 记下顺序与非负秒数，`--help` 能跑。
- [ ] **Step 2: 跑，确认失败。**
- [ ] **Step 3: 实现** `install.sh`（`set -euo pipefail`；`sh` 兼容的入口可以 `exec bash`；Release 上的轮子清单文件 `wheels.txt` 由发版附上——在 `docs/guides/selfhost.md` 写明）与 `selfhost_up.py`（步骤：执行安装命令 → 等 `/healthz` → 从输出取设置链接 → `POST /v2/auth/signup` 带 `setup_token` → `POST /v2/commands/agenda.create_todo`（名称以 L4 的为准，脚本参数可改）→ `POST /v2/conversation/messages`，模型指向 `--model-base-url` 的兼容端点；每步计时，写 JSON 报告；总时长超过 600 秒返回 1）。
- [ ] **Step 4: 跑通。**
- [ ] **Step 5: Commit** `一条命令安装与自托管验收计时脚本`

### Task 7: 能发版：镜像脚本、财务镜像、办公沙盒依赖

**Files:**
- Modify: `docker/deploy.sh`（第 23–25 行改为在仓库根 `uv build --wheel --out-dir …`；`uv export` 去掉 `--all-packages`/`--no-emit-workspace`，改 `--no-emit-project`）
- Modify: `docker/finance/Dockerfile`、`docker/finance/build_image.py`（装根轮子 `xuanpu[s3]`，不再引用 `packages/`）
- Modify: `docker/office-sandbox.Dockerfile`、`docker/office-requirements.in`（`python-docx`、`openpyxl`、`matplotlib`；`fonts-noto-cjk`）；`docker/office-requirements.lock` 按文件头写的方法重新生成（要外网；拿不到就在报告里列为遗留，`.in` 照改）
- Modify: `docker/Dockerfile` 只在需要时（`xuanpu up` 在镜像里能跑：`CMD` 不变，文档给 `docker run … up --data-dir /data --host 0.0.0.0`）
- Test: `tests/cli/test_docker_release.py`（加用例）

- [ ] **Step 1: 写失败的用例**：用既有的假 `uv`/`docker`，断言 `uv build` 调用里没有 `packages/`、有一次在仓库根的 `--wheel`，`uv export` 带 `--no-emit-project`；`OUTPUT_MODE=load` 时 `docker buildx build` 带 `--output type=docker` 且不 `push`；`grep -r "packages/" docker/` 为空；`build_image.py` 生成的 Dockerfile 文本里装的是 `xuanpu` 根轮子；`office-requirements.in` 含三个包，`office-sandbox.Dockerfile` 含 `fonts-noto-cjk`。
- [ ] **Step 2: 跑，确认失败。** **Step 3: 改。** **Step 4: 跑通。**
- [ ] **Step 5: Commit** `能发版：镜像脚本与财务镜像改用根轮子，办公沙盒带上文档表格画图依赖与中文字体`

### Task 8: 生产迁移 0026 对账

**Files:**
- Create: `deploy/prod/preflight_0026.py`
- Test: `tests/deploy/test_preflight_0026.py`（新，`postgres` 标记）

**Interfaces:**
- Produces: `async def inspect(conn, namespace) -> Verdict`（`Verdict = Literal["needs_reconcile", "clean"]`）；`async def reconcile(conn, namespace) -> bool`（在一个事务里删 `26|desktop_handoff` 行，返回是否删了）；`def check_backup(path: Path, *, now: float, max_age_seconds: float = 86400) -> None`（不存在、为空或早于 24 小时抛 `SystemExit` 带说明）；`main(argv) -> int`：`--dsn`（必填）、`--schema public`、`--apply`、`--backup 文件`；`--apply` 删行后调 `server.kernel.storage.controlplane.schema.apply_migrations` 迁到最新并打印执行了什么。

- [ ] **Step 1: 写失败的用例**：
  - `test_reports_and_reconciles_production_ledger`：在独占 schema 里建**旧形态**台账（`version` 主键、无 `migration_set`），对 0001–0025 逐个执行脚本并记行，再执行 `0027_desktop_handoff` 脚本、记行 `(26, 'desktop_handoff', <其摘要>)`；`inspect` 得 `needs_reconcile`；`main([... "--apply", "--backup", 新文件])` 返回 0；之后台账的 `(migration_set, version, name, checksum)` 集合与同库另一个全新 schema `apply_migrations` 后的完全一致。
  - `test_converted_ledger_shape`：同上，但台账是 W0b 转换后的形态（有 `migration_set`，行在 `controlplane`）——同样认出并对账（Review Focus 5）。
  - `test_clean_ledger_untouched`：全新迁移的库 `inspect` 得 `clean`；`--apply` 返回 0，台账行数与内容不变。
  - `test_apply_requires_fresh_backup`：没给 `--backup`、文件不存在、mtime 是 25 小时前，都非零退出且不改任何行。
- [ ] **Step 2: 跑（沙盒外），确认失败。** **Step 3: 实现。** **Step 4: 跑通。**
- [ ] **Step 5: 运维手册**：`docs/guides/operations.md` 原「0026 撞号」段落（第 447–469 行附近）改为指向 `preflight_0026.py` 的用法，命令与输出取 Step 4 实际跑出的。
- [ ] **Step 6: Commit** `生产迁移 0026 对账脚本：只读检查与带备份核对的修正`

### Task 9: Google Cloud 测试服务器

**Files:**
- Create: `deploy/gcp/lib.sh`（`ensure <描述命令…> -- <创建命令…>`：描述成功就跳过，否则创建）、`provision.sh`、`deploy.sh`、`backup.sh`、`restore.sh`
- Create: `deploy/gcp/files/Caddyfile`、`compose.gcp.yml`（在 `docker/compose.yml` 之上加 Caddy、配置从 `/run/xuanpu/config.json` 挂入）、`render_config.sh`（从 Secret Manager 取密钥渲染到 tmpfs 的 `/run/xuanpu/config.json`）、`xuanpu-config.service`、`xuanpu-backup.service`、`xuanpu-backup.timer`（每天 03:30）
- Create: `docs/guides/test-server.md`
- Test: `tests/deploy/test_gcp_scripts.py`（新）

**Interfaces:**
- Produces: `provision.sh` 认 `GCP_PROJECT`（必填）、`GCP_REGION`（缺省 `asia-east1`）、`GCP_ZONE`（缺省 `${GCP_REGION}-b`）、`XUANPU_DOMAIN`（必填）、`ALERT_EMAIL`（必填）；建：服务账号（只授 `roles/secretmanager.secretAccessor` 于各密钥、`roles/storage.objectAdmin` 于备份桶）、静态 IP、防火墙（`tcp:80,443` 对全网；`tcp:22` 只对 `35.235.240.0/20`）、虚拟机（`e2-standard-2`、`debian-12`、`enable-oslogin=TRUE`、持久盘）、备份桶（生命周期 30 天删除）、Secret Manager 密钥（`xuanpu-master-key`、`xuanpu-root-key-hash`、`xuanpu-google-client`、`xuanpu-feishu-app`、`xuanpu-smtp`；只建空壳，值由人填）、可用性检查与邮件告警通道；`deploy.sh <版本>` 经 IAP SSH：拉镜像、`docker compose run --rm migrate`、再 `up -d`。

- [ ] **Step 1: 写失败的用例**：假 `gcloud` 脚本把参数追加进日志，并按一个状态目录判断 `describe` 成败（建过的资源在状态目录留标记）；`provision.sh` 连跑两次：第一次每类资源有一条 `create`，第二次没有任何 `create`/`add-iam-policy-binding` 之外的变更且退出 0（验收 8 的前半）；缺 `GCP_PROJECT` 退出 2；防火墙规则里 22 端口的源只有 `35.235.240.0/20`；`backup.sh` 用假 `docker`、`gcloud storage cp` 产出 `pg_dump` 与 `data_dir` 打包两个对象名带日期；`restore.sh` 的参数检查；全部脚本 `bash -n` 通过。
- [ ] **Step 2: 跑，确认失败。** **Step 3: 实现。** **Step 4: 跑通。**
- [ ] **Step 5: 手册** `docs/guides/test-server.md`：开通、部署、备份、恢复演练、密钥轮换、健康检查；开头写明「本篇的命令尚未在真实项目上执行（需要有 GCP 凭据的人按本篇做一遍，把实际输出补进来）」，每段命令下留「实际输出」小节标为待补。
- [ ] **Step 6: Commit** `Google Cloud 测试服务器：幂等开通、部署、每晚备份与恢复脚本`

### Task 10: 许可证与应用验证材料

**Files:**
- Modify: `LICENSE`（版权行 `Copyright 2026 LumoraX`，Apache 2.0 全文保留，末尾 `Additional Terms` 两条，原文照设计稿 5.6）、`pyproject.toml`（`license = "LicenseRef-Xuanpu"`、`license-files = ["LICENSE", "NOTICE"]`）
- Create: `NOTICE`（版权；「附加条款待律师审」；附加条款的中文说明；第三方：taifeng、taifeng-sandbox、taifeng-stores 仍是纯 Apache-2.0，附加条款只管玄圃自己的代码；Noto CJK 字体按 SIL OFL 1.1）
- Create: `deploy/legal/privacy.md`、`deploy/legal/terms.md`（草稿，隐私政策写明遵守 Google API Services User Data Policy 的 Limited Use 要求；标明待律师审）
- Create: `docs/guides/app-verification.md`（设计稿 5.7：Google 范围清单按「非敏感 / 敏感 / 受限」分类——登录 `openid email profile`；日历、通讯录、邮件、文档的范围以 L5 设计稿为准列出；品牌验证材料；上线状态选「In production」；提交验证与 CASA；飞书两条路：商店应用、各公司管理员安装，步骤与耗时；自托管的人自己登记应用的步骤）
- Test: `tests/meta/test_license.py`（新）

- [ ] **Step 1: 写失败的用例**：`LICENSE` 含 `Apache License`、`Version 2.0, January 2004`、`END OF TERMS AND CONDITIONS`、`Additional Terms`、`Marks.`、`Hosted service.`，不含 `待律师审`；`NOTICE` 存在且含 `待律师审`；`tomllib` 读 `pyproject.toml` 得 `license == "LicenseRef-Xuanpu"` 与 `license-files == ["LICENSE", "NOTICE"]`；`deploy/legal/privacy.md` 含 `Limited Use`。
- [ ] **Step 2: 跑，确认失败。** **Step 3: 写。** **Step 4: 跑通**；`uv build --wheel` 能打出轮子（`license-files` 生效，沙盒里拿不到缓存就在沙盒外用 `UV_CACHE_DIR=$TMPDIR/uv-cache`）。
- [ ] **Step 5: Commit** `许可证改为 Apache 2.0 加两条附加条款（待律师审），备齐 Google 与飞书应用验证材料`

### Task 11: 文档同步

**Files:**
- Create: `docs/guides/selfhost.md`（安装、`xuanpu up` 各参数、数据目录里有什么、备份就是拷 `xuanpu.db*` 与对象目录、开机自启、找回口令、Windows 用 WSL2、旧功能在 SQLite 模式下不可用；命令与输出用 Task 5 测试里实际得到的，`--check` 在本机实际跑一次贴输出）
- Modify: `docs/guides/operations.md`（「第一版配置」加 `v1.selfhost` 小标题：没有字段，SQLite 控制面怎么选、库文件默认位置、B 层不跨重启与旧功能拦截）、`docs/guides/README.md`（加三篇）、`docs/architecture/deployment.md`（SQLite 控制面的 A/B 两层、同库文件、计数）、`docs/guides/docker-deployment.md`（`OUTPUT_MODE=load`、`up` 的 Docker 用法）
- Modify: `docs/roadmap.md` 与 `docs/product-gap.md` 里本线做完的项（规划总览第 1 节第 10、13 条的状态）

- [ ] **Step 1: 写与改上面的文档。**
- [ ] **Step 2: 核对**文档里的命令都能对上代码里的参数名（`grep` 每个 `--` 参数在 `cli/commands/up.py` 里）。
- [ ] **Step 3: Commit** `文档：自托管手册、SQLite 控制面的架构说明、第一版配置的 v1.selfhost`

### Task 12: 完成定义与全分支审查

- [ ] 全量默认测试（沙盒内，后台）：`.venv/bin/python -m pytest -q -o faulthandler_timeout=300 -p no:cacheprovider` → 0 failed / 0 errors
- [ ] Postgres（沙盒外）：`XUANPU_TEST_PG_DSN=... XUANPU_TEST_REQUIRE=postgres .venv/bin/python -m pytest -m "postgres and not finance" -q -p no:cacheprovider` → 0 failed
- [ ] `ruff check --select F,S108,I,TC server web cli spec sdk finance tests plugins evals`；`mypy server web cli spec sdk finance plugins evals`
- [ ] `LINT_IMPORTS=.venv/bin/lint-imports bash scripts/ci/boundaries.sh | tail -1` ≤ 3/389
- [ ] 全分支审查（派评审子代理，给它设计稿与 `git diff v1/integration...HEAD`），修掉问题
- [ ] 报告写到 `.superpowers/lane-report.md`

## 不在本线能执行的（报告里标「需要有云凭据的人」）

验收 1 的真机计时（干净的 Linux 虚拟机与 macOS、各线合入后的完整第一版）、验收 6 的真实镜像构建（本机没有 Docker）、验收 8 的真实开通与恢复演练、验收 10 的 Google 同意屏幕与 8 天刷新令牌。
