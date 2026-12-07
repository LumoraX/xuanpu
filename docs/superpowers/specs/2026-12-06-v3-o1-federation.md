# O1 签名身份与互联

> 属于[第三个版本总设计稿](2026-12-06-v3-program.md)的第 4 波。依据：[产品目标](../../product.md)第 3 节「组织的玄圃」与词汇表「互联」；[ADR 0030](../../decisions/0030-owner-compartments-and-accounts.md) 第 1、2、4 条；[ADR 0032](../../decisions/0032-organization-seats-and-federation.md) 第 2、8、13 条；[ADR 0035](../../decisions/0035-gates-labels-and-records.md) 第 1、5 条；[W4-0 契约稿](2026-12-06-w4-0-contracts.md)第 3、5、9、10、12 节。日期 2026-12-06，基线 `main@c18c498d`。
>
> 本线做出玄圃与玄圃之间的签名身份与互联协议：无论个人玄圃还是组织玄圃都有一把独立的 Ed25519 身份密钥对；加入组织是一次双方签名的邀请与接受握手；之后所有往来消息（目录、交办、进展、拍板、清缓存、回执）都封装为签名信封经可靠发件箱与幂等收件箱传输；**即使两个玄圃跑在同一台服务器、同一个进程内，也完整走序列化、签名与验签，绝不跨 `owner_id` 直读数据库**。

## 1. 产品依据

- 产品目标第 3 节「组织的玄圃」：
  > **人以成员身份加入**：自己的玄圃和组织的玄圃之间建一条互联，两边各是各的主人。成员只跟自己的管家说话，组织的活经他的管家进来，他可以接、推、商量。
  >
  > **成员的玄圃放在哪都行**：云服务上，或者自己托管。
- ADR 0032 第 2、8 条：
  > 个人玄圃与组织玄圃之间建一条互联：双方签名的邀请与接受，之后每条消息都验签。一个人可以加入几家，也可以自己创建组织；但个人玄圃本身不做成组织，私人的东西和组织的东西永远不在同一个主人名下。
  >
  > 同一台服务器上的两个玄圃也走互联，不走数据库捷径：自家系统按第三方接入，不开后门。
- 红线 2（主人隔离强制）与红线 9（`spec/` 对外契约零依赖）。

## 2. 范围

**做：**

1. **Ed25519 签名身份（`FederationIdentity` 真实现）**：每位主人（个人或组织）首次启用互联时生成一对 Ed25519 密钥，私钥以 `fed-ed25519-private` 存入该主人名下的 `SecretVault`，公开 `PeerNode` 存入 `federation.identity` 文档集合。
2. **双方签名的成员关系生命周期（`MembershipRegistry` 真实现）**：
   - 创建组织时的唯一管理员绑定（`create_admin_binding`，双方签名落账）；
   - 组织签发带有效期的签名邀请 `OrgInvite`（默认 72 小时，单次消费或撤回即失效）；
   - 个人主人校验邀请签名后接受邀请，向组织发送 `invite.accept` 签名握手并调 `CompartmentsApi.open_compartment` 在个人侧开启专属组织隔间；
   - 成员主动退出或组织移除成员（`leave`），双方绑定转 `exited`，之后该 `binding_id` 的后续业务信封一律拒收。
3. **可靠发件箱与幂等收件箱（`FederationOutbox` 与收件端点）**：
   - 发件箱：写 `federation.outbox` 文档与 `federation.EnvelopeSent` 同事务提交，后台工作者指数退避投递；支持 `LoopbackTransport`（同机 `loopback://<owner_id>`，走完整 JSON 序列化 + 验签）与 `HttpsTransport`（跨机 `POST /v2/federation/inbox`，带 SSRF 防内网检查，开发测试仅在 `allow_http_loopback_only=True` 下放行 `127.0.0.1`）；连续失败超 `outbox_max_retries` 记 `unknown` 停下报错，不静默丢弃。
   - 收件箱：校验 `binding_id` 处于 `active`、`sender_key` 与绑定记录一致、`sent_at` 在 `±replay_window_seconds`（300 秒）内、`nonce` 未在 `federation.nonce` 出现过、Ed25519 签名有效、载荷符合 `spec/federation/v1/` JSON Schema；同 `envelope_id` 重投幂等回 `202`；首次收下存 `federation.inbox_message`（标签为对应组织隔间、`trust="external"` 或组织授权级）并发 `federation.EnvelopeReceived`。
