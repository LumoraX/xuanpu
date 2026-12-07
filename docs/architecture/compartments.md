# 隔间、跨隔间与退出（O3）

> 对应设计稿：[O3 隔间、跨隔间与退出](../superpowers/specs/2026-12-06-v3-o3-compartments.md) · 实施计划：[2026-12-07 O3 实施计划](../superpowers/plans/2026-12-07-v3-o3-compartments.md) · 契约依据：[W4-0 契约稿](../superpowers/specs/2026-12-06-w4-0-contracts.md)第 3、4、6.2、9.2、10、12 节。
>
> 本模块由开关 `v3.compartments.enabled`（需 `v1.enabled`、`v2.enabled`、`v3.enabled` 同时开启）控制；开关关闭时组合模块零登记，HTTP 路由返回空 `APIRouter()`，第一、二版行为逐字不变。

## 1. 组件与目录

| 模块 | 职责 |
| --- | --- |
| `server/contexts/governance/compartments/` | `CompartmentsService`（同时实现 `CompartmentsApi` 与 `CompartmentAccess`）、领域状态机与私事理由剥离纯函数、`governance.compartment` / `governance.compartment_note_mark` 文档读写、`MemoryCompartmentCleaner` 与 `VaultCompartmentCleaner` 清理器、命令与查询表单 |
| `server/contexts/memory/adapters/documents.py` | 补齐同隔间与退出隔间硬过滤：基础断言/实体/笔记查询默认只返回 `label.compartment == scope.compartment` 且所属隔间未 `exited` 的数据；导出跳过 `org_cache` 并仅导出个人笔记与本人亲口断言 |
| `server/contexts/vault/application/service.py` | 区分 `origin_kind="personal_note"` 与 `origin_kind="org_cache"`（归类标记存 `governance.compartment_note_mark`）；退出隔间拒绝写入、禁止读取 `org_cache`、拒绝管家/系统读取、仅允许主人本人只读个人笔记；个人导出跳过全部 `org_cache`、保留私人数据与个人笔记 |
| `server/contexts/steward/compartments/` | 成员侧组织协作管家扩展 `CompartmentsStewardExtension`（`compartments_respond_assignment` 剥离私事理由、`compartments_cross_use` 显式附带源隔间标签触发 R14 并出 `CrossCompartmentCard`）与互联事件处理器 `CompartmentInboxHandlers`（`MemberJoined` 自动开隔间，`EnvelopeReceived` 分发交办、拍板与清缓存请求） |
| `server/contexts/organization/legacy_migration/` | `TenantToOrgMigrator` 与 `reconcile.py`：把旧控制面非影子租户幂等迁成组织玄圃，按部门/岗位/审批策略建席位，为已回填个人主人建互联绑定与隔间，产出前后计数与摘要对账报告（`organization.migration_ledger` 保证重跑幂等） |
| `cli/commands/migrate_orgs.py` | `xuanpu migrate-orgs [--config] [--tenant] [--admin-user] [--dry-run] [--report]`，经 `cli/commands/` 自动发现 |
| `server/composition/compartments.py` | 段生效时交出 `CompartmentsApi`、`CompartmentAccess`，登记记忆/资料库清理器、命令/查询、管家扩展与互联订阅 |
| `server/api/v2/compartments.py` | `GET /v2/compartments`、`POST /v2/compartments/{realm_id}/exit`、`GET /v2/compartments/{realm_id}/goals` |

## 2. 隔间准入、跨隔间与退出规则

1. **准入矩阵（`CompartmentAccess.can_enter` / `can_enter_scope`）**：
   - `private` 隔间：读写恒允许；
   - `active` 组织隔间：本主人读写允许，其他主人读写一律拒绝；
   - `exited` 组织隔间：`write=True` 恒返回 `False`（HTTP 带 `X-Xuanpu-Compartment` 写请求回 `403 compartment_closed`）；管家、系统与匠人读取一律拒绝；主人本人读（`write=False`）仅允许在「更多」只读查看自己留下的 `personal_note`。
2. **跨隔间 R14**：
   - 管家经 `compartments_cross_use` 或命令总线带入源隔间 `Label(source_comp, "owner")` 执行另一隔间动作时，命中第三版闸门 **R14**（排在 R3、R10、R11、R12 之前），即使存在对目标组织的长期授权（R11）仍停在门前（`wait_until is None`），发出 `governance.CrossCompartmentRequested` 并附加 `CrossCompartmentCard`。主人批准一次仅放行当次暂存，第二次仍停 R14。
3. **私事理由代码级剥离**：
   - `build_assignment_update_payload` 与 `scrub_assignment_response` 以固定结构化模板构造发往组织的 `assignment.update` / `assignment.deliver` 信封，只放状态、清洗后的建议时间或客观成果摘要，绝不把私人对话原文或看病/家事理由带入信封。
4. **退出清缓存与个人导出**：
   - `exit_compartment(..., purge_cache=True)` 先在事务内写 `exited` 并发出 `governance.CompartmentExited`，再依次调用全部登记的 `CompartmentCleaner` 物理删除该隔间 `org_cache` 文档、全文索引与对象存储 blob（钩子抛错原样上抛，不吞），全成功后写 `cache_purged_at`。
   - 个人整份导出（`VaultExportable` / `MemoryExportable`）始终跳过 `org_cache`，保留私人隔间数据与各组织隔间里的个人笔记；账号注销（`owner.erasure`）仍清净全部数据。

## 3. 存储集合与命令

- 文档集合（零新 SQL 迁移）：`governance.compartment`、`governance.compartment_note_mark`、`organization.migration_ledger`。
- 领域命令：
  - `compartments.respond_assignment`（`matters` 栏，`OUTWARD`，带 `facts` 钩子）；
  - `compartments.exit`（`connections` 栏，`OWNER_DOMAIN`，`touches={"federation"}`，只许个人主人）。
- 查询：`compartments.list`、`compartments.org_goals`。
