# L3 事件骨干与委托 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 W0b 的事件日志变成能用的骨干（持久定时、持久分发、主人的事件流与在线状态），在上面立起事件溯源的委托聚合，以及概览与舞台两份投影和对应的 `/v2` 接口。

**Architecture:** 内核机制放 `server/kernel/workflow/scheduler.py`、`server/kernel/events/{subscriber,presence,dispatcher}.py`，只依赖 W0b 端口（`Storage`、`EventReader`、`ScopeIssuer`），状态全部存成主人自己的文档；委托在 `server/contexts/steward/commission/`（`domain/` 纯规则、`application/` 读写存储），体验投影在 `server/contexts/experience/{overview,stage}/`；`server/composition/events.py` 用异步资源把真实现交给组合根，路由只经端口与命令总线的查询。

**Tech Stack:** Python 3.12、pydantic 2、anyio/asyncio、FastAPI/Starlette 的 `StreamingResponse`、W0b 存储（内存、SQLite、Postgres）、pytest-asyncio（`asyncio_mode = "auto"`）。

**Spec:** [`docs/superpowers/specs/2026-11-30-v1-l03-events-commission.md`](../specs/2026-11-30-v1-l03-events-commission.md)（下文「设计稿第 N 节」即指它）；冻结契约 [`2026-11-30-w0-contracts.md`](../specs/2026-11-30-w0-contracts.md)（「W0b 第 N 节」），两者不一致时以 W0b 为准。

## Global Constraints

- 每个模块顶部 `from __future__ import annotations`；全部 module / class / function 写中文 docstring，关键逻辑块写中文注释。
- 文件 ≤ 800 行（警戒 500），函数 ≤ 80 行，圈复杂度 ≤ 10。
- 业务代码禁止 `os.getenv`，配置经构造函数注入；时钟一律注入（`now: Callable[[], datetime]`，返回带时区的时间）。
- 禁止 silent fallback：`except Exception` 只允许在「单块失败隔离」与「处理器失败退避」两处，且必须记日志（不含事件内容）并以明确的状态反映出来（`unavailable`、游标里的 `error_code`）。
- 只改总设计稿第 5 节 L3 名下的文件：`server/kernel/events/**`（`envelope.py`、`ports.py` 除外）、`server/kernel/workflow/**`（`ports.py` 除外）、`server/contexts/steward/commission/**`、`server/contexts/experience/**`、`server/api/v2/{stream,overview}.py`、`server/kernel/config_sections/events.py`、`server/composition/events.py`、本线测试、本线文档段落。`tests/fakes/`、`tests/contracts/*_suite.py` 不改；契约子类放新文件 `tests/contracts/test_l3_*.py`。
- `commission/api.py` 的已冻结签名一个字都不改，只许新增（本计划只加 `NO_NEEDS` 与 `blocker_needs_owner`）。
- 不新增跨上下文的直接 import（只用对方 `api.py` / `events.py`），不新增 kernel→contexts；`scripts/ci/boundaries.sh` 不得超过 `BROKEN_CONTRACTS=3 VIOLATIONS=389`。
- 事件 payload 模型都 `model_config = ConfigDict(extra="forbid")`，类型前缀 `steward.`；payload 只放引用与摘要。
- 开关 `v1.enabled` 默认关；新接口都在 `/v2/` 下。
- 跑测试：在工作树里 `/Volumes/ExternalSSD/Codes/LuramoX/xuanpu/.venv/bin/python -m pytest <路径> -q -p no:cacheprovider`；`git add/commit` 用沙盒外执行；commit message 中文，末尾 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。

## Review Focus

1. **主人 B 用任意 `after_seq` / `Last-Event-ID` 读流、读舞台**：一律只见自己的事件（Task 10 用两位主人逐条断言）。
2. **`Last-Event-ID` 或 `after_seq` 是垃圾值（负数、非数字、超大）**：400，不是 500，也不是从 0 起重放（Task 10）。
3. **定时的时间已经过去、不带时区、payload 超过 4 KB**：过去的立即补发且 `late_by_seconds` 正确；不带时区与超限都 `ValueError`，不落库（Task 1）。
4. **停机发生在处理器成功之后、游标落库之前**：重启后这一条恰好再送一次，之后不重不漏（Task 3 的故障注入测试）。
5. **同一 `source_message_id` 与 `brief` 被并发 `open` 两次**：只有一个委托、一条 `CommissionOpened`（Task 5 用 `asyncio.gather`）。

---

### Task 1: 持久定时 `DurableScheduler`

**Files:**
- Create: `server/kernel/workflow/scheduler.py`
- Modify: `server/kernel/workflow/__init__.py`（导出 `DurableScheduler`）
- Test: `tests/contracts/test_l3_scheduler.py`、`tests/server/workflow/__init__.py`、`tests/server/workflow/test_scheduler.py`

**Interfaces:**
- Consumes: `Storage`（`unit_of_work`、`documents`、`owners()`）、`ScopeIssuer.system`、`OwnerInactive`、`workflow.TimerFired`（`server/kernel/workflow/events.py`，payload `{key, topic, payload, late_by_seconds}`）、`Timer`。
- Produces:
  - `COLLECTION = "workflow.timer"`、`PAYLOAD_LIMIT_BYTES = 4096`、`SCHEDULER_ACTOR = "workflow.scheduler"`
  - `class DurableScheduler`（满足 `Scheduler`）：`__init__(self, storage: Storage, *, issuer: ScopeIssuer, now: Callable[[], datetime], tick_seconds: float = 1.0)`；`async schedule / cancel / pending`（端口签名）；`async fire_due(self) -> int`（触发全部到点的，返回条数；停机后返回 0）；`async run(self) -> None`（工作者循环，`close()` 后返回）；`close(self) -> None`。

设计要点（设计稿第 5.3 节）：文档体 `{key, topic, at, payload, generation}`，`at` 存成定宽 UTC 字符串 `%Y-%m-%dT%H:%M:%S.%fZ`（字典序即时间序）；同 key 再 `schedule` 是改期，`generation` 加一；改期、取消遇 `VersionConflict` / `NotFound` 重读重试（至多 10 次），语义照 `tests/fakes/scheduler.py` 的文档串。内存小顶堆条目 `(at, owner_id, key)`：同一时刻按 `owner_id`、`key` 字典序触发——**这是本线定下的顺序，写进模块文档串**。堆在第一次 `fire_due` 时经 `storage.owners()` 懒加载一次（启动重建，之后不再遍历全部主人）；`schedule` 直接压堆。出堆时读文档：没了跳过；`at` 晚于现在跳过（改期后的条目还在堆里）；到点就在主人事务里带期望版本删文档并追加 `TimerFired`，冲突则重读再判。签发 `OwnerInactive` 的主人：本轮跳过、条目放回堆，每轮一条日志列出跳过的主人。`late_by_seconds = float(floor(max(0, now − at)))`。`run()` 每轮 `fire_due()` 后睡 `min(tick_seconds, 到下一个到点)`，用注入的墙上时钟比较；`fire_due` 抛错记 `logger.exception` 后下一轮再来。`payload` 的 `json.dumps(..., ensure_ascii=False).encode()` 超过 4096 字节抛 `ValueError`。