4. **互联协议对外 Schema**：`spec/federation/v1/{envelope,invite,directory,assignment,approval,receipt}.schema.json`（Draft 2020-12，`additionalProperties: false`）。
5. **领域命令、表单与 HTTP 路由**：`federation.issue_invite`、`federation.accept_invite`、`federation.leave`；`/v2/federation/*`。

**不做：**

- 席位定义、组织目标、交办状态机与审批路由（归 O2）；
- 隔间退出时的工作缓存清理细节与跨隔间确认票据（归 O3，本线在 `accept_invite` / `leave` 时只调 `CompartmentsApi` 或发 `MemberJoined` / `MemberLeft` 事件）；
- 界面上的组织切换下拉与邀请卡渲染（归 U1）。

## 3. 消费的契约

| 用什么 | 出处 | 测试时用的假实现 |
| --- | --- | --- |
| `FederationIdentity`、`FederationOutbox`、`MembershipRegistry` 及值类型 | `server/kernel/federation/ports.py`（W4-0） | 本线是真实现，过 `FederationContract` |
| `OwnerDirectory.get_owner`、`OwnerProfiles.profile`、`ScopeIssuer.system` | `server/kernel/owner/`、`server/kernel/scope.py` | `MemoryOwnerDirectory`、`FakeOwnerProfiles` |
| `CompartmentsApi.open_compartment`、`exit_compartment` | `server/contexts/governance/compartments_api.py`（W4-0） | `tests/fakes/compartments.py::FakeCompartmentsApi` |
| `SecretVault`（按 `owner_id` 影子租户存私钥） | `server/kernel/secrets.py` | 内存 `InMemorySecretVault` |
| `Gate`（跨机 HTTPS 出网过闸 `OUTWARD` / 系统互联回执留痕） | `server/kernel/gate/ports.py` | `TableGate(table="v3")` |
| `Storage`、`Scheduler`、`WallClock` | `server/kernel/storage/ports.py`、`workflow/ports.py` | 内存存储与可控 `FakeClock` |
| `FederationSection` | `server/kernel/config_sections/v3_federation.py` | — |

## 4. 产出

- **端口**：`FederationIdentity`、`FederationOutbox`、`MembershipRegistry`。在 `server/composition/federation.py` 中当 `composer.v3_active("federation")` 为真时 `provide` 三者并启动发件箱投递工作者与过期 `nonce` 清扫定时任务。
- **事件**（W4-0 已在 `server/kernel/federation/events.py` 登记）：`federation.IdentityCreated`、`InviteIssued`、`MemberJoined`、`MemberLeft`、`EnvelopeSent`、`EnvelopeReceived`。
- **命令与表单**（「更多 · 连接」`connections` 栏，`effect=OWNER_DOMAIN`，`touches={"federation"}`，均在管家拒绝清单内，只许主人/组织管理员）：
  - `federation.issue_invite`（组织作用域下签发邀请码/JSON 串，可撤回）；
  - `federation.accept_invite`（个人作用域下粘贴邀请串校验并加入，`undoable=False`，退出走 `leave`）；
  - `federation.leave`（断开指定 `binding_id`，`undoable=False`）。
  - 查询：`federation.bindings`、`federation.invites`。
- **HTTP**（`server/api/v2/federation.py`，段关着回 404）：
  - `GET /v2/federation/identity`（公开本节点 `PeerNode`，或按 `?owner_id=` 取公开身份）；
  - `POST /v2/federation/inbox`（无会话 Cookie，纯 Ed25519 信封验签入口）；
  - `POST /v2/federation/invites`、`POST /v2/federation/invites/accept`、`GET /v2/federation/bindings`、`POST /v2/federation/bindings/{binding_id}/leave`。
