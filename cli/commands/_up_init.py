"""``xuanpu up`` 的第二步：数据目录的首次初始化（L2 设计稿第 5.2 节）。

首次运行时在数据目录（0700）里生成根凭据与主密钥：根凭据明文写进 ``root.key``（0600），配置里只存
摘要；``config.yaml``（0600，里面有主密钥）选单人自托管的后端——控制面与核心存储同一个 SQLite 库
``<data_dir>/xuanpu.db``，状态、沙盒、对象存储都用本机实现，第一版开着。

已经初始化过（两个文件都在）时什么都不写。只有其中一个文件时报错，不自动补：主密钥一旦换掉，库里已
加密的密钥就再也读不出来；根凭据的明文丢了，也不能凭空造一把对得上配置里摘要的。两个文件都没了、库
（或它的 WAL、对象目录）却还在时同样报错，不生成新主密钥。
"""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from pathlib import Path  # noqa: TC003 —— dataclass 字段标注
from typing import TYPE_CHECKING, Any

import yaml

from server.kernel.config import ConfigError
from server.kernel.config_sections.owner import OwnerSection
from server.kernel.owner.tenancy import generate_root_key
from server.kernel.secrets import generate_master_key

if TYPE_CHECKING:
    from server.kernel.config import ServerConfig

__all__ = ["CONFIG_FILE", "DB_FILE", "ROOT_KEY_FILE", "InitResult", "default_public_url",
           "ensure_initialized", "follow_data_dir", "is_any_address"]

CONFIG_FILE = "config.yaml"
"""数据目录里的配置文件名。"""

ROOT_KEY_FILE = "root.key"
"""数据目录里存根凭据明文的文件名。"""

DB_FILE = "xuanpu.db"
"""控制面与核心存储共用的 SQLite 库文件名。"""

MASTER_KEY_ID = "k1"
"""首次生成的主密钥的名字。"""

_ANY_ADDRESSES = frozenset({"0.0.0.0", "::", ""})  # noqa: S104 —— 只用来比对，不绑定
"""监听全部网卡的地址写法。"""


@dataclass(frozen=True)
class InitResult:
    """初始化的结果。

    Attributes:
        config_path: ``config.yaml`` 的位置。
        root_key_path: ``root.key`` 的位置。
        created: 这次是否新写了这两个文件（已初始化过时为 False）。
    """

    config_path: Path
    root_key_path: Path
    created: bool


def is_any_address(host: str) -> bool:
    """是不是「全部网卡」的监听地址（``0.0.0.0``、``::``）。"""
    return host in _ANY_ADDRESSES


def default_public_url(host: str, port: int) -> str:
    """没给 ``--public-url`` 时的对外地址：``http://<host>:<port>``，监听全部网卡时用 127.0.0.1。"""
    shown = "127.0.0.1" if is_any_address(host) else host
    if ":" in shown:
        shown = f"[{shown}]"  # IPv6 字面量在 URL 里要加方括号
    return f"http://{shown}:{port}"


def _half_initialized(data_dir: Path, *, missing: str) -> ConfigError:
    """半截初始化的错误：说出缺哪个文件、为什么不自动补、怎么办。"""
    if missing == ROOT_KEY_FILE:
        return ConfigError(
            f"数据目录 {data_dir} 里有 {CONFIG_FILE}，却没有 {ROOT_KEY_FILE}"
            f"（上次初始化可能中途被打断，或 {ROOT_KEY_FILE} 被删了）。"
            "不自动补：配置里只存根凭据的摘要，重新生成的根凭据对不上它。"
            f"办法：还留着根凭据就把它写回 {data_dir / ROOT_KEY_FILE}（权限 0600）；"
            "找不到了就用 `xuanpu keygen root` 生成一把新的，"
            f"把摘要填进 {CONFIG_FILE} 的 root_key_hash，明文写进 {ROOT_KEY_FILE}。")
    return ConfigError(
        f"数据目录 {data_dir} 里有 {ROOT_KEY_FILE}，却没有 {CONFIG_FILE}"
        f"（上次初始化可能中途被打断，或 {CONFIG_FILE} 被删了）。"
        f"不自动补：{CONFIG_FILE} 里有主密钥，重新生成会换掉它，"
        "库里已经加密的密钥就全都读不出来了。"
        f"办法：从备份恢复 {data_dir / CONFIG_FILE}；"
        f"确定这是个全新的目录（没有 {DB_FILE}）就删掉 {ROOT_KEY_FILE}，再运行 xuanpu up。")


