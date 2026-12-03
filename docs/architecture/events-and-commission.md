# 事件骨干与委托（活文档）

> 描述第一版 L3 线现在的代码怎么工作。设计依据见[L3 设计稿](../superpowers/specs/2026-11-30-v1-l03-events-commission.md)，契约签名见 [W0b 设计稿](../superpowers/specs/2026-11-30-w0-contracts.md)。配置键见[运维手册](../guides/operations.md#v1events)，接口见[第一版接口](http-api.md#第一版接口-v2)。

事件日志是唯一的真相来源：定时、分发、事件流、在线状态、委托、概览与舞台都围着它转。五个机制（定时、分发、事件流、在线、委托）与两份投影（概览、舞台）都由组合模块 `server/composition/events.py` 接线，开关 `v1.enabled` 关着时什么都不接。

## 组合与生命周期

资源按顺序打开，停机倒序收回：

| 顺序 | 资源名 | 交出 | 说明 |
| --- | --- | --- | --- |
| 1 | `events.dispatcher` | 无（登记经中继） | 持久分发器：打开时只转交登记，提交提示由工作者挂 |
| 2 | `events.stream` | `EventSubscriber` | 以存储为事件源的 SSE 订阅 |
| 3 | `workflow.scheduler` | `Scheduler` | 持久定时 |
| 4 | `steward.commission` | `CommissionApi` | 委托服务，用已打开的定时 |

在线状态 `StreamPresence` 是纯内存的，同步交出 `PresenceTracker`。分发器与定时器各有一个常驻工作者（`events.dispatcher`、`workflow.scheduler`）。时钟取组合根的 `WallClock` 端口（`core` 交出 `server/kernel/events/clock.py` 的 `utc_now`，测试经 `overrides` 换），落库的时间都是那里的定宽 UTC 写法（`%Y-%m-%dT%H:%M:%S.%fZ`）。

**分发的寿命 = 分发器工作者的寿命。** 资源只造分发器并转交登记，不挂提交提示；工作者 `run()` 才挂提示并先对账一遍，所以资源打开到工作者启动之间提交的事件由这次对账补上。停机时组合根先取消工作者，`run()` 退出前（屏蔽外层取消）收掉在送的处理任务，之后才倒序关资源——资源关闭时已没有处理器在跑，不会因为端口先关而把失败退避写进游标。资源关闭时再 `aclose` 一次是幂等的。

出错日志：分发器、定时器、舞台映射、委托的定时同步都经 `server/kernel/events/logsafe.py` 的 `log_error` 记错，只带异常类名，不带异常消息（消息里可能有 payload 内容），调用帧只记在 DEBUG。

`EventHandlerRegistry` 端口由组合根里的同步中继 `HandlerRelay` 交出：分发器要等存储打开才造得出来，所以处理器登记先由中继记下（类型没登记、同名同类型重复在组合阶段就报错），分发器资源打开时 `bind` 把记下的全部按原顺序转交，之后的登记直接转发；资源关闭时 `unbind`。这样命令与事件接线不必推迟到运行时。

## 定时（`server/kernel/workflow/scheduler.py`）

`DurableScheduler` 满足 `Scheduler` 端口。

- 存储：主人名下的集合 `workflow.timer`，文档 id 即 key，文档体 `{key, topic, at, payload, generation}`。`at` 存成定宽 UTC 字符串，字典序即时间序。同 key 再 `schedule` 是改期，`generation` 加一；`cancel` 删文档。载荷序列化后不超过 4 KB。
- 内存小顶堆负责「谁先到点」，只是加速结构：堆里允许有重复和过期条目，出堆时重读文档，文档没了或 `at` 晚于现在就跳过。堆在第一次 `fire_due` 时经 `storage.owners()` 懒加载一次（启动重建），之后 `schedule` 直接压堆。
- 到点触发是一个主人事务：带期望版本删文档并追加 `workflow.TimerFired`（`key`、`topic`、`payload`、`late_by_seconds`），两者同生共死，每个时点只触发一次。`late_by_seconds` 是迟到秒数向下取整，不为负。
- 同一轮里到点的定时按 `(at, owner_id, key)` 字典序触发：先到点时间，同一时刻再按主人 id、最后按 key。
- 主人不是 active（`OwnerInactive`）的本轮跳过、条目放回堆，恢复后补发；启动时没加载成的主人之后每一轮重试加载。
- 失败退避：单条定时触发出错（普通异常）放回堆，按与分发器相同的退避（1、5、30、120、600、3600 秒，之后每小时）重试，退避没到不碰，一个坏定时不会每轮空转；同 key 再 `schedule` 清掉退避。
- 日志只记一次：同一条定时、同一位主人的加载、工作者的一轮，各自只在第一次失败或异常类变了时记一条（WARNING / ERROR，只带异常类名），恢复时记一条 INFO；故障期间不会每秒一条。
- 工作者每 `scheduler_tick_seconds` 一轮；时钟由构造函数注入。

## 分发（`server/kernel/events/dispatcher.py`、`_cursor.py`）

`DurableDispatcher` 满足 `EventHandlerRegistry`：按（主人，处理器）记游标，至少一次、按 seq 顺序。

- 游标：主人文档 `events.cursor/<处理器名>`，体 `{handler, positions, last_seq, attempts, next_attempt_at, error_code}`，`next_attempt_at` 是定宽 UTC 字符串。`positions` 按事件类型各记一个位置，读日志的起点是该处理器当前登记类型位置的最小值，所以老处理器名新加一种类型时，该类型更早的事件也会补送；已送过的（seq 不大于所属类型位置）跳过。
- 触发：存储的提交提示（`on_commit`）叫醒对应主人的分发；工作者每 `reconcile_seconds` 对账一次，遍历全部主人 × 处理器兜底。提示只是提示，事件来源永远是日志。
- 并行：每个（主人，处理器）一个分发任务，同一对串行、不同对并行，信号量限同时在送的对数（`dispatcher_max_parallel`）。处理器卡住会一直占一个名额，本模块不加超时。
- 成功后写游标、`attempts` 清零；处理器成功但游标写失败时，下一轮只补写游标、不重调处理器；进程恰好在两步之间退出，重启后会再送一次，处理器按 `event_id` 幂等。
- 失败：`attempts` 加一，`next_attempt_at = now() + 退避`，`error_code` 记异常类名，只停住这一对，记 WARNING（处理器名、主人、seq、事件类型、第几次、多久后重试、异常类名，不含 payload 与异常消息）。退避为 1、5、30、120、600、3600 秒，之后每小时一次。
- 重试只由时钟驱动的 `retry_due`（工作者每 `scheduler_tick_seconds` 一次）做；提交提示与对账都不越过 `next_attempt_at`，该时间落在游标里，重启后同样生效。
- 主人不是 active 时这一轮跳过，等对账再来。

## 事件流（`server/kernel/events/subscriber.py`、`server/api/v2/stream.py`）

`StreamSubscriber` 满足 `EventSubscriber`：先按游标补发、再实时推。提交提示只叫醒同一位主人的订阅，提示丢了由 `stream_idle_poll_seconds` 的兜底重读补上；读之前先清提示，补发与实时之间不丢不重。

缺号处理：并发提交时 seq 可能暂时有洞，每轮只放出从 `last+1` 起连续的前缀；洞停住等它补上，超过 `stream_gap_grace_seconds` 还没补上就记一条 WARNING（只含主人 id 与缺的 seq）并越过，不让一个永久的洞把流卡死。

`GET /v2/stream`（SSE）：起点是 `max(after_seq, Last-Event-ID)`，两者都必须是 `0..2^63-1` 的整数，否则 400。每条事件一帧：`id` 是 `seq`，`event` 是事件类型，`data` 是信封字段加 `trust` 与 `stage`（舞台映射，映射不上为 `null`）。空闲时每 `KEEPALIVE_SECONDS`（`server/api/sse.py`）发一行注释 `: keepalive`。距上次认证成功超过 `KEEPALIVE_SECONDS` 就重新认证：空闲时在注释之后，事件不断时在推下一条之前，所以登录被撤销后忙的流也会结束；认证失败或主人变了就结束流。在线登记的时间来自 `event_frames` 注入的 `now`（默认 `utc_now`）。

## 在线（`server/kernel/events/presence.py`）

`StreamPresence` 满足 `PresenceTracker`：按主人记打开的流数与最后一次 connect / disconnect 的时间。`online` 为真当且仅当流数大于 0，或最后一次关闭距现在不到 `presence_grace_seconds`（默认 60 秒，刷新页面不算离线）。`last_seen` 是最后一次 connect / disconnect 的时间，从没见过返回 `None`。事件流接口在流打开、关闭时调 `connect` / `disconnect`（`finally` 里无论断开还是被取消都登记离开）。没有对应 connect 的 `disconnect` 抛 `RuntimeError`。状态在进程内存里，重启即清空。

## 委托（`server/contexts/steward/commission/`）

一件事从接到到收口。事件溯源：快照与事件在同一个主人事务里落库，快照只经 `apply_event` 产生，按事件重放得到的记录与快照逐字段相同。

- 集合：`steward.commission`（快照）、`steward.commission_source`（按 `source_message_id` 去重，同一来源重复开启返回同一件）。
- 事件（`events.py`，类型前缀 `steward.`，payload 都 `extra="forbid"`、都带 `at`）：`CommissionOpened`、`CommissionStepRecorded`、`CommissionBlocked`（带 `needs_owner`）、`CommissionOverdue`、`CommissionClosed`、`CommissionReopened`。
- `api.py` 另有 `NO_NEEDS` 与 `blocker_needs_owner(blocker)`：`needs_from_owner` 去空白、转小写后属于「无、无需、不需要、none、n/a」就不算要主人补信息。

转换表（以 W0b 第 7.7 节为准）：

| 操作 | 允许的当前状态 | 结果状态 |
| --- | --- | --- |
| `dispatched` 步 | opened、blocked | dispatched（离开 blocked 清卡点） |
| `accepted` 步 | dispatched | accepted |
| `progress` 步 | opened、dispatched、accepted、blocked | 从 opened、dispatched、accepted 来状态不变；从 blocked 来回到 dispatched 并清掉卡点 |
| `block` | opened、dispatched | blocked，原因、备选路径、需要主人补的信息三项都要有内容 |
| `close` | 任何未收口的状态 | closed |
| `reopen` | closed，且收口不超过 30 天 | 回到收口前的状态 |

closed 之后除重开外任何操作都冲突（`ConflictError`）。

`expect_by` 与超期：`advance` 的步骤带 `expect_by`（必须带时区）就按 key `steward.commission:<id>:expect` 排一个定时（主题 `steward.commission.expect`），否则撤掉旧的。每次提交成功后 `_sync_expect_timer` 重读快照，该有定时（未收口、未卡住、最后一步有 `expect_by`、这一版还没发过超期）就按快照排，否则撤掉。到点由处理器 `steward.commission.overdue` 订阅 `workflow.TimerFired`，只认该主题，经 `revision` 检查：陈旧的、已收口的、已发过的都不发；否则就地写 `CommissionOverdue`（只提醒，不改状态）。

提交成功后的定时同步失败不往外抛（写已落库，抛出去调用方可能重试一个不幂等的推进）：记一条 WARNING（委托 id 与异常类名），返回已提交的委托。漏排由提交前已排的定时兜住，漏撤的定时到点经 `revision` 与状态检查不发超期。

手动兜底（「更多」的「事务」栏，经命令总线）：命令 `steward.close_commission`、`steward.reopen_commission`，查询 `steward.open_commissions`。两条命令成功后登记 30 天撤回，互为反向（收掉的撤回是重新打开；重新打开的撤回是带原结局的收掉）。找不到或状态不对不抛，交回 `ok=false` 与理由。`steward.reopen_commission` 是 closed 的唯一出口。

## 概览（`server/contexts/experience/overview/`）

`GET /v2/overview` 经查询 `experience.overview` 取四块，各取各的：

| 块 | 内容 |
| --- | --- |
| `today` | 日程、提醒、到期待办、到期承诺（来自 `AgendaApi.today`） |
| `waiting` | 待定决定，加卡住且要主人补信息的委托 |
| `in_progress` | 其余未关的委托，`due_at` 取最近一步的 `expect_by` |
| `notifications` | 通知投影里最近的，未读在前、各自新的在前，最多 `overview_notifications_limit` 条 |

某块取不到时给空列表，块名列进顶层 `unavailable`（只在非空时出现），其余块照常；失败只记块名与异常类名。项形状 `{id, kind, title, ref, due_at?}`，标题去换行并截到 80 字。

通知项的 `due_at` 是这条通知发出（或最近一次合并）的时间，定宽 UTC 写法。通知文档沿用 `NotificationPosted` 事件的数据标签（标题可能来自外来内容，`external` 不会被洗成 `owner`）。

通知投影 `NotificationProjection`（处理器名 `experience.notifications`，集合 `experience.notification`）订阅 `notify.NotificationPosted`、`notify.NotificationMerged`、`notify.NotificationRead`。这三种类型由通知线在 `server/kernel/notify/events.py` 登记；组合时三种没有全部登记就不订阅、记一条 WARNING，通知块进 `unavailable`。

## 舞台（`server/contexts/experience/stage/`）

`GET /v2/stage` 经查询 `experience.stage`：把事件日志里管家与匠人的真实动作映射成给主人看的一句话，响应 `{"events": [...], "last_seq": n}`。映射表是固定的（`mapping.py`，中英各一份短句），不用模型生成：

| 事件类型 | 中文 | 等主人 |
| --- | --- | --- |
| `steward.CommissionOpened` | 接下了一件委托 | 否 |
| `steward.CommissionStepRecorded` | 派出去了 / 有了进展 / 验收了成果（按步骤 kind） | 否 |
| `steward.CommissionBlocked` | 卡住了，正在找办法 | `needs_owner` 为真时是 |
| `steward.CommissionClosed` | 办完收口 | 否 |
| `steward.CommissionReopened` | 重新接着办 | 否 |
| `workshop.JobStarted` / `JobAccepted` / `JobFailed` / `JobCancelled` | 开工 / 交了成果 / 没办成 / 停下了 | 否 |
| `workshop.JobBlocked` | 卡住了 | payload 有 `needs` 时是 |
| `governance.DecisionRequested` | 等你定 | 是 |

表外的类型、执行者不是管家（`butler`）或匠人（`artisan`）的事件一律不上舞台。payload 形状不对（步骤 kind 不在表里、缺 `needs_owner` 等）的那条也不上舞台：映射返回 `null`，记一条 WARNING（事件类型、seq 与异常类名，不含内容），舞台查询与事件流照常。语言取主人资料的 `locale`：`zh*` 用中文，其余英文。每条舞台事件 `{actor, action, commission_id, at, event_ref, waiting_for_owner}`。不带 `after_seq` 时给最近 `stage_recent`（默认 200）条，升序（`GET /v2/stage` 不带参数或给空值时，查询参数里也不带 `after_seq`）；带了就给它之后的全部。`last_seq` 是读取时的日志头（不低于 `after_seq`），客户端下次从它起读。日志头用倍增加二分只靠 `read(limit=1)` 探出，读取按窗口分页、只读表内类型。

## 已知限制

- 单实例：分发与定时没有租约，多实例会重复工作。现在由单实例锁强制（见[匠人 · 已知限制](artisans.md#已知限制)）：同一数据目录或同一控制面库上的第二个实例起不来。
- 全部定时装进内存堆，主人多了占内存。
- 对账每 `dispatcher_reconcile_seconds`（默认 30 秒）遍历全部主人 × 处理器。
- 处理器卡死会占一个并发位，分发器不加超时。
- 同一件委托并发写时，`expect` 定时同步仍有窄竞态（重读快照与排或撤交错）；执行方对同一件委托串行写，所以没有额外处理。
- 在线状态只在进程内存里，重启即清空。
