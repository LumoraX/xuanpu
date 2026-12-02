---
name: departure-window
description: 用脚本精确倒推出发与提醒时间
display_name: 出发窗口
category: planning
tags: [出发时间, 提醒, 缓冲]
version: 1.0.0
type: atomic
scripts:
  - name: calc_departure
    path: scripts/calc_departure.py
    language: python
    description: 按到达时间、通行耗时、出行方式与天气精确计算建议出发与提醒时间
    timeout_seconds: 10
    args_schema:
      type: object
      properties:
        target_arrival: {type: string, description: 目标到达时刻（ISO 8601，带时区偏移）}
        duration_seconds: {type: integer, description: 路线接口给出的通行耗时（秒）}
        mode: {type: string, description: "出行方式：driving / chauffeur / transit / walking"}
        weather: {type: string, description: 天气现象，如 晴、小雨、暴雨}
        timezone: {type: string, description: IANA 时区，如 Asia/Shanghai}
        now_iso: {type: string, description: 当前时刻（ISO 8601，带时区偏移）}
        extra_buffer_minutes: {type: integer, description: 额外缓冲（分钟）}
        remind_before_minutes: {type: integer, description: 提前多少分钟提醒}
      required: [target_arrival, duration_seconds, mode, weather, timezone, now_iso]
---
# 出发窗口

时间计算一律交给脚本 `calc_departure`，不要心算。把路线接口的耗时、出行方式与天气传入，
向员工报告脚本返回的建议出发时刻与提醒时刻，以及各项缓冲的构成。
