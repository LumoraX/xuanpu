# 官方市场与插件签名（M1，活文档）

> 归属第 4 波 M1（[设计稿](../superpowers/specs/2026-12-06-v3-m1-market.md)、[实施计划](../superpowers/plans/2026-12-07-v3-m1-market.md)），位于第三版开关 `v3.enabled` 与段开关 `v3.market.enabled` 之下；段关着时组合模块零登记，`/v2/market/*` 一律 404。

## 1. 模块布局

代码位于 `server/kernel/plugins/market_v3/`（零 `server.contexts.*` 依赖）、`server/composition/market.py`、`server/api/v2/market.py` 与 `cli/commands/plugin_sign.py`：

| 模块 | 职责 |
| --- | --- |
| `errors.py` | `PluginUnsafeError`（400 `plugin_unsafe`）、`SignatureTamperedError`（400 `signature_tampered`）、`RiskAcceptanceRequiredError`（409 `risk_acceptance_required`） |
| `scanner.py` | 静态安全硬门禁（无论官方或第三方包一律先过，不可强装） |
| `crypto.py` | Ed25519 归档严苛验签（复用 `server/kernel/plugins/trust.py` 与 `spec/signing.py`）与静态 `index.json` 签名/验签 |
| `deps_resolver.py` | 纯函数 `uses` 依赖图提取、后序拓扑排序与环检测 |
| `mirror.py` | `mirror_dirs` 离线签名包与静态 `index.json` 扫描（经工作线程读盘，走同一套验签门禁） |
| `index_client.py` | 匿名 HTTPS 索引与归档下载器（主机白名单 + DNS 防内网 IP + ETag 缓存 `plugins.market_cache` + 离线回退） |
| `service.py` | `MarketCatalogService`（实现 `MarketCatalogPort`）、15 分钟绑定 SHA-256 与主人的 `risk_token` 签发与核销、吊销列表自动停用 |
| `commands.py` | `market.install_official`、`market.install_external` 命令（`connections` 栏表单、`OWNER_DOMAIN`、`touches={"plugin"}`）及 `market.items`、`market.inspect` 查询 |

## 2. 双轨安全校验与不降级铁律

1. **静态硬门禁（`scanner.py`，不可强装）**：拒绝符号链接、`..` 路径穿越、绝对路径、反斜杠、重复 zip 条目（Zip-Confusion）、条目数 > 500 或实际解压超 `max_archive_bytes`（Zip-Bomb）、进程内隔离级别（只许 `data`/`process`/`remote`/`frontend`）、环境变量劫持（`LD_*`/`DYLD_*`/`PYTHONPATH`/`PYTHONSTARTUP`/`PYTHONHOME`）、前端 `allow-same-origin` 或未通过 `spec.scan_ui_asset_security` 的资产，以及与当前内核不兼容的 `compat.kernel`。任一不通过抛 `400 plugin_unsafe`，绝不签发 `risk_token`。
2. **篡改不降级（`crypto.py`）**：凡附带 `ArchiveSignature`（或包内嵌签名）的归档，若归档改 1 字节、末尾追加字节、含重复条目、摘要不符、评分被改、或自称 `lumorax_market` 却不由 `v3.market.official_public_keys` 签发，一律抛 `400 signature_tampered`，即使传入 `risk_accepted=True` 也拒绝安装，绝不降级成未签名包。
3. **非市场包二次确认（`service.py`）**：通过静态硬门禁但非官方签名的包，由 `inspect_for_owner` 将归档暂存至当前主人 `BlobStore`，写入 `plugins.risk_token`（15 分钟有效、绑定 `owner_id` 与归档 SHA-256、一次性消费）并发出 `plugins.MarketRiskPending` 事件与 `market_risk` 对话卡。安装时服务层再次核验主人身份（`owner_actor(allow_org_admin=True)`），管家执行者或另一主人的令牌抛 `403`，缺令牌或 `risk_accepted=False` 抛 `409 risk_acceptance_required`。

## 3. 隐私零外泄与吊销核对

- `MarketIndexClient` 发往市场服务器的全部 HTTP 请求仅携带 `Accept`、`User-Agent: xuanpu-market/1` 与可选 `If-None-Match`，不携带 `owner_id`、Cookie、`Authorization` 或搜索词；搜索完全在本地已验签索引上过滤；
- 所有远端 URL 强制 `https://`、无 userinfo、主机在白名单内，且每次请求与重定向均经 DNS 解析核对全部 IP 非内网、回环、链路本地（含云元数据 `169.254.169.254`）；
- 静态索引 `index.json` 带 Ed25519 `index_signature`（覆盖 `plugins` 与 `revoked` 列表），每条插件同时携带官方 `ArchiveSignature`；命中 `revoked` 的版本在目录隐藏且禁装，`enforce_revocations` 自动停用已装恶意版本并发 `urgency="interrupt"` 安全通知。

## 4. 接口、命令与 CLI

- HTTP（`server/api/v2/market.py`，详见 [HTTP 接口](http-api.md#官方市场与插件宿主m1m2v3marketv3plugin_host)）：`GET /v2/market/items`、`POST /v2/market/inspect`、`POST /v2/market/install`。
- 领域命令与表单：`market.install_official`、`market.install_external`（均在管家拒绝清单 `market.` 前缀内，可撤回，反向命令 `plugins.uninstall`）；查询：`market.items`、`market.inspect`。
- 命令行（`cli/commands/plugin_sign.py`，详见 [命令行说明](../../cli/README.md#插件签名与静态市场索引plugin-sign)）：`xuanpu plugin-sign keygen | sign | verify`。
