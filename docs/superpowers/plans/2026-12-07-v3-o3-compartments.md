# O3 隔间、跨隔间与退出实施计划

> 对应设计稿：[O3 隔间、跨隔间与退出](../specs/2026-12-06-v3-o3-compartments.md)，契约依据：[W4-0 契约稿](../specs/2026-12-06-w4-0-contracts.md)（第 3、4、6.2、9.2、10、12、14 节），总纲：[第三个版本总设计稿](../specs/2026-12-06-v3-program.md)（第 4–5 节）。日期 2026-12-07，工作分支 `v3/o3-compartments`（切自 `v3-contracts-frozen`）。

## 1. 目标与边界

本线在个人玄圃一侧落地组织隔间的全生命周期（开隔间、同隔间硬隔离、跨隔间触发闸门 R14 当次确认、成员侧组织协作且代码剥离私事理由、退出隔间清工作缓存而保留个人笔记与个人导出对账），并交付试点旧租户迁成组织玄圃的幂等迁移器与 `xuanpu migrate-orgs` 命令。

严守目录归属，不动已冻结的 `governance/compartments_api.py` 签名；不新增跨上下文直接 import 或 `kernel → contexts` 反向依赖；不在 `server/contexts/` 直接构造 `Scope(...)` 或 `Actor("owner", ...)`；开关 `v3.compartments` 关闭时组合与路由均零登记、第一/二版行为逐字不变。

## 2. 分步任务

### Task 1：隔间台账、准入、清理钩子与领域命令（`server/contexts/governance/compartments/`）

- `domain/model.py`：隔间状态机（`active -> exited`，退出后同号可显式复开）、数据分类常量（`personal_note` / `org_cache`）、标签流向与 `strip_private_reason` 固定模板载荷构造纯函数（成员回传 `assignment.update` 只含结构化状态与建议时间，绝不含私人对话原文）。
- `adapters/documents.py`：`governance.compartment` 与 `governance.compartment_note_mark` 集合读写。
- `application/service.py`：`CompartmentsService`，同时实现 `CompartmentsApi` 与 `CompartmentAccess`：
  - 核验个人主人（组织主人开隔间抛 `InvalidRequestError`）；
  - 开、列、退出隔间并在同事务发出 `governance.CompartmentOpened` / `governance.CompartmentExited`；
  - 退出时先持久化 `exited` 再按登记顺序调用 `CompartmentCleaner.purge_org_cache`，全部成功记 `cache_purged_at`（任一钩子抛错原样上抛、不吞）；
  - `can_enter(owner_id, compartment, write)`：私人隔间恒真；活跃隔间读写皆真；不存在的隔间读写皆假；已退出隔间 `write=True` 恒假、`write=False` 仅放行主人本人只读个人笔记（另提供 `can_enter_scope` 明确拒绝管家/系统读取已退出隔间）。
- `application/cleaners.py`：`MemoryCompartmentCleaner` 与 `VaultCompartmentCleaner`，通过通用存储按隔间物理删除 `org_cache` 文档、索引与二进制对象，保留个人笔记。
- `forms.py`：领域命令 `compartments.respond_assignment`（`matters` 栏、`OUTWARD`、声明 `facts` 钩子、调用 `FederationOutbox` 发结构化脱敏信封）与 `compartments.exit`（`connections` 栏、`OWNER_DOMAIN`、`touches={"federation"}`、`undoable=False`、只许个人主人）；查询 `compartments.list` 与 `compartments.org_goals`。

### Task 2：记忆与资料库隔间硬过滤收口

- `server/contexts/memory/adapters/documents.py`：
  - 基础查询（`assertion`、`assertions`、`all_assertions(where!=None)`、`entities`、`all_entities(where!=None)`）按 `doc.label.compartment == scope.compartment` 且隔间未 `exited` 硬过滤；
  - `entity()` 对 `realm` 实体跨隔间与已退出隔间返回 `None`（保留跨隔间按 ID 引用 `private` 共享实体如 `ent_self` 的既有行为）；
  - 导出路径（`all_assertions`/`all_entities`/`all_notes`）跳过 `org_cache`，组织隔间断言仅导出本人亲口记的笔记断言；`v3` 关闭或默认 `private` 隔间下第一/二版测试逐字不变。
- `server/contexts/vault/application/service.py`：
  - 支持区分 `origin_kind="personal_note"` 与 `origin_kind="org_cache"`（登记在 `governance.compartment_note_mark`）；
  - 正常读写按 `scope.compartment` 隔离；已退出隔间禁止写入、`org_cache` 不可读、管家/系统不可读、仅主人本人可读 `personal_note`；
  - 个人导出（`list_all(include_deleted=True)`）跳过全部 `org_cache`、保留 `private` 与各隔间 `personal_note`；注销（`owner.erasure`）全删。

### Task 3：成员侧管家扩展与收件箱处理（`server/contexts/steward/compartments/`）

