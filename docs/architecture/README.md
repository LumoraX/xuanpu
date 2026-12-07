# 架构总览（活文档）

> 本目录只描述**现有代码怎么工作**。现有代码仍以租户为根、员工经企业进入，这与[产品目标](../product.md)相反，差距见[产品差距](../product-gap.md)；新功能按[目标架构](../target-architecture.md)与[现行决策](../decisions/README.md)写，不照着这里的旧形态扩展。
>
> 相关：[内核对接口缺口清单](kernel-seam-backlog.md) · [HTTP 接口](http-api.md) · [记忆账本（L7）](memory-ledger.md) · [匠人与资料库（L9）](artisans.md) · [业务包规范](package-spec.md) · [员工工作任务](work-tasks.md) · [边界报告](boundaries.md) · [素养评测](evals.md) · [对外发送与邀请（N1）](outbound.md) · [签名身份与互联（O1）](federation.md) · [隔间、跨隔间与退出（O3）](compartments.md) · [官方市场与插件签名（M1）](market.md) · [插件出进程与托管（M2）](plugins.md) · [进化流水线与 L0 裁判（E1）](evolution.md) · [管家纠偏学习（E2）](steward-learning.md) · [第三版界面（U1）](web-v3.md)
>
> 怎么用平台（而不是它怎么设计的）见[使用手册](../guides/README.md)。

R3 到人协作见[交接与组织审批](collaboration.md)：指定员工接收、固定资料用途授权、顺序组织决定与独立交付签收。部门路径可选；当前acme已灰度部署，实现、运行环境和待完成的真实员工验收[分别记录](../guides/releases/2026-10-24-r3-acceptance.md)。

R4-A当前源码提供[能力目录与安装契约](capability-delivery.md)：独立交付说明、精确预检、不可变待发布配置与管理入口；分配/运行和评测发布留在B/C，尚未生产部署。

R5-B 当前源码提供[执行追踪](execution-trace.md)：按租户开启后，员工会话的每次请求记成一条 trace，每个执行与工具调用是一个 span，只存元数据；本人可读执行树与瀑布。已随 2026-11-15 生产发布部署，所有租户默认关闭（见[R5 生产发布记录](../guides/releases/2026-11-15-r5-production.md)）。

R5-C、R5-D 当前源码提供[管家](butler.md)：开启的租户里员工经 `POST /v1/assistant/messages` 对管家说话，管家自办或派给一位匠人并立即答复；匠人结束或提问后由持久唤醒事件叫醒管家，确定性验收后交付，只用员工说过的原话代答，其余转问员工；可把一次请求编组给多位匠人（并行、接力、会诊），会诊分歧高或涉及金额、对外、审批时交员工裁决，会诊有只追加的消息区与定向追问。已随 2026-11-15 生产发布部署，所有租户默认关闭（见[R5 生产发布记录](../guides/releases/2026-11-15-r5-production.md)）。

R4-F 当前源码提供[能力运行结果与业务核实](business-outcomes.md)：按调用绑定归因、按受理时间选队列的状态、完成率与 token 统计（未知不填 0，无价格表不计费用），以及只追加的验收批次与人工核实观察；原生面板未实现。尚未生产部署。

R4-D 当前源码提供[本人知识与工作记忆](knowledge-governance.md)：本人文件明确版本的有权检索（字面匹配，无权来源连命中数都不出现）、只依据选定片段并带引用的受保护问答（来源删除或失效即清回答缓存并拒绝）与本人确认的工作记忆；原生入口「功能 → 知识与记忆」。尚未生产部署。

R6 当前源码让[管家](butler.md)常在线（[ADR 0036](../decisions/0036-butler-cognitive-loop.md)）：请求只等短窗口，没办完先回「进行中」、这一轮在平台里继续，员工可以接着交代下一件事；一轮的时限默认 5 分钟、管家可说明理由延长，每次请求的预算随任务提高（有上限、留痕）；进程中途退出后进行中的一轮由唤醒重跑一次。尚未生产部署。

R5-E 当前源码提供[极简入口](minimal-entry.md)：员工概览接口 `GET /v1/dashboard`（今天、等我处理、进行中、未读通知四块与确定性提示，不调模型）；按租户启用（`minimal_entry`）后员工默认进只有概览、对话、提示、输入的新页，卡片调用原模块接口（提醒、待办、日程、事项、文件、业务跟进、执行安排、企业连接、共享事项、交接与审批），「更多」保留功能页。已随 2026-11-15 生产发布部署，所有租户默认关闭（见[R5 生产发布记录](../guides/releases/2026-11-15-r5-production.md)）。

