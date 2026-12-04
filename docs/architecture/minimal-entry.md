# 极简入口（活文档）

> R5-E。为什么这么定见 ~~ADR 0036 决策 8~~ [ADR 0039](../decisions/0039-four-surfaces-and-stage.md)；~~设计与计划见 R5-E 设计、R5-E 计划。~~（已删除：文档已删）已随 2026-11-15 生产发布部署，所有租户默认关闭（见[R5 生产发布记录](../guides/releases/2026-11-15-r5-production.md)）。

## 概览（`dashboard/`、`api/dashboard.py`）

`GET /v1/dashboard` 一次返回四块，每块是数量加至多 5 条摘要（接口细节见 [HTTP 接口](http-api.md#员工概览r5-e0)）：

- **今天**：本人时区里当天到期的活动提醒、与当天有交集的日程、当天及之前到期的未完成待办（逾期的标 `overdue`）。
- **等我处理**：未处理的助手草稿（`WorkspaceService.pending_proposals`，最多统计最近 100 条）、管家待本人处理项（管家开启时）、`waiting_user` 的交办工作、轮到本人审批的组织审批（审批开启时；读取审批列表与审批页面同口径，会同样把已失效的待审批标为阻塞）。
- **进行中**：本人活动 trace（执行追踪开启时才有这一块）；摘要标出是否有 span 在等本人输入、记录是否完整。
- **未读通知**：通知中心的站内通知（提醒、业务跟进、执行安排等同一张表），总数由存储计算（`ReminderStore.unread_notifications`）；共享事项与协作通知各有自己的流，不计入。

规则：

- 先校验员工身份；机器身份、停用员工、暂停租户整个请求 403。
- 四块并发读取、互不依赖。平台错误把这一块标成 `error` 并给错误码；意外异常记日志「概览块 … 读取失败」后给 `internal_error`。都不影响其他块。
- 全程不调用模型；模型停用时概览照常可用。

## 新页（根路径 `/` 对应的 `entry.html`）

只有四样：概览、对话、提示、输入；顶栏与页脚提供「更多 · 通知 · 退出」。「更多」进入完整工作台（`/workspace`，支持 `/workspace/functions`、`/workspace/marketplace` 等页签路径），管理后台走 `/admin`；静态资源统一挂在 `/assets/*`，旧 `/console/*` 与 `*.html` 自动 307 重定向兼容。新页默认不加载功能页的脚本。

- **对话**：`POST /v1/assistant/messages`（每次新请求标识 `web-<uuid>`）；支持顶栏「自主办理：开/关」一键切换本人设置 `auto_execute_personal`，以及输入框「附件」上传个人工作台文件（`POST /v1/workspace/files`）并随 `input_files` 交由管家自动读取整理。待发输入区与对话气泡（含刷新后由 `GET /v1/workspace/messages` 恢复的历史消息）里的附件均渲染为可交互条（`entry-attachments.js`）：点击文件名可在页内安全预览（支持 Markdown 排版/原文切换、纯文本、图片、PDF 及二进制下载兜底），点击「下载」直接经 `/v1/workspace/files/{id}/content` 下载原件。回执与主对话历史里的助手消息按 `metadata.route` 渲染卡片（含「助理已办好」自主办理回执卡与一键「撤回」按钮，调用 `/v1/assistant/actions/{request_id}/{action_id}/undo`），按 `metadata.butler.trace_id` 渲染进展卡。管家 503 时原话回到输入框，提示位置显示系统状态。
- **卡片**调用原模块接口、原幂等键与版本号：草稿确认卡（`/v1/assistant/proposals`）、列表卡（提醒、待办、日程、事项、文件）、交办工作状态卡、匠人提问答复卡、通知卡；业务跟进、执行安排、企业连接（`module-cards.js`）与共享事项、工作交接、组织审批（`collab-cards.js`）的列表与确认卡。必须本人选择或确认的动作（授权同意、审批决定、交接对象与资料版本、跟进时间）都由本人在卡片里点击，模型不代做；同一张卡重试复用冻结的请求。需要原生页面的少数动作留在「更多」：企业微信绑定（跳转官方授权页）、交接的转交与补充资料、提交与交付成果、下载核验固定成果。
- **进展卡**：一条 trace 一张，订阅 `/v1/traces/{id}/events`；记录不完整时标注；刷新后由历史重建并重新订阅（最近 3 张自动订阅）。浏览器支持 SVG 时是「小院」（R7，见下节），否则只有摘要行。执行编排 DAG、执行树与瀑布只在天眼（`XuanpuStage.mode() === "dev"`）里出现：对话里的 DAG、进展卡的「执行树」页签（没有小院时是「展开执行树」「看瀑布」两个按钮）、常驻小院成果看板的「执行编排 DAG」页签，普通视图都没有；切换天眼时已开着的卡片与看板跟着重画，停在 DAG 或执行树页签上的换回「最新成果」或「经过」。

## 第一版主壳（`web/static/v1/`）

第一版（`product_v1`）的 Web 界面，设计见 [L12 设计稿](../superpowers/specs/2026-11-30-v1-l12-web.md)，计划见 [L12 计划](../superpowers/plans/2026-11-30-v1-l12-web.md)。与上面的旧入口并存、互不加载：纯静态、没有构建步骤、不加第三方依赖；只调 `/v2`（[HTTP 接口的第一版一节](http-api.md#第一版接口-v2)）。服务端把 `/`、`/login`、`/signup`、`/setup`、`/verify-email`、`/reset-password`、`/more/*`、`/me/*` 指到 `v1/index.html` 是第 2 波 I1 的事（设计稿第 8 节请求 5）；第 1 波由假服务托管页面。

- **普通视图只有四样**：舞台、概览、对话、输入，外加顶栏「更多」「我」两个入口；没有「新对话」「清空对话」，没有任何 DAG 或执行树。页面被嵌入时不渲染（`window.top !== window.self`）。
- **模块**（每个是挂在 `globalThis.XV1` 上的立即执行函数，依赖经参数注入）：`shell.js`（路由、顶栏、启动时取 `/v2/me`、会话失效转 `/login?next=`）、`api.js`（同源、`credentials: same-origin`、写请求带 `X-Requested-By: xuanpu`、`Accept-Language`，错误信封转 `ApiError`）、`i18n.js` 与 `locales/{zh,en}.js`（文案只在这两份里，语言取 `me.locale`，其次浏览器语言，都不是中英文用英文）、`loader.js`（按指纹清单按需加载）、`auth.js`（注册、登录、`/setup`、`/verify-email`、`/reset-password`）、`stream.js`（读 `/v2/stream`，记 `seq`，重复或更小的丢弃，1、2、4……至多 30 秒退避重连带 `after_seq`，401 停）、`conversation.js` 与 `cards.js`（一场对话：`before` 向上翻页、搜索定位、按 id 合并去重；成果、拍板、关切、撤回四种卡片，外加管家的两种提议卡：`soul_proposal`「改魂提议」显示摘要与提议的魂全文，「照这样改」发 `PUT /v2/soul {text}`（即 `steward.update_soul`）；`profile_proposal`「改名字提议」显示摘要与提议的名字、对外名义（为 `null` 的不显示），「照这样改」只把提议了的那几项发给 `PUT /v2/butler/profile`（即 `steward.set_butler_name`、`steward.set_outward_name`）；「不用了」只在本页收起按钮、不发请求；没办成时说明理由、按钮可再点；提议正文一律只当文字）、`composer.js`（`request_id` 由页面生成、重试用同一个；响应没回来只显示「发送中」，回执文字只来自服务端；至多 8 个文件、单个至多 25 MB；文件字段 `files[]`）、`overview.js`（四块，收到流事件节流 1 秒重取；通知只在「通知」一块，`interrupt` 置顶并计入顶栏徽标；没配模型密钥时顶部提示）、`stage-model.js` 与 `stage-host.js`（舞台，见[舞台皮肤协议的第一版一节](stage-skins.md#第一版主壳里的舞台)）、`tianyan.js`（天眼，按需加载）、`forms.js` 与 `more.js`（「更多」，按需加载）、`me/*.js`（「我」的八个页，按需加载）。
- **账号链接**：服务端发的链接是 `/verify-email#token=…`、`/reset-password#token=…`、`/signup#token=…`（邀请）、`/setup#token=…`（第一位主人）。页面从片段读令牌后立刻 `history.replaceState` 抹掉，只留在内存；令牌不进查询串。带令牌的注册把它作为 `setup_token` 放进 `POST /v2/auth/signup` 的请求体。Google、飞书按钮调 `POST /v2/auth/oauth/{provider}/start`（JSON `{intent, return_to, setup_token?}`），拿到 `location` 再跳；只跳到这家提供方的授权页主机（白名单在 `auth.js` 的 `OAUTH_HOSTS`）或本站路径，拒跳时日志只记主机名。退出登录、注销时清掉本页在本机存储里的两个键，之后离开页面也不再写回。
- **「更多」**：`GET /v2/forms?locale=` 的表单按 `section` 分成十栏（文件、事项、待办、日程、提醒、人与关系、连接、长期授权、留痕、设置；服务端多出来的栏排在后面，不丢）；有 `list_query` 的先 `GET /v2/queries/{name}` 出列表（结果里第一个数组字段，逐项按键值以文本显示，`secret` 字段的值不显示）；提交 `POST /v2/commands/{name}`（有 `file` 字段时 multipart），带 `Idempotency-Key`（网络失败或 5xx 重试用同一个）；结果带 `undo` 给「撤回」（`POST /v2/undo/{id}`），带 `decision_id` 说明「已停在门前，等你定」，`ok=false` 显示 `reason`。「留痕」另取 `GET /v2/records` 按 `next_after` 翻页。页面代码里没有任何具体命令名，新命令登记了表单就出现（红线 8 的手动兜底）。可选的布尔字段是「不改 / 是 / 否」三选一，免得没碰过的设置被当成「否」提交。
- **「我」**：魂（`/v2/soul`，恢复默认走 `steward.reset_soul`，是页面里唯一的具体命令名）、名字与对外名义（`/v2/butler/profile`；对外名义是三选一的下拉框，取值与 `steward.set_outward_name` 一致；保存只发改了的那几项 `{name?, outward_mode?}`，每项一个撤回）、用量与月上限（`/v2/usage`、`PUT /v2/usage/cap`）、模型密钥（`GET /v2/models/provider`、`PUT /v2/models/key`，密码框读完即清空，页面、DOM 与本地存储里都没有明文）、通知（`/v2/notifications/settings`，只发改了的字段）、连接（`/v2/connections`；授权地址只认 https 或同源路径；回调落在 `/more/connections?status=…` 时转到 `/me/connections` 显示结果并在 `ask_primary` 时问以哪家为准）、导出与注销（导出轮询到就绪给 `?download=1` 链接；注销要输入与 `me.email` 一致的邮箱并二次确认，`POST /v2/me/delete {email_confirmation}`）、管家记了什么（`/v2/memory`）。
- **安全**：v1 下没有 `innerHTML`，外来内容一律 `textContent`；匠人产出的 html、svg、xml、js 这类成果不交给任何查看器、不在页内渲染，只给 `/v2/files/{file_id}?version=` 的下载链接；本地存储只有两个不是秘密的键：`xv1.overview.left_at`（上次离开的时间，用来把之后新增的排在前面）与 `xv1.stage.skin_prefs`（皮肤自己的设置）；前端插件只经 `plugin-host.js` 的沙盒 iframe。
- **资源指纹**：资源地址 `/assets/v1/...?v=<sha256 前 16 位>`，按需加载的脚本经 `index.html` 里 `#xv1-manifest` 的清单拼地址；`python -m web.v1_assets` 按字节刷新（含首屏复用的旧小院与皮肤脚本）。
- **假服务**：`tests/web/v1/mock_v2.py`（Starlette，内存状态，读 `tests/web/v1/fixtures/*.json`），实现 W0b 第 9 节与 HTTP 接口第一版一节列出的全部路径，形状照主干的真实现；L9 的成果与文件已在主干上，假服务照真实现（`/v2/files` 把 html、svg、xml、js 改成纯文本附件并带 `nosniff`，规则直接用 `server/api/v2/workshop.py` 的 `served_type`）；L8 的对话、魂、名字还没合入，按 W0b 第 9 节冻结的契约。`/__mock/config` 可改回执与回复的延迟，`/__mock/outbox` 读发出的邮件链接，演示令牌 `setup-demo`、`invite-demo`。
- **页面路由（I1 第 2 波，`server/api/console.py`）**：`v1.enabled` 打开时，`/`、`/login`、`/signup`、`/setup`、`/verify-email`、`/reset-password`、`/more` 与 `/more/*`、`/me` 与 `/me/*` 都返回 `web/static/v1/index.html`（禁嵌入、`no-cache`），与 `shell.js` 的路由表一致，前端按路径分页；新注册的主人登录后落在 `/`，即第一版主壳（OAuth 回调的 `return_to` 缺省也是 `/`）。`/workspace/*`、`/admin/*` 与旧 `/console/*` 跳转留给旧租户与运营方；`/assets/v1/...` 由同一个 `/assets` 挂载提供。开关关着时这些路由一条都不注册，`/` 仍是 `entry.html`。
- **旧入口下线清单**（I1 打开开关之后的下一次合并删）：`entry.html`、`entry*.js`、`index.html` 与 `app.js`、`dashboard.js`、`board-drawer.js`、`workbench-drawer.js`、`contacts-drawer.js`、`notification-center.js`、`progress-card.js`、`courtyard-stage.js`、`courtyard-model.js` 与全部功能页脚本、`/v1/workspace/*` 的页面调用；第一版主壳仍复用的 `courtyard-art.js`、`courtyard-scene.js`、`courtyard-card.js`、`stage-skins.js`、`skins/control-center/`、`vendor/three`、`plugin-host.js`、`bubble-format.js`、`courtyard.css` 保留。
- **测试**：`tests/web/v1/*_behavior.cjs`（Node `vm` 里用假 DOM 跑真脚本，`test_*.py` 包装）、`test_fixtures.py`（夹具过 `spec/` 的 schema）、`test_mock_v2.py`（假服务覆盖每一条路径）、`test_static.py`（指纹、除 `locales/` 外没有中日韩字面量、中英键一致、没有 `innerHTML`）、`tests/e2e/v1_journey.cjs`（真浏览器，见[使用手册](../guides/minimal-entry.md#第一版主壳对着假服务看页面与验收)）。

## 第二版界面（N8，`web/static/v1/v2/` 等）

第 3 波 N8 把第二版五条后端线（N1 对外发送、N2 长期授权、N3 久不回、N4 查证、N5 关系版图）与 N7 会诊画进第一版主壳，设计见 [N8 设计稿](../superpowers/specs/2026-12-02-v2-n8-web.md)（与稿不一致处记在稿第 8 节末「开工后」N8-A1–A11），计划见 [N8 计划](../superpowers/plans/2026-12-04-v2-n8.md)。实现完成，在分支 `v2/n8-web` 待合并。不加画面：首页仍是舞台、概览、对话、输入，`ROUTES` 9 项、「我」8 页、「更多」10 栏、顶栏三个链接都不变；第二版的东西只经三条路出现——对话里的卡、概览「等我」里的一行、「更多」里列表项的样子。用到的接口见 [HTTP 接口](http-api.md)的「长期授权（N2）」「久不回（N3）」与「第二版接口（第 3 波）」各节。

- **卡片可登记、拟稿与判定合成一张**（`cards.js`）：`XV1.cards.register(kind, fn, {replace})` 登记渲染器（同名再登记抛错）；`index.html` 紧跟 `cards.js` 立即加载 `v2/live.js`、`v2/waiting.js`、`v2/panel.js`、`v2/outbound.js`、`v2/grants.js`、`v2/findings.js`，后三个登记 `draft`、`grant`、`inquiry`、`consult` 四种卡。`renderAll` 把同一条消息里 `decision.draft_ref == draft.draft_id` 或 `draft.decision_id == decision.decision_id` 的两张合成一张拟稿卡：只调拟稿的渲染器 `fn(draft, ctx, decision)`，判定的等待行与按钮画进拟稿卡里，同一件事只有一组「发出 / 不发」。`XV1.cards.kit` 把 `el`、`button`、`frame`、`groupFrame`、`statusLine`、`watchDecision`、`settledText`、`openArtifact` 交给 `v2/*.js`。
- **判定卡的等待行与依据行**（`v2/waiting.js` 的 `XV1.v2.waiting`，卡片与概览共用）：判定带 `wait_until`、`on_silence`、`basis`、`draft_ref`、`action` 任一键才算第二版形状（`isV2`），否则不画任何新东西。等待行按主人时区写「到 … 你还没回，我就照这份办（发出的话署名注明你还没确认）」（`do`）、「…这件我就先不办了」（`skip`，`on_silence` 为空而有 `wait_until` 时也这么说，不替主人许诺）、「已到约定时间，正在按说好的办」、「已改成一直等你定」（`held`）、「这件一直等你定」（没有 `wait_until`）；24 小时以内加「（还有 N 小时 / 分钟）」，按小时向下取整。全页一个 60 秒计时器，只在有等待行时开、页面隐藏时停，行设 `aria-live="off"` 不打扰读屏。`basis` 有值时加「依据：你亲口说的 / 长期授权 / 久不回的规则」。第二版形状的判定卡订阅 `governance.DecisionMade`、`SilenceSettled`、`DecisionWithdrawn`（载荷 `decision_id`），到了收起按钮写结果；它的「同意 / 不同意」可读名带摘要（截到 40 字，`waiting.named`）。卡片上的新键为空不出键，所以没有 `wait_until`、`basis`、`draft_ref` 的第二版判定卡与第一版分不出，不画「这件一直等你定」（N8-A3）。
- **卡片是快照，状态要现取**（`v2/live.js` 的 `XV1.v2.live`）：卡先照快照画全部文字、按钮置不可点并标 `aria-busy`，再取现时视图重画按钮。授权一次取整表 `GET /v2/grants?state=all`，拟稿、查证、会诊按 id 取 `/v2/outbound/drafts/{id}`、`/v2/inquiries/{id}`、`/v2/workshop/consults/{id}`；同一 id 并成一个请求，全页同时至多 4 个在途（`MAX_IN_FLIGHT`），结果按 id 缓存。同一页共用一个实例（`of({api, stream, document})`），对话、概览、「更多」看到同一份缓存；`context(deps, extra)` 给三处同一个卡片上下文（`api`、`t`、`stream`、`live`、`ownerName`、`timezone`、`prefill` 等）。事件流来了本卡相关的事件（授权 `governance.Grant*`、拟稿 `outbound.DraftEdited/Sent/SendFailed/DraftDiscarded/InviteCancelled` 与在等稿的三种判定收尾、查证 `steward.Inquiry*`、会诊 `workshop.Consult*`）就作废缓存、给还在看的卡重取一次；404 说「这份已经不在了」并收起按钮，网络错误留快照、按钮不可点、给「重试」。作废后，作废前发出的请求晚回来不再交给卡（按每份的代次比对），旧视图盖不掉新的。四种面板的现取、办事、卡内二次确认共用 `v2/panel.js`；重画会换掉按钮，焦点原在卡内某个按钮上时画完还给同 `data-action`（与 `data-target`）的新按钮（`keepFocus`）。有订阅的卡（四种面板与第二版判定卡）挂 `xv1Dispose()`，对话卸下时逐张调用，离开首页再回来不会多挂监听。
- **四张新卡**（外来文字一律 `textContent`，每张 `role="group"` 带 `aria-labelledby`，按钮可读名带对象）：
  - **拟稿**（`v2/outbound.js`，`XV1.v2.outbound.panel`）：渠道、版本（`edited_by` 写「第 4 版 · 你改过 / 管家改过」）、收件人与抄送的称呼、主题、正文、`trust == "external"` 的「碰过外面的内容」徽标、署名行（`signLine`，逐字照 N1 第 5.4 节；在等且到点要办时两种署名都写）。按钮按现时 `DraftView.state`：`draft` 发出（`outbound.send_{mail|message|invite}` `{draft_id, draft_version}`，带 `Idempotency-Key`，断网或 5xx 后重试只在版本没变时沿用同一个键；N8-A4）、改一改、不要了（卡内确认后 `outbound.discard_draft`）；`pending` 发出 / 不发（`POST /v2/decisions/{id}`）、改一改；已发出的邀请给撤回邀请（卡内确认后 `outbound.cancel_invite`）；其余只写状态。改稿 `PUT /v2/outbound/drafts/{id}` 只带改了的项，`expected_version` 是打开编辑框时的版本（编辑中途来了 `DraftEdited`、卡跟着重取，框里的字与焦点不动，保存仍按起点版本比对，所以管家那版不会被悄悄盖掉），主题 ≤ 200、正文 ≤ 20000 字当场挡；409 用 `role="alert"` 说明、留住主人写的字，给「用我的改动再存一次」（这时才换成重取到的版本）与「放弃我的改动」，`Esc` 等于放弃。`invite_reply` 没有视图，只照快照画、配「照这样回 / 先不回」。
  - **长期授权**（`v2/grants.js`，`XV1.v2.grants.panel`）：复述与「对谁、做什么、条件、到什么时候」四行在任何状态都画；理解行只在 `proposed` 时画；`proposed` 确认（`POST /v2/grants/{id}/confirm`）/ 不用了（`grants.discard_proposal`）；`active` 收回（卡内确认后 `DELETE /v2/grants/{id}`）/ 延期（日期框最早明天、最晚今天加 365 天，默认原到期加 90 天，体 `{until: "YYYY-MM-DD"}`）/ 用过 N 次（`uses_count > 0` 才有，展开 `GET …/uses?limit=50`）；`expired` 续到…；`revoked` 只写已收回。
  - **查证**（`v2/findings.js` 的 `inquiryPanel`）：每条结论一个文字徽标「待核实」，几处一致也写「（仍待核实）」；出处只认 `http:`、`https:`，外链 `target=_blank`、`rel="noopener noreferrer nofollow"`、`referrerpolicy="no-referrer"`；「看详情」展开后才有「对，记成已证实」（卡内确认，`PATCH /v2/memory/{assertion_id}` `{state: "verified"}`）与「不对，撤回」；盯着的写「盯到…」（取 `watch.until`）并给「不用盯了」（`inquiry.cancel`）。
  - **会诊**（`v2/findings.js` 的 `consultPanel`）：匠人名按语言包、状态五种（`running`、`comparing`、`concluded`、`failed`、`cancelled`）；分歧编号，「我来定」只把「关于第 N 处分歧（…），我的看法是：」填进输入框并聚焦（`composer.js` 的 `prefill`），不替主人发；一致处 `<details>` 折叠；「打开比对报告」「打开各自的成果」走第一版成果卡的查看器（`kit.openArtifact`）。
- **概览「等我」**（`overview.js`）：每次重取 `GET /v2/overview` 时并取一次 `GET /v2/decisions`，有第二版形状的判定才再取 `GET /v2/queries/silence.watches?state=waiting`（404 记下、之后不再取），按判定号并进「等我」（概览形状不变）。第二版项加等待行；按钮名按 `action`（`outbound.send_*` 发出 / 不发，`outbound.respond_invite` 照这样回 / 先不回，其余同意 / 不同意），可读名带项的标题（截到 40 字）；有 `draft_ref` 的「看拟稿」就地展开拟稿面板（同一组件、可改；重取重画时沿用那一项的 `li`、面板节点不挪，正在打字的框不丢焦点与光标）；盯守在等、有 `wait_until` 且 `on_silence == "do"` 的给「到点也别自己办」（`POST /v2/commands/silence.hold` `{decision_id, reason}`，成功后等待行变「已改成一直等你定」，失败写进该项状态行并改 `role="alert"`）；同组里有截止的按时间先后排前。「已改成一直等你定」是推断的：有 `wait_until`、未到点却不在 `state=waiting` 的盯守里的判为已拦下（N8-A1）。「通知」里 `ref` 指向「等我」里某件第二版判定的给「去定」，滚到那一项并把焦点放在它第一个按钮（N8-A7）。
- **锚点 `#waiting`、`#notifications`**：首页地址带这两个片段时，概览首次画完后滚到对应块、焦点放在块标题（这时才给标题 `tabindex="-1"`）；`hashchange` 同样处理。供 N6 的推送点开后直达。
- **「更多」**（`more.js`）：列表项视图登记表 `XV1.moreItemViews[查询名] = (item, ctx) => 元素`，某栏的 `list_query` 有登记就用它画每一项，没有照旧画键值。本文件登记 `grants.list`（授权面板）、`outbound.drafts`（拟稿面板）、`inquiry.list`（查证面板）；`memory.contradictions` 由 `more/people.js` 登记。表单仍一律由 `XV1.forms.render` 生成，手动兜底不变（红线 8）；授权栏没有授权时仍说「还没有长期授权」。同一块列表两次取交错时只画最后发起的那次，重取前撤下上一次画的面板（`xv1Dispose`）。
- **「人与关系」按需视图**（`more/people.js`，`XV1.moreSections.people`）：本栏表单的 `list_query` 是 `memory.related` 或 `memory.contradictions` 时 `more.js` 才按需加载它（`SECTION_SCRIPTS`），挂在列表与表单之上，并接管这两条查询的通用列表。语义检索状态行取 `GET /v2/memory/semantic`（七种状态，数字取自接口），404 时等第一次搜索后看 `GET /v2/memory/related` 的 `semantic`。关系：搜索（≤ 40 字）→ `GET /v2/memory/related?q=&hops=3&limit=20`，点名字以它为中心（`entity_id=`），按跳数分「直接相关 / 隔一层 / 隔两层」三组（N8-A8 取 `hops=3`），谓词文案按页面语言，出处徽标「你说的 / 已证实 / 待核实 / 推演」与「外面读来的」；宽度 ≥ 600 px 时列表上方加一张以中心人物为圆心的两圈小图（SVG，`createElementNS` 建，至多 20 点，点点等于点名字），更窄时只有列表；一跳的边给「断开」（二次确认后 `memory.unlink {relation_id}`）；断开与矛盾裁决没办成时状态行改 `role="alert"`。矛盾：`GET /v2/memory/contradictions?state=open`，「以这条为准」/「都对，不算矛盾」发 `memory.resolve_contradiction`，结果带撤回句柄时给「撤回」。
- **「我 · 名字与对外名义」**（`me/profile.js`）：`GET /v2/silence/settings` 不是 404 时（第二版生效的信号，N8-A9）在名字块下再画两块。「署名会怎么写」按名义下拉与 `me.display_name` 列「你批准的 / 按长期授权发的 / 你没回、我到点发的」三句（经 `XV1.v2.outbound.signLine`），改下拉即重画、不发请求，久不回那句恒为「（…的管家代发，…还没有确认）」。「久不回时」：开关与时长（1–168 整数小时，快捷值 4、12、24、48、72，出界当场说明不发），保存 `PUT /v2/silence/settings` 只带改了的项，`data.pending_with_wait > 0` 时说还有几件照原来的时间办，撤回句柄给「撤回」。
- **退出与注销**（`me/account.js`）：调 `POST /v2/auth/logout`、注销接口之前先 `await XV1.push?.forgetDevice?.()`（N6 提供；没有就跳过，抛错记一条警告、照常往下走）。
- **网页应用清单与图标**：`manifest.webmanifest`（`start_url`、`scope` 为 `/`，`display: standalone`，`theme_color` 取 `v1.css` 主色）与 `icons/icon-192.png`、`icon-512.png`，`index.html` 加 `<link rel="manifest">`，指纹照样由 `python -m web.v1_assets` 刷新。
- **天眼会诊组**（`tianyan.js`）：`workshop.ConsultStarted {consult_id, artisan_ids, job_ids}` 是一个节点、每个 `job_ids` 一条分支，`workshop.ConsultConcluded` 汇合；步骤图下另画一个「会诊」组（`role=group`）列分支与汇合一句；`buildGraph` 返回的 `consults` 供测试与绘制共用。`JobStarted.relay_from` 是号的列表，每个号一条边（N8-A11）。普通视图里没有它。
- **语言包**：第二版文案只在 `locales/v2.zh.js`、`v2.en.js`（键一律 `v2_` 前缀、两边一致），`index.html` 在主语言包之后加载它们，各自并入 `XV1.locales.zh` / `en`；与主语言包重名的键 `console.error` 一条并以主语言包为准（测试会红）。用量第六种用途 `me_usage_purpose_indexing` 是唯一进主语言包的新键（N8-A9）。
- **第二版关着时页面与第一版逐字相同**：靠「没有数据就不画」，不做开关探测——没有新卡、`/v2/decisions` 没有五个新键（`isV2` 为假，概览照第一版画、不取 `silence.watches`）、表单里没有新查询（`more/people.js` 不加载）、`/v2/silence/settings` 404（「我」不画两块）。代价是请求：概览每次重取多 1 次 `GET /v2/decisions`，「名字与对外名义」页多 1 次得到 404 的请求，DOM 不变。由 `tests/web/v2/` 对着假路由的第一版模式（新路径一律 404）把首页、「更多」十栏、「我」八页、概览与旧卡片的 DOM 与 `tests/web/v2/fixtures/v1-*-dom.json` 快照逐字比对（快照生成自合并前的 `216b821b`），并断言请求数与控制台 0 错误。
- **体积与测试**：四个卡片模块合计 ≤ 60 KiB（61440 字节）、新文件 ≤ 500 行、`cards.js` ≤ 450 行（`tests/web/v2/test_budget.py`）；测试怎么跑见[测试手册](../guides/testing.md#第二版前端测试testswebv2)。

## 小院（R7，`courtyard-*.js`、`courtyard.css`）

为什么这么定见 [ADR 0039](../decisions/0039-four-surfaces-and-stage.md)；~~设计见 R7 设计。~~（已删除：文档已删）

- **常驻小院**（`courtyard-stage.js`，页面 `#stage`）：打开入口就在——宽窗口（≥1100px）整页是小院，右侧整列是概览与对话记录（独立滚动，员工没往上翻时跟着最新内容），输入框在最下面横贯；窄窗口按上下排。管家在管家台、本人可用的匠人（`GET /v1/assistant/artisans`）在垫子上待命。员工发一句话后对话以流式回执发出：第一帧拿到 trace 标识，进展卡立刻打开并让小院以这件事为焦点（trace 落库前订阅会 404，进展卡每秒重试至多 120 秒）；管家回复逐段出现（没写出字时气泡提示看小院）。一次只演一件事：最新发出的请求，或员工在某张进展卡上点「在小院里看」的那件；进展卡只讲「经过」（天眼里另有执行树），不再各带场景。管家还没动手时头顶「我想想怎么办…」，执行工具、工具完成组织回复（如「处理完成，正在组织回复…」）与流式回话阶段气泡实时同步当前进度；匠人一轮未完时留在上一步的家具旁「想想下一步…」（真实工具往往一眨眼就完）。
- **分层**：`courtyard-model.js` 是纯函数（执行记录 + 细节 → 角色位置、动画节拍、经过条目），`courtyard-art.js` 画角色，`courtyard-scene.js` 只按节拍或终态画 SVG，`courtyard-card.js` 接进进展卡（订阅帧 → 取细节 → 画 → 写经过）。所有文字走 `textContent`，SVG 只放常量画法。
- **事实 → 画面**：管家根 span 是管家；派工 span 让匠人上垫（按包名，最多 5 位）。交代方式：会诊编组 → 圆桌当面，任务承载 → 写信，其余 → 走过去当面说。工具按名称归到家具：等待类 → 小床，`read_*`/文档/知识 → 书架，脚本 → 工作台，报表/看板/趋势 → 看板，带 `.` 或 `__`（连接器、MCP）→ 电脑，其余 → 档案柜。匠人等你时：审批 → 红色「等你盖章」，提问 → 打电话；会诊等裁决 → 管家在圆桌边红色「等你裁决」。派工到终态 → 交回、管家按验收结果打勾或记失败。
- **动画是讲解，事实为准**：快照帧（刷新、重连、已结束）与「减少动效」直接画终态；增量帧播节拍，排完后再对齐到最新记录。
- **经过**：管家的信（任务说明，来自 `GET /v1/assistant/dispatches/{id}`）、匠人每一步的旁白（span 的 `say`；没有时按工具名拼并在「细节」里注明）、提问与代答（带出处）、等盖章、结果摘录、验收五项。点角色只看它，再点回到全部。轮到本人的条目有「去处理」，打开既有的答复卡。
- **舞台皮肤**（[ADR 0039](../decisions/0039-four-surfaces-and-stage.md)，`stage-skins.js`、`skins/`）：舞台的画法是插件，插槽 `stage-skin`。宿主（`courtyard-stage.js`）照旧持有焦点、名册、世界数据、说明行、回话卡与成果看板，经 `XuanpuStage.createScene` 挂本人选的皮肤；皮肤实现上面的场景接口（`cast / settle / play / idle / select / setWorld / restyle / destroy`），可选 `setFeed`（本次执行的 span、派工与编组细节、名册、摘要、等本人的事项、回话）与 `setMode`（`normal` / `dev` 天眼）。舞台条上有「画面」下拉框（多于一个皮肤时）与「天眼」开关；选择存在工作台设置的 `stage_skin`、`stage_mode`，皮肤自己的设置存 `stage_prefs`。换皮肤时卸下旧场景、把此刻的名册、世界数据、姿态与事实补给新场景。
  - 内置两个：`builtin:courtyard`（本节说的小院）与 `builtin:control-center`（三维控制中心：`skins/control-center/`，three.js r160 随平台放在 `/assets/vendor/three/`，选用时才下载；大屏墙是网页元素放进三维，本人可选放哪几块；天眼有回放时间线与单步入参返回）。
  - 业务包自带的皮肤只能是 `sandbox_iframe`，必须声明 `stage.observe`；事实经 postMessage 推过去，皮肤只能请宿主「打开某处」，看单步入参与返回要 `stage.audit`。宿主只认自己挂的 iframe。
  - 选中的皮肤没注册、`supported()` 为假（控制中心要 WebGL 2 与 ≥720px 宽）、挂载出错或自己报告失败时退回小院，舞台条下方写一句原因。
- **换角色**：管家与本次出场的匠人可换样子、颜色、配饰；管家可改称呼（6 字内），匠人名字是包名。存本设备（`localStorage`），存储不可用时只是不记住。
- **降级**：没有 `document.createElementNS` 或小院脚本没加载时，进展卡照旧；派工细节读不到时不出信纸、交代方式按当面说。
- **身份**：退出或切换身份时代际加一，中止在途请求与流，清空概览、卡片、提示与输入；旧代际的异步结果不回填。
- **入口选择**：根路径 `/` 直接返回极简入口页（`v1.enabled` 打开时改为第一版主壳，见上文「页面路由」）；`GET /v1/me` 的 `entry` 不是 `minimal` 时自动切到 `/workspace`。显式访问 `/workspace`（含 `/workspace/<tab>`）与管理后台 `/admin`（含 `/admin/<tab>`）停留在完整控制台，并通过 History API 同步页签路径。旧 `/console/*`、`entry.html`、`index.html`、`?classic=1`、`?admin=1` 均由服务端 307 重定向到对应干净路径。
- **点击概览摘要**在对话里展开对应卡片：今天 → 列表卡；等我处理 → 确认卡、答复卡或按钮卡；进行中 → 进展卡；未读 → 通知卡。

## 提示（`dashboard/tips.py`）

随 `GET /v1/dashboard` 返回，确定性生成、不调模型，最多 3 条。按固定优先级：概览有块读不出时的状态提示（排最前，同一位置）→ 首次使用（主对话没有消息）→ 有事在等本人 → 今天有安排 → 本人可用的匠人（管家开启时，最多 2 个）→ 通用「记一件待办」。管家暂不可用（503）、额度用完（429）等由页面在请求失败时在同一位置补充，并说明概览、通知与「更多」仍可用。

## 开关（`minimal_entry`）

`enabled` 默认 false，`tenants` 默认空，空名单始终关闭；名单内租户必须同时开启 `butler`（配置加载时校验），因为新页的对话只经管家。未启用的租户仍是旧页。

## 已知限制

- 小院的角色设置只存本设备；工具归类按名称猜，业务包不能声明（业务包可以自带整个皮肤，但不能往别的皮肤里加东西）。
- 控制中心的回放用的是派工细节的最终状态（例如回到裁决之前，等你裁决的提示仍在）；trace 只存执行事实，没有每一刻的细节快照。
- 控制中心在没有 WebGL 2 的浏览器、窄于 720px 的窗口里不可选。
- 新建执行安排（非管家起草）、共享事项的成员与资料、交接的文件类动作、下载核验固定成果仍只在「更多」。
- 「等我处理」里的助手草稿最多统计最近 100 条；「未读通知」不含共享事项与协作通知流。
- 系统状态提示里还没有「连接授权过期」与「预算将尽」两类；目前只有概览读不出（服务端）与管家不可用、额度用完（页面）。
- 旧宿主 `courtyard-stage.js` 早已超过 800 行（主干上 1011 行，L12 为藏起能力市场链接与天眼门控又加了 20 行）；它在旧入口下线清单里，随旧入口一起删，不再拆。
- 第一版主壳：旧小院皮肤自己的标签与气泡（「你在窗外」「管家台」等）在英文界面里仍是中文；它们在旧脚本 `courtyard-scene.js` 里，随第 2 波皮肤多语言处理。
- 真实浏览器验收里「各模块在对话内查看与确认」需要真实模型，未执行；其余项见 [验收记录](../guides/releases/2026-11-14-r5e-browser-acceptance.md)。
- 第二版界面（N8）：「等我」里「已改成一直等你定」是推断的（盯守短暂处在 `open` 时会误判）；拦下之后，「看拟稿」展开的拟稿面板里的等待行仍按 `DraftView` 说「到点照这份办」，与上面那行不一致；在等的拟稿卡的 `sign_as` 恒为 `owner`，主人设了「一律署管家」时同意时的署名预览会说成主人的名义（N8-R1）；撤回邀请后 `DraftView` 仍是 `sent`，页面只在本页记住，刷新后「撤回邀请」会再出现、由服务端拒（N8-R2）；`inquiry.open`、`inquiry.cancel` 的表单没有 `list_query`，「更多」里看不到查证列表项（N8-R3）；`rel.*` 常见关系的名字由页面自定，其余原样显示（N8-R4）。