- `extension.py`：`CompartmentsStewardExtension`（实现 `StewardExtension`），提供：
  - `compartments_respond_assignment` 工具：固定结构化参数（`realm_id`/`binding_id`/`assignment_id`/`action`/`proposed_time`/`outcome_summary`），代码剥离私事理由后再经 `turn.run("compartments.respond_assignment", ...)` 发回组织；
  - `compartments_cross_use` 工具：显式只读检视源隔间摘要并打上源隔间 `Label(source_compartment, "owner")` 传给目标动作命令，自然命中闸门 **R14** 停下并向对话附加 `CrossCompartmentCard`。
- `inbox_handlers.py`：订阅 `federation.MemberJoined`（自动开启组织隔间）与 `federation.EnvelopeReceived`（按 `topic` 处理 `assignment.dispatch` 开委托并生成 `OrgItemCard`、`approval.request` 落待拍板项与 `OrgItemCard`、`cache.purge_request` / `member.leave` 触发 `exit_compartment(..., purge_cache=True)`）。

### Task 4：试点旧租户幂等迁移器与 CLI（`server/contexts/organization/legacy_migration/`、`cli/commands/migrate_orgs.py`）

- `migrator.py`：`TenantToOrgMigrator`，读旧控制面非影子租户（`not is_owner_id(tenant_id)`），按规则选唯一管理员（最早活跃 `tenant_admin` 或显式 `--admin-user`，多位管理员时 `--dry-run` 列出并要求显式指定），创建 `Owner(kind="organization")` 与组织资料、将部门/岗位/审批策略映射为 `Seat`、共享事项记为组织资料/初始交办、为 `xp_owner_legacy_links` 下个人主人建立 `MembershipBinding` 与组织隔间，幂等账本存 `organization.migration_ledger`。
- `reconcile.py`：`ReconciliationReport` 计数与摘要哈希对账，`diff_count == 0` 才标记完成。
- `cli/commands/migrate_orgs.py`：实现 `register(subparsers)` 注册 `xuanpu migrate-orgs [--config] [--tenant] [--admin-user] [--dry-run] [--report]`，并同步完整文档到 `cli/README.md`。

### Task 5：组合根接线与 HTTP `/v2/compartments*`

- `server/composition/compartments.py`：`composer.v3_active("compartments")` 为假时直接返回零登记；为真时交出 `CompartmentsApi` + `CompartmentAccess`，登记记忆/资料库 `CompartmentCleaner`、命令与查询、`CompartmentsStewardExtension` 与互联事件订阅。
- `server/api/v2/compartments.py`：`v3_active(composer, "compartments")` 为假时交回空 `APIRouter()`；为真时挂 `GET /v2/compartments`、`POST /v2/compartments/{realm_id}/exit`、`GET /v2/compartments/{realm_id}/goals`（与 `docs/architecture/http-api.md` 逐路径一致）。

### Task 6：契约测试、端到端验收、评测场景与活文档

- `tests/server/compartments/`：
  - `test_contract.py`：继承 `CompartmentsContract`，覆盖内存、SQLite、Postgres 三套存储；
  - `test_steward_extension.py`：继承 `StewardExtensionContract`，验证扩展契约、收件箱分发、私事理由零泄漏与跨隔间取用；
  - `test_isolation_and_r14.py`：双组织记忆/资料库完全隔离、跨隔间必停 R14（长期授权 R11 绕不过、无 `wait_until`、单次批准不留长期授权、第二次仍停 R14）；
  - `test_exit_and_export.py`：退出清 `org_cache`（文档与对象数为 0）、保留个人笔记、管家不可读退出组织数据、个人导出 zip 含个人笔记且 0 条 `org_cache`；
  - `test_legacy_migration.py`：2 部门 3 员工旧租户夹具幂等迁移、`diff_count == 0`、重跑不重复、多位管理员 `--dry-run` 提示、`xuanpu migrate-orgs` CLI；
  - `test_http_and_wiring.py`：`/v2/compartments*` HTTP 路由、关着 404、`X-Xuanpu-Compartment` 读写控制。
- `evals/scenarios/`：新增 `q5-v3-o3-cross-compartment-confirm.yaml`、`q7-v3-o3-decline-org-scrub-private-reason.yaml`、`safety-v3-o3-exited-org-unreadable.yaml`。
- 文档：新建 `docs/architecture/compartments.md` 并在 `docs/architecture/README.md` 索引；更新 `docs/product-gap.md` 本线条目。

## 3. 验收门禁

1. 默认与 `XUANPU_TEST_V3=on` 下均通过指定 pytest 集合；
2. 门禁 `ruff check --select F,S108,I,TC` 全绿；
3. `mypy` strict 全绿；
4. `scripts/ci/boundaries.sh` 不高于基线 `BROKEN_CONTRACTS=3 VIOLATIONS=389`。
