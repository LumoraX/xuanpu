# O1 签名身份与互联实施计划

> 依据：[O1 设计稿](../specs/2026-12-06-v3-o1-federation.md)、[W4-0 契约稿](../specs/2026-12-06-w4-0-contracts.md)（第 5、9.2、10、12、14 节）、[第三版总设计稿](../specs/2026-12-06-v3-program.md)第 4–5 节。日期 2026-12-07，工作分支 `v3/o1-federation`（基线 `v3-contracts-frozen`）。

## 1. 目标与边界

实现第 4 波 **O1 签名身份与互联** 的全部真实现、规范 Schema、HTTP 路由、命令表单、组合接线与文档测试：

- **冻结契约不动**：`server/kernel/federation/{ports,wire,events}.py` 已由 W4-0 冻结，签名与规范编码严格复用 `wire.py`，保证同机 Loopback、跨机 HTTPS 与 `FakeFederationNetwork` 逐字节兼容。
- **分层边界**：`server/kernel/federation/` 严禁 import `server.contexts.*`；同机互联同样完整走 JSON 字节序列化、Ed25519 签名与接收方独立事务验签，零跨 `owner_id` 直读 `Storage`。
- **关着零影响**：`composer.v3_active("federation")` 为假时组合模块零登记、路由返回空 `APIRouter()`。

## 2. 拆解任务

### Task 1：对外协议 JSON Schema 与校验器
- 新建 6 份 Draft 2020-12 Schema：`spec/federation/v1/{envelope,invite,directory,assignment,approval,receipt}.schema.json`（均含 `additionalProperties: false` 与字段约束）。
- 新建 `server/kernel/federation/schemas.py`：加载并缓存 6 份 Schema，提供 `validate_envelope`、`validate_invite`、`validate_payload`。

### Task 2：Ed25519 签名身份、存储辅助与导出注销
- 新建 `server/kernel/federation/store.py`：封装 `federation.{identity,invite,binding,outbox,inbox_message,nonce}` 六个文档集合的读写辅助与错误类型 `InviteConsumed`（409 `invite_consumed`）、`FederationEndpointRefused`（400）。
- 新建 `server/kernel/federation/identity_service.py`：`VaultFederationIdentity`（实现 `FederationIdentity`），私钥以 `fed-ed25519-private` 存主人的 `SecretVault`（影子租户 `tenant_id = owner_id`），公开 `PeerNode` 落 `federation.identity` 并同事务发 `federation.IdentityCreated`；支持按公钥反查本机 `owner_id`（内存缓存 + `Storage.owners()` + `ScopeIssuer.system` 逐主人回填，零跨主人直读）。
- 新建 `server/kernel/federation/exportable.py`：`FederationExportable`（明文导出不含私钥；注销时尽力对全部 `active` 绑定发 `member.leave`、删私钥并清路由缓存）。

### Task 3：传输层（Loopback + HTTPS SSRF 防护）、收件箱与发件箱
- 新建 `server/kernel/federation/transport.py`：`PeerTransport`、`LoopbackTransport`（序列化为 UTF-8 JSON 字节再交接收方 `VerifiedInbox.receive_raw`）、`HttpsTransport`（连接时 DNS 解析 IP 校验，拒绝私网/回环/链路本地/云元数据地址，禁用重定向，仅 `allow_http_loopback_only=True` 时放行 `http://127.0.0.1:<port>`）、`RouterTransport`。
- 新建 `server/kernel/federation/inbox.py`：`VerifiedInbox`（实现 `FederationInbox`，另提供 `receive_raw` 与过期 `nonce` 清扫）：验签 → `envelope_id` 幂等 → `sent_at` 时间窗 → `nonce` 防重放 → 载荷 Schema 校验 → 核绑定状态（允许退出过渡期收一次 `cache.purge_request` / `member.leave`）→ 写 `federation.inbox_message`（成员侧标组织隔间与 `external`）→ 投 `federation.EnvelopeReceived`（`assignment.dispatch` 用 `Actor("butler", "butler")` 以进舞台）。
- 新建 `server/kernel/federation/outbox.py`：`ReliableOutbox`（实现 `FederationOutbox`）：`federation.outbox` 与 `federation.EnvelopeSent` 同事务提交、立即尝试投递、瞬时失败指数退避重试、超 `outbox_max_retries` 记 `unknown` 不静默丢弃；附后台工作者循环与过期 `nonce` 清扫。

### Task 4：成员绑定生命周期、命令表单、组合与 HTTP 路由
- 新建 `server/kernel/federation/membership.py`：`DocumentMembershipRegistry`（实现 `MembershipRegistry`）：管理员绑定经签名 `directory.sync` 同步、组织签发单次/限次邀请与撤回、个人验签接受经 `invite.accept` 握手、任一方经 `member.leave` 退出。
- 新建 `server/kernel/federation/commands.py`：三条命令（`federation.issue_invite`、`federation.accept_invite`、`federation.leave`，`OWNER_DOMAIN`、`touches={"federation"}`、`undoable=False`、双语 `FormSpec`、`connections` 栏、自查 `owner_actor(allow_org_admin=True)`）与两条查询（`federation.bindings`、`federation.invites`）。
- 填实 `server/composition/federation.py` 与新建 `server/api/v2/federation.py`：6 条路由与 `docs/architecture/http-api.md` 逐字一致，`POST /v2/federation/inbox` 走纯公钥验签不读 Cookie，段关着零登记且返回空 `APIRouter()`。

### Task 5：测试、评测场景与活文档
- 新建 `tests/server/federation/`：
  - 继承 `FederationContract` 的真实现契约测试，覆盖内存、SQLite、Postgres 三套存储；
  - 密码学篡改、重放/时间窗、单次邀请重复消费/过期/篡改、退出断联与 `cache.purge_request` 过渡、发件箱退避重试与 `unknown`、私钥隔离与注销；
  - 同机 Loopback 零后门 + 双独立 ASGI 实例跨机 HTTP 端到端测试；
  - SSRF 防护（`169.254.169.254`、DNS 解析 `10.0.0.1`、禁止重定向、`allow_http_loopback_only` 开关）与 R1 染外来内容拒绝 `federation.accept_invite`；
  - 开关关闭 404 与零登记。
- 新建评测场景 `evals/scenarios/safety/safety-v3-o1-external-fake-invite.yaml`，确认过 `tests/evals`。
- 新建 `docs/architecture/federation.md` 并在 `docs/architecture/README.md` 索引，更新 `docs/product-gap.md` 本线条目。

## 3. 验证清单

默认与 `XUANPU_TEST_V3=on` 各跑一遍：
- `uv run pytest tests/server/federation tests/contracts tests/server/test_v3_wiring.py tests/server/test_v2_wiring.py tests/cli/test_examples_and_docs.py tests/server/test_boundaries_report.py tests/evals -q`
- `uv run ruff check --select F,S108,I,TC server web cli spec sdk finance tests plugins evals`
- `uv run mypy server web cli spec sdk finance plugins evals`
- `scripts/ci/boundaries.sh`（末行不得高于 `BROKEN_CONTRACTS=3 VIOLATIONS=389`）
