# L5 连接：实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 做出 W0b 第 7.4 节全部外部来源端口的真实现：主人自己连上飞书与 Google（OAuth + PKCE），读日历、待办、通讯录、邮件、文档、消息；只写主人一个人的日历与待办；只发消息给主人自己；默认打开「模型自带搜索」，可关、可换成要密钥的一家。

**Architecture:** 对方平台的协议代码放 `plugins/connections/{google,feishu,search}/`（一方代码，进程内，只 import `server.kernel.connectors.sources` 等少数内核端口与 `httpx`，令牌按次经 `GrantSource` 注入）；连接的生命周期、令牌、正本、搜索设置、过闸包装放 `server/contexts/connections/` 的 `domain/ application/ adapters/`（旧的企业微信文件不动）；经 `server/composition/connections.py` 交出 `SourceDirectory` 与 `WebSearch` 两个端口、登记六条命令一条查询与 `Exportable`；HTTP 在 `server/api/v2/connections.py`，只经 `CommandBus`。

**Tech Stack:** Python 3.12、pydantic v2、httpx（测试一律 `httpx.MockTransport`，不出网）、W0b 文档存储与事件日志、L6 真闸门 `GovernedGate`（集成测试用）与 `tests/fakes/gate.py::TableGate`（其余）。

**Spec:** [`docs/superpowers/specs/2026-11-30-v1-l05-connections.md`](../specs/2026-11-30-v1-l05-connections.md)；契约以 [W0b](../specs/2026-11-30-w0-contracts.md) 第 6、7.1、7.2、7.4、7.5、9、10 节为准。

## Global Constraints

- 所有模块顶部 `from __future__ import annotations`；全部 module / class / function 写中文 docstring；文件 ≤ 800 行（警戒 500）、函数 ≤ 80 行、圈复杂度 ≤ 10；禁止 silent fallback；业务代码禁止 `os.getenv`；注释与 commit message 用中文，末尾 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。
- 只改本线名下：`server/contexts/connections/**`（旧文件不改）、`plugins/connections/**`、`server/api/v2/connections.py`、`server/kernel/config_sections/connections.py`、`server/composition/connections.py`、`tests/server/connections/**`、`tests/plugins/connections/**`、新建的 `tests/contracts/sources_suite.py` 与 `tests/contracts/test_sources_contract.py`、`docs/architecture/connections.md` 与 `docs/guides/` 里描述本线的段落。不改 `tests/contracts/test_sources_port.py`、`tests/fakes/**`。
- 插件包（`plugins/connections/**`）只许 import：标准库、`httpx`、`plugins.connections.*`、`server.kernel.connectors.sources`、`server.kernel.scope`、`server.kernel.errors`、`server.kernel.models.ports`（搜索要 `ModelGateway`、`UsagePurpose`）。比设计稿 5.1 第 1 条多了后两个纯类型模块，计划在此登记这条取舍。不碰 `SecretVault`、不缓存令牌、不起子进程、不用官方 SDK。
- 出口白名单写死在插件代码（`AllowlistTransport`），只放 `https`；`plugin.yaml` 里的域名只给主人看。
- 从外面读来的一律 `label=EXTERNAL_LABEL`；原文（邮件正文、文档内容、消息内容、令牌、`code`、`code_verifier`）不写任何文档、事件、留痕、日志。
- 第一版开关 `v1.enabled` 默认关；新路径只在 `/v2/` 下。不新增跨上下文 import、不新增 kernel→contexts 依赖；`scripts/ci/boundaries.sh` ≤ `BROKEN_CONTRACTS=3 VIOLATIONS=389`。
- 工具用绝对路径：`PY=/Volumes/ExternalSSD/Codes/LuramoX/xuanpu/.venv/bin/python`；在工作树 `/Volumes/ExternalSSD/Codes/LuramoX/xuanpu/.worktrees/l05-connections` 里跑；git add/commit 要在沙盒外跑。

## 定下来的取舍（实现者照此，不再另想）

1. **一位主人每家最多一个连接**。再连同一家 = 重新授权或加授权（增量），更新原连接，不新建。
2. **来源 id 全局固定**：`f"{provider}.{kind}"`，如 `google.calendar`、`feishu.self_message`；搜索是 `search.model`、`search.key`。`SourceDirectory.get(source_id)` 返回过闸包装后的对象；对象在每次调用里按 `scope` 找这位主人的连接与令牌。
3. **默认授权的能力**：Google `calendar, todo, contact`；飞书 `calendar, todo, contact, self_message`。`mail, doc, message` 是增量授权：主人再调 `connections.connect`（带 `capabilities=[...]`），回调后合并授权范围并打开这几类。`connections.set_capability` 打开一类还没授权的能力 → `ok=False`、`data={"needs_authorization": True}`、`reason="这一类还没授权：请先在连接里加上它"`。
4. **第六条命令 `connections.complete`**（加法）：OAuth 回调经命令总线办，换令牌这次出网由这条命令的闸门判定覆盖，留痕一处；表单字段 `code`、`state`（可手动粘贴兜底），`browser_hash` 是可选字段、不进表单。
5. **令牌与密钥名**：`secret_name(connection_id, kind)` → `conn-<ULID 小写>-<access|refresh|apikey>`（连接 id 是 `con_<ULID>`，下划线不合密钥名规则，所以去掉前缀）；授权尝试的 `code_verifier` 存 `conn-att-<state 哈希前 40 位>`；`tenant_id` 一律传 `scope.owner_id`（影子租户）。平台应用的 secret 存在 `v1.connections.app_secrets_tenant`（缺省 `"platform"`）租户下，名字由配置给。
6. **端口调用的来源与标签**（`gated.py` 交给闸门）：执行者是主人本人 → `origin=OWNER_SAID`、标签缺省 `(OWNER_LABEL,)`；否则 `origin=BUTLER_DRAFTED`、标签取草稿/补丁的 `label`，没有就 `(EXTERNAL_LABEL,)`（宁可多拒，同命令总线）；标签里有外部内容时 `origin=EXTERNAL_DERIVED`。写操作带 `idempotency_key = f"{action}:{sha256(规范 JSON 入参)}"`，让 R0 挡住结果不明之后的同一次重发。
7. **结果记法**：成功 `done`；插件抛出的异常带 `uncertain=True`（超时；写操作遇到 5xx）记 `unknown`，否则 `failed`；不自动重发。
8. **回调落地**：`GET /v2/connections/{provider}/callback` 回 303，跳到 `v1.connections.return_path`（缺省 `/more/connections`），查询串 `status=connected&connection=<id>[&ask_primary=calendar,todo]` 或 `status=error&reason=<expired|denied|admin_approval|failed>`。
9. **浏览器绑定**：`POST .../start` 生成随机值，写 HttpOnly、`SameSite=Lax`、`Path=/v2/connections` 的 Cookie `xp_conn_nonce`，把它的 sha256 作为 `browser_hash` 交给 `connections.connect`；回调读 Cookie 算哈希交给 `connections.complete`。尝试里记了 `browser_hash` 的，回调必须一致；从「更多」表单发起的尝试没有绑定，只核对主人。
10. **刷新租约**：连接文档字段 `refresh_lease_until`；用 `DocumentStore.put(expected_version=...)` 抢租约，抢不到就等 0.05 秒重读（总等不超过 `refresh_lease_seconds`），别人刷新完了直接用新令牌。刷新遇 `InvalidGrant` → 连接标 `needs_reauth`、发 `connections.ConnectionNeedsReauth`、抛 `ReauthRequired(connection_id)`。
11. **飞书撤销**：飞书没有用户令牌撤销接口，`revoke` 返回 `False`；断开结果里带 `revoked=False` 与一句「请到飞书里移除玄圃的授权」。Google 调 `https://oauth2.googleapis.com/revoke`。撤销失败不挡断开：本地照删，结果里如实写 `revoked=False`。
12. **搜索设置**：文档 `connections.search` 不存在即 `SearchSettings(enabled=True, provider="search-model")`。`search-key` 填密钥时建一个 `provider="search-key"` 的连接文档（能力 `search`，密钥名 `secret_refs`），并把搜索切到它；断开它时搜索回到 `search-model` 并发 `connections.SearchChanged`。`search-model` 不建连接文档。

## Review Focus

1. 同一个 `state` 回调两次、过期、或换了主人 / 换了浏览器 → 第二次及以后一律 `oauth_attempt_invalid`，对方的换令牌接口零次调用（Task 6 `test_complete_rejects_replay_expired_and_foreign`）。
2. 两次读同时发现令牌过期 → 只有一次刷新调用，两边都拿到新令牌（Task 6 `test_concurrent_refresh_single_call`）。
3. 飞书 HTTP 200 但 `code != 0` → 不当成功：令牌类错误码走刷新重试，其余读抛 `SourceUnavailable`、写抛 `SourceWriteFailed`（Task 4 `test_feishu_nonzero_code_is_error`）。
4. 全天日程（Google `start.date`、飞书 `start_time.date`）与跨时区时间 → 映射成带时区的 `datetime`、`all_day=True`；参与人邮箱大小写不同仍认出是主人（Task 3 `test_all_day_and_case_insensitive_owner`）。
5. 断开唯一的那家且它是正本、或断开 `search-key` → 正本变 `None` / 搜索回到 `search-model`，各发一条事件，不留孤儿密钥（Task 8 `test_disconnect_only_primary_and_search_key`）。

---

## 文件结构

