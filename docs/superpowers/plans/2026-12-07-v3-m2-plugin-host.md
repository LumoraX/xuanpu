# M2 插件出进程与按主人托管实施计划

> 对应设计稿：[M2 插件出进程与按主人托管](../specs/2026-12-06-v3-m2-plugin-host.md)、[W4-0 契约稿](../specs/2026-12-06-w4-0-contracts.md)（第 7、9.2、10、12、14 节）。日期 2026-12-07，分支 `v3/m2-plugin-host`。

## 目标与不变量

1. **按主人隔离的插件生命周期宿主（`OwnerPluginHost`）**：`plugins.installed` 与 `plugins.data` 全走核心 `Storage`（按 `Scope.owner_id` 隔离）与 `BlobStore`；安装验签（官方签名 / 确认风险后的市场外包）、按主人开关、版本升级自动回退、卸载三选一（`keep` / `export` / `delete`）、`PluginDataExportable` 导出与注销清停 worker。
2. **断网沙盒单测（`SandboxTestRunner`）**：草稿代码绝不在宿主进程内 `import`；在断网、剥离宿主环境变量、只读挂包的隔离沙盒独立进程组内运行 `pytest -q`；收集 0 用例强制 `passed=False`；超时按进程组 `SIGKILL` 杀净子孙进程树。
3. **进程外浏览器（`BrowserSandboxPort` + `plugins/browser/`）**：内核进程 0 处 `import playwright`；Playwright 仅在独立 worker 子进程按需加载，缺浏览器二进制时探活返回明确 `browser_runtime_missing`；请求与重定向全程复用 `addresses.py` / `egress.py` 同级 IP 校验拦截内网/回环/云元数据与非 http(s) 协议，结果一律 `trust="external"`。
4. **第一版连接出进程**：为 `feishu`、`google`、`search`、`web` 补齐符合 `PluginManifestV1` 的清单与 stdio JSON-RPC worker 入口，核对 `plugins/artisans/*/xuanpu.yaml`；内核先过闸再按当次调用注入短期 access token，刷新令牌与数据库 DSN 绝不进入 worker 环境变量或磁盘；保持既有 L5/N1/N7 进程内测试全绿。
5. **沙盒底座加固与底线 #9 收口**：`server/kernel/runtime/sandbox.py` 补全进程组强杀兜底、`unreadable_roots` 透传、本机输入只读保护；`server/contexts/workshop/work_tasks/tools.py` 移除进程内 `LocalWorkspaceFS` 的 `file_read`/`file_write` 工具，仅保留沙盒内 `shell_exec`。
6. **关着零影响**：`v3_active("plugin_host")` 为假时组合模块零登记，`/v2/plugins*` 路由返回空 `APIRouter()`。

## 实施步骤

### 步骤 1：沙盒底座加固与底线 #9
- `server/kernel/runtime/sandbox.py`：
  - `ProcessTrackingExecutor` 在 `close()` 与终止进程时补充进程组 `os.killpg(..., SIGKILL)` 兜底；
  - `SandboxProvider.open`、`LocalSandboxProvider.open`、`DockerSandboxProvider.open` 增加 `unreadable_roots: tuple[Path, ...] = ()` 并透传给 `SandboxPolicy`（Docker 端校验/过滤）；
  - `LocalSandboxProvider.open` 在提供 `input_root` 时提供只读输入目录保护（工作区 `inputs` 指向只读挂载/目录，策略将 `input_root` 纳入 `readable_roots` 且保持仅 `workspace` 可写，并防止写穿），同时确保不破坏既有沙盒隔离测试。
- `server/contexts/workshop/work_tasks/tools.py`：移除 `make_file_read_tool` / `make_file_write_tool`，只返回沙盒内 `make_shell_exec_tool`；同步核对 `tests/server/work_tasks/` 与新增 `tests/server/workshop/test_work_tasks_no_host_fs.py`。

### 步骤 2：按主人插件宿主（`server/kernel/plugins/host_v3/`）
- `registry.py`：`plugins.installed` 文档读写、插件归档按版本存入 `BlobStore`、`PluginManifestV1` 校验与版本管理。
- `data_store.py`：`ScopedPluginDataStore`（`plugins.data` 命名空间隔离读写与删除）及 `PluginDataExportable`（导出已装清单与命名空间数据，注销时先停该主人活跃 worker 再删净数据与归档）。
- `lifecycle.py`：`OwnerPluginService` 实现 `OwnerPluginHost`（安装验签、开关、手动回退、升级首次探活/调用失败自动回退到 `previous_version`、卸载 `keep`/`export`/`delete`，发出 `PluginInstalled` / `PluginToggled` / `PluginRolledBack` / `PluginUninstalled` 事件）。
- `ui_assets.py`：查询本主人已启用前端槽位/皮肤描述符（`sandbox_iframe` 无 `allow-same-origin`），并从归档或目录安全读取静态资源，强制严格 `_SANDBOX_CSP` 与 `X-Content-Type-Options: nosniff`。
- `commands.py`：登记 `plugins.toggle`（可撤回）、`plugins.rollback`、`plugins.uninstall` 三条命令（`OWNER_DOMAIN`、`touches={"plugin"}`、全部带 `FormSpec` 归入 `connections` 栏）与 `plugins.installed`、`plugins.ui_descriptors` 两条查询。