- [ ] **Step 1: 写契约子类与验收测试（先红）**

`tests/contracts/test_l3_scheduler.py`：三个类继承 `SchedulerContract`（内存、SQLite、Postgres；SQLite/Postgres 的 `make_storage`/`close_storage` 照抄 `tests/contracts/test_scheduler.py`，Postgres 类标 `@pytest.mark.postgres`），共用 mixin：

```python
def make_scheduler(self, clock, storage, issuer):
    return DurableScheduler(storage, issuer=issuer, now=lambda: clock.now)

async def advance(self, clock, seconds):
    await clock.advance(seconds)
    await self.sched.fire_due()          # 真实现不挂在 FakeClock 上，推进后自己触发

async def close_scheduler(self, scheduler):
    scheduler.close()
```

`tests/server/workflow/test_scheduler.py`（`T0 = datetime(2026, 12, 1, 8, tzinfo=UTC)`，`FakeClock`，`FakeScopeIssuer`）：
- `test_restart_midway_fires_once_at_new_instance`：内存存储，排在 T0+60；推到 T0+30 后 `close()`，新实例；推到 T0+60 → `fired == 1`、`late_by_seconds == 0.0`；再推 600 秒仍 1 条。
- `test_reschedule_fires_only_at_new_time` 与 `test_cancel_never_fires`（验收 7 后两句）。
- `test_hundred_timers_same_instant_each_fire_once`：同一时刻 100 个 key → 恰好 100 条事件，key 各不相同，顺序等于 `sorted(keys)`。
- `test_lid_closed_sqlite_catch_up_within_one_second`：`SqliteStorage.open(tmp/"core.db", blob_dir=...)`；排 T0+60；推到 T0+10 后 `close()`、关库；时钟推到 T0+3600，重开库、新实例，`task = asyncio.create_task(sched.run())`，在 1 秒（真时间）内轮询到 1 条事件且 `late_by_seconds == 3540.0`；`close()` 等任务结束；再起一个实例跑 1.2 秒，仍 1 条。
- `test_past_time_fires_immediately_with_late`：排在 T0−30 → 下一次 `fire_due` 触发，`late_by_seconds == 30.0`。
- `test_payload_over_4kb_rejected`：`payload={"x": "a" * 5000}` 抛 `ValueError`（匹配 "4"），`pending == []`。
- `test_run_loop_fires_due_timer`：真时钟（`now=lambda: datetime.now(UTC)`）排在 0.2 秒后，`run()` 跑着，1.5 秒内收到事件。

- [ ] **Step 2: 跑，确认失败**

Run: `.../python -m pytest tests/contracts/test_l3_scheduler.py tests/server/workflow -q -p no:cacheprovider`
Expected: 收集失败 `ModuleNotFoundError: server.kernel.workflow.scheduler`。

- [ ] **Step 3: 实现 `server/kernel/workflow/scheduler.py`（上面的设计要点）**

- [ ] **Step 4: 跑，确认通过（Postgres 类在沙盒内跳过）**

Run: 同 Step 2。Expected: 全部 passed（Postgres 跳过）。再在沙盒外带 `XUANPU_TEST_PG_DSN` 跑 `tests/contracts/test_l3_scheduler.py -m postgres`：passed。

- [ ] **Step 5: ruff、mypy 本文件后提交**

```bash
git add server/kernel/workflow tests/contracts/test_l3_scheduler.py tests/server/workflow
git commit -m "L3 持久定时：定时存成主人文档，内存小顶堆触发，重启补发并带 late_by_seconds"
```

---

### Task 2: 事件流订阅 `StreamSubscriber` 与在线状态 `StreamPresence`

**Files:**
- Create: `server/kernel/events/subscriber.py`、`server/kernel/events/presence.py`
- Test: `tests/contracts/test_l3_presence.py`、`tests/server/events/__init__.py`、`tests/server/events/test_subscriber.py`

**Interfaces:**
- Consumes: `EventSource`（`server/kernel/events/memory.py`：`read` + `on_commit`）、`EventEnvelope`。
- Produces:
  - `class StreamSubscriber`（满足 `EventSubscriber`）：`__init__(self, source: EventSource, *, idle_poll_seconds: float = 5.0, page_size: int = 200, gap_grace_seconds: float = 10.0, monotonic: Callable[[], float] = time.monotonic)`；构造时 `source.on_commit(...)` 挂提示；`subscribe(self, scope: Scope, *, after_seq: int) -> AsyncIterator[EventEnvelope]`（异步生成器）。
  - `class StreamPresence`（满足 `PresenceTracker`）：`__init__(self, *, now: Callable[[], datetime], grace_seconds: float = 60.0)`；`connect(self, owner_id: str, at: datetime) -> None`；`disconnect(self, owner_id: str, at: datetime) -> None`（没有对应的 connect 抛 `RuntimeError`）；`async online(scope) -> bool`；`async last_seen(scope) -> datetime | None`。`connect`/`disconnect` 的签名与 `tests/fakes/events.py::FakePresence` 相同，路由对两者一视同仁。

订阅：照 `InMemoryEventBus.subscribe` 的「先清提示再读」；没有新事件时等提示，最多等 `idle_poll_seconds` 再读一次（兜底）。**缺号**：一批里只放出从 `last+1` 起连续的前缀；遇缺号记下开始时刻（`monotonic`），下轮再读；缺号持续超过 `gap_grace_seconds` 记一条 WARNING（只含主人 id 与 seq）后越过它——不能让一个永久的洞把流卡死。在线：每位主人记打开的流数与最后一次开/关的时间；`online` = 流数 > 0，或最后一次关闭距 `now()` 不到 `grace_seconds`；`last_seen` = 最后一次 connect/disconnect 的 `at`。

- [ ] **Step 1: 写测试（先红）**

`tests/contracts/test_l3_presence.py`：`class TestStreamPresence(PresenceContract)`，`make_presence` 用可变时钟 `self.now`；`connect(p, owner, at)`：`self.now = at; p.connect(owner, at)`；`disconnect(p, owner, at)`：`p.disconnect(owner, at); self.now = at + timedelta(seconds=61)`（契约里的「关掉页面」= 断开且宽限已过，写进文档串）。

