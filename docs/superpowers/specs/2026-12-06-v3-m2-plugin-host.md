# M2 插件出进程与按主人托管

> 属于[第三个版本总设计稿](2026-12-06-v3-program.md)的第 4 波。依据：[产品目标](../../product.md)第 3 节「连接世界：每一项都是插件」、第 7 节「一切皆插件」「隔离」；[目标架构](../../target-architecture.md)第 5 节；[ADR 0030](../../decisions/0030-owner-compartments-and-accounts.md) 第 1 条；[ADR 0034](../../decisions/0034-unified-plugins.md) 第 1–6 条；[ADR 0038](../../decisions/0038-self-evolution.md) 第 4 条；[W4-0 契约稿](2026-12-06-w4-0-contracts.md)第 7、9、10、12 节。日期 2026-12-06，基线 `main@c18c498d`。
>
> 本线彻底兑现红线 1「外来代码不进内核进程」与路线图阶段 7「插件收口」：建立**按主人（`Scope`）隔离的插件生命周期宿主**（安装、逐项授权、按需懒激活、探活与升级失败自动回退、按主人开关、卸载时主人选择保留/导出/删除插件数据），并将**浏览器插件、造匠草稿单测执行、第一版的四个连接（Google、Feishu、Search、Web）全部移出内核进程**运行在沙盒 worker 中；同时一次性修掉沙盒进程树清理、`unreadable_roots` 与旧持久执行进程内文件工具符号链接竞态（路线图底线 #9）。

## 1. 产品依据

- 产品目标第 7 节「做法上的原则」：
  > **一切皆插件**：连接、匠人、技能、皮肤、前后端能力都能独立发布、灰度、一键回退；外来代码不进内核进程。
  >
  > **隔离**：主人与主人之间、组织与组织之间、组织与成员的私人内容之间、连接与连接之间，互相看不到。
- 目标架构第 5.3 节与 ADR 0034 第 2、4 条：
  > 安装（验签、核兼容）→ 授予（主人看见它能读什么、能做什么）→ 激活（按事件懒加载）→ 健康探活 → 升级（新旧版本并行，失败自动回退）→ 停用 → 卸载。卸载时由主人选择：保留数据、导出，还是删除。插件的数据只在自己的命名空间里。

## 2. 范围

**做：**

1. **按主人隔离的插件生命周期宿主（`OwnerPluginHost` 真实现）**：
   - 每位主人（个人或组织）有独立的已装插件表 `plugins.installed` 与插件命名空间数据表 `plugins.data`（存核心文档存储，取代旧全进程单表 `PluginHost` 与旧 `tenant_id` `PluginCollectionStore`）；
   - 主人 A 停用或卸载任何插件，对主人 B 零影响；
   - **按需懒激活与空闲回收**：进程外插件 worker 不在服务启动时全量拉起，而是在首次工具/连接调用时按 `(owner_id, plugin_id, version)` 在沙盒内启动，空闲超 `worker_idle_seconds`（300 秒）自动回收；升级新版本后首次探活或调用崩溃时自动回退到 `previous_version` 并通知主人；
   - **卸载三选一**：`uninstall(..., data_action="keep" | "export" | "delete")`——`keep` 保留 `plugins.data` 供日后重装恢复，`export` 先生成该插件命名空间 JSONL+对象 zip 存入主人资料库再删插件记录，`delete` 物理删净该插件全部命名空间数据。
2. **造匠与插件草稿测试移出进程（`SandboxTestRunner` 真实现）**：
   - 用 `SandboxProvider` 开启**断网（`network=False`）、无宿主环境变量、无 `SecretVault` 访问、只读挂载待测包、独立临时工作区**的沙盒运行 `pytest -q`；
   - 收集的测试用例数 `total == 0` 时强制判 `passed=False`（消灭「没有测试默认通过」的旧漏洞！）；超时强杀整个沙盒进程树。
