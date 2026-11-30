# 文档总入口

先看[产品目标](product.md)：它是一切的依据。其余文档与它冲突时，以它为准。

| 文档 | 是什么 | 给谁看 |
| --- | --- | --- |
| [product.md](product.md) | **产品目标**：玄圃要做成什么样（只写目标，不写现状） | 所有人；先看这里 |
| [target-architecture.md](target-architecture.md) | **目标架构**：要做成产品目标，代码应该长成什么样，以及怎么从现在走过去 | 开发者 |
| [decisions/](decisions/README.md) | **现行决策**（ADR）：全部以产品目标为依据；旧编号的去向也在这里 | 开发者 |
| [product-gap.md](product-gap.md) | **产品差距**：目标与现在逐条对照 | 所有人 |
| [roadmap.md](roadmap.md) | **规划总览**：先修的底线、生产现状、从现在走到目标的阶段 | 所有人；想知道「先做什么」看这里 |
| [architecture/](architecture/README.md) | **现有代码怎么工作**（活文档）：架构总览、业务包规范、HTTP 接口、内核缺口清单、[舞台皮肤](architecture/stage-skins.md) | 查字段与接口的人；开发者 |
| [guides/](guides/README.md) | **使用手册**：当前版本怎么用、怎么部署 | 使用与部署的人 |
| `superpowers/specs/`、`superpowers/plans/` | 新写的设计稿与计划（2026-11-29 旧稿已全部删除）；必须以产品目标为依据，并在规划总览里链接 | 开发者 |

可以直接运行的样例在 [`examples/`](../examples/)；发布与验收记录在 [`guides/releases/`](guides/releases/)，是带日期的历史记录，不随产品方向改写。