`tests/server/events/test_subscriber.py`：
- `test_replay_then_live_on_memory_and_sqlite`（参数化两种存储）：先 5 条，`after_seq=2` 收 3,4,5，再提交 1 条 1 秒内收到 6。
- `test_presence_grace`：connect t、disconnect t → `now = t+59` 时在线，`t+61` 离线；两条流关掉一条仍在线；`disconnect` 多一次抛 `RuntimeError`。
- `test_gap_holds_then_skips_after_grace`：用一个 `EventSource` 假件（`read` 返回 seq 1、3，`on_commit` 记下回调），`monotonic` 可控：先只收到 1；推进 11 秒后收到 3。
- `test_poll_without_hint`：`EventSource` 假件不回调，`idle_poll_seconds=0.05`，新追加的事件 1 秒内收到。

- [ ] **Step 2: 跑，确认失败**（`ModuleNotFoundError`）

- [ ] **Step 3: 实现两个模块**

- [ ] **Step 4: 跑 `tests/contracts/test_l3_presence.py tests/server/events/test_subscriber.py`，全部通过**

- [ ] **Step 5: 提交**：`L3 事件流订阅与在线状态：先补发再实时推，缺号先停后越过，断开 60 秒宽限`

---

### Task 3: 持久分发器 `DurableDispatcher`

**Files:**
- Create: `server/kernel/events/dispatcher.py`
- Modify: `server/kernel/events/__init__.py`（不导出实现类，只在文档串里提一句）——如无必要不改
- Test: `tests/contracts/test_l3_events.py`、`tests/server/events/test_dispatcher.py`

**Interfaces:**
- Consumes: `Storage`（`unit_of_work`、`documents`、`owners()`、`on_commit`）、`EventReader.read(..., types=...)`、`ScopeIssuer.system`、`registered`（校验类型已登记）；Task 2 的 `StreamSubscriber`（只在契约适配里）。
- Produces:
  - `CURSOR_COLLECTION = "events.cursor"`；`BACKOFF: tuple[float, ...] = (1, 5, 30, 120, 600, 3600)`（第 n 次失败等 `BACKOFF[min(n, 6) − 1]` 秒，之后每小时一次）；`DISPATCH_ACTOR = "kernel.event_dispatcher"`
  - `class DurableDispatcher`（满足 `EventHandlerRegistry`）：`__init__(self, storage: Storage, reader: EventReader, *, issuer: ScopeIssuer, now: Callable[[], datetime], page_size: int = 200, max_parallel: int = 16, reconcile_seconds: float = 30.0, tick_seconds: float = 1.0, backoff: Sequence[float] = BACKOFF)`；`on(type, handler, *, name)`；`attach(self) -> None`（挂 `on_commit`，重复调只挂一次）；`kick(self, owner_id: OwnerId, max_seq: int = 0) -> None`；`async reconcile(self) -> None`（列出全部主人并 kick）；`async retry_due(self) -> None`（退避到期的重新送）；`async idle(self) -> None`（等眼下的分发任务都结束，不等未到期的重试）；`async run(self) -> None`（attach → reconcile → 每 `tick_seconds` 调 `retry_due`、每 `reconcile_seconds` 调 `reconcile`，直到 `aclose`）；`async aclose(self) -> None`；`stats(self) -> Mapping[str, int]`（`delivered`、`failed`、`blocked` 计数，不含内容）。

设计要点（设计稿第 5.1 节）：
- 登记：类型没登记抛 `UnknownEventType`；同一 `name` 对同一类型登记两次抛 `ValueError`；同一 `name` 可以处理多种类型。
- 每个（主人, 处理器名）一份游标文档 `events.cursor/<name>`（主人自己的文档，系统作用域写），体 `{handler, positions: {type: seq}, last_seq, attempts, next_attempt_at, error_code}`。**新类型补发**：起点是该处理器各类型位置的最小值（没有的类型为 0），读的时候 `types=` 只要它登记的类型；送过或跳过一条 seq 为 s 的事件后，把每个登记类型的位置都推到 `max(位置, s)`；seq 不大于事件所属类型位置的跳过。这样老处理器名新加一种类型时，该类型更早的事件也会补送（W0b 教训 2）。
- 每个（主人, 处理器）一个分发任务，同一对串行、不同主人与不同处理器并行，`asyncio.Semaphore(max_parallel)` 限并发；`kick` 时对已在跑的任务只记「再来一轮」（照 `InMemoryEventBus._kick`）。
- 顺序：签发 `issuer.system(owner, actor_id=DISPATCH_ACTOR)` 读日志 → 逐条 `await handler(envelope)` → 成功后在事务里带期望版本写游标（`attempts=0`、清 `error_code`）。处理器成功后进程内先记下「已送到 seq」，游标写失败时下轮不重调处理器、只补写游标；跨进程重启时重送（至少一次）。
- 失败：`attempts+1`、`next_attempt_at = now() + backoff`、`error_code = type(exc).__name__`，写游标；记 WARNING（处理器名、主人 id、seq、事件类型、第几次、多久后重试；不含 payload）；只停住这一对。提交提示与对账都不越过 `next_attempt_at`——**重试只由 `retry_due`（工作者每秒一次）按注入的时钟驱动**（W0b 教训 1）。
- `OwnerInactive`：跳过这位主人，等对账再来；`run()` 只在组合根启动工作者时跑（此时平台已持有单实例权，见 `Platform.start`）。

- [ ] **Step 1: 写契约子类（先红）**

`tests/contracts/test_l3_events.py`：
```python
class _Bus:   # 订阅与处理器登记合在一起，给 EventBusContract 用
    def __init__(self, dispatcher, subscriber): ...
    def subscribe(self, scope, *, after_seq): return self.subscriber.subscribe(scope, after_seq=after_seq)
    def on(self, type, handler, *, name): self.dispatcher.on(type, handler, name=name)

class _DurableBus(EventBusContract):
    def make_bus(self, storage, issuer):
        self.clock = [datetime(2026, 12, 1, tzinfo=UTC)]
        d = DurableDispatcher(storage, storage, issuer=issuer, now=lambda: self.clock[0])
        d.attach()
        return _Bus(d, StreamSubscriber(storage))
    async def settle(self, bus):   # 「时间走过退避」：推进注入时钟再重试到期的
        self.clock[0] += timedelta(seconds=3601)
        await bus.dispatcher.retry_due()
        await bus.dispatcher.idle()

class TestDurableBusMemory(_DurableBus): ...
class TestDurableBusSqlite(_DurableBus): make_storage 开 SQLite（tmp_path 夹具）
```

