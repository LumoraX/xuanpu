# W0a 绿基线

> 属于[第一个版本总设计稿](2026-11-30-v1-program.md)的第 0 波。依据：`AGENTS.md` 完成定义；[规划总览](../../roadmap.md)第 1 节第 10–12 条。日期 2026-11-30，基线 `main@0b91f26`。

## 1. 为什么先做

第 1 波有 14 条线同时开发，每条线合并前都要「全量测试全绿」。现在的主线不是绿的，各线就分不清红测试是不是自己弄坏的。所以第一件事是让主线变绿，并且让「绿」在单独检出、没有外部服务的机器上也成立。

## 2. 现状（2026-11-29 搬家时量的）

- 分两段跑：前 3,558 项里 172 项失败；其余 132 个文件 83 项失败、100 项出错、256 项跳过、1,168 项通过。
- 搬家前后的失败完全一样，所以都不是搬家引起的。
- 失败集中在这几处：
  - `tests/server/butler/`：唤醒、群组会诊与接力、隔离闸门、审批摘要等，约 41 项。已知症状：`CancelledError` 被转成 `TimeoutError`，`Invalid delay: NaN`。
  - `tests/finance/`：凭据、批量、对象、验收工具，约 20 项，部分是工程扁平化后路径没改。
  - `tests/cli/`：本机试用、演示匠人、出行技能、`serve`，其中演示匠人与出行技能硬依赖仓外的 `../lumorax-catalog`。
  - `tests/cli/test_examples_and_docs.py`：路由、配置项、清单字段、审计类型四项文档覆盖不全。
  - 出错的 100 项：多数要 Postgres、Docker 或本机端口。
  - `tests/server/test_objectstore.py`：moto 要监听本机端口，沙盒里会挂住。

## 3. 范围

按原因分四类处理，每一类的做法固定：

| 类 | 判断标准 | 做法 |
| --- | --- | --- |
| 要外部服务 | 没有 Postgres、Docker、本机端口、网络就跑不了 | 加 pytest 标记（`postgres`、`docker`、`network`、`local_port`），`conftest.py` 探测不到服务时跳过并说明原因；CI 里开服务跑 |
| 要仓外的东西 | 依赖 `../lumorax-catalog` 等仓外目录 | 把用到的最小样本复制进 `tests/fixtures/`；复制不了的标 `external_repo` 跳过 |
| 真的坏了 | 在服务齐全的环境里仍然红 | 用 `superpowers:systematic-debugging` 查清根因再修；修代码时只改让测试变绿所必需的最小范围 |
| 文档不全 | 文档覆盖测试 | 补文档，不改测试 |

财务单独处理：财务要移到它自己的仓库（[总设计稿第 8 节](2026-11-30-v1-program.md#8-开放问题)第 1 问），移走之前给 `tests/finance` 整体加 `finance` 标记，默认不跑，CI 里单独跑一个允许失败的任务。

不做：任何新功能；改测试的断言来迁就错的行为（除非查清测试本身写错了，并在提交说明里写明）。

## 4. 验收

1. 在一台没有 Postgres、Docker、外网、也没有仓外目录的机器上，单独检出后 `uv run pytest` 全绿：没有失败、没有出错，跳过的每一项都有原因。
2. 在服务齐全的环境里（CI，开 Postgres 与 Docker），`uv run pytest -m "postgres or docker or local_port"` 全绿。
3. `tests/server/butler/` 的失败全部修掉；每一处根因写进提交说明。
4. 门禁 ruff、mypy 全绿。
5. 规划总览第 1 节第 11、12 条删掉；第 10 条里与测试有关的部分删掉（发版本身归 L2）。
6. 在 `docs/guides/testing.md`（新建）里写明：各个标记的含义、本机怎么跑、CI 怎么跑、财务测试为什么默认不跑。
