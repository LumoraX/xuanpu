# 强实体分类、动态项目文档、生命周期与信息重新整理设计

日期：2026-12-07

## 1. 背景与目标

实际使用中出现两类结构性问题：

1. **实体分类失真**：`FactDraft` 缺少 `subject_kind`，`Filing.subject_of()` 与 `MemoryCommands._subject()` 在查不到已有实体时无条件硬编码兜底为 `SubjectRef("person", name)`，导致公司名、项目名乃至「壁仞项目第一阶段《03-需求规格…》」这类项目文档都被建成 `kind="person"` 的人物实体。
2. **缺少实体/项目生命周期与重整理能力**：记忆实体缺少「失效（停用，保留账本可恢复）」与「改分类」；项目（`agenda.matter`）缺少真删（`agenda.delete_matter`）；前端「空间」页缺少项目归档/恢复/删除、实体改分类/失效/删除，也无法通过提示词驱动管家把已污染的存量数据重新整理归位。

核心原则：
- **彻底取消 `person` 作为默认兜底**，要求管家/调用方明确实体种类（`self | person | organization | matter | document`）。
- **靠模型理解而非脆弱格式规则**决定项目归属、动态文档创建与属性拆解；同时支持用自定义提示词驱动「信息重新整理」（先预览、主人确认再落库，全程可撤回）。

## 2. 领域模型与命令扩展

### 2.1 `memory`：文档实体、失效/恢复与改分类

- `EntityKind` 扩展为 `Literal["self", "person", "organization", "matter", "document"]`（`api.py` 的 `SubjectRef.kind` 同步扩展）。
- `EntityRecord` 新增（向后兼容旧文档，读库缺省取默认值）：
  - `state: Literal["active", "inactive"] = "active"`
  - `file_ref: str | None = None`（仅 `document` 可带；`matter_ref` 允许 `matter` 与 `document` 带）
- `Entity` 对外值类型（`memory/api.py`）新增带默认值的可选字段：`state: str = "active"`、`matter_ref: str | None = None`、`file_ref: str | None = None`。
- `Entities.list` / `by_name` / `search` 默认过滤 `state == "active"`；新增 `include_inactive: bool = False`（`memory.entities` 查询同步支持），失效实体不出现在默认列表、搜索、关系版图与规划记忆中，可随时恢复。
- `MemoryCommands._subject()` **取消 `person` 兜底**：未匹配到已有实体且未传 `subject_kind` 时抛 `InvalidRequestError`。
- 新增三条可撤回命令（均为 `OWNER_DOMAIN`，内置 `require_owner_words` 保护）：
  - `memory.deactivate_entity`：将实体置为 `inactive`（撤回 → `memory.reactivate_entity`）
  - `memory.reactivate_entity`：恢复为 `active`（撤回 → `memory.deactivate_entity`）
  - `memory.reclassify_entity`：修改实体 `kind`、`name`（可选）、`matter_ref`（可选）、`file_ref`（可选），撤回恢复旧值
- 既有 `memory.forget_entity`（真删）继续留在 `BUTLER_DENIED_COMMANDS`，供主人在前端「空间 → 人物」与「更多 → 人与关系」手动删除。

### 2.2 `agenda`：项目删除（可撤回，仅主人手动）

- `matter_commands.py` 新增 `agenda.delete_matter`（`change="delete"`，删除本地事项文档并发 `agenda.MatterChanged(change="deleted")`，登记 30 天撤回快照走 `agenda.restore_item`）。
- 将 `agenda.delete_matter` 加入 `BUTLER_DENIED_COMMANDS`（严守「删除只由主人亲手做」红线；`agenda.archive_matter` 与 `agenda.update_matter` 仍可由管家在对话中调用）。

### 2.3 `vault`：动态创建项目 Markdown 文档

- `vault/forms.py` 新增命令 `vault.create_document`（入参：`name`、`content`、`matter_id: str | None = None`，`OWNER_DOMAIN`，`change="create"`，可撤回 → `vault.delete_file`）。
- 将 `vault.create_document` 加入 `StewardSection.butler_commands`，使管家与后续「项目匠人」都能在对应项目下动态创建并维护文档。

