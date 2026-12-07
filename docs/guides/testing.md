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

标记登记在 `pyproject.toml` 的 `markers` 里（`tests/meta/test_markers.py` 核对它们都在）。跳过逻辑在 `tests/conftest.py`，探测在 `tests/probes.py`。

| 标记 | 含义 | 什么时候跳过 | 怎么探测 |
| --- | --- | --- | --- |
| `postgres` | 要真实的 Postgres（须装有 pgvector 扩展） | 没设 `XUANPU_TEST_PG_DSN`，也没有能用的 Docker；或设了但连不上 | 设了 DSN 就在 2 秒内连它指的地址：TCP 写法连主机端口；libpq 的 Unix 套接字写法（查询串带 `host=/目录`）连 `<目录>/.s.PGSQL.<端口>`，查询串里的 `host`、`port` 优先于网址里的。没设就看 Docker 能不能用（用 Docker 临时拉起 `pgvector/pgvector:pg16`） |
| `docker` | 要能用的 Docker 守护进程（连接器容器、办公执行容器等） | 没有 `docker` 命令，或 `docker info` 失败 | `docker info`，5 秒超时 |
| `local_port` | 要能监听本机回环端口（moto 起的 S3、本地 HTTP 服务、本机子进程间的回环连接等） | 绑定 `127.0.0.1` 被拒（沙盒里常见） | 绑一个随机端口再关掉 |
| `network` | 要访问外网 | 2 秒内连不上 `pypi.org:443` | TCP 连接 |
| `sandbox` | 要真能套上本机进程沙盒（macOS `sandbox-exec`、Linux `bwrap`） | 命令不存在，或套不上（沙盒里再套沙盒会被系统拒绝） | 用最宽松的策略真跑一次 `true` |
| `external_repo` | 依赖仓外目录（如 `../lumorax-catalog`） | 目录不存在 | 用例自己的 `skipif`；能复制的最小样本已放进 `tests/fixtures/catalog/`（来源见该目录的 `SOURCE.md`），只有必须对真目录校验的才打这个标记 |
| `finance` | 财务用例 | **默认不选**（不是跳过：被 addopts 的 `-m "not finance"` 反选掉） | 不探测，见下文 |
| `perf` | 性能目标（如 N5 关系版图的六项，`tests/server/memory/relation_map/test_perf.py`），数字依赖机器 | 没设 `XUANPU_TEST_PERF=on`（用例自己的 `skipif`），不进默认 CI | 测试机上跑：`XUANPU_TEST_PERF=on uv run pytest -m perf tests/server/memory/relation_map/test_perf.py` |
| `real_model` | 调真实模型（如评测线的 `tests/evals/real/`），要私有密钥与配置 | 没给私有配置时由用例自己跳过并写明原因（不归 `tests/conftest.py` 探测，CI 外部服务任务也不选它） | 用例自己检查配置 |

有两个标记是自动加的，用例里不用手写：

- `postgres`：用到 `postgres_dsn` 夹具的用例，以及参数化夹具（`store`、`identity_stores` 等）取值为 `postgres` 的那一支。
- `finance`：`tests/finance/` 整个目录、文件名以 `test_finance_` 开头的测试，以及用到 `finance_bridge_store` 夹具的跨服务用例。

探测在收集阶段每种只做一次（结果缓存），都带短超时，所以没有服务的机器不会在每个用例里重复探测，也不会挂住。

### `sandbox` 标记的实情

