# L3 事件骨干与委托

> 属于[第一个版本总设计稿](2026-11-30-v1-program.md)的第 1 波。依据：[产品目标第 2、4、6 节](../../product.md#4-主人看到什么)、[目标架构第 3、4、7 节](../../target-architecture.md#4-管家把七条素养做成机制)、[W0b 契约第 4、5、7.7、8、9 节](2026-11-30-w0-contracts.md#4-事件)、[ADR 0033](../../decisions/0033-kernel-contexts-and-engineering.md)、[0036](../../decisions/0036-butler-cognitive-loop.md)、[0039](../../decisions/0039-four-surfaces-and-stage.md)。日期 2026-11-30。
>
> 本线把 W0b 的事件日志变成能用的骨干：持久分发、主人的事件流、跨重启的定时；再在上面立起管家的核心聚合「委托」，以及概览与舞台两份投影。

## 1. 产品依据

- 「到点的事、等来的事、该跟进的事，主人不在时接着推进；关页、断网、重启都不丢」（第 2 节，持续运行）
- 「装在自己电脑上时，电脑合上就停，再打开接着办，不丢东西。」（第 6 节）
- 「**交代完就能忘**：5 秒内回一句「在办」，可以马上说下一件；回来先看到「做完了什么、什么在等你」。」（第 4 节）
- 「**概览就是主人的看板**，不另开页面：今天的日程、提醒和到期的待办进「今天」，要主人定的进「等我」，正在推进的事进「在办」，通知只在这里看。」（第 4 节）
- 「**舞台看得见谁在干什么**：每个动作都对应一件真实发生的事，不编造。」（第 4 节）
- 「**盯到落点，带着方案报忧。** 事交出去就一直盯着，直到办成或说清卡在哪；办不成时给出卡点、备选路径和需要主人补的最少信息。」（第 1 节第 6 条）

架构依据：委托「是持久工作流，状态是 开启 → 已派出 → 已验收 / 卡住 → 关闭」（目标架构第 4 节）；「事件溯源只用在需要追溯来历的地方：记忆的断言账本、管家的委托」（第 3.1 节）。

## 2. 范围

做：

1. 持久事件分发器：实现 `EventHandlerRegistry`，至少一次、按主人内顺序、按处理器记游标。
2. 主人的事件流：实现 `EventSubscriber` 与 `GET /v2/stream?after_seq=`，重连不丢不重。
3. 持久定时：实现 `Scheduler`，跨重启不丢，错过的补发一次并带 `late_by_seconds`。
4. 委托聚合 `server/contexts/steward/commission/`：一次交代一个委托，事件溯源，实现 `CommissionApi`。
5. 体验投影 `server/contexts/experience/`：概览四块 `GET /v2/overview`，舞台事件 `GET /v2/stage`。

不做：

- 委托里「领会、计划、派谁」的判断（L8）；派工本身（L9）；闸门与等我定的决定（L6）；通知投递（L11）。
- 天眼的执行轨迹与回放（沿用现有 trace，L12 读）；皮肤（L12）。
- 把 `server/contexts/workshop/work_tasks/` 的 R2 持久执行收进 `workflow` 端口（目标架构第 2 节的方向，归 L9 目录，留到第一版之后）。
- 多实例：第一版只跑单实例（规划总览第 2 节），分发器与定时器的跨实例租约留到之后。

## 3. 消费的契约

| 用到的 | 来自 | 测试时用 |
| --- | --- | --- |
| `Scope`、`Actor`、`Label` | `server/kernel/scope.py` | `tests/fakes/scope.py::scope_for` |
| `require_scope` | `server/api/v2/deps.py` | W0b 假版 |
| `Storage`、`UnitOfWork`、`DocumentStore`、`EventAppender` | `server/kernel/storage/ports.py` | `server/kernel/storage/memory.py`；SQLite 版跑同一套 |
| `EventReader`、`EventEnvelope` | `server/kernel/events/{ports,envelope}.py` | W0b 存储自带的实现 |
| `Scheduler`、`Timer` | `server/kernel/workflow/ports.py` | 本线实现；时钟用 `tests/fakes/scheduler.py::FakeClock` |
| `CommandBus`、`CommandSpec`、`FormSpec`、`QuerySpec` | `server/kernel/commands.py` | W0b 真版 |
| `UndoRegistry` | `server/kernel/gate/ports.py` | `tests/fakes/gate.py` |
| `AgendaApi.today` | `server/contexts/agenda/api.py` | `tests/fakes/agenda.py` |
| `GovernanceApi.pending_decisions` | `server/contexts/governance/api.py` | `tests/fakes/governance.py` |
| 事件 `notify.NotificationPosted`、`NotificationMerged`、`NotificationRead` | L11 设计稿第 4 节 | 测试里直接追加这几条事件 |
| 单实例持有权 | `server/kernel/runtime/instance_guard.py`（现有） | 文件锁版 |

假实现的文件名按 W0b 第 7 节「`tests/fakes/<名字>.py`」的约定；以 W0b 合入时的实际文件名为准。

## 4. 产出

**实现的端口**：`EventHandlerRegistry`、`EventSubscriber`、`Scheduler`（真版，登记进 `tests/contracts/` 对应的契约测试）；`CommissionApi`；`PresenceTracker`（见第 8 节 C4）。

**发布的事件**（`server/kernel/workflow/events.py` 与 `server/contexts/steward/commission/events.py`）：

| 事件 | 何时 | payload（只放引用与摘要） |
| --- | --- | --- |
| `workflow.TimerFired` | 定时到点 | `key, topic, payload, scheduled_at, late_by_seconds`（W0b 已登记就沿用） |
| `steward.CommissionOpened` | 开启 | `commission_id, brief, source_message_id` |
| `steward.CommissionStepRecorded` | 派出、进展、验收 | `commission_id, kind, summary, ref, expect_by` |
| `steward.CommissionBlocked` | 卡住 | `commission_id, reason, alternatives, needs_from_owner` |
| `steward.CommissionOverdue` | `expect_by` 到了还没下一步 | `commission_id, expect_by` |
| `steward.CommissionClosed` / `CommissionReopened` | 关闭 / 撤回关闭 | `commission_id, outcome, summary` / `commission_id, state` |

**命令与表单**（「更多」里能手动收掉一件事）：

| 命令 | 栏 | effect | 撤回 |
| --- | --- | --- | --- |
| `steward.close_commission`（主人说这事不用办了） | `matters` | `OWNER_DOMAIN` | `steward.reopen_commission` |
| `steward.reopen_commission` | `matters` | `OWNER_DOMAIN` | `steward.close_commission` |

查询：`steward.open_commissions`（表单列表用）、`experience.overview`、`experience.stage`。

**HTTP**（与 W0b 第 9 节一致）：`GET /v2/stream?after_seq=` 在 `server/api/v2/stream.py`；`GET /v2/overview`、`GET /v2/stage?after_seq=` 在 `server/api/v2/overview.py`。

**Exportable**：不另写。定时器、游标、委托快照、投影都存成文档，委托的来历在事件日志里，W0b 的文档存储与事件日志 `Exportable` 已覆盖导出与注销。

## 5. 设计

### 5.1 持久分发器（`server/kernel/events/dispatcher.py`）

- `on(type, handler, name)` 按事件类型精确匹配；`name` 全局唯一，重名登记失败。
- 每个（主人, 处理器）一份游标文档 `events.cursor/<name>`：`last_seq`、`attempts`、`next_attempt_at`、`error_code`。按 `seq` 顺序逐条交给处理器，成功后推进游标；同一主人同一处理器串行，不同主人、不同处理器并行（并发上限默认 16 位主人）。
- 至少一次：处理器成功后、游标落库前进程退出，重启后这一条再送一次；框架按游标去重，处理器自己按 `event_id` 幂等兜住这段窗口。处理顺序借鉴 `wakeup.py`：先把决定持久化，再做幂等副作用，最后确认。
- 失败退避 1 秒、5 秒、30 秒、2 分钟、10 分钟，之后每小时一次，不跳过、不丢；只卡住这一个处理器在这一位主人上，记指标（不含内容）。
- 唤醒：快路径是提交后的进程内回调（第 8 节 C3），兜底每 30 秒对账一次：列出主人（C2），比较日志头与游标。
- 处理器拿到的是 `EventEnvelope`，要读写时用系统作用域（C1，`actor.kind="system"`，`id` 为处理器名）。
- 只在持有单实例权（现有 `instance_guard.py`）之后由 `composer.add_worker` 启动。

### 5.2 主人的事件流（`server/kernel/events/subscriber.py`、`server/api/v2/stream.py`）

- `subscribe(scope, after_seq)`：先用 `EventReader` 补读 `after_seq` 之后的，再实时推；有提交回调时立即读，没有时每 0.5 秒读一次。
- SSE 帧：`id: <seq>`，`event: <type>`，`data` 是信封（`event_id, seq, type, actor, at, commission_id, causation_id, payload, trust`）加 `stage` 字段（这条事件能映射成舞台动作时给 `StageEvent`，否则 `null`），一条事件一帧。
- 断点：取 `after_seq` 与 `Last-Event-ID` 里大的那个；读到缺号就停在缺号前，下轮再读，保证不跳号。
- 每 15 秒一行注释保活，复用 `server/api/sse.py` 的 `frame` 与 `KEEPALIVE_SECONDS`；每轮重新认证，登录失效就结束（照 `server/api/reminders.py` 里 `notification_events` 的做法）。
- 在线：每条打开的流在 `PresenceTracker` 里登记；有流开着、或最后一条断开不到 60 秒，算在线。L11 据此判断「页面关了」。

### 5.3 持久定时（`server/kernel/workflow/scheduler.py`）

- 定时器存成主人自己的文档 `workflow.timer/<key>`：`topic, at, payload, generation`。`schedule` 同 key 再调就是改期（`generation` 加一）；`cancel` 删文档；`pending` 按 `topic` 查。
- 到点：在主人的事务里删掉定时器文档（带期望版本）并追加 `workflow.TimerFired`，同一事务提交，所以恰好一次；版本冲突说明刚被改期，重读再判。
- 运行时把待触发的放在内存小顶堆里；启动时列出全部主人（C2）重建；错过的按 `at` 先后各补发一次，`late_by_seconds = now − at`（取整秒）。
- 每轮最多睡 1 秒、用墙上时钟比较：电脑合上再打开时，1 秒内补发，不依赖单调时钟在睡眠期间是否走动。
- 到点只写一条确定性的事件，不调模型、不执行代码（ADR 0033 第 7 条）；`payload` 限 4 KB，只放引用。
- 时钟以构造参数注入，测试用 `FakeClock.advance(seconds)`。

### 5.4 委托（`server/contexts/steward/commission/`）

形状按目标架构第 3.2 节：`domain/`（状态机、规则，纯 Python）、`application/`（实现 `CommissionApi`、命令处理器）、`events.py`、`forms.py`、`context.yaml`；`api.py` 的协议由 W0b 冻结，本线不改签名，真实现经 `composer.provide(CommissionApi, impl)` 接上。

| 状态 | 中文 | 可以到 |
| --- | --- | --- |
| `opened` | 开启 | `dispatched`、`accepted`（管家自己办完）、`blocked`、`closed` |
| `dispatched` | 已派出 | `dispatched`（进展）、`accepted`、`blocked`、`closed` |
| `blocked` | 卡住 | `dispatched`（解除后接着办）、`blocked`（更新卡点）、`closed` |
| `accepted` | 已验收 | `dispatched`（主人不满意，返工）、`closed` |
| `closed` | 关闭 | 只能经撤回（30 天内）回到关闭前的状态 |

- `open`：同一 `source_message_id` 加同一 `brief` 只开一个（重跑一轮不会多开）；一句话开几个委托由 L8 定。
- `block` 结构校验：卡点、至少一条备选、要主人补的信息三样都要有字段（要补的可以明说「无」）；缺了拒绝（ADR 0036 第 2 条）。
- `advance` 带 `expect_by` 时排一个定时器 `steward.commission:<id>:expect`；到点仍没有下一步就发 `CommissionOverdue`，由 L8 决定怎么跟；下一步或关闭时取消。
- 事件溯源：每次变化在同一事务里追加事件并改写快照文档 `steward.commission/<id>`；事件信封的 `commission_id` 填上，概览与舞台靠它归组。快照可以随时从事件重放出来，二者不一致以事件为准。

### 5.5 体验投影（`server/contexts/experience/`）

新代码放 `experience/overview/` 与 `experience/stage/`；现有 `experience/dashboard/` 留给 `/v1`，不改。

概览 `GET /v2/overview`，形状按 `spec/experience/v1/overview.schema.json`，每项 `{id, kind, title, due_at?, ref}`：

| 块 | 取自 |
| --- | --- |
| 今天 | 查询时调 `AgendaApi.today(scope)`：日程（含外部来源合进来的）、提醒、到期与逾期的待办、到期的承诺 |
| 等我 | `GovernanceApi.pending_decisions(scope)`；加上状态为卡住、且要主人补信息的委托 |
| 在办 | 委托快照里状态为开启、已派出、已验收、以及不需要主人补信息的卡住 |
| 通知 | 订阅 L11 的 `notify.*` 事件写成的投影文档 `experience.notification/<id>`，未读在前，最多 20 条 |

- 「今天」不从事件投影：外部日历的日程不产生本地事件，只有事务上下文合得出完整的一份。
- 每块各取各的，一块取不到不拖垮别的块（沿用 `dashboard/service.py` 的做法），取不到的块名放进 `unavailable`（C7）。标题截断沿用 `dashboard/models.py` 的 80 字。

舞台 `GET /v2/stage?after_seq=`：

- `StageEvent{actor, action, commission_id, at, event_ref, waiting_for_owner}`，`event_ref` 就是那条事件的 `event_id`。
- 只从一张固定的映射表生成：`steward.Commission*`、`workshop.Job*`、`governance.Decision*` 等；表里没有的事件类型不出舞台动作，绝不补造。只出管家与匠人的动作；`waiting_for_owner` 在有未定的决定或卡住要主人补信息时为真。
- 不存：按需从 `EventReader` 读出来再映射；不带 `after_seq` 时给最近 200 条。

### 5.6 存储

全部用 W0b 的通用文档存储与事件日志：`events.cursor`、`workflow.timer`、`steward.commission`、`steward.commission_source`（开启去重）、`experience.notification`。迁移集合 `events` 第一版不建表，留给以后多实例的租约。

### 5.7 现有代码怎么处理

| 现有 | 处理 |
| --- | --- |
| `server/kernel/runtime/events.py`（`EngineEventHub`：一个引擎一条全量订阅，喂审计与各轮流） | 不动。它管 taifeng 引擎事件，不是主人的事件日志；第一版两者并存 |
| `server/kernel/runtime/instance_guard.py` | 复用：工作者只在持有单实例权后启动 |
| `server/kernel/runtime/leases.py`、`sessions.py` | 不用（会话租约，与事件分发无关） |
| `server/contexts/workshop/work_tasks/`（R2 持久执行：`worker.py`、`AttemptLease`、`recovery.py`） | 归 L9，不搬；借鉴「认领令牌加租约、结果不明就停」 |
| `server/contexts/agenda/task_triggers/`（时间与事件扫描、`outbox.py`） | 归 L4；与 `WorkspaceState`、租户授权绑在一起，不复用到 `Scheduler` |
| `server/contexts/steward/butler/wake_bus.py`（`MemoryWakeBus`、`PostgresWakeBus`、`ConditionalTimerRegistry`） | 归 L8；借鉴「事件快路径加低频对账兜底」；`ConditionalTimerRegistry` 只在内存里、跨重启会丢，L8 以后改用 `Scheduler` |
| `wake_store.py`、`wakeup.py`（先存决定、再做幂等副作用、最后确认） | 借鉴到分发器的处理顺序，不 import |
| `task_board.py`（跨轮任务板，带 DAG） | 不复用：委托不是任务板，DAG 只在天眼（ADR 0039） |
| `server/contexts/experience/dashboard/`（`/v1` 概览，查询时拼四块） | 不改：L8 的 `proactive_briefing.py` 还 import 它的 `day_bounds`；新投影只借用单块失败隔离与标题截断 |
| `server/api/sse.py` | 直接 import `frame`、`KEEPALIVE_SECONDS`，不改 |
| `server/api/dashboard.py` | 不在任何一条线名下，第一版不改 |

## 6. 验收

1. 分发：给主人 A 追加 1,000 条事件，处理器按 `seq` 递增收到每一条，没有缺号、没有乱序。
2. 至少一次：处理器成功后、游标落库前杀掉进程；重启后这一条再送一次，且只再送一次；按 `event_id` 幂等的处理器只产生一次效果。
3. 互不拖累：主人 B 的处理器每条睡 5 秒时，主人 A 的新事件仍在 1 秒内送到 A 的处理器。
4. 失败重试：处理器连抛 3 次后成功，游标只前进一次，后续事件顺序不变。
5. 事件流：`after_seq=10` 连上，先收到 11 起的补发；收到 15 后断开，带 `Last-Event-ID: 15` 重连，下一帧是 16，没有重复、没有缺号；新提交的事件 1 秒内出现在已连接的流上。
6. 隔离：主人 B 的登录连 `/v2/stream`，用任何 `after_seq` 都收不到 A 的事件；读 `/v2/overview`、`/v2/stage` 同样。
7. 定时：排在 T+60 秒，T+30 秒重启，时钟到 T+60 时恰好触发一次；改期后只按新时间触发；取消后不触发；同一时刻 100 个定时器各触发一次。
8. 电脑合上：SQLite 存储，排在 T+60 秒，进程在 T+10 秒退出、T+3,600 秒再起来，启动后 1 秒内补发一次，`late_by_seconds = 3540`；再重启不会再发。
9. 委托状态机：开启 → 已派出 → 卡住 → 已派出 → 已验收 → 关闭走通；关闭后再 `advance` 被拒；`block` 缺备选被拒；同一 `source_message_id` 与 `brief` 调两次 `open` 只有一个委托。
10. 事件溯源：任意一串操作后，从事件重放出的委托与快照文档逐字段相同。
11. `expect_by` 到了没有下一步，发且只发一条 `CommissionOverdue`；到点前有了下一步就不发。
12. 手动兜底：`steward.close_commission` 有表单、声明 `OWNER_DOMAIN`、返回 30 天的撤回句柄；撤回后回到关闭前的状态。
13. 概览：开着的委托出现在「在办」，卡住要主人补信息的出现在「等我」，待定的决定出现在「等我」，`FakeAgenda.today` 的内容出现在「今天」，L11 的通知事件出现在「通知」；让 `AgendaApi.today` 抛错时，其余三块照常，`unavailable` 里是 `today`。
14. 舞台不编造：随机生成的事件序列映射出的每个 `StageEvent.event_ref` 都能用 `EventReader` 找到同一主人的那条事件；映射表外的事件类型不产生舞台动作。

## 7. 风险与开放问题

| # | 问题 | 建议的默认 |
| --- | --- | --- |
| 1 | 新登记的处理器碰到老主人，缺游标时从哪开始 | 从 0 开始补处理（第一版主人都是新的）；有对外副作用的处理器自己忽略 24 小时以前的事件 |
| 2 | 一个处理器在某位主人身上一直失败 | 不跳过，每小时重试，记指标与日志（不含内容）；由运维看，第一版不告诉主人 |
| 3 | 内存堆装全部定时器，主人多了占内存 | 第一版全装；云服务主人过千时改成只装 48 小时内到期的，每小时补装 |
| 4 | 单实例之外的部署 | 第一版不支持；多实例时在集合 `events` 里加分发与定时的租约表 |
| 5 | 「在线」用 60 秒宽限够不够 | 先用 60 秒；L13 量出误发邮件再调 |
| 6 | 舞台动作的文案 | 映射表里写死中英文两份短句，不用模型生成 |
| 7 | 概览「在办」里已验收但还没关的委托放多久 | 交回主人后由 L8 关闭；超过 7 天没关的仍显示，由 L8 的跟进处理 |

## 8. 契约变更请求

> 2026-11-30 冻结前，下列请求已由协调者并进 [W0b 设计稿](2026-11-30-w0-contracts.md#12-并进来的契约变更与跨线约定)（第 12 节写明每条去了哪、哪几条取了别的写法）。本线实现以 W0b 的签名为准，下面的原文只留作来历。

都是加法：

- **C1** `ScopeIssuer` 加 `system(owner_id: OwnerId, *, actor_id: str) -> Scope`（`actor.kind="system"`），只给内核工作者与事件处理器用，签发留痕；假版 `tests/fakes/scope.py::system_scope(owner_id, actor_id)`。理由：处理器签名只收 `EventEnvelope`，到点与分发都要以主人的作用域读写。
- **C2** `Storage` 加 `owners() -> AsyncIterator[OwnerId]`，只给内核用，列出有数据的主人；内存、SQLite、Postgres 三份实现。理由：启动时重建定时器、分发对账要知道有哪些主人。
- **C3** `Storage` 加 `on_commit(listener: Callable[[OwnerId, int], None]) -> None`：事务提交后在进程内回调主人与本次最大 `seq`；只是提示，正确性仍以持久记录为准。理由：事件流与分发的快路径。
- **C4** `server/kernel/events/ports.py` 加 `PresenceTracker`：`async def online(self, scope: Scope) -> bool`、`async def last_seen(self, scope: Scope) -> datetime | None`；L3 真实现，W0b 内存假版。理由：L11 要知道页面是否关了。
- **C5** `server/contexts/steward/commission/api.py` 的值类型至少有：`CommissionStep(kind: Literal["dispatched", "progress", "accepted"], summary: str, ref: str | None = None, expect_by: datetime | None = None)`；`Blocker(reason: str, alternatives: tuple[str, ...], needs_from_owner: str)`；`Commission(id, brief, state: Literal["opened", "dispatched", "accepted", "blocked", "closed"], source_message_id, opened_at, updated_at, last_step: CommissionStep | None, blocker: Blocker | None, outcome: str | None)`。W0b 已有的字段照旧，缺的补上；另加 `CommissionApi.get(scope, commission_id) -> Commission | None`。
- **C6** import-linter 合约把 `server.contexts.steward.commission.api` 与 `server.contexts.steward.commission.events` 也算作公开入口（委托在 `steward` 下一层，事件登记在 `commission/events.py`，类型前缀仍是 `steward.`）。
- **C7** `spec/experience/v1/overview.schema.json` 加可选字段 `unavailable: string[]`（这次没取到的块名）。

### 契约变更请求（第 1 波）

无。本线需要的端口与字段都在本线内以加法满足（`NO_NEEDS` 与 `blocker_needs_owner` 加在 `commission/api.py`，冻结签名一个字没改）。

### 本线定下的取舍

1. 同一时刻的定时按 `owner_id`、`key` 字典序触发（先按到点时间）。
2. 老处理器名新加事件类型时，按类型记位置、补送更早的该类型事件。
3. 重试只由时钟驱动的 `retry_due` 做，提交提示与对账不越过退避。
4. `PresenceContract` 的「关掉页面」= 断开且 60 秒宽限已过（契约子类推进时钟）。
5. 概览通知块依赖 L11 在 `server/kernel/notify/events.py` 登记 `notify.NotificationPosted`、`notify.NotificationMerged`、`notify.NotificationRead`；没登记时不订阅，通知块进 `unavailable`。
6. 委托转换表以 W0b 第 7.7 节（`api.py`）为准，不用本设计稿第 5.4 节的表（例如 accepted→dispatched 返工、opened→accepted 不允许）；`steward.reopen_commission` 是 closed 的唯一出口（30 天内）。
7. 委托事件的 payload 都带 `at`，快照与重放用同一个时间。
8. 舞台只出执行者为管家或匠人的事件：L8、L9 写事件时要用 `as_actor` 换成管家 / 匠人，用系统作用域写的事件不上舞台。
9. `EventHandlerRegistry` 端口由组合根里的同步中继交出，分发器资源打开时转交（命令接线不推迟到运行时）。
10. 修了 W0b 的 `tests/server/test_v1_wiring.py` 一处字段名笔误（`f.name` 改 `f.command`），此前没有线登记命令所以没暴露。
11. 已知限制：单实例；全部定时装内存；对账每 30 秒遍历全部主人 × 处理器；处理器卡死占一个并发位；同一委托并发写时 expect 定时同步仍有窄竞态（L8 串行写同一委托）。
12. 事件流遇到 seq 缺号不无限停住：超过 `stream_gap_grace_seconds`（默认 10 秒）还没补上就记一条 WARNING 并越过，代价是那条迟到的事件这条流上收不到（重连从 `Last-Event-ID` 起读同样越过，舞台与概览不受影响）。`stream_idle_poll_seconds` 默认 5 秒（本设计稿原写 0.5 秒）：提交提示（`on_commit`）总是在，兜底重读只补丢失的提示，0.5 秒的空转对每条空闲流都是白读。
13. 定时器与分发器的出错日志只带异常类名（经 `server/kernel/events/logsafe.py`），不带异常消息与 `exc_info`：消息里可能有 payload 内容。调用帧只记在 DEBUG。
