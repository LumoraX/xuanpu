#!/usr/bin/env bash
# 测试服务器脚本共用的小函数：日志、必填变量、幂等的 ensure、带重试的命令。
# 只被 source，不单独运行。
set -euo pipefail

# 打印一行带前缀的日志到标准错误（标准输出留给命令的结果）。
log() {
  printf '[xuanpu-gcp] %s\n' "$*" >&2
}

# 缺必填环境变量时退出码 2；参数是变量名列表，只检查是否非空，从不打印变量值。
require_env() {
  local name missing=0
  for name in "$@"; do
    if [ -z "${!name:-}" ]; then
      log "缺少环境变量 ${name}"
      missing=1
    fi
  done
  if [ "$missing" -ne 0 ]; then
    exit 2
  fi
}

# ensure <描述命令…> -- <创建命令…>
# 描述命令成功就跳过；否则执行创建命令。描述与创建都可以是函数名。
ensure() {
  local describe=() create=() seen=0 arg
  for arg in "$@"; do
    if [ "$arg" = "--" ] && [ "$seen" -eq 0 ]; then
      seen=1
    elif [ "$seen" -eq 0 ]; then
      describe+=("$arg")
    else
      create+=("$arg")
    fi
  done
  if [ "$seen" -eq 0 ] || [ "${#describe[@]}" -eq 0 ] || [ "${#create[@]}" -eq 0 ]; then
    log "ensure 用法：ensure <描述命令…> -- <创建命令…>"
    return 2
  fi
  local out
  if out="$("${describe[@]}" 2>&1)"; then
    log "已存在，跳过：${describe[*]:0:4}"
    return 0
  fi
  # 只有“不存在”才去创建；权限不足、网络故障等其他失败一律中止，不拿创建去掩盖。
  if ! printf '%s' "$out" | grep -Eiq 'NOT_FOUND|was not found|not found|does not exist|HTTPError 404'; then
    log "查询失败（不是“不存在”），中止：${describe[*]:0:4}"
    printf '%s\n' "$out" >&2
    return 1
  fi
  log "创建：${create[*]:0:4}"
  "${create[@]}"
}

# retry <次数> <命令…>：授权刚建的账号时，云端传播有延迟，失败后重试；用尽仍失败就失败。
retry() {
  local tries="$1" n=1
  shift
  until "$@"; do
    if [ "$n" -ge "$tries" ]; then
      log "重试 ${tries} 次仍失败：$*"
      return 1
    fi
    n=$((n + 1))
    sleep "${RETRY_SLEEP:-5}"
  done
}
