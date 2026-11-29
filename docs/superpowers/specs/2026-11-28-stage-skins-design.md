# 舞台皮肤：管家与匠人在做什么，谁都可以自己画

日期：2026-11-28 · 状态：已实现（[ADR 0028](../../decisions/0028-stage-skin-slot.md)）

## 意图

入口页上「管家和匠人此刻在做什么」那块舞台，过去只有一种画法：R7 小院。用户要的是：

- 普通用户只看结果；开发者打开「天眼」看全部：每一步、谁在什么时候做了什么，可以回放。两种视图由本人切换，不是管理员功能，只看自己的数据。
- 画法本身是插件。小院是一个皮肤，三维控制中心是另一个皮肤，任何人都可以写自己的皮肤。

## 目标与非目标

目标：

1. 舞台变成一个插槽 `stage-skin`，一次挂一个皮肤；本人选用哪个皮肤、用普通还是天眼视图，跟着账号走（换设备还在）。
2. 皮肤只负责画；数据、焦点、回话卡、成果看板仍由舞台宿主负责，所有皮肤拿到的是同一份事实。
3. 两级皮肤，与 ADR 0027 的前端插件安全模型一致：
   - 内置皮肤（平台自带）在页面里运行：小院、控制中心。
   - 匠人包带的皮肤只能在 `sandbox="allow-scripts"` 的 iframe 里运行，拿不到登录态和页面 DOM，数据经 postMessage 推给它。
4. 控制中心按第七版原型（`prototypes/2026-11-28-control-center-v7.html`）落地，数据换成真实执行记录。

非目标：

- 不改 trace、派工、编组的后端模型与接口；不新增后端数据。
- 不做皮肤市场与评分；第三方皮肤沿用现有匠人包上架流程。
- 不让皮肤直接发写操作。皮肤只能「请宿主打开某处」，真正的操作仍在宿主的原生界面里完成。

## 契约（皮肤协议 v1）

### 皮肤与宿主的分界

宿主（`courtyard-stage.js`）照旧持有：焦点、名册、世界数据（待办、日程、提醒、项目）、说明行、回话卡、成果看板、进展抽屉。
皮肤是一个「场景」：宿主把事实交给它，它负责画，用户在画面里点了什么再告诉宿主。

这条线就是 R7 已有的场景接口，原样保留，小院不用改画法就成了第一个皮肤。

### 场景接口（必须实现）

| 方法 | 含义 |
| --- | --- |
| `cast(keys)` | 在场的角色：`"butler"` 加匠人包名 |
| `settle(poses)` | 直接对齐到事实。`poses[key] = {at:"home"\|"station"\|"table", station, pose:"working"\|"asking"\|"sleeping"\|null, face, prop, itemKey, bubble, red}` |
| `play(beats)` | 播一段动画节拍（`brief`、`work`、`return`、`ask` 等，来自 `Courtyard.model.diff`）；画不出来的节拍可以忽略 |
| `idle()` | 返回 Promise，动画播完时兑现 |
| `select(key)` | 选中一个角色 |
| `setWorld(patch)` | 世界数据：`{todos, events, reminders, matters, booksCount, artisans}`，字段可以只来一部分 |
| `restyle()` | 角色外观变了，重画 |
| `destroy()` | 卸载，释放一切 |

工位名：`books`（资料）、`computer`（外联）、`cabinet`（卷宗）、`bench`（工坊）、`tv`（看板）、`bed`（休息）。

### 可选接口

| 方法 | 含义 |
| --- | --- |
| `setFeed(feed)` | 完整事实，给要自己算的皮肤（例如天眼的时间线） |
| `setMode(mode)` | `"normal"` 或 `"dev"` |
| `theme()` / `setTheme(id)` | 皮肤自己的变体（如小院的「小院 / 四合院 / 故宫」） |

`feed` 的形状：

```js
{
  version: 1,
  mode: "normal" | "dev",
  trace: { trace_id, title, active } | null,
  spans: [/* GET /v1/traces/{id}/events 里的 span，原样 */],
  dispatches: { [dispatch_id]: /* GET /v1/assistant/dispatches/{id} */ },
  groups: { [group_id]: /* GET /v1/assistant/groups/{id} */ },
  roster: [/* GET /v1/assistant/artisans 的 items */],
  summary: { state, artisans, tools, seconds },
  open_items: [{ pending_id, kind, question }],
  reply: "管家最后一句回话",
  step: "管家此刻在做的那一步"
}
```

### 宿主给皮肤的上下文（`create(host, ctx)`）

