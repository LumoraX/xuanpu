"""边界违规的确定性计数：数「直接导入边」，与 .importlinter 里五份合约逐条对应。

import-linter 报告的是最短导入链，同长度的链会随运行波动（实测同一份代码在 584–586 之间跳），
不能当基线。这里改数直接导入边（importer 模块 -> imported 模块，按模块去重），
同一份代码每次结果相同。间接链仍由 lint-imports 的报告给出，只是不进数字。

输出：每份合约一行 ``VIOLATIONS_<key>=<n>``，最后一行 ``VIOLATIONS_TOTAL=<n>``。
"""

from __future__ import annotations

import sys
from pathlib import Path

import grimp

REPO_ROOT = Path(__file__).resolve().parents[2]
# 上下文名取自 server/contexts/ 下带 __init__.py 的目录，新增上下文自动计入
CONTEXTS = tuple(
    sorted(
        d.name
        for d in (REPO_ROOT / "server" / "contexts").iterdir()
        if d.is_dir() and (d / "__init__.py").is_file()
    )
)
# 各上下文公开入口：自己的 api、events，steward.commission 的 api、events，steward.inquiry.events，
# 治理的隔间端口 governance.compartments_api，以及纠偏学习的事件 steward.learning.events（W4-0）
PUBLIC = {"api", "events"}
PUBLIC_EXTRA = {"server.contexts.steward.commission.api", "server.contexts.steward.commission.events",
                "server.contexts.steward.inquiry.events", "server.contexts.governance.compartments_api",
                "server.contexts.steward.learning.events"}
# domain 不得直接 import 的 IO 库（与 .importlinter 的 domain_no_io 一致）
IO_ROOTS = {"asyncpg", "aiosqlite", "httpx", "boto3", "fastapi", "starlette", "sqlite3", "socket", "subprocess"}
# 分层，自上而下
LAYERS = ("server.api", "server.contexts", "server.kernel")


def under(module: str, prefix: str) -> bool:
    """module 是 prefix 本身或它的子模块。"""
    return module == prefix or module.startswith(prefix + ".")


def layer_of(module: str) -> int | None:
    """模块所在的层序号（0 最高），不在三层里返回 None。"""
    for index, layer in enumerate(LAYERS):
        if under(module, layer):
            return index
    return None


def context_of(module: str) -> str | None:
    """模块所属的上下文名，不在任何上下文里返回 None。"""
    for ctx in CONTEXTS:
        if under(module, f"server.contexts.{ctx}"):
            return ctx
    return None


def is_public_entry(module: str) -> bool:
    """被导入的模块是不是某个上下文的公开入口。"""
    ctx = context_of(module)
    if ctx is None:
        return False
    if module in PUBLIC_EXTRA:
        return True
    return module in {f"server.contexts.{ctx}.{name}" for name in PUBLIC}


def violated(importer: str, imported: str) -> list[str]:
    """一条直接导入边违反了哪几份合约（合约键名列表）。"""
    keys: list[str] = []
    a, b = layer_of(importer), layer_of(imported)
    if a is not None and b is not None and b < a:
        keys.append("layers")
    ca, cb = context_of(importer), context_of(imported)
    if ca and cb and ca != cb and not is_public_entry(imported):
        keys.append("independence")
    if under(importer, "server.kernel") and under(imported, "server.contexts"):
        keys.append("kernel_no_contexts")
    parts = importer.split(".")
    in_domain = ca is not None and len(parts) >= 4 and parts[3] == "domain"
    if in_domain and imported.split(".")[0] in IO_ROOTS:
        keys.append("domain_no_io")
    if under(importer, "plugins") and (
        under(imported, "server.contexts") or under(imported, "server.platform")
    ):
        keys.append("plugins_isolated")
    return keys


def main() -> int:
    """建图、数边、打印各合约与合计。"""
    # 从任意目录运行都要能找到仓库根下的 server、plugins
    sys.path.insert(0, str(REPO_ROOT))
    graph = grimp.build_graph("server", "plugins", include_external_packages=True)
    counts = {
        k: 0 for k in ("layers", "independence", "kernel_no_contexts", "domain_no_io", "plugins_isolated")
    }
    for importer in sorted(graph.modules):
        for imported in sorted(graph.find_modules_directly_imported_by(importer)):
            for key in violated(importer, imported):
                counts[key] += 1
    for key, value in counts.items():
        print(f"VIOLATIONS_{key}={value}")
    print(f"VIOLATIONS_TOTAL={sum(counts.values())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