沙盒用例真的起隔离进程（管家、匠人、连接器、办公执行都经它）。在已经处于沙盒里的环境跑测试——例如 AI 编程工具的命令沙盒（macOS Seatbelt）——`sandbox-exec` 再套一层会被系统拒绝，于是这些用例全部跳过，原因都是 `[sandbox] sandbox-exec 套不上沙盒（可能已在沙盒里运行）`。举个快照（2026-11-30，提交 393e075，Mac 上 AI 编程工具的命令沙盒里，没有 Postgres、Docker）：默认全量是 `2439 passed, 1068 skipped, 1175 deselected`，跳过里 `sandbox` 187 项、`postgres` 704 项、`docker` 89 项、`local_port` 75 项、`external_repo` 1 项，另有 12 项是用例自己写明原因的跳过（真实模型验收要显式给私有配置等）。数字会随用例增减变化。所以**在沙盒里跑出的「全绿」只说明跳过的这些之外是绿的**。它们由 CI 的外部服务任务真跑；本机想跑就在沙盒外跑（2026-11-30 实测 `42 passed, 224 deselected`）：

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
| 财务用例（全部） | `uv run pytest -m finance`（2026-11-30 共 1175 项：`tests/finance/` 1158 项，另有 17 项在别的目录，如 `tests/server/identity/test_finance_*`、`tests/web/test_finance_behavior.py`） |
| 只跑 `tests/finance/` 下的财务用例 | `uv run pytest -m finance tests/finance`（路径把范围限在这个目录） |
| 看清跳过原因与最慢的用例 | `uv run pytest -q -rs --durations=20` |

**命令行的 `-m` 会盖掉 addopts 里的 `-m "not finance"`**，不是叠加。所以：

- `uv run pytest -m postgres` 会把带 `postgres` 标记的财务用例也选进来；要排除财务，自己写 `-m "postgres and not finance"`。
- 反过来，跑财务必须写 `-m finance`；只写 `uv run pytest tests/finance` 一项都不选中（`no tests collected (… deselected)`）。

要 Postgres 时二选一：

- 已有服务：`export XUANPU_TEST_PG_DSN=postgresql://用户:口令@127.0.0.1:5432/库名`（须装有 pgvector）；经 Unix 套接字连时用 libpq 写法 `export XUANPU_TEST_PG_DSN='postgresql://用户@/库名?host=/套接字目录&port=5432'`（探测连的是 `/套接字目录/.s.PGSQL.5432`）。跑之前先用 `uv run pytest -q -rs tests/server/test_controlplane_migrations.py` 看一眼：要是跳过原因还写着「Postgres 不可达」，说明 DSN 没写对，带 `postgres` 标记的用例会全部跳过；
- 本机有 Docker：什么都不用设，用例临时拉起 `pgvector/pgvector:pg16`；本机已有常驻的 Docker Postgres 时，在里面建一个专用库（如 `xuanpu_test`，装 `pg_trgm`）再把 `XUANPU_TEST_PG_DSN` 指过去，不要用业务在用的库。
- SQLite 只是本机后退版：控制面夹具 `store` / `identity_stores` 默认只跑 `memory` 与 `postgres`，设 `XUANPU_TEST_SQLITE=on` 才多跑一遍 `sqlite`。

沙盒在 macOS 用系统自带的 `sandbox-exec`；Linux 装 `bubblewrap`，并允许非特权用户命名空间（Ubuntu 24.04：`sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`）。

在 git 工作树里跑、又共用主仓库的虚拟环境时：可编辑安装登记的是主仓库的路径，用例起的 Python 子进程（重启与 SIGKILL 故障注入的工作进程等）本会去导入主仓库的代码。`tests/conftest.py` 启动时把当前代码树的根目录放到 `PYTHONPATH` 最前面，子进程于是和 pytest 本身导入同一棵树（`tests/meta/test_markers.py` 核对这一点）；在仓库根目录跑时两者本来相同。

### 第一版开关关着时跑全量

第一版开关 `V1Config.enabled` 默认开着（2026-12-02 起）。环境变量 `XUANPU_TEST_V1=off` 把它（以及 `ServerConfig.v1`）的默认值改成关着，整场测试生效，验旧形态；只改默认值，用例里显式写了 `enabled` 的照旧。依赖「默认开着」的用例打 `v1_on` 标记，默认被改成关时跳过并写明原因。取值只认 `on`、`off`（或不设，等于 `on`），别的取值是用法错误。