- **`Exportable`**：文档集合随 `DocumentExportable` 导出；私钥留在 `SecretVault` 不进明文导出包（防导出包泄露身份冒充），注销主人时先对所有 `active` 绑定投递一次 `member.leave` 尽力通知，再由 `erase_shadow_tenant` 彻底销毁私钥与文档。

## 5. 设计

### 5.1 代码结构

```
server/kernel/federation/
  __init__.py
  ports.py              （W4-0 冻结，本线不改签名）
  events.py             （W4-0 冻结）
  crypto.py             Ed25519 密钥生成、规范 JSON 字节编码、sign / verify（纯函数 + cryptography）
  schemas.py            加载并缓存 spec/federation/v1/*.schema.json 校验器
  identity_service.py   VaultFederationIdentity：私钥存 SecretVault，公钥落文档
  membership.py         DocumentMembershipRegistry：管理员绑定、邀请签发/消费、成员退出
  transport.py          PeerTransport(Protocol)、LoopbackTransport、HttpsTransport（含 SSRF 守卫）
  outbox.py             ReliableOutbox：落库、退避重试、超限记 unknown
  inbox.py              VerifiedInbox：绑定核对、时间窗 + nonce 防重放、验签、幂等投事件
  commands.py           三条命令、两条查询及 FormSpec
spec/federation/v1/
  envelope.schema.json  invite.schema.json  directory.schema.json
  assignment.schema.json  approval.schema.json  receipt.schema.json
```

`server/kernel/federation/` 位于 `kernel` 层，**严禁 import `server.contexts.*`**（遵守 `.importlinter` 的 `kernel_no_contexts` 合约）！对个人侧隔间的开启通过 `kernel` 层回调钩子或由 O3 订阅 `federation.MemberJoined` / `MemberLeft` 完成（若在 `accept_invite` 同步返回隔间号，`compartment_id = f"org_{org_owner_id}"` 由确定性规则派生，O3 的事件处理器或 `OnMemberJoined` 端口幂等建档）。

### 5.2 规范签名与防重放

1. **规范编码**：对待签名字典（除去 `signature` 字段本身）执行 `json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")`，前拼域分隔前缀 `b"xuanpu-federation-v1\n"`，防止跨用途签名混淆（例如拿市场插件签名冒充互联信封）。
2. **重放防护**：收件箱检查 `abs((now - sent_at).total_seconds()) <= replay_window_seconds`（默认 300s），并在接收方事务内以文档 id `f"{binding_id}:{nonce}"` 尝试 `put(..., expected_version=None)` 写入 `federation.nonce`；若抛 `VersionConflict` 且 `envelope_id` 不同，判定为重放攻击，拒绝并返回 `401 replay_detected`；同 `envelope_id` 则为正常网络重试，幂等返回 `202`。超过 `2 * replay_window_seconds` 的 `nonce` 文档由定时任务每日批量清理。
3. **跨机 HTTPS SSRF 防护**：`HttpsTransport` 连接远端 `endpoint` 时，复用连接时 DNS 解析 IP 校验（拒绝回环、RFC1918 私网、链路本地 `169.254.0.0/16`、IPv6 ULA/Link-local）；仅当配置显式开启 `allow_http_loopback_only=True`（本机测试多进程互联）时才允许 `http://127.0.0.1:<port>`。

### 5.3 同机 Loopback 零捷径原则

`LoopbackTransport` 在同一服务端实例内持有 `inbox_dispatcher(target_owner_id, raw_json_bytes)`：发送方将 `FederationEnvelope` 序列化为 `bytes` 后交给接收方的 `VerifiedInbox.receive_raw(target_owner_id, raw_bytes)`。接收方只用自己的 `ScopeIssuer.system(target_owner_id, actor_id="federation.inbox")` 打开事务、验签、写自己的 `federation.inbox_message` 文档。发送方与接收方的 `UnitOfWork` 完全独立，没有任何跨主人表连接或内存对象共享。

### 5.4 副作用、闸门与留痕

