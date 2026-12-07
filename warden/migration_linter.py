"""L0 数据库迁移 Expand-and-Contract 静态检查器（ADR 0027、ADR 0038）。

确保 L3 内核自进化与蓝绿切流始终向后兼容（数据库与协议只扩不删）：
- 支持单文件、平铺目录，以及按集合组织的迁移目录
  ``server/kernel/storage/migrations/<collection>/*.{postgres,sqlite}.sql`` 递归扫描；
- 严禁在迁移中出现破坏性缩容 DDL（DROP TABLE / DROP COLUMN / ALTER COLUMN TYPE / RENAME）；
- 严禁新增无默认值的 NOT NULL 列，防止旧槽位代码写入失败导致回滚崩溃。
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

_COMMENT_LINE_RE = re.compile(r"--[^\n]*")
_BLOCK_COMMENT_RE = re.compile(r"/\*[\s\S]*?\*/")
_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bDROP\s+TABLE\b", re.IGNORECASE), "禁止在蓝绿迁移中 DROP TABLE（违反 Expand-and-Contract）"),
    (re.compile(r"\bDROP\s+COLUMN\b", re.IGNORECASE), "禁止在蓝绿迁移中 DROP COLUMN（旧槽位仍在读取该列）"),
    (
        re.compile(r"\bALTER\s+COLUMN\s+\S+\s+(?:SET\s+DATA\s+)?TYPE\b", re.IGNORECASE),
        "禁止直接修改列类型 ALTER COLUMN ... TYPE，请改用新增兼容列",
    ),
    (
        re.compile(r"\bRENAME\s+(?:COLUMN|TO)\b", re.IGNORECASE),
        "禁止直接 RENAME 表或列，请改用新增兼容列过渡",
    ),
)
_ADD_NOT_NULL_RE = re.compile(
    r"\bADD\s+(?:COLUMN\s+)?(?:IF\s+NOT\s+EXISTS\s+)?(\S+)\s+[^;]*?\bNOT\s+NULL\b([^;]*)",
    re.IGNORECASE,
)


def _strip_sql_comments(sql: str) -> str:
    """移除 SQL 单行与块注释，避免注释文本误报。"""
    no_block = _BLOCK_COMMENT_RE.sub(" ", sql)
    return _COMMENT_LINE_RE.sub(" ", no_block)


def lint_migration_sql(name: str, sql: str) -> list[str]:
    """对单份候选 SQL 迁移脚本执行 Expand-and-Contract 安全检查，返回违规列表。"""
    cleaned = _strip_sql_comments(sql)
    errors: list[str] = []
    for pattern, reason in _RULES:
        if pattern.search(cleaned):
            errors.append(f"{name}：{reason}")
    for match in _ADD_NOT_NULL_RE.finditer(cleaned):
        stmt = match.group(0)
        if not re.search(r"\bDEFAULT\b", stmt, re.IGNORECASE):
            col = match.group(1)
            errors.append(f"{name}：新增非空列 {col} 必须提供 DEFAULT 默认值，以确保旧版本代码兼容写入")
    return errors


def _display_name(path: Path, root: Path | None) -> str:
    """计算报错使用的文件名：相对根目录时保留集合目录前缀，防止不同集合重名混淆。"""
    if root is not None:
        try:
            return path.relative_to(root).as_posix()
        except ValueError:
            return path.name
    return path.name


def lint_migration_files(files: list[Path], *, root: Path | None = None) -> list[str]:
    """批量检查一组 SQL 迁移文件。"""
    errors: list[str] = []
    for path in files:
        if path.suffix.lower() != ".sql" or not path.is_file():
            continue
        label = _display_name(path, root)
        errors.extend(lint_migration_sql(label, path.read_text(encoding="utf-8")))
    return errors


def lint_migration_directory(migrations_root: Path) -> list[str]:
    """递归扫描按集合组织的迁移目录（``<collection>/*.{postgres,sqlite}.sql`` 等），返回全部违规。"""
    if not migrations_root.is_dir():
        return [f"{migrations_root}：迁移目录不存在"]
    targets = sorted(p for p in migrations_root.rglob("*.sql") if p.is_file())
    return lint_migration_files(targets, root=migrations_root)


def _collect_sql_targets(raw_paths: list[str]) -> list[tuple[Path, Path | None]]:
    """将命令行传入的文件或目录路径展开为有序 ``(SQL 文件, 可选根目录)`` 列表。"""
    targets: list[tuple[Path, Path | None]] = []
    for raw in raw_paths:
        p = Path(raw)
        if p.is_dir():
            for sql_file in sorted(p.rglob("*.sql")):
                if sql_file.is_file():
                    targets.append((sql_file, p))
        elif p.is_file():
            targets.append((p, None))
    return targets


def main(argv: list[str] | None = None) -> int:
    """命令行入口：对指定迁移文件或目录（支持按集合嵌套目录）执行只扩不删检查并输出 JSON 报告。"""
    parser = argparse.ArgumentParser(description="L0 SQL 迁移 Expand-and-Contract 静态检查器")
    parser.add_argument("paths", nargs="+", help="SQL 文件或包含 *.sql 迁移的目录路径")
    args = parser.parse_args(argv)
    targets = _collect_sql_targets(args.paths)
    errors: list[str] = []
    checked: list[str] = []
    for path, root in targets:
        if path.suffix.lower() != ".sql":
            continue
        label = _display_name(path, root)
        checked.append(label)
        errors.extend(lint_migration_sql(label, path.read_text(encoding="utf-8")))
    print(json.dumps({
        "ok": not errors,
        "checked_files": checked,
        "errors": errors,
    }, ensure_ascii=False, indent=2))
    return 0 if not errors else 2


if __name__ == "__main__":
    raise SystemExit(main())
