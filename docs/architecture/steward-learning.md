# 管家纠偏学习与自己长本事（E2，`v3.learning`）

> 活文档，描述当前代码如何工作。设计依据：[E2 设计稿](../superpowers/specs/2026-12-06-v3-e2-learning.md)、[W4-0 契约稿](../superpowers/specs/2026-12-06-w4-0-contracts.md)第 8–10、12 节、[ADR 0036](../decisions/0036-butler-cognitive-loop.md)、[ADR 0038](../decisions/0038-self-evolution.md)。开关挂在 `v3.learning`（需要 `v1.enabled`、`v2.enabled`、`v3.enabled` 与 `v3.learning.enabled` 同为真才生效），关闭时零登记、零影响。

## 1. 模块布局

所有实现位于 `server/contexts/steward/learning/`（不修改 `server/contexts/steward/application/` 热点文件与冻结的 `events.py`），通过 `server/composition/learning.py` 接入组合根：

| 层级 | 文件 | 职责 |
| --- | --- | --- |
| 领域纯规则（零 IO） | `domain/correction_rules.py` | 四类纠偏信号识别、单次修正与泛化规则区分、同身份脏数据残留判定（与 `evals/harness/metrics.py::_identity` 一致）、`pref.*` 谓词规范化 |
| 领域纯规则（零 IO） | `domain/patterns.py` | 委托结构指纹计算、绝不染外样本守卫（拒 `external_derived` 与外部/机密标签）、滑动窗口裁剪、每周上限与 90 天拒绝静默期判定 |
| 领域纯规则（零 IO） | `domain/counters.py` | 六个纯整数计数桶更新与落库零内容守卫（`validate_counts_body`，只允许非负严格 `int` 与 ISO 时间戳） |
| 存储适配 | `adapters/documents.py` | 按主人隔离读写 `steward.correction_log`、`steward.anonymous_counts`、`steward.repeat_pattern` 三个通用文档集合（零新 SQL 迁移，随 `DocumentExportable` 自动导出并在注销时删除） |
| 应用编排 | `application/correction.py` | `CorrectionOrchestrator`：`learning_apply_correction` 受控编排原地修改/清理旧记录、同身份零脏数据核验、按需沉淀 `owner_said` 偏好并返回单张汇总 `UndoCard` |
| 应用编排 | `application/counter_listener.py` | `CounterListener`：订阅本主人事件流累加六个纯整数桶，进程内按 `event_id` 幂等去重，绝不落任何文本或实体 id |
| 应用编排 | `application/proposer.py` | `SkillProposer`：重复模式检测、候选 `plugin/1` 草稿生成、经 `EvolutionApi.build_and_check_draft` 过三道门禁、过门禁且在预算与注意力上限内才调 `propose_to_owner` 并发出 1 张 `SkillProposalCard`，响应 `evolution.CapabilityRejected` 写入 90 天静默期 |
| 管家扩展 | `application/extension.py` | `LearningStewardExtension(name="learning")`：经 `composer.extend(StewardExtension, ...)` 接入，过 `StewardExtensionContract` 全部用例 |
| 命令与查询 | `forms.py` | `learning.forget_correction`（`people` 栏，`OWNER_DOMAIN`，30 天可撤回）、反向命令 `learning.restore_correction`、查询 `learning.insights` |
| HTTP 路由 | `server/api/v2/learning.py` | `GET /v2/learning/insights`；段关闭时交回空 `APIRouter()` 由 `/v2` 兜底 404 |

## 2. 口头纠偏与零脏数据机制

1. **四类高频纠偏**：称呼/改人（`referent`）、日程改期（`schedule`）、待办修改或合并重复（`todo`）、习惯偏好（`preference`）。
2. **受控工具编排**：`LearningStewardExtension.on_intent` 识别口头纠偏信号并提示规划器调用 `learning_apply_correction`（染了外来内容或定时无人对话轮不提供该工具）。`CorrectionOrchestrator` 原地调用 `agenda.update_event` / `agenda.update_todo` / `agenda.complete_todo` / `memory.correct` 或 `GovernanceApi.undo`，随后立刻查询并核验同身份记录无两条活跃并存；发现重复旧记录自动清理。
3. **单次修正 vs 泛化规则**：`should_persist_preference` 强制拦截无泛化词的单次改期/合并（如「今天这个会改到三点」），不写假偏好；仅当原话含泛化词（「以后」「每次」「默认」「总是」「always」「from now on」等）、习惯偏好或称呼消歧绑定时才经 `memory.set_preference` 写入 `provenance="owner_said"` 偏好，下一轮立即进入 `LearningStewardExtension.context()`（最多 12 行，只许可信、非 `secret` 标签）并附单张汇总 `UndoCard`。

## 3. 不含内容的本机匿名改进计数

`CounterListener` 订阅六类本主人事件更新 `steward.anonymous_counts` 单例文档 `current`：

- `steward.CorrectionLearned` → `corrections_made`
- `governance.UndoPerformed`（仅 `ok=True`）→ `undo_triggered`
- `steward.ConcernDismissed` → `dismissed_reminders`
- `steward.PatternSpotted` → `repeated_instructions`
- `evolution.CapabilityApproved` → `proposals_accepted`
- `evolution.CapabilityRolledBack` → `proposals_rolled_back`

写入前强制经 `validate_counts_body` 校验，确保文档只含上述 6 个非负严格整数与 `updated_at` ISO 时间戳，零文本、零实体 id、零后台外传。

## 4. 重复委托检测与提议新本事

1. **绝不染外**：`is_eligible_sample` 拒绝 `origin == "external_derived"`、任一标签 `trust == "external"` 或 `sensitivity == "secret"` 的样本，外部邮件连发多次 0 记录、0 提议。
2. **滑动窗口与克制**：在 `v3.learning.pattern_window_days`（默认 14 天）内同一结构指纹达到 `repeat_threshold`（默认 3 次）、本周提议数小于 `max_proposals_per_week`（默认 2 次）、不在 90 天拒绝静默期（`muted_until`）、模型预算 `UsagePurpose.VERIFICATION` 放行、不在静默时段且今日主动通知名额仍有余量时才进入起草。
3. **先过裁判再开口**：调用 `EvolutionApi.build_and_check_draft`；`all_passed == False` 时递增失败计数并静默丢弃（0 卡片、0 通知）；`all_passed == True` 才调 `propose_to_owner`、经 `Notifier.notify(..., proactive=True)` 占今日主动额度，送达后往对话写入单张 `SkillProposalCard(state="pending_owner")`。

## 5. 验证与评测

- 单元测试、契约测试与集成测试见 `tests/server/learning/`（覆盖 `StewardExtensionContract`、四类纠偏零脏数据、提议闭环与克制、90 天拒绝静默、匿名计数全表零内容与 `/v2/learning/insights`）。
- 评测场景见 `evals/scenarios/*/*-v3-e2-*.yaml`（5 条中文 + 3 条英文对照，标记 `since: v3`）。
