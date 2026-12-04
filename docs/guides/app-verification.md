# Google 与飞书应用验证

> 这是清单与做法，不是已完成的记录。凡标「需要有 Google Cloud 项目权限的人执行，结果记进本篇」的步骤，必须在真实控制台上做，做完把结果填进各节的结果表。
> 依据：[L2 设计稿 5.7](../superpowers/specs/2026-11-30-v1-l02-selfhost-deploy.md)、[L5 设计稿](../superpowers/specs/2026-11-30-v1-l05-connections.md)。隐私政策与服务条款草稿在 `deploy/legal/`，由测试服务器的反向代理提供在 `/legal/` 下（`/legal/privacy`、`/legal/terms`，原文件为 `.md`，以纯文本显示；以后可再做成 HTML 页），**均待律师审**。

## 1. Google

### 1.1 范围清单与分类

登录范围来自 L1，能力范围来自 L5，按能力分开申请、用到才加（增量授权）：先日历、Tasks、通讯录；邮件、文档在主人打开那类能力时再授权。下表的分类是按 Google 公开规则的预判，**提交前必须在 Cloud 控制台（Google Auth Platform，数据访问）里逐条复核一遍**，以控制台当时显示的为准。

| 能力 | 范围 | 分类（预判） | 何时申请 |
| --- | --- | --- | --- |
| 登录 | `openid`、`email`、`profile` | 非敏感 | 登录时 |
| 日历（读；在主日历上写主人自己的日程；第二版起还**替主人发会议邀请、撤回邀请、回复收到的邀请**） | `https://www.googleapis.com/auth/calendar.events`（需要列出日历时加 `calendar.readonly`） | 敏感 | 主人打开日历；第二版主人打开「发会议邀请」（`calendar_invite`）时不加新范围，但用途变了，已提交的验证说明要按本行重写并重新提交 |
| 待办 | `https://www.googleapis.com/auth/tasks` | 敏感 | 主人打开待办 |
| 通讯录（只读） | `https://www.googleapis.com/auth/contacts.readonly` | 敏感 | 主人打开通讯录 |
| 邮件（只读） | `https://www.googleapis.com/auth/gmail.readonly` | 受限 | 主人打开邮件 |
| 发邮件（第二版 `mail_send`，替主人发出主人确认过或授权过的邮件） | `https://www.googleapis.com/auth/gmail.send` | 敏感（预判；提交前复核） | **应用验证通过前不开**：服务端配置 `v1.connections.google_mail_send` 默认为假，这时 Google 的发邮件能力行带 `needs_verification: true`，授权或打开它报 400 `needs_verification`，发邮件只走飞书邮箱；验证通过后运维改成真 |
| 云端硬盘文档（只读搜索与摘要） | `https://www.googleapis.com/auth/drive.readonly` | 受限 | 主人打开文档 |

说明：
- 具体范围取值以 L5 实现里最终申请的为准；实现改了范围，本表同步改。
- 非敏感、敏感范围需要品牌验证与敏感范围验证；受限范围还要通过第三方安全评估（CASA），周期以月计，不可控。
- 第一版策略（L2 设计稿第 7 节第 5 问）：日历、Tasks、通讯录先过验证；邮件、文档在评估下来之前只对测试用户开，其余在 100 位用户以内以「未验证、已上线」运行，同时启动评估。

### 1.2 品牌验证材料

- [ ] 应用名称、标志、用户支持邮箱、开发者联系邮箱。
- [ ] 应用主页：放在已验证的域名上。
- [ ] 隐私政策：`https://<域名>/legal/privacy`，内容见 `deploy/legal/privacy.md`，须含 Google API Services User Data Policy「有限使用」披露（草稿里已有英文原句与中文说明）；律师审定后再提交。
- [ ] 服务条款：`https://<域名>/legal/terms`，内容见 `deploy/legal/terms.md`；律师审定后再提交。
- [ ] 授权域名：测试服务器域名，需在 Search Console 验证所有权。

需要有 Google Cloud 项目权限的人执行，结果记进本篇：

