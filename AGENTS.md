# AGENTS.md

给所有 AI agent 的工程协作约定。

## 先读什么

| 文档 | 回答什么 |
| --- | --- |
| [`docs/product.md`](docs/product.md) | **要做成什么产品。最高依据。** |
| [`docs/target-architecture.md`](docs/target-architecture.md) | 代码应该长成什么样 |
| [`docs/decisions/`](docs/decisions/README.md) | 现行决策与理由 |
| [`docs/product-gap.md`](docs/product-gap.md) | 现在的代码离目标差什么 |
| [`docs/roadmap.md`](docs/roadmap.md) | 先修什么、按什么顺序做 |

文档、代码注释、提示词与产品目标冲突时，以产品目标为准。现有代码里与目标相反的做法（见产品差距）是要消除的差距，不是可以照着继续写的样板；遇到时先指出，再按目标形态写。

## 项目身份

**玄圃（xuanpu）是属于一个人的管家。** 它有自己的内核：管家、匠人与技能、模型、记忆、存储与数据库、持续运行、闸门与留痕、界面；互联网、搜索、工具、个人账号都是可插拔的连接，什么都不连也完整可用。

- 主人可以是一个人，也可以是一个组织。**企业是另一个玄圃**（组织玄圃），人以成员身份经互联加入，可以加入几家；组织把活派给席位，不派给人（[ADR 0032](docs/decisions/0032-organization-seats-and-federation.md)）。
- 形态是服务端加客户端：服务端用云服务或自托管，Web 先行，桌面端只是连服务端的外壳（[ADR 0031](docs/decisions/0031-server-and-clients.md)）。
- 玄圃建在 [taifeng](https://github.com/LumoraX/taifeng) 智能体内核之上；taifeng、taifeng-sandbox、taifeng-stores 以 git submodule 放在 `external/`（[ADR 0033](docs/decisions/0033-kernel-contexts-and-engineering.md)）。

## 红线

| # | 红线 | 说明 |
| --- | --- | --- |
| 1 | **外来代码不进内核进程** | 第三方的能力只能是数据（技能、OpenAPI 描述、策略）、沙盒里的进程外插件（MCP server、worker）、远端服务，或 iframe 沙盒里的前端插件；进程内只跑随内核签名发布的一方模块（[ADR 0034](docs/decisions/0034-unified-plugins.md)） |
| 2 | **主人隔离强制** | 每次读写都带作用域（主人、隔间、执行者）；主人之间、隔间之间互相看不到；组织与运营方看不到成员的私人内容；同一台服务器上的两个玄圃也只经互联协议往来，不读对方的库（[ADR 0030](docs/decisions/0030-owner-compartments-and-accounts.md)） |
| 3 | **副作用必经闸门** | 出网、写文件、调第三方、调模型、对外发声都要过闸，由代码判定、按数据标签放行，结果留痕；调模型与搜索不算对外动作，只计量、留痕，不等确认；~~对外、钱、审批、承诺停在门前等主人定，或落在主人给的长期授权里；~~对外发声、钱、审批、承诺、交给别人停在门前等主人定，或落在主人给的长期授权里（钱不能长期授权）；主人久不回时怎么办，按 ADR 0035 的规则（[ADR 0035](docs/decisions/0035-gates-labels-and-records.md)） |
| 4 | **玄圃概念不下沉** | 主人、组织、隔间、席位、插件、配额这些概念只存在于玄圃，不推进 taifeng 或 taifeng-* 适配包 |
| 5 | **只依赖 taifeng 稳定层** | 只 import `taifeng.__all__`；缺接口回 taifeng 立项，不 monkeypatch、不 fork |
| 6 | **成熟组件采用不自研** | 新增自研组件前先写明现成方案为何不行 |
| 7 | **进化不绕过裁判与人** | 裁判（L0）只读、不可被进化流水线修改；内核改动要人工审批与蓝绿；数据库与协议只扩不删（[ADR 0038](docs/decisions/0038-self-evolution.md)） |
| 8 | **永远有手动兜底** | 每个领域命令都要有声明式表单，「更多」里能做完，不依赖模型可用；手动与对话共用数据、权限、规则与留痕 |
| 9 | **规范是对外契约** | `spec/` 不依赖任何其他组件；不兼容变更必须升规范大版本 |

## 实现约束

- Python 3.12+，所有模块顶部 `from __future__ import annotations`
- 异步用 `anyio` / `asyncio`，不写同步阻塞 IO；长时操作必须可取消
- 配置经构造函数注入，业务代码**禁止 `os.getenv`**
- 文件 ≤ 800 行（警戒 500），函数 ≤ 80 行，圈复杂度 ≤ 10
- 所有 module / class / function 必须有中文 docstring，关键逻辑块写中文注释
- 禁止 silent fallback（`except: pass`、带默认值吞掉异常数据）
- 管家的素养靠机制保证、靠评测度量；只改提示词不算做到（[ADR 0036](docs/decisions/0036-butler-cognitive-loop.md)）

## 代码放哪

单一工程：`server/`、`web/`、`cli/`、`spec/`、`sdk/`、`finance/`、`desktop/`、`tests/`。后端的目标结构见[目标架构第 10 节](docs/target-architecture.md#10-代码目录与工程纪律)：

- **新代码**放 `server/kernel/`（只放机制，不懂业务）或 `server/contexts/<上下文>/`（`domain/`、`application/`、`adapters/`、`api.py`、`forms.py`、`context.yaml`）。
- 上下文之间只调对方的 `api.py` 或订阅事件；不读别人的表；不允许循环依赖；`domain/` 不 import IO。
- 2026-11-29 已完成第一轮搬家：代码都已在 `server/kernel/` 与 `server/contexts/` 下，但各上下文内部还是旧的 `models / rules / service / store` 文件，上下文之间仍有直接 import 与循环。按[目标架构第 11 节](docs/target-architecture.md#11-从现在走过去)逐步理顺；在那之前，**不新增跨上下文的直接 import，不新增 `kernel` 对 `contexts` 的反向依赖**。
- L0 监护根在 `warden/`，进化流水线不得修改它。
- Web 先行；`desktop/` 只是连服务端的外壳，不放业务逻辑。

## 常用命令

```bash
git submodule update --init                                        # external/ 下的 taifeng 内核与适配包
uv sync --all-extras
uv run pytest                                                      # 全量测试（默认不含财务；标记与跳过见 docs/guides/testing.md）
uv run pytest -m finance                                           # 财务测试（已冻结，含 tests/finance 之外的财务用例）；命令行 -m 会盖掉默认的 -m "not finance"
uv run ruff check --select F,S108,I,TC server web cli spec sdk finance tests plugins evals  # 门禁 lint
uv run mypy server web cli spec sdk finance plugins evals          # 门禁类型检查（strict）
```

## 完成定义

标记完成或提交前：

1. 跑通 `uv run pytest`、门禁 ruff、mypy，三者全绿；
2. 在对话或 PR 描述里贴出实际命令与关键输出；
3. 红测试不得以「本来就红」为由跳过，先查清是否与本次改动相关。

## 文档体系

| 位置 | 是什么 | 变更后怎么处理 |
| --- | --- | --- |
| `docs/product.md` | 产品目标，只写要做成什么 | 改动要产品负责人确认 |
| `docs/target-architecture.md` | 目标架构，代码应该长成什么样 | 随决策更新 |
| `docs/decisions/` | 现行决策（ADR），全部以产品目标为依据 | 推翻或修订时直接改写，或新写一条并删除旧的；在 README 的「旧编号去向」里登记 |
| `docs/product-gap.md`、`docs/roadmap.md` | 现在离目标差什么、先做什么 | 每做完一项就更新 |
| `docs/architecture/` | 现有代码怎么工作（活文档） | 直接更新，永远代表现状；不写与产品目标相反的定位 |
| `docs/guides/` | 使用手册 | 直接更新；里面的命令与输出必须是实际跑过的 |
| `docs/superpowers/` | 新写的设计稿与计划 | 必须以产品目标与现行决策为依据，并在规划总览里链接 |
| `examples/` | 可以直接运行的样例与配置 | 直接更新；有测试保证它们始终通过校验 |

实现完成但 `docs/architecture/` 与受影响的 `docs/guides/` 未同步，不得合并。

## 语言

文档、注释、commit message 用中文；变量 / 函数 / 类名用英文。
