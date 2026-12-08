# 第一版事务

主人自己地盘里的事务：事项、待办、日程、提醒、承诺，外加邀请草稿。设计见 [L4 事务](../superpowers/specs/2026-11-30-v1-l04-agenda.md)，契约见 [W0b 第 7.7 节](../superpowers/specs/2026-11-30-w0-contracts.md#77-各上下文的-apipy)。只在第一版开着（`v1.enabled`）时接上；旧的 `/v1` 工作台、提醒与后台安排（`server/contexts/agenda/{workspace,reminders,task_triggers}`）照常服务旧路径，新路径不用它们。

## 分层

| 位置 | 做什么 |
| --- | --- |
| `server/contexts/agenda/domain/` | 纯规则：记录（`records.py`，往返 JSON）、撞车（`conflicts.py`）、时间（`timing.py`：主人当地的一天、同步退避、重复提醒、承诺到点）、参与人（`participants.py`：谁算主人自己） |
| `server/contexts/agenda/events.py` | 事件类型：`agenda.TodoCreated` 等，载荷只放标识、标题摘要（≤ 80 字）、时间与来源 |
| `server/contexts/agenda/application/` | 用端口组装：存储助手、来源网关、读模型、命令、查询、到点处理、`AgendaService` |
| `server/composition/agenda.py` | 交出 `AgendaApi`，登记命令、查询与到点处理器 |

用到的端口：`Storage`、`CommandBus`、`UndoRegistry`、`Scheduler`、`Notifier`、`SourceDirectory`、`OwnerProfiles`、`ScopeIssuer`，经值对象 `AgendaPorts` 交给各处；组合模块在第一次用时才取（命令总线收尾时才造）。

## 存储

全部是通用文档：`agenda.matter`、`agenda.todo`、`agenda.event`、`agenda.reminder`、`agenda.commitment`、`agenda.invitation`、`agenda.link`。本地 id 是前缀加 ULID（`td_`、`ev_`、`rm_`、`mt_`、`cm_`、`iv_`）；写进外部正本的条目引用是 `ext:<source_id>:<external_id>`，本地只留一份同 id 的链接文档（事项归属、占位草稿、写进去之前的本地 id，以及描述与日程时区——来源交回的条目不带这两样，合并视图从链接里给出）。时间一律存 UTC ISO 字符串。每份文档带标签：主人说的 `trust="owner"`，由外来内容引出的新建 `trust="external"`（列表里每条带 `trust`，界面标「来自外部，待核实」）。删除是真删，恢复靠撤回记录里的快照。

## 以哪一家为准

- 新建待办、日程：`SourceDirectory.primary` 为空只存本地；有正本就限时（`v1.agenda.source_write_timeout_seconds`，缺省 10 秒）写进去，参与人只传主人自己。
- 写不进去（来源报写失败、要重新授权、超时、已断开）：整份存本地 `sync="pending_push"`，同一事务发 `agenda.SyncFailed`；先排重试定时器 `agenda.sync:<id>`，按 1 分、5 分、30 分、2 时、6 时退避，之后每天一次；提交后经 `Notifier` 告诉主人「先记在玄圃这边了」（`kind="result"`、`proactive=False`，不占每天三次）。到点的重试经命令总线派发 `agenda.retry_sync`（写第三方也过闸、留痕）；写进去后同一事务删本地、存链接、发 `agenda.SyncRecovered`，旧的本地 id 仍认得。重试中途主人改了内容，写进去的是改过的。超时记成 `last_error_code="timeout"`：来源那边可能其实已经建好了。新建一律带 `client_id`（本地 id，重试时不变）、主人写的描述（`notes`）与时区（日程没写取主人资料里的）；来源声明按 `client_id` 去重（`dedupes_client_id`，飞书两家、Google 日历）时，重试带同一个 `client_id` 再建，来源交回已有的那条（那边被改过也认得出）；不去重的（Google Tasks）先在正本里按内容找（与交过去的任一版一样——待办按标题与截止，日程按标题与起止——且还没被别的链接认领），找到就认领、不再新建。本地文档记着等写进正本期间交给过来源的每一版内容指纹（`sent`，最多 20 版）：认领到的那一份与本地不一样时，它还是交过去的某一版（正本那边没人动过、主人在玄圃改过）才按本地补写一次，补写带条目的标签（到点的重试在系统作用域里跑，不带标签会被当外部内容按 R1 拦下）；不是（主人在原处改过）就以正本为准、不补写，描述、时区、事项归属照样记在链接上。重试被闸门拦下时不再自动排：命令本身没过闸，告诉主人去「更多」里手动再写一次；写正本（建或补写）没过闸（如外来内容引出的那条要补写，R1 不放行修改），本地那份留着记 `last_error_code="gate_denied"`、取消定时器、发 `agenda.SyncFailed`，命令交回不办（`refused="gate_denied"`），告诉主人自动重试停了、请到原处核对。
- 读：本地文档加每一家已连来源（各限时 `source_read_timeout_seconds`，缺省 3 秒），按引用去重、补上链接里的事项归属；某一家读不到时照样返回其余的，并在 `unavailable_sources` 里写明。
- 改、删外部条目：外部日程有别的参与人或组织者不是主人、外部待办不只派给主人的，一律不调来源（日程改期时拟一份改期草稿）；写不进去就这次不办，不存本地。

## 不动别人

`agenda.create_event` 带了主人以外的参与人（「我」、主人的邮箱与显示名都算主人自己）：不建这条，改建一条只有主人的占位日程「（待约）……」并拟一份邀请草稿，结果里说「邀请拟好了，请你自己发」。删占位日程时草稿一并标为丢弃，恢复占位时草稿改回 `drafted`。

## 撞车

`domain/conflicts.py`：日程按（开始，引用）排序后两两比较，后一条开始早于前一条结束是 `overlap`，否则间隔不足阈值（`v1.agenda.tight_gap_minutes`，缺省 30 分钟，首尾相接也算）是 `tight`，间隔按分钟向下取整。全天的与主人标为空闲的不算。新建、修改日程时，结果的 `data.conflicts` 与 `agenda.EventScheduled/EventUpdated` 带上牵涉这条的撞车（在前后各多一天的合并日程里算）；怎么跟主人说由管家定。

## 到点

到点处理器 `agenda.timers` 订阅 `workflow.TimerFired`，只管三个 topic：

| topic | 做什么 |
| --- | --- |
| `agenda.reminder` | 送一条 `kind="reminder"`、`urgency="interrupt"`、`proactive=False` 的通知，迟到超过 60 秒正文写「迟了 N 分钟」；一次性的标 `fired`，重复的按当地墙上时钟排下一次（跨夏令时不变），错过多次只补一次 |
| `agenda.commitment` | 承诺还开着就发 `agenda.CommitmentDue`（主人答应别人的到期前 24 小时与到期时各一次，别人答应主人的到期时一次）；提醒主人还是跟进由管家定 |
| `agenda.sync` | 派发 `agenda.retry_sync`（见上） |

## 命令与查询

全部 `OWNER_DOMAIN`，都有表单，成功的新建、修改、删除都交回 30 天的撤回句柄；命令名与入参跟 `AgendaApi` 的方法同名同参（待办截止 `due`，提醒 `at`、`text`；参与人既收逗号分隔的文字也收列表），成功时 `data["id"]` 是条目的引用。

| 栏 | 命令 | 撤回时调 |
| --- | --- | --- |
| 待办 | `agenda.create_todo`、`update_todo`、`complete_todo`、`reopen_todo`、`delete_todo`、`retry_sync` | 删 / 旧值 / 重开 / 完成 / `restore_item` / 删 |
| 日程 | `agenda.create_event`、`update_event`、`delete_event`、`draft_invitation`、`discard_invitation` | 删 / 旧值 / `restore_item` / 丢弃 / `restore_item` |
| 提醒 | `agenda.set_reminder`、`update_reminder`、`cancel_reminder` | 取消 / 旧值 / `restore_item` |
| 事项 | `agenda.create_matter`、`update_matter`、`archive_matter`、`delete_matter`、`record_commitment`、`update_commitment`、`close_commitment`、`delete_commitment`、`restore_item` | 归档 / 旧值 / 回到原状态 / `restore_item` / 删 / 旧值 / `restore_item` / `restore_item` / 对应的删 |

查询（各栏的 `list_query`）：`agenda.list_todos`、`list_events`、`list_reminders`、`list_matters`、`list_commitments`、`list_invitations`、`today`、`conflicts`、`sync_status`（各列表项均返回 `trust` 与完整 `label`）。

`AgendaApi` 交回的 `Todo`、`CalendarEvent`、`CommitmentDue` 带 `label`：本地条目是文档上存着的标签，外部条目是来源条目的标签（合并视图 `EventView`、`TodoView` 带着它，命令与查询结果的 JSON 里是 `label: {compartment, trust, sensitivity}`）；管家据此给撞车、晨报里的标题定标签。

`AgendaService` 的写方法经命令总线：主人本人调不传来源；别的执行者调 `create_*`、`set_reminder` 时按标签定来源（含外部内容为 `external_derived`，否则 `butler_drafted`）。`update_todo`、`update_event`、`complete_todo` 收关键字参数 `labels`、`origin`（第 2 波 I1，B2），原样交给命令总线：没给 `origin` 的非主人调用按标签定来源（没给或给了空标签与命令总线一样按含外部内容算，记 `external_derived`）；没给 `labels` 时命令总线按含外部内容算。非主人报 `origin=owner_said` 直接抛 `PermissionDeniedError`、不派发——「主人说的」经 `AgendaApi` 只有主人本人能报（命令总线本身不拦：管家逐字转述主人原话、撤回登记处代主人派发反向命令时合法地以非主人身份报 `owner_said`）。外部内容引出的修改（`change="modify"`）被闸门 R1 拒。

改、删外部日程前按外部 id 取那一条（`CalendarSource.get_event`，多远的都取得到），看有没有别人参与；外部待办在这一家的全部待办里按 id 找。改外部日程、待办的描述也写进来源（`notes`），同时记在链接上；外部日程起止都改时带上时区（链接上的，没有取主人的）。

## 恢复与闸门

`agenda.restore_item` 会覆盖同一个 id 上已有的条目，所以声明 `change="modify"`：外来内容引出的恢复被闸门按 R1 拒，撤回由主人本人发起照常放行。快照里的同步字段不作数：恢复的本地待办、日程先当只在本地；快照说它在等写进正本、且现在连着正本，就按当前正本重排重试（不是快照里写的那一家）。其余命令里声明 `change="create"` 的都只建新 id（存储按「新建」写，已存在就报版本冲突），不会覆盖已有条目；`agenda.retry_sync` 只把一条本地条目原样写进它在等的正本，内容不变，所以外来内容引出的那条也能到点重试。

## 已知缺口

- 不按 `client_id` 去重的来源（Google Tasks）：写超时之后只能按内容认领，内容恰好一样的两条、或认领前主人在来源那边改过，仍可能多一份或认错。
- 两边都改过（主人在玄圃改了、也在来源那边改了）：以正本为准，玄圃这边等写进期间的修改不再写过去（描述、事项归属除外，它们记在链接上）。
- 来源交回的条目不带描述：读外部条目时描述只取玄圃链接上的，主人在飞书、Google 那边改的描述看不到。
- 外部待办的截止清不掉；外部日程只改标题、起止与描述，不改参与人。
- 恢复外部条目是在当前正本重建一条（新的外部引用），不是复原原来那条。
- 提醒到点先送通知再改文档：处理中途失败会重送一次（宁重不漏）。
- 合并视图每次都去各来源读（每家 3 秒），没有缓存与本地镜像；本地日程先按开始时间从存储取再在内存里过滤，历史很多时会慢。
- `create_*` 不给 `label` 时缺省是主人标签；`update_*`、`complete_todo` 不给 `labels` 时非主人调用按含外部内容算（宁可多拒）。
- 不核对 `matter_id` 指向的事项是否存在。

## 测试

`tests/server/agenda/`（夹具 `harness.py`：一整套假端口与假时钟；`test_source_additions.py` 验 `client_id`、描述、时区、`get_event` 与带来历的修改）与 `tests/contracts/test_agenda_real.py`（真实现跑 `AgendaContract`）。