3. **浏览器插件移出内核进程（`BrowserSandboxPort` 真实现 + `plugins/browser/`）**：
   - 内核进程永不 `import playwright`；Playwright 只在独立沙盒/容器 worker 进程 `plugins/browser/worker.py` 内运行；
   - 强制连接级 DNS 解析防内网/回环/链路本地/云元数据 IP（复用 `plugins/connections/web/egress.py` 同级 IP 校验规则，拦截 302 重定向到内网及 DNS Rebinding），禁止 `file:`/`javascript:`/`data:`，单次最多打开 `browser_max_pages`（2 页），结果一律标 `trust="external"`；只提供只读渲染抽取（写交互在第一至三版不开放自动点击提交，若未来扩展写工具必经内核 `Gate.decide` `confirm`）。
4. **第一版四个一方连接移出内核进程（`plugins/connections/*/worker.py` + `out_of_process.py`）**：
   - 为 `feishu`、`google`、`search`、`web` 补齐符合 W4-0 `PluginManifestV1` 的统一清单，并补齐 `plugins/artisans/*/xuanpu.yaml` 的名片字段；
   - 建立 stdio JSON-RPC / `taifeng.McpStdioClient` 进程外连接器宿主：长期 OAuth 刷新令牌与 API 密钥**绝不放进 worker 环境变量或磁盘**；每次出网先在内核过 `GateCall`（`Gate.decide`），放行后内核向沙盒 worker 按当次调用传入短期 access token 与严格受限的目标主机配置，调用完 `Gate.record`。
5. **沙盒底座加固与底线问题 #9 收口**：
   - `server/kernel/runtime/sandbox.py`：① 本机沙盒子进程以独立进程组（`start_new_session=True`）启动，超时与 `close()` 时对整个进程组发 `SIGKILL`（`os.killpg`），杜绝孤儿孙进程残留；② `SandboxProvider.open` 透传 `unreadable_roots` 到 `taifeng_sandbox.SandboxPolicy`；③ 本机沙盒输入目录只读保护；
   - `server/contexts/workshop/work_tasks/tools.py`：移除进程内 `LocalWorkspaceFS` 的 `make_file_read_tool` / `make_file_write_tool`（与 L9 `SandboxJobExecutor` 对齐，只保留沙盒内 `shell_exec`），彻底消灭路线图第 1 节底线 #9 的 TOCTOU 符号链接竞态！
6. **UI 插件查询 `/v2/plugins/ui`、领域命令与表单、HTTP `/v2/plugins*`、`Exportable`**。

**不做：**

- 官方市场检索与 Ed25519 归档验签（归 M1；本线 `OwnerPluginHost.install` 消费 M1 传来的已验签结果或 `risk_accepted` 标志）；
- 造匠草稿的 AI 编写与 L3 行为评测（归 E1，E1 调本线的 `SandboxTestRunner` 跑 L2）；
- 前端市场页面与 iframe 挂载 JS（归 U1，U1 调本线的 `GET /v2/plugins/ui`）。

## 3. 消费的契约

| 用什么 | 出处 | 测试用的假实现 |
| --- | --- | --- |
| `OwnerPluginHost`、`SandboxTestRunner`、`BrowserSandboxPort`、`PluginManifestV1` | `server/kernel/plugins/ports.py`、`spec/plugin.py`（W4-0） | 本线是真实现，过 `OwnerPluginHostContract` |
| `SandboxProvider`、`taifeng.McpStdioClient`、`taifeng_sandbox` | `server/kernel/runtime/sandbox.py`、`external/` | 本机沙盒与受控子进程 worker |
| `TokenService`、`PluginSettingsService`、`Gate` | `server/contexts/connections/`、`server/kernel/gate/ports.py` | 内存存储 + `TableGate(table="v3")` |
| `Storage`、`BlobStore`、`Exportable` | `server/kernel/storage/ports.py`、`export.py` | 内存 / SQLite / Postgres 存储 |

## 4. 产出

