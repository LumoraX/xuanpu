---
name: web-fetch
description: 抓取网页正文并转为 Markdown
display_name: 网页抓取
category: web
tags: [联网, 抓取, 网页]
version: 1.0.0
type: composite
tool_names:
  - api__web__fetchWebpage
---
# 网页抓取

用 `api__web__fetchWebpage` 精读一个网页，请求体为 `{"body": {"url": ...}}`。只依据返回的正文作答，并附上网址。