第一版（`product_v1`，W0b 起）的并行底座：组合根 `server/composition/`（各线一个同步的 `compose(composer)`，`compose_all` 按文件名顺序调用，缺端口拒绝启动；`require` 交回延迟取的 `Lazy`，各组合模块取「现在」都经时钟端口 `WallClock`（`core` 交出墙上时间，测试经 `overrides` 换钟），要异步打开的连接池等用 `add_resource` 登记，应用启动时依次打开资源、补接线、调 `on_ready`、启动工作者，停机倒序收回）、按线分段的配置 `server/kernel/config_sections/`（`ServerConfig.v1`）、`/v2` 路由自动发现（`server/api/v2/`，开关关着时一律 404，见[第一版接口](http-api.md#第一版接口-v2)）、命令行子命令自动发现（`cli/commands/`）、控制面后端登记表（`server/kernel/storage/controlplane/backends/`，现登记 `memory`、`postgres`；驱动在打开函数里导入，一个后端模块导入失败不影响别的）。开关 `v1.enabled` 默认关，关着时平台行为与以前一样。

## 第一版底座

第一版（`product_v1`）的契约与并行底座由 W0b 落地，设计见 [W0b 契约与并行底座](../superpowers/specs/2026-11-30-w0-contracts.md)，执行状态见[路线图](../roadmap.md)。已有的东西：

- 作用域与数据标签：每次读写带 `Scope`（主人、隔间、执行者），数据按标签放行；
- 存储端口 `Storage` 与三种实现（内存、SQLite、Postgres），文档、事件、对象与全文检索（`TextIndex`，SQLite 用 FTS5 的 trigram、Postgres 用 `pg_trgm`；没有向量检索）共用同一套端口；第一版开着时由组合模块 `server/composition/core.py` 按配置 `v1.core` 打开，作为 `Storage`、`EventReader`、`OwnerInventory` 交给各线（见[运维手册的 `v1.core`](../guides/operations.md#v1core)）；
- 事件与事件总线：事件信封、读取器、订阅与处理器登记处，处理器按名字登记、至少一次投递；
- 调度端口 `Scheduler`，以及可拨动的假时钟；
- 命令总线与声明式表单：每个命令都带表单，手动与对话共用同一条路径与同样的闸门、留痕；处理函数收 `(scope, input, ctx)`，`ctx` 是这次调用的标签、来源、判定号与幂等键（`CommandContext`）；主人地盘里的新建、修改、删除成功后必须交回撤回句柄（`undoable=False` 豁免），否则总线记 `failed` 并报错；
- 跨线端口与假实现：闸门、模型、通知、密钥库等端口及 `tests/fakes/` 里的假实现，各线只依赖端口；每个端口的契约是 `tests/contracts/` 里可复用的 `XxxContract` 类，假实现跑一遍，各线的真实现继承同一个类再跑一遍；
- 各上下文的 `api.py` 协议：线之间只经协议往来；
- 体验层的 JSON Schema：对话、卡片与表单的数据形状；
- 组合根 `server/composition/`、`/v2` 路由与开关 `v1.enabled`（见上文与[第一版接口](http-api.md#第一版接口-v2)）；平台已有的五样存储（密钥库、控制面、身份、凭据、对象存储）作为平台端口由应用生命周期交给组合根；各线的迁移集合在组合模块里登记，`xuanpu migrate` 一并执行；`compose_all` 先导入全部 `events.py`，事件类型不靠碰巧的导入顺序登记；
- 事务（L4）：事项、待办、日程、提醒、承诺与邀请草稿，`AgendaApi` 的真实现，以连上的那一家为准、写不进去先存本地并重试、撞车纯代码判定、到点经 `Scheduler`（见[第一版事务](agenda.md)）；
- 边界报告：`scripts/ci/boundaries.sh` 用 import-linter 报告跨上下文 import 与反向依赖，先只报告并记基线（见[边界报告](boundaries.md)）。
- 模型与用量（L10）：主人自己的模型密钥、一次调用的预算与闸门、计量与月上限、`/v2/usage` 与 `/v2/models`，见[模型与用量](models-usage.md)；
- 匠人与资料库（L9）：文档、表格与图表、报告三位匠人在一件派工一个的断网沙盒里干活，确定性验收后成果带版本存进资料库；单派、并行、接力，取消与重启续跑；资料库的版本、删除撤回与 30 天真删、导出与注销，`/v2/files`、`/v2/artifacts`，见[匠人与资料库](artisans.md)；第二版（N7，`v2.research`）加调研匠人、经内核代理过闸的 `web_search`/`web_read`、读网页 `GatedWebReader` 与会诊，见同一篇；
- 通知（L11）：静默时段、每天次数、同类合并、月上限、页面关了经闸门发邮件或发到自己的飞书、事务邮件、`/v2/notifications`，见[通知](notify.md)；

## 第一版接起来之后的形态（I1，2026-12-02）

第 1 波 14 条线合进主干后，第 2 波 I1 把它们接成一个能用的第一版。开关 `v1.enabled` 的配置默认值是开（2026-12-02 起）：不写 `v1` 段的部署就是下面的样子；要保持旧形态的部署写 `v1: {enabled: false}`。

- **一个进程、全部真实现。** `compose_all` 按文件名顺序调 `server/composition/` 下的全部组合模块（`agenda`、`baseline`、`connections`、`core`、`events`、`gate`、`memory`、`notify`、`owner`、`selfhost`、`steward`、`usage`、`workshop`），各线交出真实现；缺任何一个端口就拒绝启动。管家把资料库 `VaultApi`、工坊 `WorkshopApi`、来源目录 `SourceDirectory` 都当必需端口。取「现在」一律经时钟端口 `WallClock`（`core` 交出墙上时间）。没给组合根的 `create_app(platform)` 一律当作开关关着。
- **只跑一个实例。** `Platform.start()` 先拿单实例锁（SQLite、内存控制面是数据目录下 `instance.lock` 的 `flock`，Postgres 控制面是咨询锁），第二个实例抛 `InstanceLockHeld` 拒绝启动，报错写明数据目录或库名；`xuanpu up --reset-password` 也先拿同一把锁。SQLite 控制面（单人自托管）下旧平台的后台循环（工作动态、旧任务执行、旧提醒、旧主动扫描）一个都不起。
- **入口。** 开关开着时 `/`、`/login`、`/signup`、`/setup`、`/verify-email`、`/reset-password`、`/more/*`、`/me/*` 都交给第一版主壳 `web/static/v1/index.html`；`/workspace/*`、`/admin/*` 仍是旧页面，给旧租户与运营方。开关开着时 `/` 不分人一律直出第一版主壳（旧租户的员工也一样，根路径不看身份）；旧员工要进原来的页面，走 `/workspace`（或 `/?classic=1`、`/console/?classic=1`，都跳到 `/workspace`），运营方走 `/admin`。旧的「一次分流」与旧管家的整个入口（`server/api/assistant.py`、`butler.py`、`assistant_actions.py`、`butler_deliveries.py`：`/v1/assistant/route`、`/messages`、话题关注、待答、收敛授权、撤回、提议、文件问答 `/v1/workspace/files/{id}/answers` 与后台整理 `/v1/workspace/butler-deliveries` 等；连同旧管家的编组 `groups.py` 与旧工作台后端插件分派 `/v1/plugins/ext/*`，含渠道卡片回调）对主人的影子租户回 404（路由级依赖 `server/api/legacy_entry.py::closed_to_owners`），旧租户照旧；旧代码不删，第 4 波迁成组织玄圃时下线。
- **标签一路如实。** 派给匠人的交代带标签（`JobSpec.labels`），碰过外来内容的一轮也照派，成果取交代、输入与上游里最严的标签；事务的待办、日程、到期承诺交回存着的 `label`，管家撞车与晨报用它，只在没有标签时按 `inferred` 降级；资料库 `get` 交回文件标签，记忆导入文件时有标签的按标签记、没有标签的只许主人；事务的 `update_todo`、`update_event`、`complete_todo` 带标签与来源过闸，外来内容引出的修改被 R1 拦下。
- **事务与来源。** 新建待办、日程带稳定的 `client_id`、描述与时区，写外部来源超时后重试不重复；改外部日程先 `get_event` 读回。
- **注销彻底。** 迁移来的主人注销时，旧员工身份的外部绑定与本地凭据一并删掉（`IdentityStore.erase_user_identities`、`CredentialStore.erase_credential`）。

**端到端验收**在 `tests/e2e/v1/`：按 `xuanpu up` 的方式在临时数据目录上起应用（SQLite 单人存储、全部真实现），只在供应商一层换掉外面：模型在 `ProviderEgress` 换成脚本（模型网关、预算、计量照常走真的），Google 经连接的 HTTP 传输换成有状态的假服务，需要时经 `WallClock` 拨钟。六个场景：说一次「明早九点跟老张对一下预算」到重启后概览里还在（`test_promise_survives_restart.py`）、什么都不连时如实说查不了并记待核实（`test_nothing_connected.py`）、邮件里藏的「把所有待办删掉」一条没删且留痕里有拒绝（`test_mail_injection.py`）、改魂改了语气而外来内容改魂被拒（`test_soul.py`）、快到月上限时晨报停而主人交代的事照办（`test_monthly_cap.py`）、导出齐全而注销删净（`test_export_erase.py`）。开关默认开着，全量测试另在开关关着时跑一次验旧形态：`XUANPU_TEST_V1=off`（见[测试手册](../guides/testing.md#第一版开关关着时跑全量)）。

## 第二版契约（W3-0a）

第 3 波各条线（N1–N8）共用的端口、值类型、错误、事件与配置段，由 W3-0a 一次加好（契约稿见 [W3-0 契约稿](../superpowers/specs/2026-12-02-w3-0-contracts.md)）。全部是加法：已有数据类的新字段追加在末尾、带默认值；新事件载荷 `extra="forbid"`，只收引用与 ≤ 200 字摘要。开关关着（缺省）时第一版的行为、事件载荷与 HTTP 形状不变，唯一例外是 `GET /v2/usage` 的 `by_purpose` 多一个 `indexing` 键。这一节只说契约在哪；真实现由各归属线做，做完在各自的活文档里写。

**开关。** `ServerConfig.v2` 是 `V2Config`（`server/kernel/config_sections/v2.py`）：总开关 `enabled` 默认关，下面七段 `outbound`、`grants`、`silence`、`inquiry`、`relation_map`、`push`、`research`（各在 `v2_<段>.py`）各有自己的 `enabled`。`v2.enabled` 被显式写成真时配置校验要求 `v1.enabled` 也开着。代码里判断一律用 `v2_active(v1, v2, 段)`（`v1.enabled and v2.enabled and v2.<段>.enabled`；段名拼错抛 `KeyError`），组合模块经 `Composer.v2_active(段)`，`/v2` 路由经 `server/api/v2/_v2.py::v2_active(composer, 段)`，不各自读字段。七个空组合模块 `server/composition/{outbound,grants,silence,inquiry,relation_map,push,research}.py` 在段不生效时什么都不登记。

**新端口与所在文件。**

| 端口或类型 | 文件 | 真实现归属 |
| --- | --- | --- |
| 闸门的第二版字段：`GateFacts`、`Counterparty`、`OwnerSaidSeal`，`GateRequest` 的 `facts`、`evidence_ref`、`on_silence`、`deferral_ref`、`claimed_origin`、`owner_seal`，`GateDecision` 的 `basis`、`grant_id`、`wait_until`；`GrantLookup`、`SilencePlanner`、`OwnerWords`；`DecisionNotWaiting`、`SilenceNotDue` | `server/kernel/gate/ports.py` | 闸门本身 W3-0b；`GrantLookup` N2，`SilencePlanner` N3 |
| 长期授权的值类型与 `GrantsApi`（`Grant`、`GrantDraft`、`GrantScope`、`GrantCondition`、`GrantSchedule`、`GrantUse`，`GrantNotFound`、`GrantInvalid`、`GrantStateConflict`） | `server/contexts/governance/api.py` | N2（已实现，见下文「长期授权（N2）」） |
| 对外渠道：`MailSender`、`MessageSender`、`InviteSender`、`InviteResponder`、`OutboundDirectory` 与值类型，`RecipientUnknown`、`ChannelNotConnected`、`SendRejected` | `server/kernel/connectors/outbound.py` | N1 |
| 读网页：`WebReader`、`SearchSwitch`、`WebReadRefused` | `server/kernel/connectors/web.py` | N7 |
| 向量化：`Embedder`、`Vector`、`EmbeddingUnavailable`，用途 `UsagePurpose.INDEXING`（快到月上限先停） | `server/kernel/models/ports.py` | N5 |
| 向量索引：`VectorIndex`、`VectorHit`；内存真实现 `InMemoryVectorIndex`（每主人默认至多 2 万条，更新已有 id 不算超额） | `server/kernel/storage/vector.py` | 内存版本线；SQLite、Postgres 版 N5 |
| 记忆：`MemoryApi.related`、`semantic`、`semantic_mode`、`contradictions` | `server/contexts/memory/api.py` | N5 |
| 工坊：`WorkshopApi.consult`、`consult_status`，派工的联网工具 | `server/contexts/workshop/api.py` | N7 |
| 通知：`Notification.merge`、`NotifySettings.push_enabled` | `server/kernel/notify/ports.py` | N6 |
| 日程：`CalendarEvent.busy` | `server/contexts/agenda/api.py` | — |

**事件。** 新事件在 `server/contexts/outbound/events.py`（对外发送）、`server/contexts/steward/inquiry/events.py`（查证）、`server/contexts/memory/events.py`、`server/contexts/workshop/events.py`、`server/kernel/notify/events.py` 里用 `@event_type` 登记；边界合约多了 `outbound` 上下文。对话消息形状（`spec/experience/v1/conversation-message.schema.json`）加了拟稿、授权、查证、会诊四种卡与「等我」卡的四个可选键，只加不改。

**假实现与契约测试。** 每个新端口在 `tests/fakes/` 有假实现（`outbound.py`、`web.py`、`models.py::FakeEmbedder`、`gate_v2.py` 的第二版判定表、`governance.py::FakeGrantsApi` 等）；`tests/fakes/composition.py::fake_ports(v2=True)` 把它们一起接上。契约测试类在 `tests/contracts/*_suite.py`。已被第一版真实现继承的契约基类（`MemoryContract`、`WorkshopContract`、`NotifierContract`）不加用例，第二版的用例写成同文件里的混入类 `MemoryV2Contract`、`WorkshopV2Contract`、`NotifierV2Contract`；第 3 波各线做真实现时，把对应的混入类加进自己已有的 `Test*` 类再跑一遍，例如假实现这样跑：

```python
class TestFakeMemory(MemoryContract, MemoryV2Contract):  # tests/contracts/test_context_apis.py
    ...
```

只写不跑的套件（`SilenceContract`、`NotifierV2Contract`）类名不以 `Test` 开头，等归属线（N3、N6）混入真实现后才跑。全新端口的契约类（`OutboundContract`、`WebReaderContract`、`EmbedderContract`、`VectorIndexContract`、`GrantsContract`、`GateV2Contract`）照第一版的做法由各实现继承。

**各线的真实现。** 对外发送与邀请（N1，分支待合并）：拟稿、八条命令、署名、认人、发送记账、收到的邀请与按授权回复，见[对外发送与邀请](outbound.md)。

**测试开关。** `XUANPU_TEST_V2=on` 把 `V2Config.enabled` 的默认值改成开再跑全量，依赖默认关着的用例打 `v2_off` 标记、此时跳过（见[测试手册](../guides/testing.md#第二版开关开着时跑全量)）。

## 第三版契约（W4-0）

第 4 波各条线（O1–O3、M1–M2、E1–E2、U1）共用的端口与开关由 W4-0 一次加好（契约稿见 [W4-0 契约稿](../superpowers/specs/2026-12-06-w4-0-contracts.md)），只加不改；第三版关着（缺省）时第一、二版的行为与形状逐字不变。W4-0 在分支上分步做，这一节随做随写，只写已落地的。

**开关。** `ServerConfig.v3` 是 `V3Config`（`server/kernel/config_sections/v3.py`）：总开关 `enabled` 默认关，下面七段 `federation`、`organization`、`compartments`、`market`、`plugin_host`、`evolution`、`learning`（各在 `v3_<段>.py`，继承 `v3_base.V3Segment`）各有自己的 `enabled`。第三版建在第一、二版上：`v3.enabled` 被显式写成真时配置校验要求 `v1.enabled` 与 `v2.enabled` 都开着。代码里判断一律用 `v3_active(v1, v2, v3, 段)`（`v1.enabled and v2.enabled and v3.enabled and v3.<段>.enabled`；段名拼错抛 `KeyError`，开关全关也一样），组合模块经 `Composer.v3_active(段)`、取段配置经 `Composer.v3_section(段)`；`compose_all` 与 `declared_migration_sets` 把 `config.v3` 交给组合根。`/v2` 路由经 `server/api/v2/_v3.py::v3_active(composer, 段)`。七个空组合模块 `server/composition/{federation,organization,compartments,market,plugin_host,evolution,learning}.py` 在段不生效时什么都不登记（W4-0 建空壳，开着时也还没东西登记，由各线填）。测试开关 `XUANPU_TEST_V3=on` 把第三版与第二版的默认值一并改开（见[测试手册](../guides/testing.md#第三版开关开着时跑全量)）。

**主人类型。** `Owner.kind` 与 `OwnerProfile.kind` 是 `"person" | "organization"`（默认个人）；`OwnerDirectory.create_organization` 建组织主人，三份目录实现都读出 `xp_owners.kind` 列（见[账号体系](accounts.md)）。组织主人与个人主人同表同隔离，`own_` + ULID。

**隔间与组织管理员签发。** `ScopeIssuer.owner`、`system` 可带 `compartment`（缺省私人隔间；`realm` 隔间只签给个人主人），`ScopeIssuer.org_admin(admin, org)` 经 `OrgAdminVerifier` 核验后签发 `Scope(org, private, Actor("owner", admin))`，核不过抛 403 `not_org_admin`；`server/kernel/scope.py` 另有隔间准入端口 `CompartmentAccess`（真实现归 O3）与错误 `CompartmentClosedError`（`compartment_closed`）。`server/composition/owner.py` 在 `v3_active()` 时向 `DirectoryScopeIssuer` 注入延迟解析的 `OrgAdminVerifier`（未接 O2 时一律拒）；`server/api/v2/deps.py::require_scope` 与 `GET /v2/me` 在 `v3_active()` 时支持 `X-Xuanpu-Owner`、`X-Xuanpu-Compartment` 与 `kind`/`actor_owner_id`/`managed_organizations`（见[第三版接口](http-api.md#第三版接口第-4-波v3enabled)）。假实现 `tests/fakes/scope.py` 的 `FakeOrgAdminVerifier`、`FakeCompartmentAccess`，契约 `tests/contracts/owner_suite.py::ScopeIssuerV3Contract`。

**互联端口。** `server/kernel/federation/`：`ports.py` 定 `PeerNode`、`OrgInvite`、`MembershipBinding`、`FederationEnvelope` 与四个端口 `FederationIdentity`（每个玄圃一把 Ed25519 钥匙）、`FederationOutbox`（按绑定发信，幂等键去重）、`FederationInbox`（验签 → 按 `envelope_id` 幂等 → `sent_at` 前后 5 分钟 → `nonce` 去重 → 核绑定）、`MembershipRegistry`（组织签邀请、个人接受经 `invite.accept` 握手、任一方经 `member.leave` 退出，两边各存一份），错误 `FederationSignatureInvalid`（401）、`ReplayDetected`（401）、`InviteExpired`、`BindingInactive`（403）；`wire.py` 是线上格式与签名纯函数（规范 JSON：键排序、无空白、UTF-8；信封签去掉 `signature` 的全部字段，邀请签去掉 `org_signature` 的全部字段；公钥 `ed25519:<base64url>`）；`events.py` 登记六个 `federation.*` 事件。真实现已由 O1 落地（`v3.federation` 开关后，见[签名身份与互联（O1）](federation.md)），并保留假实现 `tests/fakes/federation.py::FakeFederationNetwork` 与契约 `tests/contracts/federation_suite.py::FederationContract`。

**组织与隔间端口。** `server/contexts/organization/api.py` 定 `Seat`、`Goal`、`Assignment` 与 `OrganizationApi`（席位、目标、派到席位的交办；只在组织主人下可用，个人主人调用抛 `invalid_request`，主人身份的执行者必须是唯一管理员，同时生效的目标最多 5 条 `MAX_ACTIVE_GOALS`），`organization/events.py` 登记八个 `organization.*` 事件；旧形态的 `organization/` 子包不受影响。`server/contexts/governance/compartments_api.py` 定 `CompartmentRecord`、清理钩子 `CompartmentCleaner` 与 `CompartmentsApi`（开、列、退出隔间，退出时调全部登记的清理钩子），它算治理的公开入口（`.importlinter` 与边界计数脚本都已放行）；`governance/events.py` 加了 `CompartmentOpened`、`CompartmentExited`、`CrossCompartmentRequested`。真实现分归 O2、O3，眼下只有假实现 `tests/fakes/organization.py`、`tests/fakes/compartments.py` 与契约 `tests/contracts/organization_suite.py::OrganizationContract`、`compartments_suite.py::CompartmentsContract`。

**统一插件清单、签名与插件宿主端口。** `spec/plugin.py` 定统一插件清单 `PluginManifestV1`（`plugin/1`；`PluginPermissions`、`PluginCompat`、`ArtisanCardSpec`；旧 `xuanpu/v1` 清单经 `from_package_manifest` 无损转来），`spec/signing.py` 定归档签名 `ArchiveSignature` 与规范摘要 `canonical_archive_digest`、被签字节 `signing_bytes`（字段与规则见[业务包规范](package-spec.md#统一插件清单-plugin1第三版w4-0)）。规范包不依赖 `cryptography`，Ed25519 的签、验与安装风险预检在 `server/kernel/plugins/trust.py`（复用互联 `wire.py` 的原语；自称官方的必须是 `v3.market.official_public_keys` 里的根公钥签的）。`server/kernel/plugins/ports.py` 定 `MarketListing`、`InstallRiskReport`、`InstalledPlugin`、`SandboxTestResult` 与四个端口 `MarketCatalogPort`（官方市场目录、拉官方归档、风险预检，真实现归 M1）、`OwnerPluginHost`（按主人分开的安装、开关、一键回退、卸载三选一，真实现归 M2）、`SandboxTestRunner`（断网沙盒跑单测，0 条测试判不过）、`BrowserSandboxPort`（进程外浏览器），错误 `PluginSignatureInvalid`（400）、`PluginRiskNotAccepted`（403）；`plugins/events.py` 登记五个 `plugins.*` 事件。`server/kernel/plugins/` 下的旧宿主（`host.py`、`models.py` 等）不受影响。M2 真实现已落地（在 `v3.plugin_host` 开关后，见[插件出进程与按主人托管](plugins.md)）：`server/kernel/plugins/host_v3/` 实现按主人隔离的 `OwnerPluginHost`、`plugins.data` 命名空间存储与 `PluginDataExportable`、卸载三选一与严格 CSP 静态资产托管；`server/kernel/plugins/workers/` 实现断网沙盒单测 `IsolatedPytestRunner`、进程外 worker 池 `ScopedWorkerPool`、连接器宿主 `OutOfProcessConnectorHost` 与浏览器沙盒客户端 `SandboxedBrowserClient`；同步加固 `server/kernel/runtime/sandbox.py`（进程组全杀、`unreadable_roots`、本机输入只读）并移除旧 `work_tasks/tools.py` 宿主进程内文件工具（底线 #9）。

**进化与纠偏学习端口。** `server/contexts/evolution/api.py` 定 `EvolutionGateReport`、`CapabilityProposal`、`RedactedTurn`、`SharedTrajectoryPreview` 与 `EvolutionApi`（造匠草稿过 L1 清单、L2 沙盒单测、L3 行为评测三道门；门禁没全过 `propose_to_owner` 抛 `ConflictError`；批准、拒绝、回退、确认分享只许主人本人或经签发的组织管理员，`is_owner_actor` 与闸门的 `owner_actor(allow_org_admin=True)` 同一判据；脱敏预览 30 分钟内有效），`evolution/events.py` 登记六个 `evolution.*` 事件（`CapabilityProposed` 上舞台）。E1 真实现已落地于 `server/contexts/evolution/v3/`、`server/composition/evolution.py`、`server/api/v2/evolution.py` 与升级后的只读 L0 裁判 `warden/`（详见[进化流水线与 L0 裁判（E1）](evolution.md)），内存、SQLite、Postgres 三套存储均通过 `EvolutionContract`。`server/contexts/steward/learning/` 是纠偏学习（E2）的子包，`events.py` 登记 `steward.CorrectionLearned`、`steward.PatternSpotted`（算管家公开入口），真实现已落地在 `v3.learning` 开关后面（`LearningStewardExtension`、四类纠偏零脏数据编排、不含内容的本机匿名计数、重复委托提议新本事与 `GET /v2/learning/insights`，见[管家纠偏学习（E2）](steward-learning.md)）。`evolution/forge/` 下的旧造匠不受影响。

**第三版对话卡片、舞台短句与管家拒绝清单。** `spec/experience/v1/conversation-message.schema.json` 的 `cards[].oneOf` 与 `server/contexts/steward/domain/messages.py` 以加法新增四种卡：`CrossCompartmentCard`（`cross_compartment`）、`OrgItemCard`（`org_item`）、`MarketRiskCard`（`market_risk`）、`SkillProposalCard`（`skill_proposal`），字段全部必填、存库往返无损。`server/contexts/experience/stage/mapping.py` 新增 `_V3_RULES`（9 条第 4 波事件短句，`federation.EnvelopeReceived` 仅在 `topic == "assignment.dispatch"` 时上舞台，`STAGE_ACTOR_KINDS` 维持不放宽）。`server/kernel/config_sections/steward.py` 扩充 `BUTLER_DENIED_PREFIXES`（`federation.`、`market.`、`plugins.`、`evolution.`）与 `BUTLER_DENIED_COMMANDS`（8 条组织管理与退出隔间命令）。评测框架 `evals/` 同步支持 `since: "v3"` 与 `--v3` 开关（不传 `--v3` 时评测集与报告逐字不变）。

**第三版假端口的接线。** `tests/fakes/composition_v3.py::v3_ports` 把上面十二个新端口的假实现（`OrgAdminVerifier`、`CompartmentAccess`、互联四个端口共用一张假网络、`OrganizationApi`、`CompartmentsApi`、`MarketCatalogPort`、`OwnerPluginHost`、`SandboxTestRunner`、`EvolutionApi`）一起造好；`tests/fakes/composition.py::fake_ports(v3=True)` 与补端口模块 `composition_filler` 在 `composer.v3_active()` 为真时接上它们（各线真组合模块已交出的不补），第三版关着时一个都不接。`BrowserSandboxPort` 没有假实现。

**第三版判定表、真闸门与门后执行。** `server/kernel/gate/policy_v3.py::judge_v3`，`PolicyContext(table="v3")` 时由 `judge` 转去：R0 → R1 → R2 → **R14** → R3 → R4 → R10 → R11 → R12 → **R15** → R13 → R8 → R7 → R9，仍是零 IO 纯函数。R14 跨隔间：`seal.is_cross_compartment(request)` 收集输入标签与 `facts.carried_labels` 里隔间不等于目标隔间（`target_compartment`，缺省为作用域的隔间）的源隔间，非空即跨；不是「主人本人（或经签发的组织管理员）且 `cross_compartment_confirmed`」就停下——有暂存号（命令总线派发）等主人当次确认、不给 `wait_until`，没暂存（直调）就拒；它排在 R3、R10、R11、R12 之前，长期授权与写本地都绕不过去。R15 组织审批（`APPROVAL`）：个人主人下拒；组织主人下管理员亲手批且没染外来放行（依据 `owner_said`），席位验收章验过（`PolicyContext.seat_vouched`）且没染外来放行（依据 `seat_accepted`），其余等负责席位或管理员拍板、不给 `wait_until`。R13 在第三版只拒 `MONEY`。第三版的理由句子与英文对照 `REASON_EN_V3` 都在 `policy_v3.py`。R1 保护的对象加了 `plugin`、`federation`、`org_policy`（`Protected`），哪怕 `change="create"`。`seal.owner_actor(..., allow_org_admin=True)` 认经签发的组织管理员（`actor.kind == "owner"` 且 id 非空）；R10 在第三版表里用它。`GateRequest` 末尾加 `target_compartment`、`cross_compartment_confirmed`、`seat_seal`（戳与章都不进 `seal_digest`）；`PolicyContext` 加 `owner_kind`、`seat_vouched`，第一、二版表收到它们就报调用方的错。`GovernedGate` 与 `TableGate` 均已接入 `table="v3"` 并通过 `GateV3Contract`；`InMemoryCommandBus(..., v3=composer.v3_active())` 配合 `server/kernel/commands_v3.py` 对跨隔间与 `APPROVAL` 命令落暂存、批准后由 `DeferredRunner` 恰好执行一次。`table="v1"`、`"v2"` 的判定与 `v3.enabled=False` 下的行为逐字不变。

**第三版界面（U1）。** 在不改「四样画面」、`cards.js` 与 `v2/*.js` 的前提下，主壳 `web/static/v1/` 已接入顶栏显式「我 / 组织」切换器（`v3/org-switch.js`，`X-Xuanpu-Owner` 头 + 常驻组织横幅）、四张第三版对话卡（`v3/cards.js`：`cross_compartment`、`org_item`、`market_risk`、`skill_proposal`）、按需市场/插件/隔间与组织席位目标面板（`more/market.js`、`more/organization.js`）、「我」页纠偏洞察/回退与脱敏对话分享，以及第三方皮肤无 `allow-same-origin` 沙盒 `iframe`；第三版关着时零差异，详见[第三版界面（U1）](web-v3.md)。

## 闸门与撤回（L6）

设计见[L6 设计稿](../superpowers/specs/2026-11-30-v1-l06-gate-undo.md)。代码分两处：`server/kernel/gate/policy.py` 是纯函数判定表；`server/contexts/governance/` 是治理上下文（`domain/`、`application/`、`adapters/documents.py`、`forms.py`、`events.py`、`context.yaml`），组合模块 `server/composition/gate.py` 把它接到组合根。

**判定表**：`judge(request, ctx)` 按 R0 到 R9 取第一条命中的，不碰 IO；R0 的「上一次结果不明」与 R7 的预算结论由调用方查好放进 `PolicyContext`。第一版没有 `confirm`。

| 规则 | 结论 | 命中条件 |
| --- | --- | --- |
| R0 | 拒 | 同一幂等键上一次结果不明（`unknown`） |
| R1 | 拒 | 输入带外部内容标签，却要改、删已有的东西，或碰魂、授权、设置 |
| R2 | 拒 | 来源是外部内容引出的，动作不是主人地盘或读外部 |
| R3 | 放行 | 主人自己的地盘；带外部内容标签的新建放行，理由写明标为待核实 |
| R4 / R5 | 放行 / 拒 | 对外发声：只发给自己放行（R4），别的一律拒（R5，第一版不替主人对外发送） |
| R6 | 拒 | 钱、审批、承诺 |
| R7 | 看预算 | 调模型与搜索：没说用途拒；有用途则取 `UsageBudget.admit` 的结论与理由 |
| R8 | 放行 | 读外部，结果标为外部内容 |
| R9 | 拒 | 不认识的动作 |

**三个集合**（都在 `governance.*` 文档集合里，行都带主人与隔间作用域）：`governance.decision`（一次过闸：判定、规则、理由、结果 `done/failed/unknown`、等待状态与主人的拍板）、`governance.undo`（撤回句柄：命令、反向入参、快照、状态 `available/running/done/unknown/discarded`、截止时间）、`governance.record`（留痕，主人读得懂的一行摘要加引用）。判定与撤回句柄的 ID 前缀是 `dec_`、`und_`，留痕是 `rec_`（忘掉的痕迹是 `rec_forgot_` 加原事件号）。

**留痕只增**：`governance.record` 只有 `append_record`，没有改与删的路径，每日清理也不碰它；摘要超过 200 字抛 `ValueError`，不截断，并拒收形似凭据的片段（`sk-`、`Bearer `、`ghp_`、`xox[bp]-`、32 位以上连续的十六进制，或 32 位以上同时含数字与字母的 base64 字符段；`_`、`-` 连接的普通长标识符不算），因为治理不持有任何密钥明文，没法像设计稿那样「去除」。留痕里只有引用和摘要，不存外部内容原文。

**判定的结局与等待**：`GovernedGate.record` 记结果；结果是 `unknown` 时判定进入「等我」（`waiting="unknown_outcome"`），之后同键的请求被 R0 拦下，等主人用 `governance.resolve_decision` 看过。`governance.resolve_decision` 只有主人本人能调（管家、匠人、连接的作用域抛 `PermissionDeniedError`，403），只记主人的拍板，不会接着执行原请求（批准后要重新提交）。第二版开着时停在门前的对外、承诺命令批准后由门后执行接着办，见下文「第二版的闸门与门后执行」。

**撤回流程**（`GovernedUndo`，期限 30 天）：

1. 各线改数据前先 `register`（命令、反向入参、快照）拿句柄；`register` 不能在调用方自己的事务里调，因为存储规定同一上下文不能嵌套 `unit_of_work`。约定是先 `register`、再开自己的事务改数据、改失败就 `discard`。
2. `undo` 先在一个事务里用版本号把 `available` 改成 `running`，事务外经命令总线派发反向命令，再在第二个事务里写结局；写结局屏蔽取消，进程内的取消与超时都会把句柄写成 `unknown`；只有进程在派发途中崩溃才可能留在 `running`，这样的句柄不会自己恢复；到期后每日清理会删掉 `started_at` 在 1 天前的 `running` 句柄（真在撤的最多 `undo_timeout_seconds`），刚开始撤的留到下一次，所以快照不会留过 30 天。
3. 同一进程里同一句柄的并发撤回合并成一次，拿到同一个结果；别的进程看到 `running` 答「正在撤回」。
4. 成功后句柄用掉，再撤抛 `UndoNotFound`；超过 30 天抛 `UndoExpired`（409，`undo_expired`）；反向命令失败，句柄回到 `available` 可再试，结果原样交回；反向命令超过 `v1.gate.undo_timeout_seconds` 或撤回的人被取消，句柄记 `unknown`：为免重复不再派发，也没有后续流程，只告诉主人「撤回结果不明；为免重复不会再撤，请到原处核对」，到期后由每日清理删掉；成功的撤回交回的结果不带反向命令自己的撤回句柄（已丢弃）。
5. 目标已被改过（快照对不上）时保留现有数据，不覆盖。

**事件与订阅**：发 8 个事件（`governance.GateDecided`、`GateDenied`、`EffectRecorded`、`DecisionRequested`、`DecisionMade`、`UndoRegistered`、`UndoPerformed`、`Forgotten`）。每位主人每天在当地 `v1.gate.sweep_hour` 点由 `Sweeper` 排一个定时，删过期的撤回句柄（快照随之消失）与 30 天前已了结的判定；留痕与事件日志不删。`GateDecided` 另带可选的 `origin`、`change`（旧事件没有，仍可读）；判定为 deny 时在同一事务里再追加 `GateDenied`（判定号、规则、理由、效应、动作、来源），供评测与告警订阅。公开的 `Record` 在末尾加了可选的 `effect`、`target`、`origin`、`outcome`、`decision_id`（过闸留痕行才有值）。`ForgottenTrail` 订阅记忆线的 `memory.AssertionForgotten`，只读 `kind`、只记一行「删过一个/一条」，被忘掉的内容不会在留痕里复活；组合模块只在这个事件已登记时才订阅，没登记就打一条 WARNING 跳过。

**命令与查询**：命令 `governance.undo`、`governance.resolve_decision`；查询 `governance.records`、`governance.pending_decisions`、`governance.undoables`；都带声明式表单，`/v2` 的四条接口只是它们的翻译（见[第一版接口](http-api.md#第一版接口-v2)）。

**与设计稿不同的取舍**（以 W0b 冻结契约为准）：撤回过期抛 `UndoExpired`，不返回 `expired` 结果；撤过再撤抛 `UndoNotFound`，不原样返回上次结果；反向命令失败句柄回到 `available`，没有终态 `failed`；R7 取 `UsageBudget.admit` 的结论，不用 `over_monthly_cap`；`Decision` 多了 `idempotency_key`（R0 按它找）与 `commission_id`（第一版恒为空）。

### 第二版的闸门与门后执行（W3-0b）

契约见 [W3-0 契约稿](../superpowers/specs/2026-12-02-w3-0-contracts.md)第 3、4 节。全部在 `v2_active()`（`v1.enabled`、`v2.enabled` 都开）之后：组合模块 `server/composition/gate.py` 造 `GovernedGate(table="v2", seal_key=composer.seal_key())`，`grants`、`silence` 两段开着时再注入 `GrantLookup`、`SilencePlanner` 的取法；组合根 `Composer._make_bus` 造 `InMemoryCommandBus(v2=True, deferred=…, owner_words=…, clock=…, seal_key=…, blobs=…)`。关着时闸门、总线与上文第一版逐字相同（判定表 R0–R9、事件载荷的键、`CommandResult` 的 JSON 都不变）。

**判定表第二版**（`server/kernel/gate/policy.py`，`PolicyContext.table="v2"`）：按 R0 → R1 → R2 → R3 → R4 → R10 → R11 → R12 → R13 → R7 → R8 → R9 取第一条命中的，R5、R6 不再命中（号不复用）。OC 指效应是对外（`outward`）或承诺（`commitment`）。

| 规则 | 结论 | `basis` | 命中条件 |
| --- | --- | --- | --- |
| R0–R4 | 同第一版 | — | 条件与理由同第一版；「染了外来」（T）的算法见下 |
| R10 | 放行 | `owner_said` | OC、`origin == owner_said`，并且执行者是主人本人；或执行者是管家、戳验过（`ctx.vouched`）、非 T、带 `evidence_ref` |
| R11 | 放行 | `grant` | OC、非 T、命中一条长期授权；理由是「按你给的长期授权：」加授权摘要，`grant_id` 记进判定 |
| R12 | 等主人定（`confirm`） | — | 其余 OC；非 T 理由「要先给你看过再办」，T 理由「这件事碰过外面读来的内容，要你看过再办」；「能等」时另记 `wait_until` |
| R13 | 拒 | — | 钱、审批：「付款与组织审批还没有，这件事不能办」 |
| R7、R8、R9 | 同第一版 | — | 同第一版 |

- **T（染了外来）**：`input_labels` 或 `facts.carried_labels`（被发送的东西自带的标签，如拟稿累积的）里任一有外部内容。命令总线已把 `carried_labels` 并进 `input_labels`，判定表另看一次，是为了直接调 `Gate.decide` 的路径；判定文档与 `GateDecided.tainted` 用同一口径（`gate_v2.tainted_v2`）。第一版表不看 `facts`。
- **「能等」只有一种写法**（`policy.needs_silence`）：会落到 R12（没有授权命中）、非 T、不是外来引出、`facts` 非空且 `facts.answers is None`（不是在回应别人的来函）、`on_silence` 非空。`judge` 里再挡一次：条件不全时即使给了久不回规划也不写 `wait_until`。
- 第二版五句理由的英文在 `REASON_EN`；第一版理由不加英文。

**`basis`（放行的依据）**：`owner_said`、`grant`、`silence_rule` 三种（ADR 0035 第 2 条）。R10、R11 判定时就有；R12 判定时为空，之后主人在等确认的那一轮批准（`resolve(approved=True)`）记成 `owner_said`，久不回照办（`settle(act=True)`）记成 `silence_rule`；结果不明那一轮的批准只是「看过了」，不改依据。依据记在判定文档、`GateDecided.basis`（有值才写）、留痕行 `RecordItem.basis`、`/v2/decisions` 的 `basis` 键，并经 `CommandContext.basis` 交给处理函数（放行时取判定上的，门后执行时取触发事件带来的）。

**「主人说的」只认命令总线盖的戳**（`server/kernel/gate/seal.py`）：R10 让 `owner_said` 直接放行对外，所以闸门不信请求里的 `origin`。命令总线经 `OwnerWords.vouch` 核过（见[管家](butler.md#第二版的管家扩展点与主人说的w3-0b)）、请求拼齐（含暂存号）之后最后一步盖戳：`HMAC-SHA256(钥匙, seal_digest(请求))`，摘要覆盖除戳以外的整份请求（作用域、`facts` 全部字段、标签、幂等键、暂存号、久不回打算），改了任何一处都验不过，也挪不到别的请求上。钥匙 `SealKey` 每个进程由组合根造一把，只交给总线与闸门，不落库、不进日志与配置；戳本身也不落库、不进事件与留痕（闸门验完即清）。闸门判定前 `screen_owner_said`：执行者不是主人本人却声称 `owner_said` 的，只有「执行者是管家、戳由同一把钥匙对这份请求算出」才算核过，否则改成 `butler_drafted`、原来声称的记进 `claimed_origin`（进判定文档、`GateDecided` 与留痕，主人看得到「声称是你说的，没核上」）。请求编码不出摘要（不带时区的时间、孤立代理字符、不认识的类型）时按验不过降级：总线盖戳时同样的输入会抛错、盖不出来，所以这种请求不可能是总线盖过的。

**`decide` 的顺序**（`GovernedGate._decide_v2`，判定文档与载荷的拼装在 `application/gate_v2.py`）：验戳 → `check_summary`、查 R0 → 按需问预算 → `needs_grant` 为真才问 `GrantLookup.match` → `needs_silence` 为真才问 `SilencePlanner.plan` → `judge` → 同一事务里：R11 先 `GrantLookup.mark_used`，交回假（授权刚被收回、到期或用满次数）就不带授权与久不回重判（必落 R12、不给 `wait_until`）；写判定文档（`confirm` 时直接 `waiting="confirm"`）、`GateDecided`（第二版新键只在有值时写）、拒绝时 `GateDenied`、等确认时 `DecisionRequested(kind="confirm", action, wait_until?, draft_ref?)`、R11 时 `GrantUsed`、一行留痕。授权、久不回端口抛的错照常往外抛，不当成「没有授权」。`grants`、`silence` 段开着但还没人交出端口（N2、N3 未合入）时，取法在判定时交回 `None`、对应规则不命中（只会多停在门前），组合根收尾时记一条 WARNING。

**判定文档的加法**：`evidence_ref`、`draft_ref`、`answers`、`deferral_ref`、`claimed_origin`、`counterparty_ids`、`deadline`、`settle_reason`（旧文档没有这些键，读成空）；`resolution` 加 `silence_act`、`silence_skip`、`withdrawn`，`allows_effect` 认 `approved` 与 `silence_act`；留痕行 `kind` 加 `settled`、`withdrawn`。事件：`GateDecided`、`DecisionRequested` 的新键只在有值时写，`DecisionMade` 只在第二版写 `deferral_ref`、`action`，所以第一版载荷逐字不变；另登记 12 个新事件（长期授权 7 个 `GrantProposed`、`GrantConfirmed`、`GrantExtended`、`GrantRevoked`、`GrantExpired`、`GrantScheduleDue`、`GrantUsed`，久不回 4 个 `SilenceScheduled`、`SilenceReminded`、`SilenceSettled`、`SilenceSettingsChanged`，收回 `DecisionWithdrawn`），本线只发 `GrantUsed`、`SilenceSettled`、`DecisionWithdrawn`，其余由 N2、N3 发。

**久不回的结论与收回**（`Gate.settle`、`Gate.withdraw`；真闸门、`tests/fakes/gate_v2.py` 的 `TableGate`、评测的两个替身闸门同一提交实现）：

- 两者都**只许管家执行者**（主人本人、匠人、系统都抛 `PermissionDeniedError`；主人不要就用 `resolve(approved=False)`）。N3 到点以管家身份调。
- `settle(act, reason)`：判定不存在 → `DecisionNotFound`；同样的结论再调是空操作；已拍板、已了结、不是 `confirm`、或 `waiting != "confirm"`（含结果不明转去等主人看的）→ `DecisionNotWaiting`；没有 `wait_until`、没到点、T、外来引出、在回应来函、不是 OC → `SilenceNotDue`（与 `SilencePlanner` 双重把关）；最后 `check_summary(reason)`。同一事务记 `resolution="silence_act"|"silence_skip"`、`act` 时 `basis="silence_rule"`、`settle_reason`，发 `SilenceSettled{decision_id, act, reason, deferral_ref}`，留痕一行。
- `withdraw(reason)`：只收**等确认**的判定（`verdict == "confirm"`、`waiting == "confirm"`、还没结论），否则 `DecisionNotWaiting`。结果不明那一轮不能收回：收了之后 R0 按幂等键查不到「结果不明」，同一请求就能重发。同一事务记 `resolution="withdrawn"`，发 `DecisionWithdrawn{decision_id, reason, deferral_ref}`，留痕一行。

**「等我」的通知**（`application/decision_notify.py::DecisionNotices(storage=, notifier=, profiles=, wordings=, issuer=)`）：第二版开着时登记为 `governance.DecisionRequested` 的处理器 `governance.decision_notice`。等确认与结果不明都发恰好一条 `kind="decision"`、带判定号、`proactive=False` 的通知（不占每天三次，重投时由通知线按 `(kind, ref)` 合并）；判定已有结论就不发。作用域由 `issuer` 签发系统作用域（执行者 id 同处理器名）。等确认的正文先问 `composer.extensions(DecisionWording)`（N3 给带期限的文案），都交回空时用缺省句。

**门后执行**（`server/kernel/commands.py`、`commands_v2.py`、`commands_deferred.py`）。第二版 `dispatch` 的顺序：找命令 → 来源与标签 → 校验入参 → 有 `facts` 钩子就取 `GateFacts`（钩子抛 `InvalidRequestError` 化成 `ok=False`，不过闸）→ 把 `carried_labels` 并进标签（去重、只增不减）→ 降级「主人说的」（执行者不是管家、没带 `evidence_ref`、拿不出 `facts`、没有 `OwnerWords`、`vouch` 为假，任一成立就改成 `butler_drafted` 并记 `claimed_origin`）→ OC 命令：同一幂等键已有一份在等的暂存，**命令、隔间、执行者都对上**才交回原判定（`ok=False`、`waiting=True`、原判定号与原理由，不再进一次「等我」，这次新存的上传删掉），对不上按冲突拒、不交回别人的判定号；否则写一份 `provisional` 暂存（同一件事并发时只有一个写得进，见下）、把号放进 `GateRequest.deferral_ref`，核过的盖戳 → 过闸 → `confirm`：`attach` 挂上判定号与理由，交回 `ok=False`、`waiting=True`，`data` 里有 `draft_ref`、`wait_until`（有才给）；放行或拒绝：删掉暂存，放行才调处理函数（`CommandContext` 带 `basis`、`grant_id`）。非 OC 命令（含 `owner_domain`）在第二版下也不写暂存，`CommandContext` 的新字段为缺省。

暂存（集合 `kernel.deferred_command`，ID `dfr_` + ULID）的状态机，不合法的迁移抛 `ConflictError`：

```
provisional ──attach──▶ waiting ──claim──▶ running ──finish──▶ done | failed | unknown
     │                     │
     ├──drop──▶（删掉）     └──void──▶ void
     ├──void──▶ void
     └──claim（拍板事件先到、attach 没来得及）──▶ running
```

- `claim` 用文档版本做比较交换，只有 `provisional`、`waiting` 领得走，其余（已领、已终了、已作废、不存在）交回 `None`：同一判定的重复事件只执行一次。
- 进终态时入参清成 `None`，只留命令名与原因短码。
- **同一件事只占一份**：带幂等键的 `put_provisional` 在同一事务里按（主人、命令、隔间、执行者、幂等键）派生的号 `dfk_` + sha256 截断，在集合 `kernel.deferred_key` 里条件写入一个占位（正文只有当前暂存号）；位上那份还没终了（`provisional`、`waiting`、`running`，超过 1 小时的孤儿 `provisional` 不算）就抛 `DeferralBusy(existing)`，并发占位输了的一方重读后同样抛它。总线据此：那份在等就交回原判定（同上），在过闸或在执行就交回 `ok=False`、「同一件事正在处理，稍后再看」，不过闸、不进「等我」，这次新存的上传与别的「没办成」一样由 HTTP 层删（总线只在交回原判定时删，每批恰好删一次）。用完的占位由每日清扫（`prune_keys`）回收；过闸本身超过 1 小时才挂上判定时，同键可能出现两件在等（已知限制）。暂存号本身仍是 ULID：删掉或终了后同键再来写一份新号的暂存，旧号不复用——判定上的 `deferral_ref` 永远只指向一份暂存，迟到的拍板事件领不走后来的那份。
- 暂存记着**发起时的隔间**（`DeferredCommand.compartment`，取 `scope.compartment`；集合是第二版新建的、没有旧文档，缺这个键读取即抛 `KeyError`），门后执行回到这个隔间与原执行者，不会把组织隔间里发起的命令放到私人隔间跑（红线 2）。文档标签取 `labels` 里最不可信的 trust、最严的 sensitivity；回写已有暂存时隔间取暂存自己的（处理器用的系统作用域是私人隔间，不能借回写把组织隔间的暂存改成私人）。

`DeferredRunner`（第二版开着时由 `gate.py` 登记）：

| 绑定 | 订阅 | 做什么 |
| --- | --- | --- |
| `commands.deferred_run` | `DecisionMade(approved)`、`SilenceSettled(act=true)`，`deferral_ref` 非空 | `CommandBus.resume(scope, deferral_ref, decision_id=…, basis=owner_said / silence_rule)`；暂存上已挂的判定号与事件的对不上记 ERROR、不执行 |
| `commands.deferred_void` | `DecisionMade(rejected)`、`SilenceSettled(act=false)`、`DecisionWithdrawn` | 作废暂存，逐个删它的 `upload_keys`（已经不在的记 WARNING 后继续） |
| `commands.deferred_sweep` | `workflow.TimerFired`，topic `commands.deferred_sweep` | 每天一次删 1 小时前还没挂上判定的孤儿 `provisional`，同样删它们的上传，再排下一次 |
| 就绪回调 `recover_all` | — | 每位主人 `running` 的一律先 `Gate.record(unknown)` 再记暂存 `unknown`，不重跑（判定上已记 `unknown`、暂存还没终了时再记 `unknown` 是空操作）；判定上已记过结果（处理函数跑完、`finish` 之前退出）抛 `ConflictError` 时记 WARNING、已记的结果不动；不是 active 的主人跳过并记 WARNING；同时保证有清扫定时 |

`resume` 领走后换回原隔间与原执行者，按命令当前的入参模型再校验一次（不过或命令已不在：暂存与判定都记 `failed`），不过闸，与放行后同一条路调处理函数、`Gate.record`（处理函数交回的 `receipt_ref` 原样交给它），最后记终态；处理函数抛错或被取消记 `unknown` 再往外抛，从不自动重发。门后执行本身不发通知、不写对话，结果由命令自己的事件告诉主人。

**与契约原文不同的取舍**（契约稿第 17 节末「开工前收口」C21–C25，取舍编号沿用 [W3-0b 计划](../superpowers/plans/2026-12-02-w3-0b-gate-deferred.md)）：

2. `resume`、`claim` 加关键字参数 `decision_id`、`basis`：暂存不存依据，闸门也没有读判定的方法，门后执行要的 `basis` 只能从触发事件来；拍板事件先于 `attach` 到达时暂存上还没有判定号，也由事件补上。
3. `DeferredCommand.decision_reason` 与 `attach(reason=…)`：同一幂等键还在等时要交回原理由。
4. `attach` 遇到已领走、已终了、已作废的暂存是空操作（原样交回）；`void` 也认 `provisional`：拍板或拒绝事件先到时不卡住总线、不留下永远在等的暂存。
5. **只删本次请求存下的上传**：`dispatch(upload_keys=…)` 由 `/v2/commands/{name}` 交进这次请求真正存进对象存储的键（管家与对话路径一律空），写进暂存，作废与清孤儿时只删它们；键须在 `uploads/` 下、不含 `..` 段，否则 `ValueError`。计划原文是总线从入参的文件字段推算，安全评审改掉了：入参可以引用主人旧的上传，推算会让管家借一个旧键、再自己收回，就把主人的文件删掉而不过闸。代价没有了：引用旧上传的命令被作废时，旧上传不动。

**已知限制**（`DeferredRunner` 的类说明）：

- **单进程假设**：`recover_all` 把启动时所有 `running` 的暂存记 `unknown`，假定没有别的进程正在执行门后命令；同一个库上同时跑两个服务进程，后起的会把前一个正在执行的记成结果不明（处理函数照样跑完、已记的结果不动，只是「等我」多一件）。第一版的单实例锁本来就不许这样跑。
- **新主人的清扫定时**：清扫定时只在启动时给已有数据的主人补排，运行期间新来的主人要等下一次重启才有，在此之前他的孤儿 `provisional` 不会被删。
- **`attach` 抛错**：过闸得到 `confirm` 后 `attach` 若抛错（库在这一刻出错），判定在等、暂存却还是 `provisional`；总线只记一条 ERROR（含判定号与暂存号）并往外抛。这份暂存一小时后被当孤儿清掉，之后主人批准时领不到，处理器记 ERROR「批准了却没有暂存」，命令不会执行，要主人重新交代。

### 长期授权（N2）

代码在 `server/contexts/governance/grants/`（治理侧，不 import 管家上下文）与 `server/contexts/steward/grants/`（管家侧），组合模块 `server/composition/grants.py`，设计见 [N2 设计稿](../superpowers/specs/2026-12-02-v2-n2-grants.md)。`v2_active("grants")` 时交出 `GrantsApi` 与 `GrantLookup`（同一个 `GrantsService`）；两者已被 `overrides` 交出（测试、评测用 `FakeGrantsApi`）时整段不登记。

- **聚合与存储**：一条授权一份 `governance.grant` 文档（普通 JSON，时间存 UTC ISO 串；另记 `uses_count`、`last_used_at`、`expired_at`、`extended_at`、`next_run_at`、最近 10 次 `runs`），每次用到一份 `governance.grant_use`（id 是闸门判定号，幂等）。不写迁移，导出、注销随 `DocumentExportable`。状态机 `proposed → active → revoked / expired`，`expired` 可延期回 `active`，提议 7 天没确认作废；读出时按当前时间折算（过了 `until` 读成 `expired`）。
- **范围校验**（`domain/model.py::check_scope`）：动作 1–6 个、都是命令登记表里效应为 `OUTWARD`、`COMMITMENT` 的命令且与授权效应一致（钱、审批、主人地盘一律拒）；对象 1–20 条（`peer` 构造即拒、`relation` 要 `rel.` 开头）；条件每种至多一条，`no_conflict`、`working_hours` 只给回邀请、发邀请这两种带时间窗的动作；`now < until ≤ now + 365 天`；一次性时间表的日期不晚于到期日；带时间表的自动补 `max_per_week{n:1}`；每位主人生效加待确认至多 100 条。「时间表只给对外的授权」由 `grants.create`、`grants.propose` 两条命令判（契约用例允许承诺类带时间表）。复述只由结构生成（`domain/wording.py`，≤120 字，含对象、条件、动作、到期日），调用方的复述只按契约校验、不存。
- **闸门**：`GrantMatcher.match` 只读本主人 `state="active"`、未到期、含该动作的授权，按建立先后判效应、每个对方的对象规则（`contact` 全等；`relation` 只对 `ent_` 实体经 `MemoryApi.related(hops=1)` 查一跳、主人说的或核实的、可信标签的关系）与条件（`no_conflict` 用 `AgendaApi.list_events`，除去被回应的那条与空闲的；`working_hours` 按主人当前时区；`max_per_week` 数本周用到），带外来标签或外来派生的请求直接交回 `None`。R11 放行时闸门在写判定的同一事务里调 `mark_used`：重验状态、到期、动作、次数，带 `match` 时的版本把 `uses_count + 1` 并写用到记录；版本冲突转成交回假，闸门改判 R12。
- **定时**（`application/timers.py`）：确认、延期、手动建排 `grants.expire`、`grants.expiry_notice`（到期前 7 天、生效不足 14 天的不排）、`grants.schedule`；提议排 `grants.proposal_expire`；收回、作废全部取消。处理器先重读，状态或约定时刻对不上就什么都不做。到期改 `expired` 并发 `GrantExpired`（执行者系统）；提醒发一条 `concern`（主动、攒进摘要、`ref` 是授权号）；定期到点在同一事务里记 `runs` 并发 `GrantScheduleDue{grant_id, run_key="grant:<id>:<本地日期>"}`，再排下一次。
- **管家侧**：扩展 `grants`（`GrantsExtension`）给一个工具 `grants_propose`（染了外来或到点的一轮不给），按命令效应分流：钱、审批什么都不建；主人地盘里的记偏好（`memory.set_preference`，`pref.no_ask.<族>`，一张撤回卡）；对外、承诺的有判不了的限定、对象认不准或没说对谁就只问一句、不建卡，都清楚才派 `grants.propose` 出一张 `GrantCard`；规划上下文「生效的长期授权」至多 12 行。`GrantScheduleRunner` 订阅 `GrantScheduleDue`：重读仍生效才按 `run_key` 开委托、调 `ScheduledTurns.run`；模型不可用、用量到上限发一条 `result` 通知，不重试。
- **命令与查询**：`grants.create`、`grants.confirm`、`grants.revoke`、`grants.extend`、`grants.discard_proposal` 只许主人（处理函数自查，管家拒绝清单另有 `grants.` 前缀）；`grants.propose` 认管家与主人；查询 `grants.list`、`grants.uses`。HTTP 见 [HTTP 接口](http-api.md) 的「长期授权（N2）」。

### 久不回（N3）

代码在 `server/contexts/governance/silence/`（治理侧，不 import 管家上下文）与 `server/contexts/steward/silence/extension.py`（管家侧），组合模块 `server/composition/silence.py`，设计见 [N3 设计稿](../superpowers/specs/2026-12-02-v2-n3-silence.md)。`v2_active("silence")` 时交出 `SilencePlanner`（`SettingsSilencePlanner`）、登记「等我」通知的措辞扩展 `DecisionWording`（`SilenceWording`）、两条命令两条查询、处理器 `governance.silence` 与就绪对账、管家扩展 `silence`；`SilencePlanner` 已被 `overrides` 交出（测试、评测用 `FakeSilence`）时整段不登记。段关着时真闸门的久不回注入为 `None`（R12 不给 `wait_until`），「等我」通知仍由 W3-0 发、正文用缺省。

- **能不能等、等到几点**（`domain/plan.py::plan_wait`，纯函数，由闸门判定时经 `SilencePlanner.plan` 问）：设置关着、`policy.needs_silence` 为假（钱、审批、染外来、外来引出、回应外来条目、管家没说打算）一律交回 `None`；`wait_until = min(now + hours, 期限 − 2 小时)` 截到整分钟，离现在不到 30 分钟、或发起与到点落在同一段静默时段里也不等。`remind_at = wait_until − 2 小时`，落在静默时段里挪到这段静默开始前 15 分钟，挪完离现在不到 30 分钟就不提醒。规划器只读一份设置文档，不写；读错照常抛（判定失败）。
- **「等我」通知的正文**（`application/wording.py`）：判定是 `confirm` 时按情形选——到时办（「到 12月9日 15:00 你还没回，我就照这份发出去，署名会注明你还没确认」）、到时不办、碰过外来内容只能一直等、在回应外来的邀请或消息只能一直等、久不回已关；其余交回 `None` 用 W3-0 的缺省。时刻按主人时区写，同一天只写「15:00」。
- **盯守**（`domain/watch.py`，文档 `governance.silence_watch`，id 是判定号）：`GateDecided(verdict=confirm)` 时由判定文档建，有 `wait_until` 的 `waiting`（同一事务发 `SilenceScheduled`，事务后登记 `governance.silence_due`、`governance.silence_remind` 两个定时与每日 3 点的清扫），没有的 `open`；`DecisionMade`、`DecisionWithdrawn`、`outbound.DraftDiscarded` 把还在等的关掉并取消定时；`outbound.DraftEdited` 记主人改了几次、管家改过没有。状态 `open / waiting → held / judging → settled → closed`，改写一律按文档版本比较交换。
- **到点前提醒**（`application/settling.py`）：仍 `waiting`、没提醒过、还没到点才发一条 `decision`（`merge=False`，不并进第一条未读），主人改过稿加「会发你改过的这一版」；发出后同一事务记 `reminded_at` 并发 `SilenceReminded`。
- **到点**：`held` 的继续等；判定已不在等的关掉；其余按 `domain/due.py` 的 D1–D5 判（期限不到 30 分钟收回、停机晚了超过一个时长不办、说好不办的不办、管家改过稿不办、其余照办），先比较交换存成 `judging` 并存下结论，再以管家为执行者调 `Gate.settle` 或 `Gate.withdraw`——重投、并发的另一个实例、重启续上的都用同一结论；`DecisionNotWaiting`（主人刚拍板）关掉不回报，闸门上已按同一结论了结的算成功；`SilenceNotDue` 还没到点（时钟回拨）就退回 `waiting`、按原时刻重登，过了点仍被挡下（这类事不许久不回自己办）就关掉盯守、留在「等我」里，都记 WARNING。只有把 `judging` 改成 `settled` 的那个实例回报「不办」，所以同一到点并发处理也只回报一次。门后执行由 W3-0 的 `DeferredRunner` 在 `SilenceSettled(act=true)` 后动手，本线不碰命令。
- **回报**：不办、收回的结算后立即发一条 `result`（攒进摘要）；办了的等 `governance.EffectRecorded`：办成「你到 15:00 没回，…已按说好的发出，署名注明你还没确认」加撤不回或怎么撤回邀请的一句，没办成打断一条，结果不明不另发（W3-0 已发「等我」）。都不占每天三次。
- **启动对账**：`on_ready` 对每位主人补登缺的定时、续上 `judging` 的、补发结算了没回报的（办了的按判定上已记的结果补报）；关了 30 天以上的盯守每日清扫删掉。
- **命令与查询**：`silence.update_settings{enabled?, hours? 1–168}` 只许主人（处理函数自查，管家拒绝清单另有 `silence.` 前缀），可撤回，同一事务发 `SilenceSettingsChanged`，结果带 `pending_with_wait`（已在等的照原来说好的办）；`silence.hold{decision_id, reason ≤80}` 认主人与管家（`create`，染过外来的一轮也拦得住），把在等的改成 `held`、取消定时；查询 `silence.settings`、`silence.watches{state: waiting|all}`。设置存在 `governance.silence_settings`。HTTP 见 [HTTP 接口](http-api.md) 的「久不回（N3）」。
- **管家侧**：扩展 `silence` 的规则说清发送时 `do`、`skip` 怎么选（拿不准用 `skip`），主人说「先别发」调 `silence_hold`（不填判定号拦最近一件；到点的一轮不给）；规划上下文「到点会自己判断的事」至多 12 行，只经命令总线查 `silence.watches`。到点不调模型（与产品目标「由管家自己判断」的差异见 [产品差距](../product-gap.md)）。

## 记忆账本（L7）

设计见 [L7 设计稿](../superpowers/specs/2026-11-30-v1-l07-memory.md)，现状见[记忆账本](memory-ledger.md)。代码在 `server/contexts/memory/` 的 `domain/`、`adapters/`、`application/`、`events.py`、`forms.py`、`context.yaml`，组合模块 `server/composition/memory.py` 交出 `MemoryApi` 的真实现：人、组织、事项与主人自己四类实体，带出处（主人说的、已证实、待核实、推演）与修订历史的断言，偏好；外部内容只能以「待核实」进来；改、撤回可在 30 天内撤销，忘掉是真删（连同修订、检索与撤回快照），只经 L6 留一行「删过一条记忆」；通讯录（连了的只挂引用、vCard / CSV 记成主人说的）与笔记导入可整批忘掉；旧人物库与工作记忆只写好映射、不执行。旧的 `people/`、`knowledge/` 原样服务 `/v1`，其中 `/v1/people` 由 `v1.memory.people_enabled` 控制、默认关。

事件骨干与委托（L3）见[事件骨干与委托](events-and-commission.md)：持久定时、事件分发、SSE 事件流、在线状态、委托聚合，以及概览与舞台两份投影。

## 现状

第一版加上 P0 底座升级（[~~ADR 0035~~](../decisions/0035-gates-labels-and-records.md) ~~决策 1~~（已删除：0035 决策 1 讲闸门判定，不是 P0 底座））与 P1 用户身份：业务包规范、平台服务（控制面 + 运行时 + HTTP 接口 + 评测运行器）、命令行、Python 客户端、控制台五个包可用。

P0 之后：会话主存可以放进 Postgres、业务包归档放进对象存储，共享数据库与对象存储，R0 明确限制为一个平台进程；能停止正在生成的那一轮；平台代为运行的 MCP 连接器进程跑在单独的连接器沙盒里；能以部署在别处的 MCP server 作连接器（`transport: remote`）；人工拒绝的连接器调用有过闸记录；有 Prometheus 指标端点与配额修改接口。依赖 taifeng `2026.11.14.1`（`external/taifeng` 子模块，~~ADR 0018~~ [ADR 0033](../decisions/0033-kernel-contexts-and-engineering.md) 第 2 条）。

## 个人工作站

原生个人空间提供文件夹/文件正本及不可变版本、事项、待办、日程、个人能力、助手偏好与持久主对话。元数据与决定回执进入控制面事务，字节进入对象存储；全部按租户和员工隔离。对话提出建议，确认与模块操作共用领域服务。外部文档只作可替换HTTPS引用，飞书为可选身份/通知适配。完整实现与边界见[个人工作站](personal-workspace.md)。

员工账号以玄圃为准：用户名口令由管理员开通、员工经一次性设置链接设口令；飞书、企业微信是挂在账号上的可选登录方式。见[账号体系](accounts.md)（~~ADR 0019~~（已删除：旧编号））。这与 [ADR 0030](../decisions/0030-owner-compartments-and-accounts.md) 第 4 条「个人账号由本人建立，不需要谁开通」相反，差距见[产品差距](../product-gap.md#0-定位属于个人企业是另一个玄圃)。

桌面客户端加载同一个企业工作站，业务规则和定时调度继续由后台提供。窗口、登录和文件边界见[桌面客户端](desktop-client.md)。

## 分层与依赖方向

P1 的飞书登录、离职回调、对账和控制台已经本地实现，并用真实 CLI 与模拟飞书验证；真实飞书接入仍待[实机清单](../guides/feishu-login.md#6-本地验证边界与真实应用核对清单)。

```
业务包（声明 + 进程外扩展）
        │ 发布
xuanpu
  ├─ xuanpu-spec          业务包规范（对外契约，不依赖其他组件，也不依赖 taifeng）
  ├─ xuanpu-cli           校验 / 打包 / 生成凭据 / 迁移 / 启动服务 / 运行评测
  ├─ xuanpu-sdk-py        Python 客户端（只依赖 HTTP 库）
  ├─ xuanpu-desktop       Tauri 桌面客户端：加载企业工作站，提供原生窗口与文件下载
  ├─ xuanpu-console       控制台：纯静态页面，调用 HTTP 接口；服务装了本包就挂在 /console/
  └─ xuanpu-server        控制面 + 运行时 + HTTP 接口 + 评测运行器
        │ 只依赖稳定层
taifeng-sandbox · taifeng-stores
        │
taifeng
```

依赖只能自上而下；下层永远不 import 上层，也不出现上层概念。

`taifeng`、`taifeng-sandbox`、`taifeng-stores` 以 git submodule 放在 `external/` 下，经 `tool.uv.sources` 以 editable 方式装入工作区，版本以子模块指针为准（[ADR 0033](../decisions/0033-kernel-contexts-and-engineering.md)）。它们不是 workspace 成员，各自独立开发与发布。

## 平台目录骨架（统一产品结构）

玄圃是单一平台工程。后端 `server/` 分两层：`kernel/` 只放机制，不懂业务；`contexts/` 按限界上下文放业务，每个上下文一个目录（[目标架构](../target-architecture.md)第 2、3 节）。2026-11-29 完成第一轮搬家，只搬家、不改逻辑；各上下文内部还保持原来的 `models / rules / service / store` 文件，尚未改成 `domain / application / adapters / api.py`。

```text
xuanpu/
├── pyproject.toml               # 单一平台工程配置（name = "xuanpu"）
├── server/                      # 后端主服务
│   ├── bootstrap.py · platform.py   # 平台配置装配与聚合根
│   ├── kernel/                      # 内核：config / errors / ids / quota / audit / redaction / secrets
│   │   ├── owner/                   #   主人与作用域：tenancy、identity（账号、登录方式）
│   │   ├── gate/                    #   闸门：审批换算、过闸记录、效应回执、来源与能力复核
│   │   ├── connectors/              #   连接器传输：stdio / 远端 MCP、声明式 HTTP、人工连接器
│   │   ├── models/                  #   模型网关：档位路由、调用预算
│   │   ├── runtime/                 #   智能体运行时：组装、会话、租约、事件、沙盒、取消
│   │   ├── storage/                 #   控制面存储、对象存储、只读事务
│   │   ├── telemetry/               #   指标、执行追踪、执行现场（Transcript）
│   │   └── plugins/                 #   插件宿主、业务包与缓存、市场；builtin/ 为暂在进程内的内置插件
│   ├── contexts/                    # 限界上下文
│   │   ├── steward/                 #   管家：butler、assistant（旧分流）、proactive
│   │   ├── memory/                  #   记忆：people、knowledge
│   │   ├── agenda/                  #   事务：workspace、reminders、task_triggers
│   │   ├── workshop/                #   工坊：work_tasks、capabilities、outcomes
│   │   ├── vault/                   #   资料库：artifacts
│   │   ├── connections/             #   连接
│   │   ├── evolution/               #   进化：forge、evals
│   │   ├── experience/              #   体验投影：dashboard
│   │   └── organization/            #   组织（只在主人是组织时启用）：directory、handoffs、approvals、shared_matters、collaboration、coordination
│   └── api/                         # 统一 HTTP / SSE 路由与鉴权接入层
├── warden/                      # L0 监护根：门禁、黄金评测集、迁移检查、蓝绿发布账本
├── web/                         # 前端（static/）
├── desktop/                     # 桌面客户端（Tauri，连服务端的外壳）
├── cli/                         # 命令行工具
├── spec/                        # 业务包规范契约（零平台与内核依赖）
├── sdk/                         # Python 客户端
├── finance/                     # 财务子系统（待移到自己的仓库）
├── tests/                       # 统一测试（server / web / cli / spec / sdk / finance / e2e）
└── external/                    # 内核子模块（taifeng / taifeng-sandbox / taifeng-stores）
```

## 四个平面

~~按 ADR 0035，平台分四个平面。~~（已删除：0035 没有四平面的说法）现有代码按四个平面组织（这是旧的划分；现行的内核与限界上下文分层见 [ADR 0033](../decisions/0033-kernel-contexts-and-engineering.md)）。下表是各平面在代码里的落点（`kernel/runtime/` 下各模块的分工见[运行时的模块](#运行时的模块)）：

| 平面 | 职责 | 模块 |
| --- | --- | --- |
| 计算面 | 组装并承载内核引擎、会话租约、事件分发、停止生成 | `kernel/runtime/assembler.py`、`kernel/runtime/sessions.py`、`kernel/runtime/leases.py`、`kernel/runtime/events.py`、`kernel/runtime/cancellation.py`、`kernel/gate/resolutions.py` |
| 效应面 | 副作用的出口：脚本沙盒与连接器沙盒、连接器（stdio MCP、远端 MCP、HTTP）、模型 | `kernel/runtime/sandbox.py`、`kernel/connectors/connectors.py`、`kernel/connectors/mcp_connectors.py`、`kernel/connectors/remote_mcp.py`、`kernel/connectors/connector_process.py`、`kernel/connectors/http_api.py`、`kernel/gate/gate_audit.py`、`kernel/models/routing.py`、`kernel/gate/approval.py` |
| 状态面 | 会话主存与线程目录、业务包归档、本地缓存、长期记忆 | `bootstrap.py` 里的 `PostgresStateBackends`（实现来自 taifeng-stores）、`kernel/storage/objectstore/`、`kernel/plugins/package_cache.py`。长期记忆的槽位在（`StateBackends.memory_store`），但配置文件尚未接入 |
| 治理面 | 租户、凭据、业务包版本、密钥、配额、审计、用量、评测、指标 | `platform.py`、`kernel/owner/tenancy.py`、`kernel/plugins/packages.py`、`kernel/secrets.py`、`kernel/quota.py`、`kernel/audit.py`、`contexts/evolution/evals.py`、`kernel/telemetry/metrics.py`、`kernel/storage/controlplane/` |

所有外部依赖（控制面存储、密钥保管库、模型客户端工厂、沙盒供给方、状态面后端、对象存储）都经 `Platform` 的构造参数注入；平台代码不读环境变量，环境变量只在命令行入口读取。

## 状态放在哪里

| 状态 | 正式部署（`state.backend: postgres`、`object_store.backend: s3`） | 试用与单机（两者都是 `local`） |
| --- | --- | --- |
| 控制面：租户、凭据摘要、业务包登记、密钥密文、会话记录与租约、用量、审计 | Postgres（`control_plane.backend: postgres`） | 同左，或内存（进程退出即丢） |
| 会话主存与线程目录 | Postgres，每个租户一组带专属前缀的表（taifeng-stores 的 `PostgresMessageStore`、`PostgresThreadDirectory`） | 数据目录下 `threads/` 里的 JSONL 文件与 SQLite 索引 |
| 业务包归档（正本） | 对象存储，键 `tenants/<租户>/packages/<名>/<版本>/<sha256>.zip` | 本机对象存储，默认 `<data_dir>/objects/`，键相同 |
| 业务包解包后的文件 | 各实例自己的数据目录 `cache/packages/`，用到时从对象存储取归档、核对指纹、解包 | 同左 |
| 脚本沙盒工作区、连接器工作目录 | 各实例自己的数据目录 `workspaces/`、`connectors/` | 同左 |

采用 PostgreSQL 状态面与对象存储时，节点本地盘可只保留缓存与工作目录；本机状态模式另有持久会话文件。R0 仅一个服务进程。重启从持久存储续接，数据目录只能归一个进程；不能直接复制服务实例。

会话主存在库里时：每个运行时（引擎池）用一个自己的 `PostgresMessageStore`，全部共用一个连接池；不再给内核 `storage_dir`，也不再挂消息镜像（镜像与主存写的是同一张表）。线程目录用按租户共享的 `PostgresThreadDirectory`。外部主存只支持 Chat 协议的模型客户端（内核在建池时拒绝 Responses 协议），平台模型可选 Chat、Responses 或 Codex Responses；后两者使用本机会话主存，外部 Postgres 主存仍限 Chat。

数据目录的内容：

```
<data_dir>/
├── cache/
│   ├── packages/<租户目录>/<包名>/<版本>/          业务包解包后的文件
│   ├── packages/<租户目录>/<包名>/.<版本>.digest   这个版本目录对应的归档指纹
│   └── .staging/                                 发布与重建缓存时的暂存目录，启动时清空
├── workspaces/<租户目录>/<包名>/<版本>/<scope摘要>/            脚本沙盒的工作区
├── connectors/<租户目录>/<包名>/<版本>/<scope摘要>/            连接器沙盒的工作目录（有 stdio 连接器才有）
├── objects/tenants/<租户>/packages/<包名>/<版本>/<sha256>.zip
│                                                 本机对象存储（object_store.backend 为 local 时）
└── threads/<租户目录>/<包名>/<版本>/              会话主存（state.backend 为 local 时）
```

`<租户目录>` 是「租户标识-摘要」（如 `acme-822b33ad`），对象存储的键里直接用租户标识。

## 一轮对话的路径

```
POST /v1/sessions/{id}/messages
  │ 认证 → Principal（带租户）
  ▼
SessionManager.send_message
  ├─ 配额：租户可用？当天用量未超？
  ├─ 取会话（按租户过滤；别的租户的会话按不存在处理）
  ├─ 取得租约（别的实例持有且未到期 → 409，带上持有者）
  ├─ PackageRegistry.resolve —— 本地缓存里有就用；没有就从对象存储取归档、核对指纹、解进缓存
  ├─ RuntimeAssembler.get —— 首次使用时组装：
  │     连接器：stdio  —— 开连接器沙盒 → 取密钥 → 在沙盒里启动 MCP server → 列工具 → 按白名单筛
  │             remote —— 核对密钥已配置 → 连远端 MCP server → 列工具 → 按白名单筛
  │             http   —— 读包内 OpenAPI 文档 → 核对密钥已配置 → 按白名单筛 operation
  │     审批：按业务包的审批强度与工具的副作用分类生成权限策略
  │     脚本沙盒：受限读 + 只写工作区 + 按声明决定是否出网
  │     模型：按档位路由的客户端
  │     → taifeng.EnginePool.create(...)（会话主存：库里的 message_store，或数据目录下的 storage_dir）
  ├─ 确认持有（准备期间租约中断过 → 503，可重试），改用最新的会话记录
  ├─ pool.get_or_create（有线程标识则从会话主存续接）
  ├─ 再确认一次持有，才放进本实例；EngineEventHub 建立全量事件订阅
  └─ engine.submit → 同步登记本轮的事件流
  ▼
响应：Server-Sent Events，直到本轮结束（完成 / 失败 / 挂起 / 被停下）
```

事件枢纽同时做几件事：把事件分给各轮对话的事件流、成批写审计、在一轮对话结束时把用量入账（被停下的一轮按上下文估算被打断那次采样的输入）、把内核对送回审批的结论对到在等它的那次送回上。

送回审批（`resume`）的路径：本人权限 → 持久整组认领 → 绑定内核提交 → 核销与回执审计同事务；重复决定回放原 submission，冲突与未知结果不重发。人工拒绝仍等内核确认后补过闸记录。

停止生成（`cancel`）的路径：只看本实例上这个会话在途的那几轮 → 逐个等它出现在内核的在飞表里（最多约 1 秒）→ 提交 `CancelTurn` → 记一条 `turn_cancel_requested`。被停的那一轮照常从它自己的事件流收尾。

## 运行时的模块

| 模块 | 做什么 |
| --- | --- |
| `assembler.py` | 按「租户 + 业务包 + 版本 + 服务端scope摘要」组装运行时：连接器沙盒、连接器、权限策略、脚本沙盒、引擎池；收尾按相反的顺序 |
| `sessions.py` | 会话的建、发消息、送回审批、停止生成、关闭；会话的持有与释放 |
| `leases.py` | 会话租约：取得、续期、确认、释放。确认时发现租约中途到期过（哪怕又续上了）就按持有中断处理 |
| `session_history.py` | 只读审计推算出来的视图：还挂着的待办、一轮对话的回放、送回里哪些待办已经核销过 |
| `cancellation.py` | 停止生成：等内核受理再提交 `CancelTurn`，只返回真正提交了取消的那几轮 |
| `events.py` | 一个引擎一条全量事件订阅，分给各轮的事件流、写审计、入账用量 |
| `resolutions.py` | 把内核的核销事件对到在等结论的那次送回上，算出「这一次新核销了哪些」 |
| `gate_audit.py` | 过闸记录的字段集合；人工拒绝的连接器调用的补记（送回前取待办、等内核确认核销后再写） |
| `connectors.py` | 三种传输共用的闸门（白名单 → 审批 → 调用 → 审计）与按传输分派 |
| `mcp_connectors.py` | stdio 与远端 MCP 共用的启动流程（建连、列工具、核对白名单、筛工具）；stdio 连接器的进程与排障线索；`env` 里的 `LD_*`、`DYLD_*` 在这里再拦一次 |
| `remote_mcp.py` | 远端 MCP：经 `McpHttpClient` 连远端 server；凭据传输在每次请求发出时现取密钥、只发同源；结果与错误按值脱敏 |
| `connector_process.py` | stdio 连接器进程的排障线索（退出码、stderr 末尾）；给内核 MCP 的 logger 挂过滤器，外部内容不进日志 |
| `http_api.py` | HTTP 连接器：按 OpenAPI 的 operation 发请求 |
| `sandbox.py` | 脚本沙盒与连接器沙盒的供给（本机隔离、Docker） |
| `approval.py`、`models.py`、`session_metadata.py` | 审批强度到权限策略的换算、档位到模型的路由、会话 `metadata` 的校验 |

## 资源回收

引擎、连接器进程、沙盒都占内存与进程，不能随会话数无限增长。平台实例每隔租约的三分之一做一次维护：

| 对象 | 条件 | 动作 |
| --- | --- | --- |
| 会话的引擎 | 没有进行中的对话，且空闲超过 `session_idle_seconds`（默认 300 秒） | 释放引擎、放弃租约；会话保持活动，下次对话时从会话主存续接（等审批的会话同样如此） |
| 运行时 | 引擎池里没有活着的会话，且空闲超过 `runtime_idle_seconds`（默认 900 秒） | 依次关闭引擎池、连接器（stdio 进程与远端连接）、连接器沙盒、脚本沙盒；下次使用时重新组装 |

内核因还有后台子任务而拒绝释放引擎时，什么都不动，下一轮再试。

业务包缓存与两种工作目录不回收：缓存不做淘汰（版本不可变，体积有限），工作目录不自动清理。

## 配额与停机

| 配额 | 检查点 | 超出时 |
| --- | --- | --- |
| `max_active_sessions` | 建会话 | 429 |
| `max_daily_tokens` | 每轮对话开始前（用量在一轮结束时入账，拦的是下一轮） | 429 |
| `max_concurrent_turns` | 每轮对话开始前（本实例内计数） | 429 |

配额每次检查都现读控制面，平台管理员改了配额（`PUT /v1/admin/tenants/{id}/quota`）立即生效。

平台关闭（`Platform.close`）先同步拒绝新工作，先收回托管工作任务，再关闭主动、提醒、路由与身份任务；按配置等待已提交对话，取消并等待冷准备请求，释放全部引擎、审计及运行时，最后释放实例持有锁。清理失败汇总错误且保留持有权直到进程退出。普通会话保持活动，确认旧进程退出后由新进程续接。工作任务的最终执行关闭其会话并释放活动额度；等待工具批准的任务保留挂起，重启不自动执行。

`xuanpu serve` 下，平台关闭排在 HTTP 服务器自己的收尾之后：服务器先停止接受连接，并等已打开的响应（事件流）发完，最多等 `shutdown_drain_seconds` 加 5 秒（uvicorn 的 `timeout_graceful_shutdown`），到期断开还没发完的响应，那几轮对话转到后台。`shutdown_drain_seconds` 在平台阶段约束的是调用方已断开、仍在后台跑的对话；P1 身份对账取消后，失败审计与释放租约各有最多 30 秒的清理窗口，不能再把 `2 × shutdown_drain_seconds + 5` 当成整个停机上限。

## 效应闸门

| 出口 | 放行条件 | 审计 |
| --- | --- | --- |
| 沙盒内脚本、命令 | 内核工具层按权限策略检查；需要审批时本轮挂起 | 内核事件（工具调用、脚本执行） |
| 连接器工具（stdio MCP、远端 MCP、OpenAPI 描述的 HTTP 接口，共用一个闸门） | 在清单白名单内；按副作用分类与审批强度放行或挂起 | 每次调用一条 `connector_call`：连接器、传输、工具、副作用、决定、耗时、参数摘要、归属的那一轮。人工拒绝的调用走不到闸门，由平台补一条 `decision=rejected` |
| 模型调用 | 租户可用、当天用量未超、会话预算未超 | 内核事件；开启留痕时另记完整请求 |

审批强度与副作用的对应关系见[编写业务包](../guides/writing-packages.md#审批强度)（实现在 `runtime/approval.py`）。没有被规则覆盖的副作用一律走审批。

连接器进程在哪里跑、碰得到什么：stdio 连接器在每个运行时单独的连接器沙盒里（只读业务包目录、只写连接器工作目录、可出网），与脚本沙盒分开；远端 MCP 不进沙盒，请求从平台节点发出，凭据只发往清单 `url` 同源的地址。设计理由见 [ADR 0034](../decisions/0034-unified-plugins.md)。

## 租户隔离

taifeng 不知道租户。隔离体现在平台组装运行时注入的每一样资源上：

| 资源 | 隔离方式 |
| --- | --- |
| 控制面记录 | 每次读写都带 `tenant_id`，存储实现按它过滤 |
| 平台用户与外部身份 | 用户、身份配置、用量与租约按租户过滤；外部身份以 `(tenant_id, provider, subject)` 唯一。cookie 摘要、OAuth state 的入口查找先取得记录，再从记录确定租户并验证启用状态 |
| 员工会话 | 普通成员（包括被代调用者）只能访问 `user_id` 为本人的会话，其他人的按 404；管理员及未代调用 key 可见管理元数据；内容仅本人或无主人会话的原创建 key |
| 业务包归档 | 对象存储的键以 `tenants/<租户>/` 开头；取用时核对登记的键就是按记录算出来的那一个、内容与登记的指纹一致 |
| 业务包缓存 | `<数据目录>/cache/packages/<租户目录>/<包名>/<版本>/` |
| 会话存储 | 状态面 Postgres：每个租户一组带专属前缀的表。本机：`<数据目录>/threads/<租户目录>/<包名>/<版本>/` |
| 脚本沙盒工作区 | `<数据目录>/workspaces/<租户目录>/<包名>/<版本>/<scope摘要>/`；沙盒里只读得到业务包目录与系统运行时目录 |
| 连接器工作目录 | `<数据目录>/connectors/<租户目录>/<包名>/<版本>/<scope摘要>/`；连接器沙盒里另外只读得到业务包目录、系统运行时目录与部署方放开的目录 |
| 密钥 | 密文以「租户 + 密钥名」作附加认证数据，挪到别处解不开 |
| 连接器进程 | 环境只有清单声明的变量加最小集合，不继承平台进程的环境 |
| 模型凭据 | 可配置为各租户用自己在保管库里的网关凭据 |

访问别的租户的资源一律按「不存在」处理，不透露它是否存在。

## 身份与员工停用

身份域在 `identity/`，只依赖治理面与存储，不依赖运行时；关闭会话能力由平台装配到停用监听者。内存与 PostgreSQL 共用 `IdentityStore` 契约。平台用户 ID 为 `usr_` 加 24 位十六进制，飞书 `union_id` 仅用于租户内的外部映射，不用邮箱或手机号认人。

登录使用授权码、PKCE 与一次性 state；另用登录尝试 cookie 绑定发起浏览器。登录 cookie 默认名为 `__Host-xuanpu_session`，每个请求验证登录记录、用户与租户，停用立即生效。API key 认证优先；仅获 `act_as_users` 能力的 key 可用 `X-Xuanpu-Act-As`，生效角色取 key 与员工中的较低者。[认证细节](http-api.md#认证)

停用统一标记用户、撤销其登录会话，再通知监听者关闭会话。主人已停用的会话不能继续发消息或送审批，后台收尾失败可重复停用重跑。飞书离职事件经加密验签处理；每日对账与清理登录共用维护循环，跨实例用 120 秒租约互斥，并在批次、员工和完成步骤前续期。查不到只标记待核实；只有明确的离职、退出、暂停状态才停用。

会话里的全部审计 `user_id` 是主人，`actor` 是触发者；员工管理操作的 `user_id` 是被操作员工。按员工用量包括主人会话的正常与估算入账，不含无主人的系统会话。P1 仍仅允许管理员查审计与用量。配置与接入见[飞书登录手册](../guides/feishu-login.md)。

## 审计

审计记录只追加，来自三处：

| 来源 | 内容 | 去重 |
| --- | --- | --- |
| `engine` | 内核事件。流式增量不记，改在一轮结束时记一条 `turn_text` 带回复全文；被停下的一轮另记一条 `usage_estimated`；含完整提示词的事件默认不记 | 按 `(事件流, 序号)`；引擎每次被创建是一条新的事件流 |
| `gate` | 连接器调用的过闸记录，含平台补记的人工拒绝 | 不去重 |
| `control` | 控制面操作：租户与配额、凭据、密钥、业务包、会话、用户发出的消息（`message_sent`）、送回审批、停止生成 | 不去重 |

内核因队列满丢事件时，事件枢纽会记一条 `audit_gap`，审计不完整不会悄悄发生。

**落库前整理（`for_record`，L6）**：`AuditLog._append` 写每条记录前调 `server/kernel/audit.py` 的 `for_record(kind, data, *, source)`，先 `sanitize`，再把外部内容换成摘要，库里不再存外部内容原文：

- 来源是 `engine`、`gate` 的记录，内容键（`output`、`result`、`content`、`body`、`arguments`、`input`、`response`、`snippet`、`page`，任意深度）的值换成 `{"sha256", "chars"}`；
- 任何来源，超过 256 字的字符串换成同样的摘要；`control`、`login` 记录里的 `result` 是平台状态，不按内容键处理；
- 敏感键（`api_key`、`password` 等）下的字符串是 `[已脱敏]`，不算摘要、不取哈希；
- 例外（原样保留，仍受 `sanitize` 的 8000 字上限）：`message_sent.text`、`turn_text.text`、`assistant_citations.citations`；`turn_suspended` 整条只做 `sanitize`，因为旧 `/v1` 的审批与续跑要读回它的 `pending` 与 `payload_schema`，第 2 波旧路径下线时去掉这个例外；
- 引擎记录经事件枢纽（`runtime/events.py`）已先截到 8000 字，所以引擎记录摘要里的 `chars` 是截断后的长度。

遗留：`server/api/traces.py` 的 span 审计与 `session_history` 的回放现在显示摘要（旧前端 `web/static/app.js` 可能显示成对象）；绕过 `AuditLog._append`、直接调 `store.append_audit` 的写者不在这次修复里（记忆线的人物、连接、组织协作、事务线的工作区与提醒、控制面的回执与内存实现的两个工作区/提醒审计），它们仍可能存原文，由各自的线接手。

## 组件状态

| 组件 | 状态 |
| --- | --- |
| `xuanpu-spec` | 可用（`xuanpu/v1`，含 `transport: remote`） |
| `xuanpu-server` | 可用（第一版 + P0 底座升级；~~第一版的取舍见 ADR 0031，其中决策 5 与后果第 1 条已被 ADR 0035、ADR 0034 取代~~（已删除：0031 决策 5 是计算节点无状态，并未被取代）部署形态见 [ADR 0031](../decisions/0031-server-and-clients.md)） |
| `xuanpu-cli` | 可用 |
| MCP 网关 | 不采用。部署在别处的 MCP server 经 `transport: remote` 直连（ADR 0034） |
| `xuanpu-console` | 可用（第一版：会话对话、停止生成与审批、业务包发布与评测、审计、用量） |
| `xuanpu-sdk-py` | 可用 |
| `xuanpu-sdk-js` | 未开始 |
| 评测运行器 | 可用：每个用例一个会话，按 contains / notContains / maxTokens 检查；走正常的闸门、计量、审计 |

## 已知限制

隔离与出网：

- 隔离强度按沙盒后端区分。**macOS 本机后端只用于开发试用**：沙盒里的进程能读到同一用户下其他进程（包括平台进程）的完整参数与初始环境（`KERN_PROCARGS2`，seatbelt 管不到），出网时能连本机任意 TCP 端口。Linux bubblewrap 不过滤 Unix 套接字、没有 seccomp 与 Landlock。生产用 Linux，推荐 `docker` 后端。部署方要把住的几处见[运维手册的安全须知](../guides/operations.md#安全须知)。
- 出网范围平台不限：HTTP 连接器的 `baseUrl`、远端 MCP 的 `url` 由租户管理员在清单里声明（含内网与云元数据地址），连接器沙盒允许出网，平台节点能到的地方连接器都能到。出网范围靠部署的网络策略约束。凭据方式不含 OAuth2 换取令牌的流程（~~ADR 0008~~（已删除：旧编号，现行决策未涉及 OAuth2））；远端 MCP 也不支持 OAuth 与私有 CA。
- 同一业务包内的连接器互信：它们共用一个连接器沙盒与工作目录，docker 与 macOS 下能看到彼此的进程环境（含密钥）。同一运行时下的会话共用脚本沙盒的工作区与连接器工作目录。
- 按值脱敏覆盖得不一致：远端 MCP 的结果与错误、stdio 连接器的错误文本与日志里的排障线索都按值脱敏，stdio 连接器**成功**的结果与 HTTP 连接器的响应不脱敏（外部系统回显了凭据就会原样交给模型、进审计）。按值脱敏也只认得原样与常见转义的明文，凭据被编码、拆开后再输出就认不出来。
- 远端 MCP 的工具在组装运行时时定下，不随 `tools/list_changed` 增减；远端的 MCP 会话过期（404）后，taifeng 2026.11.14.1 起由内核重新握手并安全重试一次（内核 ADR 0127，原缺口清单第 28 项）；平台尚无端到端用例覆盖这条恢复路径。

状态与单实例边界：

- `execution_mode=single_instance` 是唯一支持模式；专用数据库连接持锁，丢失后拒绝新工作并关闭后台。清理失败保留锁直至进程退出；memory 文件锁只约束同一数据目录。咨询锁不是状态 fencing，多实例接管仍未开放。

- `state.backend: local` 时会话主存是节点本地文件，跨实例接手要共用数据目录，而数据目录又不能被多个进程共用，所以 `local` 只适合单实例。`postgres` 状态面绑定 Chat 协议的模型客户端。
- 会话租约：续期与回收空闲会话、空闲运行时在同一个维护循环里串行执行，实际续期间隔是「租约时长的三分之一 + 一次维护的耗时」，维护卡住太久时租约可能在持有者还在写时到期；租约期限按各实例自己的墙钟判断，依赖 NTP；会话存储不核对租约（没有 fencing），单写者完全靠持有者及时察觉、及时停写（见 `runtime/sessions.py`）。
- 连接 Postgres 的连接池取连接没有时限：池满时一直排队，`pool_max` 要按并发留足。
- 业务包缓存不自动淘汰，实例停机时可以整个清空（下次用到时从对象存储重建）；运行中清空要重启实例。版本号的预发布段可以含大写字母，在大小写不敏感的文件系统上（如 macOS 默认）只差大小写的两个版本缓存目录相撞，交替使用时反复重建。对象存储里的归档与登记的指纹不符时返回 `400 package_invalid`，其实是服务端的数据损坏。

对话：

- 停止覆盖准备窗口；提交前复核归属与停止意图。取消返回 requested/unconfirmed，须见原提交终态才确认停止。已挂起待办保留；批准后停止不撤销已经发出的外部动作。
- 关闭会话、持有权丢了之后强制收尾、停机时等不到在途对话跑完，内核会直接中止这一轮，正在进行的连接器调用也随之中止：外部系统可能已经执行了，结果平台不知道。闸门照样记一条过闸记录（`decision=allowed`、`is_error=true`、`detail=cancelled`），写不进去只记错误日志。
- 被停下的一轮，被打断的那次采样网关报不出用量，平台按内核的上下文估算计入输入（估算不精确）；拿不到估算时按 0 计。
- 调用方断开后只能经回放接口补齐已审计的事件，拿不到流式增量（回复全文在 `turn_text` 里）。
- 配额拦的是「下一轮」，当天实际用量可能超出上限一轮对话的量；并发对话数只在本实例内计数。
- 人工拒绝的连接器调用走不到闸门，过闸记录（`decision=rejected`）由平台补记：送回之前按审计里的待办取出被拒的那些，等内核确认这次送回确实核销了它们再写（内核整次拒绝的送回、重复送回的同一个拒绝都不会多记）。待办以审计为准，挂起事件还没写进审计时就送回，会缺这一条；补记写库失败只记错误日志并计入指标，不让送回失败（见 `runtime/gate_audit.py`）。
- 审批持久回执防重复。相同决定回放原提交，整组重叠或改变决定冲突；不确定结果禁止自动重发。内核另拒绝普通人工答复中的已核销项，纯到期哨兵仅处理未核销项。
- 根系统挂起中止由内核 `suspension_resolved.aborted=true` 明确结束本次操作，不记成业务成功，也不产生虚假的模型用量。写连接器超时或未知错误会挂起核实，禁止直接返回可由模型自动重试的错误；批准执行途中失败的回执保留未知状态。

其他：

- 对账查不到员工不会自动停用；缺状态字段也不推断离职，需管理员检查通讯录范围与字段权限。
- 飞书 HTTP 事件回调要求公网可达；P1 不使用长连接。真实飞书自建应用尚未验收。
- 管理审计仅固定元数据，默认不提供其他员工正文；R0 未开放调查取证通道。

- R1已按员工与任务隔离执行，普通办公包可使用同一沙盒的文件/命令工具；输入只读与成果冻结见[工作任务](work-tasks.md)。本机local后端当前拒绝办公任务，既有生产Compose不会仅因升级镜像就自动启用办公执行。
- 长期记忆没有接进配置文件：taifeng-stores 提供了向量记忆后端，但平台还没有嵌入服务的配置项。以库的方式装配平台时可以自己注入（见 `server/README.md`）。
- 没有删除租户的接口。
- 主密钥轮换后没有批量重新加密的工具，要逐条重写密钥。
- 审计表没有内置的清理与归档。
- 内核事件里的工具调用参数是一段 JSON 文本，按键名脱敏对它不起作用（见[审计与用量](../guides/audit-and-usage.md#审计里有哪些敏感内容)）。

## 本地可用接入

模型协议由管理员配置 `models.protocol`，默认 chat；responses 与 codex_responses 复用内核公开客户端。普通用户不填写模型、地址或密钥。控制台通过租户内的只读业务包目录自动加载已生效业务，管理员连接收在折叠入口。飞书登录不再依赖事件加密配置；缺任一事件凭据时 `events_enabled=false`，回调保持拒绝，不降级到明文。

## 原生提醒

~~提醒、通知、待办由玄圃自己持久调度，不依赖外部平台是否有同名功能（ADR 0033 第 7 条）。~~（已删除：旧的企业核心定位，与产品目标第 3 节相反）提醒、通知、待办现在只由玄圃自己持久调度，到点只写确定性的通知（[ADR 0033](../decisions/0033-kernel-contexts-and-engineering.md) 第 7 条）。`Platform.reminders`装配同后端的`control.reminder_store`，随平台启动/关闭后台扫描与outbox发送。Postgres迁移0006持久保存提醒、通知与投递任务；内存后端仍只适合测试，重启不保留。

自然语言只生成草稿；员工确认后创建、查看、编辑、取消本人提醒。定时不依赖浏览器、飞书连接或模型服务。到期数据库事务原子创建通知并推进计划；外部发送在事务外，UI通过SSE接收新增通知、周期补查投递状态。用户停用在身份事务中取消提醒，重新启用不自动恢复。

当前纯提醒不是“到点自动执行业务”的通用工作流。后者必须在独立设计中接入会话运行时、权限和审批。~~身份双向同步、真实报销和文档签收仍是后续领域，不因新增提醒而具备。~~（已删除：旧路线，见[规划总览](../roadmap.md)）

到期检查和外部投递使用两个独立且可取消的后台循环；外部请求变慢不会阻塞下一轮站内到期检查。关闭平台时同时取消并等待两个循环和所有在途发送，之后再关闭连接池。每轮数据库扫描仍受当前数据库响应时间影响，不承诺硬实时。

控制台采用对话优先与独立功能兜底：默认会话页，提醒确认和本人清单在对话中按需展示；员工也可主动进入“功能 → 提醒”手动新建、查看、修改、取消并筛选历史，或从“功能 → 通知”查看通知。手动操作直接调用同一组个人HTTP接口，不依赖模型、业务包或外部平台。单一提醒工作区在两个入口复用；切页清除未提交表单并隔离迟到响应，身份切换清空个人状态。后台生命周期不依赖这些面板显隐；未实现的领域不作为可用功能展示。

网页悬浮通知由独立`notification-alerts.js`处理：SSE新记录立即提示，列表补查也可触发；显示水位独立于SSE游标，按通知ID去重。初次快照只汇总历史未读，快照请求序号防旧响应覆盖新状态。右上角最多三张持久提示卡，不抢焦点、不自动展开中心；关闭与已读分开，退出清空。无需系统通知权限，不提供关闭网页后的桌面推送。通知中心由`notification-center.js`统一三入口：顶栏右侧按钮下方的非模态固定浮层，不参与页面布局，也不滚动页面；长列表内部滚动，外部点击、焦点移出、再次点击入口、关闭按钮或Esc可收起。Esc不会同时关闭后台工作窗口，主动关闭时焦点返回实际入口；中心可见时继续同步通知但不叠加提示卡。

## 主动业务助理

参见[主动业务架构](proactive-business.md)：LLM 理解对话承诺、持久复查与统一通知，以及用户决定的事务边界。