```
plugins/connections/__init__.py
plugins/connections/_common/{__init__,grants,oauth,http,errors,text}.py   # 共用：Grant、OAuth 协议、白名单传输、错误映射、截断
plugins/connections/google/{__init__,plugin.yaml,client,mapping,calendar,tasks,reads,sources}.py
plugins/connections/feishu/{__init__,plugin.yaml,client,mapping,calendar,tasks,reads,messages,sources}.py
plugins/connections/search/{__init__,plugin.yaml,mapping,sources}.py
server/contexts/connections/context.yaml
server/contexts/connections/events.py
server/contexts/connections/domain/{__init__,models,rules}.py
server/contexts/connections/adapters/{__init__,documents}.py
server/contexts/connections/application/{__init__,apps,tokens,oauth,guard,gated,directory,search,settings,export}.py
server/contexts/connections/forms.py
server/kernel/config_sections/connections.py
server/composition/connections.py
server/api/v2/connections.py
tests/contracts/sources_suite.py, tests/contracts/test_sources_contract.py
tests/plugins/__init__.py（若无）, tests/plugins/connections/{__init__,fake_google,fake_feishu,fake_brave,test_*}.py
tests/server/connections/{__init__,conftest,test_*}.py
```

`plugins/connections/*/sources.py` 只是把该家各端口实现汇总导出（设计稿 5.1 的「sources.py」），实现按能力分文件，免得超 500 行。

---

### Task 1: 来源契约套件、插件共用件、插件边界检查

**Files:**
- Create: `tests/contracts/sources_suite.py`、`tests/contracts/test_sources_contract.py`
- Create: `plugins/connections/__init__.py`、`plugins/connections/_common/{__init__,grants,oauth,http,errors,text}.py`
- Create: `tests/plugins/__init__.py`（若不存在）、`tests/plugins/connections/__init__.py`、`tests/plugins/connections/test_common.py`、`tests/plugins/connections/test_boundaries.py`

**Interfaces:**
- Produces（契约套件，W0b 第 7 节「先抽成 XxxContract」）：在 `sources_suite.py` 定义 harness 协议与六个契约类，子类只实现 `make_*` 钩子：
  ```python
  A, B = scope_for("own_a"), scope_for("own_b")
  class CalendarHarness(Protocol):
      source: CalendarSource
      me: str                                  # 主人在对方的地址（A、B 各自的由 harness 处理）
      async def seed(self, scope: Scope, *, title: str, start: datetime, end: datetime,
                     attendees: tuple[str, ...] = (), organizer_is_owner: bool = True) -> ExternalEvent: ...
      def write_calls(self) -> int             # 到对方的写调用次数（假实现数自己的）
  class TodoHarness(Protocol): source: TodoSource; async def seed(scope, *, title, assigned_to_owner_only=True) -> ExternalTodo; def write_calls() -> int
  class ContactHarness(Protocol): source: ContactSource; async def seed(scope, *, name, email) -> Contact
  class ReaderHarness(Protocol): source: MailReader | DocReader; async def seed(scope, *, title: str, body: str) -> str  # 返回 external_id
  class MessageHarness(Protocol): source: MessageReader; async def seed(scope, *, text: str, at: datetime) -> str
  class SelfMessengerHarness(Protocol): source: SelfMessenger; def delivered(self) -> list[tuple[str, str]]  # (收件人, 文本)
  class CalendarContract:  async def make_calendar(self) -> CalendarHarness   # 其余同名：TodoContract.make_todos、ContactContract.make_contacts、ReaderContract.make_reader、MessageContract.make_messages、SelfMessengerContract.make_messenger
  ```
  用例（每个契约类里，名字固定）：`test_create_with_other_attendee_is_outward_and_no_write`（`OutwardNotAllowed` 且 `write_calls()` 不变）、`test_update_delete_shared_event_refused_unchanged`（seed 一条 `attendees=(me,"wang@x.com")`、`organizer_is_owner=False` 的，改与删都抛 `OutwardNotAllowed`，`list_events` 读回标题不变）、`test_owner_only_roundtrip`（建、改时间、删；读回 `label == EXTERNAL_LABEL`、`source_id == source.source_id`、`start.tzinfo is not None`）、`test_isolation`（B 列不到 A 的，B 按 id 改抛 `NotFoundError`）；待办 `test_shared_todo_refused`、`test_create_complete_delete`；通讯录 `test_query_and_get`（取不到返回 None）；读取器 `test_search_returns_external_observation`（命中 id、`label==EXTERNAL_LABEL`、`fetched_at.tzinfo`、`0 < len(summary) <= 600`）与 `test_get_summary_missing_raises_not_found`；消息 `test_list_recent_since_newest_first`；发给自己 `test_send_to_self_only_owner`（`delivered()` 的收件人是主人本人、端口签名只有 `(scope, text)`：`inspect.signature(source.send_to_self).parameters` 的名字 == `["scope", "text"]`）。
- `test_sources_contract.py`：用 `tests/fakes/sources.py` 的假实现各写一个子类（harness 包一层计数），全部过。
- Produces（插件共用件，后续任务的签名照此）：
  ```python
  # grants.py
  @dataclass(frozen=True)
  class Grant: connection_id: str; access_token: str; owner_ids: tuple[str, ...]; account: str
  class GrantSource(Protocol):
      async def __call__(self, scope: Scope, *, refresh: bool = False) -> Grant: ...
  # oauth.py
  @dataclass(frozen=True)
  class OAuthApp: client_id: str; client_secret: str; redirect_uri: str
  @dataclass(frozen=True)
  class TokenSet: access_token: str; refresh_token: str | None; expires_in: int | None; scopes: tuple[str, ...]
  @dataclass(frozen=True)
  class Identity: account: str; owner_ids: tuple[str, ...]
  class InvalidGrant(Exception)            # 刷新令牌失效等不可恢复的授权错误
  class OAuthClient(Protocol):
      provider: str
      def scopes_for(self, kinds: Iterable[str]) -> tuple[str, ...]
      def authorize_url(self, app: OAuthApp, *, scopes: Sequence[str], state: str, code_challenge: str) -> str
      async def exchange_code(self, app: OAuthApp, *, code: str, code_verifier: str) -> TokenSet
      async def refresh(self, app: OAuthApp, refresh_token: str) -> TokenSet          # 不可恢复抛 InvalidGrant
      async def revoke(self, app: OAuthApp, token: str) -> bool                       # 对方没有撤销接口返回 False
      async def identity(self, access_token: str) -> Identity
  def pkce_pair() -> tuple[str, str]        # (verifier 43–128 位 urlsafe, S256 challenge 无填充)
  # http.py
  class EgressBlocked(PermissionDeniedError): code = "egress_blocked"
  class AllowlistTransport(httpx.AsyncBaseTransport): def __init__(self, hosts: frozenset[str], inner: httpx.AsyncBaseTransport | None = None)
  def make_client(hosts: frozenset[str], *, timeout: float, transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient
  # errors.py
  class TokenRejected(Exception)                        # 对方说令牌不对（401 或飞书令牌类错误码）
  class SourceUnavailable(PlatformError): code = "source_unavailable"; status = 503; __init__(self, message: str, *, retryable: bool, uncertain: bool = False)
  def is_uncertain(exc: BaseException) -> bool          # getattr(exc, "uncertain", False)
  def raise_for_status(resp: httpx.Response, *, write: bool) -> None
      # 2xx 返回；401 → TokenRejected；404/410 → NotFoundError("对方已没有这条")；
      # 写：429/5xx → SourceWriteFailed(True)（5xx 另设 uncertain=True），其余 4xx → SourceWriteFailed(False)；
      # 读：429/5xx → SourceUnavailable(retryable=True)，403 → PermissionDeniedError，其余 4xx → SourceUnavailable(retryable=False)
  async def call_with_grant[T](grants: GrantSource, scope: Scope,
                               send: Callable[[Grant], Awaitable[T]], *, write: bool) -> T
      # 先 grants(scope)；send 抛 TokenRejected → grants(scope, refresh=True) 再试一次；还拒抛 ReauthRequired(grant.connection_id)
      # httpx.TimeoutException → 写：SourceWriteFailed(True) 带 uncertain=True；读：SourceUnavailable(retryable=True, uncertain=True)
      # 其它 httpx.TransportError → 写 SourceWriteFailed(True)、读 SourceUnavailable(retryable=True)（都不带 uncertain）
  # text.py
  def clip(text: str, limit: int) -> str               # 按字符截断，超出加「…」，先把连续空白压成一个空格
  def join_summary(*parts: str | None) -> str          # 去空、用「 · 」连接
  ```
- `test_boundaries.py`：用 `ast` 扫 `plugins/connections/**/*.py` 的全部 import（含函数内、`TYPE_CHECKING` 里的），只许 Global Constraints 里列的前缀；再断言没有 `subprocess`、`os.getenv`、`SecretVault` 字样。

