---
name: web-search
description: 联网搜索公开资料
display_name: 联网搜索
category: web
tags: [联网, 搜索, 调研]
version: 1.0.0
type: composite
tool_names:
  - api__web__searchWeb
---
# 联网搜索

用 `api__web__searchWeb` 按关键词检索公开网页，请求体为 `{"body": {"query": ..., "count": 5, "need_content": false}}`。
只引用返回结果里出现的标题、链接与摘要，并附上来源链接；没有结果就如实说没有。