| 字段 | 含义 |
| --- | --- |
| `look(key)` | 角色外观（物种、颜色、配饰、名字），小院用 |
| `onSelect(key)` | 用户点了某个角色 |
| `onStationClick(key)` | 用户点了某个工位：`books` 打开书架、`cabinet` 打开项目、`tv` 打开看板 |
| `open(target)` | 请宿主打开：`people`、`matters`、`files`、`todos`、`reminders`、`pending:<id>` |
| `mode` | 当前视图 |
| `prefs` | `{ get(), set(obj) }`，本皮肤自己的设置（例如控制中心的大屏布置），跟着账号走 |
| `audit(traceId, spanId)` | 天眼里看某一步的入参与返回（Promise） |

### 注册

内置皮肤：

```js
XuanpuPluginHost.register({
  plugin_id: "builtin:control-center",
  title: "控制中心",
  slot: "stage-skin",
  skin: {
    supported: () => true,            // 可选：这台设备能不能跑（例如要 WebGL 2）
    create: (host, ctx) => scene,
  },
});
```

匠人包里的皮肤，在 `xuanpu.yaml` 的 `spec.ui.plugins` 里声明：

```yaml
- id: my-skin
  title: 我的舞台
  slot: stage-skin
  mode: sandbox_iframe
  entry: index.html
  bridgePermissions: [stage.observe]      # 必须；要看每一步的入参与返回再加 stage.audit
```

### iframe 皮肤的消息

宿主 → 皮肤：`{ type: "xuanpu:stage", op, data }`，`op` 是 `init`、`cast`、`settle`、`play`、`world`、`select`、`feed`、`mode`、`prefs`。
皮肤 → 宿主：`{ type: "xuanpu:stage_intent", intent, ... }`：

| intent | 字段 | 含义 |
| --- | --- | --- |
| `ready` | | 皮肤加载好了，宿主补发当前全部状态 |
| `select` | `key` | 点了角色 |
| `station` | `key` | 点了工位 |
| `open` | `target` | 请宿主打开某处 |
| `prefs` | `value` | 保存本皮肤的设置 |
| `idle` | | 动画播完 |
| `audit` | `reqId, trace_id, span_id` | 要某一步的入参与返回，需要 `stage.audit`；结果以 `{type:"xuanpu:stage", op:"audit", reqId, data}` 回 |

没有 `stage.observe` 的 iframe 皮肤不会被挂上。宿主只认自己挂的那个 iframe 发来的消息。

### 存在哪

本人的选择存在工作台设置（`/v1/workspace/settings`，按租户加用户）：

- `stage_skin`：皮肤插件 ID，空表示默认小院。
- `stage_mode`：`normal` 或 `dev`。
- `stage_prefs`：`{ 插件ID: 对象 }`，每个皮肤一份，序列化后不超过 4 KB。

### 退路

选中的皮肤没注册、`supported()` 为假或创建时报错，宿主改挂小院，并在说明行写一句原因。小院本身没有 WebGL 依赖，任何设备都能显示。

## 控制中心皮肤

- 场景：舱室、指挥台、四个工位（资料库、外联台、卷宗、工坊）、匠人待命舱、大屏墙。匠人数量随名册变化，待命舱按人数排开。
- 写实渲染全部用代码生成，引擎是 three.js r160，**随平台放在 `/assets/vendor/three/`，不从外网加载**；只在选用这个皮肤时才下载。
- 普通视图：大屏墙上放「事项」（最要紧的一件放大：等你裁决的、正在办的、你的待办）、「日程」、「项目」，本人可以选放哪几块、谁是主屏。
- 天眼：大屏换成运行、事件、用量；机器人头顶标出包名、当前工具和耗时；底部是本次执行的时间线，可以拖到任意一刻回放；点机器人看它这一步的说明、入参与返回。
- 不支持 WebGL 2 或窗口太窄时，`supported()` 为假，宿主改挂小院。

## 考虑过的做法

- **把舞台整个交给皮肤**（含回话卡、成果看板）：皮肤自由度最大，但每个皮肤都要重做待办勾选、文件预览、待处理按钮，第三方皮肤还得拿到写权限。否。
- **只给皮肤原始 spans，让它自己算**：协议最小，但每个皮肤都要重新理解派工、编组、等待的含义，画出来的事实会不一致。改为两层都给：算好的 `poses`/`beats` 加可选的原始 `feed`。
- **第三方皮肤也在页面里跑**：写起来最方便，但能读到登录态与页面 DOM，违反 ADR 0027 的前端安全模型。否。

## 影响到的文档

- `docs/architecture/minimal-entry.md`：小院一节改为「舞台与皮肤」。
- `docs/decisions/0028-stage-skin-slot.md`：新增插槽与两级皮肤的决定。
- `docs/guides/`：新增「写一个舞台皮肤」。
- `spec/manifest.py`：`UiPluginSpec.slot` 增加 `stage-skin`，桥权限增加 `stage.observe`、`stage.audit`（向后兼容的增加）。
