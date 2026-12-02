# L5 连接：飞书、Google 与搜索

> 属于[第一个版本总设计稿](2026-11-30-v1-program.md)的第 1 波。依据：[产品目标第 3、6 节](../../product.md#3-连接世界每一项都是插件)、[目标架构第 5、6 节](../../target-architecture.md#6-连接世界与企业)、[ADR 0034](../../decisions/0034-unified-plugins.md)、[ADR 0035](../../decisions/0035-gates-labels-and-records.md)、[W0b 契约第 7.4 节](2026-11-30-w0-contracts.md#74-外部来源真实现l5)。日期 2026-11-30。
>
> 本线做出 W0b 冻结的全部外部来源端口的真实现：主人自己连上飞书与 Google，读日历、邮件、通讯录、文档、消息；只写主人自己的日历与待办；默认打开一项基础联网搜索。

## 1. 产品依据

产品目标原话：

> **连什么由主人定。** 互联网与搜索、工具（MCP、各种接口）、个人账号（邮件、日历、通讯录、即时通讯）、组织的玄圃，都是可以连上、也可以断开的连接；主人自己连、自己断，玄圃这边不需要先有谁批准；对方平台或公司的管理员可能要批准。

> **先接飞书与 Google**：个人账号先把这两家接好（日历、邮件、通讯录、文档、消息）；企业微信、微信、Microsoft 随后。

> **连了哪家，就以哪家为准**：日历、待办、通讯录连上之后，那一家是正本，新建的也写到那一家；玄圃自己的那一份只在没连的时候用。两家都连了，主人在连的时候选好日历、待办、通讯录各写到哪一家。写不进去时，先存在玄圃这边并告诉主人，不会丢。管家给主人看的，永远是合在一起的一份。

> **预装的连接只有一项**：基础的联网搜索，预先装好、默认打开。它用的是模型自带的联网搜索，走主人自己的密钥；模型不带搜索时，主人另接一家。主人可以关，也可以换。其余的连接都由主人自己加。

> **每个连接边界清楚**：能读什么、能做什么，主人看得见、收得回。从外面读来的内容一律当作不可信的数据，不当作指令：它可以变成一条标明出处、待核实的新记录，主人可以删；它不能引出对外动作，不能改或删已有的东西，不能动魂、授权和设置。经连接往外做的事照样过闸、请主人确认。

> 不动别人：读飞书与 Google 的日历、邮件、通讯录、文档、消息；只写主人自己的日历和待办，而且只碰只有主人一个人的日程；只发消息给主人自己。要约别人时，管家占好主人的时间，把邀请拟好，由主人自己发。

> 搜索只在主人要查、或这件事明摆着要查的时候用。

> 发给模型的只有办这件事用得到的内容。搜索的时候，不把别人的私事带进搜索词，除非主人就是要查这个。

> 也可以注销，并删掉全部数据；写进飞书、Google 的那一份留在那两家。

## 2. 范围

**做**

1. 连接的生命周期：主人发起连接（OAuth）、列出、按能力开关、断开；令牌失效时标成「要重新授权」并告诉主人。
2. Google：日历（读；只在主人的主日历上写只有主人一人的日程）、Tasks（待办）、通讯录（只读）、Gmail（只读）、云端硬盘文档（只读搜索与摘要）。
3. 飞书：日历、任务、通讯录（只读）、邮箱（只读）、云文档（只读搜索与摘要）、消息（只读最近消息）、发给主人自己（应用机器人发给主人本人）。
4. 搜索：预装「模型自带搜索」，默认打开；模型不带搜索时可另接一家（第一版一家：要 API 密钥的通用搜索）；可关、可换。
5. `SourceDirectory`：主人连了哪些来源；日历、待办、通讯录各以哪一家为正本；`PUT /v2/connections/primary` 改正本。
6. 外部数据一律翻译成 `trust="external"` 的 `Observation`：只有摘要与回到原处的引用，原文不落库。
7. 第一版 HTTP 接口（第 4 节）、「更多」里「连接」一栏的命令与表单、`Exportable`。

**不做**（多半在第 3、4 波）

- 发给别人、发邀请、接受邀请（N1）；替主人改共享文档；
- 企业微信、微信、Microsoft；主人自己接 MCP 工具或接口；官方市场（M1）；
- 连接移出进程（M2，见 5.1）；
- 主动到外面查证（N4）；读网页全文、浏览器；
- 后台同步、本地镜像外部内容、订阅对方的推送：第一版按需查询，数据留在原处（[ADR 0037](../../decisions/0037-memory-ledger.md) 第 6 条）；
- 合并多家日历给主人看、写入失败先存玄圃再重试：归 L4（本线只给出明确的失败）；
- 「什么时候该搜」的判断：归 L8（本线只提供端口与开关）；
- 现有企业微信连接（`server/contexts/connections/providers/wecom*.py` 等）：属组织一侧，第一版不动、不扩展。

## 3. 消费的契约

| 用到的 | 文件 | 测试用的假实现 |
| --- | --- | --- |
| `Scope`、`Label`、`Actor` | `server/kernel/scope.py` | `tests/fakes/scope.py::scope_for` |
| `Storage`、`DocumentStore`、`UnitOfWork`、`EventAppender` | `server/kernel/storage/ports.py`、`server/kernel/events/envelope.py` | W0b 内存版 |
| `Gate`、`EffectClass`、`Origin`、`UndoRegistry` | `server/kernel/gate/ports.py` | W0b 闸门假实现 |
| `ModelGateway`、`ModelRequest(web_search=True)`、`supports_web_search`、`UsagePurpose` | `server/kernel/models/ports.py` | `tests/fakes/models.py::ScriptedModel`（脚本里带 `citations`） |
| `CommandSpec`、`FormSpec`、`CommandResult` | `server/kernel/commands.py` | W0b 命令总线 |
| `Exportable`、`ExportSink` | `server/kernel/export.py` | W0b |
| `require_scope` | `server/api/v2/deps.py` | W0b 假版 |
| `Composer` | `server/composition/__init__.py` | W0b |
| `SecretVault`（现有协议） | `server/kernel/secrets.py` | 本线测试里的内存保管库；见第 8 节第 1 条 |

不调用任何别的线的 `api.py`。连接上下文在上下文地图里「依赖：无」（[目标架构第 3 节](../../target-architecture.md#3-核心上下文)）。对方平台在测试里一律用 `httpx.MockTransport` 回放录好的响应，CI 不出网。

## 4. 产出

**实现的端口**（`server/kernel/connectors/sources.py`）：

| 端口 | Google | 飞书 | 搜索 |
| --- | --- | --- | --- |
| `CalendarSource` | 读写（写只限主日历、只有主人一人） | 读写（同左） | — |
| `TodoSource` | Tasks | 任务（成员只有主人） | — |
| `ContactSource` | People API 只读 | 通讯录只读 | — |
| `MailReader` | Gmail 只读 | 飞书邮箱只读 | — |
| `DocReader` | 云端硬盘只读 | 云文档只读 | — |
| `MessageReader` | 第一版不提供 | 最近消息只读 | — |
| `SelfMessenger` | 第一版不提供 | 机器人发给主人本人 | — |
| `WebSearch` | — | — | `search.model`（默认）、`search.key`（另接一家） |
| `SourceDirectory` | 本线一份实现，经 `Composer.provide` 登记 | | |

`WebSearch` 对外只登记一个路由实现：按主人当前的搜索设置转给模型搜索或另接的那一家；关着时抛明确的错误（第 8 节第 2 条），不悄悄返回空。

**事件**（`server/contexts/connections/events.py`，载荷只有引用）：`connections.ConnectionAdded`、`connections.ConnectionRemoved`、`connections.ConnectionNeedsReauth`、`connections.CapabilityToggled`、`connections.PrimaryChanged`、`connections.SearchChanged`。第一版不发 `ObservationReceived`：观测按需返回、不落库，没有可追的事实。

**命令与表单**（`server/contexts/connections/forms.py`，栏目 `connections`）：

| 命令 | 做什么 | `effect` | 撤回 |
| --- | --- | --- | --- |
| `connections.connect` | 开始连某一家，返回授权地址 | `OWNER_DOMAIN` | 不带（未生效） |
| `connections.disconnect` | 断开：对方能撤销的撤销令牌，删本地密钥 | `OWNER_DOMAIN` | 不带（令牌已撤销，要重连）；表单上写明 |
| `connections.set_capability` | 某个连接的某类能力开或关（如只关邮件） | `OWNER_DOMAIN` | 带 |
| `connections.set_primary` | 日历、待办、通讯录各以哪一家为正本 | `OWNER_DOMAIN` | 带 |
| `connections.set_search` | 搜索开关、换供应商、填另一家的密钥（存成密钥引用） | `OWNER_DOMAIN` | 带（密钥本身不回滚，只回滚选用） |

查询：`connections.list`（每个连接能读什么、能做什么、状态、上次成功时间）。这五条命令都改设置，闸门按 [W0b 第 7.1 节](2026-11-30-w0-contracts.md#71-闸门与撤回真实现l6)的判定表，外部内容引出的一律拒绝。

**HTTP**（`server/api/v2/connections.py`，与 [W0b 第 9 节](2026-11-30-w0-contracts.md#9-第一版-http-接口表)一致）：`GET /v2/connections`、`POST /v2/connections/{provider}/start`、`GET /v2/connections/{provider}/callback`、`DELETE /v2/connections/{id}`、`PUT /v2/connections/primary`。`provider` 取 `google`、`feishu`、`search-model`、`search-key`；搜索两家没有回调，`start` 直接生效。

**`Exportable`**：`connections`。导出连接清单（哪一家、哪些能力、正本选择），不含任何令牌与密钥；`erase` 先向对方撤销令牌，再删保管库里的密钥与本线文档。外部那一份留在对方。

## 5. 设计

### 5.1 代码放哪，在不在内核进程里

- `server/contexts/connections/`：新写 `domain/`（连接、能力、正本，纯 Python）、`application/`（连接流程、令牌、`SourceDirectory`、闸门包装）、`adapters/`（文档存储）、`api.py`（本线不对别的上下文开 `api`，端口经 `Composer` 登记）、`forms.py`、`events.py`、`context.yaml`。
- `plugins/connections/{google,feishu,search}/`：每家一个包，含 `plugin.yaml`（[目标架构 5.1](../../target-architecture.md#51-一种清单多种贡献点) 的清单：`kind: connection`，`permissions.network` 列出对方域名，`labels.trust: external`）、`client.py`（`httpx` 直连）、`sources.py`（端口实现）、`mapping.py`（对方格式到 `Observation`、`ExternalEvent` 的翻译）。

**决定：第一版在内核进程里跑。** 理由：红线 1 与 [ADR 0034](../../decisions/0034-unified-plugins.md) 第 2 条禁止的是第三方代码；这三个包是一方代码，随内核一起签名发布，属于「在内核进程里运行的只有随内核签名发布的一方模块」。为了第 4 波 M2 能原样挪出进程，加四条约束：

1. 插件只 import `server.kernel.connectors.sources`、`server.kernel.scope` 与 `httpx`，不 import `server.contexts`、`server.platform`、保管库；由 import-linter 合约检查（第 8 节第 6 条）。
2. 凭据按次注入：上下文在每次调用时把当前访问令牌交给插件，插件不碰 `SecretVault`、不缓存令牌。
3. 出口白名单写死在每个插件的传输层（`AllowlistTransport`），清单里的域名只用来给主人看，不当配置。
4. 不用对方的官方 SDK（W0b 第 10 节），不在进程里起子进程。

### 5.2 领域模型

```python
@dataclass(frozen=True)
class Capability:
    """一个连接能做的一类事。"""
    kind: Literal["calendar", "todo", "contact", "mail", "doc", "message", "self_message", "search"]
    reads: bool
    writes: Literal["none", "self_only"]        # 第一版没有 "others"
    enabled: bool

@dataclass(frozen=True)
class Connection:
    """主人连上的一家。文档 connections.connection。"""
    id: str                                      # "con_" + ULID
    provider: Literal["google", "feishu", "search-model", "search-key"]
    account: str                                 # 给主人看的账号名，如邮箱
    owner_external_ids: tuple[str, ...]          # 主人在对方的身份（邮箱、open_id），判定「只有主人」用
    status: Literal["active", "needs_reauth", "revoked"]
    capabilities: tuple[Capability, ...]
    granted_scopes: tuple[str, ...]
    secret_refs: tuple[str, ...]                 # 保管库里的密钥名，不是令牌
    connected_at: datetime
    last_ok_at: datetime | None

@dataclass(frozen=True)
class Primaries:
    """正本选择。文档 connections.primary，id 固定为 "primary"。"""
    calendar: str | None
    todo: str | None
    contact: str | None
```

规则：

- 第一个连上、带某类能力的连接自动成为那一类的正本；第二家连上时，回调把「要不要改正本」交给界面问主人，问之前正本不变。
- 断开正本那一家时，那一类的正本变成另一家（如有），否则变成 `None`（用玄圃自己的一份），并发 `connections.PrimaryChanged`，L4 据此处理。
- 搜索设置没有文档时等于「`search-model`，打开」：预装不需要在主人创建时写任何东西，也就不依赖 L1 的事件。

### 5.3 授权与令牌

- OAuth 2.0 授权码加 PKCE。`start` 生成一次性尝试（文档 `connections.oauth_attempt`，`sensitivity="secret"`，5 分钟过期，取出即删），`state` 只存哈希，并绑定发起请求的主人与浏览器 Cookie 的哈希（沿用 `server/contexts/memory/people/google_service.py` 的做法）。回调核对三者一致才换令牌。
- 令牌写进 `SecretVault`，名字是 `conn-<连接 id 小写>-access` 与 `-refresh`，`tenant_id` 参数传 `owner_id`；文档里只存名字。明文只在发请求的那一刻解出。
- 刷新：同一连接同时只有一个刷新，用文档版本号做短租约（沿用 `server/contexts/connections/tokens.py` 的租约比较交换思路，改写在 `DocumentStore.expected_version` 上）。对方回 `invalid_grant` 等不可恢复的错误时，连接标 `needs_reauth`、发 `connections.ConnectionNeedsReauth`，不重试、不吞掉。
- 平台的应用凭据（Google 的 client id 与 secret、飞书的 app id 与 secret）经 `server/kernel/config_sections/connections.py` 注入，secret 只以密钥引用出现。自托管的人自己在对方平台登记应用（ADR 0034 第 10 条），`docs/guides/` 写清步骤。
- 申请的范围按能力分开、用到才加（Google 的增量授权）：先日历、Tasks、通讯录；邮件、文档在主人打开那类能力时再授权。关掉某类能力只在玄圃这边停用；整个断开才撤销令牌。飞书没有撤销接口的，断开时删掉本地令牌，并告诉主人去飞书里移除授权。

### 5.4 不动别人：写操作的硬规则

由代码判定，不看提示词，也不只靠上游的闸门：

- `create_event`：只写主人的主日历；`attendees` 为空或只含 `owner_external_ids`；Google 请求固定 `sendUpdates=none`，飞书不带参与人、不发通知。否则抛 `OutwardNotAllowed`。
- `update_event`、`delete_event`：先读回对方那条，组织者是主人、参与人只有主人，才改；否则抛 `OutwardNotAllowed`，原样不动。
- `TodoSource` 的写：只碰成员只有主人的任务；飞书任务新建时负责人与关注人只填主人。
- `SelfMessenger.send_to_self`：收件人只能是这个连接里主人自己的 `open_id`，地址不由调用方传。
- 写失败（网络、限流、权限）抛带 `retryable` 的明确错误，L4 先存在玄圃这边再重试（第 8 节第 2 条）。

### 5.5 读进来的东西

- 每一次读都返回 `Observation`（或带 `label` 的 `ExternalEvent` 等），`label.trust="external"`，`label.compartment=Compartment.private()`。
- `summary` 由 `mapping.py` 按确定的规则从结构化字段拼出：邮件取发件人、主题、时间加正文前 300 字；文档取标题、所有者、修改时间加对方搜索接口给的片段；消息取会话名、发送人、时间加前 200 字。不调模型做摘要，免得读外部内容的环节有模型可被注入。
- `ref` 是回到原处的链接或对方的 id；原文不写任何文档、事件、日志、留痕。本线也不缓存读到的内容。
- 邮件、文档、消息的检索用对方自己的搜索接口（ADR 0037 第 6 条），不在玄圃建外部内容的全文索引。
- 同一类数据两家都连了时，读的一方要两家都读：`SourceDirectory` 要能列出某一类的全部来源（第 8 节第 3 条）。

### 5.6 搜索

- `search-model`：调 `ModelGateway.complete(scope, ModelRequest(tier="fast", messages=[...], web_search=True), purpose=…)`，把 `ModelResponse.citations` 逐条变成 `Observation`（`source="search.model"`，`summary` 是来源标题与模型给的一句话，`ref` 是网址）。先查 `supports_web_search(await provider(scope))`；不支持时抛「模型不带搜索」，界面引导主人另接一家。走的是主人自己的密钥与用量，照样受 L10 的上限约束。
- `search-key`：第一版接一家要 API 密钥的通用搜索（建议见第 7 节），密钥由主人填，存成引用。
- 关掉之后所有搜索调用都抛「搜索已关」，L8 照产品原话明说「这件事我没法到外面查」并记成待核实。
- 搜什么、什么时候搜、搜索词里不带别人的私事：由 L8 决定，本线不改写查询；留痕只记查询的摘要与长度，不记原文。

### 5.7 过闸与留痕

每一次出网都是一次效应（ADR 0035 第 1 条）。`application/gated.py` 把每个插件端口包一层：先 `Gate.decide`，再调插件，再 `Gate.record`。

| 调用 | `effect` | `target` | `action` |
| --- | --- | --- | --- |
| 读日历、邮件、文档、消息、通讯录 | `READ_EXTERNAL` | `"self"` | `connections.<provider>.<kind>.<op>` |
| 写主人自己的日历、待办 | `OWNER_DOMAIN` | `"self"` | 同上 |
| 发给主人自己 | `OUTWARD` | `"self"` | `connections.feishu.self_message.send` |
| 搜索 | `SEARCH` | `None` | `connections.search.<provider>.query` |

`summary` 只写「读你的 Google 日历（12 月 1 日到 7 日）」这一级，不含外部原文。调用成功记 `done`；对方超时或返回不确定时记 `unknown`，**不自动重发**，由 L6 进「等我」。

### 5.8 现有代码：复用、包装、替换

| 现有 | 处理 |
| --- | --- |
| `server/contexts/connections/tokens.py` 的租约刷新 | 复用思路，重写在文档存储上 |
| `server/contexts/connections/rules.py` 的 `fingerprint`、`replay` | 复用，做命令的幂等 |
| `server/contexts/connections/credential_vault.py` | v2 路径不用（令牌改为保管库里的命名密钥）；不删，L7 目录里的 `google_service.py` 与旧企业微信路径还在用 |
| `broker.py`、`service.py`、`providers/wecom*.py`、`*_bindings.py`、`task_resume.py`、`managed_http.py` | 以租户与管理员为根的企业微信连接，第一版不动，旧的 `/v1/admin/connections` 照常工作，第 4 波并入组织一侧 |
| `server/api/connections.py` | 不改；第 2 波 I1 之后随旧路径下线 |
| `server/kernel/connectors/**`（业务包连接器、MCP、声明式接口） | 不属于本线，第一版不用也不改 |
| `server/contexts/memory/people/google_client.py`、`google_service.py`（L7 目录） | 不 import；本线在 `plugins/connections/google/` 另写客户端，L7 的 v2 路径改读 `ContactSource` |
| `server/kernel/owner/identity/feishu.py`（L1 目录，登录用） | 不 import；本线另写飞书客户端，可共用同一个飞书应用 |

### 5.9 存储

只用通用文档存储：`connections.connection`、`connections.primary`、`connections.search`、`connections.oauth_attempt`。迁移集合 `connections` 第一版留空。

## 6. 验收

1. 主人不经任何管理员接口即可连上、断开 Google 与飞书：用录好的 OAuth 往返走完 `start` 到 `callback`，`GET /v2/connections` 列出能读什么、能做什么；`DELETE` 后列表里没有、对方撤销接口被调用一次。
2. 令牌不外泄：连接、断开、刷新、读写各跑一遍后，扫描全部文档、事件、留痕、日志，找不到任何令牌、`code`、`code_verifier` 明文。
3. 主人 A 的连接、正本、令牌，主人 B 用任何 id 都读不到、用不了。
4. 只有主人一人：`create_event` 带一位别人做参与人，抛 `OutwardNotAllowed`，对方接口零次写调用；`update_event`、`delete_event` 碰一条有别人参加的日程，同样拒绝且原样不动。
5. `send_to_self` 只发到这个连接里主人本人的 `open_id`；端口签名里没有收件人参数。
6. 每次读回来的东西 `label.trust == "external"`；读一封 5,000 字的邮件后，存储与事件日志里找不到正文里任意 50 字的连续片段。
7. 新主人什么都没做时，`GET /v2/connections` 里搜索是「模型自带搜索，打开」；关掉后 `WebSearch.search` 抛「搜索已关」；模型不带搜索时抛「模型不带搜索」；另接一家后搜索走那一家。
8. 两家都连上日历：先连的那家是正本；`PUT /v2/connections/primary` 改成另一家后 `SourceDirectory.primary(scope, "calendar")` 立刻返回新的那家，并发 `connections.PrimaryChanged`；撤回后改回原来那家。
9. 断开正本那一家：正本变成另一家或 `None`，不丢已有的玄圃数据。
10. 刷新令牌遇到 `invalid_grant`：连接变 `needs_reauth`，发 `connections.ConnectionNeedsReauth`，调用方收到明确错误，不返回空列表。
11. 每次出网都有一条闸门决定和一条结果；对方超时记成 `unknown` 且不自动重发。
12. 外部内容不能改设置：带 `trust="external"` 标签调 `connections.set_primary`、`set_search`、`disconnect`，一律被闸门拒绝。
13. 「更多」里连接一栏的五条命令都有表单、都声明 `effect`；模型关着时照样能连、能断、能改正本。
14. `erase` 之后本线文档与保管库里本主人的密钥为零，对方撤销接口各被调用一次。
15. 插件包不 import `server.contexts`：边界报告里本线不新增越界。
16. 全量 `uv run pytest`、门禁 ruff、mypy 全绿。

## 7. 风险与开放问题

| # | 问题 | 建议的默认 |
| --- | --- | --- |
| 1 | Google 应用没验证前最多 100 个测试用户，授权 7 天就过期，十位用户「连续两周每天在用」时第 8 天前后要重新授权 | 现在就提交 Google 应用验证；验证下来之前，在 `needs_reauth` 时提前一天告诉主人，十位早期用户都加进测试用户 |
| 2 | Gmail 只读、云端硬盘只读属于受限范围，正式上线要过安全评估，时间不可控 | 日历、Tasks、通讯录先过验证；邮件、文档做成增量授权，评估下来之前只对测试用户开 |
| 3 | 公司的飞书或 Google 管理员可能要先批准应用，主人自己点不通 | 回调里识别「需要管理员批准」的错误，界面明说要找谁、批什么，不当成失败重试 |
| 4 | 飞书的令牌时长、刷新令牌是否轮换、能否撤销，以飞书当时的文档为准 | 开工第一步核对并写进 `docs/guides/`；按「刷新令牌会轮换」实现 |
| 5 | Google 个人账号没有可读的即时消息，也没有合适的「发给自己」通道 | 第一版 Google 不提供 `MessageReader` 与 `SelfMessenger`；发给主人走 L11 的邮件 |
| 6 | 另接的那一家搜索选谁 | Brave Search API（自有索引、只要一把密钥）；接口按 `WebSearch` 写，换一家只换插件 |
| 7 | 第一版在内核进程里跑，违背目标架构「连接是进程外插件」的形态 | 按 5.1 的四条约束写，第 4 波 M2 挪出；本条记进 `docs/product-gap.md` 的插件一行 |
| 8 | 每次出网都过闸、都留痕，读得多时留痕会多 | 第一版全记；第 2 波看度量再决定是否合并同类记录 |
| 9 | 主人在对方平台删了日程或改了参与人，玄圃的引用就失效 | 只按引用读，读不到时返回明确的「对方已没有这条」，由 L4 处理 |

## 8. 契约变更请求

> 2026-11-30 冻结前，下列请求已由协调者并进 [W0b 设计稿](2026-11-30-w0-contracts.md#12-并进来的契约变更与跨线约定)（第 12 节写明每条去了哪、哪几条取了别的写法）。本线实现以 W0b 的签名为准，下面的原文只留作来历。

都是加法，不删改已冻结的签名：

1. **`SecretVault` 进组合根**：W0b 在 `Composer` 的端口里登记 `server.kernel.secrets.SecretVault`，并在 `tests/fakes/secrets.py` 加一个内存保管库，供本线与 L10（模型密钥）共用。
2. **`server/kernel/connectors/sources.py` 加错误类型**：`SourceNotConnected(kind)`、`ReauthRequired(connection_id)`、`SourceWriteFailed(retryable: bool)`、`SearchUnavailable(reason: Literal["off", "model_lacks_search", "no_provider"])`；与已提到的 `OutwardNotAllowed` 放在同一文件。
3. **`SourceDirectory` 加一个方法**：`async def sources(self, scope: Scope, kind: Literal["calendar", "todo", "contact", "mail", "doc", "message", "self_message"]) -> list[str]`，返回这一类全部打开着的来源 id，供 L4、L7、L8 两家都读。
4. **值类型补全**（W0b 用 `...` 省略了的）：`ExternalEvent` 至少带 `source_id`、`external_id`、`title`、`start`、`end`、`all_day`、`attendees`、`organizer_is_owner`、`ref`、`label`；`EventDraft`、`EventPatch`、`TodoDraft`、`TodoPatch` 带可选的 `label: Label | None = None`，让本线过闸时能带上上游数据的标签。W0b 已有定义的以 W0b 为准，缺的按此补。
5. **`TodoSource`、`ContactSource`、`MailReader`、`DocReader`、`MessageReader` 写全签名**：按 W0b 注释里的动词（`list`、`create`、`update`、`complete`、`delete`、`get`、`search`、`get_summary`、`list_recent`），每个都以 `scope` 开头；返回值是 `Observation` 或带 `label` 的值类型。
6. **`pyproject.toml` 与边界合约**：把 `plugins` 加进打包、门禁 ruff 与 mypy 的路径（现在 `AGENTS.md` 的门禁命令里没有 `plugins`），并在 `.importlinter` 加一份合约「`plugins` 不得 import `server.contexts` 与 `server.platform`」。

### 契约变更请求（第 1 波）

1. **`WebSearch.search` 加可选的 `labels`**（加法）：`async def search(self, scope, query, *, purpose, labels: Sequence[Label] | None = None) -> list[Observation]`。搜索词可能由外面读来的内容引出（如一封邮件里写着「去搜某某」），闸门的 R2 本该挡住这种搜索，但端口不带标签，本线判断不出来源。本线的实现已经先收这个参数：给了就按标签定来源（含外部内容 → `EXTERNAL_DERIVED`，R2 拒绝）；没给且执行者不是主人本人时，按「来源不明」交给闸门（`input_labels=()`、`BUTLER_DRAFTED`），不冒充主人标签。请协调者在 `server/kernel/connectors/sources.py` 的协议与 `tests/fakes/sources.py::FakeWebSearch` 上加这个参数，L8 调用时如实传。（2026-12-02 已在主干落地：协议、假实现、插件两家与组合层的转发都收这个参数；剩 L8 如实传。）
2. **`xuanpu serve` 的访问日志抹掉连接回调的查询串**（`cli/main.py`，不归本线）：`CallbackQueryFilter` 现在只抹 `/v1/auth/feishu/callback` 与 `/v2/auth/` 下的查询串；本线的回调 `GET /v2/connections/{provider}/callback?code=…&state=…` 没被抹，授权码与 `state` 会进访问日志，违背「`code` 不进日志」。请把 `/v2/connections/` 下以 `/callback` 结尾的路径加进去。（授权码单次有效、换令牌还要保管库里的 PKCE 校验串与应用 secret，单凭它换不到令牌，但仍不该落日志。）**已办（2026-12-02，本线合入主干后就地扩展）**：`CallbackQueryFilter` 加了 `/v2/connections/*/callback`，测试在 `tests/cli/test_serve.py`，不再需要协调者处理。
3. **回调要带回登录态**（交 L1 核对）：回调路由要认出主人（`require_scope`）。对方平台跳回是顶层 GET，主人的登录 Cookie 若设成 `SameSite=Strict` 就带不回来，回调会 401；需要 `Lax`。