- **端口**：`OwnerPluginHost`、`SandboxTestRunner`、`BrowserSandboxPort`；当 `v3_active("plugin_host")` 且 `out_of_process_connections=True` 时，将进程外连接器源桥接进连接上下文；登记 `PluginDataExportable`。
- **事件**：`plugins.PluginInstalled`、`PluginToggled`、`PluginRolledBack`、`PluginUninstalled`。
- **命令与表单**（「更多 · 连接」`connections` 栏，`OWNER_DOMAIN`，`touches={"plugin"}`，只许主人/组织管理员）：
  - `plugins.toggle`（`plugin_id`、`enabled: bool`；可撤回）；
  - `plugins.rollback`（`plugin_id`；退回 `previous_version`）；
  - `plugins.uninstall`（`plugin_id`、`data_action: Literal["keep","export","delete"]`）。
  - 查询：`plugins.installed`、`plugins.ui_descriptors`。
- **HTTP**（`server/api/v2/plugins.py`）：
  - `GET /v2/plugins`、`POST /v2/plugins/{plugin_id}/toggle`、`POST /v2/plugins/{plugin_id}/rollback`、`DELETE /v2/plugins/{plugin_id}?data_action=...`、`GET /v2/plugins/ui`、以及沙盒皮肤静态资源按主人授权读取路由 `GET /v2/plugins/ui/{plugin_id}/assets/{asset_path:path}`（强制 `_SANDBOX_CSP` 头）。
- **`Exportable`**：`PluginDataExportable` 导出本主人的 `plugins.installed` 清单与 `plugins.data` 命名空间记录，注销主人时先停止该主人名下所有活跃沙盒 worker，再删净归档缓存与文档。

## 5. 设计

### 5.1 代码结构

```
server/kernel/plugins/
  ports.py                  （W4-0 冻结）
  events.py                 （W4-0 冻结）
  host_v3/
    __init__.py
    registry.py             按 Scope 隔离的插件归档与版本存储（BlobStore + plugins.installed）
    lifecycle.py            OwnerPluginService（实现 OwnerPluginHost：安装/开关/探活/自动回退/卸载三选一）
    data_store.py           ScopedPluginDataStore（plugins.data 命名空间隔离 + Exportable）
    ui_assets.py            按主人已启用皮肤/槽位描述符与强制 CSP 资产输出
    commands.py             plugins.* 命令、查询与 FormSpec
  workers/
    __init__.py
    pool.py                 ScopedWorkerPool：按 (owner_id, plugin_id) 懒启动沙盒子进程、空闲回收、崩溃熔断
    connector_worker.py     进程外连接器 JSON-RPC / MCP 宿主（按次短期凭据注入，零长期密钥驻留）
    test_runner.py          IsolatedPytestRunner（实现 SandboxTestRunner：断网沙盒跑 pytest，0 用例判败）
    browser_client.py       SandboxedBrowserClient（实现 BrowserSandboxPort，过闸 + SSRF IP 复核）
plugins/browser/
  xuanpu.yaml               isolation: process 的一方浏览器插件清单
  worker.py                 独立子进程内按需加载 Playwright、拦截内网 IP 重定向、只抽可见文本
server/contexts/connections/adapters/
  out_of_process.py         将 CalendarSource / MailReader / OutboundSender 等委托给 connector_worker
```

### 5.2 长期凭据零驻留与崩溃隔离

```
内核进程                                     沙盒连接器 Worker 子进程（无 SecretVault、无数据库句柄）
  │ 1. GateCall 过闸 Gate.decide                    │
  │ 2. TokenService 取短期 access_token             │
  │ 3. stdio 单次请求 {op, args, access_token} ────▶│ 4. 只允许访问清单白名单主机（沙盒网络策略限制）
  │◀── 5. 返回结构化结果（不含凭据） ────────────────│ 5. 请求结束立即丢弃内存中的 access_token
  │ 6. Gate.record 留痕                             │
```

