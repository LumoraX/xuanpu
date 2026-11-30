---
name: location
description: 解析当前位置与坐标
display_name: 当前定位
category: geo
tags: [定位, 当前位置, IP定位]
version: 1.0.0
type: composite
tool_names:
  - api__amap__ipLocate
  - api__amap__regeocode
---
# 当前定位

用 `api__amap__ipLocate` 按 IP 推算员工所在城市与大致坐标；已有坐标时用 `api__amap__regeocode` 转成地址。
回答里必须写明这是按 IP 推算的粗略位置，并给出城市、adcode 与坐标。查不到就如实说查不到。
