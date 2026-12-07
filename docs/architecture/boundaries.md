# 边界报告（活文档）

> 现有代码的边界与[目标架构](../target-architecture.md)第 10 节相比还有大量越界。W0b 先**只报告、不阻断**：把越界数记成基线，第 1 波每条线合并时越界数不得比基线多，往后逐步清零、再改成阻断。

## 五份合约

合约写在仓库根的 `.importlinter`，由 import-linter 检查。名字与规范一致：

| 合约（`.importlinter` 中的 name） | 含义 |
| --- | --- |
| 分层：api → contexts → kernel | `server.api` 可用 `server.contexts` 与 `server.kernel`，反过来不行；`server.contexts` 可用 `server.kernel`，反过来不行 |
| 上下文之间独立，只许经 api 与 events | `server/contexts/` 下的十个上下文互不 import，只许 import 对方的 `api` 与 `events` 模块；`steward.commission.api`、`steward.commission.events`、`steward.inquiry.events`、隔间端口 `governance.compartments_api` 与纠偏学习事件 `steward.learning.events`（W4-0）也算公开入口 |
| kernel 不依赖 contexts | `server.kernel` 不得 import `server.contexts`（[AGENTS.md](../../AGENTS.md)「不新增 kernel 对 contexts 的反向依赖」） |
| domain 不 import IO | 各上下文的 `domain/` 包不得**直接** import `asyncpg`、`aiosqlite`、`httpx`、`boto3`、`fastapi`、`starlette`、`sqlite3`、`socket`、`subprocess`。现在还没有 `domain/` 包，合约先空转，各线新建后自动生效 |
| plugins 不依赖 contexts 与 platform | 顶层 `plugins` 包不得 import `server.contexts` 与 `server.platform`（[ADR 0034](../decisions/0034-unified-plugins.md)） |

「上下文之间独立」的实现：import-linter 的 `independence` 合约没有按子模块放行的参数，所以把「指向公开入口的导入」写进 `ignore_imports`（`server.contexts.** -> server.contexts.*.api`、`.events`，以及 `steward.commission` 的两个入口），忽略之后剩下的跨上下文导入就是越界。

**新增上下文要改什么**：只改 `.importlinter` 里 `independence` 合约的 `modules`（加一行 `server.contexts.<名字>`）。违规计数脚本的上下文清单自动取自 `server/contexts/` 下带 `__init__.py` 的目录；`tests/server/test_boundaries_report.py` 会核对该目录集合与 `modules` 一致，忘改就红。脚本里的分层与 IO 清单也有测试核对与 `.importlinter` 一致，改合约时两处一起改。

**已知限制**：公开入口按模块名 `server.contexts.*.api`、`.events` 匹配，把 `api` 或 `events` 写成包（目录）形式时子模块不会被放行，需要时再扩 `ignore_imports`；`domain_no_io` 的 IO 库清单是起步版，各线按需追加。

## 怎么跑

```bash
scripts/ci/boundaries.sh        # 打印 lint-imports 的完整报告，再打印各合约的违规数，最后一行：
# BROKEN_CONTRACTS=<n> VIOLATIONS=<m>
```

脚本退出码恒为 0。找 `lint-imports` 的顺序：环境变量 `LINT_IMPORTS`、仓库的 `.venv/bin`、`PATH`。import-linter 自己没跑成时最后一行是哨兵值 `BROKEN_CONTRACTS=99 VIOLATIONS=999999`，不会悄悄报 0。CI 里 `lint` 任务有一步只报告的「边界报告」（`continue-on-error`）。

**数字怎么算**

- `BROKEN_CONTRACTS`：lint-imports 汇总行里的 broken 数。
- `VIOLATIONS`：`scripts/ci/count_boundary_violations.py` 数的**直接导入边**（importer 模块 → imported 模块，按模块去重）之和，按五份合约分别数后相加；同一条边违反两份合约（例如 kernel 导入 contexts 同时违反分层与 kernel 合约）算两次。不数 lint-imports 打印的导入链，因为同长度的最短链每次运行会变（同一份代码实测在 584–586 之间跳），做不了基线。间接链仍在 lint-imports 的报告里，看报告能找到，只是不进数字。

## 基线

2026-11-30，提交 `5a9b0d8` 加本任务的合约与脚本（分支 `v1/w0b-contracts`）：

```
BROKEN_CONTRACTS=3 VIOLATIONS=389
```

| 合约 | 状态 | 直接越界边 |
| --- | --- | --- |
| 分层：api → contexts → kernel | BROKEN | 109 |
| 上下文之间独立，只许经 api 与 events | BROKEN | 173 |
| kernel 不依赖 contexts | BROKEN | 107 |
| domain 不 import IO | KEPT | 0 |
| plugins 不依赖 contexts 与 platform | KEPT | 0 |

## 规则

**一条线的合并不得让 `VIOLATIONS` 比基线多**（也不得让 `BROKEN_CONTRACTS` 变多）。合并说明里贴 `scripts/ci/boundaries.sh` 的最后一行。越界数降下来之后，把本页基线改成新数字并写上日期与提交。