### 步骤 3：断网沙盒单测与进程外 Worker 池（`server/kernel/plugins/workers/`）
- `pool.py`：`ScopedWorkerPool` 按 `(owner_id, plugin_id, version)` 懒启动沙盒子进程、stdio JSON-RPC 通信、空闲超 `worker_idle_seconds` 自动回收、崩溃熔断、按主人停止全部 worker。
- `test_runner.py`：`IsolatedPytestRunner` 实现 `SandboxTestRunner`——用 `LocalSandboxProvider`（`network=False`、最小环境、只读挂包、独立临时工作区）以独立进程组跑 `pytest -q`，解析用例统计（`total == 0` 强制 `passed=False`），超时用 `os.killpg` 全杀进程树。
- `connector_worker.py`：进程外连接器 JSON-RPC 宿主，按当次调用参数传入短期凭据、调用完立即丢弃；支持探活与崩溃隔离（读错转受控 `PlatformError`，写/外发异常遵循红线 3 标 `uncertain=True` 由上层记 `unknown`）。
- `browser_client.py`：`SandboxedBrowserClient` 实现 `BrowserSandboxPort`（先在内核侧过闸 + URL 初检，再经 `ScopedWorkerPool` 调 `plugins/browser/worker.py`，结果一律标 `trust="external"`）。

### 步骤 4：进程外浏览器与一方连接出进程
- `plugins/browser/xuanpu.yaml`（`plugin/1` 清单，`isolation: process`）与 `plugins/browser/worker.py`（stdio JSON-RPC，按需 import `playwright`，无二进制时返回 `browser_runtime_missing`；复用 `addresses.py`/`egress.py` 同级 DNS IP 校验与重定向复检，禁止 `file:`/`javascript:`/`data:`，限制 `browser_max_pages`）。
- `plugins/connections/_common/worker_rpc.py` 与 `plugins/connections/{feishu,google,search,web}/{worker.py,xuanpu.yaml}`（严格遵守 `tests/plugins/connections/test_boundaries.py` 边界，不破坏既有进程内插件与测试）。
- `plugins/artisans/*/xuanpu.yaml`：核对与 `artisan.yaml` / `PluginManifestV1` 兼容。
- `server/contexts/connections/adapters/out_of_process.py`：将来源与发送器适配到进程外 `connector_worker`（不越界 import 发送端口类型名，保持 `test_v2_wiring.py` 全绿）。

### 步骤 5：组合根、HTTP 路由与文档同步
- `server/composition/plugin_host.py`：仅在 `v3_active("plugin_host")` 为真时提供 `OwnerPluginHost`、`SandboxTestRunner`、`BrowserSandboxPort`，登记 `plugins.*` 命令/查询、`PluginDataExportable` 与 worker 池生命周期资源；按需桥接进程外连接器。
- `server/api/v2/plugins.py`：仅在 `v3_active(composer, "plugin_host")` 为真时挂载 `GET /v2/plugins`、`POST /v2/plugins/{plugin_id}/toggle`、`POST /v2/plugins/{plugin_id}/rollback`、`DELETE /v2/plugins/{plugin_id}`、`GET /v2/plugins/ui`、`GET /v2/plugins/ui/{plugin_id}/assets/{asset_path:path}`（强制 `_SANDBOX_CSP`）。
- 文档同步：`docs/architecture/http-api.md`（补登记 `GET /v2/plugins/ui/{plugin_id}/assets/{asset_path:path}`）、`docs/architecture/plugins.md`（新建）、`docs/architecture/README.md`（索引）、`docs/product-gap.md`（更新本线条目）。

### 步骤 6：全面验证
- `tests/server/plugin_host/`：`OwnerPluginHostContract` 真实现契约测试（内存 / SQLite / Postgres）、断网沙盒 0 用例/禁网/禁读外盘/超时杀进程树、进程外浏览器 SSRF 与重定向拦截、内核零 `playwright` 静态与 `sys.modules` 动态验证、进程外连接凭据不进环境变量与 L5/N1 回归、升级崩溃自动回退与卸载三选一、HTTP `/v2/plugins*` 与严格 CSP 测试。
- `tests/server/workshop/test_work_tasks_no_host_fs.py`：底线 #9 回归测试。
- 默认与 `XUANPU_TEST_V3=on` 双跑 pytest + ruff + mypy + `scripts/ci/boundaries.sh`。