| 步骤 | 做了没有 | 日期 | 执行人 | 备注 |
| --- | --- | --- | --- | --- |
| Search Console 验证域名（DNS TXT 记录） | | | | |
| 控制台填品牌信息与授权域名 | | | | |
| 复核各范围在控制台里的分类 | | | | |

### 1.3 上线状态选「In production」

同意屏幕一开始就设为 In production，不留在 Testing，否则授权的刷新令牌 7 天过期。未验证期间最多 100 位用户，登录时会有「未验证应用」提示；十位早期用户够用。

需要有 Google Cloud 项目权限的人执行，结果记进本篇：

| 步骤 | 结果 | 日期 | 执行人 |
| --- | --- | --- | --- |
| 同意屏幕发布状态改为 In production（截图附后） | | | |
| 控制台里「用户类型」与用户上限的显示 | | | |

### 1.4 提交验证与 CASA

1. 每个范围写一段用途说明：用户在玄圃的哪个界面、为什么要这个范围、没有它会少什么；强调只读与只在主人自己的数据上用。
2. 每个范围录演示视频（OAuth 授权页含客户端 ID，到玄圃里使用该数据的完整流程），英文字幕或旁白。
3. 受限范围（Gmail、Drive 只读）：选定 CASA 评估机构，按要求提交。第一版不阻塞上线，见 1.1 说明。
4. 回复 Google 审核团队的追问，按轮次记录。

需要有 Google Cloud 项目权限的人执行，结果记进本篇：

| 范围 | 提交日期 | 当前状态 | 审核回复记录 | CASA 进度 |
| --- | --- | --- | --- | --- |
| 日历 | | | | 不需要 |
| Tasks | | | | 不需要 |
| 通讯录 | | | | 不需要 |
| Gmail 只读 | | | | |
| Drive 只读 | | | | |

### 1.5 刷新令牌 8 天验证（验收第 10 条）

在测试服务器上做一次：In production 状态下，用一个测试账号授权，8 天后确认刷新令牌仍然有效（用它换一次访问令牌成功）。需要有 Google Cloud 项目权限的人执行，结果记进本篇：

| 授权时间 | 检查时间 | 换取访问令牌是否成功 | 备注 |
| --- | --- | --- | --- |
| | | | |

## 2. 飞书

飞书自建应用只能被创建它的企业的人使用。要让不同公司的早期用户用飞书登录并读数据，有两条路，可以并行：

| 路 | 做法 | 耗时（预估，以飞书开放平台当时的规则为准） | 适合 |
| --- | --- | --- | --- |
| 商店应用 | 在飞书开放平台创建「商店应用」，填应用信息与权限用途说明，提交审核上架 | 审核按周计，会有往返修改 | 早期用户分布在多家公司 |
| 各公司管理员安装 | 每家公司的管理员在自己的企业里创建自建应用，或安装我们提供的应用并审批权限，把应用凭据配到该用户的玄圃里 | 每家几小时到几天，取决于管理员 | 先让早期用户用起来 |

步骤要点：
1. 在飞书开放平台创建应用，开启网页应用与「用户身份」登录，配置重定向地址为 `https://<域名>/…`（以 L1 实现的回调路径为准）。
2. 申请需要的权限（登录信息、日历、待办、通讯录读取等，以 L5 实现为准），写清用途。
3. 自建应用：企业管理员在管理后台审批权限并发布版本；商店应用：提交审核。
4. 把应用 ID 与密钥写进服务端配置（经构造函数注入，不放进镜像）。
5. 现有的飞书登录细节见 [接入飞书登录](feishu-login.md)。

第一版默认：先走「各公司管理员安装」，同时提交商店应用（L2 设计稿第 7 节第 6 问）。

### 2.1 第二版的发送权限（N1，2026-12-04 对照飞书开放平台官方文档核实）

第二版让管家替主人发消息、发邮件、发与回会议邀请，全部用**用户身份**（`user_access_token`），走增量授权：主人在「更多 › 连接」里打开对应能力时再申请。

