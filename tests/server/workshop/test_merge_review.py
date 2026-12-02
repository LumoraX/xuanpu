"""合并评审的修复：删工作区不跟随符号链接、本机后端只供开发、数据不在沙盒可读处、
成果标签不高于推断、上游文件夹不与主人的文件撞名、下载接口不让浏览器执行内容。"""

from __future__ import annotations

import logging
import os
import stat
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from server.api import create_app
from server.composition import compose_all
from server.contexts.vault.api import VaultApi
from server.contexts.workshop.adapters.sandbox_runner import _remove_tree, _stage_inputs
from server.contexts.workshop.api import JobSpec
from server.contexts.workshop.application.ports import JobExecutor, JobInput
from server.contexts.workshop.domain.labels import model_input_labels
from server.kernel.config import ServerConfig
from server.kernel.scope import OWNER_LABEL, Label
from tests.server.test_v1_wiring import config
from tests.server.workshop.support import A, ScriptedExecutor, deliver, idle, make_workshop, md

if TYPE_CHECKING:
    from pathlib import Path

MODULES = ["server.composition.workshop", "tests.fakes.composition_filler"]


# ---- 1：删工作区不跟随符号链接 ----


def _host(tmp_path: Path) -> Path:
    """工作区外的「宿主」目录：0o555，里面一个 0o444 的文件。"""
    host = tmp_path / "host"
    host.mkdir()
    (host / "secret.txt").write_text("宿主的文件")
    os.chmod(host / "secret.txt", 0o444)
    os.chmod(host, 0o555)
    return host


def _job(tmp_path: Path) -> tuple[Path, Path]:
    """一个派工目录：``ws/inputs/victim/a.txt``，输入目录都已只读。返回 (派工目录, victim)。"""
    job = tmp_path / "job"
    inputs = job / "ws" / "inputs"
    (inputs / "victim").mkdir(parents=True)
    (inputs / "victim" / "a.txt").write_text("x")
    os.chmod(inputs / "victim" / "a.txt", 0o444)
    os.chmod(inputs / "victim", 0o555)
    os.chmod(inputs, 0o555)
    return job, inputs / "victim"


def _swap(victim: Path, host: Path) -> None:
    """模拟没被杀掉的沙盒进程：把 victim 目录换成指向宿主目录的符号链接。"""
    os.chmod(victim.parent, 0o755)
    os.chmod(victim, 0o755)
    for child in victim.iterdir():
        child.unlink()
    victim.rmdir()
    victim.symlink_to(host, target_is_directory=True)


def _host_intact(host: Path) -> None:
    """宿主目录与文件的权限、内容都没被动过。"""
    assert stat.S_IMODE(os.lstat(host).st_mode) == 0o555
    assert stat.S_IMODE(os.lstat(host / "secret.txt").st_mode) == 0o444
    assert (host / "secret.txt").read_text() == "宿主的文件"


def _restore(host: Path) -> None:
    """让 pytest 能删掉临时目录。"""
    os.chmod(host, 0o755)


