# 账号体系（活文档）

> 本文描述现有代码：账号由管理员开通、按租户归属。这与 [ADR 0030](../decisions/0030-owner-compartments-and-accounts.md) 第 4 条和[产品目标](../product.md)（个人账号由本人建立，不需要谁开通）相反，差距见[产品差距](../product-gap.md#0-定位属于个人企业是另一个玄圃)。~~为什么这么定见 ADR 0030~~（已删除：0030 不支持管理员开通）；登录会话与 cookie 的通用规则见 [HTTP 接口 · 浏览器登录](http-api.md#浏览器登录)；怎么用见[玄圃账号](../guides/accounts.md)。

## 现状

玄圃账号就是平台用户（`UserRecord`，`usr_…`，按租户）。会话、审计、用量、组织、停用流水线都只认它。挂在账号上的登录方式：

| 登录方式 | 怎么来的 | 能否自动建账号 |
| --- | --- | --- |
| 用户名口令（本文） | 管理员开通或补发设置链接，员工自己设口令 | 否：账号由管理员开通 |
| 飞书 | `GET /v1/auth/feishu/login`（~~ADR 0010~~ ADR 0030 第 7 条） | 是：飞书应用可用范围内首次登录建普通成员 |
| 企业微信 | 企业连接的 OAuth（[企业连接](connections.md)） | 否：只认已映射的员工 |

各种登录方式成功后签发的是同一种服务端登录会话；停用员工、退出、过期规则相同。尚未实现：二次验证、邮箱与手机号、Google / GitHub / 通用 OIDC 登录、给桌面端与命令行签发令牌。

## 数据

迁移 `0026_local_credential` 建两张表，都以 `(tenant_id, user_id)` 外键指向员工：

| 表 | 内容 | 约束 |
| --- | --- | --- |
| `local_credential` | 规整后的用户名、argon2id 摘要（为空表示待设）、开通与设口令时间、连续失败次数、锁定到期 | 每名员工一条；租户内用户名唯一 |
| `account_token` | 设置链接令牌的 SHA-256、用途 `setup`/`reset`、签发与到期时间、签发者 | 每名员工一条，新签发替换旧的；兑现即删 |

存储经 `IdentityStore.credentials`（`identity.credential_store.CredentialStore`），内存与 Postgres 两个实现对同一套契约测试负责。按令牌查链接与周期清理是仅有的两处不带租户的操作，与登录会话同理。过期链接由身份域每 5 分钟一次的清理删除。

## 规则

**用户名**：去首尾空白、转小写后比较；2–64 个字符，只含 ASCII 字母、数字与 `. _ -`，以字母或数字开头。只用 ASCII，避免同形字符冒充。开通后暂不支持改名。

**口令**：10–128 个字符，不能与用户名相同，不强制字符种类。摘要用 `argon2-cffi` 默认参数的 argon2id；登录时参数过时则重算写回。计算在线程池里进行，全进程同时最多 4 个，排队超过 10 秒返回 `503 runtime_unavailable`。

**设置链接**：`<public_url><identity.login_landing_path>#password_setup=<令牌>`，令牌 32 字节随机数。开通链接 7 天、重置链接 24 小时有效。员工已停用时不能签发，已签发的也兑现不了。兑现时先查链接、算摘要，再在一个原子操作里删链接并写口令，同一条链接并发兑现至多一个成功。兑现、改口令都会作废这名员工的全部登录会话，再签发一个新的。

**登录失败**：用户名不存在、没设口令、口令错、锁定中、员工或租户停用、租户不存在，都返回同一个 `401 unauthenticated`「用户名或口令不正确」。不存在的用户名照样算一次摘要；锁定期内不核对真口令，但仍先算一次摘要（`verify_absent`），耗时与无此人相近。同一账号连续 5 次口令错锁 15 分钟，锁定后计数清零。

**防跨站**：口令登录、查看与兑现设置链接不需要凭据，但和 cookie 写请求一样，要求 `X-Requested-By: xuanpu`，带了 `Origin` 的必须等于 `public_url`；否则 `403 csrf_rejected`。没有配置 `public_url` 时这几个接口与开通接口都返回 `400`，`GET /v1/auth/methods` 的 `password` 为 `false`。

**第一名管理员**：平台管理员签发一把租户管理员 API key，用它调 `POST /v1/users` 开通一名 `tenant_admin`；管理员设好口令后吊销这把 key。整个过程没有专门的后门接口。

## 审计与指标

| 审计 `kind` | 何时 | `data` |
| --- | --- | --- |
| `user_created` | 开通账号 | `provider: password`、`username`、`display_name`、`role` |
| `username_assigned` | 给已有员工（如飞书来的）开通用户名 | `username` |
| `password_link_issued` | 签发设置链接 | `purpose`、`expires_at` |
| `password_set` | 兑现设置链接 | `purpose` |
| `password_changed` | 员工改口令 | 无 |
| `login_succeeded` | 登录成功（含兑现与改口令后的重新登录） | `provider: password` |
| `login_failed` | 认出了员工的失败（匿名失败不写） | `provider: password`、`reason`：`bad_password`、`locked_now`、`locked`、`user_disabled` |

指标 `xuanpu_password_logins_total{result}`：`succeeded`、`rejected`、`locked`（锁定期内被拒）。

## 控制台

- 登录栏：用户名口令表单与「用飞书登录」并列，只在同源页面显示；`?tenant=` 决定登录哪个租户，省略时用 `identity.default_tenant`。极简入口页提供「用户名登录」链接，回到旧页登录后按 `/v1/me` 的 `entry` 跳回。
- 打开设置链接：脚本先从地址栏抹掉令牌，再查看链接、显示用户名，输入两次新口令后设置并登录。
- 员工页（管理员）：开通账号表单，每行「设置链接」。没有用户名的员工会先提示输入用户名。链接只在管理员页面上显示一次。
- 已登录员工可以「改口令」。

## 第一版：主人与账号（/v2）

> 设计见 [L1 设计稿](../superpowers/specs/2026-11-30-v1-l01-owner.md)；上面是旧的按租户的员工账号，这里是第一版按主人的账号，两套并存，`/v1` 行为不变。代码在 `server/kernel/owner/`，接线在 `server/composition/owner.py`，接口见 [HTTP 接口 · 第一版 /v2：主人与账号](http-api.md#第一版-v2主人与账号)。

**目录。** `OwnerDirectory` 协议有内存、SQLite、Postgres 三份实现（`directory_memory/sqlite/postgres.py`，同一套契约套件 `tests/contracts/owner_suite.py`；`directory_opening.py` 按 `v1.core.backend` 打开）。迁移集合 `owner` 七张表：`xp_owners`（主人、类型 `kind`：`person` 个人或 `organization` 组织玄圃，三份实现都读出这一列；状态 `active`/`erasing`/已注销）、`xp_owner_logins`（登录方式：`password`/`google`/`feishu`，`(kind, subject)` 唯一，含口令摘要、失败次数、锁定到期）、`xp_owner_sessions`（只存 `login_token_hash`）、`xp_owner_tokens`（一次性令牌，带 `payload`）、`xp_owner_oauth_attempts`、`xp_owner_legacy_links`（旧员工到主人的对应）、`xp_owner_erasure_progress`（注销进度）。主人 id 是 `own_` + ULID。`create_organization(owner_id, now=...)` 建组织主人：`active`、无登录方式与会话（组织玄圃不另开口令账号，ADR 0030 第 4 条）；影子租户由调用方另建。资料文档（`owner.profile`）只有组织资料写 `kind: organization`，个人资料正文不带 `kind` 键，读时缺这个键即为个人。

**会话与 cookie。** 登录签发 `xp_session`：HttpOnly、SameSite=Lax、Path=/，`public_url` 是 https 时 Secure；库里只存令牌摘要；有效 30 天不滑动（`session_ttl_days`）。cookie 认证的写请求过 `check_cookie_request`（要 `X-Requested-By: xuanpu`，带 `Origin` 的须等于 `public_url`，否则 `403 csrf_rejected`）。同名 cookie 出现多个按无效。没配 `public_url` 不认 cookie。注销、改口令、退出其他会话后旧 cookie 立即 401。

**注册与验证。** 邮箱先 `normalize_email`（去空白转小写，无 `@` 或超 254 字符 400）。不带令牌的注册只发验证邮件（24 小时），回 `202`：待注册的资料（口令摘要、名字、语言、时区）放在 `verify_email` 令牌的 `payload` 里，**兑现验证链接时才建主人**，所以没人能抢注别人的邮箱，也不留半个主人；已占用的邮箱照样回 `202`，改发「你已有账号」的找回信。带有效 `setup`（24 小时）或 `invite`（7 天）令牌的注册直接建主人并登录（`setup_token` 字段认两种令牌；邀请指定了邮箱的只有该邮箱能用）。`signup=open` 不要令牌，`invite`/`closed` 无令牌 `403 signup_closed`。同一 IP 每小时至多 10 次注册（超了 429）。**邮箱绑定的邀请只能走邮箱口令注册**：飞书不给邮箱，不能用来兑现这类邀请（只有不绑邮箱的邀请与设置令牌能配合 OAuth `start` 的 `setup_token`）。一次性令牌兑现即删，并发兑现只有一次成功。找回口令：`forgot` 总是 202、不透露邮箱是否存在，且限速（同 IP 每小时 10 次、同邮箱每小时 3 次，进程内存计数，超了静默不发信、只记不含邮箱的 INFO），重置令牌 1 小时、同一主人旧的作废，兑现后全部会话失效。口令 argon2id，10–128 个字符。

**锁定。** 登录失败统一 `401`「邮箱或口令不正确」；连续 5 次锁 15 分钟，锁定期内不核对真口令。查到登录方式之后、记失败或清计数之前那一行被注销工作者删掉（注销与登录赛跑，口令摘要要算一阵，实际很容易撞上），也按同一句 `401` 答，不漏出「登录方式不存在」的 404。

**Google 与飞书。** `GET /v2/auth/oauth/{provider}/start`（普通登录或挂上，只收 `intent`、`return_to`）与 `POST …/start`（JSON 体 `{intent?, return_to?, setup_token?}`，回 `200 {"location"}`；新人凭邀请或设置令牌注册只能走 POST，令牌不进网址、不落访问日志；带 `xp_session` 的写请求过防跨站检查）都记一次尝试（10 分钟，含 PKCE 校验码、`intent=login|link`、`return_to`），302 到授权页，并写 `xp_oauth` cookie（值即 `state`，HttpOnly、10 分钟）；回调时 cookie 须与查询里的 `state` 一致，否则 401（防登录伪造）。`return_to` 只收以单个 `/` 开头的站内路径，否则改成 `/`。Google 用 OIDC（验 `id_token`）。**不自动合并**：第三方登录的邮箱即使与已有主人相同也不挂上，要挂只能 `intent=link`（先登录）。新人经 OAuth 注册同样受 `signup` 约束，POST 的 `start` 可带可选 `setup_token`。

**作用域签发。** `/v2` 的 `require_scope`（`server/api/v2/deps.py`）按顺序认：1) `xp_session` cookie；2) `v1.test_auth` 开着时的 `X-Test-Owner`（只给测试，须本机监听）；3) `accept_legacy_session` 开着时的旧登录 cookie；都没有 401。认出主人后经 `ScopeIssuer.owner`（`DirectoryScopeIssuer`，主人不在 `active` 抛 `OwnerInactive` 按 401）签发作用域，Scope 只经签发器签发。系统作用域 `ScopeIssuer.system` 按 `actor_id` 计数（`issued_counts()`）并记 DEBUG 日志。注销流水线用内部的 `erasure_scope`，只在主人 `erasing` 时可用。第三版契约（W4-0）给签发器加了两样，眼下还没有调用方：`owner`、`system` 可带 `compartment`（缺省私人隔间，与第一版相同；`realm` 隔间只签给个人主人，组织主人要进抛 `invalid_request`），以及 `org_admin(admin, org)`——经构造时注入的 `OrgAdminVerifier` 核验后签发 `Scope(org, private, Actor("owner", admin))`，没注入核验端口或核验不认一律抛 403 `not_org_admin`。隔间准入 `CompartmentAccess` 由调用方先核，签发器不核。当前会话经 `ContextVar`（`session_context.current_session`）交给命令处理函数；不在登录请求里（如管家调用）时 `owner.sign_out_others`、`owner.change_password`、`owner.delete_account` 回 `ok=false`「只能在登录的页面上操作」；另外 `owner.change_password`、`owner.remove_login_method`、`owner.sign_out_others`、`owner.delete_account` 四条账号安全命令要求执行者是主人本人且来源是 `owner_said`，管家的作用域即使带着当前会话也回 `ok=false`。

