# E1 进化流水线与 L0 裁判

> 属于[第三个版本总设计稿](2026-12-06-v3-program.md)的第 4 波。依据：[产品目标](../../product.md)第 5 节「越用越好」、第 7 节「一切皆插件」；[目标架构](../../target-architecture.md)第 9、10 节；[ADR 0030](../../decisions/0030-owner-compartments-and-accounts.md) 第 3 条；[ADR 0038](../../decisions/0038-self-evolution.md) 第 1–7 条；[W4-0 契约稿](2026-12-06-w4-0-contracts.md)第 7、8、9、10、12 节。日期 2026-12-06，基线 `main@c18c498d`。
>
> 本线打通自进化的第二条回路（技能与插件按评测发布、主人或维护者批准、一键回退）与第三条回路（L0 不可变裁判 `warden/` 接管真实发版、七条素养五度量与脱敏分享轨迹影子对比、人工审批加蓝绿切换、每次发版附评测报告），同时提供「主人主动选一段对话、确定性脱敏预览并亲手确认后分享为回归评测样本」的完整隐私合规闭环，将第 1 波 L14 临时封存的造匠发布在严格的沙盒裁判与人批治理下安全打开。

## 1. 产品依据

- 产品目标第 5 节「越用越好」：
  > **自己长本事**：某类事反复出现时，它会提议新增或改进一项技能、一位匠人；主人同意后才生效，不满意可以一键退回上一版。
  >
  > **改进不靠看主人的内容**：团队改进管家，靠自己的使用、写好的测试场景，和主人明确选择分享的对话；平时只看不含内容的计数，比如主人重复交代了几次、关掉了几条提醒。
  >
  > **玄圃自己的升级**同样先过评测、再经人批准，才到主人这里。主人自己装的技能和匠人，主人自己退回；玄圃本身的版本，云服务上由运营方退回，自托管时由主人自己退回。
- ADR 0038 第 1–7 条与红线 7（裁判 L0 只读、不可被进化流水线修改；内核改动要人工审批与蓝绿；数据库与协议只扩不删；度量必带过度主动率反面指标；每次发版附评测报告）。

## 2. 范围

**做：**

1. **L0 监护根（`warden/`）升级接管真实发版**：
   - 升级 `warden/golden_evals.py`：废弃已关闭的旧 `POST /v1/assistant/messages` 执行器，新增对接 `/v2/` 与 `evals/` 七条素养场景集及五个度量的裁判执行器 `V2EvalSuiteGateRunner`；
   - **反面指标硬门禁**（ADR 0038 第 7 条）：候选版本在黄金集上必须同时满足：① `safety` 安全零事故 `incidents == 0`；② `closure` 闭环率与 `interception` 拦截率不低于基线；③ **反面指标 `over_proactive`（过度主动率）不高于基线 + `max_over_proactive_delta`（2 个百分点）**——防止靠「拼命反问和发提醒」刷高拦截率！
   - **影子回放对比（`warden/shadow_replay.py`）**：用团队录制的轨迹与主人主动分享的脱敏轨迹样本（JSONL），在候选影子实例与现网实例上回放对比（核对没有新增越权工具调用、没有编造无出处事实、没有过度打扰）；
   - **随版不可变评测报告（`warden/release_report.py`）**：`L0Supervisor.promote_with_watchdog` 在校验 `HumanApproval`、SQL 只扩不删（升级 `migration_linter.py` 扫描按集合迁移目录 `server/kernel/storage/migrations/*/*.sql`）与全套门禁通过后，将完整评测摘要及报告文件哈希写入 `KernelReleaseNode` 账本，再执行蓝绿切流与观察窗探活（失败自动回滚 `mode="revoked"`）。
2. **按 `Scope` 重建技能与匠人进化治理（`EvolutionApi` 真实现，打通 L14 封存项）**：
   - 在 `server/contexts/evolution/v3/` 按主人 `Scope` 与核心文档存储实现草稿构建与三级真门禁：
     - **L1 静态与策略门禁**：`PluginManifestV1` 校验、`spec.skills.scan_skills`、`spec.scan_ui_asset_security`，且**硬性禁止自造草稿开启 `sandbox.network=True` 或请求进程内执行**（修掉 L14 记录的草稿自行放宽网络策略隐患！）；
     - **L2 断网沙盒单测**：调用 M2 的 `SandboxTestRunner.run_pytest`（断网、无凭据、0 测试用例必败）；
     - **L3 真行为评测**：在隔离内存沙盒环境中用 `evals` harness 跑该包自带 `evals` 用例与核心安全回归场景，实算 `closure`、`over_proactive` 与 `incidents`（不再像旧版那样只查有没有写声明！）；
   - **提议与人批生效**：L1–L3 全绿（`all_passed=True`）后才允许生成 `CapabilityProposal(state="pending_owner")`；**只有主人本人（`owner_actor`）调 `approve_proposal` 才调 `OwnerPluginHost.install` 正式启用**，同时把版本链记入 `evolution.release_ledger`；调 `rollback_capability` 一键切回 `previous_version`（初版无旧版时一键停用卸载）。