- [ ] **Step 1: 写契约套件与假实现子类**（`sources_suite.py`、`test_sources_contract.py`），用例名与断言照上。
- [ ] **Step 2: 跑** `$PY -m pytest -q -p no:cacheprovider tests/contracts/test_sources_contract.py` → 全过（假实现本来就照规矩办事；若有一条不过，先查是套件写错还是假实现缺口，假实现不改，套件按 W0b 改）。
- [ ] **Step 3: 写共用件的失败测试** `test_common.py`：`test_pkce_pair_s256`（challenge == base64url(sha256(verifier)) 去 `=`，长度 43–128）；`test_allowlist_blocks_other_host_and_http`（`http://` 与白名单外主机抛 `EgressBlocked`，内层 `MockTransport` 零次调用）；`test_raise_for_status_mapping`（逐个状态码 × 读/写）；`test_call_with_grant_refreshes_once_then_reauth`（第一次 401、刷新后 200 → 成功且 `refresh=True` 只调一次；两次都 401 → `ReauthRequired`，`connection_id` 对）；`test_timeout_is_uncertain`；`test_clip`（5000 字截到 300 + 「…」）；`test_boundaries.py` 两条。
- [ ] **Step 4: 跑确认失败**，再实现 `_common`，跑 `$PY -m pytest -q -p no:cacheprovider tests/plugins/connections tests/contracts/test_sources_contract.py` → PASS。
- [ ] **Step 5: ruff / mypy 本次文件**：`$RUFF check --select F,S108,I,TC plugins tests/contracts tests/plugins`；`$MYPY plugins` → 无错。
- [ ] **Step 6: 提交** `L5：来源契约套件、插件共用件与插件边界检查`。

### Task 2: 领域、文档存储、事件

**Files:**
- Create: `server/contexts/connections/domain/{__init__,models,rules}.py`、`server/contexts/connections/adapters/{__init__,documents}.py`、`server/contexts/connections/events.py`、`server/contexts/connections/context.yaml`
- Test: `tests/server/connections/__init__.py`、`tests/server/connections/test_domain.py`、`tests/server/connections/test_documents.py`、`tests/server/connections/test_events.py`

**Interfaces:**
- Produces（`domain/models.py`，纯 Python，冻结 dataclass；时间一律带时区）：
  ```python
  Provider = Literal["google", "feishu", "search-key"]          # search-model 不建连接文档
  OAuthProvider = Literal["google", "feishu"]
  CapabilityKind = Literal["calendar", "todo", "contact", "mail", "doc", "message", "self_message", "search"]
  Capability(kind, reads: bool, writes: Literal["none","self_only"], enabled: bool, granted: bool)   # granted：对方授权里有没有（增量授权用）
  Connection(id, provider, account, owner_external_ids: tuple[str,...], status: Literal["active","needs_reauth","revoked"],
             capabilities: tuple[Capability,...], granted_scopes: tuple[str,...], secret_refs: tuple[str,...],
             connected_at: datetime, last_ok_at: datetime | None,
             access_expires_at: datetime | None = None, refresh_lease_until: datetime | None = None)
  Primaries(calendar: str | None = None, todo: str | None = None, contact: str | None = None)   # 存连接 id
  SearchSettings(enabled: bool = True, provider: Literal["search-model","search-key"] = "search-model")
  OAuthAttempt(id, provider: OAuthProvider, kinds: tuple[CapabilityKind,...], browser_hash: str | None,
               created_at: datetime, expires_at: datetime)
  ```
  每个类型带 `to_body() -> dict[str, Any]` 与 `@classmethod from_body(body) -> Self`（时间存 ISO 字符串）。
- Produces（`domain/rules.py`）：
  ```python
  CATALOG: Mapping[Provider, tuple[tuple[CapabilityKind, bool, Literal["none","self_only"]], ...]]
      # google: calendar(读, self_only) todo(读, self_only) contact(读, none) mail(读, none) doc(读, none)
      # feishu: 同上 + message(读, none) + self_message(不读, self_only)
      # search-key: search(读, none)
  DEFAULT_KINDS: Mapping[OAuthProvider, frozenset[CapabilityKind]]   # 取舍 3
  PRIMARY_KINDS: tuple[PrimaryKind, ...] = ("calendar", "todo", "contact")
  def new_connection_id() -> str                                    # "con_" + ULID
  def secret_name(connection_id: str, kind: Literal["access","refresh","apikey"]) -> str   # 取舍 5
  def attempt_secret_name(attempt_id: str) -> str                   # "conn-att-" + attempt_id[:40]
  def source_id(provider: str, kind: str) -> str                    # f"{provider}.{kind}"
  def capabilities_for(provider: Provider, granted: frozenset[CapabilityKind],
                       enabled: frozenset[CapabilityKind]) -> tuple[Capability, ...]
  def with_capability(conn: Connection, kind: CapabilityKind, enabled: bool) -> Connection
      # kind 不在这家的目录里抛 InvalidRequestError；打开没授权的抛 NeedsAuthorization(InvalidRequestError, code="needs_authorization")
  def merge_grant(conn: Connection, *, kinds: frozenset[CapabilityKind], scopes: tuple[str,...]) -> Connection
      # 增量授权：这些类标 granted 与 enabled，scopes 并集，status 回 active
  def primaries_after_connect(p: Primaries, conn: Connection) -> tuple[Primaries, tuple[PrimaryKind,...], tuple[PrimaryKind,...]]
      # (新正本, 这次自动设上的类, 要问主人的类：别家已是正本且这家也有该类)
  def primaries_after_disconnect(p: Primaries, removed: str, remaining: Sequence[Connection]) -> tuple[Primaries, tuple[PrimaryKind,...]]
      # 被断开的那家是正本的类：换成 remaining 里连得最早、该类 enabled 的一家，没有就 None；返回变了的类
  ```
- Produces（`adapters/documents.py`）：集合常量 `CONNECTIONS="connections.connection"`、`PRIMARY="connections.primary"`（id 固定 `"primary"`）、`SEARCH="connections.search"`（id 固定 `"search"`）、`ATTEMPTS="connections.oauth_attempt"`；标签：前三者 `OWNER_LABEL`，尝试 `Label(Compartment.private(), "owner", "secret")`。类 `ConnectionDocuments`（无状态），方法都以 `(docs: DocumentStore, scope: Scope, ...)` 开头：
  `connection(docs, scope, cid) -> tuple[Connection, int] | None`、`by_provider(docs, scope, provider) -> tuple[Connection, int] | None`、`connections(docs, scope) -> list[Connection]`（按 `connected_at` 升序）、`put_connection(docs, scope, conn, *, expected_version: int | None) -> int`、`delete_connection(docs, scope, cid, *, expected_version)`、`primaries(docs, scope) -> tuple[Primaries, int | None]`、`put_primaries(...)`、`search(docs, scope) -> tuple[SearchSettings, int | None]`（没有文档返回默认与 `None`）、`put_search(...)`、`attempt(docs, scope, attempt_id) -> tuple[OAuthAttempt, int] | None`、`put_attempt(...)`、`delete_attempt(...)`、`attempts(docs, scope) -> list[tuple[OAuthAttempt, int]]`。写都在调用方传入的 `uow.documents` 上做。
- Produces（`events.py`，`@event_type`，`extra="forbid"`，载荷只有引用）：`connections.ConnectionAdded{connection_id, provider}`、`connections.ConnectionRemoved{connection_id, provider, revoked: bool}`、`connections.ConnectionNeedsReauth{connection_id, provider}`、`connections.CapabilityToggled{connection_id, kind, enabled}`、`connections.PrimaryChanged{kind, connection_id: str | None, previous: str | None}`、`connections.SearchChanged{enabled, provider}`。
- `context.yaml` 照 `server/contexts/governance/context.yaml` 的写法列命令（Task 8 的六条）、查询、事件、集合、`migration_set: connections`（迁移集合目录已存在且为空的话不加迁移；不存在则建空目录并加 `.gitkeep`——先 `ls server/kernel/storage/migrations/` 看）。

- [ ] **Step 1: 失败测试**：`test_domain.py`——`test_secret_names_valid`（`validate_secret_name` 过；`secret_name("con_01HX...", "access")` 形如 `conn-01hx...-access`）；`test_primaries_after_connect_first_sets_second_asks`；`test_primaries_after_disconnect_falls_back_or_none`；`test_with_capability_ungranted_raises_needs_authorization`；`test_merge_grant_incremental`；`test_body_roundtrip`（每个类型 `from_body(to_body(x)) == x`）。`test_documents.py`（`MemoryStorage`）——`test_search_default_when_absent`、`test_owner_isolation`（A 写、B 用同 id 读不到）、`test_attempt_label_is_secret`。`test_events.py`——六个类型都登记、多余字段被拒。
- [ ] **Step 2: 跑确认失败**：`$PY -m pytest -q -p no:cacheprovider tests/server/connections`。
- [ ] **Step 3: 实现** domain、adapters、events、context.yaml。
- [ ] **Step 4: 跑通过**，ruff/mypy `server/contexts/connections tests/server/connections` 无错。
- [ ] **Step 5: 提交** `L5：连接的领域模型、文档存储与事件`。

### Task 3: Google 插件

**Files:**
- Create: `plugins/connections/google/{__init__,plugin.yaml,client,mapping,calendar,tasks,reads,sources}.py`
- Test: `tests/plugins/connections/fake_google.py`、`tests/plugins/connections/test_google_oauth.py`、`tests/plugins/connections/test_google_sources.py`、`tests/plugins/connections/test_google_mapping.py`

**Interfaces:**
- Consumes: Task 1 全部共用件。
- Produces：
  ```python
  GOOGLE_HOSTS = frozenset({"accounts.google.com", "oauth2.googleapis.com", "openidconnect.googleapis.com",
                            "www.googleapis.com", "tasks.googleapis.com", "people.googleapis.com", "gmail.googleapis.com"})
  class GoogleOAuth:  provider = "google"; __init__(self, http: httpx.AsyncClient)       # 实现 OAuthClient
  class GoogleCalendar: source_id = "google.calendar"; __init__(self, http, grants: GrantSource, *, clock: Callable[[], datetime])
  class GoogleTasks:    source_id = "google.todo"     # 同上构造
  class GoogleContacts: source_id = "google.contact"
  class GoogleMail:     source_id = "google.mail"
  class GoogleDocs:     source_id = "google.doc"
  ```
