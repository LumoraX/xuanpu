# 进化流水线与 L0 不可变裁判（E1）

> 依据：[E1 设计稿](../superpowers/specs/2026-12-06-v3-e1-evolution.md)、[W4-0 契约稿](../superpowers/specs/2026-12-06-w4-0-contracts.md)、[ADR 0038](../decisions/0038-self-evolution.md)。本页描述现行代码（在 `v3.evolution` 开关后）与独立 L0 监护根 `warden/` 的真实实现。

## 1. L0 不可变监护根（`warden/`）

`warden/` 作为独立于业务进程的只读 L0 裁判运行，`server/` 与 `plugins/` 中零处 import `warden/`（由 `tests/server/evolution_v3/test_evolution_http.py::test_server_and_plugins_never_import_warden` 静态守门），且 `L0Supervisor.check_protected_paths` 对任何改动 `warden/` 的候选提交一票否决。

| 模块 | 职责 |
| --- | --- |
| `warden/approval.py` | 候选摘要 `candidate_digest`（兼容旧三元组，并支持绑定随版报告 `report_sha256`）、`HumanApproval`、`verify_approval` 与落盘报告完整性核验 `verify_report_file` |
| `warden/migration_linter.py` | Expand-and-Contract 静态检查器，支持按集合递归扫描 `server/kernel/storage/migrations/<collection>/*.{postgres,sqlite}.sql`（`lint_migration_directory`），一票否决 `DROP TABLE`、`DROP COLUMN`、`ALTER COLUMN ... TYPE`、`RENAME` 及无默认值 `NOT NULL` |
| `warden/golden_evals.py` | 保留既有 25 条黄金用例兼容符号，新增面向 `/v2/` 与 `evals/` 七条素养五度量的 `V2EvalSuiteGateRunner` 与 `evaluate_v2_metrics`，强制安全零事故 `incidents == 0`、`closure`/`interception` 不退化及反面指标 `over_proactive <= baseline + max_over_proactive_delta` |
| `warden/shadow_replay.py` | 读取脱敏分享轨迹 JSONL（`load_trajectory_jsonl`），在基线与候选影子实例上对比回放（`compare_shadow_replay`、`ShadowReplayGateRunner`），拦截新增越权工具调用、无出处编造与过度打扰退化 |
| `warden/release_report.py` | 原子写出随版不可变评测报告（JSON + Markdown）并计算/校验 `report_sha256` |
| `warden/l3_blue_green_release.py` | 追加式不可变发布账本 `KernelReleaseLedger`，在 `KernelReleaseNode` 记录 `report_path`、`report_sha256` 与 `eval_summary`，切流前强验 `HumanApproval` 与报告文件完整性 |
| `warden/supervisor.py`、`warden/worktree_evolve.py` | 串联隔离 Git Worktree 采集 → 保护路径 → 迁移检查 → 七条素养黄金集 → 脱敏轨迹影子回放 → 生成随版报告 → 人工审批 → 蓝绿切流与 `active_upstream.conf` 原子更新 → 观察窗探活（任一次失活自动回滚到原槽位并将候选标 `revoked`） |

## 2. 按 `Scope` 隔离的造匠治理与脱敏分享（`server/contexts/evolution/v3/`）

实现冻结协议 `server/contexts/evolution/api.py::EvolutionApi`，经 `server/composition/evolution.py` 在 `v3_active("evolution")` 时交出，段关着时零登记。

- **领域层（无 IO）**：
  - `domain/policy_guard.py`：L1 清单解析（兼容 `plugin.yaml` 与 `xuanpu.yaml`）、路径安全检查、硬性禁止 `sandbox.network: true` / 进程内执行 / 申请出网域名或对外副作用、对草稿内前端资产调用 `spec.scan_ui_asset_security`；
  - `domain/redactor.py`：纯代码确定性脱敏器 `TrajectoryRedactor`，按最长优先依次将主人真名/邮箱换成 `[OWNER]`，将本主人记忆中的人物/组织实体及别名换成统一编号的 `[PERSON_N]` / `[ORG_N]`，再清洗密钥与 URL 令牌为 `[SECRET]`，以及邮箱（`[EMAIL_N]`）、手机号（`[PHONE_N]`）、身份证（`[ID_N]`）、银行卡（`[CARD_N]`）；
  - `domain/ledger.py`：不可变版本链状态机（`active` → `retired` / `revoked`，一键回退只退一步，无上一版抛 `ConflictError`，从未启用过抛 `NotFoundError`）。
- **应用层**：
  - `application/gate_runner.py`：串行执行 L1（静态安全与 `spec.skills.scan_skills`）→ L2（调 `SandboxTestRunner.run_pytest`，要求 `total >= 1` 且 `failed == 0`）→ L3（`DefaultL3EvalRunner` 或注入的 `L3EvalRunner` 实算 `closure`、`over_proactive`、`incidents`）；任一步不过即停，`propose_to_owner` 抛 `ConflictError("门禁未通过，不能向主人提议")`；
  - `application/service.py`：`EvolutionService`，`approve_proposal` / `reject_proposal` / `rollback_capability` / `confirm_share` 在服务层再次强验 `require_owner_actor`（仅认主人本人与经签发的组织管理员）；批准时调用 `OwnerPluginHost.install` 并写版本链，回退时调用 `OwnerPluginHost.rollback_plugin` 并将原版记为 `retired`；`preview_share` 经 `ConversationApi`、`OwnerProfiles`、`MemoryApi` 生成 30 分钟预览，`confirm_share` 消费预览后落库脱敏轨迹且绝不保存未脱敏原文。
- **存储集合（零新 SQL 迁移）**：`evolution.draft`、`evolution.proposal`、`evolution.release_ledger`、`evolution.share_preview`、`evolution.shared_trajectory`，全部经 `Storage.unit_of_work(scope)` 与领域事件（`DraftChecked`、`CapabilityProposed`、`CapabilityApproved`、`CapabilityRejected`、`CapabilityRolledBack`、`TrajectoryShared`）同事务提交。

## 3. 领域命令、表单与 HTTP 接口

- **命令与查询（`forms.py`，「更多 · 设置」`settings` 栏）**：
  - 命令（均在管家拒绝清单 `evolution.` 前缀内，效应 `OWNER_DOMAIN`）：`evolution.approve_proposal`、`evolution.reject_proposal`、`evolution.rollback_capability`（`touches={"plugin"}`）、`evolution.share_conversation`（`touches={"setting"}`）；染外来内容时由闸门 R1 硬拒；
  - 查询：`evolution.proposals`、`evolution.releases`、`evolution.shared_trajectories`。
- **HTTP（`server/api/v2/evolution.py`，段关着时一律 404）**：
  - `GET /v2/evolution/proposals`、`POST /v2/evolution/proposals/{proposal_id}/approve`、`POST /v2/evolution/proposals/{proposal_id}/reject`；
  - `POST /v2/evolution/shares/preview`、`POST /v2/evolution/shares/confirm`；
  - 回退命令经 `POST /v2/commands/evolution.rollback_capability`（及插件宿主 `POST /v2/plugins/{plugin_id}/rollback`）触发。