| 能力 | 接口 | 权限（官方名称） | 核实结果与出处 |
| --- | --- | --- | --- |
| 发消息 `message_send` | `POST /open-apis/im/v1/messages?receive_id_type=open_id` | `im:message`（获取与发送单聊、群组消息）**加** `im:message.send_as_user`（以用户身份发送消息） | 名称属实。官方「发送消息」文档写明：以用户身份发消息须同时有这两项；缺权限报 `230027`。`uuid` 去重：同一 `uuid` 1 小时内至多发成一条，最长 50 字符（玄圃取幂等键 sha256 前 32 位）。出处：<https://open.feishu.cn/document/server-docs/im-v1/message/create> |
| 发邮件 `mail_send` | `POST /open-apis/mail/v1/user_mailboxes/me/messages/send` | `mail:user_mailbox.message:send`（发送用户邮件） | 名称属实。只支持 `user_access_token`，**只支持自建应用**（文档「支持的应用类型」只列 Custom App，商店应用用不了）；100 次/分钟，同一用户须串行调用；请求体可带 `dedupe_key`；用同一 `Message-ID` 重发回 `409 / 1236005`；每日发信与外部收件人超限回 `429 / 1236007–1236009`。出处：<https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/mail-v1/user_mailbox-message/send> |
| 回复邀请（`calendar_invite`） | `POST /open-apis/calendar/v4/calendars/:calendar_id/events/:event_id/reply`，`rsvp_status ∈ accept/decline/tentative` | 已有的 `calendar:calendar`（更新日历及日程信息）即可；另有更窄的 `calendar:calendar.event:reply` | 属实，开启任一即可，不必新申请。出处：<https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/calendar-v4/calendar-event/reply> |
| 发邀请、撤回邀请 | 建日程、加参与人（`need_notification=true`）、删日程 | 已有的 `calendar:calendar` | 不新增权限 |

要点：

- 代码里申请的就是上表的值：`plugins/connections/feishu/client.py::SCOPES` 的 `mail_send → mail:user_mailbox.message:send`、`message_send → im:message、im:message.send_as_user`、`calendar_invite → calendar:calendar`；Google 那边是 `plugins/connections/google/client.py::KIND_SCOPES` 的 `mail_send → gmail.send`、`calendar_invite → calendar.events`（第 1.1 节）。
- 这两项新权限都要企业管理员在管理后台审批并发布版本后才生效；外部联系人还可能受企业策略限制，对方平台拒绝映射成 `SendRejected(retryable=False)`，管家回报「飞书不让发给这个人」。
- **飞书发邮件只支持自建应用**：走「商店应用」的主人在飞书里发不了邮件，只能发消息。发邮件能力没打开时对外目录的 `mail()` 抛 `ChannelNotConnected`；打开了而平台拒绝时映射成 `SendRejected`（拒绝原因 `platform_<飞书错误码>`），管家照实说。
- 去开放平台提交审批是主人（运维）的事；提交后在下表记一行。

| 权限 | 提交或审批日期 | 状态 | 备注 |
| --- | --- | --- | --- |
| `im:message.send_as_user` | | | |
| `mail:user_mailbox.message:send` | | | |

结果记进本篇：

| 公司或渠道 | 路 | 提交或安装日期 | 状态 | 备注 |
| --- | --- | --- | --- | --- |
| | | | | |

## 3. 自托管的人自己登记应用

自托管的玄圃不用我们的应用，自己在两家平台登记（ADR 0034 第 10 条）。

Google：
1. 在 Google Cloud 创建项目，配置 OAuth 同意屏幕（Google Auth Platform）。自用且只有你和家人，用 Testing 状态并把自己加为测试用户即可，但刷新令牌 7 天过期，需要定期重新授权；想长期免重授权，就设为 In production（用户上限 100，会有未验证提示）。
2. 创建「Web 应用」类型的 OAuth 客户端，重定向地址填你自己服务器上的回调地址。
3. 在数据访问里只加你要用的范围（见 1.1 表）。
4. 把客户端 ID 与密钥写进你的玄圃配置。

飞书：
1. 在飞书开放平台为你自己的企业创建自建应用。
2. 配置重定向地址与权限，管理员审批并发布。
3. 把应用 ID 与密钥写进你的玄圃配置。