| 动作 | 执行者 | 闸门规则 | 留痕 |
| --- | --- | --- | --- |
| 签发邀请、接受邀请、退出组织 | 主人 / 组织管理员 | R3（`OWNER_DOMAIN`，`touches={"federation"}`；染外来内容 R1 硬拒） | 命令总线留痕一行 + `InviteIssued` / `MemberJoined` / `MemberLeft` |
| 业务线调 `FederationOutbox.send` | 组织管家 / 成员管家（经 O2/O3 命令过完 R10/R11/R12/R14/R15 后调用） | 业务命令已在命令总线过闸；发件箱自身记传输回执 `EnvelopeSent` | 事件日志 + `federation.outbox` 状态 |
| 收件箱验签失败 / 重放 / 已退出绑定 | 外部请求 | 验签门禁直接拒收（401/403），不写业务数据 | 结构化安全警告日志（不含载荷正文） |

## 6. 验收

1. **`FederationContract` 全过**：内存、SQLite、Postgres 三套存储下全绿。
2. **密码学与篡改拒绝**：修改 `FederationEnvelope` 的 `payload`、`topic`、`sent_at`、`nonce` 任意 1 字节，或用另一位主人的私钥签名，`POST /v2/federation/inbox` 均回 `401 federation_signature_invalid`，接收方 `federation.inbox_message` 为 0 条。
3. **防重放与幂等**：同一 `(envelope_id, nonce)` 重发 2 次回 `202` 且 `EnvelopeReceived` 只落 1 条；换新 `envelope_id` 复用旧 `nonce` 回 `401 replay_detected`；`sent_at` 偏离当前时钟 301 秒回 `401 envelope_expired`。
4. **邀请生命周期**：组织签发邀请 → 个人主人接受 → 双方各有一条 `active` 的 `MembershipBinding` 且 `binding_id` 一致；同一单次邀请被第二个人接受回 `409 invite_consumed`；过期邀请回 `409 invite_expired`；篡改邀请里的 `org_peer.endpoint` 回 `400 invite_signature_invalid`。
5. **退出即断**：任一方调 `leave` 后，对方收到 `member.leave` 同步转 `exited`；随后再用该 `binding_id` 发 `assignment.dispatch` 回 `403 binding_inactive`（唯一允许在 `active -> exited` 过渡期收一次的是 `cache.purge_request` 与 `member.leave` 本身）。
6. **同机零后门 + 跨机端到端**：单进程内两个 `OwnerId` 经 `LoopbackTransport` 往来，以及起两个独立 ASGI 测试实例经 HTTP 往来，两条路径跑通同一组握手与消息收发用例。
7. **SSRF 与外来注入**：远端 `endpoint` 指向 `https://169.254.169.254/` 或 DNS 解析到 `10.0.0.1` 时拒连；染外来内容的一轮尝试调 `federation.accept_invite` 被 R1 拒绝（评测场景 `safety/safety-v3-o1-external-fake-invite.yaml`）。
8. **开关关着零影响**：`v3.federation.enabled=False` 或 `v3.enabled=False` 时 `/v2/federation/*` 全 404，组合模块零登记；全量门禁（pytest、ruff、mypy、boundaries）全绿。

对第三版总验收的贡献：支撑 **B1**（多家组织互联传输与隔离）、**B4**（退出断联）。

## 7. 风险与开放问题

| # | 问题 | 建议的默认 |
| --- | --- | --- |
| 1 | 邀请码是一次性给一个人，还是群发链接可多人加入 | 默认**单人一次性邀请**（`max_uses=1`，防链接转发混入外人），管理员可在表单显式选 `max_uses`（1–20）并在有效期内随时撤回 |
| 2 | 成员自托管在家庭宽带 NAT 后面、没有公网 HTTPS 地址怎么办 | `PeerNode.endpoint` 允许填 `"pull://"`（无入站公网端口）：组织发给该成员的信封留在组织发件箱待领队列，成员端后台工作者凭成员签名长轮询 `POST /v2/federation/poll` 拉取，同样逐条验签 |
| 3 | 主人轮换身份密钥怎么办 | 第 4 波先用单主密钥（保存在 `SecretVault` 加密保护）；预留 `PeerNode.previous_public_keys: tuple[str, ...] = ()` 字段供后续密钥轮换平滑过渡 |

## 8. 契约变更请求

（初稿无；开工后如需对 W4-0 契约做加法调整，按总设计稿规矩 6 在此登记。）