```bash
XUANPU_TEST_V1=off uv run pytest
```

第一版的端到端场景在 `tests/e2e/v1/`，默认选择就会跑（不要外部服务）；只跑它们用 `uv run pytest tests/e2e/v1`。

### 第二版开关开着时跑全量

第二版开关 `V2Config.enabled`（`ServerConfig.v2`）默认关着。环境变量 `XUANPU_TEST_V2=on` 把它的默认值改成开着，整场测试生效，验第二版开着时第一版的用例仍然成立；只改默认值，用例里显式写了 `v2: {enabled: ...}` 的照旧，配置校验也只在 `v2.enabled` 被显式写成真时才要求第一版开着。依赖「默认关着」的用例打 `v2_off` 标记，默认被改成开时跳过，原因写 `[v2_off] XUANPU_TEST_V2=on：本用例依赖默认关着`。取值只认 `on`、`off`（或不设，等于 `off`，去空白、不分大小写），别的取值是用法错误；第二版建在第一版上，`XUANPU_TEST_V1=off` 与 `XUANPU_TEST_V2=on` 不能同时给。

```bash
XUANPU_TEST_V2=on uv run pytest
```

2026-12-03 在 AI 编程工具的命令沙盒里实测（只跑开关自己的用例）：

```text
$ XUANPU_TEST_V2=on uv run pytest tests/server/test_v2_config.py tests/meta -q -rs
SKIPPED [1] tests/server/test_v2_config.py:43: [v2_off] XUANPU_TEST_V2=on：本用例依赖默认关着
SKIPPED [1] tests/meta/test_markers.py:54: [local_port] 不能监听本机端口（[Errno 1] Operation not permitted）
51 passed, 2 skipped in 1.19s

$ XUANPU_TEST_V2=yes uv run pytest tests/meta -q        # 退出码 4
ERROR: XUANPU_TEST_V2 只认 on 或 off，收到 'yes'

$ XUANPU_TEST_V1=off XUANPU_TEST_V2=on uv run pytest tests/meta -q   # 退出码 4
ERROR: XUANPU_TEST_V1=off 与 XUANPU_TEST_V2=on 不能同时给：第二版建在第一版上
```

### 第三版开关开着时跑全量

第三版开关 `V3Config.enabled`（`ServerConfig.v3`）默认关着；第三版只在第一、二版都开着时生效（`v1.enabled and v2.enabled and v3.enabled`）。环境变量 `XUANPU_TEST_V3=on` 把第三版**和第二版**的默认值都改成开着（第 3 波 J1 合入前第二版默认仍关，第三版建在它上面），整场测试生效；只改默认值，用例里显式写了 `enabled` 的照旧，配置校验也只在 `v3.enabled` 被显式写成真时才要求第一、二版开着。依赖「第三版默认关着」的用例打 `v3_off` 标记，默认被改成开时跳过，原因写 `[v3_off] XUANPU_TEST_V3=on：本用例依赖默认关着`；打了 `v2_off` 的用例在它下面同样跳过（原因写 `[v2_off] XUANPU_TEST_V3=on：本用例依赖第二版默认关着`）。取值只认 `on`、`off`（或不设，等于 `off`，去空白、不分大小写），别的取值是用法错误；`XUANPU_TEST_V3=on` 与 `XUANPU_TEST_V1=off` 或 `XUANPU_TEST_V2=off` 同时给是用法错误（与 `XUANPU_TEST_V2=on` 同给可以，等于没给）。

```bash
XUANPU_TEST_V3=on uv run pytest
```

第 4 波 W4-0 合并前跑三次全量：默认、`XUANPU_TEST_V2=on`、`XUANPU_TEST_V3=on`；O/M/E/U 各线合并前跑两次：默认、`XUANPU_TEST_V3=on`。

2026-12-07 实测（只跑开关自己的用例）：

