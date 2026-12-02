---
name: map-poi
description: 检索地点的精确地址与坐标
display_name: 地点检索
category: geo
tags: [地图, 地点, POI, 地址]
version: 1.0.0
type: composite
tool_names:
  - api__amap__searchPoi
  - api__amap__geocode
---
# 地点检索

用 `api__amap__searchPoi` 按关键字与城市检索地点，返回名称、地址、坐标与 adcode；有多个候选时列出前几个请员工确认。
