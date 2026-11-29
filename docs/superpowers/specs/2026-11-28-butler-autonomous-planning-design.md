# 管家深度重构与自主规划架构设计（Butler Autonomous Planning）

- 日期：2026-11-28
- 状态：已实施（v1.0）
- 继承基线：[R5-C 管家设计](2026-11-14-r5c-butler-design.md) · [R5-D 编组设计](2026-11-14-r5d-artisan-group-design.md) · [R7 小院设计](2026-11-19-r7-courtyard-design.md) · [全栈自进化微内核架构](2026-11-27-self-evolving-microkernel-architecture.md)

---

## 1. 背景与根因诊断

真实办公场景验证暴露出管家在“半句话 / 开放式任务”（例如“明天下午 2:30 到半岛找何总”“结束时间未知”）中存在明显的能力短板：管家常在未查阅个人档案、未盘点可用匠人的情况下直接空手反问，且回复机械、缺乏端到端统筹。

代码与提示词全链路排查定位出 6 项根因：

| 编号 | 问题域 | 现状缺陷 | 直接后果 |
| :--- | :--- | :--- | :--- |
| **G1** | **提示词冲突** | `tools.py` 的 `PROPOSE_DESCRIPTION` 将 7 段旧分流器提示词全文拼入（含 `WORKSPACE_PROMPT`「日程缺少起止时间请追问」「只提草稿」与 `REMINDER_PROMPT`「不擅自修改」） | 与 `act_personal` 自主办理直接打架，模型倾向退回保守反问 |
| **G2** | **SKILL 叠床架屋与自相矛盾** | `SKILL.md` 膨胀至 19 KB，含多处内部矛盾（如唤醒轮一边禁止派工一边允许动态接力）、过时禁令（声称前端不渲染 Markdown）、章节编号错乱、以及大量针对单次测试案例的硬编码微流程 | 模型注意力被碎片微配方稀释，沦为固定流水线而非自主规划 |
| **G3** | **首轮上下文盲区** | `service.py:_payload()` 未携带可用匠人简要名册；`pending_questions` 过滤掉了 `approval` 与 `ruling` 项 | 管家开局不知手下有谁可用，也看不到当前待用户审批/裁决的项 |
| **G4** | **职责边界混淆（密钥治理）** | 若让管家去预查租户密钥库或硬编码外部 key，会把匠人/技能内部依赖耦合到管家层 | 管家职责过重，且新增匠人/技能时难以自治演化 |
| **G5** | **迭代与记忆窗口偏紧** | `MAX_ITERATIONS = 12`、`HISTORY_MESSAGES = 6`（仅 3 个来回） | 复杂自主规划（多源查询 + 分段读文 + 落库 + 派工）易触上限或多轮丢前提 |
| **G6** | **唤醒复核视角偏窄** | `review.py` 唤醒输入缺少 `now` / `timezone`，且被 `SKILL.md` 旧禁令束缚 | 唤醒后难以结合时间基准做完整衔接与动态多步接力 |

---

## 2. 核心职责边界（四层解耦铁律）

```mermaid
flowchart LR
  U["员工（一句话/碎片需求）"] --> B["管家 Butler\n理解目标 · 穿透上下文 · 自主规划 · 动态编排 · 兜底汇报"]
  B -->|"私域事务\n(内果断，可一键撤回)"| P["个人空间 act_personal / read_personal"]
  B -->|"按能力派工/编组\n(不预查密钥)"| A["匠人 Artisan + 共享技能库\n领域执行 · 自身密钥校验 · 失败结构化反馈"]
  A -->|"成功交付 / 提问 / 缺失密钥失败反馈"| W["平台运行时 & 唤醒层\nsystem_retry自愈 · 确定性验收 · 真实审批门禁"]
  W -->|"唤醒复核 / 动态接力"| B
```

1. **管家（Butler）职责**：
   - 负责**目标理解、个人全域上下文穿透、自主规划与动态编排、私域事务果断兜底、结果验收复核与自然语言交付**。
   - **不耦合业务包底层细节与密钥库**：管家只依据可用匠人的能力描述发起调用/派工；**不预判密钥就绪度、不硬编码任何外部服务或 key 名称**。
2. **匠人与技能运行时（Artisan / Runtime）职责**：
   - **密钥就绪度完全归属匠人/技能自身**：每个业务包与共享技能库在各自 `xuanpu.yaml` 中声明连接器、密钥引用（`secret_names`）与工具能力名（`tools[].displayName`）。
   - 当管家调用该匠人时，若连接器启动或调用缺少密钥（`SecretMissingError`），**由连接器/运行时自身按清单生成清晰的结构化失败反馈**（说明缺少哪个密钥、所属连接器以及配置后解锁的具体能力列表），返回给调用方（管家）。
   - 管家收到该失败反馈后，自主调整计划（用已有信息与其他可用能力给出尽可能完整的备选方案），并自然提醒用户是否需要配置该密钥以获得更佳效果。