## 3. 管家理解与动态文档归位

- `FactDraft`（`server/contexts/steward/domain/intent.py`）：
  - 新增必填字段 `subject_kind: Literal["self", "person", "organization", "matter", "document"]`（模型在 `understand` 中必须明确分类，不再省略或默认 `person`）；
  - 新增可选字段 `matter_name: str | None = None`（文档所属项目名）与 `attributes: dict[str, str] = Field(default_factory=dict)`（如 `{"阶段": "第一阶段"}`）。
- `Filing.file_facts()`（`server/contexts/steward/application/filing.py`）：
  - 彻底删除 `SubjectRef("person", name)` 兜底；
  - `subject_kind == "self"` → `"self"`；
  - 精确命中已有活跃实体（同 kind 或同名）→ 复用其 `id`；
  - `subject_kind == "document"`：
    1. 若有 `matter_name` 或本轮 `matter_id`，定位或创建对应 `agenda.matter`；
    2. 经 `VaultApi.list(scope, matter_id=...)` 查找同名文档，不存在则调用 `VaultApi.store` 动态创建 Markdown 文档（含所属项目与属性头信息）挂到该项目下；
    3. 在 `Memory` 中创建/复用 `kind="document"` 实体并绑定 `matter_ref` 与 `file_ref`，将 `attributes` 与主事实写入该文档实体的断言。
  - 其余种类（`person` / `organization` / `matter`）严格按 `SubjectRef(fact.subject_kind, fact.subject)` 落库。

## 4. 模型驱动的「信息重新整理」引擎（界面 + 对话共用）

- 新增 `server/contexts/steward/application/reorganize.py`：
  - `plan(scope, instruction="") -> ReorganizePlan`：
    - 收集当前活跃记忆实体（含断言摘要）、活跃项目与资料库文件；
    - 调 `ModelGateway.complete`（`UsagePurpose.OWNER_TASK`，带主人自定义提示词 `instruction`），请模型理解现有实体的真实归属与错分情况，输出结构化操作列表：
      - `promote_to_document`：`{entity_id, document_name, matter_title, attributes, reason}`（建/复用项目 → 动态建/复用 Vault 文档 → 将原实体改分类为 `document` 并绑定 `matter_ref`/`file_ref` → 补记属性断言）
      - `reclassify`：`{entity_id, new_kind, new_name?, matter_title?, reason}`
      - `deactivate`：`{entity_id, reason}`
      - `merge`：`{keep_id, merge_id, reason}`
    - 不依赖格式正则；若未配模型密钥明确报 `ModelNotConfigured`，不做 silent fallback。
  - `apply(scope, actions) -> ReorganizeOutcome`：
    - 全部经 `CommandBus.dispatch` 执行可撤回命令（绝不执行不可逆真删），返回逐项成功/失败回执与撤回句柄数。
- 入口：
  - HTTP 接口（`server/api/v2/memory.py`）：`POST /v2/memory/reorganize/plan` 与 `POST /v2/memory/reorganize/apply`；
  - 管家工具（`turn_tools.py`）：`reorganize_memory(instruction, apply=False)`，支持对话里先生成整理方案或按主人指令直接整理。

## 5. 前端「空间」页面（`web/static/v1/space.js`）

- **项目 Tab**：增加状态筛选（活跃 / 已完成 / 已归档 / 全部，默认活跃）；详情页顶部补齐「归档 / 恢复活跃」与「删除（二次确认）」按钮。
- **人物与实体 Tab**：
  - 筛选器支持：全部 / 人物 / 公司 / 项目 / 文档，及「显示已失效」开关；正确显示 4 种实体类型标签（不再把非组织统统显示为 `Person`）；
  - 详情页顶部提供「改分类」选择框、「失效 / 恢复」按钮、「删除（二次确认）」按钮；
  - 顶部提供「重新整理」入口：弹窗支持输入自定义提示词 → 点击「生成整理方案」预览每条动作并逐项勾选 → 点击「确认执行」落库并刷新文件/项目/人物。
- **文件 Tab**：展示文件关联的项目与对应 `document` 实体的记忆属性（如 `阶段：第一阶段`）。
