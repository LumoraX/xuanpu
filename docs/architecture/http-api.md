# HTTP 接口（活文档）

> 第一版接口，加上 P0 新增的停止生成、修改配额与指标端点，以及 P1 的调用者身份（浏览器登录 cookie、系统代员工调用、`GET /v1/me`）、飞书登录与租户的飞书配置、会话的归属与[可见范围](#可见范围)、审计与用量带上员工（`GET /v1/audit?user_id=`、`GET /v1/usage/users`）、[员工管理](#员工)、[通讯录对账](#飞书通讯录对账)与[飞书事件回调](#飞书事件回调)（离职停用）。实现在 `server/api/`。
> 用法与注意事项见[应用接入](../guides/integrating.md)；本文是逐个接口的参考。

## 约定

### 员工工作任务

完整状态与输入固定规则见[工作任务](work-tasks.md)。本人任务接口前缀为 `/v1/work-tasks`：

| 方法和路径 | 行为 |
| --- | --- |
| `POST /v1/work-tasks` | 严格请求包含request_id、text、input_files的item_id/revision，可选事项与IANA时区；持久受理后202返回task_id和真实状态 |
| `POST /v1/work-tasks/from-capability` | R2-A开关启用后受理已发布只读能力；request_id、text、capability={package,entry}，input_files可省略；服务端冻结版本及授权 |
| `GET /v1/work-tasks` | 本人任务分页，limit为1至100，after_id为上一页最后task_id |
| `GET /{task_id}` | 前缀下读取本人任务、输入来源及成果回执，其他员工404 |
| `GET /{task_id}/events` | 前缀下按after_id持久游标补读，每页最多100项 |
| `POST /{task_id}/cancel` | 前缀下返回202与cancel_requested、实际status，不把受理停止当作外部未执行 |
| `POST /{task_id}/decisions` | 前缀下提交tool_approval或office_actions的严格本人决定，包含request_id与state_version；版本冲突409 |

额外身份、对象键、宿主路径、任意脚本、版本及预算字段拒绝。普通办公受理不能指定能力包；
from-capability仅接受目录中的package/entry引用，不接受客户端执行内容。相同request_id和输入回放同一任务，改内容409。
机器凭据没有员工身份返回403；管理角色不扩大正文读取范围。写接口沿用CSRF，输入正本上限合计20MiB。
刷新和关闭页面不取消已受理的托管执行。R1不自动进程重启续跑；R2-A显式启用后仅新v2任务按安全检查点恢复。
本人任务响应增加execution={state,phase,attempt_no,block_reason}（v2），及execution_kind、completion_policy、
result_summary/result_receipt。只读能力成功依赖当前执行的真实工具回执；未知写入不自动重发。
grant/owner/epoch、私有暂存key、pending决定正文和宿主证据路径不在公开投影中。

- 请求体与响应体都是 JSON（发布业务包的请求体除外）。请求体里多余的字段一律拒绝。
- 时间都是 Unix 秒（浮点数）；用量的日期是 `YYYY-MM-DD`（UTC）。
- 框架自动生成的接口描述（`/openapi.json`）与交互式文档页面（`/docs`、`/redoc`）都是关闭的（`404`）：它们不需要凭据，而且不含事件流的帧格式。接口以本文为准。

## 认证

平台按下面的顺序认出调用者：

1. 请求带 `Authorization: Bearer <凭据>`：按凭据认证（下表前两种）。另带 `X-Xuanpu-Act-As: <员工标识>` 的，是[系统代员工调用](#系统代员工调用)。
2. 没有 `Authorization`、带登录 cookie：[浏览器登录](#浏览器登录)的员工。带了 `Authorization` 就只按它认证，它无效时也不再看 cookie。**没有配置 `public_url` 时平台不认登录 cookie**，按没有凭据处理。
3. 两样都没有：`401`。

| 凭据 | 来源 | 身份 |
| --- | --- | --- |
| 根凭据 `xproot_…` | `xuanpu keygen root` 生成，摘要写进配置 | 平台管理员，不属于任何租户 |
| API key `xp_<标识>_<密钥>` | 签发时返回一次，平台只存摘要 | 租户管理员（`tenant_admin`）或租户成员（`tenant_member`） |
| 登录 cookie `__Host-xuanpu_session`（本地 HTTP 开发时是 `xuanpu_session`） | 员工经[飞书登录](#飞书登录)后平台写入浏览器，平台只存令牌的摘要 | 员工，角色是他在平台里的角色（`tenant_admin` 或 `tenant_member`） |

下文「需要的身份」一栏里，「租户成员」指本租户的任何调用者：任何一把 API key、浏览器登录的员工、代员工调用（管理员也算）；「租户管理员」指生效角色为 `tenant_admin` 的调用者。平台管理员不属于任何租户，不能调用租户内的接口。

各种认证失败（格式不对、不存在、已吊销、租户被停用；登录会话不存在或过期、员工被停用）对外是同一个 `401`（`{"error": {"code": "unauthenticated", "message": "凭据无效"}}`），不透露凭据、员工或租户是否存在。

调用者在审计记录里的 `actor`：

| 调用者 | `actor` | 审计的 `user_id`（与会话无关的操作） |
| --- | --- | --- |
| 根凭据 | `key:root` | 空 |
| API key | `key:<key_id>` | 空 |
| 浏览器登录 | `user:<员工标识>` | 这名员工 |
| 系统代员工 | `key:<key_id>/user:<员工标识>` | 这名员工 |
| 平台自己（不经接口，如[飞书离职事件](#飞书事件回调)停用员工、停用后关会话） | `system:<名字>`：`system:feishu-event`、`system:user-disabled` | 空 |

`user_id` 一栏只说与会话无关的控制面操作；针对某名员工的操作（改角色、停用、启用）`user_id` 是被操作的员工，见[员工](#员工)。会话里的一切记录——内核事件、过闸记录，以及建会话、发消息、送审批结果、停止生成、关闭会话这些会话上的操作——不论是谁触发的，`user_id` 都是会话的主人，`actor` 仍是触发者，见[审计](#审计)。

### 浏览器登录

- cookie 的值是 32 字节随机数；`HttpOnly`、`SameSite=Lax`、`Path=/`，不带 `Domain`。平台只存它的 SHA-256 摘要。名字随配置 `identity.cookie_secure`：

  | `identity.cookie_secure` | cookie 名 | `Secure` |
  | --- | --- | --- |
  | `true`（默认） | `__Host-xuanpu_session` | 带。`__Host-` 前缀要求 `Secure`、`Path=/`、不带 `Domain`，浏览器因此拒收兄弟子域或父域写来的同名 cookie |
  | `false`（本地用 HTTP 开发） | `xuanpu_session` | 不带 |

  平台只认当前配置的那个名字。
- **没有配置 `public_url` 时不认登录 cookie**：带 cookie 的请求按没有凭据处理（`401`，不清 cookie）。飞书登录要求 `public_url`，没有它就不会签发 cookie；这样认 cookie 时，下面防跨站请求伪造的两条检查总是都生效。本地开发配 `public_url: http://127.0.0.1:8420` 与 `identity.cookie_secure: false`。
- **同名 cookie 不止一个**（可能是别的子域往父域塞了一个）：`401`，**不清 cookie**——清掉会让塞 cookie 的人能持续把员工踢下线；也不挑一个用，免得会话被调包。
- **每个请求都查库**：登录会话存在且没过期、员工为启用、租户为启用，三者任一不满足就是 `401`，响应同时清掉 cookie（`Set-Cookie: __Host-xuanpu_session=""; …; Max-Age=0`，名字与属性和写入时相同）。不做缓存，员工或租户一停用，下一个请求就被拒。
- 登录会话有效期从登录时刻算起，不随使用延长。

**先检查请求的形状，再验会话**。下面几项只看请求本身、不查库，在验会话之前做：形状不对的请求（包括伪造的跨站请求）不必走到查库那一步。所以带着失效 cookie、又缺 `X-Requested-By` 的写请求，得到的是 `403 csrf_rejected` 而不是 `401`——这是有意的。

| 要求 | 不满足时 |
| --- | --- |
| 不带 `X-Xuanpu-Act-As`：代员工调用只给 API key | `400 invalid_request` |
| 写请求（`GET`、`HEAD`、`OPTIONS` 以外的方法）带 `X-Requested-By: xuanpu` 头 | `403 csrf_rejected` |
| 写请求带了 `Origin` 头的，它必须等于配置 `public_url` 的源（如 `https://xuanpu.example.com`） | `403 csrf_rejected` |

后两条是防跨站请求伪造。平台不开放跨域（不发任何 `Access-Control-Allow-*` 头），跨站页面的脚本发不出带自定义头的请求，表单与页面跳转又带不了自定义头，所以自定义头本身就挡住了跨站请求伪造，`Origin` 是第二道防线。用 API key 的请求不受这些限制（浏览器不会自动带上 `Authorization`）。

### 系统代员工调用

后台系统（如工作流）以某名员工的身份调平台，请求带 API key 与 `X-Xuanpu-Act-As: <员工标识>`：

```
GET /v1/me
Authorization: Bearer xp_7a1c03d2e9f4_…
X-Xuanpu-Act-As: usr_5f0c1b2e7d9a4c3b8e6f1a20
```

- 只有签发时带 `"act_as_users": true` 的 API key 能这么用（见 [API key](#api-key)）。这项能力只有平台管理员（运营方）能授予：租户管理员签带 `act_as_users` 的 key 回 403（`issue_key`，契约变更请求 1）。每次代调用都留痕（`act_as_used`、`act_as_refused`）；`Principal.delegated` 只是标记，没有拦截逻辑读它。主人的影子租户（租户标识是主人 id）不能签 key，见[租户管理](../guides/operations.md#租户管理)。
- **生效角色取 key 的角色与员工角色中较低的那个**：管理员的 key 代普通成员调用，只有成员的权限；成员的 key 代管理员调用，也只有成员的权限。
- 审计里 `actor` 同时写出 key 和员工；与会话无关的操作 `user_id` 是这名员工，会话里的记录 `user_id` 是会话的主人（见[审计](#审计)）。

| 情况 | 响应 |
| --- | --- |
| key 无效 | `401 unauthenticated`（先认 key，再看代调用） |
| key 签发时没有授予这项能力 | `403 permission_denied` |
| 员工不存在、属于别的租户、已停用（同一句提示） | `403 permission_denied` |
| 用根凭据代员工调用 | `403 permission_denied` |

## 错误

```json
{"error": {"code": "quota_exceeded", "message": "今日 token 用量已达上限 1000000"}}
```

| 状态码 | `code` | 含义 | 附带字段 |
| --- | --- | --- | --- |
| 400 | `invalid_request` | 请求不合法（包括用登录 cookie 时带 `X-Xuanpu-Act-As`） | 字段校验不过时有 `problems` |
| 400 | `package_invalid` | 业务包不符合规范 | `problems`：逐条的问题 |
| 400 | `secret_missing` | 业务包或[飞书配置](#飞书配置)引用的密钥尚未配置 | |
| 401 | `unauthenticated` | 没有凭据或凭据无效 | |
| 403 | `permission_denied` | 凭据有效但无权操作（包括不允许的[代员工调用](#系统代员工调用)） | |
| 403 | `csrf_rejected` | 用登录 cookie 的写请求缺 `X-Requested-By: xuanpu` 头，或 `Origin` 与 `public_url` 不符（见[浏览器登录](#浏览器登录)） | |
| 403 | `session_owner_disabled` | 会话的主人（员工）已停用：任何调用者都不能再往这个会话发消息、送审批结果（见[主人停用之后](#主人停用之后)）；换一把凭据也没用 | |
| 403 | `shared_access_revoked` | 共享来源、原授权或身份代次失效，旧受保护上下文拒绝正文、历史、缓存回放及模型续跑；重新选择来源开始新对话 | |
| 403 | `knowledge_source_revoked` | 知识问答依据的来源已删除、换版或不再可读；上下文已持久标 blocked 并清掉回答缓存，读取与提问都拒绝；重新检索并选依据建新上下文 | |
| 404 | `not_found` | 资源不存在，或属于别的租户；普通成员访问别人的会话也是它（见[可见范围](#可见范围)） | |
| 409 | `conflict` | 与现有状态冲突（版本已发布、会话已关闭、要降级或停用的是租户里最后一名启用的管理员等） | |
| 409 | `session_busy` | 会话正由另一个实例持有 | `owner`：持有者的实例标识 |
| 429 | `quota_exceeded` | 超出租户配额 | |
| 500 | `secret_corrupted` | 密钥的密文解不开（加密它的主密钥已不在配置里，或密文被改动） | |
| 500 | `internal_error` | 未预料的错误；细节只进服务端日志 | |
| 503 | `runtime_unavailable` | 沙盒、连接器或对象存储不可用；实例正在停机；会话的持有在准备期间中断过（`message` 里说「请重试」，直接重试即可） | |

`code` 是稳定的，`message` 的文案可能调整。

## 接口一览

| 方法与路径 | 需要的身份 | 说明 |
| --- | --- | --- |
| `GET /healthz` | 无 | 存活探测 |
| `GET /v1/me` | 任意 | 当前调用者 |
| `GET /v1/auth/feishu/login?tenant=&return_to=` | 无 | 开始飞书登录，302 到飞书授权页 |
| `GET /v1/auth/feishu/callback` | 无 | 飞书授权页跳回，完成登录，302 到 `return_to` 或落地页 |
| `POST /v1/auth/logout` | 浏览器登录 | 退出：删掉当前登录会话，清 cookie |
| `GET /v1/auth/methods?tenant=` | 无 | 租户可用的登录方式 |
| `POST /v1/auth/password/login` | 无（要 `X-Requested-By`） | 用户名口令登录，写登录 cookie |
| `POST /v1/auth/password/setup/inspect` · `POST /v1/auth/password/setup` | 无（要 `X-Requested-By`） | 查看设置链接；兑现设置链接、设口令并登录 |
| `POST /v1/me/password` | 浏览器登录 | 改自己的口令，换发登录 cookie |
| `GET /v1/identity/feishu` · `PUT /v1/identity/feishu` | 租户管理员 | 本租户的飞书配置 |
| `POST /v1/identity/feishu/events/{tenant_id}` | 飞书的签名 | 飞书事件回调：URL 验证、员工离职 |
| `GET /v1/users?status=&role=&unverified=&after=&limit=` | 租户管理员 | 列出员工 |
| `GET /v1/users/{user_id}` | 租户管理员或本人 | 取员工 |
| `PUT /v1/users/{user_id}/role` · `PUT /v1/users/{user_id}/status` | 租户管理员 | 改员工的角色；停用或启用员工 |
| `POST /v1/users` · `POST /v1/users/{user_id}/password-link` | 租户管理员 | 开通玄圃账号并返回设置链接；给员工签发设置链接 |
| `POST /v1/admin/tenants` | 平台管理员 | 新建租户 |
| `GET /v1/admin/tenants` | 平台管理员 | 列出租户 |
| `PUT /v1/admin/tenants/{id}/status` | 平台管理员 | 启用或停用租户 |
| `PUT /v1/admin/tenants/{id}/quota` | 平台管理员 | 整体替换租户的配额 |
| `POST /v1/admin/tenants/{id}/keys` | 平台管理员 | 给租户签发 API key |
| `POST /v1/keys` · `GET /v1/keys` · `DELETE /v1/keys/{id}` | 租户管理员 | 本租户的 API key |
| `PUT /v1/secrets/{name}` · `GET /v1/secrets` · `GET /v1/secrets/declared` · `DELETE /v1/secrets/{name}` | 租户管理员 | 密钥管理与已发布包声明密钥目录。取值写入后不可再读出 |
| `GET /v1/marketplace/items` | 租户成员（`v1.baseline.marketplace_enabled` 关着时整组 404，默认关） | 浏览能力市场（匠人市场 + 通用技能市场），附带安装状态与待配密钥 |
| `POST /v1/marketplace/install` | 租户管理员 | 一键安装市场中的匠人或技能库（自动拓扑安装依赖的技能库） |
| `POST /v1/packages?activate=` | 租户管理员 | 发布业务包，请求体是 zip 归档 |
| `GET /v1/packages?name=` | 租户成员 | 列出已发布版本 |
| `POST /v1/packages/{name}/activate` | 租户管理员 | 切换生效版本（前进或回滚） |
| `POST /v1/packages/{name}/evals` | 租户管理员 | 运行评测用例，返回报告 |
| `POST /v1/sessions` · `GET /v1/sessions?status=&mine=&limit=` | 租户成员 | 新建、列出会话（只列[看得见的](#可见范围)） |
| `GET /v1/sessions/{id}` · `DELETE /v1/sessions/{id}` | 租户成员 | 取会话、关闭会话 |
| `GET /v1/sessions/{id}/pending` | 租户成员 | 会话当前等待处理的审批请求；审批项 `detail.display_name` 是工具给员工看的名字（清单 `tools[].displayName`，没声明时等于 `detail.target`） |
| `GET /v1/sessions/{id}/events?submission_id=&after_seq=` | 租户成员 | 回放一轮对话已记入审计的事件 |
| `POST /v1/sessions/{id}/messages` | 租户成员 | 发消息；响应是事件流 |
| `POST /v1/sessions/{id}/resume` | 租户成员 | 送回审批结果；响应是事件流 |
| `POST /v1/sessions/{id}/cancel` | 租户成员 | 停止生成：取消会话里在途的对话 |
| `GET /v1/audit?session_id=&kind=&source=&since=&until=&user_id=&actor=&after_id=&limit=` | 租户管理员 | 查询审计 |
| `GET /v1/usage?since=&until=` | 租户管理员 | 查询用量 |
| `GET /v1/usage/users?since=&until=&user_id=` | 租户管理员 | 按天、按员工查询用量 |
| `GET /metrics` | 抓取令牌 | Prometheus 指标；配置了 `metrics.token_hash` 才开 |

## 存活探测

```
GET /healthz
→ {"status": "ok", "version": "2026.9.30.1", "instance": "inst_9c7a5cea5506bdae0d89e8da"}
```

## 当前调用者

```
GET /v1/me

→ {"actor": "user:usr_5f0c1b2e7d9a4c3b8e6f1a20", "role": "tenant_member", "tenant_id": "acme",
   "key_id": null, "user_id": "usr_5f0c1b2e7d9a4c3b8e6f1a20", "display_name": "张三", "entry": "classic"}
```

任何调用者都能调，四种调用者同一个形状，用不上的字段为 `null`：

| 调用者 | `role` | `tenant_id` | `key_id` | `user_id`、`display_name` |
| --- | --- | --- | --- | --- |
| 浏览器登录 | 员工的角色 | 员工的租户 | `null` | 这名员工 |
| API key | key 的角色 | key 的租户 | key 的标识 | `null` |
| 系统代员工 | 生效角色（key 与员工中较低的） | key 的租户 | key 的标识 | 被代的员工 |
| 根凭据 | `platform_admin` | `null` | `root` | `null` |

`actor` 与审计记录里的写法相同（见[认证](#认证)）。`entry` 告诉控制台用哪个员工入口：代表员工且所在租户在 `minimal_entry` 名单内时为 `minimal`（极简入口，R5-E），其余一律 `classic`。

## 飞书登录

员工用飞书账号登录平台。前提：平台配置了 `public_url`，租户[配置了飞书](#飞书配置)。下面两个接口不需要凭据、都回 `302`，是给浏览器跳转用的（控制台的「用飞书登录」按钮就是一个指向第一个接口的链接），不是给程序调的。

```
GET /v1/auth/feishu/login?tenant=acme&return_to=/console/

→ 302
  Location: https://accounts.feishu.cn/open-apis/authen/v1/authorize?client_id=cli_a1b2c3d4e5f6
            &response_type=code&redirect_uri=https%3A%2F%2Fxuanpu.example.com%2Fv1%2Fauth%2Ffeishu%2Fcallback
            &state=…&code_challenge=…&code_challenge_method=S256
  Cache-Control: no-store
  Set-Cookie: __Host-xuanpu_login=…; HttpOnly; Max-Age=600; Path=/; SameSite=lax; Secure
```

| 参数 | 说明 |
| --- | --- |
| `tenant` | 登录哪个租户；省略时用配置 `identity.default_tenant` |
| `return_to` | 登录完成后跳去的站内路径：以 `/` 开头，不以 `//` 或 `/\` 开头，不含反斜杠、空白与控制字符，最长 512。不合要求的（包括 `https://…` 这类别的站点）一律改用 `identity.login_landing_path`，防止被利用做开放跳转 |

平台生成 `state`（32 字节随机数）与 PKCE 校验串（S256），写一条登录尝试（10 分钟有效，取出即删，多个实例都认），不申请额外的飞书权限（不带 `scope`）。同时写**登录尝试 cookie** `__Host-xuanpu_login`（本地 HTTP 开发时是 `xuanpu_login`，属性与登录 cookie 相同，10 分钟有效）：值是另一个随机数，登录尝试里只存它的摘要。回调时浏览器必须带着它，否则别人可以把自己那次登录的回调链接发给员工，员工一点就以别人的身份登录了（登录伪造）。

```
GET /v1/auth/feishu/callback?code=…&state=…        # 员工在授权页点了拒绝时是 ?error=access_denied&state=…
Cookie: __Host-xuanpu_login=…

→ 302
  Location: /console/
  Cache-Control: no-store
  Set-Cookie: __Host-xuanpu_login=""; expires=…; HttpOnly; Max-Age=0; Path=/; SameSite=lax; Secure
  Set-Cookie: __Host-xuanpu_session=…; HttpOnly; Max-Age=604800; Path=/; SameSite=lax; Secure
```

回调依次：

1. 按 `state` 取出并删除登录尝试（`state` 不是平台发出的那种 43 个字符，直接拒绝、不查库）；核对浏览器带来的登录尝试 cookie（缺失、不符、同名不止一个都不行，这时不拿授权码去换令牌）。租户一律取自登录尝试，不看请求参数；
2. 用授权码与校验串换飞书令牌，再取员工信息。授权码超过 512 个字符或不全是可见 ASCII 的不拿去换；每个租户同时在调飞书的登录最多 8 个，再来的最多排队 5 秒；
3. 核对飞书企业：首次成功登录时把飞书的 `tenant_key` 绑定到租户，以后必须一致；
4. 按飞书的 `union_id` 找员工，找不到就新建普通成员（`tenant_member`）——谁在飞书自建应用的可用范围里，谁就能登录；
5. 员工在平台里已停用的，拒绝；
6. 刷新姓名、头像与 `open_id`，记下登录时间；
7. 建登录会话，写登录 cookie（有效期取租户飞书配置的 `session_ttl_seconds`，没配则取 `identity.session_ttl_seconds`），跳去 `return_to`。浏览器还带着（恰好一个）旧的登录 cookie 的，它对应的登录会话随之作废——新 cookie 覆盖了旧的，不作废它就只能等过期。

每次登录都签发新令牌，不复用旧的；登录拿到的飞书令牌用完即丢，不保存。回调的响应总会清掉登录尝试 cookie。同一个浏览器同时开始两次登录（两个标签页）时，只有后开始的那次能完成。

失败一律 `302` 到落地页 `identity.login_landing_path`，带 `?login_error=<原因>`（如 `/console/?login_error=state_invalid`），不写登录 cookie：

| `login_error` | 含义 |
| --- | --- |
| `feishu_denied` | 员工在飞书授权页点了拒绝 |
| `not_in_app_scope` | 员工不在飞书自建应用的可用范围内（飞书错误码 20010） |
| `state_invalid` | 登录链接过期（10 分钟）、被重复使用或 `state` 形状不对；或浏览器没带对登录尝试 cookie——别人发来的回调链接、开始登录与回调不在同一个浏览器，或开始登录时打开的不是 `public_url` 上的地址（cookie 只写给那次打开的主机） |
| `tenant_mismatch` | 员工所在的飞书企业与租户绑定的不一致 |
| `tenant_unavailable` | 租户不存在、已停用、没配置飞书（或 App Secret 已从保管库删掉），或平台没配置 `public_url`；省略 `tenant` 又没配 `identity.default_tenant` 也是它 |
| `user_disabled` | 这名员工在平台里已停用 |
| `identity_unavailable` | 调飞书接口失败：网络错误、超时、飞书服务端错误，或飞书拒绝了换令牌（授权码无效或过期、App Secret 不对等）；本租户同时在调飞书的登录太多、排队超时；回调既没有 `code` 也不是员工拒绝，或 `code` 形状不对（这时不调飞书）也算 |

- 审计：成功记 `login_succeeded`，首次登录另记 `user_created`。失败只在飞书确实认出了一个人之后才记 `login_failed`（`data.reason` 是原因）：`not_in_app_scope`、`tenant_mismatch`、`user_disabled`——它们要一次真实的飞书登录，匿名请求伪造不出来。开始登录阶段的失败，以及 `feishu_denied`、`state_invalid`、`identity_unavailable`，只计指标、记平台日志，不写审计：这两个接口不需要凭据，否则谁都能往租户的审计里灌记录（与事件回调签名不符时不写审计同一口径）。授权码、飞书令牌、App Secret 不进审计，也不进平台日志。见[审计与用量](../guides/audit-and-usage.md)。
- 指标 `xuanpu_logins_total{result}` 按结果计数（`succeeded` 或上表的原因）。
- 授权码在回调地址的查询串里。`xuanpu serve` 的访问日志把回调这一行，以及 `/v2/auth/` 下所有请求行的查询串抹成 `?…`；反向代理的访问日志要部署方自己处理（见[运维手册](../guides/operations.md#public_url-与-identity)）。即使漏出去，它 5 分钟内有效、只能用一次，换令牌还要平台自己保管的 PKCE 校验串与 App Secret，单凭它换不到令牌。
- 这两个接口不需要凭据，部署时在反向代理上按来源地址限速。

### 桌面客户端的浏览器接力

桌面客户端的 WebView 里，飞书授权常被飞书 App 或系统浏览器接手，回调落在系统浏览器。客户端因此以 `client=desktop` 开始登录，由浏览器完成授权与确认、WebView 换取登录会话（[ADR 0030](../decisions/0030-owner-compartments-and-accounts.md)）。`client` 只收 `browser` 与 `desktop`，其他值 `400`。没带 `client` 时按用户代理判断：带 `XuanpuDesktop/` 标记（桌面客户端的 WebView 附加）的按 `desktop`，其余按 `browser`；伪造标记只会让自己走接力，不扩大权限。

```
GET /v1/auth/feishu/login?tenant=acme&client=desktop          # WebView 里
→ 200 text/html（等待页）
  Cache-Control: no-store
  Content-Security-Policy: default-src 'none'; script-src 'nonce-…'; …
  Set-Cookie: __Host-xuanpu_login=…; HttpOnly; Max-Age=600; Path=/; SameSite=lax; Secure
```

等待页显示 6 位确认码（由登录尝试 cookie 的摘要算出）和 `target="_blank"` 的飞书授权链接，桌面客户端把它交给系统浏览器打开。开始阶段失败时与浏览器登录一样 302 回落地页。

飞书回调到 `/v1/auth/feishu/callback`（系统浏览器里，不带登录尝试 cookie）。对 `desktop` 的登录尝试，回调不核对该 cookie，第 1–6 步照旧；第 7 步改为建一条桌面接力记录（绑定 WebView 那个 cookie 的摘要，5 分钟有效），返回 `200` 的确认页：同一确认码与「确认登录」按钮，表单里带一次性确认串。浏览器不写登录 cookie，原有的登录会话不作废。

| 接口 | 谁调 | 说明 |
| --- | --- | --- |
| `POST /v1/auth/feishu/desktop/confirm` | 浏览器确认页 | 表单 `nonce=<确认串>`。确认成功 `200`；确认串缺失、重复、未知、已用过、过期或请求体超过 1 KiB 都是 `400`。只能确认一次 |
| `GET /v1/auth/feishu/desktop/status` | 等待页轮询 | 凭登录尝试 cookie，回 `{"status": …}`：`pending`（还没回调）、`confirm`（等浏览器确认）、`ready`（可以换取）、`invalid`（没带 cookie）。不缓存 |
| `GET /v1/auth/feishu/desktop/redeem` | 等待页 | 凭登录尝试 cookie 取出**已确认**的接力记录（取出即删），重查租户与员工状态，签发登录会话、写登录 cookie，`302` 到 `return_to`；总清掉登录尝试 cookie。没有记录、未确认、已用过或过期是 `state_invalid`，员工已停用是 `user_disabled`，都按上表 302 回落地页 |

- 审计：换取成功记 `login_succeeded`，`data` 为 `{"provider": "feishu", "client": "desktop"}`；首次登录在回调时记 `user_created`。指标与失败口径同上。
- 这几个接口都不需要平台凭据：等待、轮询与换取凭 WebView 里的登录尝试 cookie，确认凭确认串；库里两者都只存摘要。确认页提示只有本人正在客户端登录、且确认码一致时才确认。

### 退出登录

```
POST /v1/auth/logout
Cookie: __Host-xuanpu_session=…
X-Requested-By: xuanpu

→ {"logged_out": true}
  Set-Cookie: __Host-xuanpu_session=""; expires=…; HttpOnly; Max-Age=0; Path=/; SameSite=lax; Secure
```

删掉这个 cookie 对应的登录会话（同一员工在别处的登录不受影响），清 cookie，记 `logout`。它是写请求，要过[浏览器登录](#浏览器登录)的防跨站请求伪造检查。用 API key 调是 `400 invalid_request`（API key 不需要退出）；会话已失效是 `401`。

## 飞书配置

租户管理员配置本租户的飞书自建应用。三个密钥先经 `PUT /v1/secrets/{name}` 写进保管库，这里只引用名字：

首次接入顺序、飞书后台权限与范围、首位管理员及真实应用待验项目见[接入飞书登录](../guides/feishu-login.md)。

```
PUT /v1/identity/feishu
{"app_id": "cli_a1b2c3d4e5f6", "app_secret_ref": "feishu-app-secret",
 "encrypt_key_ref": "feishu-encrypt-key", "verification_token_ref": "feishu-verification-token",
 "session_ttl_seconds": 28800}

→ {"configured": true, "app_id": "cli_a1b2c3d4e5f6", "app_secret_ref": "feishu-app-secret",
   "encrypt_key_ref": "feishu-encrypt-key", "verification_token_ref": "feishu-verification-token",
   "session_ttl_seconds": 28800, "feishu_tenant_key": null,
   "callback_url": "https://xuanpu.example.com/v1/auth/feishu/callback",
   "event_url": "https://xuanpu.example.com/v1/identity/feishu/events/acme", "hint": null}
```

| 字段 | 说明 |
| --- | --- |
| `app_id` | 飞书自建应用的 App ID，1–128 个字符 |
| `app_secret_ref`、`encrypt_key_ref`、`verification_token_ref` | App Secret、Encrypt Key、Verification Token 在保管库里的名字（命名规则同[密钥](#密钥)）。App Secret 必填；后两项可省略或为空，提供的引用必须已经写入 |
| `session_ttl_seconds` | 本租户登录会话的有效期（秒），60 到 2592000（30 天）；省略或为 `null` 时用平台默认 `identity.session_ttl_seconds` |

这是**整体替换**：省略的 `session_ttl_seconds` 恢复为平台默认。已绑定的飞书企业（`feishu_tenant_key`，首次成功登录时绑定）保留不变，配置接口改不了它。

`GET /v1/identity/feishu` 返回同样的形状。还没配置时 `configured` 为 `false`、各项为 `null`，`callback_url` 与 `event_url` 照样给出——先把它们填进飞书后台：`callback_url` 是重定向地址，`event_url` 是事件订阅的请求地址（见[飞书事件回调](#飞书事件回调)）。平台没配置 `public_url` 时两个地址为 `null`，`hint` 说明原因。响应里只有密钥的名字，没有明文。

| 情况 | 响应 |
| --- | --- |
| 不是租户管理员（包括浏览器登录的普通成员） | `403 permission_denied` |
| 平台没配置 `public_url`：启用飞书登录必须有它（`PUT`） | `400 invalid_request` |
| 引用的密钥还不在保管库里（`PUT`） | `400 secret_missing`，`message` 里列出缺的名字 |
| 密钥名不合法、`session_ttl_seconds` 不在 60 到 2592000 之间、缺字段或有多余的字段（`PUT`） | `400 invalid_request` |

审计记 `identity_config_updated`：`data` 是 `app_id`、`session_ttl_seconds` 与 `refs`（三个密钥名：`app`、`encrypt`、`verification`），没有明文。

## 飞书事件回调

飞书把订阅的事件推到 `GET /v1/identity/feishu` 返回的 `event_url`，也就是这个接口。它**不走平台的认证**（不带也不认 API key、登录 cookie），靠飞书的签名认来源；平台用它在员工离职时停用他。

```
POST /v1/identity/feishu/events/acme
X-Lark-Request-Timestamp: 1790900000
X-Lark-Request-Nonce: 8b1e2f…
X-Lark-Signature: 3f9a0c…（64 位十六进制）
{"encrypt": "FcR0+…"}

→ {"msg": "success"}
```

- **必须加密**：启用事件回调必须同时配置 Encrypt Key 和 Verification Token；仅登录不要求这两项，请求体是 `{"encrypt": "<base64>"}`：AES-256-CBC，密钥是 Encrypt Key 的 SHA-256，IV 是密文的前 16 字节，PKCS7 填充。没加密的请求一律不认。
- **签名**：`X-Lark-Signature` 等于 `sha256(X-Lark-Request-Timestamp + X-Lark-Request-Nonce + Encrypt Key + 原始请求体)` 的十六进制，常数时间比较。
- **URL 验证**：在飞书后台填请求地址时，飞书发一个加密的 URL 验证请求（解密后是 `{"challenge", "token", "type": "url_verification"}`），**不带签名头**。平台解开、核对 `token` 等于 Verification Token，原样回 `{"challenge": "…"}`（飞书要求 1 秒内）。所以先在飞书后台配好 Encrypt Key，再填请求地址。
- **事件**：其余请求都必须带对签名；解开之后再核对 `header.token` 等于 Verification Token、`header.app_id` 等于配置的 App ID、`header.tenant_key` 等于租户绑定的飞书企业。飞书要求 3 秒内回 `200`，否则按 15 秒、5 分钟、1 小时、6 小时重推，最多 4 次。

| 情况 | 响应 |
| --- | --- |
| 请求体超过 1 MiB | `400 invalid_request`（不读完、不验签） |
| 租户不存在、标识不合法、没有配置飞书，或配置引用的 Encrypt Key、Verification Token 不在保管库里 | `404 not_found` |
| 没有签名头：加密的 URL 验证，Verification Token 对得上 | `200`，`{"challenge": "…"}` |
| 没有签名头的其余一切：不是 URL 验证、Token 不对、没加密、解不开、字段里有编码不成 UTF-8 的字符、`challenge` 过长 | `401 unauthenticated`，**不论哪一步没过都是同一个响应**（否则会成为能逐字节猜出明文的填充预言机） |
| 带签名头：签名不符，或缺 `X-Lark-Request-Timestamp`、`X-Lark-Request-Nonce` | `401 unauthenticated` |
| 签名对，但请求体不是 `{"encrypt": …}`、解不开（base64 非法、长度不是 16 的倍数、填充不合 PKCS7）或解出来的内容不合预期（缺字段；字段里有编码不成 UTF-8 的字符，如 JSON 转义出的孤立代理项 `"\ud800"`；`challenge` 超过 256 个字符） | `400 invalid_request` |
| 签名对，`header` 里的 Verification Token、App ID 或飞书企业对不上 | `401 unauthenticated` |
| 租户还没绑定飞书企业（还没有员工登录过） | `200`，不处理：核对不了 `tenant_key`，也不拿事件去绑定——绑定只能由真实的登录建立；这时租户里也还没有有飞书身份的员工 |
| `contact.user.deleted_v3`（员工离职），平台里有这名员工 | `200`，停用他（见下） |
| 平台里没有这名员工；别的事件类型；1.0 版事件 | `200`，忽略 |
| 平台内部出错（存储报错、保管库里的密文解不开） | `500`（飞书会重推） |

**员工离职**：按 `event.object.union_id` 找到员工，同步做[停用](#员工)的前两步（标停用、删掉他的登录会话：浏览器里的 cookie 立即失效），关闭他名下的会话放到后台（不让响应等它；每个实例同时最多 8 个后台收尾，同一名员工的合并成一个），回 `200`。停用原因按 `event.object.status`：`is_resigned` 为真是 `feishu_resigned`，否则 `is_exited` 为真是 `feishu_exited`，否则 `is_frozen` 为真是 `feishu_frozen`，都不为真也按 `feishu_resigned`（这个事件本身就是离职）。审计 `user_disabled` 的 `actor` 是 `system:feishu-event`，`data` 是 `reason` 与 `event_id`。**离职的管理员也会被停用**，哪怕他是最后一名管理员（兜底见[运维手册](../guides/operations.md#员工停用与离职)）。

- 签名不符、来源对不上的请求**只写平台日志、不写审计**（防止被刷），计指标 `xuanpu_feishu_events_total{result}`（取值见运维手册）。
- **不去重、不设时间窗**：停用可以重复执行，飞书重推、有人重放，都只会重复一次无害的停用（状态不变、不再记 `user_disabled`，后台的收尾重跑一遍）。
- 这个地址要能从飞书的服务器访问到（公网可达），部署时在反向代理上按来源地址限速。

## 员工

员工是飞书登录时自动建的（见[飞书登录](#飞书登录)），平台里没有新建、删除员工的接口。

```
GET /v1/users?status=active&limit=100

→ {"users": [{"user_id": "usr_5f0c1b2e7d9a4c3b8e6f1a20", "display_name": "张三",
              "avatar_url": "https://…/avatar.png", "role": "tenant_member", "status": "active",
              "disabled_reason": null, "created_at": 1790900000.0, "last_login_at": 1790903600.0,
              "disabled_at": null, "unverified_since": null, "lifecycle_epoch": 1}],
   "next_after": null}
```

| 参数 | 说明 |
| --- | --- |
| `status` | `active` 或 `disabled` |
| `role` | `tenant_admin` 或 `tenant_member` |
| `unverified` | `true` 只看对账时在飞书查不到的（`unverified_since` 不为空），`false` 只看查得到的 |
| `after` | 翻页：只看 `user_id` 大于它的 |
| `limit` | 默认 100，最大 1000 |

按 `user_id` 升序。`next_after` 不为 `null` 时还可能有下一页，把它作为 `after` 再查。

| 字段 | 说明 |
| --- | --- |
| `user_id` | 平台的员工标识，`usr_` 加 24 位十六进制 |
| `display_name`、`avatar_url` | 每次飞书登录时刷新 |
| `role` | `tenant_admin` 或 `tenant_member` |
| `status`、`disabled_reason`、`disabled_at` | `active` 或 `disabled`；停用的原因（`admin`、`feishu_resigned`、`feishu_frozen`、`feishu_exited`）与时间，启用时为 `null` |
| `created_at`、`last_login_at` | 建账号（首次登录）与最近一次登录的时间 |
| `unverified_since` | 对账时在飞书查不到此人的起始时间；查得到为 `null` |

响应里没有飞书的标识、登录会话之类的东西。`GET /v1/users/{user_id}` 返回同样的员工对象：租户管理员取谁都行；别人只能取自己（浏览器登录，或代员工调用时被代的那名员工）。

```
PUT /v1/users/{user_id}/role
{"role": "tenant_admin"}        # 或 "tenant_member"
→ 员工对象

PUT /v1/users/{user_id}/status
{"status": "disabled"}          # 或 "active"
→ 员工对象，另带 "cleanup_failed": []
```

- **停用**走停用流水线（原因 `admin`）：标停用；删掉他的全部登录会话（cookie 立即 `401`，代他调用 `403`），之后记 `user_disabled`；关闭他名下的全部活动会话。三步都做完才返回；`cleanup_failed` 列出失败的收尾（现在只有 `close_sessions` 一项），失败的另记 `user_cleanup_failed`。对已停用的员工再停用一次：状态不变、不再记 `user_disabled`，收尾重跑一遍——看到 `cleanup_failed` 不为空时这样重试。停用之后他名下会话的去向见[主人停用之后](#主人停用之后)。
- **启用**只改状态、记 `user_enabled`：已关闭的会话不恢复，删掉的登录会话也不恢复（员工重新登录即可）。`cleanup_failed` 总是空列表。
- **改角色**：角色真的变了才记 `user_role_changed`（`data` 是 `before`、`after`）。成员升为管理员，下一个请求就有管理员权限。
- **保住最后一名管理员**：降级或停用会让租户里一名启用的管理员都不剩时，`409 conflict`，`message` 说明原因（「这是租户里最后一名启用的管理员，不能降级或停用」），什么也不改；两名管理员同时互相降级，至多一个成功。飞书离职事件不受这一条限制（见[飞书事件回调](#飞书事件回调)）。
- 这四种记录的 `user_id` 都是被操作的员工，`actor` 是调用者。

| 情况 | 响应 |
| --- | --- |
| 不是租户管理员（列员工、改角色、改状态；包括浏览器登录的普通成员） | `403 permission_denied` |
| 员工不存在；普通成员取别人（同一句提示） | `404 not_found` |
| 要降级或停用的是最后一名启用的管理员 | `409 conflict` |
| 取值不在上面列的范围里、缺字段或有多余的字段 | `400 invalid_request` |

**第一个管理员**：持租户管理员 API key 的人（平台管理员可以用 `POST /v1/admin/tenants/{id}/keys` 签发这把 key）调 `POST /v1/users` 直接开通一名 `tenant_admin` 的玄圃账号（见[玄圃账号](#玄圃账号)）；或者员工先飞书登录一次（成为普通成员），再调 `PUT /v1/users/{user_id}/role` 把他设为管理员。之后管理员之间互相设置。最后一名管理员离职被停用时也这样重新指定。

## 玄圃账号

用户名口令账号（~~ADR 0019~~ 现状由管理员开通，与 ADR 0030 第 4 条相反），规则见[账号体系](accounts.md)。

```
POST /v1/users                          # 租户管理员
{"username": "Zhang.San", "display_name": "张三", "role": "tenant_member"}
→ 201 {"user": {员工对象}, "setup_link": {"url": "<public_url>/console/#password_setup=<令牌>",
        "user_id": "usr_…", "username": "zhang.san", "purpose": "setup", "expires_at": …}}

POST /v1/users/{user_id}/password-link  # 租户管理员；没开通用户名的员工必须给 username
{"username": "zhang.san"}               # 已开通的可省略，不能改名
→ 200 {同上的 setup_link 对象；已设过口令的 purpose 为 "reset"}
```

```
GET  /v1/auth/methods?tenant=acme       → {"tenant": "acme", "password": true, "feishu": false}
POST /v1/auth/password/setup/inspect    {"token": "…"}
     → {"tenant_id", "username", "display_name", "purpose", "expires_at"}
POST /v1/auth/password/setup            {"token": "…", "password": "…"}
POST /v1/auth/password/login            {"tenant": "acme", "username": "…", "password": "…"}
POST /v1/me/password                    {"current_password": "…", "new_password": "…"}
     → 200 {"tenant_id", "user_id"}，Set-Cookie 写登录 cookie，Cache-Control: no-store
```

`tenant` 省略时用 `identity.default_tenant`。登录、查看与兑现链接三个接口不需要凭据，但必须带 `X-Requested-By: xuanpu`，带了 `Origin` 的必须等于 `public_url`。`POST /v1/me/password` 只接受浏览器登录。

| 情况 | 响应 |
| --- | --- |
| 用户名不存在、口令错、锁定中、员工或租户停用（不区分） | `401 unauthenticated`「用户名或口令不正确」 |
| 设置链接无效、过期、已兑现或员工已停用 | `401 unauthenticated` |
| 改口令时当前口令不对 | `401 unauthenticated` |
| 缺 `X-Requested-By` 或 `Origin` 不符 | `403 csrf_rejected` |
| 不是租户管理员（开通、签发） | `403 permission_denied` |
| 用户名或口令不合规则；需要用户名却没给；想改用户名；没有配置 `public_url`；用 API key 改口令 | `400 invalid_request` |
| 用户名已被占用；给停用的员工签发 | `409 conflict` |
| 口令计算排队超时 | `503 runtime_unavailable` |

## 租户

```
POST /v1/admin/tenants
{"tenant_id": "acme", "name": "Acme",
 "quota": {"max_active_sessions": 200, "max_daily_tokens": 5000000, "max_concurrent_turns": 20}}

→ 201
{"tenant_id": "acme", "name": "Acme", "status": "active",
 "quota": {"max_active_sessions": 200, "max_daily_tokens": 5000000, "max_concurrent_turns": 20},
 "created_at": 1790753313.904835}
```

| 字段 | 说明 |
| --- | --- |
| `tenant_id` | 3–40 个字符，小写字母开头，只含小写字母、数字、连字符，不以连字符结尾。创建后不可改 |
| `name` | 显示名，1–200 个字符 |
| `quota` | 可省略。三项各自可省略或为 `null`，表示不限 |

| 配额 | 含义 | 超出时 |
| --- | --- | --- |
| `max_active_sessions` | 同时处于活动状态的会话数 | 新建会话返回 429 |
| `max_daily_tokens` | 每个自然日（UTC）的 token 用量 | 发消息返回 429；拦的是下一轮，当天实际用量可能超出一轮对话的量 |
| `max_concurrent_turns` | 同一时刻进行中的对话数 | 发消息、送回审批返回 429；只在本实例内计数 |

`GET /v1/admin/tenants` 返回 `{"tenants": [ … ]}`，每项同上。

```
PUT /v1/admin/tenants/{id}/status
{"status": "suspended"}        # 或 "active"
→ 租户对象
```

停用后该租户的凭据立即失效（`401`）。

### 修改配额

```
PUT /v1/admin/tenants/{id}/quota
{"max_active_sessions": 200, "max_daily_tokens": 10000000}

→ {"tenant_id": "acme", "name": "Acme", "status": "active",
   "quota": {"max_active_sessions": 200, "max_daily_tokens": 10000000, "max_concurrent_turns": null},
   "created_at": 1790898324.358114}
```

请求体与新建租户时的 `quota` 对象相同。这是**整体替换**：没给的项（或给了 `null`）恢复为不限，不保留原值——只想改一项，也要把另外两项按原值带上。`{}` 就是全部不限。

| 情况 | 响应 |
| --- | --- |
| 改成功 | `200`，租户对象。配额每次检查都现读，下一次建会话、发消息就按新值；已经超出新上限的（比如活动会话已经比新的 `max_active_sessions` 多）不受影响，只拦之后的 |
| 取值不是正整数，或有多余的字段 | `400 invalid_request`，`problems` 指出哪一项 |
| 不是平台管理员 | `403 permission_denied` |
| 租户不存在 | `404 not_found` |

审计里记一条 `tenant_quota_changed`，`data` 里是改之前（`before`）与改之后（`after`）的三项。

目前没有删除租户的接口。

## API key

```
POST /v1/admin/tenants/{id}/keys        # 平台管理员，给指定租户签发
POST /v1/keys                           # 租户管理员，给本租户签发
{"name": "backend", "role": "tenant_member"}        # role 省略时是 tenant_member

→ 201
{"key": "xp_be139be29730_…", "key_id": "be139be29730", "tenant_id": "acme",
 "name": "backend", "role": "tenant_member", "act_as_users": false,
 "created_at": 1790753313.91, "revoked_at": null}
```

`key` 只在这次响应里出现。`role` 只能是 `tenant_admin` 或 `tenant_member`。

`act_as_users` 省略时为 `false`；为 `true` 时这把 key 能[代员工调用](#系统代员工调用)。签发本身只有平台管理员与租户管理员能做，所以这项能力也只有他们能授予：成员（包括被代调用的成员）签发是 `403 permission_denied`。审计 `api_key_issued` 里记下 `act_as_users`。

`GET /v1/keys` 返回 `{"keys": [ … ]}`（不含 `key`）。`DELETE /v1/keys/{key_id}` 吊销，返回 `{"revoked": true}`；已吊销或不存在是 `404`。

## 密钥

```
PUT /v1/secrets/{name}
{"value": "…"}
→ {"name": "tickets-token"}
```

密钥名：小写字母开头，只含小写字母、数字、连字符，最长 63，与业务包清单里引用的写法一致。取值最大 64 KiB。同名再写就是覆盖。

`GET /v1/secrets` 返回 `{"names": ["tickets-token"]}`，**没有读取取值的接口**。`DELETE /v1/secrets/{name}` 返回 `{"deleted": true}`。

## 业务包

```
POST /v1/packages?activate=true
Content-Type: application/zip
<归档的字节>

→ 201
{"name": "support-desk", "version": "1.0.0", "digest": "sha256:71887b9e…", "active": true,
 "published_at": 1790753314.06, "published_by": "key:be139be29730"}
```

| 情况 | 响应 |
| --- | --- |
| 归档或内容不符合规范，或内核加载不了其中的 skill | `400 package_invalid`，`problems` 列出每个问题 |
| 同名同版本已发布过 | `409 conflict` |
| 归档超过 64 MiB | `400 invalid_request` |

`activate` 省略时只发布、不生效。

`GET /v1/packages` 返回 `{"packages": [ … ]}`：本租户全部已发布的版本，同名的按版本号从低到高；`?name=` 只看一个包。每项带 `display_name`（这个版本清单里的 `metadata.displayName`，没声明时等于包名）。

```
POST /v1/packages/{name}/activate
{"version": "1.0.0"}
→ {"name": "support-desk", "active": "1.0.0"}
```

```
POST /v1/packages/{name}/evals
{"version": "1.0.0", "names": ["greet"]}        # 都可省略：生效版本、全部用例

→ {"package": "support-desk", "version": "1.0.0", "passed": true, "total": 1, "failed": 0,
   "total_tokens": 456,
   "cases": [{"name": "greet", "passed": true, "reasons": [], "reply": "您好！…",
              "outcome": "completed", "total_tokens": 456, "duration_ms": 86,
              "session_id": "ses_…"}]}
```

`outcome` 是 `completed`、`failed`、`suspended` 或 `error`（用例没能跑起来）。用例同时最多跑 4 个；请求要等全部跑完才返回，客户端的超时要留够。

## 会话

```
POST /v1/sessions
{"package": "support-desk", "version": "1.0.0", "entry": "triage", "metadata": {"customer": "C-42"}}

→ 201
{"session_id": "ses_1197ee27deb1aa819440d23c", "package": "support-desk", "display_name": "工单助手", "version": "1.0.0",
 "entry": "triage", "status": "active", "owner": null,
 "created_at": 1790753324.73, "updated_at": 1790753324.73,
 "created_by": "key:be139be29730", "metadata": {"customer": "C-42"}, "user_id": null}
```

| 字段 | 说明 |
| --- | --- |
| `package` | 必填。响应另带 `display_name`：会话所钉版本清单里的匠人显示名，没声明时等于包名 |
| `version` | 省略用生效版本。会话创建时钉住版本 |
| `entry` | 省略用清单 `entries` 的第一个；不在 `entries` 里是 `400` |
| `metadata` | 业务方自己的关联标识：最多 16 项，键值都是字符串、各 1–256 个字符。原样返回并进审计 |

响应里的 `status` 是 `active` 或 `closed`；`owner` 是当前持有会话的实例，无人持有为 `null`；`user_id` 是会话的主人：建会话的调用者代表的员工（浏览器登录或[代员工调用](#系统代员工调用)），API key 直接建的为 `null`。

`GET /v1/sessions` 返回 `{"sessions": [ … ]}`，只列调用者[看得见的](#可见范围)，最近活动的在前。`status=active|closed` 过滤状态，`limit` 默认 50、最大 200。`mine=true` 只看自己的：代表员工的调用者（浏览器登录、代员工调用）按员工过滤，同一名员工经浏览器、经代调用建的会话都算；不代表员工的 API key 按创建者（`created_by`）过滤。普通成员总是只列自己的，`mine` 对他不起作用（`mine=false` 也只列自己的，不报错）。

`DELETE /v1/sessions/{id}` 关闭会话，返回会话对象。进行中的对话会被取消。重复关闭不报错。只想停掉进行中的那一轮、会话接着用，见[停止生成](#停止生成)。

### 可见范围

| 调用者 | 能看见的会话 |
| --- | --- |
| 普通成员：浏览器登录或被代调用，且生效角色是 `tenant_member` | 只有自己的（会话的 `user_id` 是他） |
| 管理员：浏览器登录或被代调用，且生效角色是 `tenant_admin` | 本租户全部 |
| 不带 `X-Xuanpu-Act-As` 的 API key（不论角色） | 本租户全部 |

上表仅表示管理元数据、停止与关闭权限。正文、自由文本 metadata、历史、事件回放、
待办和继续执行另按内容权限检查：员工会话只有 `principal.user_id == session.user_id` 可访问；
无员工主人的服务会话只有原创建 API key 可访问。管理员默认没有他人的内容权限。
无权访问与不存在统一为 `404 not_found`。列表和单条元数据里的他人 `metadata` 返回 `{}`。
代员工调用继续要求 key 已显式授权 `act_as_users`，保留 key 与员工双重 actor 审计。
普通成员不能因 `mine=false` 或管理员列表接口取得他人内容。

### 主人停用之后

会话的主人已停用时，**任何调用者**（包括管理员与系统 key）往这个会话发消息、送审批结果都是 `403 session_owner_disabled`，什么也不提交。这是兜底：员工停用时平台会关掉他名下的全部会话（[员工](#员工)停用的第 3 步，`session_closed` 的 `actor` 是 `system:user-disabled`；关掉之后再发是 `409 conflict`），这一条管的是还没关掉的时候——飞书离职事件触发的关会话在后台跑，后台任务也可能被停机取消。

会话正由别的实例持有时照样关得掉：关闭以控制面里的记录为准、立即生效，之后任何实例都不再接受它的消息与审批结果；持有它的那个实例不会收到通知，正在跑的那一轮跑完为止，引擎按空闲回收或停机时释放（与在别的实例上调 `DELETE /v1/sessions/{id}` 相同）。

```
POST /v1/sessions/ses_c79729649fb194db4eee9ff4/messages
{"text": "继续"}

→ 403
{"error": {"code": "session_owner_disabled",
           "message": "会话 'ses_c79729649fb194db4eee9ff4' 的主人已停用：不能再发消息或送审批结果（停止生成、关闭会话不受影响）"}}
```

- 停止生成、关闭会话照常可用（它们只会让会话更快停下）；取会话、回放、待办这些只读的接口也照常。
- 平台每个请求都查一次主人的状态，不缓存：停用立即生效，重新启用也立即恢复。
- API key 直接建的会话没有主人，不受这一条约束。

### 发消息

```
POST /v1/sessions/{id}/messages
{"text": "查一下工单 T-1001"}
→ 事件流
```

`text` 不能为空，最长 200 000 个字符。会话已关闭是 `409 conflict`；会话的主人已停用是 `403 session_owner_disabled`（见[主人停用之后](#主人停用之后)）。

### 事件流

发消息与送回审批结果的响应都是 Server-Sent Events：

```
event: turn
data: {"session_id": "ses_…", "submission_id": "sub_…"}

event: turn_started
id: 0
data: {"submission_id": "sub_…", "seq": 0, "at": 1790753324.76, "kind": "turn_started", "data": {…}}

event: assistant_text
id: 14
data: {"…": "…", "kind": "assistant_text", "data": {"delta": "您好"}}

event: turn_completed
id: 16
data: {"…": "…", "kind": "turn_completed", "data": {"usage": {…}, "is_root": true}}

event: end
data: {"submission_id": "sub_…", "overflowed": false}
```

- 第一帧 `turn` 给出本轮的 `submission_id`（响应头 `X-Submission-Id` 里也有）。
- 之后每条内核事件一帧，事件名就是事件类型，`id` 是事件序号。对外 `data.operation_terminal` 是服务端计算的操作级布尔，实时流与审计回放一致；内核事件对象保持不变。未知事件不会自动作为终态。
- 一轮对话以 `turn_completed`、`turn_failed`（两者要 `data.is_root` 为真）或本操作目标的 `turn_suspended` 结束，最后补一帧 `end`。新消息只以根线程挂起结束；恢复操作还允许当前目标叶线程及其已持久化原链祖先再次挂起时结束，新派生后代的挂起不会提前关闭流。送回审批的那次请求没有续跑时，以 `suspension_resolve_rejected`（被拒，`data.reason` 说明原因）或 `suspension_partially_resolved`（只核销了一部分待办）结束，见[审批](#审批)。
- 没有事件时每 15 秒发一行 `: keepalive` 注释。
- 含完整提示词的事件不外发。
- `end` 里的 `overflowed` 为真，表示调用方读得太慢、这条流被平台放弃（缓冲 8192 条）；对话本身不受影响。

调用方在本轮结束前断开，对话会继续跑完；要让它停下，用[停止生成](#停止生成)。

### 审批

需要审批时本轮以符合上述操作目标的 `turn_suspended` 结束；子Skill与纯内部 `child_skill` 父挂起也会出现在流中。人工界面通过 `GET /v1/sessions/{id}/pending` 读取当前待办，不能直接把每条事件的 `data.pending` 渲染为确认卡。人工待办项形状：

```json
{"request_id": "req_4c060f5db252bc57", "reason": "permission",
 "payload_schema": {"type": "object", "properties": {"granted": {"type": "boolean"}, "reason": {"type": "string"}}, "required": ["granted"]},
 "related_call_id": "call_3",
 "detail": {"scope": "tool_use", "target": "api__tickets__updateTicket",
            "reason": "调用连接器 tickets 的 updateTicket（write）",
            "call_chain": [], "call_id": "call_3", "thread_id": "thr_96548b0d001a65d6",
            "args": {"id": "T-1001", "body": {"priority": "high"}},
            "arguments_digest": "sha256:ab129ec1c7282db457ccb63ffaa5de0ae0929b62aba56e9f0a3fe52d84f7929f"},
 "ttl_seconds": null, "on_expire": "abort"}
```

连接器工具的审批，`detail` 里是要调的工具（`target`）、调用参数（`args`）与参数摘要（`arguments_digest`，与这次调用的过闸记录里的是同一个值）。

`GET /v1/sessions/{id}/pending` 返回当前人工待办：`{"pending": [ … ]}`，没有待办时是空列表。纯内部 `child_skill` 父挂起不覆盖叶子人工待办；混合了人工待办的记录仍保留。终态投递前，该操作的父链已持久化且待办审计已写完，收到 `end` 后立即读取即可取得同一可信批次。

把结果送回：

```
POST /v1/sessions/{id}/resume
{"resolutions": {"req_4c060f5db252bc57": {"granted": true}}}
→ 事件流
```

恢复目标线程由服务端在会话锁内从当前同会话审计批次推导，客户端不发送线程或挂起记录编号。已知无效线程不会回退根线程；旧审计缺少线程字段时仅兼容根恢复。未知待办仍由当前可信目标的内核显式整次拒绝，不能借请求ID跳到其他线程。

拒绝是 `{"granted": false, "reason": "…"}`。批准后被挂起的那次调用才真正执行；拒绝则不执行，模型收到被拒的结果后继续。`resolutions` 不能为空。会话的主人已停用时是 `403 session_owner_disabled`，什么也不提交（见[主人停用之后](#主人停用之后)）。

审批决定先按 `(tenant_id, session_id, request_id)` 持久认领整组，严格 JSON 指纹覆盖全部值。
相同决定已提交则返回原 `X-Submission-Id` 的审计 SSE，附 `X-Xuanpu-Replayed: true`；
回放为当前已落审计的快照，不含流式增量，也不表示原提交已结束，后续可调用 events 补读。
整组仍认领中、改变决定、部分重叠或结果未知均 `409 conflict`，不重新提交；错误附 `operation_id/state/submission_id`（尚未提交为空），用于关联原操作和核实。
最多 256 项，request_id 最长 256 字符，决定 JSON 不超过 1 MiB，非 JSON/NaN 拒绝。

内核确认拒绝、证明未核销后可以修正答案。提交边界不能确定或外部已写入而回执失败时，
保留认领并要求核实，不能通过超时自动重新执行。回执 `applied` 仅证明审批决定已核销，
不证明外部写入成功；工具结果和过闸记录另行判断。普通人工答复的已核销 request_id 也由
内核在 root/child/spawn 续跑前整次拒绝，纯内部过期哨兵保留只处理未核销集合的规则。

不是每次送回都会续跑：

| 情况 | 事件流的最后一条 |
| --- | --- |
| 送回之后全部待办都处理了 | 续跑的那一轮照常结束（`turn_completed` 等） |
| 只送回了一部分待办 | `suspension_partially_resolved`：送回的已处理（批准的调用已执行），其余还在 `pending` 里等着；全部送回之后才续跑 |
| 被内核拒绝（没有活跃的挂起、答复不合格、同一挂起正在处理等） | `suspension_resolve_rejected`，`data.reason` 说明原因；什么也没执行 |

后两种没有采样，不记一轮用量，回放里也没有 `turn_text`。根系统挂起被中止时，
`suspension_resolved.data.aborted=true` 就是本次操作结论，流随之结束，不记为成功或额外一轮用量。
写连接器超时或未知错误会挂起核实，不把可自动重试的错误交给模型。批准执行过程中失败且
不能确定结果的原决定保留未知回执，不能用同一批准重新执行。

### 停止生成

```
POST /v1/sessions/{id}/cancel
{"submission_id": "sub_…"}        # 可省略（整个请求体也可省略）：停掉会话里全部在途的对话
→ {"cancelled": ["sub_…"], "request_id": "cancel_…", "status": "requested",
   "requested": ["sub_…"], "preparing_cancelled": false, "unconfirmed": []}
```

`cancelled` 保留旧客户端兼容，含义仍是“已提交取消请求”，不证明已经停止。
`request_id` 标识这次停止请求；`status=requested` 表示已受理，轮询内核受理到期但未确认时
为 `unconfirmed`，目标列入 `unconfirmed`，调用方不能展示“已停止”。没有工作仍返回 `{"cancelled": []}`。
不带 submission_id 的取消也覆盖冷启动准备窗口，`preparing_cancelled=true` 会阻止随后提交；
提交前复核主人状态、会话状态和停止意图。已挂起的审批保留，通过内核公开选项避免运行转挂起竞态。
真正取消须从原事件流或回放确认：

| 被停时 | 事件流的最后一条 |
| --- | --- |
| 正在跑 | `turn_completed`，`data.end_reason` 为 `cancelled`、`data.success` 为 `false`、`data.cancel_reason` 为 `requested` |
| 还在排队（前一轮没结束） | `turn_failed`，`data.kind` 为 `cancelled` |

会话保持活动，可以接着发消息。被停的那一轮照样记一轮用量，排队中被停、没开始跑的那一轮也计一轮（token 为 0）；卡在半路的那次采样没有收尾，网关报不出它的 token，平台按上下文估算计入输入（审计里记一条 `usage_estimated`，见[审计与用量](../guides/audit-and-usage.md)）。

看得见这个会话的调用者（见[可见范围](#可见范围)）都能停里面的对话，这是管理权限；`resume` 另要求本人内容权限；审计里的 `turn_cancel_requested` 的 `actor` 记下是谁停的，`user_id` 与会话里别的记录一样是会话的主人。只想停自己发起的那一轮，就带上它的 `submission_id`。会话的主人已停用也能停。

| 情况 | 响应 |
| --- | --- |
| 没有在途的对话（包括会话已关闭） | `200`，`cancelled` 为空列表 |
| 冷启动准备中 | `200`，不带 submission_id 时设置 `preparing_cancelled=true` |
| 内核约 1 秒内仍没接手 | `200`，`status=unconfirmed`，不宣称已停止 |
| 给了 `submission_id`，但它不在途（已经结束或不存在） | `400 invalid_request` |
| `submission_id` 为空串或超过 64 个字符 | `400 invalid_request` |
| 会话正由另一个实例持有 | `409 session_busy`，带 `owner` |
| 会话不存在、属于别的租户，或调用者看不见它 | `404 not_found` |

挂起等审批的那一轮已经不在途，不归这个接口管：要放弃就把审批拒绝送回（见[审批](#审批)）。送回批准之后停掉续跑的那一轮，被批准的那次调用照样执行（它在续跑之前执行），停下的只是之后的采样。

### 回放

```
GET /v1/sessions/{id}/events?submission_id=sub_…&after_seq=13

→ {"submission_id": "sub_…",
   "events": [{"kind": "turn_completed", "seq": 16, "at": 1790753324.87, "data": {…}},
              {"kind": "turn_text", "seq": null, "at": 1790753324.87, "data": {"text": "工单 T-1001…"}}]}
```

返回这一轮已记入审计的事件：不含流式增量；一轮结束时另有一条 `turn_text` 带着回复全文。`after_seq` 省略时返回全部，给了就只返回序号更大的（`turn_text` 的 `seq` 为 `null`，SDK保留 `None`，不用于更新 `after_seq` 游标且总会返回）。

## 审计

```
GET /v1/audit?session_id=&kind=&source=&since=&until=&user_id=&actor=&after_id=&limit=

→ {"records": [{"audit_id": 51, "source": "gate", "kind": "connector_call", "at": 1790753335.73,
                "actor": "engine", "session_id": "ses_…", "stream": null, "seq": null,
                "user_id": "usr_5f0c1b2e7d9a4c3b8e6f1a20"}],
   "next_after_id": null}
```

| 参数 | 说明 |
| --- | --- |
| `session_id`、`kind` | 精确匹配 |
| `source` | `engine`、`gate`、`control` |
| `since`、`until` | Unix 秒；`since` 含，`until` 不含 |
| `user_id` | 只看归到这名员工名下的：他名下会话里的一切记录（不论是谁触发的），以及他做的与会话无关的控制面操作 |
| `actor` | 只看某个触发者的，精确匹配（如 `key:7a1c03d2e9f4`、`user:usr_…`；代员工调用是 `key:<key_id>/user:<员工标识>`，与那把 key 自己的 `key:<key_id>` 是两个值）。用来查「某个管理员或某把 key 在别人的会话里做了什么」，可以与 `user_id` 组合。这是低频的排查查询，审计表上没有为它建索引，记录多时会慢 |
| `after_id` | 只返回编号更大的记录，默认 0 |
| `limit` | 默认 100，最大 1000 |

管理审计只返回固定元数据白名单，省略 `data`，未知事件也不例外；分页仍按原始 audit_id 推进。
原始审计底账保留。本人正文通过受限 history/events 获取，R0 不提供管理员调查取证通道。
Python SDK 的 `AuditRecord.data` 在省略时为 `None`，旧调用方应停止依赖该接口取得正文。

记录按 `audit_id` 升序。`next_after_id` 不为 `null` 表示可能还有下一页。记录的 `user_id` 是它归到哪名员工名下，`actor` 是谁触发的：会话里的一切记录（内核事件、过闸记录、会话上的控制面操作）是会话的主人，不论是谁触发的；与会话无关的控制面操作是调用者代表的员工；与员工无关的为 `null`。员工查看自己的记录以后再开放，现在仍只有租户管理员能查。各字段与各种事件的含义见[审计与用量](../guides/audit-and-usage.md)。

## 用量

```
GET /v1/usage?since=2026-09-01&until=2026-09-30

→ {"usage": [{"day": "2026-09-30", "input_tokens": 2940, "output_tokens": 252,
              "total_tokens": 3192, "turns": 5}]}
```

两个参数都必填，两端都含。没有用量的日子不出现。

按员工：

```
GET /v1/usage/users?since=2026-10-01&until=2026-10-31

→ {"usage": [{"day": "2026-10-02", "user_id": "usr_364b889313336be0226bae9e", "input_tokens": 100,
              "output_tokens": 20, "total_tokens": 120, "turns": 1}]}
```

每天每名员工一条，按日期、员工排序；`since`、`until` 同上，`user_id` 可选，只看这名员工的。只含有主人的会话（API key 直接建的会话只算进上面的租户总量），所以各员工之和不大于租户总量。

## 指标

```
GET /metrics
Authorization: Bearer <抓取令牌>

→ 200，Content-Type: text/plain; version=0.0.4; charset=utf-8
# HELP xuanpu_turns_total 结束的对话轮数，按结局分
# TYPE xuanpu_turns_total counter
xuanpu_turns_total{outcome="completed"} 2.0
xuanpu_turns_total{outcome="cancelled"} 0.0
…
xuanpu_connector_calls_total{decision="allowed",transport="http"} 1.0
…
```

- 只有配置了 `metrics.token_hash` 才开；没配时是 404。
- 凭据是单独的抓取令牌（不是 API key，也不是根凭据）；不带或不对都是 401，错误体与其他接口一样。
- 每个实例只报自己的数；指标不带租户标签，按租户看用量用上面的 `/v1/usage`。
- 指标的含义见[运维手册的监控一节](../guides/operations.md#监控与排查)。


### 飞书通讯录对账

`POST /v1/identity/feishu/reconcile`：本租户管理员立即执行一次对账，无请求体；沿用身份认证与 cookie 写请求的防跨站检查。返回 `200` 和 `{"checked": 51, "disabled": 2, "unverified": 1}`。手工触发忽略每日周期，但仍需认领租约；正在执行时返回 `409 conflict`。普通成员返回 `403 permission_denied`，租户没有绑定飞书企业或未启用返回 `400 invalid_request`，飞书失败、排队超时、单步超时或失去租约返回 `503 runtime_unavailable`。其他存储错误沿用 `500`。

只查询 active 飞书身份，每批最多 50 人。明确离职、暂停或退出走统一停用流水线（可停用最后一名管理员）；查不到只标记 `unverified_since`，不会停用，再次查到清除标记。返回了员工但未给状态时不推断离职。失败保留已完成的停用，记录含部分计数的 `identity_reconciled` 审计，不记本次成功完成时间，下个维护周期重试。

完成时间先落库，之后才写成功审计。完成后的审计写入失败可能使接口报错，但不撤销完成时间或补记失败终态；成功指标仍已计数。这与扫描失败不推进完成时间的情况不同，排查时结合完成状态、审计写入失败指标和日志。[审计边界](../guides/audit-and-usage.md#通讯录对账审计)

### 飞书登录与事件独立配置

`PUT /v1/identity/feishu` 的 `encrypt_key_ref`、`verification_token_ref` 可省略或为 null/空串；空串规范化为 null，提供的引用仍须已存在于保管库。App ID 与 App Secret 引用必需。GET/PUT 响应新增 `events_enabled`，仅两项事件引用齐全时为 true。未启用事件时 POST 回调被拒绝，登录流程不受影响；配置 token 单独存在不会启用事件。

### GET /v1/sessions/{session_id}/history

已认证调用者按原会话可见性读取历史，普通员工只能读本人会话，跨租户或他人会话返回 404。只允许 `after_id`（默认 0，非负）与 `limit`（默认100，1–200），不接受额外过滤条件。返回 `records`（audit_id、at、kind、data）与 `next_after_id`；正文仅用户消息和助手回复，工具记录只含名称、错误标记、耗时，不含工具原始结果或请求。分页按底层审计推进，records 可以为空但仍有下一页；直到 next_after_id 为 null 才结束。租户审计接口权限不变。

## 员工直接对话与自动业务分流

`POST /v1/assistant/route` 使用与会话相同的员工登录或 API 凭据认证。`v1.enabled` 打开时，主人的影子租户调它（以及 `POST /v1/assistant/messages`）一律 `404 not_found`，主人走 `/v2`；旧租户不受影响。输入 `text`（1–8000字符）、可选 `session_id` 和 `context`（最近6条 `{role: user|assistant, text}`，每条1–2000字符）。服务端先检查会话归属，读取本租户生效业务及入口描述，再通过已配置模型识别。客户端澄清文本仅为不可信语义参考，不决定权限；已有会话历史从服务端读取。

返回 `{session: 会话对象或null, message: 说明或null}`。命中相同业务、版本、入口的活动会话则复用，否则新建本人会话；前端再用原 `/messages` 发送需求。无匹配或信息不足时返回中文说明或问题；不强行选择第一项，不声称已执行业务。切换流程保留原会话和待审批。

识别请求使用租户并发额度和 token 配额，计入租户及员工用量（turns=0），记录 `assistant_route_sampled`；完成时记录模型用量，中断时估算并标记。请求有30秒总超时，计量收尾最多3秒；调用错误返回可重试提示，不返回供应商原始错误。目录最多100个入口，历史扫描最多10000条审计并保留最近6条文本，超过限制明确说明。

## 玄圃原生提醒与通知

这些接口要求当前启用的租户及员工；无个人身份的API key返回403，可用已有严格授权的act_as。成员只能操作本人记录，跨人或跨租户对象404。cookie写请求沿用CSRF规则。

- `POST /v1/reminders`：`{title,due_at,timezone,repeat,channels,request_id}`。due_at是有限UTC秒，首次须未来且五年内；timezone为有效IANA；repeat为once/daily/weekly；channels包含inbox且可选feishu。title最多500字；request_id最多128字，每用户幂等，同ID不同原始内容409。返回提醒对象；每人最多100条活动提醒。
- `GET /v1/reminders?status=active`：本人最近100条；status可省略或为active/completed/cancelled，先按状态筛选再取100条。控制台默认展示待办，支持切换历史。返回`{items:[...]}`。记录含reminder_id/status/version/created_at/updated_at。
- `PUT /v1/reminders/{reminder_id}`：Reminder输入字段加version；仅活动记录可编辑，版本过期409。
- `DELETE /v1/reminders/{reminder_id}?version=N`：取消；重复取消幂等，已完成不会伪装为取消。
- `GET /v1/reminders/channels`：`{channels:["inbox", ...]}`，查询本人已配置目标的外部渠道；不表示供应商权限保证成功。
- `GET /v1/notifications`：after_id默认0，limit 1–100，latest=true取最近窗口；返回`{items:[...]}`，每项有notification_id、title、due_at、created_at、read_at和deliveries。后者含channel/status/attempts/last_error_code，不含租约令牌。
- `POST /v1/notifications/{notification_id}/read`：幂等标读，返回当前通知。
- `GET /v1/notifications/events`：SSE，接受after_id与Last-Event-ID（取较大值），每条`event: notification`、`id: 通知ID`、`data: 通知对象`。有心跳，周期重新鉴权。连接中断后按游标补读；游标不携带权限，查询仍按tenant/user过滤。

`POST /v1/assistant/route`新增timezone（默认Asia/Shanghai），模型使用服务端当前时间。响应增加reminder_draft与open_reminders；内置提醒不需要发布业务包。草稿包含明确时间/时区/重复/默认inbox，不创建任务；确认后调用POST /v1/reminders才算创建成功。平台不支持的重复规则必须说明或澄清，不能静默更改。


## 个人工作站 `/v1/workspace`

所有接口使用现有 Caller/CSRF 验证，要求启用租户中的启用员工身份；机器 key 需显式合法代理员工，管理员不能指定另一员工读取。记录返回 `id,kind,data,version,created_at,updated_at,trashed_at`。已编号的文件和旧目录附带只读 `file_order`。

| 方法与路径 | 请求及行为 |
| --- | --- |
| GET /items | kind、trashed、search 可选，返回 items；只返回本人 |
| POST /items | kind、data、request_id；支持 folder/file/matter/todo/event/skill；file仅创建HTTPS引用 |
| GET /items/{id} | 本人记录 |
| PATCH /items/{id} | 按 `version` 合并本次提供的 `data` 字段，过期版本返回 409。文件可用 `{"version":3,"data":{"document_date":"2026-12-01"}}` 调整归属日期。`created_at` 和 `updated_at` 由服务端记录。 |
| POST /items/{id}/move | 提交当前 `version`、目标 `parent_id`（根层级为 `null`）和可选 `before_id`。将文件置于目标同级文件之前，省略 `before_id` 或置空时追加到末尾。返回 `{item,siblings}`，`siblings` 是最新顺序的活动目标同级记录（含已移入项）。 |
| PUT /items/{id} | 已弃用的兼容入口，行为与 PATCH 相同；新客户端用 PATCH |
| DELETE /items/{id}?version= | 将文件或旧目录与其活动子项一同移入回收站，保留正本 |
| POST /items/{id}/restore?version= | 恢复同一批回收，冲突整体回滚 |
| POST /files?name=&parent_id=&request_id= | 原始字节上传，Content-Type为类型，20 MiB 上限。可用 `parent_id` 指定本人已有的活动文件或旧目录。文本可附 `X-Workspace-References`。以附件入口上传时可附 `source=attachment`。 |
| PUT /files/{id}/content?version=&request_id= | 增加内容版本。可选查询参数 `name` 在同一事务内改名，沿用目录内名称唯一规则，文件 ID 保持不变。文本可附 `X-Workspace-References`。相同请求重试返回原结果。 |
| PUT /files/{id}/people | 携带当前 `version` 和 `person_ids` 显式固定文件人物关联；人物必须属于当前主人 |
| GET /files/{id}/content?revision= | 当前或指定历史版本，安全下载响应 |
| GET /files/{id}/versions | 返回 items，含 revision、size、mime_type、created_at 和该版本可选的 references |
| POST /files/{id}/versions/{revision}/restore?version=&request_id= | 复用不可变历史正本、类型和引用生成新版本，返回活动文件。保留当前名称及其他元数据，版本冲突返回 409。 |
| GET /file-locations/{id} | 按固定标识读取本人活动文件。不存在、已回收或不可访问返回 404。 |
| POST /file-locations/{id}/opened | 记为最近打开，成功返回 204。 |
| GET /file-search?limit= | 返回本人仍可打开的最近文件。 |
| POST /file-search | 接收 `{q,limit?}` 查活动文件标题或当前 UTF-8 文本正文。按打开位置返回 `items`，每项有 `id`、`name`、`path`、`revision`、`butler`，正文命中另含 `anchor`，提供 `start`、`end`、`quote`、`before`、`after`。 |
| GET /backlinks/{kind}/{target_id} | 目标及来源均在本人活动范围内。返回最新正文里的显式引用和片段，`anchor` 格式同文件查找。 |
| POST /input-context | 接收最多 6000 字的 `text`，写作页可附 `file_id`、`revision`。返回本地人物、公司、事项、日期和待核实提示。位置以 UTF-16 表示。查询不保存输入片段。 |
| POST /input-context/ignore | 接收 `file_id`、`revision` 和候选 `key`，按本人当前版本记住忽略。成功返回 204。 |
| POST /files/{id}/todos | 标题 `title`、`request_id` 必填，可选 `description`、`person_ids`、`matter_id`、`start_at`、`due_at`、`source_revision`、`source_anchor`。返回已创建的原生待办。来源文件和版本写入 `source_file_id`、`source_file_revision`。 |
| GET /files/{id}/todos | 返回从该文件创建的活动待办 `items`，包括已完成记录。 |
| POST /files/{id}/answers | `request_id`、`question`、`source_revision` 和 `source_anchor`（`{start,end}`）必填。验证指定的本文件版本和选区后保存问题并启动后台回答。直接返回当前问答记录。 |
| GET /files/{id}/answers | 返回本人文件的问答 `items`，每条含 `id`、`file_id`、`question`、`source_revision`、`source_anchor`、`state`、`answer`、`error` 和 `created_at`。 |
| GET /files/{id}/todo-lists | 返回已插入的项目清单 `items`。每条含 `matter_id`、`title`、`available` 和当前原生待办 `todos`。事项已回收时显示不可用。 |
| PUT /files/{id}/todo-lists/{matter_id}?version= | 插入本人事项的待办清单并返回文件。保存按文件版本校验，可安全重试。 |
| DELETE /files/{id}/todo-lists/{matter_id}?version= | 移除该文件里的清单引用并返回文件。 |
| GET /settings | 本人助手偏好，初始版本1；含舞台皮肤的 `stage_skin`（皮肤插件 ID，空为小院）、`stage_mode`（`normal` / `dev` 天眼）、`stage_prefs`（每个皮肤一份设置，≤ 4 KB，最多 32 份） |
| PUT /settings | 保存本人偏好，须携带version；只合并本次带上的字段，没带的保持原值 |
| GET /summary | counts、used_bytes、quota_bytes、max_file_bytes |
| GET /messages?after_id=&before_id=&limit=&latest=&matter_id= | 主对话历史；默认100、上限100，latest选择最近窗口，before_id为排他上界，用于向前分页；客户端不能伪造助手消息 |
| POST /messages/clear | 将对话清空游标推进至最近一条消息，返回 `cleared_after_id`。本人文件、人物与事项正本仍可读写。 |
| GET /materials?day=&before=&limit= | 本人原始资料，按账号时区返回 `{day,timezone,items,next_before}`。日期为 `YYYY-MM-DD`，缺省为账号当天。可传上页 `next_before`，默认 60 项、最多 100。 |
| GET /materials/messages/{message_id} | 返回本人未清空、没有共享来源的对话原文和当前可用附件。 |

文件问答写入使用 `POST /v1/workspace/files/{file_id}/answers`，只在对应文件里交付回答并保留来源选区。

各类 `data` 按 `kind` 严格验证。`folder` 含 `name`、`parent_id`。`file` 含 `name`、`parent_id`、`matter_id`、`person_ids`、`tags`、`source_url`，媒体类型、大小和当前版本由上传派生。`matter` 含 `title`、`description`、`status`（`active`、`completed`、`archived`）。`todo` 含 `title`、`description`、`status`（`open`、`done`）、`start_at`、`due_at`、`matter_id`、`person_ids`。`event` 含 `title`、`description`、`start_at`、`end_at`、`timezone`、`matter_id`。`skill` 含 `title`、`description`、`instructions`、`enabled`。时间使用 UTC 秒，时区为 IANA 标识，关联必须属于本人。文件和旧目录的 `parent_id` 支持本人活动文件或旧目录，置空表示根层级。父子层级保持无环，同级名称唯一。文件人物关联通过专用接口显式更新，版本内容替换会保留该字段。

移动时从 1 起对目标同级记录重新编号。已编号的记录按 `file_order` 升序排列，同序号或未编号的记录按小写名称的 UTF-16 顺序排列，未编号记录排在已编号记录之后。移动会记录 `workspace.file_moved`，更新被移动记录的 `version`，同级记录的重新编号不影响其版本。通过 `PATCH` 改变上级会清除被移动项的旧序号。失效版本、循环关系、同级重名或锚点所属层级已改变会返回 409，非本人标识返回 404。

`X-Workspace-References` 接收 ASCII JSON 数组，最多 40 项、共 6000 字节。每项包含 `kind`（`file`、`person`、`organization`、`matter` 或 `todo`）、`id`、`start` 和 `end`。范围按 UTF-16 计数，起点从 0 开始，包含 `@`，终点为不包括的下一个位置。新引用须指向本人的活动对象，已完成且未回收的待办也可引用。正文和 `data.references` 一起提交，也保存在对应历史版本中。上传替换时省略请求头或发送空数组会清除该新版本的引用。元数据修改保留原引用。已有引用绑定原对象，供界面在回收或合并后显示原文及当前可用性。

待办起止时间使用 `start_at` 和 `due_at`，以 UTC 秒保存。结束时间不得早于开始时间。人物、事项和来源均按当前主人验证。`source_revision` 指定时用来检查创建前的正文版本，冲突返回 409。相同的 `request_id` 与参数重试返回同一条待办。已保存的来源标识和版本不可改写。`POST /v1/assistant/messages` 带 `todo_enrichment_id` 可请求为本人的文件待办补充背景，上下文写入 `butler_context`，其余待办字段沿用原值。

待办的 `source_anchor` 请求接受 `{start,end}`，同时要求 `source_revision`。位置依据编辑器显示的 UTF-8 正文，换行统一为 LF，范围使用 UTF-16，包含起点、不包含终点，最多 2000 个代码单元。服务端从原文件版本提取 `quote`，一并返回它在原版本中是否唯一的 `origin_unique`。来源禁止由待办编辑改写。

文件问答沿用相同的选区坐标规则。可指定文件的已有版本，版次在收到回答前发生变化时，问答仍指向提问时的版本。`state` 为 `pending`、`done` 或 `failed`。同一个 `request_id` 与相同请求重试复用原问答，换文件、选区、版本或问题返回 409。问答作业和回执绑定本人文件，回答保存在回执里。

项目清单使用本人文件的派生字段 `todo_list_matter_ids` 保存事项关联。清单增删变更文件记录版本，正文版本沿用当前值。客户端使用原有 `PATCH /items/{todo_id}` 更新待办状态，文件清单读取相同的待办记录。

`POST /v1/workspace/butler-deliveries` 接收 `request_id`、`instructions`、最多 8 项 `sources` 和可选 `research_query`。来源可用 `{file_id, revision, source_anchor?}` 或 `{message_id}`。文件版本为 0 时只登记外部链接来源。文件选区由服务器从已保存版本提取。只有清楚指定公开搜索词时，支持搜索的模型连接会另开仅包含该词的查证轮。回执记录经过查证轮返回的外部出处，并标为 `trust=external` 和 `status=unverified`。

`GET /v1/workspace/butler-deliveries` 可按 `file_id` 与可选 `revision` 或 `message_id` 筛选，并用 `before_at` 与 `before_id` 翻页。指定作业标识可读取状态，子路径 `/cancel` 和 `/retry` 分别取消、重试未完成的作业。结果随文件和交付消息同事务保存，成功时返回原生文件及确定的来源。回收后的产物可从此处恢复。产物归属由管家维护，文件内容、版本、下载、回收和恢复使用原有接口。

`PUT /v1/workspace/files/{file_id}/butler-organization` 接收 `{enabled, version}`，设置本人文件的自动整理策略。开启后每个后续正文版本各建一次内部整理作业，关闭自主办理偏好时暂停自动登记。

资料列表的 `kind` 为 `file`、`attachment`、`external` 或 `message`。每项返回稳定 `id`、UTC 秒 `created_at`、按账号时区显示的 `local_time`、`title` 和保存状态。文件项含 `file_id` 和原始 `revision`，外部链接项的 `revision` 为 `null`。消息项含 `message_id`、原话摘要和可见 `attachments`；原文接口返回完整原话。上传或选用的原件版本在保存消息时固定，历史消息未记录版本时返回 `null`。移入回收站的文件、清空前的对话及受共享来源保护的消息不出现在此个人视图。

`POST /v1/assistant/route` 增加可选request_id、attachments（本人文件id最多8个）、matter_id。返回可能含workspace_draft、open_workspace、proposal_id；这些都是建议，不是已执行结果。request_id稳定重试复用已持久选择、业务会话或结果；跨实例认领有60秒租约。模型响应尚未持久化时硬崩溃，租约过期后可能重新采样，不承诺供应商调用严格一次。主对话输入与输出由服务器记录。

`GET /v1/assistant/proposals` 列最近100条尚待确认建议（更早记录仍保存）；`GET /{id}`返回pending/confirmed/cancelled及草稿或结果。`POST /{id}/confirm`请求为`{data:{...}}`，能力类型从本人已持久草稿确定，返回state/result/proposal_id；`POST /{id}/cancel`取消建议。原子决定与领域创建防止确认/取消竞争及重试重复；确认回执与领域创建同事务持久化，终态聊天消息仅用于展示；即使聊天写入失败，查询状态和重试仍返回实际确认结果。`POST /v1/sessions/{id}/messages` 增加attachments，服务端验证个人空间归属并转换为内核稳定附件，原有工具审批不变。

## 人物与关系 `/v1/people`

本人个人空间的人物、公司/组织、关系与原始记录，设计见[人物与关系](personal-people.md)。整组接口（含 `GET /v1/workspace/items/{id}/people`）由 `v1.memory.people_enabled` 控制，默认关，关着时不论登没登录一律 404。认证与 CSRF 复用 Caller，要求启用租户中的启用员工身份；数据按租户与员工隔离，机器 API key 没有个人空间权限，管理员也读不到别人的记录，他人的与不存在的一律 404。写入带 `request_id` 的同一标识重试回原结果；更新、删除、恢复要带当前 `version`（查询参数或请求体），过期版本 409。请求体严格校验，多余字段 422。

| 方法与路径 | 请求 | 返回与行为 |
| --- | --- | --- |
| GET /v1/people | q、tag、organization、birth_month、matter_id、trashed=false、limit=1–100（默认 50） | items：按姓名、别名、公司、标签、生日月份或事项筛选的人物档案 |
| POST /v1/people | profile、request_id | 201：新建人物；profile 按人物档案模型严格校验 |
| POST /v1/people/candidates | profile | 疑似重复的已有人物候选（重名、同联系方式） |
| POST /v1/people/bundle | bundle（人物、关系、原始笔记的组合）、request_id | 201：原子提交整组 |
| POST /v1/people/import/preview | 原始字节；查询 filename、format=auto/vcf/csv | 上传 .vcf / .csv 通讯录（≤ 5 MiB），返回带查重提示的预览清单，不写入数据 |
| POST /v1/people/import | items（1–1000 条已确认项）、request_id | 201：幂等提交导入批次（新建、合并更新或跳过） |
| GET /v1/people/google/status | 无 | 本人 Google 通讯录关联状态与同步元数据；未配置 [`google_contacts`](../guides/operations.md#google_contacts) 时不发外网请求 |
| POST /v1/people/google/connect/start | 可选 return_to（站内路径，默认 `/`） | `authorization_url`；发起 OAuth2 + PKCE 授权，种下 5 分钟有效、一次性的绑定 cookie |
| GET /v1/people/google/callback | state、code、error（Google 跳回带上） | 不需要凭据，靠绑定 cookie 与当前登录 cookie 核对；令牌加密保存，302 跳回站内页面并清掉绑定 cookie |
| POST /v1/people/google/preview | 可选 full_sync=false | 只读拉取已关联的通讯录，与本地查重匹配，返回待确认预览 |
| POST /v1/people/google/sync | 已确认的同步批次，或一键增量同步 | 201：提交批次，保存外部映射与同步游标 |
| POST /v1/people/google/unlink | 无 | 解除关联并清掉加密的令牌；已导入的本地联系人保留 |
| POST /v1/people/relations | data、request_id | 201：新建人↔人、人↔公司、人或公司↔事项的关系边 |
| PUT /v1/people/relations/{relation_id} | data、version | 带版本校验更新关系边 |
| DELETE /v1/people/relations/{relation_id} | 查询 version | 软删除关系边 |
| GET /v1/people/orgs | q、city、tag、trashed=false、limit=1–100 | items：本人的公司/组织 |
| POST /v1/people/orgs | profile、request_id | 201：幂等新建公司/组织档案 |
| GET /v1/people/orgs/{org_id} | 无 | 公司/组织档案、跨实体关系与原始记录 |
| PUT /v1/people/orgs/{org_id} | profile、version | 更新公司/组织档案 |
| DELETE /v1/people/orgs/{org_id} | 查询 version | 软删除（进回收站） |
| POST /v1/people/orgs/{org_id}/restore | 查询 version | 从回收站恢复 |
| GET /v1/people/graph | limit=1–500（默认 200）、include_isolated=false | 本人全景关系图，节点数有上限，可选是否含孤立实体 |
| GET /v1/people/graph/{entity_kind}/{entity_id} | depth=1–3（默认 2） | 以 person / org / matter / record 为中心的 1–3 跳图谱，附溯源原始记录 |
| GET /v1/people/notes（同 GET /v1/people/records） | person_id、org_id、matter_id、record_kind、location、since、until（UTC 秒）、q、limit=1–100 | items：本人原始记录（随手记、会议纪要、名片、通话） |
| POST /v1/people/notes | data、request_id | 201：保存一条原始记录 |
| DELETE /v1/people/notes/{note_id} | 查询 version | 软删除一条原始记录 |
| GET /v1/people/{person_id} | 可选 include_history=false | 人物详情、关联关系与最近的原始记录 |
| PUT /v1/people/{person_id} | profile、version | 更新人物档案 |
| DELETE /v1/people/{person_id} | 查询 version | 人物连同其活动关系移入回收站 |
| POST /v1/people/{person_id}/restore | 查询 version | 从回收站恢复 |
| POST /v1/people/{person_id}/merge | target_id、source_version、target_version、可选 merged_profile、request_id | 把本人物软合并到目标人物，可撤销 |
| POST /v1/people/{person_id}/unmerge | source_version、target_version、request_id | 撤销一次已执行的软合并 |
| GET /v1/people/{person_id}/graph | depth=1–2（默认 2）、include_matters=true | 以该人物为中心的人脉与事项关系图 |
| PUT /v1/people/{person_id}/avatar | 原始字节与查询参数 version；只收 JPEG / PNG / WebP，≤ 5 MiB | 上传头像（按魔数校验，不收 SVG） |
| GET /v1/people/{person_id}/avatar | 无 | 头像字节；禁止内容嗅探与公开缓存 |
| DELETE /v1/people/{person_id}/avatar | 查询 version | 移除头像 |
| GET /v1/workspace/items/{matter_id}/people | 无 | 按本人事项反查关联人物与角色 |

`POST /v1/people/mentions` 接收 `text` 和可选 `limit`，只读识别本人已有的人物姓名或别名。返回原文位置和全部候选。候选含固定人物 ID、命中词、命中来源、档案姓名、公司和职务，供用户区分同名人物并选择。

审计只记操作类型、实体类型、标识与版本号，不记姓名、联系方式与正文（见[人物与关系的隔离与权限边界](personal-people.md#隔离与权限边界)）。

## 主动业务跟进

`GET /v1/proactive` 返回本人的最近100条关注记录和 enabled；`GET /v1/proactive/{id}` 返回单条。
`POST /v1/proactive/{id}/actions` 接受 request_id、version、可选 item_version、action（complete/postpone/ignore_stage/set_reminder/progress）、due_at（UTC秒）、timezone、channels。版本冲突409，未知或他人记录404，普通登录沿用CSRF。

路由响应可带 proactive_draft 或 open_proactive。模型只提出建议，不直接写入。统一通知附 source、body、proactive_check_id/proactive_followup_id、alert_after；原生提醒的关联通过 reminder_id 查找。


## 本人执行安排（R2-B）

所有写入复用员工认证及CSRF，机器key必须明确代员工；本人分页最大100，跨人/跨租户标识404，不返回grant、owner或内部准备记录。

| 接口 | 输入与结果 |
| --- | --- |
| POST /v1/task-definitions | 202，request_id、confirmed=true、title、template、trigger、timezone、valid_until及有限次数/预算；定义和独立grant原子创建 |
| GET /v1/task-definitions | items本人列表，after_id、limit |
| GET /v1/task-definitions/{id} | 已确认范围、version、state_version、下次时刻、启用状态及暂停原因 |
| PUT /v1/task-definitions/{id} | 创建字段加expected_version（当前state_version）、stop_running=false；重新确认新配置版本及grant |
| POST /v1/task-definitions/{id}/pause | request_id、expected_version、stop_running=false，默认保留在途 |
| POST /v1/task-definitions/{id}/resume | request_id、expected_version，复核开关、原有效授权及启用数量上限 |
| POST /v1/task-definitions/{id}/cancel | request_id、expected_version，停止全部版本未开始实例，并对在途提出停止 |
| GET /v1/task-definitions/{id}/occurrences | items本人发生历史，after_id、limit；包含关联task_id及精确输入refs |
| GET /v1/proactive/{id}/execution-draft | version必填，只读带证据草稿，confirmed=false，无执行授权 |

`template={kind:office|capability,text,input_files:[{item_id,revision}],capability?:{package,entry},matter_id?}`。
`trigger={kind:time,repeat:once|daily|weekly,at:带偏移ISO时间}`，或`{kind:event,event_type,subject_id?}`。
event_type仅workspace.file_revision_committed、workspace.todo_completed、work_task.succeeded；没有公开发布事件接口。
input_policy默认fixed_revision，可确认latest_at_occurrence；misfire_policy默认skip，可确认coalesce_latest；overlap_policy只支持skip。
max_executions默认3（1..100），max_attempts为每实例上限默认3（1..3），max_tokens为版本共享总预算默认300000（1..15000000）。
valid_until必须明确且在未来，所有时间偏移须匹配timezone（默认Asia/Shanghai）。严格拒绝未知字段；没有confirmed=true不会受理。
expected_version对state_version做CAS；配置version仅修改时增加。幂等键绑定操作、标识及完整请求，复用不同内容409；开关关闭仍回放成功回执。

## R2-C 统一员工接口

`GET /v1/work-tasks/{id}`及`/{id}/events`提供安全阶段与持久游标。`POST /v1/work-tasks/{id}/effects/{action}/reconcile`要求request_id与expected_version；只调用已登记的权威只读查询，持久回放原回执，不重发写操作，也不把outcome_unknown自动改成成功。

`GET /v1/task-definitions/options`返回当前租户开关与已发布能力自然说明；`POST /v1/task-definitions/preview`只接受confirmed=false并重新验证材料、时间和能力，不保存定义/grant/task。确认创建仍用`POST /v1/task-definitions`与confirmed=true；修改PUT要求expected_version和重新确认；GET/list、pause/resume/cancel及occurrences沿用本人边界。机器身份403，其他员工及管理员以自己员工身份访问404。

SDK提供TaskDefinition快照及对应原生方法；CLI的work-tasks/task-definitions使用私有credentials JSON（base_url/api_key/act_as_user），不会接受命令行租户/员工/host覆盖；body文件须保存稳定request_id，网络不确定时重用原文件。

企业只读连接与员工同意接口见[企业连接架构](connections.md)。

组织、职责、字段来源及目录预览接口见[组织架构](organization.md)。


R3-C候选共享接口及当前边界见[共享事项与固定材料](shared-matters.md)；直接员工选择为 GET /v1/organization/people，仅返回本企业启用员工的姓名及稳定编号。

候选新增 `POST /v1/shared-contexts` 和 `GET /v1/shared-contexts/{id}/read`，写入严格拒绝额外身份、权限或正文；来源选择必须原生确认。`POST /v1/assistant/route`可显式传shared_context_id，仅返回文本，共享历史带来源且不进入普通个人路由或主动跟进。不得同时传session_id、matter_id、attachments、input_files或context。普通session_id一旦绑定共享来源，普通路由返回400并引导对应共享会话。`POST /v1/shared-matters/{id}/material-texts`接受request_id、confirmed=true、expected_version、source_context_id、draft_message_id、name，原文及来源由服务器从本人固定助手消息取得；返回202固定pending回执，再补读publication当前状态。


R3-C候选还提供GET /v1/shared-contexts、GET /v1/shared-contexts/{id}、POST /v1/shared-contexts/{id}/close；元数据不含正文，关闭要求本人的context expected_version，closed终态。workspace/messages支持private_only及source_context_id，均在存储分页前过滤，不能和私人matter过滤混用。

GET /v1/shared-matters/{id}返回allowed_actions；packet的version是不透明的授权集合选择号，提交来源选择时原样带回，不能自行递增。普通assistant/route新增shared_draft及open_shared响应，草稿只包含title/content，不创建或邀请。共享材料文本阅读及当前任职/职责身份足迹见共享架构。

GET /v1/notifications的shared字段、GET /v1/shared-notifications及POST /v1/shared-notifications/{id}/read共用当前ACL；分页包含独立total、unread_total、visibility_revision、permission_revision及前后sequence游标。统一通知SSE新增shared_notification/shared_notifications_changed，共享帧无id行，shared_after_id不覆盖原提醒after_id/Last-Event-ID。permission_revision独立覆盖所有当前可见事项权限，无历史通知也能提示降权。

## R3-D 到人交接与组织审批候选

当前候选未生产部署，详见[协作架构](collaboration.md)。所有员工业务接口使用当前本人身份；Cookie写入沿用CSRF保护，租户上下文不由body覆盖。所有写入明确request_id和confirmed=true，除新建外使用对应expected_version，业务冲突409不自动换版本。

| 路径 | 当前接口 |
| --- | --- |
| `/v1/handoffs` | POST明确目标、共享事项版本和资料包；GET本人view=received/sent/assigned/department_queue、limit/cursor，total独立于页长 |
| `/v1/handoffs/{id}` | GET当前状态、允许动作、责任史及固定交付；越界404 |
| `/{id}/accept/start/return/request-information/provide-information` | POST本人接收、开始、退回、请求补充、负责人明确新输入 |
| `/{id}/transfer/cancel/request-cancel/confirm-cancel` | POST明确到人转交及按原状态取消；转交/补充需shared_version及重新选择精确资料 |
| `/{id}/result-uploads` | POST有界字节；query固定request_id/confirmed/expected_version/shared_version/name，只能新建本次成果 |
| `/{id}/result-texts` | POST固定本人source_context_id/draft_message_id；正文和来源取自服务端 |
| `/{id}/result-publications/{publication}` | GET当前本次成果发布状态，不返回对象路径 |
| `/{id}/deliver/sign-off/dispute/reopen` | POST固定成果交付、精确delivery_version签收、明确争议及重办 |
| `/v1/approval-policies` | GET当前员工只读可选规则名/id/version |
| `/v1/admin/approval-policies` | GET/POST企业级管理人查询或预配一至三步策略；PATCH `/{id}`追加修订，不改变旧请求 |
| `/v1/approval-requests` | POST固定policy_id、target_type=handoff、target_id/version及result_refs；GET当前本人元数据，先授权投影再分页 |
| `/v1/approval-requests/{id}` | GET当前步骤、允许动作及按当前成果ACL过滤的决定理由 |
| `/{id}/approve/reject/return/withdraw` | POST当前步骤决定或申请人撤销；不授予工具权限、不代替签收 |
| `/v1/collaboration-notifications` | GET after_id/before_id/limit/latest的独立总数/未读/权限摘要；POST `/{id}/read`本人CAS标读 |

`/v1/notifications`增加collaboration来源分页；统一SSE增加collaboration_notification、collaboration_notifications_changed，用独立collaboration_after_id，不覆盖个人提醒Last-Event-ID。通知和期限只在站内，无外部写入。


## 能力目录与安装（R4-A）

以下接口已实现；写入须固定request_id，Cookie仍须CSRF。输入未知字段/类型422且不回显原值；当前权限不足403、异租户或缺失记录404、前提或CAS变化409。除本人目录外仅租户管理员可用。

| 方法与路径 | 正文或查询 | 返回 |
| --- | --- | --- |
| GET /v1/admin/capability-drain | package（查询参数） | 仅管理员只读：managed、unbound_sessions（没有能力依据的进行中会话）、unbound_task_sessions（没有任务绑定的任务承载会话）、truncated（扫描 2000 个进行中会话为上界）、scheduled_not_counted=true、advice；不含会话标识、正文或员工明细 |
| POST /v1/capabilities | request_id、delivery（严格xuanpu-delivery/v1） | 201：capability_id、revision、digest、delivery、can_run=false；相同描述复用修订 |
| GET /v1/capabilities | limit=1–100，cursor可选 | items、分页前total、next_cursor、installations、configuration_enabled；items为说明修订 |
| GET /v1/me/capabilities | 无；必须有启用员工身份 | 本人此刻可新受理的能力（R4-B）：capabilities[]（capability_id、capability_key、revision、title、summary、package、entry、assignment_id、can_run=true）、total、status=assigned；没有时为空列表与status=not_assigned |
| POST /v1/capabilities/{id}/install-previews | request_id、revision；可选public_config、secret_refs、connection_refs | 201：id、digest、expires_at、expected_version、requirements、diff、credentials配置状态、can_install、can_run=false |
| POST /v1/capabilities/{id}/installations | request_id、preview_id、expected_version、confirmed=true | 201：id、capability_id、version、config_revision、status=staged、can_run=false |
| POST /v1/installations/{id}/state | request_id、expected_version、status=draining/disabled | 当前安装状态与递增version；ready因尚无B/C发布证据409 |

### 能力分配（R4-B）

| 方法与路径 | 正文 | 返回 |
| --- | --- | --- |
| POST /v1/capabilities/{id}/assignments | request_id、selector（`{kind:user,id,user_epoch}`或`{kind:position|unit,id,target_version}`）、allowed_revisions（1–20项明确修订）、可选valid_until | 201：id、capability_id、version、selector、allowed_revisions、valid_until、status=active、epoch、grants=capability_use_only；目标不存在404，员工代次或结构版本不符409，修订不存在400 |
| GET /v1/capabilities/{id}/assignments | 无 | assignments（含已撤销）、total；仅管理员；本企业没有这个能力 404 |
| POST /v1/capability-assignments/{id}/revoke | request_id、expected_version | 状态revoked、epoch加一、version加一；版本不符或已撤销409 |

### 能力评测与发布（R4-C）

| 方法与路径 | 正文 | 返回 |
| --- | --- | --- |
| POST /v1/capability-evaluations | request_id、capability_id、installation_id、suite（`xuanpu-eval-suite/v1`）、可选token_budget（1000–100000） | 202：id、status=running（声明外部通道的能力为blocked/external_implementation_not_verified）、config_digest、suite_digest；套件摘要与交付描述不符409 |
| GET /v1/capability-evaluations/{id} | 无 | status=running/passed/failed/interrupted/blocked、reason、cases（name、passed、reasons、outcome、total_tokens）；不含输入正文 |
| POST /v1/capabilities/{id}/release-previews | installation_id、evaluation_id、targets（1–100个user_id与user_epoch） | digest、capability_revision、changes（每人from_revision→to_revision）、supersedes；只读；证据不符或过期409 |
| POST /v1/capabilities/{id}/releases | 预览正文加request_id、preview_digest、supersedes、confirmed=true | 201：发布记录；摘要或取代列表不符409；首次发布把安装置为ready |
| GET /v1/capabilities/{id}/releases | 无 | releases、total；本企业没有这个能力 404 |
| POST /v1/capability-releases/{id}/retire、/revoke | request_id、expected_version | status=retired或revoked（revoked代次加一）；只能从active改 |

纳管包（任一入口登记为能力）的`POST /v1/sessions`、续聊与`resume`、`POST /v1/work-tasks/from-capability`与办公交办都经同一能力决策：没有有效分配或显式版本不等于决策版本404，机器身份404，原依据失效后续聊/恢复403；纳管包的`POST /v1/packages/{name}/activate`与`publish?activate=true` 409。

预检有效期默认900秒，内部证据固定归档、策略、完整MCP清单及凭据密文版本，安装前重检。diff仅含公开权限/上一安装权限及配置槽名，不回显配置值、密文指纹或实际秘密引用。新登记/预检/安装要求capability_delivery明确开启并命中租户白名单；查询与停止不受该新受理开关阻断。精确契约见[能力架构](capability-delivery.md)。

## 能力运行结果与验收核实（R4-F）

| 方法与路径 | 参数或正文 | 返回 |
| --- | --- | --- |
| GET /v1/me/capability-outcomes | since、until（受理时间）、limit（1–100）、offset | window_start、window_end、cohort_basis=accepted_at、observed_at、aggregation_version、evidence_kind、totals（各状态与 unreadable/missing）、technical_completion（succeeded、cohort、rate 或 null）、tokens（settled、held_upper_bound、tasks_with_records、tasks_without_records）、cost（status=price_unavailable、amount=null）、items（本人任务元数据）、next_offset |
| GET /v1/admin/capability-outcomes | since、until | 同上的汇总，加 capabilities（按能力与修订）；不含任务明细；仅管理员 |
| GET /v1/me/capability-outcomes/export | since、until | CSV（UTF-8 带 BOM）：task_id、capability_id、capability_revision、release_id、status、accepted_at、finished_at、tokens_settled（无记录为空）；与页面同权限同口径；响应头 `X-Xuanpu-Aggregation-Version` |
| GET /v1/admin/capability-outcomes/export | since、until | CSV：每行一个能力修订的计数、技术完成率、token（已结算/占用上界/无记录任务数）与费用口径（无价格表时 `price_unavailable`、金额为空）；不含任务或员工；仅管理员。文字以 `= + - @` 开头时前加单引号 |
| POST /v1/admin/acceptance-batches | request_id、capability_id、capability_revision、name、criteria、samples（1–500）、evidence_kind、可选 supersedes | 201：批次与 counts（passed/failed/blocked/not_checked）、verification_rate；样本不属于该修订 400 |
| GET /v1/acceptance-batches/{id} | 无 | 批次、每样本现行结论、counts、verification_rate（只除以已有结论的样本） |
| POST /v1/acceptance-batches/{id}/observations | request_id、task_id、verdict（passed/failed/blocked）、evidence_ref、可选 note、supersedes | 201：观察；样本已有结论而未指明被纠正的现行观察 409 |

## 本人知识与工作记忆（R4-D）

按租户开关 `knowledge`；未开启 403。只给员工本人，别人的来源或记忆一律 404。

| 方法与路径 | 正文 | 返回 |
| --- | --- | --- |
| POST /v1/me/knowledge/sources | `kind=workspace_file`（默认）+ item_id、revision；或 `kind=shared_material` + matter_id、material_id、revision（本人此刻有权读的共享事项材料） | 201：id、item_id、revision、title、sha256、status=ready、chunks、chars、version；格式或编码不对 400，文件不存在 404，同版本已登记回原记录 |
| GET /v1/me/knowledge/sources | 无 | sources（含 stale 与 has_update）、total |
| POST /v1/me/knowledge/search | query（1–500 字）、limit（1–10） | hits（source_id、title、item_id、revision、ordinal、excerpt≤2000 字）、total（只计此刻可读来源） |
| POST /v1/me/knowledge/sources/{id}/refresh | expected_version | 换成文件当前版本的新来源，旧来源删除 |
| POST /v1/me/knowledge/sources/{id}/delete | expected_version | status=deleted，文本块清除 |
| POST /v1/me/knowledge/contexts | request_id、pins（1–10 个 source_id + ordinal，须是本人此刻可读来源里存在的块） | 201：id、status=active、pins、answers、version；同一 request_id 回原上下文；依据不可读 400；进行中上下文满 50 个 409 |
| GET /v1/me/knowledge/contexts | 无 | contexts（元数据，不含正文；失效的就地标 blocked）、total |
| GET /v1/me/knowledge/contexts/{id} | 无 | 复核后给出 sources（index、source_id、title、item_id、revision、ordinal、excerpt）与 history（已有回答）；失效 403 `knowledge_source_revoked`，已结束 409 |
| POST /v1/me/knowledge/contexts/{id}/ask | request_id、question（1–500 字） | id、question、text、citations（index、source_id、title、item_id、revision、ordinal）、grounded；同一 request_id 回原回答不再调模型；发送前或流式中失效 403 |
| POST /v1/me/knowledge/contexts/{id}/close | expected_version | status=closed，回答正文清掉（answers=0、purged_answers 计数） |
| GET /v1/me/work-memory | 无 | memories（生效中与待确认；过期与依据不可读的不列）、total |
| POST /v1/me/work-memory/proposals | text、citation（source_id、ordinal）、可选 valid_until | 201：status=proposed；引用不可读 400 |
| POST /v1/me/work-memory/assertions | text、可选 valid_until | 201：kind=user_assertion、status=active、verified_by_source=false |
| POST /v1/me/work-memory/{id}/confirm、/reject、/delete | expected_version | 状态与递增版本 |
| POST /v1/me/work-memory/{id}/correct | expected_version、text | 新修订（同 lineage），旧修订 superseded |

## 管家入口（R5-C）

`POST /v1/assistant/messages`：员工对管家说一句话。认证同 `/v1/assistant/route`。请求体：`request_id`（必填，1–80 字符 `[a-zA-Z0-9_.:-]`）、`text`（1–8000 字符）、`timezone`（IANA，默认 Asia/Shanghai）、`input_files`（本人文件版本 `{item_id, revision}`，最多 8 个，派工材料只能从中选）；多余字段 422。

流式回执（R7）：请求带 `Accept: text/event-stream` 时以 SSE 返回，不再等回复窗口：`started`（`mode`、`request_id`、`trace_id`，立刻推送，进展可马上订阅）→ 若干 `delta`（`text`：管家回复的文本增量，按生成推送）→ 最后一帧 `receipt`（与 JSON 回执相同）或 `error`（`code`、`message`；输入已保留）。身份与请求体校验在建流前完成，出错照常以 HTTP 状态返回；未开启管家的租户只推一帧 `receipt`。订阅者断开时这一轮照常在后台跑完，结果写进主对话。不带该头时行为不变（JSON 回执）。

`GET /v1/assistant/artisans`（R7）：本人此刻可用的匠人 `items`（`package`、`entry`、`description`、`host`），只给当前启用的员工（机器身份 403）。

- 租户开启管家（且开启执行追踪）且调用方是员工：请求至多等 `butler.reply_window_seconds`（默认 20 秒）。这一轮还没办完时回 `{"mode": "butler", "state": "running", "request_id", "trace_id"}`，这一轮在平台里继续，结束后回复写进主对话（`GET /v1/workspace/messages` 按游标可读），也可用同一标识再调一次取最终回执（这一轮正由另一实例处理时同样回 `state=running`，`trace_id` 为空并带 `elsewhere=true`，不报 409）。办完时回执 `mode=butler`、`state=done`，含 `request_id`、`trace_id`、`message`、与 `/v1/assistant/route` 同名的草稿与打开字段（有草稿时 `proposal_id=request_id`，经 `/v1/assistant/proposals` 确认）、`dispatches`（`dispatch_id`、`package`、`entry`、`state`、`host`）、`groups`（本轮提交或回放的编组标识，R5-D）。派工与编组都不等匠人结果。
- 否则：原样走分流，回执为 `/v1/assistant/route` 的响应加 `mode=route`。
- 同一 `request_id` 同体回原回执、不再采样；不同体 409；同一实例上仍在处理中回进行中回执，别的实例上仍在处理中 409。回复窗口内管家失败 503 `runtime_unavailable`，原话已在主对话，可用同一标识重试；窗口过后的失败写进主对话。一轮到时限（默认 300 秒，管家可延长）是正常结局，回复说明先停下，不报错。客户端读超时应长于回复窗口：Python SDK 的 `send_to_butler` 至少等 120 秒。派工预算超限不报错给员工，由管家在答复里说明（工具错误 `butler_budget_exceeded`）。
- 回执另含 `answered_pending`：本句被管家认出是对某个待处理问题的答复时，列出转给匠人的待处理项标识（转的是原话）。

### 待本人处理项（R5-C2）

| 方法与路径 | 请求 | 返回 |
| --- | --- | --- |
| GET /v1/assistant/pending | 无 | items（pending_id、dispatch_id、kind=question/approval/ruling、question、host=task/session、host_ref、state=open/forwarding、answer、version、created_at、updated_at）；只含本人仍待处理的项，不含代答记录 |
| POST /v1/assistant/pending/{id}/answer | request_id（1–80 字符）、text（1–2000 字符）；多余字段 422 | 更新后的项（state=answered）。原话转给匠人会话、派工回到 running。同一 request_id 同内容重试回原结果；已答复后换内容 409；kind=approval 409（请在既有待确认里处理）；kind=ruling（会诊裁决）只记进编组、不转给匠人，编组已结束或已有不同裁决 409；他人的与不存在的 404 |
| POST /v1/assistant/pending/{pending_id}/decide | request_id（1–80 字符 `[a-zA-Z0-9_.:-]`）、decision=approve/reject、可选 reason（≤ 500 字符）；多余字段 422 | 本人直接批准或拒绝 kind=approval 的项，决定送回匠人会话（host=session）或持久任务（host=task），匠人续跑或中止；返回更新后的项。不是审批项、已处理过（同一 request_id 同决定重试回原结果）、审批请求已过期、挂起项需要表单补充或人工核实时 409；他人的与不存在的 404 |
| GET /v1/assistant/groups/{group_id} | 无 | 本人编组的进展：group_id、trace_id、title、state、step、summarized、cancel_requested、version、steps（mode、members 匠人名）、members（step、member 从 1 起、dispatch_id、outcome、end_reason）、followups（step、member、asked_by、round、dispatch_id、outcome）、verdicts（step、level、reasons、rated_level、pending_id、ruled）；不含匠人正文。他人的与不存在的 404，机器身份 403 |
| GET /v1/assistant/groups/{group_id}/messages | 无 | items：会诊消息区，按序号（seq、step、author=member/butler、member 从 1 起、round、mentions 从 1 起、text、created_at）；只追加。权限同上 |
| GET /v1/assistant/dispatches/{dispatch_id} | 无 | 本人一次派工的细节（R7）：dispatch_id、trace_id、group_id、artisan（package、entry）、host=task/session、state、end_reason、instruction、created_at、updated_at、checks（terminal、succeeded、outputs、no_pending、no_unknown；还没验收为 null）、result（匠人回复摘录，最多 600 字；没有为 null）、items（pending_id、kind=question/approval/ruling/proxied、question、state、answer、source_quote、created_at）；不含匠人内部过程。权限同上 |
| GET /v1/assistant/task-boards | active_only=true/false、limit=1–50 | 本人跨轮持久任务板列表（`title`、`focus`、`status`、`steps` 及 `blocked_by` DAG、版本与时间），见 ~~ADR 0024~~ ADR 0036 第 6 条 |
| GET /v1/assistant/briefings/daily | timezone、deliver=true/false | 高信噪比今日要点晨报（冲突预警、1–3 条重点待办与今日提醒；`deliver=true` 时受 Attention Budget 门控） |
| GET /v1/assistant/briefings/pre-meeting | timezone、window_minutes=30、deliver=true/false | 会前 30 分钟 1 分钟速览卡（聚合关联项目、参会人与待核对待办） |
| POST /v1/assistant/traces/{trace_id}/converge-grant | 可选 budget_ceiling（默认 2000000） | 从本人试运行 Trace 与派工记录收敛最小权限 Grant 提案（精确匠人版本、实测工具集与 1.5x Token 预算，严禁通配符） |
| GET /v1/assistant/topic-watches | 无 | 列出本人登记的长期静默追踪主题清单（落盘持久化，重启不丢） |
| POST /v1/assistant/topic-watches | topic（1–200 字符） | 登记一条新的长期静默追踪主题 |
| DELETE /v1/assistant/topic-watches/{watch_id} | 无 | 移除本人一条长期静默追踪主题 |
| POST /v1/assistant/topic-watches/{watch_id}/evaluate | signal、timezone、deliver、daily_bg_tokens_used | 评估追踪动态信号：无变化保持静默；有新变化经 Attention Budget 放行并刷新基线，可选投递主对话 |
| GET /v1/assistant/actions/{request_id} | 无 | 查询某轮自主办理动作的已撤回清单（`undone`） |
| POST /v1/assistant/actions/{request_id}/{action_id}/undo | 无 | 一键幂等撤回本轮管家自主办理的某项个人操作（支持待办/日程/提醒/文件局部编辑/回收恢复），仅本人可用 |
| GET /v1/plugins | 无 | 列出后端微内核已挂载插件清单及实时健康探活状态（~~ADR 0027~~ ADR 0034） |
| POST /v1/plugins/{plugin_id}/unmount | 无 | **平台管理员**运行时干净卸载（Clean Unmounting）指定后端插件。插件宿主是进程级的，卸载对所有租户生效，所以租户管理员调用 403；留痕记在作用域 `_platform` 下（`plugin_unmounted`，含插件与前后状态） |
| POST /v1/plugins/{plugin_id}/mount | 无 | **平台管理员**把 `unmounted` 的插件重新挂上，不用重启；已挂载的原样返回，其他状态 409（挂载失败的插件先 `unmount` 再 `mount` 即可重试）；留痕 `plugin_mounted`，挂回失败时先记 `plugin_mount_failed`（前后状态与原因）再报错 |
| GET /v1/plugins/ui | 无 | 返回本租户生效的 L2 内置前端插件与 L1 匠人同包 `ui/` 插件清单及权限声明；槽位含 `stage-skin`（舞台皮肤，[ADR 0039](../decisions/0039-four-surfaces-and-stage.md)） |
| GET /v1/plugins/ui/{package}/{version}/{asset_path:path} | 无 | 以严格沙盒 CSP（禁用网络与越权）托管不可变 L1 前端插件静态资源 |
| POST /v1/plugins/bridge/rpc | plugin_id、method、params | Web 主壳代理沙盒 iframe 发起的白名单 RPC 网关（服务端权威校验 `bridgePermissions`） |
| GET/POST/PUT/DELETE /v1/plugins/ext/{plugin_id}/{subpath} | 视插件路由而定 | 动态分派至已挂载后端插件路由（支持热插拔与卸载后即时 404） |

### 过程产物与跨节点只读接力（~~ADR 0025~~ 已删除：没有对应的现行决策）

| 方法与路径 | 请求 | 返回 |
| --- | --- | --- |
| GET /v1/traces/{trace_id}/artifacts | 无 | 列出某条 trace 下本人全部不可变过程产物元数据（含 `sha256`、`contains_external_input` 污点标记与 `promoted_item_id`） |
| GET /v1/artifacts/{artifact_id}/preview | 无 | UTF-8 文本安全预览（限长截断并校验 SHA-256），仅本人可读 |
| POST /v1/artifacts/{artifact_id}/promote | `request_id`、可选 `name` / `parent_id` / `matter_id` | 将过程产物正式转存进本人个人工作台并记录 `promoted_item_id` |

### 管家造匠（Artisan Forge）与三层不可变发布节点（~~ADR 0025~~ ADR 0038 第 4 条）

**第一版默认关**：`v1.baseline.forge_enabled` 为假（默认）时下表全部 404，管家的 `forge_artisan` 回「造匠没有开放」。打开时只给租户管理员；`xuanpu.yaml` 修改严格走强类型 L-Control 代码 Tool，L-Content 受控 `apply_patch` 与 Hook 硬拒裸改清单。草稿代码绝不在主机上执行：L2 要在沙盒里跑，尚未接入，所以 L2 一律不通过（没有测试的草稿同样不通过）；L3 只检查评测声明，不是行为评测；发布一律 403「造匠发布要经进化流水线」（第 4 波按评测发布）。

| 方法与路径 | 请求 | 返回 |
| --- | --- | --- |
| POST /v1/forge/drafts | `package_name`、`description`，可选 `entry`（默认 `main`）、`display_name` | 在隔离草稿区创建新匠人包骨架，返回 `draft_id` 与初始清单 |
| POST /v1/forge/drafts/checkout | `package_name`、`version` | 从已发布不可变包检出基线创建迭代草稿（附 `built_by` 血缘） |
| POST /v1/forge/drafts/{draft_id}/control | `op`（`add_entry`/`remove_entry`/`set_policy`/`set_connector_tools`/`upsert_eval`/`bump_version`）及强类型参数 | 经确定性代码 Tool 原子更新草稿 `xuanpu.yaml` 并校验不变量 |
| POST /v1/forge/drafts/{draft_id}/content | `path`、`edits` / `content` | 经 `taifeng.make_apply_patch_tool` + `PreToolUseHook`/`PostToolUseHook` 安全编辑 `skills/` 或 `tests/` 并返回 Unified Diff 与静态告警 |
| GET /v1/forge/drafts/{draft_id}/diff | 无 | 查看草稿相对基线的 Unified Diff 与清单权限变更摘要 |
| POST /v1/forge/drafts/{draft_id}/gates | 无 | 依次执行 L1 静态校验、L2、L3 评测声明检查，前一级不过就停，没跑的级别返回 `null` |
| POST /v1/forge/drafts/{draft_id}/review | `summary`、`approved` | 审核登记（要求 L1/L2/L3 全绿方可批准；作者本人不能批准自己的草稿，403） |
| POST /v1/forge/drafts/{draft_id}/publish | 无 | 一律 403「造匠发布要经进化流水线」 |
| GET /v1/releases/{layer}/{target_name} | 无 | 租户管理员查询指定层级（`artisan`/`forge`/`kernel`）与目标的追加式发布节点历史 |
| POST /v1/releases/artisan/{package_name}/rollback | `to_release_id`、`mode` | 先查管理员与目标节点（不存在 404，已吊销 409）、再做活性核验，然后追加新发布节点指回历史代次并激活；激活失败时把新节点置为吊销、原生效节点恢复生效 |
| POST /v1/releases/{layer}/{target_name}/disable | 查询参数 `revoke`（默认 `true`：紧急熔断；`false`：退役） | 租户管理员停用当前生效节点并触发 Clean Unmounting 钩子 |

### 本地完整 Transcript 与跨节点透明诊断（~~ADR 0026~~ ADR 0035 第 8 条）

**只给本人看**：管理员也只读得到自己的；不代表员工的调用（API key、根凭据，`user_id` 为空）一律 403。按「本节点直读 → 跨节点签名热读 → 对象存储冷归档」三态透明读取。

| 方法与路径 | 查询 | 返回 |
| --- | --- | --- |
| GET /v1/traces/{trace_id}/transcripts | 无 | 列出该 trace 下全部 span 的本地/跨节点脱敏 Transcript 元数据索引 |
| GET /v1/traces/{trace_id}/transcripts/{span_id} | `mode=compact\|full`、`start_line`、`end_line` | 按行号切片返回紧凑版或完整脱敏 Transcript 行与来源标记（`local`/`remote_node`/`object_store`） |
| GET /v1/diagnostics/failed-transcripts | `limit`（1–100，默认 20） | 检索近期失败/超时/取消的 Transcript 索引供排障与自诊断使用 |
| GET /internal/nodes/local/transcripts/{span_id} | `mode`、`start_line`、`end_line`（需 `X-Xuanpu-Node-Ticket` 短期 HMAC 签名票据） | 集群节点间内部只读热代理接口，读取尚未归档的本机热盘 Transcript |

匠人结束或提问后，管家的交付、转问、代答说明写进员工主对话（助手消息，`request_id` 为 `butler:<事件>:<deliver|ask|proxy|approval>`，元数据 `butler` 含 `trace_id`、`dispatch_id`、`event`，交付另含 `passed`、`checks`、`review_label`）。

设计见[管家](butler.md)。

## 执行追踪（R5-B）

只读，只给本人：需要当前启用的员工身份（登录或代员工），机器身份 403，他人的与不存在的 trace 一律 404。只返回元数据，不含正文。租户未开启 `execution_trace` 时没有记录。设计见[执行追踪](execution-trace.md)。

| 方法与路径 | 查询 | 返回 |
| --- | --- | --- |
| GET /v1/traces | active=true/false 可选；cursor 可选；limit=1–100，默认 50 | items（trace_id、origin、title、created_at、updated_at、incomplete、truncated）、next_cursor、分页前 total；按创建时间倒序 |
| GET /v1/traces/{trace_id} | 无 | trace 头、active、spans（span_id、parent_span_id、kind、name、ref、state、started_at、ended_at、attempts、input_tokens、output_tokens、usage_complete、end_reason、incomplete、say——工具 span 上匠人动手前说的一句话，最多 160 字，没有为 null，R7）；用量未知为 null |
| GET /v1/traces/{trace_id}/waterfall | 无 | trace 头与 rows（span_id、parent_span_id、kind、name、state、depth、offset_ms、duration_ms、input_tokens、output_tokens、usage_complete、orphan）；运行中 duration_ms 为 null |
| GET /v1/traces/{trace_id}/events | after_seq=0–2^31 可选；`Last-Event-ID` 优先 | SSE：`snapshot`（trace 头、active 与全部 spans）→ `spans`（只含变化的 span）→ `end`；事件 id 为已应用的最大事实序号；每轮（约 1 秒）发一行 `: heartbeat` 注释。不存在或无权在建流前 404，游标非数字 400 |
| GET /v1/traces/{trace_id}/audit-summaries | 无 | trace_id 与 summaries：整条 trace 各节点的中文显示名与脱敏关键参数摘要，供执行树卡片直接展示 |
| GET /v1/traces/{trace_id}/spans/{span_id}/audit | 无 | 单个工具 span 的 trace_id、span_id、kind、name、state、say，以及按本人 trace 归属反查到的审计入参与返回值；trace 存储本身的脱敏不变。节点不存在 404 |

limit 越界或 cursor 损坏返回 400/422，不当作从头开始。

## 员工概览（R5-E0）

`GET /v1/dashboard`，只读，不调模型。需要当前启用的员工身份（登录或代员工）；机器身份、停用员工、暂停租户 403，不返回任何块。可选查询 `timezone`（IANA 名称，默认本人助手设置里的时区；无效 400）决定「今天」的起止。

返回 `timezone`、`day_start`、`day_end`（UTC 秒）与 `blocks`，按 `today`、`waiting`、`in_progress`、`unread` 排列；功能未开启的块不出现（租户未开启 `execution_trace` 时没有 `in_progress`）。每块 `status` 为 `ok`（`count` 与至多 5 条 `items`）或 `error`（`error` 为错误码，`count` 为 null）；单块失败不影响其他块。`count` 在授权过滤后对全部记录计算，不从摘要推算。

| 块 | count 的来源 | items 字段 |
| --- | --- | --- |
| today | 当天到期的活动提醒 + 与当天有交集的日程 + 当天及之前到期的未完成待办 | kind（reminder/event/todo）、ref、title、at；待办另有 overdue |
| waiting | 未处理的助手草稿 + 管家待本人处理项（open、forwarding；管家开启时）+ waiting_user 的交办工作 + 轮到本人审批的组织审批（审批开启时） | kind（proposal/question/approval/ruling/work_task/approval_request）、ref、title、at |
| in_progress | 本人活动 trace 总数 | kind=trace、ref=trace_id、title、at、waiting_me、incomplete |
| unread | 通知中心里本人未读的站内通知（不含共享与协作通知流） | kind=notification、ref=notification_id、title、at |

响应另带 `tips`：确定性生成的至多 3 条提示（`kind` 为 `status` 或 `try`、`text`、点一下填进输入框的 `prompt`；状态提示没有 `prompt`），规则见[极简入口](minimal-entry.md#提示dashboardtipspy)。

## 通用集成身份与固定文件桥

路由模块的相对路径为 `GET /identity` 与 `GET /files/{id}`，统一挂载到 `/v1/integration-gateway`。

`GET /v1/integration-gateway/identity` 返回当前真实员工的 `tenant_id`、`user_id`、`active: true`。使用员工 Cookie 或获准 act-as 的租户 API key；调用时仍核对员工当前启用状态，root 和未代入员工的机器身份不能读取。

`GET /v1/integration-gateway/files/{id}?revision=<整数>&sha256=<64位摘要>` 按本人文件权限返回指定不可变修订的原字节。必须显式绑定版本和摘要，错误引用或无权访问失败关闭，不接受任意URL或存储对象key。响应包含安全 `Content-Disposition` 和原始 MIME；不缓存。本桥要求与工作台相同的身份与文件授权，不能绕过撤回、停用员工或跨租户限制。

此桥不含业务规则。集成服务只持有受限 API 凭据，不取得平台数据库或对象存储凭据；独立业务系统保存自己的材料副本及责任回执。

## 第一版接口 `/v2`

第一版（`product_v1`）的接口都在 `/v2/` 下，由配置 `v1.enabled` 控制（见[运维手册的第一版配置](../guides/operations.md#第一版配置v1)）。开关关着时 `/v2` 与 `/v2/…` 下任何路径、任何方法（含 `TRACE`、`PROPFIND` 与自定义方法）都返回 404；开着时没有的路径、已有路径上没有的方法也是 404，响应体 `{"error": {"code": "not_found", …}}`。

路由由 `server/api/v2/__init__.py` 的 `mount` 在现有路由之后挂上：按文件名找 `server/api/v2/*.py` 里的 `router(composer)`，挂在 `/v2` 前缀下；以 `_` 开头的模块与 `deps.py` 是辅助模块，不当路由模块。各线加文件即可，不改 `server/api/app.py`；新加的路由要写进本节（`tests/cli/test_examples_and_docs.py::test_every_v2_route_is_documented` 检查）。

**认证**：先认登录会话 `xp_session`（见下文「第一版 /v2：主人与账号」）。测试用的假认证是第二顺位：`v1.test_auth` 为真时认请求头 `X-Test-Owner` 里的主人 id，经组合根的 `ScopeIssuer` 签发主人本人的作用域；都没有就 401（`unauthenticated`）。`test_auth` 只许在 `listen.host` 是本机地址时打开（配置校验拒绝别的），打开时启动日志里有一条 WARNING；请求时还要本机直连——对端是回环地址、且没有 `X-Forwarded-For`、`Forwarded`、`X-Real-IP` 这类转发头，否则不认这个请求头（反向代理监听在 127.0.0.1 时，互联网来的请求在服务端看也是本机地址）。

### 闸门与撤回（治理）

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v2/decisions` | 还在等主人定的事：`{"decisions": [...]}`，每项 `{decision_id, summary, created_at, commission_id}`；第二版生效时每项另有五个键，总在、没有值为 `null`：`wait_until`（到这时还没回，由管家按先说好的办）、`on_silence`（`do`/`skip`）、`basis`、`draft_ref`、`action`（命令名）——只对等确认的那件填，结果不明那件五个都是 `null` |
| `POST /v2/decisions/{id}` | 对待定事项拍板，请求体 `{"approved": true|false}`（缺字段或类型不对 400，`invalid_request`）；响应是 `CommandResult`。第一版只记主人的决定，不会接着执行原请求；第二版里停在门前的对外、承诺命令在等确认时批准，判定的依据记成 `owner_said`，门后执行随后恰好执行一次原命令，拒绝则原命令作废、它这次存下的上传删掉（响应在执行之前就交回，结果见留痕与命令自己的事件；见[架构总览](README.md#第二版的闸门与门后执行w3-0b)）；没有或属于别的主人 404（`decision_not_found`）；不是主人本人 403 |
| `GET /v2/records?after=&limit=` | 留痕，新的在前：`{"records": [...], "next_after": ...}`，每条 `{id, at, actor, action, summary, undo_id, verdict}`，`verdict` 是过闸那一刻的判定（`allow`、`confirm`、`deny`；不是过闸留下的行为 `null`）；`limit` 1–200，默认 50；`after` 是上一页的 `next_after`，不是自己的留痕 404 |
| `POST /v2/undo/{undo_id}` | 撤回一次改动，响应是 `CommandResult`；没有或属于别的主人 404（`undo_not_found`），超过 30 天 409（`undo_expired`） |

四条接口都只经命令总线办事（`governance.pending_decisions`、`governance.resolve_decision`、`governance.records`、`governance.undo`），权限、闸门、留痕在总线里。

### 连接（L5）

主人自己的 Google、飞书与联网搜索。五条接口只经命令总线办事（`connections.*` 命令与 `connections.list` 查询），权限、闸门、留痕都在总线里；怎么设计的见[连接架构](connections.md#第一版主人自己的连接v2)。没有这一家或不是自己的连接 404（`not_found`）；平台没配这一家 409（`provider_not_configured`）。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v2/connections` | 总览，不含任何密钥：`{"connections": [{"id", "provider", "account", "status", "connected_at", "last_ok_at", "capabilities": [{"kind", "reads", "writes", "enabled", "granted"}]}], "primary": {"calendar": id\|null, "todo": id\|null, "contact": id\|null}, "search": {"enabled", "provider", "key_connection_id"}}`。`provider` 是 `google`、`feishu`、`search-key`；`status` 是 `active` 或 `needs_reauth`（断开正在进行、或断开中途出错没删掉时可能看到 `revoked`）；搜索的 `provider` 是 `search-model` 或 `search-key`；`primary` 为 null 表示用玄圃自己的一份。第二版对外段生效时（N1），`capabilities` 里另有三种发送能力 `mail_send`、`message_send`（只有飞书）、`calendar_invite`（`writes` 为 `others`），且每个能力行多一个键 `needs_verification`（布尔；Google 的 `mail_send` 在 `v1.connections.google_mail_send` 为假时是 `true`，这时要授权或打开它报 400 `needs_verification`）；段关着时形状逐字同上 |
| `POST /v2/connections/{provider}/start` | 开始连一家。`provider` 是 `google` 或 `feishu`：请求体可省，或 `{"capabilities": ["mail", …] \| null}`（要加的能力；不给用默认或已授权的，别的字段 400）；响应是 `CommandResult`，办成时 `data.authorize_url` 是要把浏览器带去的授权地址，同时写 Cookie `xp_conn_nonce`（HttpOnly、`SameSite=Lax`、`Path=/v2/connections`，回调地址是 `https` 时带 `Secure`，有效期同授权尝试）。`search-model`：请求体空，把搜索切到模型自带的并打开（经命令 `connections.set_search`）；响应是 `CommandResult`，办成时 `data` 是搜索设置 `{"enabled", "provider", "key_connection_id"}`，`undo` 里有撤回凭据（撤回只回滚选用，不带密钥）。`search-key`：请求体 `{"api_key": "<非空字符串>"}`，建搜索密钥连接并把搜索切过去，响应同上，密钥只进保管库。别的 `provider` 404，请求体不合法 400（`invalid_request`） |
| `GET /v2/connections/{provider}/callback?code=&state=&error=` | 对方授权后把浏览器跳回这里，只认 `google`、`feishu`（别的 404）。一律 **303** 跳到 `return_path`（缺省 `/more/connections`），并清掉 Cookie `xp_conn_nonce`；查询串是 `status=connected&connection=<连接 id>`（同一类已有别家当正本时再加 `&ask_primary=calendar,todo`，让界面问主人以哪家为准），或 `status=error&reason=<原因>`，原因是 `expired`（尝试过期、用过、不是这位主人或这个浏览器，或授权码已失效）、`denied`（主人在对方那里点了拒绝）、`admin_approval`（对方要组织管理员先批准）、`failed`（缺 `code`/`state`、闸门没放行、对方不可用、平台没配好）。带 `error` 回来时，这次授权尝试当场作废（之后同一个 `state` 再回来也是 `expired`）。授权码与 `state` 不写日志：`xuanpu serve` 的访问日志把这条路径的查询串抹成 `?…` |
| `DELETE /v2/connections/{connection_id}` | 断开：对方能撤销的撤销（Google），删本地全部密钥；响应是 `CommandResult`，`data` 为 `{"provider", "revoked", "notice"?}`，飞书没有撤销接口，`revoked` 为 false 且 `notice` 提醒主人到飞书里自己移除授权；不是自己的 404 |
| `PUT /v2/connections/primary` | 定某一类以哪个连接为准。请求体 `{"kind": "calendar"\|"todo"\|"contact", "connection_id": "<连接 id>"\|null}`，两个字段都必填（`null` 表示用玄圃自己的一份），别的字段或类型不对 400；响应是 `CommandResult`（`undo` 里有撤回凭据），`data` 为 `{"kind", "connection_id", "previous"}`；连接不是自己的 404 |

### 「更多」的手动兜底（命令总线）

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v2/forms?locale=` | 全部登记命令的表单：`{"forms": [...]}`，每份合 `spec/forms/v1.schema.json`，按命令名排序。`locale` 默认 `zh`，支持 `zh`、`en`（`zh-CN` 之类归到主语言），别的 400 |
| `POST /v2/commands/{name}` | 执行一条命令（经组合根里的命令总线找）。请求体是 JSON 对象（可以没有，按空对象算），至多 1 MiB；命令的表单里有 `file` 字段时也收 `multipart/form-data`：文件字段各给正好一个文件（单个至多 25 MiB，一次至多 8 个，整个请求体至多 201 MiB），先存进主人名下的对象存储，再以 `BlobRef`（`key`、`size`、`content_type`）交给处理函数；其余字段是文本，多选字段可重复给。JSON 请求体里也可以直接给文件字段（`{"key", "size", "content_type"}`），但 `key` 必须在 `uploads/` 下（即调用者自己经本接口上传过的文件），否则 400（`invalid_request`）。可带 `Idempotency-Key` 请求头（语义见下）。没登记的命令 404（`command_not_found`） |
| `GET /v2/queries/{name}` | 执行一条查询，查询串就是参数（同名参数取最后一个），返回 `{"data": …}`。参数不合法 400，没登记的查询 404（`command_not_found`） |

请求体超过上限返回 413（`payload_too_large`）：`Content-Length` 已经超了就不读请求体；没写或写小了，读到超过上限的那一刻停下；上限以内的数据可能由 Starlette 暂存到临时文件，流式上限保证不会无界地落盘。multipart 请求体坏了、文件超过 8 个返回 400（`invalid_request`）。

`POST /v2/commands/{name}` 办成与没办成都是 200，响应体是 `CommandResult`：

```json
{"ok": true, "data": {}, "undo": {"undo_id": "undo_…", "expires_at": "2026-12-31T09:00:00Z"},
 "decision_id": "dec_…", "reason": null}
```

**`Idempotency-Key` 的语义**：它只原样进 `GateRequest.idempotency_key`，闸门只按判定表 R0 用它——同一个键上一次的结果不明（`unknown`）、还在等主人看时，这一次拒绝。接口与命令总线**不对已完成的命令去重**：同一个键再发一次、上一次已经办成，命令会再执行一次（第一版没有回放上一次响应的存储）。要「不重复执行」的命令，由处理函数自己按 `CommandContext.idempotency_key` 判断。

入参不合法、被闸门拦下或停在闸门前时 `ok` 为 `false`，`reason` 是给主人看的一句话（不回显入参），过了闸门判定的带 `decision_id`。没办成时这次上传的文件一律删掉——包括停在闸门前等主人定的：第一版没有「批准后接着执行原请求」的路径，主人批准后要重新提交。

第二版生效时（`v2.enabled`，见[架构总览](README.md#第二版的闸门与门后执行w3-0b)），`CommandResult` 多两个键，只在有值时出现，第二版关着或用不到时响应体与上面逐字相同：

- `waiting`：为 `true` 表示停在门前等主人定（判定表 R12），这时 `ok` 为 `false`、带 `decision_id` 与理由，`data` 里有 `draft_ref`、`wait_until`（ISO 时间，能等时才有）。这次上传的文件**不删**：命令连同上传存成一份暂存，主人批准后由门后执行接着办；被拒绝、收回或久不回不办时暂存作废，由门后执行删掉这次请求存下的上传（只删这些，入参里引用的旧上传不动）。
- `receipt_ref`：对外动作的回执，原样记进判定的结果。

**第二版的 `Idempotency-Key`**：对外、承诺命令带着同一个键、上一件还停在门前时，命令、隔间与执行者都对上就直接交回原判定（`ok=false`、`waiting=true`、原 `decision_id` 与原理由），不再进一次「等我」，这次新存的上传删掉；对不上（键被另一件在等的事占着）则 `ok=false`、理由是「幂等键已被另一件在等主人定的事占用，换一个幂等键再试」，不交回别人的判定号。权限、闸门、留痕都在命令总线的 `dispatch` 里做一次，接口只做翻译。

### 管家记了什么（记忆）

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v2/memory?subject=&q=&limit=&include_inactive=` | 找断言：`{"assertions": [...]}`，出处可信的在前。`subject` 是实体 id（或 `self`），列出这个人或事的全部在用断言；`q` 按值或主语的名字、别名检索（两个字的名字也认，如 `老张`），不能是空白；两者可以同时给；`limit` 1–200，默认 20；`include_inactive=true` 时连同撤回了的（`state: "retracted"`）与被改掉的旧修订（每个旧修订一条，`state: "corrected"`，`id` 仍是断言 id、`revision_id` 是那次修订）一起返回。参数不合法 400（`invalid_request`）；别的主人的实体 id 查不到东西（空列表），不报错 |
| `PATCH /v2/memory/{id}` | 改一条，请求体三选一：`{"value": "新值"}` 改正（新修订，断言 id 不变），`{"state": "verified"}` 证实一条待核实或推演的，`{"state": "retracted"}` 撤回（不再算数，修订都留着）。`value` 与 `state` 都给、都不给、多带字段、类型不对、`state` 不是这两个值一律 400（`invalid_request`）。响应是 `CommandResult`，三种都带 `undo`（30 天内可撤回）；新值超过 2000 字等入参不合法时 `ok` 为 `false`、`reason` 说明原因 |
| `DELETE /v2/memory/{id}` | 忘掉一条：断言、它的全部修订、检索条目一起删干净，相关的撤回快照随后丢弃，只经治理留一条「删过一条记忆」（不含值、谓词与主语名）。响应是 `CommandResult`，`undo` 为 `null`（不能撤回） |
| `POST /v2/memory/reorganize/plan` | 模型驱动的信息重新整理预览：请求体 `{"instruction": "可选的自定义整理提示词", "entity_id": "可选的单个目标实体 id"}`，返回 `{"summary": "...", "actions": [...]}`（每条附带实体当前名与种类及建议操作 `promote_to_document` / `reclassify` / `deactivate` / `merge`）；未配置模型或整理服务未启用时返回 503（`reorganize_unavailable`） |
| `POST /v2/memory/reorganize/apply` | 执行主人勾选确认的整理动作：请求体 `{"actions": [...]}`，逐条经命令总线执行可撤回命令（新建项目/文档、改类、停用、合并），返回 `{"applied": [...], "failed": [...], "undo_ids": [...]}` |

`PATCH` 与 `DELETE` 的 `{id}` 是断言 id（`asr_…`）；没有、已经忘掉或属于别的主人的一律 404（`not_found`）。三条接口都只经命令总线办事：`GET` 是查询 `memory.find`（`q` 交给它的 `text`，只把给了的参数交过去），`PATCH` 按请求体是命令 `memory.correct {assertion_id, new_value}`、`memory.confirm {assertion_id}` 或 `memory.retract {assertion_id}`，`DELETE` 是命令 `memory.forget {assertion_id}`；权限、闸门、撤回、留痕在总线与命令里，与「更多」里人与关系一栏是同一套。每条断言的字段见 `server/contexts/memory/forms.py` 的 `assertion_json`：`id`、`subject`、`predicate`、`predicate_text`、`value`、`provenance`、`source_kind`、`source_ref`、`confidence`、`recorded_at`、`state`、`revision_id`、`label{trust, sensitivity}`、`valid_from`、`valid_to`、`applies_to`。

### 和管家说话（L8）

实现在 `server/api/v2/conversation.py`。只有一场对话：没有会话，也没有「新对话」接口。读走查询、改走命令（`CommandBus`，权限、闸门、撤回、留痕与「更多」里的表单同一条路）；全部按请求的主人作用域，别的主人的消息、魂与资料看不到。

| 方法与路径 | 说明 |
| --- | --- |
| `POST /v2/conversation/messages` | 说一句：`multipart/form-data`，字段 `request_id`（必填）、`text`、`files[]`（照 W0b；也认 `files`；合计至多 8 个，单个至多 25 MB；超了 400 / 413）。先存下主人的话，`v1.steward.ack_window_seconds`（默认 3 秒，上限 5 秒）内办完就交回真回复（`state: "done"`），否则交回一条「在办」回执（`state: "working"`，不调模型），办完的回复写进同一场对话并发 `steward.ReplySent`，由事件流推给界面。响应 `{"owner_message": ConversationMessage, "reply": ConversationMessage, "state"}`；同一 `request_id` 重发交回同一条主人消息与同一条回执，只办一次 |
| `GET /v2/conversation/messages?before=&limit=` | 往前翻：`{"items": [...], "next_before": "<消息 id>" \| null}`，每页按时间正序；`limit` 默认 50、1 到 `v1.steward.history_page_max`，超出 400；不认识的 `before` 404 |
| `GET /v2/conversation/search?q=` | 全文检索以前的对话（查询 `steward.conversation_search`，`q` 1–200 字）：`{"items": [...]}`；外来内容的消息只出摘要 |
| `GET /v2/soul` | 当前的魂（查询 `steward.soul`）：`{"text", "version", "is_default"}`；没改过时是默认的 `SOUL.md` |
| `PUT /v2/soul` | 主人改魂：`{"text"}`（1–20000 字），转命令 `steward.update_soul`（`touches={"soul"}`，只有主人本人能改，外来标签一律拒绝）；成功 `{"version", "undo"}`，`ok=false` 时 409 带理由 |
| `GET /v2/butler/profile` | 管家资料（查询 `steward.profile`）：`{"name", "outward_mode", "outward_asked", "onboarding"}` |
| `PUT /v2/butler/profile` | 改名字与（或）对外名义：`{"name"?, "outward_mode"?}`，至少一项、多余字段 400；分别转命令 `steward.set_butler_name`、`steward.set_outward_name`（`touches={"setting"}`），交回改后的资料加 `"undo": [...]`（每条命令一个撤回句柄）；`ok=false` 时 409 |

消息的形状见 `spec/experience/v1/conversation-message.schema.json`；管家的回复另带可选 `claims[{text, kind: fact|pending|inference, assertion_id}]`（事实必须追到一条断言，否则降成待核实），卡片多两种：`soul_proposal`（管家提议怎么改魂，主人点了才改）与 `profile_proposal`（`{kind, summary, name, outward_mode}`，管家提议改它的名字或对外名义，没提议的那样为 `null`；主人点了由界面调 `PUT /v2/butler/profile`，管家自己改不了）。进程内的同一入口是 `server/contexts/steward/api.py` 的 `ConversationApi`（`say` 等到这一轮办完，给评测用）；它与 `POST /v2/conversation/messages` 一样只收主人本人的作用域，别的执行者 403（`permission_denied`），什么都不存。上传的文件存下时标 `inferred`。

### 用量与模型密钥（L10）

实现在 `server/api/v2/usage.py`。写都经命令总线（权限、闸门、留痕在 `dispatch` 里）；请求体按严格模型解析，多余字段 400（`invalid_request`）。密钥只进请求，响应与日志里只有 `key_hint`（末 4 位提示）。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v2/usage?month=YYYY-MM` | 一个月的用量（查询 `usage.month`，`month` 缺省为当月）：`month`、`timezone`、`state`（`normal`/`near_cap`/`over_cap`）、`cap`、`totals`、`by_purpose`（`owner_task`、`proactive`、`verification`、`artisan`、`onboarding` 五个键）、`search`、`by_day`、`priced`。月份不合法 400 |
| `PUT /v2/usage/cap` | 设、改或去掉月上限。请求体 `{"amount": number\|null, "unit": "usd"\|"tokens", "near_ratio"?: number}`，`amount` 必填，为 `null` 表示去掉（漏写 400）；不带 `near_ratio` 沿用原来的比例（从没设过上限为 0.8）。成功 200 `{"cap": {amount, unit, near_ratio}, "undo": {undo_id, expires_at}}`（金额与比例是字符串）；金额不为正或比例不在 0 与 1 之间 422 `invalid_cap`；其他没办成（如模型没价格却按美元设）409 `{"error": {"code": "cap_refused", "message": 原因}}` |
| `PUT /v2/models/key` | 设置模型密钥，先用这把密钥向服务商试调一次再保存。请求体 `{"provider": "openai"\|"openai_compatible", "api_key"?, "base_url"?, "models"?: {"fast"?, "balanced"?, "deep"?}}`。成功 200：`GET /v2/models/provider` 的字段加 `undo`。验证探测输出上限 16 token；被截断或服务商受理后才出错都算通过。没办成：`key_invalid`（服务商拒了密钥，消息「密钥无效」）、`base_url_refused`、`key_required`、`invalid_config`（配置不合法，或服务商不接受这次请求，如模型名不存在）都是 422；`call_denied`（闸门没放行验证调用）、`unpriced_model`（已有按美元的上限，而新配置有没价格的模型）是 409，错误码原样；`provider_unavailable`（限流、服务商内部、传输错误）是 503；其他拒绝 409 `command_refused` |
| `GET /v2/models/provider` | 当前模型配置摘要：`configured`、`provider`、`display_name`、`models`（档位到模型名）、`supports_web_search`、`key_hint`、`base_url_host`；没配时 `configured` 为 `false`，其余为空 |

### 文件与成果（L9）

实现在 `server/api/v2/workshop.py`。只读，经组合根里的 `VaultApi` / `VaultArtifacts` 端口带主人的作用域读；上传、改名、删除、取消派工等写操作走命令总线（`vault.*`、`workshop.cancel_job`，见上节）。别的主人的、没有的、已删的（撤回删除之前）一律 404（`not_found`），不说它在不在。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v2/files/{id}?version=` | 文件某一版的字节，不给 `version` 取最新。`Content-Type` 取那一版的；`Content-Disposition: attachment; filename*=UTF-8''<百分号编码的文件名>`（中文名、引号都整体编码）。`version` 小于 1 时 400（`invalid_request`），没有这一版 404 |
| `GET /v2/artifacts/{id}` | 一份成果：`{id, file_id, version, name, content_type, job_id, commission_id, artisan_id, created_at, versions: [{version, name, content_type, size}]}`。`created_at` 是 ISO 时间，`versions` 是所在文件的全部版本（旧到新）；字节经 `GET /v2/files/{file_id}?version=` 取 |

### 事件流、概览与舞台（L3）

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v2/stream?after_seq=` | 主人自己的事件流（`text/event-stream`）。起点是 `max(after_seq, Last-Event-ID 请求头)`，两者都必须是 `0..2^63-1` 的整数，否则 400（`invalid_request`）；先补发起点之后的事件再实时推，补发与实时之间不丢不重。每条事件一帧：`id` 是 `seq`，`event` 是事件类型，`data` 是 JSON `{event_id, seq, type, actor: {kind, id}, at, commission_id, causation_id, payload, trust, stage}`，`stage` 是舞台映射（映射不上为 `null`，形状同下）。空闲时每 `KEEPALIVE_SECONDS` 发一行注释 `: keepalive`；距上次认证成功超过 `KEEPALIVE_SECONDS` 就重新认证（空闲时在注释之后，事件不断时在推下一条之前），认证失败或主人变了就结束流。并发提交造成的 seq 缺号最多等 `v1.events.stream_gap_grace_seconds` 再越过。开流与关流登记在线状态 |
| `GET /v2/overview` | 今天的概览：`{"today": [...], "waiting": [...], "in_progress": [...], "notifications": [...], "unavailable": [...]}`。每项 `{id, kind, title, ref, due_at?}`（第二版里等主人定的那项，能等时 `due_at` 是 `wait_until`，否则是提出的时刻）；某块取不到时那块给空列表并把块名列进 `unavailable`（全都取到时没有这个键），其余块照常 |
| `GET /v2/stage?after_seq=` | 舞台事件：`{"events": [...], "last_seq": n}`，`events` 按 seq 升序，每条 `{actor: {kind, id}, action, commission_id, at, event_ref, waiting_for_owner}`，`action` 是主人语言的一句话。不带 `after_seq`（或给空值）给最近 `v1.events.stage_recent` 条；带了给它之后的全部。`last_seq` 是读取时的日志头，下次从它起读。`after_seq` 不是合法整数 400 |

三条接口都要登录：没有登录（测试时没带 `X-Test-Owner`）401（`unauthenticated`）；`v1.enabled` 关着时 404。三条都只看调用者自己的事件。机制见[事件骨干与委托](events-and-commission.md)。

### 通知（L11）

实现在 `server/api/v2/notifications.py`。写只经命令总线（`notify.update_settings`）；请求体按严格模型解析。设计与行为见[通知](notify.md)。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v2/notifications?after=&limit=&unread=` | 通知列表（查询 `notify.list`），新的在前：`items`（每项 `notification_id, kind, urgency, title, body, ref, state, reason, read, merged_count, at`）、`next_after`（下一页游标，翻完为 `null`）；另带 `settings`（同 `GET /v2/notifications/settings`）、`remaining_today`、`email_available`。`limit` 1–200，缺省 50 |
| `GET /v2/notifications/settings` | `{brief_time, quiet_start, quiet_end, daily_limit, email_enabled, self_message_enabled, email_available, self_message_available, remaining_today}` |
| `PUT /v2/notifications/settings` | 请求体是前六项里要改的那几项（`HH:MM`、`daily_limit` 0–20）。成功 200：`GET` 的形状加 `undo: {undo_id, expires_at}`。格式不对、越界、多余字段、一项都没给 422（`invalid_settings` 或 `nothing_to_change`）；没连飞书却要打开 409 `self_message_unavailable` |

## 第一版 /v2：主人与账号

代码 `server/api/v2/owner.py`。所有请求体拒绝多余字段（`400`）。要写 cookie 的接口在没配 `public_url` 时回 `503`。错误体同[错误](#错误)一节。登录成功的响应体都是 `{"owner_id": "own_…"}`，带 `Cache-Control: no-store`，并写会话 cookie `xp_session`（HttpOnly、SameSite=Lax、Path=/，https 时 Secure，有效期同会话）。需要登录的接口认 `xp_session`（cookie 写请求要 `X-Requested-By: xuanpu`，否则 `403 csrf_rejected`），认不出 `401`。

| 方法与路径 | 请求体 / 参数 | 响应 |
| --- | --- | --- |
| `POST /v2/auth/signup` | `{email, password, display_name?, locale?, timezone?, setup_token?}` | 带有效 `setup`/`invite` 令牌：`201` 建主人并登录，写 `xp_session`；否则 `202 {"status":"verification_sent"}`（含邮箱已被占用，不透露）。`403 signup_closed`、`400`（邮箱或口令不合格、令牌无效或不是给这个邮箱的）、`429`（同 IP 每小时超 10 次） |
| `POST /v2/auth/verify-email` | `{token}` | `200` 建主人并登录，写 `xp_session`；链接无效或过期 `400` |
| `POST /v2/auth/login` | `{email, password}` | `200` 写 `xp_session`；失败一律 `401`「邮箱或口令不正确」（连续 5 次错锁 15 分钟） |
| `POST /v2/auth/logout` | 无 | `204`，删本会话并清 `xp_session`；没会话也 `204` |
| `POST /v2/auth/password/forgot` | `{email}` | 总是 `202 {"status":"sent_if_registered"}`，邮箱认不认识、有没有被限速都一样。限速：同 IP 每小时 10 次、同邮箱每小时 3 次（进程内存计数，按直连地址），超了静默不发信 |
| `POST /v2/auth/password/reset` | `{token, password}` | `200 {"ok":true}`，该主人全部会话失效；链接无效 `400` |
| `GET /v2/auth/oauth/{provider}/start` | `provider` 是 `google` 或 `feishu`；查询 `intent=login\|link`（默认 `login`，`link` 要先登录）、`return_to`（仅站内路径） | `302` 到授权页，写 `xp_oauth`（值即 `state`，HttpOnly，10 分钟）；该登录方式没配置 `404`。**不收 `setup_token`**（令牌不进网址） |
| `POST /v2/auth/oauth/{provider}/start` | JSON `{intent?, return_to?, setup_token?}`（`intent` 默认 `login`；`setup_token` 是邀请或设置令牌，新人经 OAuth 注册要用）；带着 `xp_session` 的写请求要过防跨站检查（`X-Requested-By: xuanpu`） | `200 {"location": 授权页地址}` 并写 `xp_oauth`（同 GET）；`intent=link` 没登录 `401`；没配置 `404`。网页的 OAuth 按钮走这条，前端拿到 `location` 后自己跳转 |
| `GET /v2/auth/oauth/{provider}/callback` | 查询 `state`、`code` | 成功 `302` 到 `return_to`，登录时写 `xp_session`；`state` 与 `xp_oauth` 不一致或被拒 `401`；无论成败清 `xp_oauth` |
| `GET /v2/me` | 无 | `{owner_id, email, display_name, locale, timezone, model_configured, login_methods:[{kind,email,verified}], preferences:{skin,tianyan}}` |
| `PUT /v2/me/preferences` | `{skin?, tianyan?, skin_prefs?}` | `{"preferences":{…}}`（`skin_prefs` 非空时随 `preferences.skin_prefs` 跨设备返回）；命令没办成 `400` |
| `POST /v2/me/export` | 无 | `202 {"export_id"}`；已有进行中的交回那一个的 id |
| `GET /v2/me/export/{export_id}` | `?download=1` 下载 | 状态 JSON；`download=1` 时 `application/zip`（`Content-Disposition: attachment`，`no-store`）；别人的或不存在 `404` |
| `POST /v2/me/delete` | `{email_confirmation}` | `202 {"status":"erasing"}` 并清 `xp_session`；须 10 分钟内登录过、邮箱要对，否则 `400` |

设置里的其余操作（改资料、改口令、摘登录方式、退出其他会话）走 `POST /v2/commands/owner.*`，查询走 `GET /v2/queries/owner.*`。真登录接上后，上面「认证」里的 `X-Test-Owner` 只在 `v1.test_auth` 开着时作为第二顺位凭据，`xp_session` 优先。

## 插件设置（`/v2/plugin-settings*`）

独立插件各自的 Settings 表单（`server/api/v2/plugin_settings.py`，服务在 `server/contexts/connections/application/plugin_settings.py`）。表单由插件登记的 `settings.schema.json` 渲染（形状见 `spec/forms/plugin_settings.v1.schema.json`），敏感字段只进保管库、读取时不回显明文。这五条接口直接调插件设置服务，**不经命令总线**。`locale` 默认 `zh`。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v2/plugin-settings?locale=` | 当前主人全部已登记插件的 Settings 表单：`{"plugins": [...]}` |
| `POST /v2/plugin-settings/{plugin_id}/schema?locale=` | 登记或升级某个插件的 `settings.schema.json`；请求体是 schema 本身，响应是渲染后的表单 |
| `GET /v2/plugin-settings/{plugin_id}?locale=` | 单个插件的 Settings 表单，敏感项不回显明文 |
| `PUT /v2/plugin-settings/{plugin_id}?locale=` | 校验并保存。请求体 `{"values": {...}}`（也收直接给值的对象）；字段校验失败 400，`{"error": {"code", "message", "field_errors": {字段: 原因}}}` |
| `DELETE /v2/plugin-settings/{plugin_id}` | 删除这个插件的设置并清掉保管库里对应的密钥；响应 `{"ok": true, "plugin_id"}` |

## 长期授权（N2，`/v2/grants*`）

`server/api/v2/grants.py`；段 `v2.grants` 不生效（或授权端口被覆盖、本线命令没登记）时交回空路由，`/v2/grants*` 由兜底 404。路由只做翻译：列表与详情走查询 `grants.list`，用到记录走 `grants.uses`，确认、延期、收回以主人本人的作用域经命令总线派 `grants.confirm`、`grants.extend`、`grants.revoke`。

| 方法与路径 | 请求 | 响应 | 错误 |
| --- | --- | --- | --- |
| `GET /v2/grants?state=active\|proposed\|all`（缺省 `all`） | — | `{grants: [GrantView]}` | — |
| `GET /v2/grants/{id}` | — | `GrantView` | 404 `grant_not_found`（含别的主人的号） |
| `POST /v2/grants/{id}/confirm` | — | 命令结果，`data` 是新的 `GrantView` | 404、409 `grant_state_conflict` |
| `POST /v2/grants/{id}/extend` | `{until: "YYYY-MM-DD"}`（主人本地日期，当天 23:59:59 到期） | 同上 | 404、409、400 `grant_invalid`（超过 365 天） |
| `DELETE /v2/grants/{id}` | — | 同上（`state: "revoked"`） | 404、409 |
| `GET /v2/grants/{id}/uses?limit=50`（1–200） | — | `{uses: [{at, decision_id, action, counterparty_ids}]}`，新的在前 | 404 |

`GrantView`：`{id, state, summary, effect, actions: [{name, title}], counterparty: [{kind, ref, label}], conditions: [{kind, params, text}], until, schedule: {kind, at, day, brief, on}|null, created_at, confirmed_at|null, revoked_at|null, uses_count}`，时间都是 UTC ISO 串。

## 久不回（N3，`/v2/silence/settings`）

`server/api/v2/silence.py`；段 `v2.silence` 不生效（或本线命令没登记）时交回空路由，由兜底 404。读走查询 `silence.settings`，改以主人本人的作用域经命令总线派 `silence.update_settings`；改了只影响之后的事。

| 方法与路径 | 请求 | 响应 | 错误 |
| --- | --- | --- | --- |
| `GET /v2/silence/settings` | — | `{enabled, hours, updated_at}`（从没改过时 `updated_at: null`、`hours` 取 `v2.silence.default_hours`） | — |
| `PUT /v2/silence/settings` | `{enabled?: bool, hours?: int}` | 命令结果，`data` 是 `{enabled, hours, updated_at, pending_with_wait}`（此刻还在等、会照原来说好的时间办的件数） | 400 `invalid_request`（`hours` 不在 1–168） |

拦下一件在等的事走通用命令 `POST /v2/commands/silence.hold`（`{decision_id, reason}`）；在等的列表走 `GET /v2/queries/silence.watches?state=waiting|all`。

## 第二版接口（第 3 波）

第二版（`v2.enabled`）各线新加的路由；段不生效时一律 404，第一版的形状不受影响。

### 对外发送与邀请（N1）

实现在 `server/api/v2/outbound.py`，只在第二版对外段生效时（`v1.enabled`、`v2.enabled`、`v2.outbound.enabled` 都开）挂上，否则一律 404。改东西经命令总线 `dispatch`，列表经 `query`，单份拟稿经 `OutboundApi` 只读；视图里没有任何地址。设计见[对外发送与邀请](outbound.md)。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v2/outbound/drafts?state=&limit=` | 拟稿列表（查询 `outbound.drafts`），新建的在前：`{"drafts": [DraftView]}`，`DraftView` 是 `{id, version, channel, to: [{contact_id, name}], cc, subject, body, state, decision_id, wait_until, on_silence, sign_as, created_at, updated_at, trust, edited_by}`。`state` 是 `draft`、`pending`、`sent`、`failed`、`discarded`、`all`（缺省），`limit` 1–200（缺省 50），不合法 400 |
| `GET /v2/outbound/drafts/{id}` | 一份 `DraftView`；没有或别的主人的 404（`draft_not_found`） |
| `PUT /v2/outbound/drafts/{id}` | 改稿，请求体 `{expected_version, to?, cc?, subject?, body?}`（`to`、`cc` 是联系人号列表；多余字段或类型不对 400），转命令 `outbound.edit_draft`，响应是 `CommandResult`（`data{draft_id, version, state}`，带撤回句柄）；版本不符、已发、已丢 409（`draft_conflict`），没有 404 |
| `GET /v2/outbound/invitations?state=` | 收到的邀请（查询 `outbound.invitations`；距上次读主日历超过 `v2.outbound.invitation_refresh_minutes` 分钟先读一次），开始早的在前：`{"invitations": [{id, source_id, title, start, end, organizer: {contact_id, name}, my_response, decision_id, answered_basis}]}`；`state` 是 `needs_action`、`answered`、`all`（缺省）；`title` 是外来内容的 ≤ 200 字摘要，认不出的组织者 `contact_id` 为 `null` |
| `GET /v2/outbound/sent?limit=` | 已发出的记录（查询 `outbound.sent`），新的在前：`{"sent": [{id, draft_id, channel, to: [名字], sent_at, basis, grant_id, signed_as, receipt_ref}]}`；只读，没有撤回入口 |

发送、回邀请、撤回邀请、丢稿走 `POST /v2/commands/outbound.send_mail`、`outbound.send_message`、`outbound.send_invite`、`outbound.respond_invite`、`outbound.cancel_invite`、`outbound.discard_draft`（见下节）；对外与承诺的这几条先经 `facts` 钩子，拟稿或邀请不存在、不在可发可回的状态、管家不带拟稿号直接发、非主人撤回邀请都在过闸前化成 `ok=false` 与一句理由。

### 查证（N4）

实现在 `server/api/v2/inquiries.py`，只在查证段生效时（`v1.enabled`、`v2.enabled`、`v2.inquiry.enabled` 都开）挂上，否则一律 404。两条都经查询 `inquiry.list`；设计见[管家](butler.md)的「扩展 `inquiry`」。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v2/inquiries?state=&limit=` | `{"inquiries": [InquiryView]}`，最新开的在前；`state` 是 `open`（含在跑的）、`resolved`（含失败、取消）、`shelved`、`all`（缺省），`limit` 1–50（缺省 50）。`InquiryView` 是 `{id, question, kind, urgency, state, findings: [{text, provenance: "pending", assertion_id, sources: [{title, url, fetched_at}]}], agreeing_sources, searches_used, max_searches, opened_at, resolved_at, next_check_at, commission_id, watch}`，`watch` 是盯着的 `{until, checks, changes, rule}`（一次性的为 `null`；契约稿第 13.1 节之外加的一个键） |
| `GET /v2/inquiries/{id}` | 一件 `InquiryView`；没有或别的主人的 404 `inquiry_not_found` |

开查证、取消走 `POST /v2/commands/inquiry.open`、`inquiry.cancel`（「更多 · 事项」一栏的表单；取消只许主人本人）。

### 会诊（N7，`/v2/workshop/consults/{id}`）

`server/api/v2/workshop.py`；段 `v2.research` 不生效时不登记这条路由，由兜底 404。只读，经组合根里的 `ConsultViews`（工坊外壳）以主人的作用域查；别的主人的、没有的一样 404。会诊由管家的规划工具 `consult_artisans` 发起（没有 HTTP 入口，契约稿第 13.2 节「派谁由管家定」）；每件参与派工都能用第一版的 `workshop.cancel_job` 表单取消。

| 方法与路径 | 请求 | 响应 | 错误 |
| --- | --- | --- | --- |
| `GET /v2/workshop/consults/{id}` | — | `{consult_id, question, state, artisan_ids, conclusion, agreements, disagreements, artifact_ids}` | 404 `consult_not_found` |

`state` 是 `running`（含比对中）、`concluded`、`failed`、`cancelled`；`conclusion` 由代码拼（有分歧时以「几位匠人有 K 处分歧，要你来定。」开头，≤1000 字），没出结论时 `null`；`agreements`、`disagreements` 是比对报告「一致的」「分歧」两节的逐条原文（只有一条「无」时为空表）；`artifact_ids` 先列比对报告，再列各参与者的成果，主人能一份份打开原文。

### 关系版图（N5）

挂在 `server/api/v2/memory.py`，只在关系版图段生效时（`v1.enabled`、`v2.enabled`、`v2.relation_map.enabled` 都开）登记，否则一律 404。都经查询（`memory.related`、`memory.contradictions`、`memory.semantic_status`）；设计见[记忆账本](memory-ledger.md)的「关系版图（N5）」。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v2/memory/related?entity_id=\|q=&hops=2&limit=20` | `{"relations": [RelationView], "semantic": "vector"\|"text"}`；`entity_id` 与 `q` 恰好给一个，否则 400；`hops` 1–3、`limit` 1–100。`RelationView` 是 `{subject_id, subject_name, predicate, predicate_text, object_id, object_name, assertion_ids, provenance, hops, label: {trust}, relation_id}`，`relation_id` 只在一跳时给（`memory.unlink` 用），多跳为 `null`；按 `hops` 升序、断言数降序。`semantic` 是此刻语义检索用的方式 |
| `GET /v2/memory/contradictions?subject=&state=open\|resolved\|all` | `{"contradictions": [ContradictionView]}`：`{id, subject_id, subject_name, predicate, predicate_text, assertion_ids, values, found_at, state, kept_assertion_id, label: {trust}, assertions: [{id, value, provenance, recorded_at}]}`；`subject` 是实体 id 或名字 |
| `GET /v2/memory/semantic` | `{mode, reason, model, eligible, indexed, max_rows}`：`reason` 是 `ready`、`building`、`unavailable`（没配 OpenAI 或这把密钥用不了向量模型）、`budget`（快到月上限）、`full`（满了，退回文字检索）、`near_full`（合格断言到上限的九成）或 `off` |

连上、断开、处理矛盾走 `POST /v2/commands/memory.link`、`memory.unlink`、`memory.resolve_contradiction`（「更多 · 人与关系」一栏的表单；断开与处理矛盾只许主人本人，别的主人的 id 404）。


### 浏览器推送（N6，`/v2/push/*`）

实现在 `server/api/v2/push.py`，只在推送生效时（`v1.enabled`、`v2.enabled`、`v2.push.enabled` 都开，且有 VAPID 联系地址：`v2.push.vapid_subject` 或 `https` 的 `server.public_url`）挂上，否则一律 404。订阅的登记与回执不经命令总线（设备登记与度量记录）；删订阅经命令 `notify.remove_push_subscription`（只许主人本人）。设计见[通知](notify.md)的「推送渠道」。

| 方法与路径 | 请求 | 响应 | 错误 |
| --- | --- | --- | --- |
| `GET /v2/push/key` | — | `{public_key, enabled}`：浏览器订阅用的 `applicationServerKey`（未压缩 P-256 点的 base64url），`enabled` 是主人的 `push_enabled` | 404（钥匙还没就绪） |
| `GET /v2/push/subscriptions` | — | `{subscriptions: [{id, endpoint_host, ua_hint, created_at, last_ok_at}]}`（查询 `notify.push_subscriptions`；不含 endpoint 全文与钥匙） | — |
| `POST /v2/push/subscriptions` | `{endpoint, keys: {p256dh, auth}, ua_hint?}` | 新登记 201 `{id}`；同一 endpoint 再来 200 同一 `id` | 400 `push_endpoint_invalid`（非 https、非 443 端口、不是认得的推送服务、解析到内网地址、钥匙长度不对、格式不对） |
| `DELETE /v2/push/subscriptions/{id}` | — | 204 | 404（没有，或别的主人的） |
| `POST /v2/push/receipts` | `{d: 投递号, s: 订阅号}` | 204；同一 `(d, s)` 再来仍 204、不改第一次的 `received_at` | 401 未登录；404 不是本主人的投递或订阅；400 格式不对 |
| `GET /v2/push/sw.js` | — | `web/static/v1/sw.js` 原样，头 `Service-Worker-Allowed: /`、`Content-Type: text/javascript; charset=utf-8`、`Cache-Control: no-cache`；不要登录 | — |

推送生效时，通知设置（`GET /v2/notifications/settings` 与 `PUT` 的响应、`GET /v2/notifications` 的 `settings`）另加三个键：`push_enabled`、`push_available`（服务端钥匙就绪）、`push_devices`（本主人登记的台数）；`PUT` 另收 `push_enabled`。不生效时这三个键不出现，`PUT` 带 `push_enabled` 照第一版按多余字段 422。

## 第三版接口（第 4 波，`v3.enabled`）

第三版（`v1.enabled and v2.enabled and v3.enabled`）的接口都在 `/v2/` 下，按各段（`v3.<segment>.enabled`）生效，段关着时一律 404；第三版总开关关着时第一、二版的接口与响应形状逐字不变。本节由 W4-0 按[W4-0 契约稿](../superpowers/specs/2026-12-06-w4-0-contracts.md)第 3.3 与 12.1 节预先登记，各路由真实现分属 O1–O3、M1–M2、E1–E2。

### 组织切换、隔间请求头与 `/v2/me` 扩展（W4-0，已落地）

实现在 `server/api/v2/deps.py` 与 `server/api/v2/owner.py`。第三版总开关关着时，服务端完全忽略下述两个请求头，`GET /v2/me` 响应形状与第一版逐字相同。

- `X-Xuanpu-Owner`：个人主人显式切换到自己管理的组织玄圃（`org_owner_id`）。此时不得再带 `realm:*` 的 `X-Xuanpu-Compartment`（否则 400 `invalid_request`）；经 `OrgAdminVerifier` 核验不是该组织唯一管理员回 403 `not_org_admin`，通过后签发 `Scope(owner_id=org_owner_id, compartment=private, actor=Actor("owner", person_owner_id))`。
- `X-Xuanpu-Compartment`：个人主人进入指定隔间（`private` 或 `realm:<realm_id>`）。写请求（`POST`/`PUT`/`PATCH`/`DELETE`）传 `write=True`、读请求传 `write=False` 经 `CompartmentAccess.can_enter` 核验；已退出或不允许进入的隔间回 403 `compartment_closed`。
- `GET /v2/me`：第三版生效时额外返回三个键：`kind`（`"person"` 或 `"organization"`）、`actor_owner_id`（切到组织时为管理员个人 `owner_id`，个人视角下等于 `owner_id`）、`managed_organizations`（`[{org_owner_id, display_name, binding_id}]`，由 `OrgAdminVerifier.list_managed` 提供，未接 O2 时为 `[]`）。

### 互联（O1，`v3.federation`）

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v2/federation/identity` | 返回本玄圃公开 `PeerNode`（供互联握手核对公钥） |
| `POST /v2/federation/inbox` | 接收签名 `FederationEnvelope`（Ed25519 公钥验签鉴权，不走会话 Cookie），返回 `202 {"accepted": true, "envelope_id": "..."}` |
| `POST /v2/federation/invites` | 组织管理员签发成员邀请 `OrgInvite` |
| `POST /v2/federation/invites/accept` | 个人主人接受组织邀请，建立互联绑定与组织隔间 |
| `GET /v2/federation/bindings` | 查看本主人（或组织）的互联绑定列表 |
| `POST /v2/federation/bindings/{binding_id}/leave` | 退出组织互联绑定 |

### 组织、席位、目标与交办（O2，`v3.organization`）

| 方法与路径 | 说明 |
| --- | --- |
| `POST /v2/organizations` | 创建组织玄圃（创建者成为唯一管理员） |
| `GET /v2/organizations` | 列出当前个人主人管理的组织玄圃 |
| `GET /v2/organizations/seats` | 组织作用域下查看席位列表 |
| `POST /v2/organizations/seats` | 组织作用域下新建或更新席位 |
| `POST /v2/organizations/seats/{seat_id}/handover` | 组织作用域下交接席位负责方（保留历史记录） |
| `GET /v2/organizations/goals` | 组织作用域下查看组织目标列表 |
| `POST /v2/organizations/goals` | 组织作用域下新建或更新组织目标（同时生效 ≤ 5 条，超限 429 `quota_exceeded`） |
| `DELETE /v2/organizations/goals/{goal_id}` | 组织作用域下停用一条组织目标 |
| `GET /v2/organizations/assignments` | 组织作用域下查看派到席位的交办列表 |
| `POST /v2/organizations/assignments` | 组织作用域下手动派活到指定席位 |

### 隔间与成员视角（O3，`v3.compartments`）

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v2/compartments` | 列出个人主人的隔间列表（私人与已加入的组织/企业账号隔间） |
| `POST /v2/compartments/{realm_id}/exit` | 退出指定组织隔间并清理组织缓存（保留本人笔记） |
| `GET /v2/compartments/{realm_id}/goals` | 查看该组织隔间内与本人所坐席位相关的组织目标 |

### 官方市场与插件宿主（M1、M2，`v3.market`、`v3.plugin_host`）

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v2/market/items` | 搜索官方市场插件目录 |
| `POST /v2/market/inspect` | 对上传或指定的插件归档做清单校验、签名验签与风险预检 |
| `POST /v2/market/install` | 安装官方或经确认风险的第三方插件（非官方需带 `risk_accepted`） |
| `GET /v2/plugins` | 列出本主人已安装的插件 |
| `POST /v2/plugins/{plugin_id}/toggle` | 启用或停用本主人的指定插件 |
| `POST /v2/plugins/{plugin_id}/rollback` | 将指定插件一键退回上一版本 |
| `DELETE /v2/plugins/{plugin_id}` | 卸载指定插件（查询参数 `?data_action=keep\|export\|delete`） |
| `GET /v2/plugins/ui` | 返回本主人已启用且含前端槽位/皮肤的描述符（`sandbox_iframe` 挂载） |
| `GET /v2/plugins/ui/{plugin_id}/assets/{asset_path:path}` | 按主人授权托管沙盒皮肤/前端插件静态资源，强制 `Content-Security-Policy`（不含 `allow-same-origin`）与 `nosniff` |

### 进化与纠偏学习（E1、E2，`v3.evolution`、`v3.learning`）

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v2/evolution/proposals` | 查看管家提议的新本事（技能/匠人）列表 |
| `POST /v2/evolution/proposals/{proposal_id}/approve` | 主人本人批准启用提议的新本事 |
| `POST /v2/evolution/proposals/{proposal_id}/reject` | 主人本人拒绝提议的新本事 |
| `POST /v2/evolution/capabilities/{plugin_id}/rollback` | 主人本人将自造技能或匠人一键退回上一版 |
| `POST /v2/evolution/shares/preview` | 对选定对话消息生成脱敏后的分享预览 |
| `POST /v2/evolution/shares/confirm` | 主人本人确认将脱敏预览分享为评测轨迹 |
| `GET /v2/learning/insights` | 查看纠偏学到的偏好断言列表与不含内容的本机改进计数 |

### 第三版错误码

| 状态码 | `code` | 含义 | 来源 / 归属 |
| --- | --- | --- | --- |
| 403 | `not_org_admin` | 当前个人主人不是该组织玄圃的现任唯一管理员 | `server/kernel/scope.py`（W4-0 已落地） |
| 403 | `compartment_closed` | 目标隔间不存在、已退出或当前操作不允许进入 | `server/kernel/scope.py`（W4-0 已落地） |
| 401 | `federation_signature_invalid` | 互联信封或邀请的 Ed25519 签名验证失败 | `server/kernel/federation/ports.py`（W4-0 已落地） |
| 401 | `federation_replay` | 互联信封时间戳超出重放窗口或 `nonce` 已收过 | `server/kernel/federation/ports.py`（W4-0 已落地） |
| 403 | `invite_expired` | 组织邀请已过期或不由本组织签发 | `server/kernel/federation/ports.py`（W4-0 已落地） |
| 403 | `binding_inactive` | 互联绑定不存在、已退出或发信人公钥不匹配 | `server/kernel/federation/ports.py`（W4-0 已落地） |
| 400 | `plugin_signature_invalid` | 插件归档签名与内容或官方可信根不符 | `server/kernel/plugins/ports.py`（W4-0 已落地） |
| 403 | `plugin_risk_not_accepted` | 安装市场之外的插件时未显式确认风险 | `server/kernel/plugins/ports.py`（W4-0 已落地） |
| 401 / 403 / 400 | `replay_detected`、`invite_consumed`、`plugin_unsafe`、`signature_tampered`、`risk_acceptance_required` | 预留给 O1、M1、M2 细化互联重放、邀请已用尽及插件静态安全/风险确认的子错误码 | O1、M1、M2 预留 |
| 503 / 502 | `browser_runtime_missing`、`plugin_worker_error`、`connector_worker_unavailable` | 进程外浏览器缺少 Playwright 运行环境、沙盒 worker 超时/崩溃或进程外连接器不可用 | `server/kernel/plugins/workers/`（M2 已落地） |