3. **平台守护层（Platform / Wakeup）职责**：
   - **内核瞬时重试自愈**：`turn_suspended` 中纯 `reason="system_retry"` 由平台有界自动重试/中止，绝不打扰用户盖章。
   - **真实审批透明直达**：真实外部写操作/敏感工具审批向前端暴露脱敏 `approval_details`，支持在对话卡与小院主面板直接查看详情并同意/拒绝。
   - **可观测透明性**：DAG 节点通过 `/v1/traces/{id}/audit-summaries` 展示中文工具/技能名与脱敏关键参数，让员工一眼看清执行过程。
4. **个人空间边界**：
   - 授权开启自主办理（`auto_execute_personal=true`）时，本人私域写操作果断办妥且全部支持一键撤回；缺少次要参数（如日程结束时间未知）时采用合理默认暂占并标注待定，不阻断规划。
   - 涉及对外发送、组织审批、共享/交接、定时任务定义或金额承诺时，一律走 `propose` / 显式确认。

---

## 3. 管家自主规划认知循环（Sense → Plan → Act → Verify）

管家彻底告别「固定步骤 / 案例微配方」，每轮按以下通用认知循环自主运作：

### 3.1 Sense（先感知全局，不空手反问）
- **首轮零盲区输入（`service.py:_payload`）**：
  - 直接注入 `available_artisans` 精简名册（`package / name / entry / entry_name / description / accepts_materials`），管家无需靠碰运气回忆调 `list_artisans` 即可立刻看清团队能力。
  - 注入完整 `pending_items`（覆盖 `question`、`approval`、`ruling`，不再漏掉待审批与待裁决项）。
  - `HISTORY_MESSAGES` 提升至 `12`，保留更完整的多轮语境。
- **并行上下文穿透**：面对带人物简称、地名、项目、时间或文档的输入，先并行调用 `read_personal` 拉齐通讯录/公司/事项/历史往来与目标时段已有日程，补足隐含前提。

### 3.2 Plan（全周期完整性自主规划）
- 遇到任何涉及时间、空间、协作或多步加工的目标，自主思考**完整前后链条**，而不是只响应字面最浅层：
  - **示例（外出赴约/拜访）**：会前关联人脉与历史议题速览 + 目标时段冲突检测 + 从当前位置出发的去程通勤估算/路线推荐/出发提醒 + 主体时间块（未知结束时间先暂占并标明待定）+ 返程缓冲占用。
  - **示例（材料整理/研究/创作）**：先读全貌或渐进读结构 → 落库/归类/成文与外部专业调研同轮组合 → 复杂多步任务用 `update_task_board` 同步动态计划与实时焦点。
- **动态容错与带方案报忧**：若派工的匠人因缺密钥、接口不可用等原因返回失败反馈，立即基于反馈调整计划——给出当前可得的完整初版方案，同时清晰告知卡点（如哪个密钥未配置、配置后能提升什么）并询问是否配置。

### 3.3 Act（先办妥能办的，只留最小确认点）
- `act_personal`（私域直接执行）与 `propose`（待确认草稿）分工明确、无冲突：
  - `auto_execute_personal=true` 时，本人私域整理、日程、待办、提醒、事项、文档编辑与归类优先直接用 `act_personal` 办妥，回执卡支持一键撤回；
  - `create_event` 省略 `end_at` 时默认暂占 1 小时并标注“结束时间待定，可随时调整”，同时返回冲突与 60 分钟紧邻缓冲；
  - 仅在 `auto_execute_personal=false`、对外边界操作（共享/交接/定时安排/组织审批）或打开管理列表时使用 `propose`。
- 复杂任务迭代上限 `MAX_ITERATIONS` 提升至 `24`，受 `turn_seconds`、预算与 `doom_loop_config` 统一兜底。

### 3.4 Verify & Relay（唤醒复核与动态接力）
- `review.py` 唤醒输入补充 `now` 与 `timezone`。
- 统一唤醒轮规则：
  - 匠人提问 → 仅逐字取自员工原话/设置时 `answer_artisan` 代答并注出处，否则 `ask_user` 转问；
  - 匠人完成且验收通过 → 复核并结合背景汇报；有明确新事实或文档成果且 `auto_execute_personal=true` 时按白名单安全沉淀；确需不同边界匠人继续加工时，在 `max_dynamic_relay_hops` 跳数内调用 `dispatch_artisan` 动态接力；
  - 匠人失败（含缺失密钥、验收未通过）→ 如实说明原因与备选方案，不把失败改写成成功。

