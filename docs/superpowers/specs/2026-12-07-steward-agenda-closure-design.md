# 管家事务闭环与记忆更正设计

日期：2026-12-07

## 1. 背景与问题

在实际对话中，主人陈述已有待办或承诺已完成（例如「比润项目第一阶段交付已经在 3 号完成，4 号的时候说过了」）时，管家只会把事实写入记忆库并口头回复「已更正记录」，而不会关闭或更新对应待办/承诺，导致晨报和到期提醒继续把已完成事项当作逾期项提醒。

核查代码后定位到四处结构性缺口：

1. **规划轮看不到现有事务**：`TurnRunner._context()` 只注入近期对话、记忆断言与扩展块，`TurnTools` 只暴露写命令，没有任何读取 `agenda` / `steward` 列表的能力。管家虽然有 `agenda.update_todo`、`agenda.complete_todo`、`agenda.update_event`，但跨轮拿不到 `todo_id` / `event_id`，无法真正调用。
2. **收口类命令缺席默认白名单**：`StewardSection.butler_commands` 缺少 `agenda.reopen_todo`、`agenda.update_reminder`、`agenda.cancel_reminder`、`agenda.update_matter`、`agenda.archive_matter`、`agenda.update_commitment`、`agenda.close_commitment`、`steward.snooze_followup`、`steward.cancel_followup`、`steward.dismiss_concern` 与 `memory.correct`。
3. **CaMeL 与 Gate R1 交互边界**：外部来源（飞书、Google）同步的待办/日程带 `trust="external"`。查询时外部正文绝不能裸进规划模型；同时不能因列出外部句柄就误将整轮标为 `tainted`，否则会触发 Gate R1 拒掉本地待办的 `complete_todo`（`change="modify"`）。
4. **自述误判为转述**：`domain/intent.py` 中 `_HEARSAY` 包含单字 `"说"`，而 `_OWNER_SPEAKS` 未覆盖「说过了 / 说过 / 讲过了 / 讲过 / 提过了 / 提过」，导致主人自述回顾被误判为转述他人，记成 `inferred` 并在下一轮被 `_trusted_assertions` 过滤掉。

## 2. 设计方案（方案 A：轻量上下文快照 + 统一只读工具 `read_agenda`）

### 2.1 新增专职模块 `server/contexts/steward/application/agenda_reading.py`

保持上下文边界（只经 `CommandBus.query` 与管家自有 `StewardDocuments`，不读 `agenda` 内部存储表），提供两项能力：

1. **开轮轻量快照 `snapshot(scope, timezone)`**：
   - 在 `TurnRunner._context()` 中调用，查询 `agenda.list_todos(status="open")` 与 `agenda.list_commitments(status="open")`。
   - 仅把 `trust in ("owner", "verified")` 且 `sensitivity != "secret"` 的条目格式化进 `ContextLines`（复用 `PlanningContext.extra`），待办与承诺各自最多展示 15 条，每行包含 `[id]`、标题、截止日期（按主人时区格式化）与可选对象/事项提示；超出上限附一行「另有 N 条，需查看请调 `read_agenda`」。
   - 遇到 `trust == "external"` 条目时，**不展示标题正文**，仅统计条数并在末尾附一行「另有 N 条外部来源待办，需要查看请调 `read_agenda`」。
   - 若查询未登记（`CommandNotFound`，见部分轻量单测环境）则优雅跳过该段，其他异常正常上抛，不做 silent fallback。

2. **统一只读规划工具 `read_agenda`**：
   - 在 `TurnTools` 第 1 轮起开放（`READ_AGENDA = "read_agenda"`），参数模式 `ReadAgendaArgs`：
     - `kind`: `"todos" | "events" | "reminders" | "matters" | "commitments" | "followups" | "concerns"`
     - `status`: `str | None = None`（按种类可选过滤，如 `open`/`done`/`active`/`scheduled` 等）
     - `query`: `str | None = None`（可选关键词子串过滤，仅匹配可信条目的标题/说明，不匹配外部正文以免侧信道泄露）
     - `start` / `end`: `datetime | None = None`（仅 `events` 使用，缺省走 `agenda.list_events` 默认今起 7 天）
     - `limit`: `int = 20`（1–50）
   - 事务 5 类经 `CommandBus.query("agenda.list_*")` 读取；`followups` / `concerns` 经 `StewardDocuments` 读取（带完整 `label`）。
   - 信任与敏感度处理：
     - `sensitivity == "secret"`：一律过滤不出。
     - `trust in ("owner", "verified")`：直接格式化出 `[id]`、标题/内容、时间、状态等字段。
     - `trust == "external"`（以及非 `owner`/`verified` 且非 `secret` 的外部来源条目）：不暴露正文，转为 `Observation` 登记进 `ExternalLedger` 并只返回句柄 `ext:n` 与安全元数据（来源、种类、时间、是否只派给主人等），需读正文时调 `read_external`。

