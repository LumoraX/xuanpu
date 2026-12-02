# 舞台皮肤（活文档）

舞台是入口页上「管家和匠人正在做什么」那块画面；画法是皮肤，经 `stage-skin` 槽位挂载，默认是小院（[ADR 0039](../decisions/0039-four-surfaces-and-stage.md)）。本文是宿主与皮肤之间的协议，写法见[写一个舞台皮肤](../guides/writing-stage-skins.md)。

代码：宿主 `web/static/courtyard-stage.js`，皮肤选择与挂载 `web/static/stage-skins.js`，内置皮肤 `web/static/courtyard-*.js`（小院）与 `web/static/skins/control-center/`（控制中心）。

## 皮肤协议 v1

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

偏好的读写是注入的：`XuanpuStage.configure({prefs})`，`prefs = {load(): Promise<{skin, mode, skinPrefs} | null>, save(patch): Promise}`，`patch` 的键只有 `skin`、`mode`、`skinPrefs`；`load` 返回 `null` 表示没读到，不改当前选择；`save` 失败交给页面的 `report`（没有就记到控制台）。不调 `configure` 时（旧入口）默认实现存在工作台设置（`/v1/workspace/settings`，按租户加用户），字段对应如下：

- `stage_skin`（`skin`）：皮肤插件 ID，空表示默认小院。
- `stage_mode`（`mode`）：`normal` 或 `dev`。
- `stage_prefs`（`skinPrefs`）：`{ 插件ID: 对象 }`，每个皮肤一份，序列化后不超过 4 KB。

### 退路

选中的皮肤没注册、`supported()` 为假或创建时报错，宿主改挂小院，并在说明行写一句原因。小院本身没有 WebGL 依赖，任何设备都能显示。

## 控制中心皮肤

- 场景：舱室、指挥台、四个工位（资料库、外联台、卷宗、工坊）、匠人待命舱、大屏墙。匠人数量随名册变化，待命舱按人数排开。
- 写实渲染全部用代码生成，引擎是 three.js r160，**随平台放在 `/assets/vendor/three/`，不从外网加载**；只在选用这个皮肤时才下载。
- 普通视图：大屏墙上放「事项」（最要紧的一件放大：等你裁决的、正在办的、你的待办）、「日程」、「项目」，本人可以选放哪几块、谁是主屏。
- 天眼：大屏换成运行、事件、用量；机器人头顶标出包名、当前工具和耗时；底部是本次执行的时间线，可以拖到任意一刻回放；点机器人看它这一步的说明、入参与返回。
- 不支持 WebGL 2 或窗口太窄时，`supported()` 为假，宿主改挂小院。
