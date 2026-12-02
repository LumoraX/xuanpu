# 测试样本目录来源

四组回归从本目录读取 `skills/<技能库>` 和 `artisans/<匠人>`，分别校验包规范、样例连接器、能力市场安装与技能装配。

## 来源

本目录取自本仓提交 `0e624383` 的离线回归样本。

| 样本 | 来源 |
| --- | --- |
| `artisans/order-desk`、`artisans/expense-helper` | 原样恢复自本仓 Git 历史中提交 `e6746afe` 之前的 `examples/order-desk`、`examples/expense-helper`。 |
| `skills/common-skills`、`skills/web-skills`、`artisans/travel-planner`、`artisans/driver-dispatch`、`artisans/web-research` | 离线夹具，包含清单、技能、OpenAPI 和真实执行的样例出发窗口脚本。匠人显式声明按需检索，供回归调用 `search_skills`。 |

## 回归范围

- 技能分类与标识：location / map-poi / map-route 为 geo，weather 为 environment，departure-window 为 planning，web-search / web-fetch 为 web
- 高德 OpenAPI 的 8 个只读 operation，联网 OpenAPI 的 searchWeb / fetchWebpage（POST，连接器声明 read）
- `calc_departure.py` 验证离线样例脚本按分钟倒推、区分临近与迟到，并通过真实沙盒脚本执行与匠人调用链联动。官方业务目录的规则版本由能力包维护。
- 匠人对技能库与密钥的依赖顺序：travel-planner 依赖 common-skills、web-skills，密钥 amap-key、deepseek-api-key