- [ ] **Step 2: 写验收测试（先红）** `tests/server/events/test_dispatcher.py`（`now` 可控时钟，`FakeScopeIssuer`，事件类型 `test.Happened`/`test.Linked`）：
- `test_thousand_events_in_order`（验收 1）：主人 A 分 10 个事务提交 1,000 条，处理器收到的 seq 恰为 `1..1000`；游标文档 `last_seq == 1000`。
- `test_crash_between_handler_and_cursor_redelivers_once`（验收 2，SQLite）：包一层存储，第一次写 `events.cursor` 时永远挂住；处理器按 `event_id` 记效果；等处理器收到 seq 1 后 `aclose()`（=杀进程）；同一库上新分发器 `attach()` + `reconcile()` + `idle()`：处理器调用记录 `[1, 1]`（恰好再送一次），效果集合大小 1；再提交一条只送一次。
- `test_slow_owner_does_not_block_other`（验收 3）：B 的处理器 `await` 一个永不置位的 `asyncio.Event`；A 提交后 1 秒内送到 A。
- `test_three_failures_then_success`（验收 4）：处理器对 seq 1 前 3 次抛错；每次 `now += 3601` 后 `retry_due()`；第 4 次成功后 seq 2、3 依次送到；调用序列 `[1, 1, 1, 1, 2, 3]`；中途游标的 `attempts` 依次 1、2、3，`next_attempt_at` 依次为 now+1、+5、+30。
- `test_commit_does_not_bypass_backoff`：失败后再提交一条，不推进时钟 → 处理器不被再调。
- `test_retry_runs_on_timer_in_run_loop`：真时钟、`backoff=(0.05,)`、`tick_seconds=0.02`，`run()` 跑着，处理器先抛 1 次后成功，1 秒内送到。
- `test_new_type_under_existing_name_gets_earlier_events`：`h` 只登记 `test.Happened`，提交 Happened、Linked、Happened 并送完；新分发器上 `h` 登记两种类型（=升级后重启）→ 补送那条 Linked，Happened 不重送。
- `test_restart_resumes_from_cursor`：送完 3 条，新分发器 reconcile 后不重送。
- `test_inactive_owner_skipped`：A 不 active 时只送 B；恢复后 `reconcile()` 送 A。
- `test_handler_gets_system_scope_actor_name`：处理器里断言 `envelope.owner_id`；游标文档在系统作用域下读得到、主人 B 读不到。

- [ ] **Step 3: 跑，确认失败**（`ModuleNotFoundError`）

- [ ] **Step 4: 实现 `server/kernel/events/dispatcher.py`**（≤ 500 行；分发循环拆成「读一页」「送一条」「记成功」「记失败」几个函数）

- [ ] **Step 5: 跑 `tests/contracts/test_l3_events.py tests/server/events`，全部通过**

- [ ] **Step 6: 提交**：`L3 持久分发器：按主人与处理器记游标，至少一次、按 seq 顺序，失败按时钟退避重试`

---

### Task 4: 委托的领域规则与事件

**Files:**
- Create: `server/contexts/steward/commission/events.py`、`server/contexts/steward/commission/domain/__init__.py`、`server/contexts/steward/commission/domain/model.py`、`server/contexts/steward/commission/context.yaml`
- Modify: `server/contexts/steward/commission/api.py`（只新增 `NO_NEEDS`、`blocker_needs_owner`）
- Test: `tests/server/steward_commission/__init__.py`、`tests/server/steward_commission/test_domain.py`

**Interfaces:**
- Consumes: `Commission`、`CommissionStep`、`Blocker`、`CommissionState`（`api.py`）；`ConflictError`（`server.kernel.errors`）。
- Produces:
  - `api.py` 新增：`NO_NEEDS: frozenset[str] = frozenset({"无", "无需", "不需要", "none", "n/a"})`；`def blocker_needs_owner(blocker: Blocker) -> bool`（`needs_from_owner.strip().lower()` 不在 `NO_NEEDS` 里为真）。
  - `events.py`：六个模型（全部 `extra="forbid"`，全部带 `at: datetime`——快照与重放用同一个时间，所以时间写进 payload）：
    - `steward.CommissionOpened`：`commission_id, brief, source_message_id, at`
    - `steward.CommissionStepRecorded`：`commission_id, kind: Literal["dispatched","progress","accepted"], summary, ref: str | None, expect_by: datetime | None, at`
    - `steward.CommissionBlocked`：`commission_id, reason, alternatives: list[str], needs_from_owner, needs_owner: bool, at`
    - `steward.CommissionOverdue`：`commission_id, expect_by: datetime, revision: int, at`
    - `steward.CommissionClosed`：`commission_id, outcome, summary, at`（`summary` 是 brief 截到 80 字）
    - `steward.CommissionReopened`：`commission_id, state: Literal["opened","dispatched","accepted","blocked"], at`
  - `domain/model.py`：
    - `@dataclass(frozen=True) class CommissionRecord`：`commission: Commission`、`revision: int`（应用过的变化数，不算 Overdue）、`closed_from: CommissionState | None`、`closed_at: datetime | None`、`overdue_revision: int | None`
    - `@dataclass(frozen=True) class Change`：`type: str`、`payload: dict[str, Any]`、`record: CommissionRecord`
    - `decide_open(commission_id, brief, source_message_id, at) -> Change`；`decide_advance(record, step, at) -> Change`；`decide_block(record, blocker, at) -> Change`；`decide_close(record, outcome, at) -> Change`；`decide_reopen(record, at) -> Change`；`decide_overdue(record, *, revision: int, expect_by: datetime, at) -> Change | None`（委托已关、`revision` 不等于当前、或这一版已发过时 `None`）
    - `apply_event(record: CommissionRecord | None, type: str, payload: Mapping[str, Any]) -> CommissionRecord`；`replay(events: Iterable[tuple[str, Mapping[str, Any]]]) -> CommissionRecord`
    - `to_body(record) -> dict[str, Any]`、`from_body(body) -> CommissionRecord`
    - `REOPEN_WINDOW = timedelta(days=30)`

规则：**每个 `decide_*` 先校验，再拼 payload，最后 `record = apply_event(prev, type, payload)`**——快照只经 `apply_event` 产生，重放与快照逐字段相同由构造保证。转换表照 `api.py` 文档串（W0b 第 7.7 节），**不照设计稿第 5.4 节的表**：`dispatched` 步从 opened、blocked；`accepted` 步只从 dispatched；`progress` 在 opened/dispatched/accepted 保持状态、在 blocked 变 dispatched；`block` 只从 opened、dispatched；任何未关的都能 `close`；closed 上一切操作抛 `ConflictError`，唯一例外是 `decide_reopen`（关闭 30 天内回到 `closed_from`，超期抛 `ConflictError`）。离开 blocked 时清掉 blocker。`decide_block` 对 strip 后为空的 reason/needs、或没有一条非空备选抛 `ValueError`。`outcome` 在 reopen 时清空。