**影子租户。** 每位主人在旧控制面有一行 `Tenant(tenant_id=owner_id, name="personal")`（`shadow_tenant.py`，用 `ControlPlaneStore.create_tenant`），因为密钥表对租户表有外键。先建租户再写目录，目录写失败就按三步顺序删租户再抛错。

**导出与注销。** `server/kernel/export_runner.py::ExportRunner`（工作者 `owner.export`）。导出：`owner.request_export` 在一个事务里建 `owner.export` 文档（`queued`）并发 `ExportRequested`；依次调每个 `Exportable.export`，任何一个失败就标 `failed` 并点名，不存半截包；成功存 zip 到对象存储。包格式 `manifest.json` + `events.jsonl` + `<name>/*.jsonl` + `files/`；包在内存里打（遗留问题）。同一主人已有 `queued`/`running` 的导出时交回那一个；开始新导出前先删旧 `ready` 包。包保留 `export_retention_days`（默认 7）天，过期删包、标 `expired`。注销：`owner.delete_account`（须 10 分钟内登录过，再输一遍邮箱）把主人置 `erasing`、删全部会话；工作者按「旧数据（`LegacyImportable.erase_legacy`）→ 各 `Exportable.erase`（owner 排最后）→ 影子租户」逐步做，影子租户内部三步：`ControlPlaneStore.erase_tenant_data` → `IdentityStore.erase_tenant` → `ControlPlaneStore.erase_tenant`。每步做完记进 `xp_owner_erasure_progress`，失败的那步下一轮重试，已完成的不重做，主人保持 `erasing`、会话不会复活；全做完后，墓碑前再把每个 `Exportable.erase` 扫一遍（幂等、不记步骤，清掉记录的步骤做完之后才落下的迟到写入），任何一个失败本轮不立墓碑；然后 `tombstone`。墓碑删光目录里的其余行，**只留旧对应 `xp_owner_legacy_links`**（只含不透明的旧租户与员工 id、不含个人内容），防止下一轮回填把已注销的主人重新建出来；`LegacyBackfill` 对对应指向非 `active` 主人的员工不新建、不导入，`LegacySessions.owner_for` 也认不出。`OwnerExportable.erase` 还会删以这位主人的邮箱为键的一次性令牌。

