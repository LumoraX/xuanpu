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

## 设置

每位主人一份文档 `notify.settings/current`（标签 `owner`），没有时用默认值、不落库：

| 字段 | 默认 | 范围 |
| --- | --- | --- |
| `brief_time` | `08:00` | `HH:MM` |
| `quiet_start`、`quiet_end` | `22:00`、`08:00` | `HH:MM`，可以跨午夜；相等表示不静默 |
| `daily_limit` | `3` | 0–20；0 表示除晨报外从不主动找 |
| `email_enabled` | 开 | 没配发信或主人没有邮箱时 `email_available=false` |
| `self_message_enabled` | 关 | 没连飞书（`SourceDirectory.sources(scope, "self_message")` 为空）时打不开 |

时区、语言、邮箱不存在这里，每次从 `OwnerProfiles.profile(scope)` 取。改设置经命令 `notify.update_settings`（`OWNER_DOMAIN`、`change="modify"`、`touches={"setting"}`），文档改写与 `notify.SettingsChanged` 同一事务提交；撤回句柄 30 天，反向命令是同一条命令带旧的六项。L8 读晨报时刻用 `Notifier.settings(scope)` 或订阅 `SettingsChanged`。

## 一条通知怎么走

`OwnerNotifier.notify(scope, n)`：

1. **是否主动**：只有 `reminder`、`result`、`follow_up`、`decision` 四种，带 `ref`，且调用方 `proactive=False` 的，才算主人交代的（豁免）；其余一律主动，不信调用方的旗标。
2. **同类合并**：带 `ref` 时，同一 `(kind, ref)` 还有一条未读，就把新标题与正文并进那一条（`merged_count + 1`），发 `NotificationMerged`，返回 `dropped`、理由 `merged`、通知号是原来那条；不占次数。不带 `ref` 的不合并。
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

## 测试

- `tests/contracts/test_notify_l11.py`：`OwnerNotifier` 过 `NotifierContract`；`tests/contracts/test_mail_l11.py`：假实现与 `SmtpTransactionalMail` 都过 `TransactionalMailContract`（`tests/contracts/mail_suite.py`）。
- `tests/server/notify/`：判定表、当地时间、设置、通知线、收件箱、邮件、投递（重试、结果不明、停机后补发、静默合并、对账）、命令、接口与概览通知块的接线。
