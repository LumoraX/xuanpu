# 写一个舞台皮肤

入口页上那块「管家和匠人此刻在做什么」的舞台，画法是插件（[ADR 0028](../decisions/0028-stage-skin-slot.md)）。平台自带两个：小院（二维、默认）和控制中心（三维）。这篇讲怎样随业务包发布你自己的一个。

完整可运行的样例在 [`examples/stage-skin-demo/`](../../examples/stage-skin-demo/)：一张「值班看板」，一个 HTML 文件，不到 150 行。

## 员工怎么用

舞台下方那一行有：

- **画面**下拉框：有不止一个皮肤时出现，选了就换。选择跟着账号走，换台电脑还在。
- **天眼**：开发者视图。普通视图只讲结果；天眼里能看到每一步、谁在什么时候做了什么，控制中心还能把这次执行拖回任意一刻回放。天眼只看本人自己的数据，不是管理员功能。

这台电脑画不了选中的皮肤（例如没有 WebGL 2、窗口太窄），或者皮肤没加载上，舞台会退回小院，并在下方说明一句。

## 第一步：在清单里声明

```yaml
spec:
  ui:
    dir: ui
    plugins:
      - id: duty-board
        title: 值班看板                 # 出现在「画面」下拉框里
        slot: stage-skin
        mode: sandbox_iframe          # 舞台皮肤只能跑在沙盒 iframe 里
        entry: duty-board/index.html
        bridgePermissions:
          - stage.observe             # 必须：收到执行事实
          - stage.audit               # 可选：天眼里看某一步的入参与返回
```

字段规则见 [业务包规范 · `spec.ui`](../architecture/package-spec.md#specui可选)。

## 第二步：写页面

皮肤跑在 `sandbox="allow-scripts"` 的 iframe 里：拿不到登录态和页面，不能自己发请求，不能加载外网脚本。它和宿主只靠 postMessage 说话。

页面加载好以后先告诉宿主：

```js
parent.postMessage({ type: "xuanpu:stage_intent", intent: "ready" }, "*");
```

宿主收到 `ready` 才开始发消息，并且会先把此刻的全部状态补发一遍。之后每次事实变化，你都会收到 `{ type: "xuanpu:stage", op, data }`：

| `op` | `data` | 什么时候来 |
| --- | --- | --- |
| `init` | `{ plugin_id, mode, prefs, permissions }` | 连上时；`prefs` 是你上次存的设置 |
| `cast` | `["butler", "包名", …]` | 谁在场：管家加本人可用的匠人 |
| `settle` | `{ 角色: 姿态 }` | 此刻每个人在哪、在干什么（见下表）；以它为准 |
| `play` | `[节拍, …]` | 一段变化的讲解（派活、开工、交回……），画不出来可以不画 |
| `world` | `{ todos, events, reminders, matters, booksCount, artisans, … }` | 本人的待办、日程、提醒、项目，名册（含中文名） |
| `feed` | 完整事实（见下） | 每次事实变化 |
| `mode` | `"normal"` 或 `"dev"` | 本人切换天眼时 |
| `select` | 角色键或 `null` | 宿主里选中了某个角色 |

姿态（与小院同一套词汇）：

| 字段 | 取值 | 含义 |
| --- | --- | --- |
| `at` | `home` / `station` / `table` | 在自己的位置 / 在某个工位 / 在指挥台（会诊、等你裁决） |
| `station` | `books` 资料、`computer` 外联、`cabinet` 卷宗、`bench` 工坊、`tv` 看板、`bed` 休息 | 在哪个工位 |
| `pose` | `working` / `asking` / `sleeping` / `null` | 干活 / 等你 / 休息 |
| `face` | `open` / `happy` / `closed` / `dizzy` | `dizzy` 表示这件事没办成 |
| `bubble` | 文字或 `null` | 头顶那句话，例如「等你盖章」 |
| `red` | 布尔 | 要本人处理 |

`feed` 是本次执行的全部事实，适合要自己算的皮肤（时间线、甘特图、统计）：

```js
{
  version: 1,
  mode: "normal",
  trace: { trace_id, title, active },          // 没有焦点时为 null
  spans: [ /* 每一步：span_id、parent_span_id、kind、name、state、started_at、ended_at、say、input_tokens、output_tokens… */ ],
  dispatches: { 派工单号: { instruction, result, items, checks, … } },
  groups: { 编组号: { … } },
  roster: [ { package, name, description } ],
  summary: { state, artisans, tools, seconds },
  open_items: [ { pending_id, kind, question } ],   // 等本人处理的事
  reply: "管家最后一句回话",
  step: "管家此刻在做的那一步"
}
```

## 第三步：把点击交回宿主

皮肤自己不能做任何操作，只能请宿主做。发 `{ type: "xuanpu:stage_intent", intent, … }`：

| `intent` | 字段 | 宿主做什么 |
| --- | --- | --- |
| `select` | `key` | 选中这个角色，展开它的进展 |
| `station` | `key`（`books` / `cabinet` / `tv`） | 打开书架 / 项目 / 看板 |
| `open` | `target`：`people`、`matters`、`files`、`todos`、`reminders`、`pending:<id>` | 打开对应抽屉；`pending:<id>` 打开那张待处理卡，由本人在宿主里确认 |
| `prefs` | `value`（对象，序列化后 ≤ 4 KB） | 存你自己的设置，跟着本人的账号走 |
| `idle` | | 你播完了 `play` 的动画（不回也行，宿主最多等 4 秒） |
| `audit` | `reqId`、`trace_id`、`span_id` | 要某一步的入参与返回；需要 `stage.audit`。结果以 `{ type: "xuanpu:stage", op: "audit", reqId, data }` 回来，没权限时带 `error` |

宿主只认它自己挂上的那个 iframe 发来的消息；不认识的 `intent` 与 `target` 一律忽略。

## 第四步：校验、发布、试用

```bash
uv run xuanpu validate examples/stage-skin-demo
```

校验会扫描 `ui/` 下的文件（不得访问 `document.cookie`、`window.top`、外链脚本，不得自己发请求）。照常打包上架、启用这个业务包以后，本租户的员工在「画面」下拉框里就能选到它。

## 想做内置皮肤

平台自带的皮肤在页面里运行，用 `XuanpuPluginHost.register({ plugin_id, title, slot: "stage-skin", skin: { create(host, ctx), supported?() } })` 注册，`create` 返回实现场景接口的对象（`cast / settle / play / idle / select / setWorld / restyle / destroy`，可选 `setFeed / setMode`）。参考 `web/static/stage-skins.js` 里的小院与 `web/static/skins/control-center/`。协议全文见 [舞台皮肤设计](../superpowers/specs/2026-11-28-stage-skins-design.md)。