```text
$ XUANPU_TEST_V3=on uv run pytest tests/server/test_v3_config.py tests/server/v3/test_composer_v3.py tests/meta -q -rs -p no:randomly
SKIPPED [1] tests/server/test_v3_config.py:42: [v3_off] XUANPU_TEST_V3=on：本用例依赖默认关着
SKIPPED [1] tests/server/v3/test_composer_v3.py:29: [v3_off] XUANPU_TEST_V3=on：本用例依赖默认关着
70 passed, 2 skipped in 2.00s

$ XUANPU_TEST_V3=yes uv run pytest tests/meta -q        # 退出码 4
ERROR: XUANPU_TEST_V3 只认 on 或 off，收到 'yes'

$ XUANPU_TEST_V2=off XUANPU_TEST_V3=on uv run pytest tests/meta -q   # 退出码 4
ERROR: XUANPU_TEST_V2=off 与 XUANPU_TEST_V3=on 不能同时给：第三版建在第一、二版上

$ XUANPU_TEST_V1=off XUANPU_TEST_V3=on uv run pytest tests/meta -q   # 退出码 4
ERROR: XUANPU_TEST_V1=off 与 XUANPU_TEST_V3=on 不能同时给：第三版建在第一、二版上
```

## 第二版前端测试（`tests/web/v2/`）

