# 极简入口（R5-E）

给平台管理员：怎么为某个企业开启员工的极简入口，以及员工看到什么。设计见[极简入口架构](../architecture/minimal-entry.md)。已随 2026-11-15 生产发布部署，所有租户默认关闭（见[R5 生产发布记录](releases/2026-11-15-r5-production.md)）。

## 开启

极简入口依赖管家，管家依赖执行追踪，三者的租户名单要一致：

```yaml
execution_trace:
  enabled: true
  tenants: [acme]
butler:
  enabled: true
  tenants: [acme]
minimal_entry:
  enabled: true
  tenants: [acme]
```

`minimal_entry` 名单里的租户不在 `butler` 名单里时，服务启动时配置校验失败，报「minimal_entry 租户须同时在 butler 中开启」。

## 员工看到什么

> 服务端第一版开关（`v1.enabled`）开着时，`/`（以及跳到 `/` 的 `/console/`）给所有人的都是第一版主壳，不再是下面说的极简入口；旧租户的员工从 `/workspace`（或 `/?classic=1`）进原来的功能页，运营方从 `/admin` 进。开关默认开着；写了 `v1: {enabled: false}` 关掉时一切照下文。

- 打开 `/console/` 自动进入 `/console/entry.html`：上方是概览（今天、等我处理、进行中、未读通知），中间是对话，下面是提示和输入框，页脚是「更多 · 通知 · 退出」。
- 直接说需求。草稿、列表、提问与进展都以卡片出现在对话里，确认与取消仍由本人点击。
- 业务跟进、执行安排、企业连接、共享事项、工作交接与审批都在对话卡片里查看和处理；需要你选择或确认的（授权同意、审批决定、交接给谁和哪些资料）由你本人在卡片里点击。需要选文件、上传或下载核验成果，以及企业微信绑定（会跳到企业微信官方授权页），仍在「更多」完成。
- 「更多」就是原来的功能页（`/console/index.html?classic=1`），模型停用时也能用。
- 宽窗口里整页是常驻的「小院」，右侧是对话记录，输入框在最下面（窄窗口按上下排）：打开就看到管家和你能用的匠人在待命。说一句话后小院马上跟上这件事，管家的回复逐段出现。
- 交给匠人办的事，小院里实时演出：管家写信、当面交代或请到圆桌，匠人去档案柜、电脑、书架、工作台、看板干活，等结果时在小床上眯一会儿。轮到你（盖章、回答、裁决）时那一处变红。
- 舞台下方可以换**画面**：小院（默认）、控制中心（三维指挥舱，管家和匠人是机器人，大屏墙上放你选的几块：事项、日程、项目、动态、队伍、用量），以及企业启用的业务包自带的皮肤。旁边的**天眼**是开发者视图：每个角色头顶标出包名、正在用的工具和耗时，大屏换成运行、事件、用量；控制中心底部还有这次执行的时间线，可以拖回任意一刻回放，点机器人看它这一步说了什么、入参与返回。选哪个画面、开不开天眼、大屏怎么布置都跟着你的账号走；这台电脑画不了控制中心（没有 WebGL 2 或窗口太窄）时自动用小院。自己写一个皮肤见 [写一个舞台皮肤](writing-stage-skins.md)。
- 小院下方「经过」像群聊一样列出每个角色做了什么：管家的信（任务说明）、匠人每一步说的话、提问与代答出处、交回的结果、验收五项。点小院里的角色只看它；轮到你的条目点「去处理」答复。打开天眼后才有「执行树」页签（原来的执行树与瀑布），对话里也才画执行编排图，小院下方的成果看板才有「执行编排 DAG」页签；普通视图只看结果。
- 「换角色」可以换管家和匠人的样子、颜色、配饰，给管家起称呼；只记在这台设备上。浏览器不支持时进展卡只有摘要行，执行树在天眼里看。

## 关闭或回退

把租户从 `minimal_entry.tenants` 去掉并重启，员工打开 `/console/` 回到原页面；不影响数据，概览接口 `GET /v1/dashboard` 仍可用。

## 本节的验证状态

上述行为由 `tests/web/entry_behavior.cjs`（Node 行为测试）与 `tests/server/dashboard` 覆盖。真实浏览器验收脚本是 `scripts/acceptance/r5_minimal_entry_browser.py`，本环境未执行，~~见 R5-E 计划~~（已删除：文档已删）。

## 第一版主壳：对着假服务看页面与验收

第一版主壳（`web/static/v1/`，见[架构](../architecture/minimal-entry.md#第一版主壳webstaticv1)）在服务端打开 `v1.enabled` 时由真服务托管（`/`、`/login`、`/signup`、`/more/*`、`/me/*` 等都返回主壳页面，见[架构](../architecture/minimal-entry.md#第一版主壳webstaticv1)）；开关关着时只对着假服务跑。以下命令在仓库根目录执行。

**起假服务看页面**（只绑 `127.0.0.1`）：

```bash
uv run python -m tests.web.v1.mock_v2 --port 8765          # 可加 --messages 2000（预置历史条数）、--real-clock
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8765/login   # 200（主壳页面）
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8765/v2/me   # 401（没登录）
```

浏览器打开 `http://127.0.0.1:8765/login`，演示账号是 `lin.zhou@example.com`，口令 `xuanpu-demo-2026`。注册、验证邮箱、找回口令发出的链接在 `GET /__mock/outbox` 里；第一位主人的设置链接是 `/setup#token=setup-demo`，邀请链接是 `/signup#token=invite-demo`（各用一次）。`POST /__mock/config`（JSON `{"ack_delay": 8}` 之类）可以改回执与回复的延迟。

**行为测试**（Node 里用假 DOM 跑真脚本，不需要浏览器）：

```bash
uv run pytest -q tests/web
```

**真浏览器验收**（不进 pytest 默认选择；要能监听本机端口、能起 Chromium，Playwright 用本机已有的模块，不加依赖）：

```bash
uv run python tests/e2e/run_v1.py --output /tmp/xuanpu-v1-e2e \
  --playwright-module ~/.npm/_npx/<哈希>/node_modules/playwright [--browser <Chrome 路径>]
```

它起假服务（随机端口），走一遍：邮箱登录 → 交代一句 → 看到服务端回执 → 流里来回复与成果卡 → 天眼开关 → 「更多 · 待办」新建一条再撤回 → 英文注册并验证邮箱后进英文首页；每一步检查普通视图四块都在、没有 DAG 与「新对话」、控制台没有错误、本地存储里没有秘密。截图与日志留在 `--output` 目录。2026-12-02 在本机实际跑的输出（节选）：

```
zh: 邮箱登录成功，首页已出
zh: 普通视图四块都在，lang=zh-CN，顶栏「更多」「我」，无 DAG、无「新对话」
zh: 服务端回执「收到，我在办「帮我比较三家宽带套餐，挑一个最划算的」，办好了第一时间告诉你。」在响应后 4 ms 画出
zh: 流里来了回复「「帮我比较三家宽带套餐，挑一个最划算的」办好了，成果在下面的卡片里。」与成果卡「成果 帮我比较三家宽带套餐，挑一个最划算的：成果 打开」
zh: 打开天眼，看到 17 条事件
zh: 「待办」新建「周五前把物业费交了」（u-0010）并出现在列表里；撤回后显示「已撤回。」，列表里不再有它
zh: localStorage 键 []，sessionStorage 键 []
en: 普通视图四块都在，lang=en，顶栏「More」「Me」，无 DAG、无「新对话」
en: localStorage 键 []，sessionStorage 键 []
v1 journey passed
exit=0
```
