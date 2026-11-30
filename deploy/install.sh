#!/usr/bin/env sh
# 玄圃一条命令安装：curl -fsSL <地址>/install.sh | sh
#
# 环境变量：
#   XUANPU_RELEASE_URL  发布附件的目录地址（缺省 GitHub 最新发布）；其下要有 wheels.txt 与各轮子
#   XUANPU_UP_ARGS      原样透传给 `xuanpu up` 的参数
#
# 写成 POSIX sh：`| sh` 时 stdin 就是脚本本身，不能中途换成 bash。
set -eu

RELEASE_URL="${XUANPU_RELEASE_URL:-https://github.com/LumoraX/xuanpu/releases/latest/download}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/xuanpu-install.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
trap 'exit 1' INT TERM

# 没有 uv 先装：下载到文件再执行，下载失败就地中止（管道会吞掉 curl 的失败）
if ! command -v uv >/dev/null 2>&1; then
  echo "安装 uv ..."
  curl -LsSf https://astral.sh/uv/install.sh -o "$WORK/uv-install.sh"
  sh "$WORK/uv-install.sh" </dev/null
  PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  export PATH
  command -v uv >/dev/null 2>&1 || { echo "uv 安装后仍找不到 uv" >&2; exit 1; }
fi

# 轮子清单：发版时随附的 wheels.txt，每行一个轮子文件名
curl -fsSL "$RELEASE_URL/wheels.txt" -o "$WORK/wheels.txt"

# 按文件名前缀挑出四个轮子；`taifeng-` 与 `taifeng_sandbox-` 前缀互不相含
pick() {
  found="$(grep "^$1-" "$WORK/wheels.txt" | head -n 1 || true)"
  if [ -z "$found" ]; then
    echo "wheels.txt 里没有 $1 的轮子" >&2
    exit 1
  fi
  printf '%s/%s' "$RELEASE_URL" "$found"
}

MAIN="$(pick xuanpu)"
KERNEL="$(pick taifeng)"
SANDBOX="$(pick taifeng_sandbox)"
STORES="$(pick taifeng_stores)"

echo "安装玄圃 ..."
uv tool install --force "$MAIN" --with "$KERNEL" --with "$SANDBOX" --with "$STORES" </dev/null

# uv tool 的可执行文件目录：以 uv 自己报的为准；只有这条命令失败（很老的 uv）才退回默认的
# ~/.local/bin，这是唯一的兜底，且只影响 PATH
BIN_DIR="$(uv tool dir --bin 2>/dev/null </dev/null || true)"
PATH="${BIN_DIR:-$HOME/.local/bin}:$PATH"
export PATH

# exec 不会触发 EXIT 的 trap，先清掉临时目录
rm -rf "$WORK"

echo "启动玄圃 ..."
# 参数有意按空白拆分
# shellcheck disable=SC2086
exec xuanpu up ${XUANPU_UP_ARGS:-}
