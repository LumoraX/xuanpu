# 测试

怎么跑玄圃的测试：默认跑什么、各个标记是什么意思、本机与 CI 各怎么跑、财务为什么默认不跑。

一句话：**在什么外部服务都没有的机器上，`uv run pytest` 也必须全绿**——没有失败、没有出错，跳过的每一项都写明缺了什么。要外部服务的用例打标记，探测不到服务就跳过；CI 里把服务开齐，专门证明它们真的绿。

## 默认跑什么

```bash
uv run pytest
```

`pyproject.toml` 的 `[tool.pytest.ini_options]` 决定默认行为：

| 设置 | 取值 | 作用 |
| --- | --- | --- |
| `testpaths` | `tests` | 不给路径时跑整个 `tests/` |
| `addopts` | `--import-mode=importlib -m "not finance"` | 财务用例默认不选（见[下文](#财务为什么默认不跑)） |
| `faulthandler_timeout` | `300` | 一个用例跑超过 300 秒，pytest 把所有线程的调用栈打到标准错误。它**不会**杀掉用例，只是让「挂住」变成看得见的现场：看栈就知道卡在哪一行。CI 的分片任务改成 `-o faulthandler_timeout=120` |
| `asyncio_mode` | `auto` | `async def test_…` 直接是异步用例 |

本机没有 Postgres、Docker、外网，或者在沙盒里跑时，相应的用例会跳过。看跳过原因用 `-rs`：

```bash
uv run pytest -q -rs
```

每条跳过都以 `[标记] 原因` 开头，例如：

```text
SKIPPED [1] tests/cli/test_travel_skills.py:91: [external_repo] 缺少仓外目录 …/lumorax-catalog（出发窗口脚本的缓冲规则只能对真目录校验）
```

## 标记

标记登记在 `pyproject.toml` 的 `markers` 里（`tests/test_markers.py` 核对它们都在）。跳过逻辑在 `tests/conftest.py`，探测在 `tests/probes.py`。

| 标记 | 含义 | 什么时候跳过 | 怎么探测 |
| --- | --- | --- | --- |
| `postgres` | 要真实的 Postgres（须装有 pgvector 扩展） | 没设 `XUANPU_TEST_PG_DSN`，也没有能用的 Docker；或设了但连不上 | 设了 DSN 就在 2 秒内连它指的地址：TCP 写法连主机端口；libpq 的 Unix 套接字写法（查询串带 `host=/目录`）连 `<目录>/.s.PGSQL.<端口>`，查询串里的 `host`、`port` 优先于网址里的。没设就看 Docker 能不能用（用 Docker 临时拉起 `pgvector/pgvector:pg16`） |
| `docker` | 要能用的 Docker 守护进程（连接器容器、办公执行容器等） | 没有 `docker` 命令，或 `docker info` 失败 | `docker info`，5 秒超时 |
| `local_port` | 要能监听本机回环端口（moto 起的 S3、本地 HTTP 服务、本机子进程间的回环连接等） | 绑定 `127.0.0.1` 被拒（沙盒里常见） | 绑一个随机端口再关掉 |
| `network` | 要访问外网 | 2 秒内连不上 `pypi.org:443` | TCP 连接 |
| `sandbox` | 要真能套上本机进程沙盒（macOS `sandbox-exec`、Linux `bwrap`） | 命令不存在，或套不上（沙盒里再套沙盒会被系统拒绝） | 用最宽松的策略真跑一次 `true` |
| `external_repo` | 依赖仓外目录（如 `../lumorax-catalog`） | 目录不存在 | 用例自己的 `skipif`；能复制的最小样本已放进 `tests/fixtures/catalog/`（来源见该目录的 `SOURCE.md`），只有必须对真目录校验的才打这个标记 |
| `finance` | 财务用例 | **默认不选**（不是跳过：被 addopts 的 `-m "not finance"` 反选掉） | 不探测，见下文 |

有两个标记是自动加的，用例里不用手写：

- `postgres`：用到 `postgres_dsn` 夹具的用例，以及参数化夹具（`store`、`identity_stores` 等）取值为 `postgres` 的那一支。
- `finance`：`tests/finance/` 整个目录、文件名以 `test_finance_` 开头的测试，以及用到 `finance_bridge_store` 夹具的跨服务用例。

探测在收集阶段每种只做一次（结果缓存），都带短超时，所以没有服务的机器不会在每个用例里重复探测，也不会挂住。

### `sandbox` 标记的实情

沙盒用例真的起隔离进程（管家、匠人、连接器、办公执行都经它）。在已经处于沙盒里的环境跑测试——例如 AI 编程工具的命令沙盒（macOS Seatbelt）——`sandbox-exec` 再套一层会被系统拒绝，于是这些用例全部跳过，原因都是 `[sandbox] sandbox-exec 套不上沙盒（可能已在沙盒里运行）`。2026-11-30 在这样的沙盒里跑默认全量，结果是 `2437 passed, 1067 skipped, 1175 deselected`，跳过里 `sandbox` 187 项、`postgres` 704 项、`docker` 89 项、`local_port` 74 项、`external_repo` 1 项，另有 12 项是用例自己写明的跳过（真实模型验收要显式给私有配置等）。所以**在沙盒里跑出的「全绿」只说明跳过的这些之外是绿的**。它们由 CI 的外部服务任务真跑；本机想跑就在沙盒外跑（2026-11-30 实测 `42 passed, 224 deselected`）：

```bash
uv run pytest -m "sandbox and not finance" tests/server/butler
```

## 本机怎么跑

| 想做什么 | 命令 |
| --- | --- |
| 全量（不含财务） | `uv run pytest` |
| 某个目录或文件 | `uv run pytest tests/server/butler` |
| 只跑要 Postgres 的 | `uv run pytest -m "postgres and not finance"` |
| 只跑要外部服务的（与 CI 外部服务任务相同） | `uv run pytest -m "(postgres or docker or local_port or sandbox) and not finance"` |
| 财务用例 | `uv run pytest -m finance tests/finance` |
| 看清跳过原因与最慢的用例 | `uv run pytest -q -rs --durations=20` |

**命令行的 `-m` 会盖掉 addopts 里的 `-m "not finance"`**，不是叠加。所以：

- `uv run pytest -m postgres` 会把带 `postgres` 标记的财务用例也选进来；要排除财务，自己写 `-m "postgres and not finance"`。
- 反过来，跑财务必须写 `-m finance`；只写 `uv run pytest tests/finance` 一项都不选中（`no tests collected (… deselected)`）。

要 Postgres 时二选一：

- 已有服务：`export XUANPU_TEST_PG_DSN=postgresql://用户:口令@127.0.0.1:5432/库名`（须装有 pgvector）；经 Unix 套接字连时用 libpq 写法 `export XUANPU_TEST_PG_DSN='postgresql://用户@/库名?host=/套接字目录&port=5432'`（探测连的是 `/套接字目录/.s.PGSQL.5432`）。跑之前先用 `uv run pytest -q -rs tests/server/test_controlplane_migrations.py` 看一眼：要是跳过原因还写着「Postgres 不可达」，说明 DSN 没写对，带 `postgres` 标记的用例会全部跳过；
- 本机有 Docker：什么都不用设，用例临时拉起 `pgvector/pgvector:pg16`。

沙盒在 macOS 用系统自带的 `sandbox-exec`；Linux 装 `bubblewrap`，并允许非特权用户命名空间（Ubuntu 24.04：`sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`）。

## CI 怎么跑

`.github/workflows/ci.yml` 在每次推送 main 与每个 PR 上跑四类任务：

| 任务 | 跑什么 | 环境 | 红了怎样 |
| --- | --- | --- | --- |
| 全量测试 | 默认选择（不含财务），Python 3.12、3.13 各按目录切 4 个分片；带 `--durations=20 -o faulthandler_timeout=120` | 每片一个 Postgres 服务，装了 bubblewrap | 挡合并 |
| 外部服务用例 | `-m "(postgres or docker or local_port or sandbox) and not finance"`，带 `-rs`；pytest 失败（含一项都没选中）整步失败；**出现任何「因缺服务而跳过」也整步失败**——即原因带 `[postgres]`、`[docker]`、`[local_port]`、`[sandbox]` 前缀的跳过（`tests/conftest.py` 加的）。用例自己写明原因的跳过（参数化里 memory 分支的「只对 PostgreSQL 执行」、真实模型验收要私有配置等）不拦 | Postgres 服务、bubblewrap | 挡合并。它负责证明打了标记的用例在服务齐全时真的绿，而不是在哪儿都被跳过 |
| 财务用例 | `-m finance` | 平台 Postgres 与独立的财务 Postgres（`FINANCE_TEST_DSN`） | **允许失败**（`continue-on-error`），不挡合并 |
| 静态检查 | 门禁 ruff、mypy strict、分片覆盖核对（`tests/server/test_ci_shards.py`） | — | 挡合并 |

`network` 与 `external_repo` 不在外部服务任务的表达式里：CI 不保证外网，也没有仓外目录，这两类在 CI 里同样跳过。

## 财务为什么默认不跑

财务要移到它自己的仓库（[第一版总设计稿第 8 节](../superpowers/specs/2026-11-30-v1-program.md#8-开放问题)第 1 问）。移走之前它处于冻结状态：不再在这个仓库里修它的红测试，也不让它拖慢、拖红玄圃自己的门禁。所以：

- 财务用例整体打 `finance` 标记，addopts 默认反选；
- CI 里单独一个允许失败的任务跑它，红了能看见，但不挡合并；
- 财务文档里的命令都写成 `uv run pytest -m finance …`（见[财务 F0](finance-f0.md)）；
- 移仓时，这个任务与 `tests/finance/` 一起搬走。

被一起排除的不只是 `tests/finance/`：文件名以 `test_finance_` 开头的（如 `tests/server/identity/test_finance_*`、`tests/web/test_finance_behavior.py`）和用到 `finance_bridge_store` 夹具的用例也算财务。其中有一项其实是在测平台自己：

- `tests/server/workspace/test_api.py::test_real_upload_signed_finance_and_worker_download`——平台文件桥的端到端用例（员工上传 → 平台签名 → 接收方经固定文件桥取回原字节）。它借财务应用当接收方，所以随财务一起默认不跑。**财务移仓时要把它改写成不依赖财务应用的用例**（换一个测试用的接收方），否则文件桥就没有端到端覆盖了。

## 写新测试时

- 要外部服务就打对应标记，不要在用例里自己探测、自己 `skip`；Postgres 用 `postgres_dsn` 夹具即可自动带标记。
- 跳过必须写原因，原因说清缺什么（例：「没有可用的 Postgres：未设置 XUANPU_TEST_PG_DSN，也没有 Docker」）。
- 不要依赖仓外目录：把用到的最小样本复制进 `tests/fixtures/`，并在旁边的 `SOURCE.md` 写明来源；只有必须对真目录校验的才打 `external_repo`。
- 用例不能挂住：等待都带超时；真挂住时 `faulthandler_timeout` 打出的栈就是排查起点。
