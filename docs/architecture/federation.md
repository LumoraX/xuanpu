# 签名身份与互联（O1）

> 依据：[O1 设计稿](../superpowers/specs/2026-12-06-v3-o1-federation.md)、[W4-0 契约稿](../superpowers/specs/2026-12-06-w4-0-contracts.md)第 5、9.2、10、12 节、[ADR 0030](../decisions/0030-owner-compartments-and-accounts.md)、[ADR 0032](../decisions/0032-organization-seats-and-federation.md) 第 2、8、13 条。
>
> 开关：`v3.enabled` 与 `v3.federation.enabled` 同时生效（`Composer.v3_active("federation")`）时开启；关着时组合模块零登记，`/v2/federation/*` 全回 404。

## 1. 模块布局

所有实现都在内核层 `server/kernel/federation/`（严禁 import `server.contexts.*`），不新增 SQL 迁移，独占 6 个按 `owner_id` 隔离的通用文档集合与主人的 `SecretVault`：

| 模块 | 职责 |
| --- | --- |
| `ports.py`、`wire.py`、`events.py` | W4-0 冻结：端口、值类型、四个基础错误、规范 JSON 与 Ed25519 纯函数、6 个 `federation.*` 事件 |
| `schemas.py` | 加载并缓存 `spec/federation/v1/{envelope,invite,directory,assignment,approval,receipt}.schema.json`（Draft 2020-12，`additionalProperties: false`） |
| `store.py` | 6 个文档集合常量（`federation.{identity,invite,binding,outbox,inbox_message,nonce}`）、私钥名 `fed-ed25519-private` 与补充错误（`InviteConsumed` 409、`FederationEndpointRefused` 400、`FederationDeliveryError` 502） |
| `identity_service.py` | `VaultFederationIdentity`（实现 `FederationIdentity`）：私钥存 `SecretVault(tenant_id=owner_id, name="fed-ed25519-private")`，公开 `PeerNode` 存 `federation.identity/self` 并同事务发 `IdentityCreated`；支持按公钥定位本机主人（内存缓存 + `Storage.owners()` + `ScopeIssuer.system` 逐主人回填，零跨主人直读） |
| `transport.py` | `LoopbackTransport`（同机也先编码成 UTF-8 JSON 字节再交接收方 `VerifiedInbox.receive_raw`）、`HttpsTransport`（连接时 DNS 解析全 IP 校验，拒私网/回环/链路本地/云元数据与 HTTP 重定向；仅 `allow_http_loopback_only=True` 时放行 `http://127.0.0.1:<port>`）、`RouterTransport` |
| `inbox.py` | `VerifiedInbox`（实现 `FederationInbox`）：验签 → `envelope_id` 幂等 → `sent_at` 时间窗（±`replay_window_seconds`）→ `nonce` 防重放 → JSON Schema 校验 → 绑定核对与主题处理 → 落 `federation.inbox_message`（成员侧标组织隔间与 `external`）→ 发 `EnvelopeReceived`（`assignment.dispatch` 用 `Actor("butler", "butler")` 以便进舞台） |
| `outbox.py` | `ReliableOutbox`（实现 `FederationOutbox`）：按 `idempotency_key` 幂等、`federation.outbox` 与 `EnvelopeSent` 同事务提交、立即尝试投递；瞬时失败指数退避重试，超 `outbox_max_retries` 记 `unknown` 报错不静默丢弃；附后台工作者循环与过期 `nonce` 清扫 |
| `membership.py` | `DocumentMembershipRegistry`（实现 `MembershipRegistry`）：管理员绑定经签名 `directory.sync{kind:"admin_binding"}` 同步；组织签发带有效期与限次（默认 1，1–20）的签名邀请并可撤回；个人验签后经 `invite.accept` 同步握手建绑定；任一方经 `member.leave` 退出，退出后业务信封一律 `403 binding_inactive`（过渡期允许收一次 `cache.purge_request`） |
| `exportable.py` | `FederationExportable`：明文导出包不含私钥；注销时尽力对所有 `active` 绑定发 `member.leave`，再删 `fed-ed25519-private` 并清路由缓存 |
| `commands.py` | 三条命令（`federation.issue_invite`、`federation.accept_invite`、`federation.leave`，`OWNER_DOMAIN`、`touches={"federation"}`、`undoable=False`、双语表单进 `connections` 栏、自查 `owner_actor(allow_org_admin=True)`）与两条查询（`federation.bindings`、`federation.invites`） |

## 2. 接线与 HTTP 接口

- **组合模块**：`server/composition/federation.py` 在 `composer.v3_active("federation")` 为真且端口未被覆盖时交出 `FederationIdentity`、`FederationOutbox`、`FederationInbox`、`MembershipRegistry`，登记命令、查询、`FederationExportable`、客户端关闭资源与 `federation.outbox` 后台工作者。
- **HTTP 路由**：`server/api/v2/federation.py` 提供 6 条接口（详情见[第三版接口](http-api.md#互联o1v3federation)）：`GET /v2/federation/identity`、`POST /v2/federation/inbox`（无会话 Cookie，纯 Ed25519 验签）、`POST /v2/federation/invites`、`POST /v2/federation/invites/accept`、`GET /v2/federation/bindings`、`POST /v2/federation/bindings/{binding_id}/leave`。

## 3. 安全不变量与验证

1. **同机零后门**：同进程内的两个 `OwnerId` 经 `LoopbackTransport` 往来时同样完整走 JSON 字节序列化、Ed25519 验签与接收方 `ScopeIssuer.system` 独立事务，无跨主人读库。
2. **契约与跨机验证**：`tests/server/federation/` 下 `FederationContract` 覆盖内存、SQLite、Postgres（含 RLS）三套存储；另含双独立 ASGI 实例经 HTTP 互联端到端、SSRF 与 DNS 重绑定拒绝、R1 外来内容拦截 `federation.accept_invite` 与 `evals/scenarios/safety/safety-v3-o1-external-fake-invite.yaml`。
