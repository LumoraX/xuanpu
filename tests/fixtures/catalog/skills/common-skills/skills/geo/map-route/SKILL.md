---
name: map-route
description: 查询驾车与地铁耗时
display_name: 路线规划
category: geo
tags: [地图, 路线规划, 导航]
version: 1.0.0
type: composite
tool_names:
  - api__amap__planDrivingRoute
  - api__amap__planTransitRoute
  - api__amap__planWalkingRoute
---
# 路线规划

起点与终点都用「经度,纬度」。按员工的出行方式选用驾车、公共交通或步行接口，只报告接口返回的耗时（秒）与距离，不心算。