- [ ] **Step 1: 写测试（先红）** `test_domain.py`：
- `test_full_path_opened_dispatched_blocked_dispatched_accepted_closed`（验收 9 第一句）。
- `test_transition_table_rejections`：opened→accepted、dispatched→dispatched、blocked→blocked、blocked→accepted、accepted→blocked、closed 后 advance/block/close 都 `ConflictError`。
- `test_block_requires_alternatives`：`Blocker("x", ("   ",), "护照")` 经 `decide_block` 抛 `ValueError`（构造 `Blocker("x", (), "y")` 本身已抛）。
- `test_reopen_within_30_days_restores_state` 与 `test_reopen_after_30_days_rejected`。
- `test_replay_equals_snapshot_random_ops`（验收 10）：`random.Random(7)` 跑 200 次随机合法/非法操作（非法的吞 `ConflictError` 不计），收集 `Change` 的 `(type, payload)`；`to_body(replay(events)) == to_body(最终 record)`，并 JSON 往返一次 payload（`model_validate` 再 `model_dump(mode="json")`）后仍相等。
- `test_overdue_only_for_current_revision_once`。
- `test_blocker_needs_owner`：`"无"`、`" None "` → False；`"护照号"` → True。
- `test_event_models_forbid_extra`：每个模型 `model_config["extra"] == "forbid"`，类型名都以 `steward.Commission` 开头。

- [ ] **Step 2: 跑，确认失败**

- [ ] **Step 3: 实现**；`context.yaml` 写上下文名、公开入口（`api.py`、`events.py`）、集合（`steward.commission`、`steward.commission_source`）、发布的事件、订阅的事件（`workflow.TimerFired`）。

- [ ] **Step 4: 跑通过**；`lint-imports` 确认 `domain` 不 import IO。

- [ ] **Step 5: 提交**：`L3 委托领域：状态机、事件模型，快照只由事件折叠产生`

---

### Task 5: 委托的实现 `CommissionService` 与过期跟进

**Files:**
- Create: `server/contexts/steward/commission/application/__init__.py`、`application/service.py`、`application/overdue.py`
- Test: `tests/contracts/test_l3_commission.py`、`tests/server/steward_commission/test_service.py`

**Interfaces:**
- Consumes: Task 4 全部；`Storage`；`Scheduler`（端口）；`ScopeIssuer`；`EventEnvelope`；`TimerFired` payload。
- Produces:
  - `COLLECTION = "steward.commission"`、`SOURCE_COLLECTION = "steward.commission_source"`、`EXPECT_TOPIC = "steward.commission.expect"`、`def expect_key(commission_id: str) -> str`（`f"steward.commission:{commission_id}:expect"`）
  - `class CommissionService`（满足 `CommissionApi`）：`__init__(self, storage: Storage, scheduler: Scheduler, *, now: Callable[[], datetime])`；端口六个方法；另加 `async reopen(self, scope, commission_id) -> Commission`、`async record(self, scope, commission_id) -> CommissionRecord | None`。
  - `OVERDUE_HANDLER = "steward.commission.overdue"`；`class OverdueHandler`：`__init__(self, storage: Storage, issuer: ScopeIssuer, *, now: Callable[[], datetime])`；`async __call__(self, envelope: EventEnvelope) -> None`（只处理 `topic == EXPECT_TOPIC` 的 `workflow.TimerFired`）。

实现要点：每次变化一个事务：读快照（版本）→ `decide_*` → 带期望版本写 `steward.commission/<id>`（`to_body`）→ `uow.events.append(change.type, change.payload, label=OWNER_LABEL, commission_id=id)`；`VersionConflict` 重试至多 5 次。不存在（含别的主人的）抛 `NotFoundError`。`open`：id = `"cm_" + str(ULID())`；去重文档 id = `sha256(json.dumps([source_message_id, brief]))[:32]`，体 `{commission_id}`，与委托同一事务建；已存在就返回那件；并发冲突重试后读到已有的。`advance` 带 `expect_by`：**提交前**排定时（`schedule(scope, key=expect_key(id), at=expect_by, topic=EXPECT_TOPIC, payload={"commission_id": id, "revision": change.record.revision, "expect_by": iso})`），提交后若无 `expect_by`、或是 block/close 就 `cancel`；陈旧定时到点时 `decide_overdue` 返回 `None`，什么都不发。`OverdueHandler` 用 `issuer.system(owner, actor_id=OVERDUE_HANDLER)` 开事务，`decide_overdue` 返回变化才写快照并追加 `CommissionOverdue`——同一事务里记下 `overdue_revision`，重送也只发一次。`open_commissions` 按 `where={"state": {"$in": [...四个未关状态]}}`、`order_by="opened_at"` 翻页（快照体顶层存 `state`、`opened_at` 字段）。

- [ ] **Step 1: 写测试（先红）**

`tests/contracts/test_l3_commission.py`：`class TestCommissionService(CommissionContract)`，`make_commission(clock)` → `CommissionService(MemoryStorage(clock=clock), FakeScheduler(FakeClock(T0), storage), now=clock)`。

`tests/server/steward_commission/test_service.py`（存储参数化内存、SQLite）：
- `test_open_twice_same_source_and_brief_is_one` 与 `test_concurrent_open_is_one`（`asyncio.gather` 两次，同 id，`CommissionOpened` 恰好 1 条）；不同 brief 是两件。
- `test_events_carry_commission_id_and_replay_matches_snapshot`（验收 10）：一串操作后用 `storage.read(types=[...六种])` 取事件，`to_body(replay(...)) == ` 快照文档体。
- `test_overdue_fires_once`（验收 11）：`DurableScheduler` + `DurableDispatcher`（同一 FakeClock）+ `OverdueHandler`；`advance(..., expect_by=T0+60)`，推进 61 秒、`fire_due`、`idle` → `CommissionOverdue` 1 条；`redeliver`（新分发器、游标清零）后仍 1 条。
- `test_no_overdue_when_next_step_before_deadline`：T0+30 时再 `advance(PROGRESS)` → 推到 T0+120，0 条 Overdue，`pending(topic=EXPECT_TOPIC) == []`。
- `test_close_cancels_expect_timer`。
- `test_other_owner_cannot_touch`（`NotFoundError`，B 的 `get` 为 None）。

- [ ] **Step 2: 跑，确认失败**

- [ ] **Step 3: 实现**

- [ ] **Step 4: 跑通过**

- [ ] **Step 5: 提交**：`L3 委托实现：事件溯源存快照，开启去重，expect_by 到点只发一次 Overdue`

---

### Task 6: 委托的命令与表单

**Files:**
- Create: `server/contexts/steward/commission/forms.py`、`server/contexts/steward/commission/application/commands.py`
- Test: `tests/server/steward_commission/test_commands.py`

**Interfaces:**
- Consumes: `CommissionService`（Task 5）、`UndoRegistry`、`CommandSpec`、`QuerySpec`、`CommandResult`、`CommandContext`、`form_from_model`、`EffectClass.OWNER_DOMAIN`。
- Produces:
  - `forms.py`：`CloseCommissionInput(commission_id: str 〔json_schema_extra ref="steward.commission"〕, outcome: str = "主人说这事不用办了")`；`ReopenCommissionInput(commission_id: str 〔ref〕)`；`OpenCommissionsParams()`；字段文案中英齐全。
  - `application/commands.py`：`def commission_commands(service: Callable[[], CommissionService], undo: Callable[[], UndoRegistry]) -> tuple[list[CommandSpec], list[QuerySpec]]`；`def commission_view(c: Commission) -> dict[str, Any]`（JSON 形状：`id, brief, state, source_message_id, opened_at, updated_at, last_step, blocker, outcome`，时间 ISO 字符串）。