第二版界面（N8，见[架构](../architecture/minimal-entry.md#第二版界面n8webstaticv1v2-等)）的测试都在 `tests/web/v2/`，随 `uv run pytest tests/web` 与全量一起跑，不要外部服务。

- **JS 行为测试**：`*_behavior.cjs` 在 Node 的 `vm` 里用第一版的 `tests/web/v1/harness.cjs` 与假 DOM 跑真脚本，每个由同名 `test_*.py` 包装（例如 `draft_behavior.cjs` ↔ `test_draft.py`），脚本结尾打印 `<名字> behavior passed`；没有 Node 时包装跳过并写明原因。
- **JS 假路由** `v2_mock.cjs`：在第一版的假对话之上用内存状态实现第二版各线的路径，两种模式——`mode: "v2"`（全部路径，`/v2/decisions` 带五个新键）与 `mode: "v1"`（第二版关着：新路径一律 404 `not_found`，`/v2/decisions` 没有新键）；`missing` 可把若批路径（`semantic`、`watches`、`hold`）单独设成 404，`latency` 用来量同时在途的请求数。第一版模式下首页、「更多」十栏、「我」八页、概览与旧卡片的 DOM 与 `fixtures/v1-*-dom.json` 快照（生成自合并前的 `216b821b`）逐字比对。
- **Python 假服务** `mock_lines.py`（状态在 `_lines_state.py`，命令在 `_lines_commands.py`）：经 `tests/web/v1/mock_v2.py` 的 `create_app(extra_routes=...)` 钩子挂上，命令行是 `python -m tests.web.v1.mock_v2 --v2`；同样分 `"v2"`、`"v1"` 两种模式。`test_mock_lines.py` 经 `httpx.ASGITransport` 逐条请求 17 条路径（少一条即失败）、两种模式各验一遍，并核对 `docs/architecture/http-api.md` 第二版各节的路径假服务都有。
- **静态检查**：`test_static_v2.py`（四样不变的计数、窄屏卡片按钮高度）、`test_budget.py`（行数与体积）、`test_assets.py`（清单、`more/people.js`、网页应用清单与图标）、`test_fixtures.py`（夹具过 `spec/` 的 schema）；中日韩字面量与 `innerHTML` 由第一版的 `tests/web/v1/test_static.py` 一并扫。

**真浏览器走查**（不进 pytest 默认选择；要能监听本机端口、能起 Chromium，Playwright 用本机已有的模块，不加依赖）：`tests/e2e/run_v2.py` 起第二版假服务（随机端口、只绑 `127.0.0.1`），跑 `tests/web/v2/journey_v2.cjs`，截图与日志留在 `--output` 目录，无论成败都收掉假服务。

```bash
.venv/bin/python -m tests.e2e.run_v2 --output <目录> --playwright-module <playwright 路径> [--browser <Chrome 路径>]
```

2026-12-04 本机实跑通过，输出最后一行是 `v2 journey passed`。

## CI 怎么跑

`.github/workflows/ci.yml` 在每次推送 main 与每个 PR 上跑四类任务：

| 任务 | 跑什么 | 环境 | 红了怎样 |
| --- | --- | --- | --- |
| 全量测试 | 默认选择（不含财务），Python 3.12、3.13 各按目录切 4 个分片；带 `--durations=20 -o faulthandler_timeout=120`；设 `XUANPU_TEST_REQUIRE=postgres,sandbox`。之前的「Linux 沙盒预检」一步设 `XUANPU_TEST_REQUIRE=sandbox` | 每片一个 Postgres 服务，装了 bubblewrap | 挡合并 |
| 外部服务用例 | `-m "(postgres or docker or local_port or sandbox) and not finance"`，带 `-rs`；pytest 失败（含一项都没选中）整步失败；**出现任何「因缺服务而跳过」也整步失败**——即原因带 `[postgres]`、`[docker]`、`[local_port]`、`[sandbox]` 前缀的跳过（`tests/conftest.py` 加的）。用例自己写明原因的跳过（参数化里 memory 分支的「只对 PostgreSQL 执行」、真实模型验收要私有配置等）不拦。另设 `XUANPU_TEST_REQUIRE=postgres,sandbox` | Postgres 服务、bubblewrap | 挡合并。它负责证明打了标记的用例在服务齐全时真的绿，而不是在哪儿都被跳过 |
| 财务用例 | `-m finance` | 平台 Postgres 与独立的财务 Postgres（`FINANCE_TEST_DSN`） | **允许失败**（`continue-on-error`），不挡合并 |
| 静态检查 | 门禁 ruff、mypy strict、分片覆盖核对（`tests/server/test_ci_shards.py`） | — | 挡合并 |

`network` 与 `external_repo` 不在外部服务任务的表达式里：CI 不保证外网，也没有仓外目录，这两类在 CI 里同样跳过。

「外部服务用例」应在仓库的分支保护里设为**必需的状态检查**（这是仓库设置，不在 `ci.yml` 里）；否则它红了也拦不住合并。

### 服务配好了就必须可用：`XUANPU_TEST_REQUIRE`

跳过是给没有服务的机器准备的。在**已经配好服务**的地方（CI 的各个任务），服务坏了不该悄悄变成一片跳过、任务照样绿。环境变量 `XUANPU_TEST_REQUIRE` 列出这些服务（逗号分隔的标记名，可选 `postgres`、`docker`、`local_port`、`network`、`sandbox`）：列在里面的服务探测不到时，带这个标记的用例在 setup 阶段直接判失败（pytest 记为 error，退出码 1），原因写明探测结果；没列的照旧跳过。标记名写错是用法错误（退出码 4），不会当作没要求。CI 里每个任务只要求自己配好的那几样，见上表。

本机想确认「服务真的在」时也可以用，例如在沙盒里（套不上沙盒）跑（2026-11-30 实际输出）：

```bash
XUANPU_TEST_REQUIRE=sandbox uv run pytest tests/server/test_sandbox_isolation.py -q
```

```text
ERROR tests/server/test_sandbox_isolation.py::test_script_is_confined[local]
ERROR tests/server/test_sandbox_isolation.py::test_script_is_confined[docker]
2 errors in 0.01s
```

每条的原因是 `[sandbox] XUANPU_TEST_REQUIRE 要求此服务可用，但sandbox-exec 套不上沙盒（可能已在沙盒里运行）`；不设这个变量时同一条命令是 `2 skipped`。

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