**旧身份注销。** `legacy_identity.py::LegacyIdentityEraser`（`LegacyImportable`，名字 `identity`）：旧登录方式不搬（`import_legacy` 只报一条备注）；注销主人时 `erase_legacy` 把对应的旧员工停用（`admin`）、显示名改成「已注销」、删全部旧登录会话，再经 `IdentityStore.erase_user_identities` 删掉他在各身份源的外部身份（飞书等绑定），经 `CredentialStore.erase_credential` 删掉本地口令凭据（含用户名）与未兑现的设置链接。员工行只留停用状态与「已注销」的名字（控制面旧数据还按员工标识引用它）；员工行已不在时跳过停用与洗名，其余照删；每一步重做都无副作用。

**旧数据回填。** `legacy.py::LegacyBackfill`，由 `v1.owner.legacy_backfill`（`off`/`dry_run`/`apply`）启动时跑一遍：旧「租户 → 员工」每人一位主人（不是一个租户一位），没有对应的就建（没有登录方式，名字取员工显示名，语言时区取缺省）并记对应，再请各线的 `LegacyImportable.import_legacy` 以主人私人隔间作用域搬数据；已有对应的跳过，所以幂等。每个导入器完成后在主人名下的 `owner.legacy_import` 集合记一份完成文档（id 是导入器名），重跑不重搬。导入器必须幂等：完成文档在导入成功之后才写，两者之间崩溃会让下一轮把同一个导入器再跑一遍。旧租户本身只记一条 INFO「组织玄圃候选」，影子租户一律跳过。`accept_legacy_session` 另管旧会话兼容（`LegacySessions`，只读，不碰旧会话 `last_seen_at`）；桌面接力兑换时顺带签发 `/v2` 会话。