- 协议要点（对方接口，照官方 REST 写；测试用 `fake_google.py` 回放）：
  - 授权 `https://accounts.google.com/o/oauth2/v2/auth`：`response_type=code`、`access_type=offline`、`prompt=consent`、`include_granted_scopes=true`、`code_challenge_method=S256`。范围：基础 `openid email`；`calendar`→`https://www.googleapis.com/auth/calendar.events`；`todo`→`.../auth/tasks`；`contact`→`.../auth/contacts.readonly`；`mail`→`.../auth/gmail.readonly`；`doc`→`.../auth/drive.readonly`。换令牌与刷新 `POST https://oauth2.googleapis.com/token`（表单）；回 `{"error":"invalid_grant"}` 抛 `InvalidGrant`。撤销 `POST https://oauth2.googleapis.com/revoke`（表单 `token=`）返回 `True`。身份 `GET https://openidconnect.googleapis.com/v1/userinfo` → `Identity(account=email, owner_ids=(email.lower(),))`。
  - 日历只碰 `calendars/primary`：列 `GET .../calendar/v3/calendars/primary/events?timeMin&timeMax&singleEvents=true&orderBy=startTime`；建 `POST ...?sendUpdates=none`（请求体不带 `attendees`，`transparency` 按 `busy`）；改与删**先 GET 读回**那条，`organizer.self` 为真且每位参与人 `self` 为真或邮箱（不分大小写）在 `grant.owner_ids` 里才 `PATCH ...?sendUpdates=none` / `DELETE ...?sendUpdates=none`，否则 `OutwardNotAllowed` 且不发写请求；补丁里带了非主人参与人同样拒。`create_event` 草稿参与人不全是主人 → `OutwardNotAllowed`，零次写调用。
  - Tasks 用 `https://tasks.googleapis.com/tasks/v1/lists/@default/tasks`；有 `assignmentInfo` 的算 `assigned_to_owner_only=False`，其余为真；`complete_todo` 是 `PATCH status=completed`。
  - 通讯录 `https://people.googleapis.com/v1/people/me/connections?personFields=names,emailAddresses,phoneNumbers,organizations`；有 `query` 时 `people:searchContacts?query=&readMask=...`；`get_contact` 用 `people/{id}`，404 返回 `None`。`external_id` 是 `resourceName`。
  - Gmail `https://gmail.googleapis.com/gmail/v1/users/me/messages?q=&maxResults=` 取 id，再逐个 `GET .../messages/{id}?format=full`：摘要 = `join_summary(发件人, 主题, 时间, clip(text/plain 正文 base64url 解码, 300))`，`ref = https://mail.google.com/mail/u/0/#all/{id}`。
  - 云端硬盘 `GET https://www.googleapis.com/drive/v3/files?q=fullText contains '<转义后的查询>' and trashed=false&fields=files(id,name,owners(displayName,emailAddress),modifiedTime,webViewLink)`；摘要 = 标题、所有者、修改时间；`ref = webViewLink`；`get_summary` 用 `files/{id}?fields=...`。
  - 所有读结果 `label=EXTERNAL_LABEL`、`fetched_at=clock()`；每次请求都走 `call_with_grant`；写请求后对方回的 HTTP 错误按 `raise_for_status(write=True)`。
  - `mapping.py`：`event_from_google(item, *, source_id, owner_ids) -> ExternalEvent`（`start.date` → 当天 00:00 UTC、`all_day=True`；`dateTime` 按自带偏移解析）、`todo_from_google`、`contact_from_google`、`mail_observation(...)`、`doc_observation(...)`；纯函数。
- `fake_google.py`：`class FakeGoogle`，内存里按访问令牌分主人（`tokens: dict[str, str]` 令牌→主人邮箱），实现上述全部端点的最小行为（`q`/`query` 子串匹配），记 `calls: list[tuple[str, str]]`（方法、路径）与 `writes()`；`handler(request) -> httpx.Response`；可注入 `expire(token)`（之后该令牌回 401）与 `refresh_result`（`{"error":"invalid_grant"}` 等）。响应形状照官方文档的字段名。

- [ ] **Step 1: 失败测试**：`test_google_sources.py` 里用 `fake_google` 给日历、待办、通讯录、邮件、文档各写一个 Task 1 契约类的子类（`grants` 用按 scope 返回固定 `Grant` 的小函数：A → `token-a`/`a@x.com`，B → `token-b`/`b@x.com`），全部契约用例过；外加 `test_all_day_and_case_insensitive_owner`（Review Focus 4：参与人 `A@X.com` 认作主人；全天日程 `all_day=True`、带时区）、`test_mail_summary_clips_long_body`（5,000 字正文 → 摘要里正文部分 ≤ 300 字）、`test_requests_use_send_updates_none`（建、改、删的请求 URL 都带 `sendUpdates=none`）、`test_expired_token_refreshes_once`。`test_google_oauth.py`：`test_authorize_url_params`（含 S256、`include_granted_scopes=true`、增量时只带所请类的范围加基础范围）、`test_exchange_refresh_revoke_identity`、`test_refresh_invalid_grant_raises`。
- [ ] **Step 2: 跑确认失败**：`$PY -m pytest -q -p no:cacheprovider tests/plugins/connections -k google`。
- [ ] **Step 3: 实现** `plugins/connections/google/*`；`plugin.yaml` 写 `kind: connection`、`id: google`、`permissions.network` 列 `GOOGLE_HOSTS`、`labels.trust: external`、`capabilities` 列出五类。
- [ ] **Step 4: 跑通过**，ruff/mypy `plugins tests/plugins` 无错，`test_boundaries.py` 仍过。
- [ ] **Step 5: 提交** `L5：Google 插件：授权、日历、Tasks、通讯录、Gmail、云端硬盘`。

### Task 4: 飞书插件

**Files:**
- Create: `plugins/connections/feishu/{__init__,plugin.yaml,client,mapping,calendar,tasks,reads,messages,sources}.py`
- Test: `tests/plugins/connections/fake_feishu.py`、`tests/plugins/connections/test_feishu_oauth.py`、`tests/plugins/connections/test_feishu_sources.py`

**Interfaces:**
- Consumes: Task 1 共用件。
- Produces：
  ```python
  FEISHU_HOSTS = frozenset({"open.feishu.cn", "accounts.feishu.cn"})
  class FeishuOAuth: provider = "feishu"; __init__(self, http)          # identity 用 /open-apis/authen/v1/user_info：account=邮箱或名字，owner_ids=(open_id, 邮箱小写?)
  class FeishuCalendar: source_id = "feishu.calendar"; __init__(self, http, grants, *, clock)
  class FeishuTasks:    source_id = "feishu.todo"
  class FeishuContacts: source_id = "feishu.contact"
  class FeishuMail:     source_id = "feishu.mail"
  class FeishuDocs:     source_id = "feishu.doc"
  class FeishuMessages: source_id = "feishu.message"
  class FeishuSelfMessenger: source_id = "feishu.self_message"
      __init__(self, http, grants, app: Callable[[], Awaitable[OAuthApp]], *, clock)   # 应用凭据按次取
  def check_feishu(resp: httpx.Response, *, write: bool) -> dict[str, Any]
      # 先 raise_for_status；再看 body["code"]：0 返回 body；99991661/99991663/99991668/99991677 → TokenRejected；
      # 99991400（限流）→ 写 SourceWriteFailed(True)、读 SourceUnavailable(retryable=True)；其余 → 写 SourceWriteFailed(False)、读 SourceUnavailable(retryable=False)
  ```
- 协议要点（开工先用 WebFetch 查 `open.feishu.cn` 官方文档核对端点、字段、权限名、刷新令牌是否轮换、有无撤销接口；查不到就按下面写，并在 Task 10 的使用手册里把「未核对」的逐条列出——设计稿风险 4）：
  - 授权 `https://accounts.feishu.cn/open-apis/authen/v1/authorize?client_id&redirect_uri&scope&state&code_challenge&code_challenge_method=S256`；令牌 `POST https://open.feishu.cn/open-apis/authen/v2/oauth/token`（JSON，`grant_type=authorization_code|refresh_token`，带 `client_id`、`client_secret`、`code_verifier`）；按「刷新令牌会轮换」实现：刷新回来的 `refresh_token` 必须交回（`TokenSet.refresh_token`）；回 `error=invalid_grant` 或令牌失效类码抛 `InvalidGrant`。`revoke` 返回 `False`、不发请求。范围：基础 `offline_access`；各类的权限名写成模块常量表 `SCOPES: Mapping[str, tuple[str, ...]]`。
  - 日历：`POST /open-apis/calendar/v4/calendars/primary` 取主日历 id；列 `GET /calendar/v4/calendars/{cid}/events?start_time&end_time`（秒）；建 `POST .../events`（不带参与人、`attendee_ability="none"`、`free_busy_status` 按 `busy`）；改与删先 `GET .../events/{eid}` 与 `GET .../events/{eid}/attendees?user_id_type=open_id`，组织者日历是主日历且参与人只有主人的 open_id 才 `PATCH`/`DELETE ...?need_notification=false`，否则 `OutwardNotAllowed`、零次写调用。
  - 任务 v2：`GET /open-apis/task/v2/tasks?type=my_tasks`；建 `POST /task/v2/tasks`，`members` 只填主人 open_id（`role="assignee"`），不填关注人；`assigned_to_owner_only = 全部 members 的 id 都是主人`；改与完成 `PATCH /task/v2/tasks/{guid}`（完成写 `completed_at`）；删 `DELETE`。
  - 通讯录只读：有 `query` 用 `GET /open-apis/search/v1/user?query=`，没有用 `GET /contact/v3/users/find_by_department?department_id=0`；`get_contact` 用 `GET /contact/v3/users/{open_id}?user_id_type=open_id`，不存在返回 `None`。
  - 邮箱只读：`GET /open-apis/mail/v1/user_mailboxes/me/messages`（带搜索参数）与 `.../messages/{id}`；摘要规则同 Google（正文前 300 字）。
  - 云文档只读：`POST /open-apis/suite/docs-api/search/object`；`get_summary` 用 `POST /drive/v1/metas/batch_query`；摘要：标题、所有者、修改时间、搜索接口给的片段。
  - 消息只读：`GET /open-apis/im/v1/chats`（至多 20 个会话）再逐个 `GET /im/v1/messages?container_id_type=chat&container_id=&start_time=`，合并后最新在前截 `limit`；摘要 = 会话名、发送人、时间、文本内容前 200 字（`content` 是 JSON 串，取 `text`；非文本类型写「[图片]」等类型名）。
  - 发给自己：`POST /open-apis/auth/v3/tenant_access_token/internal`（应用 id 与 secret）拿应用令牌，再 `POST /open-apis/im/v1/messages?receive_id_type=open_id`，`receive_id` 固定为 `grant.owner_ids[0]`（主人的 open_id），`msg_type="text"`；返回 `data.message_id`；空文本抛 `ValueError`。