def test_remove_tree_swap_after_link_check(tmp_path: Path,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """检查「不是链接」之后、改权限之前目录被换成链接：宿主目录的权限不被改。"""
    host = _host(tmp_path)
    job, victim = _job(tmp_path)
    real = os.path.islink

    def racing(path: Any) -> bool:
        """第一次问到 victim 时先答「不是链接」，再把它换掉。"""
        if os.fspath(path) == str(victim) and not real(victim):
            _swap(victim, host)
            return False
        return real(path)

    monkeypatch.setattr(os.path, "islink", racing)
    try:
        _remove_tree(job)
        monkeypatch.undo()
        assert not os.path.lexists(job)
        _host_intact(host)
    finally:
        _restore(host)


def test_remove_tree_swap_during_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """列完目录后 victim 被换成链接：只删掉链接本身，宿主目录与文件原样。"""
    host = _host(tmp_path)
    job, victim = _job(tmp_path)
    real = os.scandir

    class Listing:
        """先列完再换的目录迭代器（兼容 ``with`` 与 ``next``）。"""

        def __init__(self, target: Any) -> None:
            """列出目录；列到 victim 就把它换掉。"""
            with real(target) as it:
                self.entries = list(it)
            self._it = iter(self.entries)
            if any(e.name == "victim" for e in self.entries) and not os.path.islink(victim):
                _swap(victim, host)

        def __enter__(self) -> Listing:
            """上下文。"""
            return self

        def __exit__(self, *exc: object) -> None:
            """无事可做。"""

        def __iter__(self) -> Listing:
            """自身即迭代器。"""
            return self

        def __next__(self) -> Any:
            """下一项。"""
            return next(self._it)

        def close(self) -> None:
            """无事可做。"""

    monkeypatch.setattr(os, "scandir", Listing)
    try:
        _remove_tree(job)
        monkeypatch.undo()
        assert not os.path.lexists(job)
        _host_intact(host)
    finally:
        _restore(host)


def test_remove_tree_readonly_tree(tmp_path: Path) -> None:
    """没有竞争时：只读的输入树整个删掉。"""
    job, _ = _job(tmp_path)
    os.chmod(job / "ws", 0o555)
    _remove_tree(job)
    assert not os.path.lexists(job)


# ---- 1、3：本机后端只供开发；数据目录不能落在沙盒可读处 ----


def _cfg(data_dir: Path | str, **workshop: Any) -> ServerConfig:
    """``config()`` 换数据目录与 ``v1.workshop`` 段。"""
    raw = config().model_dump(mode="json")
    raw["data_dir"] = str(data_dir)
    raw["v1"]["workshop"] = workshop
    return ServerConfig.model_validate(raw)


def test_local_backend_warns_dev_only(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """没覆盖执行器、用本机沙盒后端：启动时记一条 WARNING，说明只供开发。"""
    with caplog.at_level(logging.WARNING, logger="server.composition.workshop"):
        compose_all(_cfg(tmp_path / "data"), modules=MODULES)
    assert any(r.levelno == logging.WARNING and "只供开发" in r.getMessage()
               for r in caplog.records)


def test_overridden_executor_does_not_warn(tmp_path: Path,
                                           caplog: pytest.LogCaptureFixture) -> None:
    """执行器被覆盖（测试、评测）不开沙盒，不记这条 WARNING。"""
    with caplog.at_level(logging.WARNING, logger="server.composition.workshop"):
        compose_all(_cfg(tmp_path / "data"), modules=MODULES,
                    overrides={JobExecutor: ScriptedExecutor()})
    assert not [r for r in caplog.records if "只供开发" in r.getMessage()]


@pytest.mark.parametrize("data_dir", ["/opt/xuanpu-data", "/usr/local/xuanpu", "/Library/xp"])
def test_refuses_data_dir_under_system_readable_root(data_dir: str) -> None:
    """数据目录在本机沙盒的系统可读目录下：拒绝启动，说清哪个目录。"""
    with pytest.raises(ValueError, match="沙盒可读"):
        compose_all(_cfg(data_dir), modules=MODULES)


def test_refuses_data_under_extra_readable_root(tmp_path: Path) -> None:
    """数据目录、工作区或对象字节目录在 ``extra_readable_roots`` 下：拒绝启动。"""
    with pytest.raises(ValueError, match="沙盒可读"):
        compose_all(_cfg(tmp_path / "data", extra_readable_roots=[str(tmp_path)]),
                    modules=MODULES)
    with pytest.raises(ValueError, match="沙盒可读"):
        compose_all(_cfg(tmp_path / "data", extra_readable_roots=[str(tmp_path / "py")],
                         workspace_dir=str(tmp_path / "py" / "ws")), modules=MODULES)
    raw = _cfg(tmp_path / "data", extra_readable_roots=[str(tmp_path / "py")]).model_dump(
        mode="json")
    raw["v1"]["core"] = {"backend": "sqlite", "sqlite_path": str(tmp_path / "py" / "core.db")}
    with pytest.raises(ValueError, match="沙盒可读"):
        compose_all(ServerConfig.model_validate(raw), modules=MODULES)


def test_data_outside_readable_roots_composes(tmp_path: Path) -> None:
    """数据都在可读目录之外：照常组合。"""
    compose_all(_cfg(tmp_path / "data", extra_readable_roots=[str(tmp_path / "py")]),
                modules=MODULES)


# ---- 2：成果标签不高于推断 ----


@pytest.mark.parametrize("inputs", [(), (OWNER_LABEL,), (Label(A.compartment, "external"),)])
def test_model_input_labels_always_carry_job_label(inputs: tuple[Label, ...]) -> None:
    """交给模型的输入标签总带着派工文档自己的标签，从不交回空的（空的会被当成外部内容）。"""
    job = Label(A.compartment, "owner")
    got = model_input_labels(inputs, job)
    assert job in got and got
    assert all(label in got for label in inputs)
    assert len(got) == len(set(got))


async def test_artifact_label_never_above_inferred() -> None:
    """只用主人的输入：成果标签是 inferred；外来输入的成果仍是 external。"""
    ws = make_workshop(executor=ScriptedExecutor(deliver(("周报.md", "md", md("摘要")))))
    own = await ws.vault.store(A, "材料.md", md("甲"), "text/markdown", label=OWNER_LABEL)
    job = await ws.service.dispatch(A, JobSpec("document", "x", inputs=(own.id,)))
    await idle(ws.runner)
    [aid] = (await ws.service.status(A, job)).artifact_ids
    label = (await ws.vault.info(A, (await ws.vault.artifact(A, aid)).file_id)).label
    assert label == Label(A.compartment, "inferred")
    plain = await ws.service.dispatch(A, JobSpec("document", "没有输入"))
    await idle(ws.runner)
    [aid] = (await ws.service.status(A, plain)).artifact_ids
    label = (await ws.vault.info(A, (await ws.vault.artifact(A, aid)).file_id)).label
    assert label.trust == "inferred"


async def test_external_input_artifact_stays_external() -> None:
    """外来、私密的输入：成果标签仍是 external / private。"""
    ws = make_workshop(executor=ScriptedExecutor(deliver(("周报.md", "md", md("摘要")))))
    ext = Label(A.compartment, "external", "private")
    ref = await ws.vault.store(A, "邮件.md", md("甲"), "text/markdown", label=ext)
    job = await ws.service.dispatch(A, JobSpec("document", "x", inputs=(ref.id,)))
    await idle(ws.runner)
    [aid] = (await ws.service.status(A, job)).artifact_ids
    assert (await ws.vault.info(A, (await ws.vault.artifact(A, aid)).file_id)).label == ext


# ---- 8：上游文件夹不与主人的文件撞名 ----


@pytest.mark.parametrize("name", ["relay", "RELAY", "Relay"])
def test_owner_file_named_relay_does_not_collide(tmp_path: Path, name: str) -> None:
    """主人有个叫 relay 的文件，同时有上游成果：两者都放得下，清单里路径各不相同。"""
    root = tmp_path / "inputs"
    listing = _stage_inputs(root, (JobInput(name, "text/markdown", b"own", None),
                                   JobInput("chart.png", "image/png", b"png", "job_up")))
    paths = [p for p, _ in listing]
    assert paths[1] == "inputs/relay/job_up/chart.png"
    assert paths[0].startswith("inputs/") and paths[0].count("/") == 1
    assert paths[0].casefold() != "inputs/relay"
    assert (tmp_path / paths[0]).read_bytes() == b"own"
    _remove_tree(root)


def test_owner_files_differing_in_case_both_staged(tmp_path: Path) -> None:
    """只差大小写的两个主人文件（大小写不敏感的文件系统上同名）：都放得下。"""
    root = tmp_path / "inputs"
    listing = _stage_inputs(root, (JobInput("A.md", "text/markdown", b"1", None),
                                   JobInput("a.md", "text/markdown", b"2", None)))
    assert [(tmp_path / p).read_bytes() for p, _ in listing] == [b"1", b"2"]
    _remove_tree(root)


# ---- 7：下载接口 ----


@pytest.mark.parametrize(("stored", "served"), [
    ("text/html", "text/plain; charset=utf-8"),
    ("image/svg+xml", "text/plain; charset=utf-8"),
    ("application/xhtml+xml", "text/plain; charset=utf-8"),
    ("text/markdown", "text/markdown")])
async def test_files_never_rendered_active(world: Any, stored: str, served: str) -> None:
    """全部文件带 nosniff 与 attachment；html / svg 这类能执行脚本的改成纯文本。"""
    composer = compose_all(config(), modules=MODULES, overrides={JobExecutor: ScriptedExecutor()})
    ref = await composer.port(VaultApi).store(A, "页.html", b"<script>1</script>", stored,
                                              label=OWNER_LABEL)
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=composer))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        got = await http.get(f"/v2/files/{ref.id}", headers={"X-Test-Owner": "own_a"})
    assert got.status_code == 200 and got.content == b"<script>1</script>"
    assert got.headers["x-content-type-options"] == "nosniff"
    assert got.headers["content-disposition"].startswith("attachment;")
    assert got.headers["content-type"].startswith(served)