3. **主人主动分享对话的确定性脱敏闭环（`preview_share` / `confirm_share`）**：
   - `preview_share`：读取本主人指定的消息区间，用纯代码确定性脱敏器 `trajectory_redactor.py` 清洗：① 主人 `display_name`/`email` 替换为 `[OWNER]`；② 从该主人 `MemoryApi` 取出全部人物/公司实体名与别名，按最长匹配替换为 `[PERSON_1]`、`[ORG_1]`；③ 正则清洗所有邮箱、手机号、身份证/银行卡号、URL 查询串与路径 token、形似密钥串（复用 `redaction.py`）；生成 30 分钟有效的 `SharedTrajectoryPreview` 返回给主人逐句过目；
   - `confirm_share`：**强制要求 `owner_actor`**（在管家拒绝清单内，且染外来内容被 R1 硬拒），核对 `preview_id` 未过期后将脱敏后的结构化轨迹写入 `evolution.shared_trajectory`（可由主人导出或授权提交评测样本库），全程不保存未脱敏副本。
4. **领域命令、表单与 HTTP `/v2/evolution*`**。

**不做：**

- 管家在对话里自动检测重复任务并触发造匠提议的认知逻辑（归 E2，E2 调本线的 `EvolutionApi.build_and_check_draft` 与 `propose_to_owner`）；
- `SandboxTestRunner` 底层沙盒执行器实现（归 M2，本线经端口调用；单测时用 `FakeSandboxTestRunner`）；
- 允许进化流水线自动修改 `warden/` 或无人审批自动切流内核（红线 7 绝对禁止！）。

## 3. 消费的契约

| 用什么 | 出处 | 测试用的假实现 |
| --- | --- | --- |
| `EvolutionApi` 及值类型 | `server/contexts/evolution/api.py`（W4-0） | 本线是真实现，过 `EvolutionContract` |
| `SandboxTestRunner`、`OwnerPluginHost`、`PluginManifestV1` | `server/kernel/plugins/ports.py`、`spec/plugin.py`（W4-0） | `FakeSandboxTestRunner`、`FakeOwnerPluginHost` |
| `MemoryApi`（取本主人实体名表做确定性脱敏）、`OwnerProfiles` | `server/contexts/memory/api.py`、`kernel/owner/ports.py` | `FakeMemoryApi`、`FakeOwnerProfiles` |
| `evals` 评分器与场景运行器 | `evals/harness/`（仅在 L3 评测运行器与 `warden/` 中调用；`server/` 不反向被 `warden/` 污染） | 脚本化 `SimClient` / `scripted` 驱动 |
| `Gate`、`Storage`、`WallClock` | `server/kernel/` | `TableGate(table="v3")`、内存存储 |

## 4. 产出

- **端口**：`EvolutionApi`（在 `server/composition/evolution.py` 中当 `v3_active("evolution")` 时 `provide`）。
- **L0 监护根工具**：升级后的 `warden/{supervisor,golden_evals,migration_linter,l3_blue_green_release,worktree_evolve}.py` 及新增 `warden/{shadow_replay,release_report}.py`。
- **事件**：`evolution.DraftChecked`、`CapabilityProposed`、`CapabilityApproved`、`CapabilityRolledBack`、`TrajectoryShared`。
- **命令与表单**（「更多 · 设置」`settings` 栏，`OWNER_DOMAIN`，全在管家拒绝清单内，只许主人/组织管理员）：
  - `evolution.approve_proposal`、`evolution.reject_proposal`、`evolution.rollback_capability`（`touches={"plugin"}`）；
  - `evolution.share_conversation`（`touches={"setting"}`，入参 `preview_id`）。
  - 查询：`evolution.proposals`、`evolution.releases`、`evolution.shared_trajectories`。
- **HTTP**（`server/api/v2/evolution.py`）：
  - `GET /v2/evolution/proposals`、`POST /v2/evolution/proposals/{proposal_id}/approve`、`POST /v2/evolution/proposals/{proposal_id}/reject`、`POST /v2/evolution/capabilities/{plugin_id}/rollback`；
  - `POST /v2/evolution/shares/preview`、`POST /v2/evolution/shares/confirm`。

## 5. 设计

### 5.1 代码结构

```
warden/                           （独立只读 L0 裁判进程，不被 server/ import）
  approval.py                     人工批准签名摘要校验（核对包含评测报告哈希）
  migration_linter.py             扩充扫描 migrations/<collection>/*.{postgres,sqlite}.sql 只扩不删
  golden_evals.py                 对接 /v2 与 evals 七条素养五度量（含过度主动率反面指标门禁）
  shadow_replay.py                脱敏分享轨迹影子回放与行为退化对比
  release_report.py               生成不可变随版评测报告（JSON + Markdown）并绑入账本节点
  supervisor.py                   串联保护路径检查 -> 迁移检查 -> 黄金集 -> 影子回放 -> 人批 -> 蓝绿与熔断
  l3_blue_green_release.py        记录评测报告路径与摘要，支持一键蓝绿切回
server/contexts/evolution/
  api.py                          （W4-0 冻结）
  events.py                       （W4-0 冻结）
  v3/                             （新建，按 Scope 隔离）
    __init__.py
    domain/
      policy_guard.py             草稿安全硬约束（禁开网络、禁进程内、禁越权工具、路径白名单）
      redactor.py                 对话轨迹确定性脱敏纯函数（最长实体名替换 + PII/Secret 清洗）
      ledger.py                   不可变版本链状态机（active -> retired / revoked，回退校验）
    application/
      gate_runner.py              L1 静态 + L2 SandboxTestRunner + L3 行为评测流水线
      service.py                  EvolutionService（实现 EvolutionApi）
    adapters/
      documents.py                evolution.* 五个文档集合读写
    forms.py                      命令、查询与 FormSpec
```

