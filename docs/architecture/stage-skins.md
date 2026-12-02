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

## 第一版主壳里的舞台

第一版主壳（`web/static/v1/`）不用旧宿主 `courtyard-stage.js`，自己当宿主，皮肤注册表与小院原样复用：`index.html` 首屏按指纹加载 `plugin-host.js`、`courtyard-art.js`、`courtyard-scene.js`、`stage-skins.js`、`skins/control-center/skin.js` 与 `courtyard.css`（`python -m web.v1_assets` 连同 v1/ 之外的这些资源一起刷新指纹）。

- **事实**（`v1/stage-model.js`）：`XV1.stageModel.reduce(state, stageEvent)` 归并 `/v2` 的舞台事件（`{actor{kind,id}, action, commission_id, at, event_ref, waiting_for_owner}`），按 `at` 排、按 `event_ref` 去重；`toScene(state, t)` 给出 `cast`（`butler`、`artisan:<id>`；主人、连接、系统的事件不上场）、`poses`、`beats`（`{type: "step", …}`，小院不认识会忽略）与按 `commission_id` 的分组。`waiting_for_owner` 的角色 `pose="asking"`、`red`、气泡「等你定」；其余气泡是 `action` 原文，只当文字。
- **宿主**（`v1/stage-host.js`）：先 `GET /v2/stage` 取最近一批与 `last_seq`，再吃主壳共用事件流帧里 `seq > last_seq` 的 `stage` 字段；没有 `event_ref` 的事件不画，每条 `console.warn` 一次。皮肤经 `XuanpuStage.createScene` 挂，没注册、`supported()` 为假、挂载或绘制抛错都退回小院，角上写原因（按主人语言，不用 `XuanpuStage.notice()` 的中文句子）。
- **画质三档**：`high`（要 WebGL 2；选中的皮肤，新事件 `play`）→ `low`（不论选了什么都挂小院，只 `settle` 不播动画）→ `flat`（宿主自己列最近 30 条动作文字）。没有 WebGL 2 直接 `low`；开场 5 秒平均帧时间超过 50 毫秒降一档，角上说明。舞台根元素带 `data-tier`、`data-skin`、`data-tianyan`。
- **偏好**：`XuanpuStage.configure({prefs})` 注入——`load` 读 `/v2/me` 的 `preferences{skin, tianyan}`，`save` 调 `PUT /v2/me/preferences {skin?, tianyan?}`。服务端的皮肤名是小写短名，与插件 ID 互换：`builtin:<名>` ↔ `<名>`，小院是 `courtyard`；`mode === "dev"` ↔ `tianyan: true`。皮肤自己的偏好（`skinPrefs`）第一版只存本机 `localStorage` 的 `xv1.stage.skin_prefs`（存不了就只在内存，记一条警告）。
- **天眼**（`v1/tianyan.js`，按需加载）：右上角「天眼」开关打开时在舞台下半区显示；自己另开一条事件流（`after_seq=0`，请求里没有主人参数），按 `commission_id` 分组（无委托的归「其他」），每个委托一张步骤图（节点 `CommissionOpened`、各 `JobStarted`、`JobAccepted`、`CommissionClosed`；边：开委托 → 首个 job、`relay_from` → 后一个 job、job → 它的 `JobAccepted`；DOM 盒子画，不引库），未知类型只进事件流；载荷只当文字。时间轴 `<input type="range">` 按 `seq` 拖动，用 `stageModel` 从头重放到该处交给皮肤 `settle`，拖到最右回到实时。关掉时天眼容器整个移出 DOM、它的流关上。
