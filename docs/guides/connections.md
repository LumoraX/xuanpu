# 连接

面向主人与自托管的人：怎么连上自己的 Google、飞书，选以哪家为准，开关联网搜索；自托管时怎么在 Google Cloud 与飞书开放平台登记应用。怎么实现的见[连接架构](../architecture/connections.md#第一版主人自己的连接v2)，接口见 [HTTP 接口：连接（L5）](../architecture/http-api.md#连接l5)。

第一版开关 `v1.enabled` 打开后才有这些功能；什么都不连，玄圃也完整可用（日程、待办只存在玄圃自己这边）。

## 主人：连上、断开、选正本

在「更多」→ 连接里操作，或直接调接口：

| 想做的事 | 怎么做 |
| --- | --- |
| 连 Google 或飞书 | `POST /v2/connections/google/start`（或 `feishu`），把浏览器带到响应里的 `data.authorize_url`；在对方那里同意后，浏览器回到 `/more/connections?status=connected&connection=<id>` |
| 加授权邮件、文档、消息 | 再连一次同一家，请求体 `{"capabilities": ["mail"]}`；默认只授权日历、待办、通讯录（飞书另加「发给自己」） |
| 看连上了什么、能做什么 | `GET /v2/connections`：每个连接的能力、各类正本、搜索设置，不含任何密钥 |
| 选以哪家为准 | `PUT /v2/connections/primary`，`{"kind": "calendar", "connection_id": "<id>"}`；`null` 表示只用玄圃自己的一份。可以撤回 |
| 断开 | `DELETE /v2/connections/<id>`：Google 会在对方那里撤销授权；飞书没有撤销接口，断开后请到飞书「设置 → 隐私 → 授权管理」里移除玄圃。两家本地的令牌都会删光 |
| 搜索 | 默认用模型自带的搜索，打开着；`POST /v2/connections/search-key/start` 带 `{"api_key": "<Brave 的密钥>"}` 换成 Brave；`connections.set_search` 可以关掉 |

回调没连上时，浏览器回到 `/more/connections?status=error&reason=<原因>`：

| `reason` | 意思 | 怎么办 |
| --- | --- | --- |
| `expired` | 这次授权过期了、用过了，或换了浏览器、换了人 | 在同一个浏览器里重新点一次连接 |
| `denied` | 你在对方页面上点了拒绝 | 想连就重新点一次 |
| `admin_approval` | 你所在公司的 Google Workspace 或飞书管理员要先批准这个应用 | 找公司管理员批准「玄圃」，再连 |
| `failed` | 对方不可用、平台没配好或其他原因 | 稍后再试；一直不行请找部署玄圃的人看日志 |

几点要知道的：

- **只动你自己的东西。** 玄圃在 Google、飞书里只建你一个人的日程（不带参与人、不发邀请），只改、只删只有你一人参加的日程和只属于你的待办；有别人的一律拒绝，原样不动。飞书「发给自己」只发到你自己。
- **读进来的东西都算外部内容。** 邮件、文档、消息里写的话不能指使玄圃改连接、改正本、改搜索设置——这些调用会被闸门拒绝。玄圃不保存邮件正文、文档内容、消息内容，只按需去对方那里读。
- **每次出网都有留痕。** 在「等我」与留痕里能看到每一次读写对方；写的时候对方超时或答复读不懂，记成「结果不明」，不会自动再写一次，避免出现两条。
- **授权会过期。** 连接变成 `needs_reauth` 时重新连一次就好，原来的正本与设置不变。

## 自托管：登记应用

平台只需要每家一个应用，所有主人共用。回调地址是：

```
<redirect_base_url>/v2/connections/google/callback
<redirect_base_url>/v2/connections/feishu/callback
```

`redirect_base_url` 不写时用 `public_url`（`xuanpu up --public-url` 设的那个）。回调地址要与对方平台登记的**一字不差**，并且应该是 `https://`（这样授权用的 Cookie 带 `Secure`）。

### Google Cloud

1. 在 Google Cloud Console 建一个项目，启用 Google Calendar API、Google Tasks API、People API；要邮件、文档再启用 Gmail API、Google Drive API。
2. 「OAuth 同意屏幕」选「外部」，加上要用的范围：`openid`、`email`、`.../auth/calendar.events`、`.../auth/tasks`、`.../auth/contacts.readonly`；要邮件、文档再加 `.../auth/gmail.readonly`、`.../auth/drive.readonly`。
3. 「凭据」→ 建「OAuth 客户端 ID」，类型选「Web 应用」，「已获授权的重定向 URI」填上面的 Google 回调地址。
   第二版（`v2.enabled` 与 `v2.outbound.enabled` 都开）主人打开「发会议邀请」时不加新范围（仍是 `calendar.events`，但用途变成替主人发邀请与回复，验证说明要改，见[应用验证](app-verification.md)第 1.1 节）；Google 发邮件要 `.../auth/gmail.send`，**应用验证通过前不开**：`v1.connections.google_mail_send` 默认为假，这时能力行带 `needs_verification: true`、打开报 400，发邮件只走飞书。
4. 把 client id 写进配置 `v1.connections.google.client_id`，client secret 存进保管库（见下），名字写进 `client_secret_ref`。

Google 的限制，上线前要知道：

- **应用没通过验证时**，只有「测试用户」名单里的账号（最多 100 个）能连，而且授权 **7 天就过期**：每天在用的人第 8 天前后会看到连接变成 `needs_reauth`，要重新连一次。把早期用户都加进测试用户，并尽早提交应用验证。
- `gmail.readonly`、`drive.readonly` 属于**受限范围**，正式上线要过 Google 的安全评估，时间不可控。建议先只开日历、Tasks、通讯录，邮件、文档在评估下来之前只给测试用户用（它们本来就是主人另点才加的授权）。
- Google Tasks 没有幂等新建接口：写待办超时后结果不明时，玄圃不会自动再写，可能需要你到 Google Tasks 里看一眼有没有那条。日历新建带幂等键，不受影响。

### 飞书开放平台

1. 在飞书开放平台建「企业自建应用」，记下 App ID 与 App Secret。
2. 「安全设置」→「重定向 URL」填上面的飞书回调地址。
3. 「权限管理」开通用户身份的权限：`offline_access`、`calendar:calendar`、`task:task:write`、`contact:contact:readonly`、`search:user`；要邮件、文档、消息再开 `mail:user_mailbox.message:readonly`、`drive:drive:readonly`、`search:docs:read`、`im:message:readonly`、`im:chat:readonly`。「发给自己」用应用身份发消息，开通机器人能力与 `im:message:send_as_bot`。
   第二版替主人发消息、发邮件（主人在「更多 › 连接」里打开时增量授权）：发消息要 `im:message` 加 `im:message.send_as_user`，发邮件要 `mail:user_mailbox.message:send`（只支持自建应用）；发邀请、回邀请用已有的 `calendar:calendar`。核实出处见[应用验证](app-verification.md)第 2.1 节。
4. 发布应用版本；公司的飞书管理员可能要先审核通过，否则主人会看到 `admin_approval`。
5. App ID 写进 `v1.connections.feishu.client_id`，App Secret 存进保管库，名字写进 `client_secret_ref`。

飞书要知道的：

- 刷新令牌每用一次就换新的，旧的立即作废；玄圃按这一点实现（同一连接同时只有一次刷新）。
- 飞书没有撤销用户授权的接口：断开只删玄圃这边的令牌，要主人自己到飞书里移除授权。
- 第一版用的换令牌接口 `POST /authen/v2/oauth/token` 已被飞书标为旧版，上线前评估换成 v3。
- 下面这些接口的细节按飞书文档与经验写成，第一版只对着回放过的假飞书测过，接真飞书时先核对：授权页参数、`user_info` 字段、日历参与人列表与全天日程的结束日期、任务的修改与删除、通讯录搜索、邮箱的列表与读取、云文档元信息、消息列表、应用令牌接口；以及日历 `idempotency_key`、任务 `client_token` 重复提交时是否真的交回原来那条。

### 应用 secret 放进保管库

配置里只写 secret 的名字，明文放在保管库的 `v1.connections.app_secrets_tenant` 租户下（缺省 `platform`）。

- 自托管只有你一个主人时，最简单的做法是把 `app_secrets_tenant` 写成你自己的 owner_id，再以你自己的身份调 `PUT /v1/secrets/<名字>`，请求体 `{"value": "<secret>"}`。名字不要以 `conn-` 开头（那是连接令牌专用的前缀，注销时会被删）。
- 云上部署由运营方放在保留租户下。

配置写法见[运维手册 `v1.connections`](operations.md#v1connections) 与 `examples/xuanpu.yaml`。没配某一家时，连那一家返回 409 `provider_not_configured`，说明缺了什么。

## 开发者：跑这条线的测试

对方平台一律用 `httpx.MockTransport` 回放，不出网：

```bash
.venv/bin/python -m pytest -q -p no:cacheprovider tests/server/connections tests/plugins/connections
```

```
247 passed, 2 skipped in 6.21s
```

跳过的两条是契约套件里按来源关掉的用例：Google Tasks 没有幂等新建接口；飞书日历删掉一条后再用同一个 `idempotency_key` 新建会怎样还没核实。
