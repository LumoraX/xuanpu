# 第三版界面（U1，`web/static/v1/v3/` 等）

> 对应设计稿：[U1 第三版界面](../superpowers/specs/2026-12-06-v3-u1-web.md)，实施计划：[U1 实施计划](../superpowers/plans/2026-12-07-v3-u1-web.md)。契约依据：[W4-0 契约稿](../superpowers/specs/2026-12-06-w4-0-contracts.md)（第 3.3、9、12 节）与 [HTTP 接口](http-api.md)。

第三版界面在不改动「四样画面」（舞台、概览、对话、输入）与第一、二版全部静态门槛（6 个主挂载点、`ROUTES` 9 项、`PAGES` 8 页、`SECTIONS` 10 栏、`cards.js` 与 `v2/*.js` 零改动）的前提下，把第 4 波能力接入主壳 `web/static/v1/`。

## 开关与零差异门控

前端以 `GET /v2/me` 是否返回 `kind` 字段（`"person"` 或 `"organization"`）判定服务端是否开启第三版（`XV1.v3.isV3(me)`）：

- **第三版关着（无 `kind`）**：不渲染组织切换器与横幅、不请求 `/v2/plugins/ui`、不加载 `more/market.js` 与 `more/organization.js`、不在「我」页加载学习洞察/提议/分享区块，首屏与各页 DOM 和请求数与第一、二版逐字一致。
- **第三版开着（有 `kind`）**：按需启用下列能力；任意单个后端子段关着返回 404 时静默隐藏对应区块，控制台零报错。

## 模块与文件布局

| 文件 | 加载方式 | 职责 |
| --- | --- | --- |
| `web/static/v1/locales/v3.zh.js`、`v3.en.js` | 首屏（`v2/*.js` 后、`shell.js` 前） | 第三版中英文案（统一 `v3_` 前缀、键集合完全对称、零禁词） |
| `web/static/v1/v3/org-switch.js` | 首屏 | 顶栏显式「我 / 组织」切换器、当前标签页 `sessionStorage["xv1.active_org"]` 持久化、常驻琥珀色组织身份横幅、输入框占位符同步 |
| `web/static/v1/v3/cards.js` | 首屏 | 向 `XV1.cards.register` 注册 `cross_compartment`、`org_item`、`market_risk`、`skill_proposal` 四张卡，向 `XV1.v2.live.define` 注册现时状态与事件刷新 |
| `web/static/v1/more/market.js` | 按需（`#xv1-manifest`） | 挂在「更多 · 连接」栏：官方市场搜索与一键安装、非官方包风险预检与二次确认安装、已装插件开关/一键退回/三选一卸载（`keep`/`export`/`delete`）、个人视角下创建组织/加入组织/隔间目标与退出 |
| `web/static/v1/more/organization.js` | 按需（`#xv1-manifest`，仅 `me.kind === "organization"`） | `people` 栏席位（成员坐/匠人坐/匠人起草成员复核）、换人交接与签发成员邀请；`matters` 栏组织目标（生效上限 5 条，满额置灰新建并提示）与席位交办进度 |
| `web/static/v1/api.js`、`shell.js` | 首屏（小改） | `/v2/*` 自动注入 `X-Xuanpu-Owner` 头、退出/注销清理 `sessionStorage["xv1.active_org"]`、403 `not_org_admin` 自动回退个人视角、切换时重连事件流并重刷页面 |
| `web/static/v1/more.js` | 按需（小改） | 新增 `XV1.moreV3Sections` 挂载槽，在第三版开启时按栏目加载 `more/market.js` 与 `more/organization.js`，`SECTIONS` 10 栏一字不改 |
| `web/static/v1/me/memory.js`、`me/account.js` | 按需（小改） | 记忆页顶部新增「越用越懂」与「自造技能与匠人版本」区块；账号页新增「主动分享对话（脱敏预览高亮后才可确认）」区块，并在组织视角下隐藏个人账号注销入口防误触 |
| `web/static/v1/stage-host.js` | 首屏（小改） | 请求 `GET /v2/plugins/ui` 挂载第三方 `stage-skin` 皮肤，强制使用 `<iframe sandbox="allow-scripts" referrerpolicy="no-referrer">`（绝不含 `allow-same-origin`），并在第三版下把 `skin_prefs` 并入 `PUT /v2/me/preferences`（后端未放开时回退 `localStorage`） |

## 验证与假服务

- 假服务：`tests/web/v3/mock_v3.py`（支持 `mode="v3"` 个人/组织双视角与 `mode="v2"` 关闭模式）；
- 静态与预算测试：`tests/web/v3/test_static_v3.py`（锁定 `v3/*.js` ≤ 40 KiB、单文件 ≤ 450 行、中英文键对称、零禁词、零非注释 CJK、零 `innerHTML`、按需清单与资源指纹同步）；
- 夹具与行为测试：`tests/web/v3/test_fixtures_v3.py`（四张新卡过 `conversation-message.schema.json`）、`test_org_switch.py`、`test_cards_v3.py`、`test_panels_v3.py`、`test_mock_v3.py`；
- 真浏览器走查：`tests/web/v3/journey_v3.cjs`（由 `tests/web/v3/test_journey_v3.py` 校验语法，并在本机有 Playwright 时执行 360×740 窄屏零溢出与端到端交互检查）。
