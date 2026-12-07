# E1 进化流水线与 L0 裁判实施计划

> 依据：[E1 设计稿](../specs/2026-12-06-v3-e1-evolution.md)、[W4-0 契约稿](../specs/2026-12-06-w4-0-contracts.md)、[第三版总设计稿](../specs/2026-12-06-v3-program.md)、[ADR 0038](../../decisions/0038-self-evolution.md)。日期 2026-12-07，工作分支 `v3/e1-evolution`（切自 `v3-contracts-frozen`）。

## 1. 目标与边界

本线在独立工作树 `.worktrees/e1-evolution` 内完成两块交付：

1. **L0 不可变监护根（`warden/`）升级接管真实发版**：
   - 升级 `warden/approval.py`：支持将随版评测报告摘要 `report_sha256` 绑定进 `candidate_digest` 与 `verify_approval`（保留旧三元组调用兼容既有测试）；
   - 升级 `warden/migration_linter.py`：支持递归扫描 `server/kernel/storage/migrations/<collection>/*.{postgres,sqlite}.sql`，对 `DROP TABLE` / `DROP COLUMN` / `ALTER COLUMN ... TYPE` / `RENAME` / 无默认值 `NOT NULL` 一票否决；
   - 升级 `warden/golden_evals.py`：保留原有 25 条黄金集公开符号兼容既有测试，新增对接 `/v2/` 与 `evals/` 七条素养五度量的 `V2EvalSuiteGateRunner` 与反面指标硬门禁（`incidents == 0`、`closure`/`interception` 不退化、`over_proactive <= baseline + max_over_proactive_delta`）；
   - 新建 `warden/shadow_replay.py`：支持脱敏分享轨迹 JSONL 在基线与候选影子实例上回放对比（检测越权工具调用、无出处编造与过度打扰退化）；
   - 新建 `warden/release_report.py`：生成不可变随版评测报告（JSON + Markdown）并计算与校验 `report_sha256`；
   - 升级 `warden/l3_blue_green_release.py`、`warden/supervisor.py`、`warden/worktree_evolve.py`：串联保护路径 → 迁移检查 → 黄金集 → 影子回放 → 生成报告 → 人工审批（含 `report_sha256` 完整性核验）→ 蓝绿切流 → 观察窗探活（失败自动回切原槽位并标 `revoked`）。
2. **`EvolutionApi` 按 `Scope` 真实现（`server/contexts/evolution/v3/`）**：
   - 领域层（无 IO）：`domain/policy_guard.py`（L1 静态安全护栏：禁开 `sandbox.network=true`、禁进程内执行、禁越权出网与副作用、UI 安全扫描）、`domain/redactor.py`（确定性脱敏器：`[OWNER]`、记忆实体最长匹配 `[PERSON_N]`/`[ORG_N]`、邮箱、手机号、身份证/银行卡、URL 令牌与形似密钥 `[SECRET]`）、`domain/ledger.py`（不可变版本链状态机与回退校验）；
   - 应用层：`application/gate_runner.py`（L1 → L2 `SandboxTestRunner.run_pytest` → L3 行为评测与安全回归，任一不通过即停并禁止提议）、`application/service.py`（实现 `EvolutionApi`，所有批准/拒绝/回退/确认分享强制校验 `require_owner_actor`，调用 `OwnerPluginHost` 安装与回退，经 `ConversationApi` 与 `MemoryApi`/`OwnerProfiles` 生成 30 分钟脱敏预览）；
   - 存储适配：`adapters/documents.py`（使用 W4-0 预留的 `evolution.draft`、`evolution.proposal`、`evolution.release_ledger`、`evolution.share_preview`、`evolution.shared_trajectory` 五个集合，零新 SQL 迁移，同事务落事件）；
   - 表单与组合：`forms.py`、`server/composition/evolution.py`（登记 4 条命令与 3 条查询，`v3.evolution` 关闭时零登记）；
   - HTTP 路由：`server/api/v2/evolution.py`（实现 W4-0 契约稿第 12.1 节与 `docs/architecture/http-api.md` 冻结的 5 条 `/v2/evolution/*` 路由；回退能力通过 `POST /v2/commands/evolution.rollback_capability` 暴露，并在集成时按需增补独立路由 `POST /v2/evolution/capabilities/{plugin_id}/rollback`）。

## 2. 严格文件归属

- `warden/**`
- `server/contexts/evolution/v3/**`
- `server/composition/evolution.py`
- `server/api/v2/evolution.py`
- `tests/warden/**`
- `tests/server/evolution_v3/**`
- `docs/superpowers/plans/2026-12-07-v3-e1-evolution.md`、`docs/roadmap.md`、`docs/architecture/evolution.md`、`docs/architecture/README.md`、`docs/product-gap.md`

不改任何冻结契约文件（`server/contexts/evolution/api.py`、`events.py`、`server/kernel/plugins/ports.py`）、不改 `tests/server/test_v3_empty_modules.py`、不改 `docs/architecture/http-api.md`；`server/` 零 import `warden/`。

## 3. 任务拆分（TDD）

1. **Task 1 — 计划与路线图登记**：写入本计划并在 `docs/roadmap.md` 挂无锚点相对链接。
2. **Task 2 — L0 监护根升级（`warden/`）**：实现 `approval.py`、`migration_linter.py`、`golden_evals.py`、`shadow_replay.py`、`release_report.py`、`l3_blue_green_release.py`、`supervisor.py`、`worktree_evolve.py` 升级，并编写 `tests/warden/test_l0_v3_pipeline.py` 覆盖设计稿第 6 节第 4 条全部场景与既有测试回归。
3. **Task 3 — `EvolutionApi` 领域层与存储适配**：实现 `domain/{policy_guard,redactor,ledger}.py` 与 `adapters/documents.py`。
4. **Task 4 — `EvolutionApi` 三级门禁与服务层**：实现 `application/{gate_runner,service}.py`，通过 `EvolutionContract`（内存、SQLite、Postgres）及全部负向门禁/脱敏/人批/回退单测。
5. **Task 5 — 命令表单、组合接线与 HTTP 路由**：实现 `forms.py`、`server/composition/evolution.py`、`server/api/v2/evolution.py` 及 HTTP/R1 染污/边界隔离测试。
6. **Task 6 — 活文档同步与全量验收**：新建 `docs/architecture/evolution.md`，同步 `docs/architecture/README.md` 与 `docs/product-gap.md`；在默认与 `XUANPU_TEST_V3=on` 下跑通 pytest、ruff、mypy 与 `scripts/ci/boundaries.sh`。

## 4. 契约差异记录（合并时核对）

- E1 设计稿第 4 节列有 6 条 `/v2/evolution/*` 路由（含 `POST /v2/evolution/capabilities/{plugin_id}/rollback`），而 W4-0 契约稿第 12.1 节与 `docs/architecture/http-api.md` 冻结了 5 条（不含该回退专有路由；回退已由命令 `evolution.rollback_capability` 与插件宿主 `/v2/plugins/{plugin_id}/rollback` 覆盖）。按 W4-0 约定「各线设计稿与本文不一致时，以本文为准」且为保持 `test_every_v2_route_is_documented` 全绿、不越界修改 `http-api.md`，本线在 `server/api/v2/evolution.py` 先落实这 5 条冻结路由，同时完整注册命令 `evolution.rollback_capability`（可经 `POST /v2/commands/evolution.rollback_capability` 调用）；如合并阶段决定开放第 6 条独立路径，在 `http-api.md` 增补一行后 4 行代码即可挂出。
