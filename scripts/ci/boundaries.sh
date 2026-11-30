#!/usr/bin/env bash
# 边界报告：跑 import-linter，打印完整输出，最后一行固定为
#   BROKEN_CONTRACTS=<n> VIOLATIONS=<m>
# 只报告、不阻断：退出码恒为 0。口径与基线见 docs/architecture/boundaries.md。
#
# VIOLATIONS 的算法：由 scripts/ci/count_boundary_violations.py 数「直接导入边」
# （importer 模块 -> imported 模块，按合约分别数、再求和）。不数 import-linter 打印的导入链：
# 同长度的最短链每次运行会变（实测同一份代码 584–586 之间跳），做不了基线。
# import-linter 自己没跑成（配置错、没安装）时输出哨兵值 BROKEN_CONTRACTS=99 VIOLATIONS=999999，
# 让数字显著大于任何基线，而不是悄悄报 0。
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT" || exit 0

# 顺序：环境变量 LINT_IMPORTS 指定的 > 仓库虚拟环境 > PATH
if [ -n "${LINT_IMPORTS:-}" ] && [ -x "$LINT_IMPORTS" ]; then
    LINT="$LINT_IMPORTS"
elif [ -x "$ROOT/.venv/bin/lint-imports" ]; then
    LINT="$ROOT/.venv/bin/lint-imports"
elif command -v lint-imports >/dev/null 2>&1; then
    LINT="$(command -v lint-imports)"
else
    LINT=""
fi

if [ -z "$LINT" ]; then
    echo "错误：找不到 lint-imports（先 uv sync --all-extras 安装 import-linter）"
    echo "BROKEN_CONTRACTS=99 VIOLATIONS=999999"
    exit 0
fi

OUT="$(mktemp "${TMPDIR:-/tmp}/boundaries.XXXXXX")" || { echo "错误：无法创建临时文件"; echo "BROKEN_CONTRACTS=99 VIOLATIONS=999999"; exit 0; }
trap 'rm -f "$OUT"' EXIT

# lint-imports 有越界时退出码非 0，这里不能因此中断，所以不用 set -e
COLUMNS=200 "$LINT" >"$OUT" 2>&1
cat "$OUT"

SUMMARY="$(grep -E '^Contracts: [0-9]+ kept, [0-9]+ broken\.' "$OUT" | tail -n 1)"
if [ -z "$SUMMARY" ]; then
    echo "错误：lint-imports 没有给出合约汇总，可能是配置或环境出错"
    echo "BROKEN_CONTRACTS=99 VIOLATIONS=999999"
    exit 0
fi

# 计数脚本用与 lint-imports 同一个虚拟环境的解释器（它依赖 grimp）
PY="$(dirname "$LINT")/python"
[ -x "$PY" ] || PY="$(command -v python3 || true)"
COUNT_OUT="$("$PY" "$ROOT/scripts/ci/count_boundary_violations.py" 2>&1)"
echo "$COUNT_OUT"
VIOLATIONS="$(echo "$COUNT_OUT" | sed -n -E 's/^VIOLATIONS_TOTAL=([0-9]+)$/\1/p')"
if [ -z "$VIOLATIONS" ]; then
    echo "错误：违规计数脚本没有给出合计"
    echo "BROKEN_CONTRACTS=99 VIOLATIONS=999999"
    exit 0
fi

BROKEN="$(echo "$SUMMARY" | sed -E 's/^Contracts: [0-9]+ kept, ([0-9]+) broken\..*/\1/')"
echo "BROKEN_CONTRACTS=${BROKEN} VIOLATIONS=${VIOLATIONS}"
exit 0