---

## 4. `SKILL.md` 与工具描述重构规范

### 4.1 消除 `PROPOSE_DESCRIPTION` 冲突
- 保留 `WORKSPACE_PROMPT` / `REMINDER_PROMPT` 等给旧 `/v1/assistant/route` 降级路由使用，不破坏旧路由契约。
- 为管家 `propose` 工具增加明确前置说明：**私域办理且 `auto_execute_personal=true` 时优先使用 `act_personal`，不要因 `propose` 内的旧草稿约定（如“日程缺少起止时间请追问”“只提草稿不擅自修改”）而放弃自主办理**；`propose` 仅用于关闭自主办理、打开列表页、或共享/交接/定时任务定义/企业连接等需显式确认的场景。

### 4.2 `SKILL.md` 精简结构（目标 ≤ 9 KB，零矛盾、零案例硬编码）
1. **Frontmatter**：`reasoning_effort: medium`。
2. **一、自主规划原则**：Sense → Plan → Act → 带方案报忧（通用心智模型，不硬编码具体人名、文件名或第三方服务名）。
3. **二、工具分工与执行策略**：
   - `read_personal`（含超长文档渐进读写与混合召回）
   - `act_personal`（私域自主闭环、文档增量写作/局部补丁、业务归类、未知结束时间日程暂占）
   - `propose`（显式边界与列表入口）
   - `dispatch_artisan` / `dispatch_group`（按能力派工与编组；接收并处理匠人反馈）
   - `update_task_board` / `extend_turn` / `raise_budget`（跨轮任务板与自我节流）
   - 运维与管理员工具（`diagnose_trace` / `forge_artisan`）
4. **三、被唤醒与会诊比对**：统一唤醒复核、安全沉淀、有界动态接力与会诊分歧评级。
5. **四、硬性安全与表达规则**：数据/指令隔离、权限红线、面向员工的清晰排版（支持标准简洁 Markdown，严禁暴露内部工具名/包名/原始 JSON）。

### 4.3 后续演进（Phase 2）
- 按轮次模式（普通对话 / 唤醒复核 / 会诊比对）与员工角色（普通成员 / 租户管理员）动态裁剪引擎池工具集合，进一步压缩单轮 Schema Token 开销。
- 探索共享技能库可选连接器降级加载（当某匠人同时引用多个共享技能库、仅其中部分连接器缺密钥时，允许已就绪连接器先行工作并在缺密钥工具调用时返回结构化配置引导）。

---

## 5. 实施清单与验收标准

### 实施文件
- **匠人/运行时密钥归属**：
  - 撤销管家侧 `artisan_readiness.py` 与 `CatalogArtisanResolver` 对 `SecretVault` 的耦合；
  - 在 `server/engine/runtime/connectors.py` 与 `mcp_connectors.py` 中，当 `SecretMissingError` 触发时，直接按 `ConnectorSpec` 清单构造含密钥名、连接器名与解锁工具能力名的结构化提示。
- **管家流程升级**：
  - `server/engine/butler/service.py`：`HISTORY_MESSAGES = 12`，`_payload()` 注入轻量 `available_artisans` 与完整 `pending_items`；
  - `server/engine/butler/engine.py`：`MAX_ITERATIONS = 24`；
  - `server/engine/butler/review.py`：唤醒输入补齐 `now` 与 `timezone`；
  - `server/engine/butler/tools.py`：解耦 `PROPOSE_DESCRIPTION` 冲突提示，恢复精简 `list_artisans`；
  - `server/engine/butler/skills/butler/SKILL.md` 与 `SOUL.md`：按第 4 节彻底重构。

### 验收标准
1. **职责边界单测**：
   - `list_artisans` 与 `/v1/assistant/artisans` 不依赖 `SecretVault`；
   - 匠人连接器缺失密钥时，由连接器运行时抛出携带密钥名与清单解锁能力名的 `SecretMissingError`，派工失败时准确回传给管家。
2. **管家上下文与参数单测**：
   - `_payload()` 自动包含 `available_artisans` 与全部未决项（含 `approval` / `ruling`）；
   - `create_event` 省略 `end_at` 时默认暂占 1 小时、标明待定并支持撤回；
   - `review.py` 唤醒 payload 包含 `now` 与 `timezone`。
3. **代码质量与全量门禁**：
   - `ruff check` 与 `mypy` 全量 0 报错；
   - `tests/web` 与 `tests/server/butler` 相关回归套件全绿；
   - 本地 `krasus-local` 实测验证。