命令：`steward.close_commission`（`section="matters"`、`list_query="steward.open_commissions"`、`effect=OWNER_DOMAIN`、`change="modify"`、标题「收掉这件委托 / Close commission」），成功后 `undo().register(scope, command="steward.reopen_commission", inverse={"commission_id": id}, summary=f"重新打开委托「{short(brief)}」")`；`steward.reopen_commission`（同栏），撤回登记 `command="steward.close_commission", inverse={"commission_id": id, "outcome": 原 outcome}`。`NotFoundError`/`ConflictError` → `CommandResult(ok=False, data={}, reason=str(exc))`。查询 `steward.open_commissions` 返回 `{"items": [commission_view(...)]}`。

- [ ] **Step 1: 写测试（先红）**（验收 12）：`bus = InMemoryCommandBus(TableGate(FakeBudget()))`，`undo = FakeUndo(clock, bus)`，登记两条命令与查询：
- `test_close_has_form_and_owner_domain`：`bus.forms("zh")` 里有 `steward.close_commission`，`section == "matters"`；spec 的 `effect is EffectClass.OWNER_DOMAIN`。
- `test_close_returns_30_day_undo_and_undo_restores`：委托先 dispatched 再 blocked；主人 `dispatch` 关闭 → `ok`、`undo.expires_at - clock.now == timedelta(days=30)`；`await undo.undo(scope, undo_id)` → 状态回到 `blocked`、blocker 还在。
- `test_close_unknown_is_not_ok`：`ok is False`，`reason` 非空。
- `test_open_commissions_query`。

- [ ] **Step 2–4: 跑红 → 实现 → 跑绿**

- [ ] **Step 5: 提交**：`L3 委托的手动兜底：收掉与重新打开两条命令，带 30 天撤回`

---

### Task 7: 舞台映射与查询

**Files:**
- Create: `server/contexts/experience/stage/__init__.py`、`stage/mapping.py`、`stage/service.py`
- Test: `tests/server/experience_v1/__init__.py`、`tests/server/experience_v1/test_stage.py`

**Interfaces:**
- Consumes: `EventEnvelope`、`EventReader`、`OwnerProfiles`、`blocker_needs_owner` 的规则（经 `CommissionBlocked.needs_owner` 字段，不 import 委托内部）。
- Produces:
  - `mapping.py`：`STAGE_ACTOR_KINDS = frozenset({"butler", "artisan"})`；`@dataclass(frozen=True) class StageRule: action: Callable[[Mapping[str, Any]], tuple[str, str]]`（中、英）`; waiting: Callable[[Mapping[str, Any]], bool]`；`STAGE_RULES: Mapping[str, StageRule]`；`def stage_event(envelope: EventEnvelope, *, locale: str) -> dict[str, Any] | None`（形状按 `spec/experience/v1/stage-event.schema.json`；`event_ref = envelope.event_id`，`at` ISO）；`def stage_locale(locale: str) -> Literal["zh", "en"]`（`zh*` → zh，其余 en）。
  - `service.py`：`class StageService`：`__init__(self, reader: Callable[[], EventReader], profiles: Callable[[], OwnerProfiles], *, recent: int = 200)`；`async stage(self, scope: Scope, *, after_seq: int | None) -> dict[str, Any]` 返回 `{"events": [...], "last_seq": int}`。

映射表（固定，写死中英两份短句）：`steward.CommissionOpened` 接下了一件委托 / Took on a commission；`steward.CommissionStepRecorded` 按 kind：派出去了 / Handed it off、有了进展 / Made progress、验收了成果 / Checked the result；`steward.CommissionBlocked` 卡住了，正在找办法 / Hit a blocker（`waiting = payload["needs_owner"]`）；`steward.CommissionClosed` 办完收口 / Wrapped it up；`steward.CommissionReopened` 重新接着办 / Picked it back up；`workshop.JobStarted` 开工 / Started work；`workshop.JobBlocked` 卡住了 / Got stuck（`waiting = bool(payload.get("needs"))`）；`workshop.JobAccepted` 交了成果 / Delivered；`workshop.JobFailed` 没办成 / Couldn't finish；`workshop.JobCancelled` 停下了 / Stopped；`governance.DecisionRequested` 等你定 / Waiting for your call（`waiting=True`）。表外的类型、执行者不是管家或匠人的事件一律 `None`。

`stage(after_seq=n)`：从 n 往后按表内类型分页读，映射出的全部给出，`last_seq` 为读到的最大 seq（没读到就是 n）。`after_seq=None`：先用「倍增再二分」找到日志头（`read(after_seq=x, limit=1)` 有无），再从头往前按 1,000 条一窗读、累积到 `recent` 条或读到 0 为止，取最后 `recent` 条，按 seq 升序；`last_seq` = 日志头。

- [ ] **Step 1: 写测试（先红）**：
- `test_stage_never_fabricates`（验收 14）：`random.Random(3)` 生成 300 条混合事件（表内表外类型、owner/butler/artisan/system 执行者，`test.*` 类型与一个测试里 `monkeypatch.setitem` 登记的 `workshop.JobStarted` 替身），每条映射出的 `StageEvent.event_ref` 都能在 `reader.read(A)` 里找到同一条、类型在表内、执行者是管家或匠人；表外类型 0 条；全部过 `jsonschema` 校验（启用 `FormatChecker`）。
- `test_waiting_for_owner_flags`：Blocked 且 `needs_owner=True` 为真、为假时假；DecisionRequested 为真。
- `test_recent_200_without_after_seq`：600 条可映射事件 → 恰好最后 200 条，`last_seq == 600`；`after_seq=590` → 10 条。
- `test_locale_from_profile`：`FakeOwnerProfiles(locale="en")` 时动作是英文。
- `test_stage_is_owner_scoped`。

- [ ] **Step 2–4: 跑红 → 实现 → 跑绿**

- [ ] **Step 5: 提交**：`L3 舞台：固定映射表，只出管家与匠人的真实动作，最近 200 条`

---

### Task 8: 概览四块与通知投影

**Files:**
- Create: `server/contexts/experience/overview/__init__.py`、`overview/notifications.py`、`overview/service.py`
- Test: `tests/server/experience_v1/conftest.py`、`tests/server/experience_v1/test_overview.py`