- 即使某个连接插件或浏览器 worker 因解析畸形外部响应而崩溃（或内存泄漏被 cgroup/ulimit 杀死），内核主进程事件循环不受任何影响，`ScopedWorkerPool` 捕获子进程退出码后对明确未发出的读操作返回受控 `PlatformError`，对写/外发操作遵循红线 3 记 `outcome="unknown"` 停下等人，绝不自动重发。

## 6. 验收

1. **`OwnerPluginHostContract` 全过**（内存、SQLite、Postgres）。
2. **主人间完全隔离**：主人 A 安装插件 P、写入命名空间数据、再停用并 `uninstall(data_action="delete")`，主人 B 同名插件 P 的启用状态、活跃 worker 与命名空间数据毫发无损。
3. **内核进程零外来代码静态与动态验证**：
   - AST 扫描 `server/`：内核服务代码中 0 处 `import playwright`（旧 `builtin/browser_plugin.py` 保持默认关闭不导入，第三版浏览器只走 `plugins/browser/worker.py` 子进程）；
   - 检查内核主进程 `sys.modules`：调用 `BrowserSandboxPort.read_rendered` 与 `SandboxTestRunner.run_pytest` 前后，主进程 `sys.modules` 中不含 `playwright` 与待测草稿模块。
4. **断网沙盒跑测试（`SandboxTestRunner`）**：① 草稿无 `tests/test_*.py`（0 用例）→ `passed=False`；② 草稿测试尝试连接 `1.1.1.1:80` 或读取宿主环境变量中的假 API Key / 读取工作区外文件 → 连接失败、读不到宿主密钥与外部文件；③ 恶意测试 `os.fork()` 后台 `sleep 999` 并超时 → 超时返回后宿主上子孙进程 0 残留（进程组全杀验证！）。
5. **进程外浏览器 SSRF 防护**：请求 `http://127.0.0.1/`、`http://169.254.169.254/latest/meta-data/` 以及公网 URL `302` 跳转到 `10.0.0.1` 的页面，全部被 worker 拒绝且返回 `trust="external"` 错误码，0 字节内网响应进入观测。
6. **第一版连接出进程回归**：在 `v3.plugin_host.enabled=True`、`out_of_process_connections=True` 下，跑第一版 L5（读日历/待办/邮件/搜索）与第二版 N1/N7（发信/回邀请/读网页）核心契约用例全部通过；检查连接 worker 子进程 `/proc/<pid>/environ`（或 `ps eww`）不含 refresh token 与数据库 DSN。
7. **升级失败自动回退与卸载三选一**：插件从 `1.0.0` 升级到故意启动即崩溃的 `1.1.0`，首次调用探活失败后自动切回 `1.0.0` 并正常响应；验证 `uninstall` 的 `keep`（重装数据还在）、`export`（资料库多一份导出 zip）、`delete`（数据清零）。
8. **底线 #9 回归测试**：`tests/server/workshop/test_work_tasks_no_host_fs.py` 验证 `office_tools` 不再暴露宿主进程内 `LocalWorkspaceFS` 读写工具。

对第三版总验收的贡献：直接兑现 **B5**。

## 7. 风险与开放问题

| # | 问题 | 建议的默认 |
| --- | --- | --- |
| 1 | 每次连接调用拉起 Python 子进程会不会太慢（冷启动几百毫秒） | `ScopedWorkerPool` 按 `(owner_id, plugin_id)` 复用热 worker（空闲 300s 才回收），热调用经本地管道延迟 < 3ms；只有短期 access token 按每次 RPC 请求参数传入、不在 worker 全局缓存 |
| 2 | 自托管个人电脑没装 Playwright 浏览器二进制怎么办 | `BrowserSandboxPort` 是按需可选插件：未装浏览器二进制时探活返回明确错误码 `browser_runtime_missing`，不影响内核启动与 `WebReader`（`trafilatura` 静态网页读取照常可用） |

## 8. 契约变更请求

（初稿无。）