- `fake_feishu.py`：同 `fake_google.py` 的形状（按 `Authorization: Bearer` 分主人；`tenant_access_token` 单独发；`messages_sent` 记收件人与文本；`calls`、`writes()`、`expire(token)`；可让某次返回 `code != 0`）。

- [ ] **Step 1: 失败测试**：`test_feishu_sources.py`：日历、待办、通讯录、邮件、文档、消息、发给自己各一个契约子类，全过；`test_feishu_nonzero_code_is_error`（Review Focus 3：200 + `code=1254000` → 读 `SourceUnavailable`、写 `SourceWriteFailed`；200 + `99991663` → 刷新后重试一次）；`test_task_create_members_only_owner`（请求体 `members` 只有主人、没有 follower）。`test_feishu_oauth.py`：`test_authorize_url_params`、`test_refresh_rotates_refresh_token`、`test_refresh_invalid_grant_raises`、`test_revoke_returns_false_without_request`、`test_identity_owner_ids_has_open_id`。
- [ ] **Step 2: 跑确认失败**：`-k feishu`。
- [ ] **Step 3: 实现**；`plugin.yaml` 同 Task 3 的写法。
- [ ] **Step 4: 跑通过**，ruff/mypy 与边界检查无错。
- [ ] **Step 5: 提交** `L5：飞书插件：授权、日历、任务、通讯录、邮箱、云文档、消息、发给自己`。

### Task 5: 搜索插件

**Files:**
- Create: `plugins/connections/search/{__init__,plugin.yaml,mapping,sources}.py`
- Test: `tests/plugins/connections/fake_brave.py`、`tests/plugins/connections/test_search.py`

**Interfaces:**
- Produces：
  ```python
  BRAVE_HOSTS = frozenset({"api.search.brave.com"})
  class ModelWebSearch:    # 实现 WebSearch；source_id = "search.model"
      __init__(self, gateway: Callable[[], ModelGateway], *, clock)
      # 先看 (await gateway().provider(scope)).configured 与 .supports_web_search：没配服务商 → SearchUnavailable("no_provider")，不支持 → SearchUnavailable("model_lacks_search")；
      # complete(scope, ModelRequest(tier="fast", messages=[{"role":"user","content": 查询}], web_search=True), purpose=purpose)；
      # 网关抛 WebSearchUnsupported → "model_lacks_search"，ModelNotConfigured → "no_provider"；
      # 每条 citations 网址一条 Observation(source="search.model", external_id=网址, kind="web",
      #   summary=join_summary(网址主机名, clip(回答首句, 200)), ref=网址, label=EXTERNAL_LABEL)；网址去重、保序
  class KeyWebSearch:      # source_id = "search.key"；Brave Search API
      __init__(self, http, api_key: Callable[[Scope], Awaitable[str]], *, clock)
      # GET https://api.search.brave.com/res/v1/web/search?q=&count=10，头 X-Subscription-Token；
      # web.results[] → Observation(summary=join_summary(title, clip(description, 200)), ref=url)；401/403 → SearchUnavailable("no_provider")
  ```
  （`gateway` 用延迟取的函数，组合时网关还没就绪。）`ModelRequest`、`ProviderInfo` 等从 `server.kernel.models.ports` 取；支持与否读 `ProviderInfo.supports_web_search`（端口模块没有同名函数）。
- [ ] **Step 1: 失败测试** `test_search.py`：`test_model_search_citations_to_observations`（`ScriptedModel([reply("北京明天晴。其余…", citations=("https://a.example/1","https://a.example/1","https://b.example/2"))])` → 两条、`label==EXTERNAL_LABEL`、请求 `web_search=True`、`tier="fast"`、用途原样）；`test_model_lacks_search`（`provider_info` 的 `supports_web_search=False` → `reason=="model_lacks_search"`，脚本零次调用）；`test_model_not_configured_is_no_provider`；`test_key_search_brave`（请求头带密钥、主机在白名单内）；`test_key_rejected_is_no_provider`。
- [ ] **Step 2–4: 确认失败 → 实现 → 通过**（同前两任务的命令，`-k search`）。
- [ ] **Step 5: 提交** `L5：搜索插件：模型自带搜索与另接一家（Brave）`。

### Task 6: 应用凭据、令牌、授权流程

**Files:**
- Create: `server/contexts/connections/application/{__init__,apps,tokens,oauth}.py`
- Modify: `server/kernel/config_sections/connections.py`
- Test: `tests/server/connections/conftest.py`、`tests/server/connections/test_tokens.py`、`tests/server/connections/test_oauth_flow.py`

**Interfaces:**
- Consumes: Task 1 `OAuthClient`、`OAuthApp`、`TokenSet`、`Identity`、`InvalidGrant`、`Grant`、`GrantSource`、`pkce_pair`；Task 2 全部。
- Produces（配置）：
  ```python
  class OAuthAppSection(LaneSection): client_id: str = Field(min_length=1); client_secret_ref: str   # 保管库里的密钥名
  class ConnectionsSection(LaneSection):
      redirect_base_url: str | None = None        # 如 https://xuanpu.example.com；回调地址 = f"{它}/v2/connections/{provider}/callback"
      return_path: str = "/more/connections"
      app_secrets_tenant: str = "platform"
      google: OAuthAppSection | None = None
      feishu: OAuthAppSection | None = None
      http_timeout_seconds: float = Field(default=15.0, gt=0)
      attempt_ttl_seconds: int = Field(default=300, gt=0)
      refresh_lease_seconds: float = Field(default=20.0, gt=0)
  ```
- Produces（`application/__init__.py`）：`Provider[T] = Callable[[], T]`（延迟取端口，同治理线写法）；`Clock = Callable[[], datetime]`。
- Produces（`apps.py`）：`class ProviderNotConfigured(PlatformError): code="provider_not_configured"; status=409`；`class AppResolver: __init__(self, section: ConnectionsSection, vault: Provider[SecretVault])`；`async def app(self, provider: OAuthProvider) -> OAuthApp`（没配那家或没配 `redirect_base_url` 抛 `ProviderNotConfigured`，说清缺哪项）。
- Produces（`tokens.py`）：
  ```python
  class TokenService:
      __init__(self, *, storage: Provider[Storage], vault: Provider[SecretVault], clients: Mapping[str, OAuthClient],
               apps: AppResolver, clock: Clock, lease_seconds: float)
      async def save(self, scope: Scope, conn: Connection, tokens: TokenSet) -> Connection
          # 写保管库（access、有就写 refresh），返回带新 access_expires_at、secret_refs 的连接（不落文档，调用方落）
      def grant_source(self, provider: OAuthProvider, kind: SourceKind) -> GrantSource
          # 没连这家 → SourceNotConnected(kind)；status=needs_reauth → ReauthRequired(id)；
          # access 过期（提前 60 秒）或 refresh=True → 抢租约刷新（取舍 10）；InvalidGrant → mark_needs_reauth 后抛 ReauthRequired
      async def mark_needs_reauth(self, scope: Scope, connection_id: str) -> None   # 一个事务：改 status + ConnectionNeedsReauth；已是就不重复发
      async def revoke(self, scope: Scope, conn: Connection) -> bool                # 有 refresh 撤 refresh，否则撤 access；对方没有接口返回 False；出网错误往上抛
      async def forget(self, scope: Scope, conn: Connection) -> None                # 删 conn.secret_refs 里的全部密钥
  ```
- Produces（`oauth.py`）：
  ```python
  class AttemptInvalid(InvalidRequestError): code = "oauth_attempt_invalid"
  @dataclass(frozen=True) class Completed: connection_id: str; created: bool; ask_primary: tuple[PrimaryKind, ...]
  class OAuthFlow:
      __init__(self, *, storage, vault, clients: Mapping[str, OAuthClient], apps: AppResolver, tokens: TokenService,
               clock: Clock, attempt_ttl_seconds: int)
      async def start(self, scope: Scope, provider: OAuthProvider, kinds: frozenset[CapabilityKind] | None, *,
                      browser_hash: str | None) -> str
          # kinds=None → 新连接用 DEFAULT_KINDS；已有连接再连（重新授权）用它已授权的类；给了 kinds 就加上已授权的类（增量）
          # state = secrets.token_urlsafe(32)；attempt id = sha256(state).hexdigest()；verifier 进保管库；顺手删本主人过期的尝试
      async def complete(self, scope: Scope, provider: OAuthProvider, *, code: str, state: str,
                         browser_hash: str | None) -> Completed
          # 取出即删（文档与 verifier 都删，在换令牌之前）；不存在/过期/provider 不符/绑定了浏览器而哈希不符 → AttemptInvalid，零次换令牌
          # 换令牌 → identity → 已有连接就 merge_grant 并 save，否则新建（capabilities_for 按授权的类，全部打开）
          # 一个事务：写连接、正本（primaries_after_connect）、ConnectionAdded（只在新建时）与自动设上的 PrimaryChanged
  ```