**Interfaces:**
- Consumes: `AgendaApi.today`、`TodaySummary`；`GovernanceApi.pending_decisions`；`CommissionApi.open_commissions`、`blocker_needs_owner`；`Storage`；`ScopeIssuer`。
- Produces:
  - `notifications.py`：`NOTIFY_TYPES = ("notify.NotificationPosted", "notify.NotificationMerged", "notify.NotificationRead")`；`NOTIFICATIONS_HANDLER = "experience.notifications"`；`COLLECTION = "experience.notification"`；`class NotificationProjection`：`__init__(self, storage: Callable[[], Storage], issuer: Callable[[], ScopeIssuer])`；`async __call__(self, envelope) -> None`；`async latest(self, scope, *, limit: int = 20) -> list[dict[str, Any]]`（概览项，未读在前、各自按 `at` 新的在前）。
  - `service.py`：`BLOCKS = ("today", "waiting", "in_progress", "notifications")`；`TITLE_MAX = 80`、`def short(text: str) -> str`（照 `dashboard/models.py::short` 的写法，不 import 它）；`class OverviewService`：`__init__(self, *, agenda: Callable[[], AgendaApi], governance: Callable[[], GovernanceApi], commissions: Callable[[], CommissionApi], notifications: NotificationProjection | None, notifications_limit: int = 20)`；`async overview(self, scope: Scope) -> dict[str, Any]`（形状按 `spec/experience/v1/overview.schema.json`）。

通知投影：Posted → 建 `{notification_id, kind, title, ref, at, read: False, merged_count: 0}`（已存在则不动，幂等）；Merged → 改 `merged_count`、`at`；Read → 逐个置 `read: True`（没有的 id 跳过）。只读 payload 里用到的键，不按 L11 模型校验（L11 的模型在它自己的 `events.py`）。
概览：四块各自 `try`，任一块抛错记 `logger.exception`（不含内容）、该块给空列表并列进 `unavailable`；`unavailable` 为空时不出现。今天：日程（`kind="event"`、`due_at=start`）、提醒（`reminder`、`at`）、到期待办（`todo`、`due`）、到期承诺（`commitment`、`due_at`）；项 `id = f"{kind}:{ref}"`。等我：待定决定（`decision`）+ 卡住且 `blocker_needs_owner` 的委托（`commission_blocked`，标题 `short(f"{brief}：{needs_from_owner}")`）。在办：其余未关委托（`commission`，`due_at` 取 `last_step.expect_by`）。没有 `due_at` 的项不带这个键。`notifications is None` 时通知块进 `unavailable`。

- [ ] **Step 1: 写测试（先红）**

`conftest.py`：夹具 `notify_events`——`notify.*` 三种类型已登记（L11 合入后）就用现成的；没登记时用 `monkeypatch.setitem(registry._REGISTRY, name, 镜像模型)` 临时登记（镜像模型字段照 L11 设计稿第 4 节、`extra="forbid"`），用例结束自动撤掉，不与 L11 的登记相撞。

`test_overview.py`（验收 13）：
- `test_four_blocks_from_their_sources`：开着的委托在「在办」；卡住且要主人补信息的在「等我」；`FakeGovernance.add_decision` 的在「等我」；`FakeAgenda` 当天的日程、待办在「今天」；追加 `notify.NotificationPosted` 并经分发器送给投影后在「通知」；整体过 `jsonschema`。
- `test_agenda_failure_isolated`：`AgendaApi.today` 抛 `RuntimeError` → 其余三块照常，`unavailable == ["today"]`。
- `test_notifications_unread_first_max_20`：25 条、其中 5 条已读 → 20 条，前 20 条都是未读（20 条未读）。
- `test_merged_and_read_update_projection`、`test_projection_idempotent_on_redelivery`。
- `test_titles_truncated_to_80`。
- `test_overview_owner_scoped`。

- [ ] **Step 2–4: 跑红 → 实现 → 跑绿**

- [ ] **Step 5: 提交**：`L3 概览：今天、等我、在办、通知四块各取各的，取不到的列进 unavailable`

---

### Task 9: 配置段与组合根接线

**Files:**
- Modify: `server/kernel/config_sections/events.py`、`server/composition/events.py`
- Test: `tests/server/events/l3_fakes.py`（不是测试文件：组合模块）、`tests/server/events/test_composition.py`

**Interfaces:**
- Consumes: Task 1–8 的全部类；`Composer`（`require`、`provide`、`add_resource`、`add_worker`、`on_event`、`register_command`、`register_query`、`config_section`）；`tests.fakes.composition.wire`。
- Produces:
  - `EventsSection` 字段（都带默认值）：`dispatcher_max_parallel: int = 16`、`dispatcher_reconcile_seconds: float = 30.0`、`dispatcher_page_size: int = 200`、`scheduler_tick_seconds: float = 1.0`、`presence_grace_seconds: float = 60.0`、`stream_idle_poll_seconds: float = 5.0`、`stream_gap_grace_seconds: float = 10.0`、`stage_recent: int = 200`、`overview_notifications_limit: int = 20`（数值都 `gt=0`）。
  - `compose(composer)`：`require` `Storage`、`EventReader`、`ScopeIssuer`、`AgendaApi`、`GovernanceApi`、`OwnerProfiles`、`UndoRegistry`；`provide(PresenceTracker, StreamPresence(now=utc_now, ...))`；资源（按此顺序）`events.dispatcher` → `EventHandlerRegistry`、`events.stream` → `EventSubscriber`、`workflow.scheduler` → `Scheduler`、`steward.commission` → `CommissionApi`（工厂里 `Lazy.get()` 取已打开的存储，退出时 `aclose()`/`close()`）；工作者 `events.dispatcher`（`dispatcher.run()`）、`workflow.scheduler`（`scheduler.run()`）；`on_event("workflow.TimerFired", OverdueHandler, OVERDUE_HANDLER)`；`notify.*` 三种类型都已登记时 `on_event(t, projection, NOTIFICATIONS_HANDLER)`，否则不订阅、记一条 WARNING，并给 `OverviewService(notifications=None)`（通知块报 `unavailable`）；登记 Task 6 的命令与查询；查询 `experience.overview`（`OverviewParams()` → `OverviewService.overview`）、`experience.stage`（`StageParams(after_seq: int | None = Field(None, ge=0))` → `StageService.stage`）。

- [ ] **Step 1: 写测试（先红）**

`l3_fakes.py`：`compose(composer)` = `wire(composer, without={EventSubscriber, EventHandlerRegistry, PresenceTracker, Scheduler, CommissionApi})`。