### 2.2 CaMeL 隔离与 Gate R1 防误杀

- 现行 `TurnState.tainted` 判据为 `self.read_external or self.ledger.count() > self.ledger_baseline`。
- 拆分账本句柄登记与染毒标记：
  - `TurnState` 新增 `tainted_by_tool: bool = False`，改为：
    - `tainted = self.read_external or self.tainted_by_tool`；
    - 现有会引入外部检索/邮件/历史对话的工具（`web_search`、`read_mail`、`search_conversation` 命中外部消息）在往账本加句柄时显式置 `state.tainted_by_tool = True`，与原有行为完全一致；
    - `read_agenda` 登记外部事务句柄时**不**置 `tainted_by_tool = True`——规划模型只看到安全元数据句柄、未读外部正文，仍可正常修改/完成主人本地待办；
    - 一旦模型调 `read_external` 读了任意外部句柄正文（`state.read_external = True`），或在命令参数里引用了 `{"$ext": ...}`（`ext_labels` 带 `EXTERNAL_LABEL`），立即触发染毒并由 Gate R1/R2 拦截，CaMeL 安全边界零妥协。

### 2.3 命令白名单与规划规则

- `StewardSection.butler_commands`（`server/kernel/config_sections/steward.py`）扩展为：
  - 待办：`agenda.create_todo`、`agenda.update_todo`、`agenda.complete_todo`、`agenda.reopen_todo`
  - 日程：`agenda.create_event`、`agenda.update_event`
  - 提醒：`agenda.set_reminder`、`agenda.update_reminder`、`agenda.cancel_reminder`
  - 事项：`agenda.create_matter`、`agenda.update_matter`、`agenda.archive_matter`
  - 承诺：`agenda.record_commitment`、`agenda.update_commitment`、`agenda.close_commitment`
  - 跟进与关注：`steward.snooze_followup`、`steward.cancel_followup`、`steward.dismiss_concern`
  - 记忆更正：`memory.correct`
- `BUTLER_DENIED_COMMANDS` 保持不变：硬删除、`memory.confirm/retract/forget`、改魂/改名/改设置等继续严格禁止。
- `PLANNER_RULES`（`server/contexts/steward/application/planner.py`）追加一条规则：主人说明某项待办、承诺、日程、提醒、事项、跟进或记录已完成、取消、改期或有误时，须调用对应命令同步更新（上下文中未列出时先调 `read_agenda` 查找），不要只口头答应。

### 2.4 `domain/intent.py` 自述转述误判修复

- 保留 `said_in` 逐字锚定约束（不放松实体改写防线）。
- 优化 `_hearsay(text)`：对于「说过了 / 说过 / 讲过了 / 讲过 / 提过了 / 提过」等回顾式自述短语，当其紧邻前文不是第三人称/他人称呼（如 `他`/`她`/`对方`/标点前的非「我/主人/之前/上次/刚才/已经/那时候/号的时候」主语）时，视为主人自述回顾而非转述他人；仍严格拦截「张三说他下个月要辞职」「张三之前说过他要辞职」「听说老王离职了」等转述句。

## 3. 测试与文档验证

- 新增 `tests/server/steward/test_agenda_reading.py`：覆盖开轮快照、截断与 `secret`/`external` 隔离、`read_agenda` 7 类查询与关键词/状态过滤、外部句柄不误杀本地待办完成、读 `read_external` 后修改被 R1 拦截，以及端到端待办完成 + 承诺关闭 + 记忆更正闭环。
- 补充 `tests/server/steward/test_merge_review.py` 中自述 vs 转述边界用例；更新 `tests/server/steward/test_turn_extensions.py` 快照断言。
- 同步更新 `docs/guides/operations.md`、`docs/architecture/README.md` 与相关活文档。
- 门禁：`uv run pytest`、门禁 `ruff`、`mypy` 全绿。