- `tests/server/connections/conftest.py`：夹具 `world`（`MemoryStorage`、`MemorySecretVault`、`FakeClock` 或可推进的时钟、`FakeOAuthClient`——内存假 `OAuthClient`，记 `exchanged`/`refreshed`/`revoked` 次数，可设 `refresh_error=InvalidGrant()`、`refresh_delay`）与 `section`（配好 google、feishu 与 `redirect_base_url`，应用 secret 预先放进 `platform` 租户）。

- [ ] **Step 1: 失败测试** `test_oauth_flow.py`：`test_start_builds_pkce_url_and_stores_hash_only`（URL 有 `code_challenge` 与 `state`；尝试文档 id 是 state 的 sha256，文档体里没有 state 与 verifier 明文；verifier 在保管库）；`test_complete_creates_connection_and_first_primaries`（`ConnectionAdded` 与三条 `PrimaryChanged`；令牌在保管库 `conn-...-access`/`-refresh`，文档里只有名字）；`test_second_provider_asks_primary`（第二家连上 `ask_primary=("calendar","todo","contact")`，正本不变）；`test_complete_rejects_replay_expired_and_foreign`（Review Focus 1：同一 state 第二次、超过 300 秒、主人 B 拿 A 的 state、Cookie 哈希不符——都抛 `AttemptInvalid`，`exchanged` 次数只有成功那一次）；`test_reconnect_merges_grant_and_reactivates`（`needs_reauth` 的连接再走一遍 → `active`、同一 id、不发 `ConnectionAdded`）；`test_incremental_kinds_enable_mail`；`test_provider_not_configured`。`test_tokens.py`：`test_grant_uses_cached_access_until_expiry`；`test_concurrent_refresh_single_call`（Review Focus 2：两个 `grant(refresh=False)` 并发、令牌已过期、`refresh_delay=0.1` → `refreshed == 1`，两边拿到同一新令牌；用 `anyio` 任务组）；`test_invalid_grant_marks_needs_reauth`（验收 10：抛 `ReauthRequired`、连接 `needs_reauth`、恰好一条 `ConnectionNeedsReauth`、再调不再刷新直接 `ReauthRequired`）；`test_refresh_rotation_saved`；`test_not_connected_raises_source_not_connected`；`test_owner_isolation_tokens`（验收 3：B 的 `grant_source` 拿不到 A 的令牌，抛 `SourceNotConnected`）。
- [ ] **Step 2: 跑确认失败**：`$PY -m pytest -q -p no:cacheprovider tests/server/connections`。
- [ ] **Step 3: 实现**配置段、`apps.py`、`tokens.py`、`oauth.py`。
- [ ] **Step 4: 跑通过**，ruff/mypy 无错。
- [ ] **Step 5: 提交** `L5：令牌保管、单飞刷新、OAuth 加 PKCE 的连接流程`。

### Task 7: 过闸包装、来源目录、搜索路由

**Files:**
- Create: `server/contexts/connections/application/{guard,gated,directory,search}.py`
- Test: `tests/server/connections/test_gated.py`、`tests/server/connections/test_directory.py`、`tests/server/connections/test_search_router.py`

**Interfaces:**
- Consumes: Task 6 `TokenService`；Task 2 文档；Task 1 `is_uncertain`。
- Produces：
  ```python
  # guard.py
  class ConnectionGuard:
      __init__(self, *, storage: Provider[Storage], tokens: TokenService, clock: Clock)
      async def check(self, scope: Scope, provider: str, kind: SourceKind) -> Connection
          # 没连或这类没打开 → SourceNotConnected(kind)；needs_reauth → ReauthRequired(id)（不出网）
      async def succeeded(self, scope: Scope, conn: Connection) -> None   # last_ok_at 比现在早 60 秒以上才写；版本冲突就算了（只是提示）——注释写明不是吞错的理由
      async def reauth(self, scope: Scope, connection_id: str) -> None    # 转给 tokens.mark_needs_reauth
  # gated.py
  class GateDenied(PermissionDeniedError): code = "gate_denied"; __init__(self, reason: str, decision_id: str)
  class GateCall:
      __init__(self, *, gate: Provider[Gate], guard: ConnectionGuard)
      async def run[T](self, scope: Scope, *, provider: str, kind: SourceKind, op: str, effect: EffectClass,
                       summary: str, change: Change, labels: tuple[Label, ...] | None, key_payload: Mapping[str, Any] | None,
                       call: Callable[[], Awaitable[T]], purpose: UsagePurpose | None = None,
                       receipt: Callable[[T], str | None] = lambda _: None) -> T
          # 1 guard.check（search 类跳过，provider 以 "search." 开头时）；2 decide（action=f"connections.{provider}.{kind}.{op}"，
          #   target="self"（搜索为 None），origin/labels 按取舍 6，idempotency_key 只在 key_payload 给了时算）；deny → GateDenied
          # 3 call；成功 record done + guard.succeeded；ReauthRequired → guard.reauth 后 record failed 再抛；
          #   其它异常 record (unknown if is_uncertain(exc) else failed) 再抛；取消 → 屏蔽取消记 unknown
  class GatedCalendar / GatedTodos / GatedContacts / GatedMail / GatedDocs / GatedMessages / GatedSelfMessenger
      __init__(self, inner, *, provider: str, call: GateCall)；source_id = inner.source_id；方法签名与端口完全一致
      # 效应：读 READ_EXTERNAL change="none"；日历/待办写 OWNER_DOMAIN（create/modify/delete，key_payload 是入参）；
      # send_to_self OUTWARD target "self" change="create"；summary 只写「读你的 Google 日历（12 月 1 日到 12 月 7 日）」这一级，
      # 用 PROVIDER_NAMES = {"google": "Google", "feishu": "飞书"} 与 KIND_NAMES 拼，绝不含标题、正文、查询词
  # directory.py
  class ConnectionDirectory:   # 实现 SourceDirectory
      __init__(self, *, storage: Provider[Storage], sources: Mapping[str, object])
      async def primary(self, scope, kind) -> str | None        # 正本连接 → source_id(provider, kind)；连接已不在 → None
      async def sources(self, scope, kind) -> list[str]         # 该类 enabled 且 status 不是 revoked 的连接，按 connected_at；needs_reauth 也列（调用方会拿到 ReauthRequired，不会静默少一家）
      def get(self, source_id: str) -> object                   # 不认识抛 NotFoundError
  # search.py
  class RoutedWebSearch:       # 实现 WebSearch
      __init__(self, *, storage: Provider[Storage], model: WebSearch, key: WebSearch, call: GateCall, meter: Provider[UsageMeter])
      async def search(self, scope, query, *, purpose) -> list[Observation]
          # 设置关着 → SearchUnavailable("off")（不过闸、不出网）；provider="search-key" 但没有 search-key 连接 → "no_provider"；
          # 过闸 effect=SEARCH、purpose 原样、summary=f"联网搜索（查询 {len(query)} 字）"；search-key 成功后 meter.record_search(provider="search-key", cost_estimate=None)
  ```
- [ ] **Step 1: 失败测试**（`TableGate(FakeBudget())` 记判定；来源用 `tests/fakes/sources.py` 的假实现当 `inner`，连接文档由小工具函数直接写进 `MemoryStorage`）：`test_read_records_allow_and_done`（验收 11：一次读一条 `READ_EXTERNAL` 判定、结果 `done`）；`test_timeout_recorded_unknown_no_retry`（inner 抛带 `uncertain=True` 的错 → 记 `unknown`、inner 只被调一次）；`test_reauth_from_inner_marks_connection`；`test_disabled_capability_not_connected_no_gate`（零次判定）；`test_butler_write_without_label_denied_on_modify`（执行者 `butler`、`update_event` 补丁没标签 → R1 `GateDenied`，inner 零次调用）；`test_owner_write_has_idempotency_key`（判定里 `idempotency_key` 非空、`origin==OWNER_SAID`）；`test_summary_has_no_title`（建日程标题「机密：并购谈判」，判定 summary 里没有这几个字）；`test_send_to_self_is_outward_self`。`test_directory.py`：`test_primary_and_sources_two_providers`（验收 8 的读一侧）、`test_isolation`、`test_get_unknown_raises`。`test_search_router.py`：`test_default_is_model_on`（无文档 → 走 model）、`test_off_raises_off`、`test_key_routes_and_meters`、`test_key_selected_but_missing_is_no_provider`、`test_gate_denied_on_budget`（`FakeBudget("over_cap")` 且用途 `PROACTIVE` → `GateDenied`，inner 零次）。另写一条 `test_real_gate_integration`：同样一读一写，闸门换成 `GovernedGate(storage=..., budget=lambda: FakeBudget(), clock=...)`，读后 `governance.GateDecided` 与 `governance.EffectRecorded` 各一条。
- [ ] **Step 2: 跑确认失败** → **Step 3: 实现** → **Step 4: 通过**（`tests/server/connections`），ruff/mypy 无错。
- [ ] **Step 5: 提交** `L5：外部来源过闸包装、来源目录与搜索路由`。