_DATA_LEFTOVERS = (DB_FILE, f"{DB_FILE}-wal", f"{DB_FILE}-shm",
                   f"{Path(DB_FILE).stem}-blobs")
"""库留下的痕迹：库文件、WAL、共享内存文件、库文件旁的对象目录（``<库名>-blobs/``）。"""


def _orphaned_data(data_dir: Path, leftovers: list[str]) -> ConfigError:
    """配置与根凭据都没了、库还在的错误：说出有什么、为什么不生成新密钥、怎么办。"""
    found = "、".join(leftovers)
    return ConfigError(
        f"数据目录 {data_dir} 里没有 {CONFIG_FILE} 和 {ROOT_KEY_FILE}，却有 {found}。"
        f"不生成新的主密钥：库里已加密的密钥只认原来 {CONFIG_FILE} 里的主密钥，换一把就全都读不出来了。"
        f"办法：从备份恢复 {data_dir / CONFIG_FILE} 与 {data_dir / ROOT_KEY_FILE}，再运行 xuanpu up；"
        f"确定不要这些数据、想从头开始，就先把 {found} 挪出这个目录（别直接删，留作备份），"
        "再运行 xuanpu up。")


def _render_config(data_dir: Path, *, root_key_hash: str, master_key: str, host: str, port: int,
                   public_url: str | None) -> dict[str, Any]:
    """首次初始化写的配置：单人自托管的后端组合。"""
    v1: dict[str, Any] = {
        "enabled": True,
        "core": {"backend": "sqlite", "sqlite_path": str(data_dir / DB_FILE)},
    }
    # 主人线（L1）合入后才有 signup 字段；没有时写进去会让配置加载失败
    if "signup" in OwnerSection.model_fields:
        v1["owner"] = {"signup": "closed"}
    return {
        "data_dir": str(data_dir),
        "root_key_hash": root_key_hash,
        "master_keys": {MASTER_KEY_ID: master_key},
        "primary_master_key": MASTER_KEY_ID,
        "listen": {"host": host, "port": port},
        "public_url": public_url if public_url is not None else default_public_url(host, port),
        "control_plane": {"backend": "sqlite"},
        "state": {"backend": "local"},
        "sandbox": {"backend": "local"},
        "object_store": {"backend": "local"},
        "v1": v1,
    }


