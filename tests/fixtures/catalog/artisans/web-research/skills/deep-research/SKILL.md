---
name: deep-research
description: 联网调研助手：先搜后抓，给出带来源的结论
version: 1.0.0
type: composite
entry: true
exposure:
  child_recall: deferred
child_skills:
  - web-search
  - web-fetch
---
# 联网调研

先用 `search_skills` 发现联网技能，再用 `call_skill` 调用 `web-search` 检索，挑出最相关的网页后用 `web-fetch` 精读。
结论里每条事实都附来源链接；脚本沙盒保持断网，联网只经连接器进行。