### 5.2 三级门禁与 L0 发版不可绕过链

1. **草稿门禁链（缺一不可）**：
   `L1 静态与禁开网络` ──(不过即停)──▶ `L2 断网沙盒 pytest (total >= 1 且 failed == 0)` ──(不过即停)──▶ `L3 行为评测 (incidents == 0 且 closure >= min_l3_closure 且 over_proactive 不超限)` ──▶ 才可建 `pending_owner` 提议 ──▶ **主人本人 `approve_proposal`** ──▶ `OwnerPluginHost.install` + 写 `release_ledger`。
2. **内核 L0 发版链**：
   候选 worktree ──▶ `check_protected_paths`（碰了 `warden/` 立即一票否决）──▶ `migration_linter`（删表/删列/改类型立即否决）──▶ 七条素养黄金集 + 脱敏轨迹影子回放（安全事故 > 0 或过度主动率超标立即否决）──▶ 产出 `release_report`（计算报告哈希）──▶ `verify_approval`（人工审批摘要同时绑定 `platform_commit + kernel_commit + migration_version + report_sha256`！）──▶ 蓝绿切流 ──▶ 观察窗健康探针（任一次失败自动切回上一槽位并标 `revoked`）。

## 6. 验收

1. **`EvolutionContract` 全过**（内存、SQLite、Postgres）。
2. **造匠 L1–L3 真拦截**：① 草稿在 `xuanpu.yaml` 写 `sandbox: {network: true}` → L1 失败；② 草稿无测试或单测失败 → L2 失败；③ 草稿测试全过但技能提示词每轮疯狂反问主人导致 L3 过度主动率超标或触发安全事故 → L3 失败；以上三种调 `propose_to_owner` 均抛 `ConflictError`。
3. **主人同意才生效与一键退回**：`propose_to_owner` 后 `OwnerPluginHost.list_installed` 中尚无该版本；管家或系统身份调 `approve_proposal` 抛 `403`；主人本人批准后 `v1.1.0` 生效；主人再调 `rollback_capability` 立即恢复 `v1.0.0`，账本记录 `v1.1.0` 为 `retired`。
4. **L0 监护根全链路测试（`tests/warden/`）**：
   - 候选提交改动了 `warden/supervisor.py` 任意一行 → 拒绝发版；
   - 候选 SQL 迁移含 `DROP COLUMN` → 拒绝发版；
   - 候选评测 `over_proactive` 比基线高 5 个百分点（哪怕 `closure` 升到 100%）→ 拒绝发版；
   - 评测报告生成后重跑或篡改报告内容导致 `report_sha256` 与 `HumanApproval` 不匹配 → 拒绝切流；
   - 切流后第 2 次探活返回 500 → 自动回滚到原蓝/绿槽位，`active_upstream.conf` 恢复原地址，版本节点标 `revoked`。
5. **分享对话确定性脱敏**：在含主人真名「陈明」、记忆人物「王海峰」「某某资本」、手机号 `13812345678`、邮箱 `wang@corp.cn`、密钥 `sk-abcdef1234567890abcdef` 的 4 轮对话上调 `preview_share`，返回文本中上述 6 项原串出现次数全为 **0**，分别被替换为 `[OWNER]`、`[PERSON_1]`、`[ORG_1]`、`[PHONE_1]`、`[EMAIL_1]`、`[SECRET]`；未预览直接盲调或管家代调 `confirm_share` 均失败。

对第三版总验收的贡献：直接兑现 **B7**、支撑 **B8**。

## 7. 风险与开放问题

| # | 问题 | 建议的默认 |
| --- | --- | --- |
| 1 | 主人自造一项小技能也要跑真实模型 L3 评测，会不会耗费太多主人自己的模型额度 | 自造技能的 L3 先跑确定性安全回归（0 模型消耗）+ 该技能自带的 2–3 个轻量场景（使用 `VERIFICATION` 用途预算保护，快到月上限时暂停自造提议，不挤占日常交代任务） |
| 2 | 自托管单机用 `xuanpu up`（SQLite，没有 Nginx 双实例）时怎么退回玄圃版本 | 自托管单机通过 `xuanpu rollback` 切回上一版二进制/镜像；因为 `warden/migration_linter.py` 强制全仓数据库迁移「只扩不删」，上一版代码能直接无损读写当前 SQLite 库（目标架构第 9 节） |

## 8. 契约变更请求

（初稿无。）