### Task 8: 设置、六条命令、一条查询、导出与注销

**Files:**
- Create: `server/contexts/connections/application/{settings,export}.py`、`server/contexts/connections/forms.py`
- Test: `tests/server/connections/test_settings.py`、`tests/server/connections/test_forms.py`、`tests/server/connections/test_export.py`

**Interfaces:**
- Consumes: Task 6 `OAuthFlow`、`TokenService`；Task 2。
- Produces（`settings.py`）：
  ```python
  @dataclass(frozen=True) class Disconnected: provider: str; revoked: bool
  class ConnectionSettings:
      __init__(self, *, storage: Provider[Storage], vault: Provider[SecretVault], tokens: TokenService, clock: Clock)
      async def overview(self, scope: Scope) -> dict[str, Any]
          # {"connections":[{id, provider, account, status, connected_at, last_ok_at,
          #    capabilities:[{kind, reads, writes, enabled, granted}]}],
          #  "primary":{"calendar":id|None,"todo":...,"contact":...},
          #  "search":{"enabled":bool,"provider":"search-model"|"search-key","key_connection_id":id|None}}
          # 不含 secret_refs、owner_external_ids、令牌字段
      async def set_capability(self, scope, connection_id, kind, enabled) -> bool                  # 返回原值；CapabilityToggled
      async def set_primary(self, scope, kind: PrimaryKind, connection_id: str | None) -> str | None  # 返回原值；连接没有该类或没打开 → InvalidRequestError；PrimaryChanged
      async def set_search(self, scope, *, enabled: bool, provider: Literal["search-model","search-key"] | None,
                           api_key: str | None) -> SearchSettings                                   # 返回原设置；给了 api_key 就建或更新 search-key 连接（密钥进保管库）；SearchChanged
      async def disconnect(self, scope, connection_id) -> Disconnected
          # 先 tokens.revoke（出网错误 → revoked=False，不挡断开）；再 forget；一个事务里删连接文档、
          # primaries_after_disconnect 的 PrimaryChanged、ConnectionRemoved；search-key → 搜索回 search-model + SearchChanged
  ```
- Produces（`forms.py`，栏目 `connections`，标题中英都给；`touches`：connect/complete/disconnect 为 `{"grant","setting"}`，其余 `{"setting"}`）：
  | 命令 | 入参模型字段 | effect / change | undoable / 撤回 |
  | --- | --- | --- | --- |
  | `connections.connect` | `provider: Literal["google","feishu"]`；`capabilities: list[Literal["calendar","todo","contact","mail","doc","message","self_message"]] \| None = None`；`browser_hash: str \| None = None`（不进表单） | OWNER_DOMAIN / create | False；`data={"authorize_url": ...}` |
  | `connections.complete` | `provider`、`code: str`、`state: str`、`browser_hash`（不进表单） | OWNER_DOMAIN / create | False；`data={"connection_id","created","ask_primary":[...]}`；`AttemptInvalid` 交回 `ok=False, reason=...`，不抛 |
  | `connections.disconnect` | `connection_id: str` | OWNER_DOMAIN / delete | False；表单字段说明写「断开后要重新连，撤不回」；`data={"provider","revoked","notice"?}`，飞书带 notice「请到飞书里移除玄圃的授权」 |
  | `connections.set_capability` | `connection_id`、`kind`（同上 Literal）、`enabled: bool` | OWNER_DOMAIN / modify | 撤回：反向 `set_capability` 原值；`NeedsAuthorization` → `ok=False, data={"needs_authorization": True}` |
  | `connections.set_primary` | `kind: Literal["calendar","todo","contact"]`、`connection_id: str \| None` | OWNER_DOMAIN / modify | 撤回：反向 `set_primary` 原值 |
  | `connections.set_search` | `enabled: bool`、`provider: Literal["search-model","search-key"] \| None = None`、`api_key: SecretStr \| None = None` | OWNER_DOMAIN / modify | 撤回：反向 `set_search`（原 `enabled`、`provider`，不带密钥） |
  查询 `connections.list`（无参数）→ `overview`。函数签名：`command_specs(*, flow: Provider[OAuthFlow], settings: Provider[ConnectionSettings], undo: Provider[UndoRegistry]) -> list[CommandSpec]`、`query_specs(*, settings: Provider[ConnectionSettings]) -> list[QuerySpec]`。表单用 `form_from_model(..., section="connections")`，`browser_hash` 用 `replace(form, fields=tuple(f for f in form.fields if f.name != "browser_hash"))` 去掉；每个字段 `json_schema_extra={"label": {"zh","en"}}`。
- Produces（`export.py`）：`class ConnectionsExportable: name = "connections"; __init__(self, *, storage, tokens: TokenService, gate: Provider[Gate], settings: ConnectionSettings)`；`export` 写 `connections/connections.jsonl`（overview 的连接行）与 `connections/settings.jsonl`（正本、搜索）；`erase`：每个连接先过闸（OWNER_DOMAIN、change delete、`OWNER_LABEL`、`OWNER_SAID`、action `connections.<provider>.erase`）再 `revoke`，记结果；再删保管库里这位主人全部 `conn-` 开头的密钥（`vault.names(owner_id)`）、本线四个集合的全部文档（一个事务）；不发事件。
- [ ] **Step 1: 失败测试**（命令走 `InMemoryCommandBus(TableGate(FakeBudget()))` + `FakeUndo`；授权用 Task 6 的 `FakeOAuthClient`）：`test_forms.py`——`test_all_six_commands_register_with_forms_and_effect`（验收 13）；`test_external_labels_denied`（验收 12：执行者 `butler`、`labels=(EXTERNAL_LABEL,)`、`origin=EXTERNAL_DERIVED` 调 `set_primary`、`set_search`、`disconnect`、`connect` → 都 `ok=False`、未动数据）；`test_set_primary_undo_restores`（验收 8：改成另一家 → `primary` 立刻是新的、`PrimaryChanged`；撤回后回到原来那家）；`test_set_search_undo_keeps_key`；`test_set_capability_needs_authorization`；`test_connect_complete_via_bus`；`test_complete_invalid_attempt_ok_false`；`test_list_has_no_secrets`（overview JSON 里没有 `secret_refs`、令牌、`conn-` 字样）。`test_settings.py`——`test_disconnect_revokes_once_and_lists_empty`（验收 1 后半）；`test_disconnect_primary_falls_back`（验收 9）；`test_disconnect_only_primary_and_search_key`（Review Focus 5）；`test_disconnect_revoke_failure_still_removes`；`test_feishu_disconnect_notice`。`test_export.py`——`test_export_has_no_tokens`；`test_erase_zero_docs_and_secrets_revoke_each_once`（验收 14：A 连 Google 与飞书、填了搜索密钥 → erase 后四个集合零文档、保管库 A 名下零 `conn-` 密钥、Google 撤销 1 次、B 的数据原样）。
- [ ] **Step 2: 跑确认失败** → **Step 3: 实现** → **Step 4: 通过**，ruff/mypy 无错。
- [ ] **Step 5: 提交** `L5：连接设置、六条命令与查询、导出与注销`。

### Task 9: 组合、HTTP 接口、端到端验收

**Files:**
- Modify: `server/composition/connections.py`
- Create: `server/api/v2/connections.py`
- Test: `tests/server/connections/test_composition.py`、`tests/server/connections/test_http.py`、`tests/server/connections/test_acceptance.py`

**Interfaces:**
- Consumes: Task 3–8 全部。
- Produces（组合）：`compose(composer)`：读 `ConnectionsSection`；`require` `Storage`、`Gate`、`UndoRegistry`、`SecretVault`、`ModelGateway`、`UsageMeter`；建一个共享 `httpx.AsyncClient`？——**不建**：每家插件一个 `make_client(<HOSTS>, timeout=section.http_timeout_seconds)`，用 `composer.add_resource("connections.http", ...)` 在生命周期里开关（资源不交出端口，交出的客户端由 `on_ready` 交给插件实例；或插件实例在组合时以「取客户端的函数」构造——实现者二选一，但关停时必须关掉客户端）。交出 `SourceDirectory`（`ConnectionDirectory`，`sources` 是 12 个 `Gated*` 对象，按 `source_id` 为键）与 `WebSearch`（`RoutedWebSearch`）；登记六条命令、一条查询、`ConnectionsExportable`；`composer.migration_set("connections")`。另加模块级可选参数供测试注入传输：`def compose(composer: Composer, *, transport: httpx.AsyncBaseTransport | None = None) -> None`。
- Produces（HTTP，只经 `CommandBus`；`ScopeDep`、`result_json` 取自 `server.api.v2.forms`）：
  - `GET /v2/connections` → `{"connections", "primary", "search"}`（`connections.list` 的结果原样）。
  - `POST /v2/connections/{provider}/start`：`google|feishu` → 请求体可选 `{"capabilities": [...]}`，生成 nonce、写 Cookie（取舍 9），派 `connections.connect`，回 `result_json`；`search-model` → 派 `set_search{enabled:true, provider:"search-model"}`；`search-key` → 请求体 `{"api_key": str}`（`extra="forbid"`，缺了 400）派 `set_search{enabled:true, provider:"search-key", api_key}`；别的 provider 404。
  - `GET /v2/connections/{provider}/callback?code=&state=&error=`：只认 `google|feishu`；有 `error` → 303 到 `return_path?status=error&reason=<admin_approval（error 为 admin_policy_enforced 或含 admin）|denied（access_denied）|failed>`；否则派 `connections.complete`（Cookie 的哈希作 `browser_hash`），按结果 303（取舍 8），并清掉 Cookie。
  - `DELETE /v2/connections/{connection_id}` → 派 `connections.disconnect`。
  - `PUT /v2/connections/primary`：请求体 `{"kind": "calendar"|"todo"|"contact", "connection_id": str | null}`（`extra="forbid"`）→ 派 `connections.set_primary`。
