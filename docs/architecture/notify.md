# 通知（L11）

一条通知怎么、什么时候到主人面前：页面开着时进概览的「通知」块，页面关了发邮件（或发到主人自己的飞书）；要紧的才打断，其余的攒到主人回来；晨报、静默时段、每天的次数都按主人的设置。依据：[L11 设计稿](../superpowers/specs/2026-11-30-v1-l11-notify.md)、[W0b 契约第 7.3 节](../superpowers/specs/2026-11-30-w0-contracts.md#73-通知真实现l11)。只在第一版开关 `v1.enabled` 打开时接上。

代码都在 `server/kernel/notify/`（内核，不 import 任何上下文），接线在 `server/composition/notify.py`，接口在 `server/api/v2/notifications.py`。

| 文件 | 做什么 |
| --- | --- |
| `ports.py` | 端口（W0b 冻结）：`Notifier`、`TransactionalMail`、`Notification`、`NotifyOutcome`、`NotifySettings` |
| `events.py` | 五个事件：`NotificationPosted`、`NotificationMerged`、`NotificationRead`（L3 的概览投影订阅这三条）、`DeliveryFinished`、`SettingsChanged`（L8 据此改排晨报） |
| `policy.py` | 纯判定：是否主动、一条通知怎么走 |
| `wallclock.py` | 主人当地时间：当地此刻、下一个当地时刻（夏令时按墙上时钟） |
| `preferences.py` | 主人的通知设置与存取 |
| `notifier.py` | `OwnerNotifier`：`Notifier` 的真实现 |
| `inbox.py` | 列通知、标已读 |
| `email.py` | 邮件传输协议、SMTP 实现、成文、事务邮件 |
| `channels.py` | 按渠道（邮件、飞书）把一批通知发出去 |
| `delivery.py` | 投递处理器：处理 `notify.deliver` 定时到点、重试、结果不明、静默结束合并、启动对账 |
| `forms.py` | 两条命令、两条查询 |
| `push/` | 第二版的浏览器推送渠道（见「推送渠道」） |

## 设置

每位主人一份文档 `notify.settings/current`（标签 `owner`），没有时用默认值、不落库：

| 字段 | 默认 | 范围 |
| --- | --- | --- |
| `brief_time` | `08:00` | `HH:MM` |
| `quiet_start`、`quiet_end` | `22:00`、`08:00` | `HH:MM`，可以跨午夜；相等表示不静默 |
| `daily_limit` | `3` | 0–20；0 表示除晨报外从不主动找 |
| `email_enabled` | 开 | 没配发信或主人没有邮箱时 `email_available=false` |
| `self_message_enabled` | 关 | 没连飞书（`SourceDirectory.sources(scope, "self_message")` 为空）时打不开 |
| `push_enabled`（第二版） | 开 | 只在推送生效时出现在对外形状与表单里；存储里只在关掉时写这个键 |

时区、语言、邮箱不存在这里，每次从 `OwnerProfiles.profile(scope)` 取。改设置经命令 `notify.update_settings`（`OWNER_DOMAIN`、`change="modify"`、`touches={"setting"}`），文档改写与 `notify.SettingsChanged` 同一事务提交；撤回句柄 30 天，反向命令是同一条命令带旧的六项。L8 读晨报时刻用 `Notifier.settings(scope)` 或订阅 `SettingsChanged`。

## 一条通知怎么走

`OwnerNotifier.notify(scope, n)`：

1. **是否主动**：只有 `reminder`、`result`、`follow_up`、`decision` 四种，带 `ref`，且调用方 `proactive=False` 的，才算主人交代的（豁免）；其余一律主动，不信调用方的旗标。
2. **同类合并**：带 `ref` 且 `merge` 没设成假时，同一 `(kind, ref)` 还有一条未读，就把新标题与正文并进那一条（`merged_count + 1`），发 `NotificationMerged`，返回 `dropped`、理由 `merged`、通知号是原来那条；不占次数。不带 `ref` 的不合并。
3. **月上限**：主动的（含晨报）在 `UsageBudget.state` 为 `over_cap` 时不送，返回 `dropped`、理由 `budget`，什么都不存。`near_cap` 不拦：快到上限时管家要先说，停的是主动工作本身（模型网关里停）。豁免的不看上限。
4. **判定表**（按主人当地时间，自上而下取第一条）：

| 情况 | 结果 | 计数 | 页面关着时 |
| --- | --- | --- | --- |
| `kind="brief"` | `delivered` | 不计 | 立即发 |
| `urgency="digest"` | `deferred`（`digest`） | 不计 | 不发，进下一次晨报 |
| 主动、静默时段内 | `deferred`（`quiet_hours`） | 不计 | 不发 |
| 主动、今天已满 `daily_limit` | `deferred`（`daily_limit`） | 不计 | 不发 |
| 主动、其余 | `delivered` | 加一 | 立即发 |
| 豁免、`reminder` | `delivered` | 不计 | 立即发（静默时段也发：时间是主人定的） |
| 豁免、其余三种、静默时段内 | `delivered` | 不计 | 静默结束时合并发 |
| 豁免、其余 | `delivered` | 不计 | 立即发 |

5. **落库**：一个事务里写通知文档、当日计数（`notify.daycount/<当地日期>`，带期望版本；并发时整条重来，至多 5 次）、要立即投递的投递记录，追加 `NotificationPosted`（`outcome` 是送达或推迟；推迟的也进通知块）。
6. **排投递**：提交之后才排定时器（存储不许嵌套事务）。「立即发」只在主人不在线（`PresenceTracker.online` 为假）时排：每个可用渠道一个定时器 `notify.deliver:<通知号>:<渠道>`，到点即发。「静默结束时合并发」不看此刻在不在线，渠道状态记 `quiet`，排一个同一夜共用的定时器 `notify.deliver:quiet-<当地静默结束日期与时刻 YYYYMMDDHHMM>:<渠道>`（带时刻：当天把静默结束改晚，新攒的通知进新批次，不会落进已收口的批次），到静默结束。排定时器失败记 ERROR，投递记录与渠道状态留着，下次启动对账补排。

`remaining_today = max(0, daily_limit − 今天已计数)`，当地日按主人时区切换。

文档集合（W0b 通用文档存储）：`notify.settings`、`notify.notification`（标题、正文、`ref`、判定的 `proactive`、`state`、`reason`、`read`、`merged_count`、`at`、各渠道状态 `email`/`self_message`、`quiet_until`）、`notify.daycount`、`notify.delivery`（`notification_ids`、`channel`、`state`、`attempts`、`at`、`decision_id`、`error_code`）。通知与投递记录的标签是 `trust="inferred"`（管家的话）。导出由 W0b 的文档导出覆盖，本线不另写。

## 投递

`DeliveryHandler` 是 `workflow.TimerFired` 的处理器（名字 `notify.delivery`），只认 topic `notify.deliver`：

1. 取投递记录；合并投递第一次到点时现建，收进渠道状态为 `quiet`、`quiet_until` 已到的通知（一条都没有就不建）。记录不存在（通知事务回滚了）就什么都不做。
2. 终态（`done`、`failed`、`unknown`、`skipped`）直接返回：重投的事件不重做。`retry_wait` 且退避还没到：旧的到点事件被重投，交给新排的定时器。
3. 停在 `sending`：上一次发到一半进程没了（或处理被取消），结果不明——标 `unknown`、`Gate.record(unknown)`、发 `DeliveryFinished(unknown)`，**不重发**。
4. 主人在线、或这批通知都已读：标 `skipped`，不发、不发 `DeliveryFinished`。
5. 渠道不可用（没配发信 `not_configured`、主人没邮箱 `no_address`、没连飞书 `not_connected`）：`failed`。
6. 过闸：`OUTWARD`、`target="self"`、`origin=BUTLER_DRAFTED`、动作 `notify.send_email` / `notify.send_self_message`、`change="create"`（发一封信，不改任何已有记录）、标签只有通知标签、幂等键是「投递号#第几次」（每次尝试单独判定）。不放行：`failed`（`gate_denied`）。
7. 标 `sending`（`attempts + 1`，记下判定号）→ 发送 → `Gate.record` 留痕 → 收口（投递记录与各条通知的渠道状态同一事务改，发 `DeliveryFinished`，合并投递的 `notification_id` 是投递号）。

可重试的错误按 1 分钟、5 分钟、30 分钟、2 小时重排（状态 `retry_wait`），最多发 5 次；每次重试重新过闸。不可重试的错误 `failed` 带错误码。别的异常记 ERROR，按结果不明收口、不重发。

邮件是纯文本：一条时主题「玄圃：<标题>」，多条时「玄圃：静默时段里有 N 件事」，英文主人用英文；正文每条截到 2,000 字，末尾附回到玄圃的链接（`v1.notify.public_base_url`，不配用 `server.public_url`，那也没配用 `http://localhost:8000`）；`Message-ID` 是 `<投递号@发件域>`，重试时不变，重复可辨认。发到主人自己的飞书用同样的文字，经 L5 的 `SelfMessenger.send_to_self`。

SMTP 按步骤发（`aiosmtplib.SMTP`：连接含 STARTTLS → 登录 → `MAIL FROM` → `RCPT TO` 恰好一个收件人 → `DATA` → `QUIT`）。`DATA` 之前出错信还没交出去，照常归类（连不上、超时可重试）；`DATA` 时服务器带应答码拒收也照常归类；`DATA` 交出去之后超时、断线则 `after_data`、结果不明，投递标 `unknown`、不重发；`QUIT` 出错不影响结果。收件人必须恰好是一个裸地址（不含 `,;<>"` 与空白，`getaddresses` 解出恰好一个），否则不连 SMTP、不可重试的 `bad_address`；主题里的回车换行换成空格，头部仍不合法时不可重试的 `bad_message`。

SMTP 错误归成短码，不存供应商原文：`auth`、`rejected`（5xx 与拒收）、`temporary`（4xx，可重试）、`unavailable`（连不上、超时、断开，可重试）、`unsupported`、`secret_missing`、`smtp_error`。口令只以 `SecretVault` 里的名字出现在配置里，发送那一刻才解出。

**启动对账**（`on_ready`）：各主人停在 `sending` 的投递记录（启动时没有投递在跑，只能是上次发到一半停机留下的）按第 3 步标 `unknown`、不重发；停在 `scheduled` / `retry_wait` 的投递记录按原时间补排，渠道状态还是 `quiet` 的通知按批补排（同 key 改期是幂等的）。补上「提交了通知、还没排上定时器」时进程没了的空隙；电脑合上期间到点的定时器，L3 的定时器在重启后补发一次。

## 事务邮件

`SmtpTransactionalMail`（`TransactionalMail` 的真实现，L1 发注册验证、找回口令用）走同一套 SMTP。它没有作用域（收信人可能还不是主人），所以不经主人的闸门、不计数、不留主人名下的痕；收件人不是恰好一个合格地址抛 `EmailAddressRejectedError`（同时是 `ValueError`），没配发信抛 `EmailNotConfiguredError`（503），发送失败抛 `EmailSendFailedError`（503，保留投递错误链），三者同属 `TransactionalMailError`，不悄悄丢；L1 的找回口令只接这一类（存储等别的错误照常上抛），记 WARNING、照常回 202，免得「认识的邮箱 503、不认识的 202」成为探测账号的口子。

## 命令、查询与接口

| 名字 | 做什么 |
| --- | --- |
| 命令 `notify.update_settings` | 给了哪项改哪项；都没给拒绝（`nothing_to_change`）；没连飞书却要打开拒绝（`self_message_unavailable`）；带撤回 |
| 命令 `notify.mark_read` | `notification_id` 与 `all_unread` 二选一（否则 `invalid_target`）；只改已读标记，不带撤回（`undoable=False`）；有改动时发 `NotificationRead` |
| 查询 `notify.list` | `state`、`since`、`unread`、`after`、`limit`（1–200，缺省 50）；新的在前；L8 成晨报用 `state="deferred"`、`since=上次晨报` |
| 查询 `notify.settings` | 六项设置，加 `email_available`、`self_message_available`、`remaining_today` |

HTTP 见[第一版接口](http-api.md#通知l11)。

## 推送渠道（第二版，N6）

第三个离开页面的渠道 `web_push`：页面关了，要紧的事经浏览器推送找到主人。它只是投递渠道——计数、静默时段、轻重、合并的判定一字不改（`policy.route` 定了 `offpage` 才有推送）。依据：[N6 设计稿](../superpowers/specs/2026-12-02-v2-n6-web-push.md)、[W3-0 契约稿](../superpowers/specs/2026-12-02-w3-0-contracts.md)第 9.4、12.1、13.1 节。

**开关**：`v1.enabled`、`v2.enabled`、`v2.push.enabled` 都开，且有 VAPID 联系地址（`v2.push.vapid_subject`，没给用 `https` 的 `server.public_url`）才生效；两样都没有时组合模块记 WARNING「推送缺联系地址（v2.push.vapid_subject），先不开」，什么都不登记。不生效时通知文档、投递记录、设置形状、表单与第一版逐字相同。

代码在 `server/kernel/notify/push/`：

| 文件 | 做什么 |
| --- | --- |
| `payload.py` | 推送正文白名单（纯函数）：按种类定死的一句话、条数、固定相对链接、`tag`，补齐到 512 字节 |
| `vapid.py` | VAPID 私钥按「配置 → `SecretVault`（租户 `vapid_tenant`、名字 `vapid_secret_name`）→ 生成并存入」取；JWT 签名（`aud` 是 endpoint 的源、`exp` 12 小时） |
| `sender.py` | `aes128gcm` 加密（`pywebpush.WebPusher.encode`）与一次 `POST`（经 `httpx` 传输层，不经客户端：客户端会把完整地址写进 INFO 日志）；按状态码归类 |
| `subscriptions.py` | 订阅文档（集合 `notify.push_subscription`）：登记校验、同一 endpoint 同号、每人 10 台、长期失败清理、按结果删与计数 |
| `fanout.py` | 一次尝试发给仍待发的几台（至多 10 台并发）并收口 |
| `receipts.py` | 到达回执（写 `received_at`）与 A9 的 `latency_report` |
| `service.py` | `WebPush`（上面几样的收口）与组合根交出的 `PushHandle` |
| `forms.py` | 命令 `notify.remove_push_subscription`、查询 `notify.push_subscriptions` |

**订阅**：浏览器经 `POST /v2/push/subscriptions` 登记（设备登记，不进命令总线）。校验：`https`、端口缺省或 443、主机在 `v2.push.endpoint_hosts`（FCM、Mozilla、Apple、微软的推送服务；`*.` 只认子域）、`anyio.getaddrinfo` 解析出的每个地址都是公网地址、`p256dh` 是曲线上的 65 字节未压缩点、`auth` 16 字节、endpoint ≤ 1024 字符；不过 400 `push_endpoint_invalid`。订阅号 `psub_` + `base32(sha256(endpoint))` 前 26 位（前端 `push.js` 用同一算法认出「这台」）。第 11 台挤掉最久没送达的一台（`PushUnsubscribed(reason="expired")`）。推送服务回 404/410 删（`gone`），403 删（`expired`，钥匙换过），连续失败 10 次且首次失败早于 30 天的下次推送前删（`expired`），主人删 `owner`。事件只带订阅号、主机名与 ≤ 40 字的浏览器提示，不带 endpoint 与钥匙。

**选渠道**：`OwnerNotifier._channels` 在「钥匙就绪、`push_enabled` 开、至少一台订阅」时加 `web_push`；通知文档多 `web_push` 键（推送不生效时没有）；`merge=False` 的通知文档另记 `merge: false`（推送据此 `renotify`）。

**页面刚关的空档**：`StreamPresence` 在最后一条事件流断开后 60 秒内仍算在线。推送生效时，在线也给各渠道各排一份投递，时刻是 `now + v2.push.recheck_seconds`（默认 90）；这份投递带 `recheck: true`。到点时第 4 步「在线或已读 → `skipped`」照常过滤真开着页面的情形；只有一个例外：到点仍算在线、但最近一次连上或断开（`PresenceTracker.last_seen`）就在 `recheck_seconds` 之内（可能是页面在通知后 30–90 秒之间关的、还在宽限里），就改排到 `last_seen + recheck_seconds` 再看一次，只改排这一次。推送不生效时在线就不排，与第一版相同。

**投递**（`DeliveryHandler` 的 `web_push` 分支）：第 5 步的就绪检查另清理长期失败的订阅，没订阅 `no_subscription`，第一次尝试时一小时内已开始的推送投递满 `v2.push.max_per_hour`（默认 30）条就 `rate_limited`（记 WARNING）。过闸动作 `notify.send_web_push`、`target="self"`（R4 放行，`basis` 空）。第一次标 `sending` 时记 `started_at`，并把当时的订阅号写成 `targets: {订阅号: {state: "pending", accepted_at, received_at}}`（浏览器回执可能先于收口到）；之后的重试只发仍是 `pending` 的，后登记的设备不补发这一条。每台一次 `POST`：`TTL`（`v2.push.ttl_seconds`）、`Urgency`（`decision`、`reminder` 为 `high`，其余 `normal`）、`Topic`（`tag` 的哈希，同一件事的未送达旧消息被新的顶替）、`Authorization: vapid t=…, k=…`；连接 5 秒、整次 10 秒超时。

| 推送服务的回应 | 这台记成 | 订阅 |
| --- | --- | --- |
| 201、202 | `ok`，记 `accepted_at` | `last_ok_at`、失败计数清零 |
| 404、410 / 403 | `gone` | 删，`gone` / `expired` |
| 429、5xx、连接失败、连接超时 | `pending`（可重试；`Retry-After` 至多 2 小时） | 失败计数加一 |
| 读超时、请求发出后断开 | `unknown`（不重发） | 失败计数加一 |
| 400、413 与其余 | `failed`（不重试；记 ERROR，只含状态码与主机） | 失败计数加一 |

收口：至少一台 `ok` → `done`，留痕 `receipt_ref="web_push:成功台数/总台数"`；全部 `gone` → `failed`、`no_subscription`；没有 `ok`、有 `pending` 且没满 5 次 → `retry_wait`，按 L11 的退避（与 `Retry-After` 取大的）重排；没有 `ok`、有 `unknown` → `unknown`；其余 `failed`。收口前重读投递记录、把同时到的回执并进 `targets`，与渠道状态同一事务写，发 `DeliveryFinished(channel="web_push")`。

**推送里放什么**：`{"v":1,"d":投递号,"s":订阅号,"t":"玄圃"|"Xuanpu","b":一句话,"u":链接,"g":tag,"r":再响,"p":填充}`，明文恒 512 字节。一句话按种类定死（`decision`「有 n 件事等你定」→ `/#waiting`；`result`、`follow_up`「交代的事有回音了」、`reminder`「你设的提醒到了」、其余「管家有件要紧的事找你」→ `/#notifications`；`brief`「晨报到了」→ `/`；静默后的多条合并批「静默时段里攒了 n 件事」），不用通知的标题与正文、不放人名。`g` 是 `base64url(sha256(主人号, 种类, ref))` 前 22 位（没有 `ref` 用投递号）。

**合并**：`merge=False`（N3 的到点前提醒）不并进同一 `(kind, ref)` 的未读通知，另起一条、照常计数与投递；推送端 `tag` 相同、`renotify=true`，系统通知栏只留新的一条但会再响；邮件端各列一行。

**VAPID**：就绪时（`on_ready`）取钥；配置的公私钥不配对或只给公钥 → `VapidConfigError`，启动失败。运维删了保管库里的那把就会生成新的；旧订阅推送时回 403 按 `expired` 删，`push.js` 进「我 · 通知」时比对 `applicationServerKey` 与 `GET /v2/push/key`，不同就退订重订。

**回执与 A9**：Service Worker 显示系统通知后带凭据 `POST /v2/push/receipts {d, s}`；只认本主人的投递与该投递里的订阅号，同一台只记第一次，时刻用服务端时钟。`receipts.latency_report(storage, scope, since)` 只读投递记录：`count`（投递 × 设备）、`within_60s`（`received_at − posted_at ≤ 60` 秒；没回执的算超时）、`p50`、`p95` 与三段（排队 `posted_at → started_at`、服务端 `→ accepted_at`、推送服务到浏览器 `→ received_at`）。静默后的合并批不计。

**前端**：`web/static/v1/push.js`（加载时什么都不做；只有主人点「在这台设备上收推送」时请求通知权限；`XV1.push.forgetDevice()` 给退出登录用）、`web/static/v1/sw.js`（由 `GET /v2/push/sw.js` 发、作用域整站；只处理 `push`、`notificationclick`、`pushsubscriptionchange`，不拦请求、不缓存；点开只去本站相对路径）、`web/static/v1/me/notifications.js`（推送生效时总开关进设置表单，另有「浏览器推送」一块：这台能不能收、按钮、设备列表）、文案在 `web/static/v1/locales/push.{zh,en}.js`。

## 测试

- `tests/contracts/test_notify_l11.py`：`OwnerNotifier` 过 `NotifierContract`；`tests/contracts/test_mail_l11.py`：假实现与 `SmtpTransactionalMail` 都过 `TransactionalMailContract`（`tests/contracts/mail_suite.py`）。
- `tests/server/notify/`：判定表、当地时间、设置、通知线、收件箱、邮件、投递（重试、结果不明、停机后补发、静默合并、对账）、命令、接口与概览通知块的接线。
- `tests/contracts/test_notify_l11.py` 另混入 `NotifierV2Contract`（`push_enabled` 缺省开、`merge=False` 不合并）。
- `tests/server/notify/push/`：正文白名单、VAPID 与加密（按 RFC 8291 解密核对）、订阅、经推送的投递（假推送服务 `httpx.MockTransport`）、回执与度量、组合与 HTTP、开关关着零影响；`test_web_behavior.py` 在 Node 里跑 `tests/web/push_behavior.cjs`（前端与 Service Worker）。
