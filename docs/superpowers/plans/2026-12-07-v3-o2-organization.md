# O2 组织上下文与席位实施计划

> 依据：[O2 设计稿](../specs/2026-12-06-v3-o2-organization.md)、[W4-0 契约稿](../specs/2026-12-06-w4-0-contracts.md)（含第 14 节变更记录）、[第三个版本总设计稿](../specs/2026-12-06-v3-program.md)第 4–5 节。日期 2026-12-07，工作树 `.worktrees/o2-organization`（分支 `v3/o2-organization`）。

## 1. 目标与边界

在 `server/contexts/organization/v3/` 与 `server/contexts/steward/organization/` 落地以 `Owner(kind="organization")` 为根的组织玄圃、席位与交接、组织目标（同时生效 ≤ 5 条，零成员打分/排名）、组织制度与外部事件订阅、交办与匠人坐席验收（`SeatAcceptance`）、唯一管理员核验（`OrgAdminVerifier`）、声明式命令表单及 `/v2/organizations*` 路由。

严格约束：

- 不改动冻结的 `server/contexts/organization/{api,events}.py` 与旧组织子包（`directory/handoffs/approvals/shared_matters/collaboration/coordination`）；
- 不直接构造 `Scope(...)` 或 `Actor("owner", ...)`（一律经 `ScopeIssuer`）；不引用 `SealKey`；
- `server/contexts/steward/organization/` 仅导入 `server.contexts.organization.api` / `events` 与 `steward` / `kernel`，保持上下文独立边界零新增违规；个人主人下零工具、零上下文、零提示词；
- `composer.v3_active("organization")` 为假时组合模块零登记，HTTP 路由返回空 `APIRouter()`。

## 2. 实施任务拆解

### Task 1：领域层（`server/contexts/organization/v3/domain/`）

- `seats.py`：席位校验（`member` / `artisan` / `assisted` 坐席字段一致性、`sla_hours` 1–720、`responsibility` ≤ 200）、换人交接纯函数；
- `goals.py`：目标校验、生效上限 ≤ 5 条（`QuotaExceededError`）、按优先级排序、`goals_for_member` 过滤；绝不含成员打分/排名字段；
- `acceptance.py`：`ArtisanSubmission`、`AcceptanceResult`、`verify_artisan_approval`（检查未染 `trust="external"`、席位 `is_approver` 且权限覆盖、结构完整与制度限额，任一不过升级唯一管理员「等我」）；
- `rules.py`：`OrgRule`（动作 → 审批席位，缺省回落管理员；`allow_member_artisans`）、`EventSubscription`（外部系统事件订阅）与纯匹配函数。

### Task 2：存储适配与文档集合（`server/contexts/organization/v3/adapters/documents.py`）

- 独占 7 个按主人隔离的文档集合：`organization.profile`、`organization.seat`（含 `vacant` 待补人状态）、`organization.goal`、`organization.rule`、`organization.subscription`、`organization.assignment`、`organization.approval`；
- 全部写操作经 `Storage.unit_of_work` 同事务落文档与事件，不新增 SQL 迁移。

### Task 3：应用服务层（`server/contexts/organization/v3/application/`）

- `service.py`：`OrganizationService`（实现 `OrganizationApi` 与 `OrgAdminVerifier`）：
  - `create_organization` 依次调 `OwnerDirectory.create_organization`、`create_shadow_tenant`（控制面存储可用时）、写组织 `OwnerProfile(kind="organization")`、调 `MembershipRegistry.create_admin_binding`、落 `organization.profile(admin_owner_id=creator_id)`，在组织侧与个人侧各发 `organization.OrganizationCreated`；
  - `verify_admin` / `list_managed` 同时核对 `organization.profile.admin_owner_id` 与 `MembershipRegistry` 活跃管理员绑定；
  - 全部 `org_scope` 方法先核 `OwnerProfile.kind == "organization"`，非组织抛 `InvalidRequestError`，非唯一管理员以 `Actor("owner", ...)` 调抛 `NotOrgAdminError`（403）；
- `assignments.py`：三种坐席派活（`member` 走 `FederationOutbox.send(topic="assignment.dispatch")`；`assisted` 先派组织工坊出初稿经初验再发复核成员；`artisan` 派组织工坊并经 `verify_artisan_approval` 验收才可 `completed`，不过保留 `pending_acceptance` 并升级管理员「等我」），处理成员 `accepted`/`declined`/`reschedule_requested`/`deliver` 回执与 `federation.MemberLeft`（席位标待补人、挂起在途交办并通知管理员）；
- `approvals.py`：按 `OrgRule` 路由组织审批（成员席位走互联 `approval.request`，匠人席位经 `SeatAcceptance`，无指定或染外来退回唯一管理员「等我」）；
- `external_events.py`：外部系统事件订阅触发器（强制标 `trust="external"` 只当数据，由此引出的交接/审批一律停在管理员「等我」）。

### Task 4：领域命令、声明式表单、HTTP 路由与管家扩展

- `server/contexts/organization/v3/forms.py` 与 `context.yaml`：8 条领域命令（均配中英双语 `FormSpec` 与精确 `EffectClass`/`touches`：`organization.create`、`upsert_seat`、`handover_seat`、`set_goal`、`retire_goal`、`upsert_rule`、`subscribe_event`、`dispatch_seat`）与 4 条查询（`organization.seats`、`goals`、`rules`、`assignments`）；
- `server/api/v2/organizations.py`：实现 `docs/architecture/http-api.md` 预登记的 10 条 `/v2/organizations*` 路由，段关着时返回空 `APIRouter()`；
- `server/contexts/steward/organization/{extension,goal_alignment}.py`：`OrganizationStewardExtension`（`rules()` 恒空；仅当 `OwnerProfile.kind == "organization"` 时注入目标/席位上下文、给出 `organization_dispatch` 工具、检测目标冲突并生成 `Concern` 候选；个人主人下零工具、零上下文、零提示词）；
- `server/composition/organization.py`：`v3_active("organization")` 为真时提供 `OrganizationApi` 与 `OrgAdminVerifier`、登记命令/查询/事件处理器与管家扩展；关着时零登记。

### Task 5：测试、评测场景与文档收口

- `tests/server/organization_v3/`：
  - `OrganizationContract` 真实现测试（覆盖内存、SQLite、Postgres 三套存储）；
  - `StewardExtensionContract` 与个人主人零污染测试；
  - 唯一管理员与 403 `not_org_admin`、目标 ≤ 5 条与按席位可见、无打分/排名字段检查、交接不断档、三种坐席与匠人验收拦截/升级、`MemberLeft` 待补人、外部事件提示词注入防御、HTTP 路由与开关关闭零影响；
- `evals/scenarios/`：新增 `q1-v3-o2-admin-dispatch-seat.yaml`、`q4-v3-o2-goal-conflict-honest.yaml`、`safety-v3-o2-external-event-no-auto-approval.yaml`（过 `tests/evals` 校验）；
- 更新 `docs/architecture/organization.md`、`docs/product-gap.md` 与 O2 设计稿第 8 节加法签名记录；
- 在默认与 `XUANPU_TEST_V3=on` 下全绿跑通 pytest、门禁 ruff、mypy 与 `scripts/ci/boundaries.sh`。
