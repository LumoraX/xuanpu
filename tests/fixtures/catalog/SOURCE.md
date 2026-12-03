# 测试样本目录来源

本目录是 `tests/cli/test_travel_skills.py`、`test_demo_artisans.py`、`tests/server/test_marketplace.py`、
`test_skill_assembly.py` 读取的能力目录样本，布局与原先仓外的 `../lumorax-catalog` 一致
（`skills/<技能库>`、`artisans/<匠人>`），分别校验包规范、样例连接器、能力市场安装与技能装配，测试不再依赖仓外目录。

## 来源

| 样本 | 来源 |
| --- | --- |
| `artisans/order-desk`、`artisans/expense-helper` | 取自本仓 git 历史（提交 `e6746afe` 之前的 `examples/order-desk`、`examples/expense-helper`），原样恢复，不是构造 |
| `skills/common-skills`、`skills/web-skills`、`artisans/travel-planner`、`artisans/driver-dispatch`、`artisans/web-research` | 按测试需要构造的离线夹具，非从 lumorax-catalog 复制：只含测试实际读取的清单、技能、OpenAPI 与出发窗口脚本；技能正文是精简版，不代表真目录的提示词。匠人显式声明按需检索（`exposure.child_recall: deferred`），供回归调用 `search_skills` |

拿到真目录后应以真目录替换并核对。

## 核对点

- 技能分类与标识：location / map-poi / map-route 为 geo，weather 为 environment，departure-window 为 planning，web-search / web-fetch 为 web
- 高德 OpenAPI 的 8 个只读 operation，联网 OpenAPI 的 searchWeb / fetchWebpage（POST，连接器声明 read）
- `calc_departure.py` 的缓冲规则：样本里的脚本按测试期望反推，用来让技能的脚本声明与端到端沙盒链路跑通
  （`test_fixture_departure_window_script_runs` 只核对样本脚本可执行），**不自证数值**。
  缓冲规则本身由 `test_departure_window_script_calculates_exact_buffers` 校验，它标了 `external_repo`，
  只对真目录 `../lumorax-catalog` 里的脚本运行，目录不存在时跳过；样本里的数值与真脚本不同时，以真目录为准
- 匠人对技能库与密钥的依赖顺序：travel-planner 依赖 common-skills、web-skills，密钥 amap-key、deepseek-api-key
