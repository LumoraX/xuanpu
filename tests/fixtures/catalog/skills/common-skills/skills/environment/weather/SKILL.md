---
name: weather
description: 查询实况天气与出行影响
display_name: 天气预报
category: environment
tags: [天气, 降雨, 预报]
version: 1.0.0
type: composite
tool_names:
  - api__amap__getWeather
---
# 天气预报

用 `api__amap__getWeather`（city 填 adcode）查实况或预报，说明天气现象、气温，以及对出行时间的影响（雨雪要多留缓冲）。
