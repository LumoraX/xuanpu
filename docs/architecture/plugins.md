# 插件出进程与按主人托管（M2）

> 对应设计稿：[M2 插件出进程与按主人托管](../superpowers/specs/2026-12-06-v3-m2-plugin-host.md)、[W4-0 契约稿](../superpowers/specs/2026-12-06-w4-0-contracts.md)第 7、10、12 节；[ADR 0034](../decisions/0034-unified-plugins.md)。
>
> 开关：`v3.enabled` 与 `v3.plugin_host.enabled`（且第一、二版开关均开着）时生效；关着时组合模块零登记、`/v2/plugins*` 路由一律 404。

## 1. 按主人隔离的插件宿主（`server/kernel/plugins/host_v3/`）

- **存储集合与归档**：已装插件记录存核心文档集合 `plugins.installed`，插件命名空间数据存 `plugins.data`（文档键 `<plugin_id>:<key>`），归档 zip 存核心 `BlobStore`（键 `plugins/archives/<plugin_id>/<version>.zip`），三者均经 `Storage` 强制按 `Scope.owner_id` 隔离；主人 A 安装、开关、升级或卸载对主人 B 零影响。
- **生命周期（`OwnerPluginService` 实现 `OwnerPluginHost`）**：
  - `install`：先解析 `PluginManifestV1`（兼容旧 `xuanpu/v1`），给了签名必经 Ed25519 验签（验不过抛 `PluginSignatureInvalid`，哪怕 `risk_accepted=True`）；官方根公钥签发记 `official_market`，第三方或无签名需 `risk_accepted=True` 才装成 `external_confirmed`（否则抛 `PluginRiskNotAccepted`）；同版本重装抛 `ConflictError`，不同版本升级自动把旧版记入 `previous_version` 与 `previous_blob`。
  - `set_enabled`：按主人开关，停用时立即经 `ScopedWorkerPool.stop_plugin` 回收该主人的该插件活跃 worker。
  - `rollback_plugin` / `probe_or_auto_rollback`：支持一键手动退回 `previous_version`（只退一步），以及升级后首次探活失败时自动回退到上一版本并发 `plugins.PluginRolledBack`。
  - `uninstall(..., data_action="keep" | "export" | "delete")`：先停活跃 worker；`keep` 保留 `plugins.data` 供重装恢复，`export` 生成含 `manifest.json` 与 `data.jsonl` 的导出 zip 存入主人资料库 `VaultApi`（或默认 `BlobStore`）返回 `export_ref` 后删数据，`delete` 物理删净。
- **导出与注销（`PluginDataExportable`）**：导出本主人的 `plugins/installed` 与 `plugins/data`；注销主人时先停止该主人名下全部活跃沙盒 worker，再删净归档对象与文档。
- **前端槽位与严格 CSP（`ui_assets.py`）**：`GET /v2/plugins/ui` 只返回本主人已启用的前端/皮肤插件，挂载模式固定 `sandbox_iframe`、`sandbox="allow-scripts"`（绝不带 `allow-same-origin`）；`GET /v2/plugins/ui/{plugin_id}/assets/{asset_path:path}` 直接从归档 zip 内存读取静态资源，拦截路径穿越，强制返回 `Content-Security-Policy`（`default-src 'none'; connect-src 'none'; ...`）与 `X-Content-Type-Options: nosniff`。

## 2. 断网沙盒单测与进程外 Worker 池（`server/kernel/plugins/workers/`）

- **`ScopedWorkerPool`（`pool.py`）**：按 `(owner_id, plugin_id, version)` 懒启动本机沙盒子进程（行分隔 JSON-RPC 2.0 over stdio），仅传最小环境变量 `handle.process_env()` 与只读 `PYTHONPATH`；空闲超 `worker_idle_seconds`（默认 300s）自动回收；超时或崩溃立即按进程组强杀（`os.killpg(..., SIGKILL)`）并从池中摘除，不拖垮内核主事件循环。
- **`IsolatedPytestRunner`（`test_runner.py`，实现 `SandboxTestRunner`）**：绝不在宿主进程内 `import` 草稿模块；经 `LocalSandboxProvider.open_directory(..., network=False)` 在独立临时工作区与进程组内运行 `pytest -q`；收集到 0 条测试强制 `passed=False`；超时调用 `kill_process_group` 全杀整个子孙进程树。
- **`SandboxedBrowserClient`（`browser_client.py`，实现 `BrowserSandboxPort`）与 `plugins/browser/`**：内核进程 0 处 `import playwright`；Playwright 仅在独立子进程 `plugins/browser/worker.py` 按需导入，未安装 Playwright 或浏览器二进制时探活返回明确错误码 `browser_runtime_missing`（不影响内核启动与静态网页读取）；内核与 worker 双侧复用 `addresses.py` / `egress.GuardedBackend` 连接级 DNS 解析校验，拦截回环、内网、链路本地、云元数据 IP、非 http(s) 协议及 302 重定向到内网，结果恒标 `trust="external"`。
- **一方连接出进程（`plugins/connections/{_common,feishu,google,search,web}/` 与 `server/contexts/connections/adapters/out_of_process.py`）**：为四个一方连接补齐 `plugin/1` 统一清单 `xuanpu.yaml` 与 stdio JSON-RPC `worker.py`；长期 OAuth 刷新令牌与客户端密钥留在内核 `TokenService` / `SecretVault`，绝不进入 worker 环境变量或磁盘，每次调用按次注入短期 access token，调用结束即释放；读失败返回受控 `PlatformError`，写/外发崩溃标 `uncertain=True` 交由上层 `GateCall` 记 `unknown` 停下等人。

## 3. 沙盒底座加固与底线 #9 收口

- `server/kernel/runtime/sandbox.py`：新增 `kill_process_group` 与 `run_with_timeout` 强杀进程组兜底；`SandboxProvider.open`（含本机与 Docker 实现）支持透传 `unreadable_roots`；`LocalSandboxProvider.open` 支持外部 `input_root` 只读保护，并提供纯目录沙盒 `open_directory`。
- `server/contexts/workshop/work_tasks/tools.py`：移除宿主进程内基于 `LocalWorkspaceFS` 的 `file_read` / `file_write` 工具，仅保留沙盒内 `shell_exec`，收口路线图底线 #9 的 TOCTOU 符号链接竞态。

## 4. 领域命令、查询与 HTTP 接口

- 命令（均归「更多 · 连接」`connections` 栏，`OWNER_DOMAIN`，`touches={"plugin"}`，只许主人本人或组织唯一管理员）：`plugins.toggle`（可撤回）、`plugins.rollback`、`plugins.uninstall`。
- 查询：`plugins.installed`、`plugins.ui_descriptors`。
- HTTP 路由（`server/api/v2/plugins.py`）：见 [HTTP 接口文档](http-api.md#官方市场与插件宿主m1m2v3marketv3plugin_host)。