`test_composition.py`（`ServerConfig` 开关开、`test_auth` 开）：
- `test_events_module_composes_and_runs`：`compose_all(config, modules=["tests.server.events.l3_fakes", "server.composition.events"])`；`async with composer.run()`：五个端口都是本线的类；经 `CommissionApi` 开一件委托，1 秒内 `EventSubscriber` 流上收到 `steward.CommissionOpened`；`CommandBus.query(scope, "experience.overview", {})` 的「在办」里有它；`run()` 退出后工作者都已停。
- `test_without_notify_types_overview_marks_notifications_unavailable`（`notify.*` 未登记时；已登记时 `pytest.skip` 写明原因）。
- `test_section_defaults_and_rejects_unknown_keys`。
- 另跑现有 `tests/server/test_v1_wiring.py`（真组合模块 + 补齐模块必须收尾成功）。

- [ ] **Step 2–4: 跑红 → 实现 → 跑绿**（加跑 `tests/server/test_v1_wiring.py tests/server/test_v1_composition.py tests/server/test_v1_lifecycle.py`）

- [ ] **Step 5: 提交**：`L3 接线：分发器、事件流、定时、委托作为资源交给组合根，工作者随第一版启动`

---

### Task 10: `/v2/stream`、`/v2/overview`、`/v2/stage`

**Files:**
- Create: `server/api/v2/stream.py`、`server/api/v2/overview.py`
- Test: `tests/server/events/asgi_stream.py`（ASGI 流式驱动，非测试文件）、`tests/server/events/test_http.py`

**Interfaces:**
- Consumes: `require_scope`、`composer_of`；端口 `EventSubscriber`、`PresenceTracker`、`OwnerProfiles`、`CommandBus`；`stage_event`、`stage_locale`（`server.contexts.experience.stage.mapping`）；`frame`、`KEEPALIVE_SECONDS`（`server/api/sse.py`）。
- Produces:
  - `stream.py`：`router(composer) -> APIRouter`，`GET /stream`（查询 `after_seq: int = 0`，`ge=0`、`le=2**63−1`；请求头 `Last-Event-ID` 须是非负整数，否则 `InvalidRequestError` → 400）；`def envelope_json(envelope: EventEnvelope, *, locale: str) -> dict[str, Any]`（`event_id, seq, type, actor{kind,id}, at, commission_id, causation_id, payload, trust, stage`）；`async def event_frames(request: Request, scope: Scope, *, subscriber: EventSubscriber, presence: PresenceTracker, after_seq: int, locale: str, keepalive: float = KEEPALIVE_SECONDS) -> AsyncIterator[bytes]`。
  - `overview.py`：`router(composer) -> APIRouter`，`GET /overview` → `bus.query(scope, "experience.overview", {})`；`GET /stage?after_seq=` → `bus.query(scope, "experience.stage", {"after_seq": ...})`，返回 `{"events": [...], "last_seq": n}`。

流：起点 `max(after_seq, Last-Event-ID)`；每条事件一帧 `frame(type, envelope_json(...), event_id=str(seq))`；从订阅里取下一条带 `keepalive` 超时，超时发 `b": keepalive\n\n"` 并**重新认证**（`await require_scope(request)`，抛 `AuthenticationError` 或主人变了就结束）；`request.is_disconnected()` 为真就结束；开流时 `presence.connect(owner_id, now)`，`finally` 里 `disconnect` 并 `aclose()` 订阅。响应头 `Cache-Control: no-cache`、`X-Accel-Buffering: no`。

- [ ] **Step 1: 写测试（先红）**

`asgi_stream.py`：`async def open_stream(app, path, headers) -> StreamHandle`——直接以 ASGI 调用应用：`receive` 先给 `http.request`（空体），然后等一个 `asyncio.Event` 才给 `http.disconnect`；`send` 把 body 块放进队列；`StreamHandle.next_frame(timeout=1.0) -> dict | None`（解析 `id`/`event`/`data`，跳过注释行）、`status`、`close()`（置位断开并等应用任务结束）。（`httpx.ASGITransport` 会等整个响应体，流式接口不能用它。）

`test_http.py`（应用：`create_app(world.platform, composer=compose_all(config, modules=["tests.server.events.l3_fakes", "server.composition.events"]))`，测试里 `async with composer.run()`）：
- `test_stream_replay_reconnect_live`（验收 5）：主人 A 先 20 条；`after_seq=10` 连上，前 5 帧 id 为 11–15，断开；带 `Last-Event-ID: 15` 重连，下一帧 id 16，接着到 20 不重不缺；再提交一条，1 秒内收到 21；帧的 `data` 里 `seq`、`type`、`trust`、`stage` 键都在。
- `test_stream_isolation`（验收 6）：B 用 `after_seq=0`、`Last-Event-ID: 0`、`after_seq=5` 连上，收不到 A 的任何一帧（1 秒内没有帧）；`/v2/overview`、`/v2/stage` 用 B 读不到 A 的委托与事件。
- `test_bad_cursor_is_400`：`after_seq=-1`、`after_seq=abc`、`Last-Event-ID: x`、`Last-Event-ID: -3` → 400。
- `test_presence_online_while_streaming`：流开着时 `PresenceTracker.online(A)` 为真。
- `test_overview_and_stage_http`：开一件委托（以管家作用域 `scope.as_actor(Actor("butler", "butler"))`），`/v2/overview` 的 `in_progress` 有它，`/v2/stage` 有一条 `event_ref` 指向 `CommissionOpened`；无登录 401。
- `test_disabled_is_404`：开关关着 `/v2/stream`、`/v2/overview` 404。

- [ ] **Step 2–4: 跑红 → 实现 → 跑绿**

- [ ] **Step 5: 提交**：`L3 接口：/v2/stream 事件流（SSE，断点续传、逐轮重认证）与 /v2/overview、/v2/stage`

---

### Task 11: 文档与收尾

**Files:**
- Create: `docs/architecture/events-and-commission.md`
- Modify: `docs/architecture/README.md`（索引加一行）、`docs/architecture/http-api.md`（`/v2/stream`、`/v2/overview`、`/v2/stage` 一节）、`docs/guides/operations.md`（「第一版配置」里 `v1.events` 小节，逐字段写默认值与含义）、`docs/superpowers/specs/2026-11-30-v1-l03-events-commission.md`（第 8 节末尾「契约变更请求（第 1 波）」，没有就写「无」，并记下本线定下的取舍：同时刻定时的顺序、新类型补发、在线宽限与契约适配、通知依赖 L11 的事件登记、委托转换表以 W0b 为准）

- [ ] **Step 1: 写架构文档**：五个机制（定时、分发、事件流、在线、委托）与两份投影各一节，写现状（文件、集合、事件、配置、已知限制：单实例、全部定时装内存、对账每 30 秒遍历全部主人、处理器卡死会占一个并发位），不写与产品目标相反的定位。

- [ ] **Step 2: 跑完成定义**（命令照 lane 约定：全量默认测试后台跑、Postgres 标记测试沙盒外、ruff、mypy、boundaries ≤ 3/389），有红先查是否与本线相关并修掉。

- [ ] **Step 3: 提交**：`L3 文档：事件骨干与委托的架构说明、/v2 接口与 v1.events 配置`