- [ ] **Step 1: 失败测试**：`test_composition.py`——`test_compose_with_filler_finishes`（`connections.compose` + `composition_filler.compose` 后 `finish()` 成功；`SourceDirectory`、`WebSearch` 是本线实现；`tests/server/test_v1_wiring.py` 也照跑过）。`test_http.py`（照 `tests/server/governance/test_http.py` 起应用：`gate.compose` + `connections.compose(transport=MockTransport(合并 fake_google/fake_feishu 的 handler))` + filler，`SecretVault` 用 `MemorySecretVault` 预置平台应用 secret）——`test_google_roundtrip_start_callback_list_delete`（验收 1：`start` 回 `authorize_url` 并设 Cookie，从 URL 取 `state`，带 Cookie 回调 → 303 `status=connected`；`GET` 列出能力；`DELETE` 后列表空、`FakeGoogle` 撤销调用 1 次；全程没碰任何 `/v1/admin` 接口）；`test_feishu_roundtrip`；`test_callback_error_admin_approval`；`test_callback_wrong_cookie_rejected`；`test_other_owner_404_or_empty`（验收 3：B 列表为空，`DELETE` A 的 id 得 `ok=False` 或 404，A 的连接还在）；`test_put_primary`；`test_search_start_endpoints`；`test_disabled_flag_404`。`test_acceptance.py`——`test_no_secret_leaks_anywhere`（验收 2：连接、刷新、读、写、断开各一遍后，把 `MemoryStorage` 里全部文档体、全部事件载荷、`caplog` 全部日志、全部闸门判定 summary 拼成一个串，找不到任何访问令牌、刷新令牌、`code`、`code_verifier`）；`test_long_mail_body_not_persisted`（验收 6：5,000 字邮件读一次后，正文里每个 50 字窗口都不出现在上面那个串里，读回 `label.trust=="external"`）；`test_search_default_and_switch`（验收 7：新主人 `GET` 搜索是 `search-model` 打开；`set_search` 关 → `WebSearch.search` 抛 `reason=="off"`；`ScriptedModel` 不支持搜索 → `model_lacks_search`；填密钥后走 `FakeBrave`）；`test_owner_only_writes_through_directory`（验收 4、5：经 `SourceDirectory.get("google.calendar")` 建带别人的日程 → `OutwardNotAllowed`，`FakeGoogle.writes()==0`；`feishu.self_message` 的收件人是主人 open_id）；`test_two_calendars_primary_switch_and_undo`（验收 8 经 HTTP）。
- [ ] **Step 2: 跑确认失败** → **Step 3: 实现** → **Step 4: 通过** `$PY -m pytest -q -p no:cacheprovider tests/server/connections tests/plugins/connections tests/server/test_v1_wiring.py tests/server/test_v1_composition.py`。
- [ ] **Step 5: 提交** `L5：组合根接线与 /v2/connections 接口，端到端验收`。

### Task 10: 文档与收尾

**Files:**
- Modify: `docs/architecture/connections.md`（加「第一版：主人自己的连接」一节）、`docs/guides/operations.md`（「第一版配置」下 `v1.connections` 小标题）、新建 `docs/guides/connections.md`（主人怎么连、自托管的人怎么在 Google Cloud 与飞书开放平台登记应用：回调地址、要开的权限、Google 应用验证限制——未验证最多 100 个测试用户、授权 7 天过期，第 8 天前后要重新授权；受限范围要安全评估；飞书核对结果）、`docs/guides/README.md`（加链接）、`docs/architecture/http-api.md`（`/v2/connections` 五条的请求与响应形状）、`docs/product-gap.md`（插件一行：连接第一版在内核进程里跑，第 4 波 M2 挪出——设计稿风险 7）、`docs/roadmap.md`（已在写计划时加了计划链接，这里不动）。
- 若实现中有契约不够用的地方，写进设计稿第 8 节末尾「契约变更请求（第 1 波）」。

- [ ] **Step 1: 写文档**；`docs/guides/` 里的命令只写实际跑过的（如 `$PY -m pytest ... tests/server/connections` 的真实输出）。
- [ ] **Step 2: 跑完成定义**（lane-context 的四条命令，全量测试后台跑）并记下输出。
- [ ] **Step 3: 提交** `L5：连接的架构说明、使用手册与运维配置`。

### Task 11: 来源端口的三条加法（L4 的 B1、B4、B5，协调者 2026-12-01 交给本线）

> 在 Task 10 之前做，文档一并写到。依据：L4 设计稿第 8 节「契约变更请求（第 1 波）」B1、B4、B5。全部是加法、带缺省值，旧签名照常可用。协调者同意本线为此改 W0b 的 `server/kernel/connectors/sources.py`、`tests/fakes/sources.py` 与来源契约套件。

**Files:**
- Modify: `server/kernel/connectors/sources.py`、`tests/fakes/sources.py`、`tests/contracts/sources_suite.py`（及必要时 `tests/contracts/test_sources_contract.py`）
- Modify: `plugins/connections/google/{calendar,tasks,mapping}.py`、`plugins/connections/feishu/{calendar,tasks,mapping}.py`、`server/contexts/connections/application/gated.py`
- Test: `tests/plugins/connections/test_google_sources.py`、`test_feishu_sources.py`、`tests/server/connections/test_gated.py`（与对应的假服务器）

**Interfaces（加法）:**
```python
@dataclass(frozen=True) class EventDraft:   # 末尾追加
    client_id: str | None = None      # 幂等键：同一主人同一 client_id 再建一次，交回已有的那条
    notes: str | None = None          # 描述，写进对方日程的 description
    timezone: str | None = None       # IANA 时区名；不认识的抛 ValueError
@dataclass(frozen=True) class EventPatch:   # 末尾追加 notes: str | None = None；timezone: str | None = None
@dataclass(frozen=True) class TodoDraft:    # 末尾追加 client_id: str | None = None；notes: str | None = None
@dataclass(frozen=True) class TodoPatch:    # 末尾追加 notes: str | None = None
class CalendarSource(Protocol):
    async def get_event(self, scope: Scope, external_id: str) -> ExternalEvent | None: ...   # 没有（或已取消）返回 None
```
- 假实现：`FakeCalendar.get_event`；`FakeCalendar.create_event`、`FakeTodos.create_todo` 按（主人，client_id）去重；`notes`、`timezone` 收下即可（`ExternalEvent` 不加字段）。
- 契约套件：`CalendarContract.test_get_event`（自己的取得到、不存在 None、别的主人 None）、`CalendarContract.test_create_same_client_id_returns_existing`（第二次返回同一 `external_id`，列表里只有一条）、`TodoContract.test_create_same_client_id_returns_existing`；待办这条以类属性 `supports_client_id: bool = True` 控制，不支持的来源（Google Tasks 没有幂等接口）子类写 `False`，用例 `pytest.skip` 并写明原因。
- Google 日历：给了 `client_id` 时用自定义事件 id `hashlib.sha256(client_id.encode()).hexdigest()`（只含 0-9a-f，合 Google 的 base32hex 规则）；对方回 409 → 读回这条（`get_event`）交回；读回是已取消的 → `SourceWriteFailed(False)`，写明「这个 client_id 对应的日程已被删除」。`notes` → `description`；`timezone` → `start.timeZone`、`end.timeZone`。`get_event` 用 `GET .../events/{id}`，404 或 `status=cancelled` 返回 None。
- Google Tasks：不支持 `client_id` 去重（在报告与使用手册里写明）；`notes` → 任务 `notes`。
- 飞书日历：`client_id` → 创建接口的 `idempotency_key`（先用 WebFetch 核对参数名与长度限制，超长就用 `sha256` 截短）；`notes` → `description`；`timezone` → `start_time.timezone`、`end_time.timezone`；`get_event` 用 `GET .../events/{id}`。飞书任务：`client_id` → 创建接口的 `client_token`（同样先核对）；`notes` → `description`。
- 过闸：`GatedCalendar.get_event` 是 `READ_EXTERNAL`（`op="get_event"`）。带 `client_id` 且这家支持去重的新建，不给闸门 `idempotency_key`（重发由对方去重，安全；否则 R0 会挡住正是 B4 要的那次重试）；不支持的（Google Tasks）照旧给。闸门摘要不含 `notes`。

- [ ] **Step 1: 失败测试**（契约套件三条 + 插件层：Google 409 读回、取消的抛错、请求体带 `description`/`timeZone`；飞书请求带 `idempotency_key`/`client_token`/`description`/`timezone`；`test_gated.py`：`get_event` 一条 `READ_EXTERNAL` 判定；带 `client_id` 的建日程判定里 `idempotency_key is None`，不带的不是 None）。
- [ ] **Step 2: 跑确认失败** → **Step 3: 实现** → **Step 4: 通过**（`tests/contracts tests/plugins/connections tests/server/connections`），ruff、`$MYPY server plugins` 范围内无错、边界 3/389。
- [ ] **Step 5: 提交** `L5：来源端口加法：取单个日程、新建幂等键、描述与时区（L4 的 B1、B4、B5）`。
