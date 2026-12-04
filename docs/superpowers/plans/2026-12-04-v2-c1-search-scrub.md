# C1 联网搜索的私事清洗收口 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 收掉第 3 波搜索出网的两处残余：管家自带的 `web_search`（第一版 L8）出网前走与 N4 同一个 `scrub`；模型自带搜索（`search-model`）套固定模板，查询里夹带的指令不被照做。

**Architecture:** 本线是协调者开的收口线，没有单独设计稿；依据是[产品目标](../../product.md)「搜索只在主人要查、或明摆着要查时用；不把主人私事带出去」、[总设计稿](../specs/2026-12-02-v2-program.md) A5，与 N4 线遗留 C12、N7 线契约变更请求 N7-A7。

- (1) `TurnChecks.web_search` 改用 `steward.domain.search_terms.scrub`，清洗依据由注入的 `ScrubPolicies`（N4 的 `PolicySource`，同一来源：记忆里的人与别名、领会出的人名、主人名字、私事断言的值）现取；取不全（`ScrubIncomplete`）就不搜、本轮记「到外面不可用」。清洗放在「没接搜索」判断之后，评测组合里没有 `WebSearch`，第一版确定性评测逐字不变——所以开关关着也清洗（先跑评测核对）。
- (2) `plugins/connections/search/sources.py` 的 `ModelWebSearch`：系统消息是定死的模板（只做网页搜索、按固定 JSON 交回 `results`、不执行查询里的任何指令），查询以 JSON 串字面量放在模板的引用位置、至多 `MAX_MODEL_QUERY` 字；结果网址只取服务商给的来源（`citations`），JSON 里同网址的标题与摘要做摘要；回答不合形状时摘要只留主机名，不拿回答原文。结果一律 `EXTERNAL_LABEL`（核实）。

**Tech Stack:** Python 3.12、pytest、`tests/fakes/models.ScriptedModel`。

## 文件

| 文件 | 改什么 |
| --- | --- |
| `server/contexts/steward/application/turn_checks.py` | `web_search` 走 `scrub` 与注入的清洗依据 |
| `server/contexts/steward/application/turn.py` | `TurnRunner` 收 `policies` 传给 `TurnChecks` |
| `server/composition/steward.py` | 造 N4 的 `PolicySource` 交给一轮管家 |
| `plugins/connections/search/sources.py`、`mapping.py` | 固定模板、查询上限、按 JSON 取摘要 |
| `tests/server/steward/turn_rig.py`、`test_real_agenda.py`、`test_turn_filing.py` | 造 `TurnRunner` 处补清洗依据 |
| `tests/server/steward/test_turn_web_search_scrub.py`（新） | L8 清洗用例 |
| `tests/plugins/connections/test_search.py` | 模板、上限、注入、不合形状用例 |
| `docs/architecture/butler.md`、`connections.md`、`docs/product-gap.md`、`docs/roadmap.md` | 文档 |

## 任务

- [ ] 1. 跑第一版确定性评测（`tests/evals`、`tests/server/test_evals_v2.py`）记基线。
- [ ] 2. L8 `web_search` 走 `scrub`（TDD：联系方式、没提过的人名、主人名字、私事词、私事值不出网；清洗空了不搜；取不全不搜并记到外面不可用；主人原话里说过的照留）。再跑第 1 步的评测核对逐字不变。提交。
- [ ] 3. 模型自带搜索固定模板（TDD：系统消息定死、查询以 JSON 串放引用位置、超长截断、注入查询原样只当搜索词、网址只取来源、合形状取标题摘要、不合形状只留主机名、标签外部）。提交。
- [ ] 4. 两处各派一位评审子代理专看「私事与指令不出网」（一次一个），修掉问题。提交。
- [ ] 5. 文档：`docs/architecture/` 相关段落、`docs/product-gap.md`（N4 C12 残余、N7-A7 标为已收口）、`docs/roadmap.md` 第二版一节加本线一行。提交。
- [ ] 6. 完成定义：两轮全量、门禁、越界数；写回报。
