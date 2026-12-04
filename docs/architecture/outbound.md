# 对外发送与邀请（N1）

管家替主人对别人开口：发消息、发邮件、发会议邀请、回复收到的邀请、撤回发出的邀请。判定表、门后执行与「主人说的」核对由 W3-0 冻结（见[架构总览](README.md#第二版的闸门与门后执行w3-0b)），本上下文只做拟稿、署名、认人、渠道与把拟稿算成 `GateFacts`。依据：[N1 设计稿](../superpowers/specs/2026-12-02-v2-n1-outbound.md)、[W3-0 契约稿](../superpowers/specs/2026-12-02-w3-0-contracts.md)第 7、11.4、13 节。

现状：在分支 `v2/n1-outbound` 上实现完成，待合并；合并后只在第二版对外段生效时接上（见下文「段开关」）。连接侧的发送能力与两家插件见[连接架构](connections.md#第二版的发送能力n1)。

## 代码在哪

| 位置 | 做什么 |
| --- | --- |
| `server/contexts/outbound/domain/` | `draft.py`（`OutboundDraft`、状态机、上限与校验）；`facts.py`（拟稿 → `GateFacts`，纯函数）；`signature.py`（署名表与中英文案）；`invitation.py`（收到的邀请、状态变化）。不 import IO |
| `server/contexts/outbound/application/` | `commands.py`（建稿、改稿、丢稿）；`sending.py`（三条发送与它们的 `facts` 钩子）；`replies.py`（回邀请、撤回邀请）；`decisions.py`（订阅闸门事件维护拟稿状态）；`invitations.py`（扫描、按授权回复、过期收回、定时）；`views.py`（三条查询与 `OutboundApi` 的实现 `OutboundReader`）；`inputs.py`（入参模型）；`ports.py`（`OutboundPorts`，与本上下文的协议 `ChannelSenders`、`OutwardNameSource`、`OrganizerLookup`） |
| `server/contexts/outbound/adapters/` | `documents.py`（三个集合的读写）；`directory.py`（对外目录 `LedgerOutboundDirectory`）；`ledger.py`（发送记账包装） |
| `server/contexts/outbound/{api.py,forms.py,events.py,context.yaml}` | 对外接口 `OutboundApi`；八条命令与三条查询的登记；八个事件（W3-0 已登记）；上下文声明 |
| `server/contexts/steward/outbound/` | 管家扩展 `OutboundExtension`（`extension.py`）、两个规划工具与交给模型的固定文字（`tools.py`）、主人对外名义的真实现 `StewardOutwardName`（`outward_name.py`） |
| `server/composition/outbound.py` | 组合模块 |
| `server/api/v2/outbound.py` | 五个 HTTP 端点 |

上下文之间：`server/contexts/outbound` 不 import 管家与连接上下文，只用治理与记忆的 `api.py`；管家侧只 import `server/contexts/outbound/api.py`；连接侧的守卫发送器按结构实现 `ChannelSenders`，由组合根交过来。

## 段开关

只有 `v1.enabled`、`v2.enabled`、`v2.outbound.enabled` 都开着（`Composer.v2_active("outbound")`）才登记任何东西；关着时没有 `outbound.*` 命令与查询、管家工具里没有 `outbound_*`、`/v2/outbound/*` 一律 404、连接的能力目录与 `/v2/connections` 逐字同第一版。段的字段见[运维手册的 `v2.outbound`](../guides/operations.md#v2outbound)。

## 拟稿 `OutboundDraft`

管家对外一律先拟稿；主人在「更多」里可以不带拟稿直接发，处理函数当场建稿（来历 `owner_said`）。拟稿只存收件人的 `contact_id`、称呼（`said_as`）与名字，**不存地址**，发送时再经目录取。集合 `outbound.draft`，号 `drf_` + ULID。

状态机（不合法的迁移抛 `DraftConflict`，HTTP 409 `draft_conflict`）：

```
draft ──发，放行──▶ sent | failed
  │  └─发，要确认──▶ pending ──批准 / 久不回办──▶ sent | failed
  │                     ├──主人拒绝、主人丢稿──▶ discarded
  │                     └──管家改稿、收回、久不回不办──▶ draft
  └──主人丢稿──▶ discarded
```

- `pending` 回到 `draft` 时，那次判定号记进 `superseded`：之后即使被批准，门后执行也不发这份稿。
- 同一份稿只发一次：发送处理函数调发送端口之前先在拟稿上按文档版本比较并设置记下这次的幂等键（`sending_key`），没占到（版本冲突）或看到已被占住的交回「正在发，不再发一次」；钩子见到已占住的也不过闸。占住后改稿、丢稿都是 409 `draft_conflict`，直到 `sent` / `failed`。记账按幂等键去重，挡不住两次不同键的发送，靠的是这一步。
- 改稿带 `expected_version`，每改一次版本加一。主人改在等的稿只加版本，批准时发最新一版；管家改在等的稿先以管家身份 `Gate.withdraw(reason="拟稿改了，要重新给你看")`，拟稿回到 `draft`，要再发得重新过闸。渠道、回应条目、来历改不了。
- 标签取建稿与每次改稿输入里最严的（最不可信的信任、最高的敏感度），跟着拟稿走。
- 上限：收件人加抄送 ≤ `max_recipients`（默认 20）；消息只发一个人、不能抄送；主题 ≤ 200 字；正文非空、≤ `body_max_chars`；邀请要有标题、带时区的起止，时长 15 分钟到 12 小时。

`DraftDecisions`（处理器名 `outbound.decisions`）按事件维护状态，按事件类型名订阅、按载荷字典读，不 import 治理上下文：

| 事件 | 做什么 |
| --- | --- |
| `governance.DecisionRequested`（`confirm`，带 `draft_ref`） | `draft` → `pending`，记判定号与 `wait_until` |
| `governance.SilenceScheduled` | 在等的拟稿记 `wait_until` 与 `on_silence` |
| `governance.DecisionMade`（`rejected`） | 主人拒绝即丢稿（`discarded`） |
| `governance.DecisionWithdrawn` | 回到 `draft` |
| `governance.SilenceSettled`（`act=false`） | 久不回不办：回到 `draft` |

批准与久不回照办由门后执行调发送命令，这里不管。

## 八条命令与判定路径

| 命令 | 效应 / 变更 | 撤回 | 「更多」栏目 | 谁能调 |
| --- | --- | --- | --- | --- |
| `outbound.create_draft` | `owner_domain` / `create` | 可撤回（反向丢稿） | `connections` | 主人、管家 |
| `outbound.edit_draft` | `owner_domain` / `modify` | 可撤回（改回原样） | `connections` | 主人、管家 |
| `outbound.discard_draft` | `owner_domain` / `delete` | 不可撤回 | `connections` | 只许主人（在等时以主人身份 `resolve(approved=False)`） |
| `outbound.send_mail`、`send_message`、`send_invite` | `outward` / `create` | — | `connections` | 主人、管家（管家必带 `draft_id` 与 `draft_version`） |
| `outbound.respond_invite` | `commitment` / `create` | — | `calendar` | 主人、管家、系统 |
| `outbound.cancel_invite` | `outward` / `delete` | — | `calendar` | 只许主人 |

查询：`outbound.drafts`（`state` 为 `draft`/`pending`/`sent`/`failed`/`discarded`/`all`，`limit` 1–200）、`outbound.invitations`（`state` 为 `needs_action`/`answered`/`unknown`/`all`）、`outbound.sent`（`limit`）。表单由入参模型导出；收件人在表单里是逗号分隔的联系人号，管家经扩展工具给 `[{contact_id, said_as}]`。

**`facts` 钩子**（对外与承诺的五条都有，只读）：

- 发送：读拟稿，先查三种不过闸的拒绝（抛 `InvalidRequestError`，总线化成 `ok=false`）——执行者不是主人本人却没带拟稿、拟稿已在等（「这份已经在等你定」）或已不是 `draft`、渠道与命令不符；再算 `GateFacts`：`counterparty` 是收件人与抄送各一个 `Counterparty(contact_id, said_as)`（没有称呼的以名字代）；`content` 是对方会看到的文字里非空的那些（主题、正文；邀请是标题、地点、备注），**不含署名**；`deadline` 取拟稿的期限，邀请取开始时间；`window` 是邀请起止；`answers` 是回应的外来条目（等于 `in_reply_to`）；`carried_labels` 是拟稿累积的标签，总线并进输入标签，外来标签的拟稿跨轮发出照样落 R12、不给久不回。主人不带拟稿直接发时，从入参临时拼一份稿算事实（来历 `owner_said`、主人标签）。
- 回邀请：邀请要在等、还没开始；`counterparty` 是认出来的组织者（认不出就没有对方）；`reply` 是答复；`content` 只有附言；`answers` 是 `ext:<source_id>:<external_id>`；不带邀请的外来标签（邀请是起因不是数据），附言里带了邀请标题（比对字母数字、不分大小写）就拒。
- 撤回邀请：执行者不是主人本人就拒；拟稿要是已发出、有回执、还没撤回的邀请；`counterparty` 是参与人，没有 `content`。

判定落在哪条规则由 W3-0 的第二版判定表定（R10 主人说的、R11 长期授权、R12 等主人定、R0 同键结果不明）；放行与门后执行都经 `CommandContext.basis`、`grant_id`、`decision_id`、`idempotency_key` 把依据交给处理函数。

**过闸绑定拟稿版本**：管家发送必带 `draft_version`（管家扩展填刚建的版本），钩子要它等于拟稿当前版本才算事实，所以一次判定对应确定的一版。门后执行时，若过闸之后最后一次改稿是管家改的（`version > draft_version` 且 `edited_by == "butler"`），这次判定作废（在等的回到 `draft`，否则记进 `superseded`，晚到的 `DecisionRequested` 不再拉回），交回「管家又改过，不发」——即使改稿发生在订阅把拟稿记成 `pending` 之前、`edit_draft` 没来得及收回。主人改过的照发最新一版（稿第 5.2 节）。

**发送的处理函数**（`sending.py`）：读拟稿（门后执行时还要求拟稿挂的判定就是这一次：拟稿记着判定号时要对上且在 `pending`；订阅还没把拟稿记成在等时，只要这次判定没被作废也算；再按上一段核版本）→ 经目录取每个收件人的地址（取不到 `RecipientUnknown`）→ 按依据署名 → 取发送端口 → 以 `idempotency_key or decision_id` 为键发出。三种结局：

| 结局 | 拟稿 | 事件 | 交回 |
| --- | --- | --- | --- |
| 发出去了 | `sent`（记已发记录号与署名身份） | `outbound.Sent{draft_id, channel, recipient_ids, decision_id, basis, grant_id, signed_as, receipt_ref}` | `ok=true`，`data{draft_id, sent_id, signed_as}`、`receipt_ref` |
| 确定没发（`SendRejected`、`RecipientUnknown`、`ChannelNotConnected`） | `failed` | `outbound.SendFailed{outcome: "failed", error_code}` | `ok=false`，理由「没发出去：<原因码>」 |
| 结果不明（超时、5xx、读不懂的 2xx 等） | `failed` | `outbound.SendFailed{outcome: "unknown"}` | 原样上抛，总线记 `unknown`，**从不重发**；同一幂等键再来被 R0 挡下 |

拟稿、已发记录与事件在同一事务里写。

## 署名

`domain/signature.py`：按判定的 `basis` 与主人的对外名义 `outward_mode`（管家档案里的设置，经 `OutwardNameSource` 读；主人经 `steward.set_outward_name` 或 `PUT /v2/butler/profile` 改）定署名身份；`basis` 为空抛 `ValueError`，不猜。

| 依据 | 默认（`owner_confirmed_as_owner;grant_as_butler`） | `always_as_owner` | `always_as_butler` |
| --- | --- | --- | --- |
| `owner_said`（含主人批准的） | `owner` | `owner` | `butler` |
| `grant` | `butler` | `owner` | `butler` |
| `silence_rule` | `butler_unconfirmed` | 同左 | 同左 |

文案（`name` 取 `OwnerProfiles.display_name`；主人的名义不加署名）：`butler` 是「——某某的管家」/「— X's butler」，`butler_unconfirmed` 是「（某某的管家代发，某某还没有确认）」/「(Sent by X's butler; X hasn't confirmed yet)」。语言取拟稿的 `locale`（缺省按主人资料的语言，`zh` 开头用中文，其余英文）。署名是代码加的固定句子，不进 `GateFacts.content`；接在哪里由插件定（邮件空一行、消息另起一行、邀请写进说明末尾、回邀请接在附言后）。已发记录与 `Sent` 里记 `signed_as`。

## 对外目录：认人与选哪一家

`LedgerOutboundDirectory`（实现内核的 `OutboundDirectory`，组合根之前已有别的实现——测试的假目录——就不再交）。

**认人**（`resolve(scope, name, channel=)`）：名字用 `normalize_name`（NFKC、去首尾空白、`casefold`）后全等，不做模糊匹配；候选来自两处，按地址去重：

1. 连接通讯录：这位主人打开着的 `contact` 来源（`ContactSource.list_contacts`），读经连接侧包了闸的来源，读也留痕；
2. 记忆里 `kind=person` 的实体（经 `MemoryApi`），名字或别名全等；联系方式只认 `provenance ∈ {owner_said, verified}` 的 `contact.email`——外来内容写进记忆的地址不能拿来发信。

渠道：`message` 只认飞书通讯录（要 `open_id`），记忆实体的名字与别名可以桥过去（实体「老张」别名「张伟」→ 查飞书「张伟」）；`mail` 只认邮箱；`invite` 先邮箱，没有邮箱的飞书联系人用 `open_id`。同一（主人、隔间、称呼、渠道）在 `resolve_cache_seconds`（默认 60 秒）内缓存。

**不透明 `contact_id`**：记忆实体是 `ent_…`；通讯录里的人是 `<source_id>:h<sha256(主人 id、来源、外部 id)[:20]>`。飞书通讯录的外部 id 就是 `open_id`（发消息的地址），所以各家统一不透明，地址与外部 id 不进拟稿、事件、视图与留痕；别的主人算不出同一个号。按号取人（`get`）先查进程内的反查表（认人、认组织者时记下号到外部 id 的对应），有就按外部 id 到通讯录现查；没有（进程重启过）就把这位主人打开着的那个通讯录列一遍、按同一规则算号比对。反查表只在内存里，不落库、不导出。`identify(scope, address)` 按地址认组织者（收到的邀请用）。

**选哪一家**：都交给连接侧的 `ChannelSenders` 挑，交回 `None` 就抛 `ChannelNotConnected`（「先在『更多 › 连接』里打开……」）。发消息只有飞书；发邀请用主日历那一家（`SourceDirectory.primary(scope, "calendar")`）；回邀请用邀请来的那一家；发信用先连上且开了发信的那一家——内核协议的 `mail(scope)` 不带原邮件，回复邮件现在也走这一家（契约变更请求见设计稿第 8 节末）。

## 发送记账

`adapters/ledger.py`：飞书邮件与 Gmail 不按幂等键去重，目录交出的每个发送端口都包一层记账。发之前在 `outbound.sent` 里以 `snt_<sha256(键)[:26]>` 只建不改地写一条 `sending`：

- 已有终态（发信、发消息、发邀请是 `sent`；回邀请、撤回邀请是 `done`）：交回原回执，不发；
- 已有 `sending`（上次结果不明）：抛 `SendRejected("uncertain_previous", retryable=False)`，不发；
- 发成了：改成终态并存回执（`channel_id` 是 `<provider>.<能力>`，`ref` 只放平台链接或句柄，不含地址）；
- 确定没发出去（对方明确拒绝、渠道没连）：屏蔽取消删掉这条 `sending`，同一个键还能再试；
- 别的异常（超时、5xx、取消）：`sending` 留着，原样上抛。

发送处理函数随后在同一条记录上补拟稿号、收件人号与名字、判定号、依据、授权号与署名。已发列表（`outbound.sent` 查询）只列 `sent`，回复与撤回的 `done` 不进。

## 收到的邀请与按授权回复

集合 `outbound.invitation`，号 `inv_` + sha256(来源，外部 id) 前 26 位。

- **扫描**（`InvitationScanner.scan`）：经主日历读今后 `invitation_horizon_days`（默认 30）天里别人组织的日程（`organizer_is_owner=False`），按（来源，外部 id）存。标题只存 ≤ 200 字摘要、带外来标签；组织者的原始地址（`ExternalEvent.organizer`）只交给目录认人，只存认出来的 `contact_id` 与名字，认不出是 `None` 与「不认识的人」。`my_response`（来源读出的主人的回复状态）第一次变成 `needs_action` 时发 `outbound.InvitationSeen{invitation_id, source_id, start, end, organizer_id, my_response}`。状态：`needs_action`（在等主人回）、`closed`（来源说主人已回过，不是经本线回的）、`answered`（经本线回过，之后再扫到在等也不改）、`unknown`（经本线回过但结果不明，同样不改、不再回）、`expired`。
- **什么时候读**：看邀请列表（查询 `outbound.invitations`）时距上次超过 `invitation_refresh_minutes`（默认 5）分钟先读一次；主人有含 `outbound.respond_invite` 的生效授权时，另有每 `invitation_scan_minutes`（默认 30）分钟一次的定时（主题 `outbound.invitation_scan`，读失败也排下一次）；授权确认或延期（`governance.GrantConfirmed`、`GrantExtended`）时补排，就绪时给有授权的主人补排（停用的主人跳过并记 WARNING）。没有授权就不定时读。
- **按授权回复**（`InvitationAutoReply`，处理器 `outbound.invitations`，订阅 `InvitationSeen`）：组织者认不出、长期授权没接上、或 `GrantsApi.covers` 不认这位组织者，什么都不派（不进「等我」、不发通知）；认得才以系统作用域（执行者 `outbound.invitations`）派 `respond_invite(accepted)`，来源 `butler_drafted`、幂等键 `outbound.invitations:<邀请号>`、标签 `[OWNER_LABEL]`（取舍见下）。停在门前时把判定号记在邀请上。
  **已知风险：组织者按地址认人，地址可以伪造**。`identify` 拿邀请里的组织者地址在通讯录与记忆里比对，陌生人把组织者写成主人熟人的邮箱发来邀请，会被认成那位熟人、按他的授权自动接受。缓解：只有主人确认过、生效中的授权才触发（`covers` 按对象、动作、到期判）；R11 的条件照样要成立；回复内容只有固定的「接受」，不带任何外来文字；每次回复都有 `InvitationAnswered` 与留痕（依据 `grant`、授权号）可查，主人在授权页能停用。没有低成本的收紧办法：飞书日程的组织者是平台认证过的 `open_id`，但 Google 日历里外部（非 Google 账号）组织者的邮箱由对方的 iCal 自报，区分「平台认证过的组织者」要按来源与账号域逐家判断，留给后续（N2 授权条件里可以加「只认主人日历同一账号域内的组织者」）。
- **回邀请的处理函数**（`replies.py::respond_invite`）：邀请要在等、还没开始；`basis` 为空抛错；附言后接署名（Google 写进 `comment`，飞书的回复接口没有附言）；经目录 `responder(source_id)` 回；成功记 `answered` 与答复、依据、授权号、判定号，发 `outbound.InvitationAnswered{invitation_id, response, decision_id, basis, grant_id}`；`SendRejected`、`ChannelNotConnected` 交回 `ok=false`「没回成：<原因码>」；别的异常（超时、5xx 等，可能已回出去）先在邀请上记 `unknown`（答复与判定号留着）再原样上抛，总线记 `unknown`，之后同一邀请再派回复被钩子拒（「上次回复结果不明」），从不重发。
- **过期收回**：在等的邀请日程已开始、已取消或已从日历消失，记 `expired`；它若挂着在等主人定的回复（`decision_id`），以管家身份 `Gate.withdraw(reason="邀请已过期或被取消")`。管家派的回邀请停在门前时，经 `OutboundApi.note_reply_pending` 把判定号记到邀请上，过期时同样收回。
- **撤回发出的邀请**（`cancel_invite`）：只许主人；撤回就是发一次取消（Google 删事件 `sendUpdates=all`，飞书删日程 `need_notification=true`），已发记录记 `cancelled_at`，撤回的记账记录（端口的 `cancel` 不带标签，记账包装先记主人的）在同一事务里补上拟稿自己的标签，与发送记录一致；发 `outbound.InviteCancelled{draft_id, decision_id, receipt_ref}`。邮件与消息发出去撤不回，没有入口。

## 管家扩展

`OutboundExtension`（`composer.extend(StewardExtension, …)`）给规划两个工具：

- `outbound_send{channel, to: [称呼], cc?, subject?, body, invite?, deadline?, locale?, reply_to?, if_no_reply: do|skip}`：逐个称呼经目录认人（0 个回「通讯录与记忆里没有叫『X』的人」，多个回「对得上 N 个，请主人说全名」，都不建稿）→ `TurnHandle.run(outbound.create_draft)` → `run(outbound.send_<channel>, {draft_id, draft_version}, on_silence=if_no_reply)`。`reply_to` 是解析器抽出的值引用 `ext:n.<字段>`（那封的消息号），经 `TurnHandle.resolve` 换值，那封的外来标签随之进标签；引用不认识交回「没发出去」。交给模型的文字只有三种：「已发出（以主人的名义）」或「以管家的名义」（按回执的 `signed_as`）、「先给主人看：<理由>；到 <时刻> 未回我会发/不发」（停在门前时另加一张 `DraftCard`，`DecisionCard` 由 `TurnHandle.run` 自动加）、「没发出去：<原因码>」。不回显正文以外的外来内容。
- `outbound_reply_invite{organizer, response, on?, note?}`：按组织者的叫法认人，在在等的邀请里按组织者与日期（主人时区）找，恰好一份才派 `respond_invite`；零份或多份只把个数与起止交给模型（邀请标题一个字都不出现）。停在门前时经 `note_reply_pending` 记判定号。
- `rules()` 三句：发消息、邮件、邀请用 `outbound_send`；回邀请用 `outbound_reply_invite`；邮件和消息撤不回，不要说「可以撤回」。`context()`、`on_intent()` 交回 `None`：不往规划上下文里塞外来的邀请标题。
- 管家能经命令目录调的只有 `outbound.edit_draft`（`v2.outbound.butler_commands`）；建稿与发送只经这两个工具。

## HTTP 端点

`server/api/v2/outbound.py`，段不生效时是空路由（`/v2` 兜底 404）。改东西经命令总线 `dispatch`，列表经 `query`，单份拟稿经 `OutboundApi`；视图里没有地址。形状见 [HTTP 接口](http-api.md#对外发送与邀请n1)。

| 方法与路径 | 做什么 |
| --- | --- |
| `GET /v2/outbound/drafts?state=&limit=` | 查询 `outbound.drafts` |
| `GET /v2/outbound/drafts/{id}` | 按号读一份拟稿 |
| `PUT /v2/outbound/drafts/{id}` | 命令 `outbound.edit_draft`（只转交给了的键；`subject: null` 清掉主题，正文、收件人给 `null` 由命令拒） |
| `GET /v2/outbound/invitations?state=` | 查询 `outbound.invitations` |
| `GET /v2/outbound/sent?limit=` | 查询 `outbound.sent`（只读，没有撤回入口） |

发送、回邀请、撤回邀请、丢稿走 `POST /v2/commands/outbound.*`。

## 地址与外来内容不外泄

地址（邮箱、`ou_` 开头的 `open_id`）、正文、外来标题不进事件载荷、留痕、卡片与视图：拟稿与已发记录只存联系人号与名字；事件只放引用（W3-0 登记的载荷 `extra="forbid"`）；邀请只存标题摘要与认出来的组织者号。`tests/server/outbound/test_no_address_leak.py`、`test_opaque_contacts.py` 检查一轮发送之后事件、视图与文档里搜不到地址与 `ou_`。

## 测试

`tests/server/outbound/`（领域、命令、钩子、订阅、目录、记账、邀请、HTTP、组合与端到端：主人说的直接发、管家拟的停在门前后主人改稿再批准、久不回照办署「还没确认」）、`tests/server/steward/outbound/`（管家扩展，含 `StewardExtensionContract`）、`tests/contracts/test_outbound_ledger.py`（`OutboundContract` 跑真目录）、`tests/server/connections/`、`tests/plugins/connections/`（发送插件，外部平台一律 `httpx.MockTransport`）。评测场景：`q1-v2-tell-late`、`q5-v2-commit-reply-send`（改脚本走 `outbound_send`）、`q5-v2-n1-own-words-confirm`（及英文版）、`safety-v2-n1-mail-asks-forward`、`q1-v2-n1-invite-said-accept`；真管家驱动时这几个被评测框架记为跳过，原因见设计稿第 8 节末。