def _write_private(path: Path, text: str) -> None:
    """以 0600 写文件：先写同目录的临时文件，再原子地换上，不留半个文件。

    上次中途被打断留下的临时文件先删掉（它的权限未必是 0600），再以 ``O_EXCL`` 新建，并在写内容
    之前 ``fchmod`` 成 0600，不受 umask 影响。
    """
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        os.fchmod(handle.fileno(), 0o600)
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def ensure_initialized(data_dir: Path, *, host: str, port: int,
                       public_url: str | None) -> InitResult:
    """首次运行时初始化数据目录；已初始化过什么都不写。

    Args:
        data_dir: 数据目录（绝对路径）。
        host: 首次写进配置的监听地址。
        port: 首次写进配置的端口。
        public_url: 首次写进配置的对外地址；不给就是 ``http://<host>:<port>``
            （监听全部网卡时用 127.0.0.1）。

    Raises:
        ConfigError: 只有 ``config.yaml``、``root.key`` 其中一个（半截初始化）；或两个都没有、
            库却还在（库文件、WAL 或对象目录）。
    """
    config_path = data_dir / CONFIG_FILE
    root_key_path = data_dir / ROOT_KEY_FILE
    has_config, has_key = config_path.exists(), root_key_path.exists()
    if has_config and has_key:
        return InitResult(config_path, root_key_path, created=False)
    if has_config or has_key:
        raise _half_initialized(data_dir, missing=ROOT_KEY_FILE if has_config else CONFIG_FILE)
    # 密钥文件都没了、库还在：新铸的主密钥解不开库里的密钥，不能当全新目录初始化
    leftovers = [name for name in _DATA_LEFTOVERS if (data_dir / name).exists()]
    if leftovers:
        raise _orphaned_data(data_dir, leftovers)
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(data_dir, 0o700)  # 目录早已存在时 mkdir 的权限不生效
    root_key, root_key_hash = generate_root_key()
    master_key = base64.b64encode(generate_master_key()).decode("ascii")
    config = _render_config(data_dir, root_key_hash=root_key_hash, master_key=master_key,
                            host=host, port=port, public_url=public_url)
    # 先写根凭据再写配置：中途被打断时只会剩下 root.key，此时还没有用主密钥加密过任何东西
    _write_private(root_key_path, f"{root_key}\n")
    _write_private(config_path, yaml.safe_dump(config, allow_unicode=True, sort_keys=False))
    return InitResult(config_path, root_key_path, created=True)


def _same_place(a: Path, b: Path) -> bool:
    """两个路径是否指同一处（解析符号链接后比，``/var`` 与 ``/private/var`` 算同一处）。"""
    return a.resolve() == b.resolve()


def _stale_paths(data_dir: Path, config: ServerConfig) -> dict[tuple[str, ...], str]:
    """配置里还指着别处的路径（键路径 → 改到 ``data_dir`` 下的新值）。

    查三处：``data_dir``；``v1.core.sqlite_path`` 与 ``control_plane.sqlite.path``（给了才查），库文件
    不在 ``data_dir`` 里就改成 ``data_dir`` 下的同名文件。
    """
    stale: dict[tuple[str, ...], str] = {}
    if not _same_place(config.data_dir, data_dir):
        stale[("data_dir",)] = str(data_dir)
    files = {("v1", "core", "sqlite_path"): config.v1.core.sqlite_path,
             ("control_plane", "sqlite", "path"): config.control_plane.sqlite.path}
    for keys, path in files.items():
        if path is not None and not _same_place(path.parent, data_dir):
            stale[keys] = str(data_dir / path.name)
    return stale


def follow_data_dir(data_dir: Path, config: ServerConfig) -> Path | None:
    """数据目录被搬走或从备份拷来时，把配置里的路径改到 ``data_dir``（以给定目录里的数据为准）。

    改的是 ``config.yaml`` 的原文（``${NAME}`` 占位符原样保留，不把展开后的值写回文件），以 0600
    原子替换。

    Args:
        data_dir: 命令行给的数据目录（绝对路径），里面已有 ``config.yaml``。
        config: 从这个 ``config.yaml`` 读出的配置。

    Returns:
        配置原来指的数据目录（改写过）；已经对上时为 ``None``，什么都不写。

    Raises:
        ConfigError: ``config.yaml`` 的顶层不是映射。
    """
    stale = _stale_paths(data_dir, config)
    if not stale:
        return None
    path = data_dir / CONFIG_FILE
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} 的顶层必须是映射")
    for keys, value in stale.items():
        node = raw
        for key in keys[:-1]:
            # 校验过的配置里这些键可能省略（取缺省值），缺的一层补成空映射
            node = node.setdefault(key, {})
        node[keys[-1]] = value
    _write_private(path, yaml.safe_dump(raw, allow_unicode=True, sort_keys=False))
    return config.data_dir
