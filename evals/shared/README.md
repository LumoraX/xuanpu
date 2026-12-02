# 分享的对话

这里只放**主人明确选择分享**之后导出的对话包，评测器从这里读它们当作场景之外的度量样本。第一版产品里还没有「分享一段对话」的入口（第一版清单里没有），所以这个目录**没有数据**；本线只定格式。

依据：产品目标第 1 节「它们在写好的测试场景和主人主动分享的对话上量，不看主人没分享的内容」，与第 5 节「改进不靠看主人的内容」。

## 格式

一个包是一个 JSON 文件，必须通过 [`../shared.schema.json`](../shared.schema.json)：

| 字段 | 含义 |
| --- | --- |
| `format` | 固定 `xuanpu.shared-conversation/1` |
| `grant` | 分享凭据：`grant_id`、`owner_id`、`granted_at`、可选 `expires_at`、`scope`（`conversation` 与可选的 `records`）、可选 `purpose: "evaluation"` |
| `messages` | 分享范围内的对话：`role`（`owner`/`butler`）、`text`、`at`、可选 `cards` |
| `records` | `scope` 含 `records` 时才有：同期的留痕，只有摘要与引用（摘要至多 200 字） |

## 规矩

- 没有凭据、凭据过期、范围不含的内容，评测器一律不读。
- 包里不得有主人没分享的任何内容；导出由产品里的分享入口生成，不手工从库里拷。
- 评测器不读生产库：`evals/` 里没有任何数据库驱动的 import（`tests/evals/test_static.py` 核对）。