**「更多」→设置。** 七条命令：`owner.update_profile`、`owner.update_preferences`（二者可撤回）、`owner.change_password`（留下当前会话）、`owner.remove_login_method`（至少留一种）、`owner.sign_out_others`、`owner.request_export`、`owner.delete_account`；四条查询：`owner.profile`、`owner.login_methods`、`owner.sessions`、`owner.exports`。表单由 `GET /v2/forms` 给出，手动与对话共用同一条命令总线。

**代员工调用（act-as）。** `Principal.delegated`（`key_id` 与 `user_id` 都有且不是系统调用者）标出代出来的调用者（只是审计标记，没有代码读它做拦截）；`IdentityService.act_as` 成功写审计 `act_as_used`（`key_id`、`user_id`、`key_role`），被拒写 `act_as_refused`（`key_id` 与请求里的员工 id）。保护在签发一侧：`Platform.issue_key` 只许平台管理员授予 `act_as_users`，租户管理员授予抛 `PermissionDeniedError`（契约变更请求 1，红线 2；`tests/server/identity/test_act_as_guard.py` 用成员的私人会话历史守着）。主人的影子租户经 `/v1` 管理入口当作不存在：不能签 key、改状态、改配额，也不出现在租户列表里；不能新建主人 id 形状的租户（`tests/server/test_shadow_tenant_guard.py`）。这道收紧之前由租户管理员签出的代调用 key 仍有效，上线前按[运维手册](../guides/operations.md#租户管理)查出并吊销。

**与设计稿不同的取舍。** 事件模块叫 `events.py`（W0b 的事件发现只导入此名）；邮箱注册兑现验证时才建主人；邀请码走 `setup_token` 字段、OAuth `start` 加 POST 变体、`setup_token` 只在它的请求体里；导出包在内存里打 zip；`public_url` 没配时 `/v2` 不认 cookie（写 cookie 的接口 503）；影子租户用 `create_tenant`、直接用 `owner_id`；不做 `LegacyOwnerLinks` 端口，改由回填逐个调 `LegacyImportable`；OAuth 回调多一个 `xp_oauth` cookie 防登录伪造。
