"""Keep validation runs from leaving bytecode caches in the source tree."""

from __future__ import annotations

import os
import sys
from pathlib import Path
import shutil
import tempfile
import platform

import pytest

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
sys.dont_write_bytecode = True

PROJECT_ROOT = Path(__file__).resolve().parents[1]
collect_ignore = ["external"]
CACHE_NAMES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
SCANNED_ROOTS = tuple(
    PROJECT_ROOT / name for name in (".github", "docs", "resources", "src", "tests")
)


def _protect_user_runtime(event, args):
    """非外部测试不得读取真实密钥、资产或修改用户运行数据。"""
    if event in {"open", "sqlite3.connect", "os.mkdir", "os.remove", "os.rmdir"}:
        paths = args[:1]
    elif event in {"os.rename", "os.replace"}:
        paths = args[:2]
    elif event == "socket.connect":
        address = args[1]
        if isinstance(address, tuple) and address[0] in {"127.0.0.1", "::1"}:
            return
        raise RuntimeError("非外部测试仅允许进程间回环连接")
    elif event == "subprocess.Popen":
        command = args[1]
        # Windows argv 使用 list2cmdline；只读可执行文件首项，不用 POSIX
        # 分词器解析含 JavaScript/正则的整个 -e 参数。
        if args[0]:
            executable_path = args[0]
        elif isinstance(command, str):
            first = command.lstrip()
            executable_path = (
                first[1:].split('"', 1)[0] if first.startswith('"') else first.split(None, 1)[0]
            )
        else:
            executable_path = command[0]
        executable = Path(executable_path).name.lower()
        if not Path(executable_path).is_file() and shutil.which(executable_path) is None:
            return  # 让既有 launch-error 合同验证不存在的程序。
        if executable not in {
            "python",
            "python.exe",
            "pythonw.exe",
            "node",
            "node.exe",
            "git",
            "git.exe",
            "taskkill",
            "taskkill.exe",
        }:
            raise RuntimeError("非外部测试必须注入工程进程替身")
        return
    else:
        return
    for raw in paths:
        if not isinstance(raw, (str, bytes, os.PathLike)):
            continue
        path = Path(os.fsdecode(raw)).absolute()
        if path == PROJECT_ROOT / ".env" or (
            path.is_relative_to(PROJECT_ROOT / "var") and path.name != ".gitkeep"
        ):
            raise RuntimeError("测试禁止访问真实 .env 或 var 数据，请使用临时 Settings")


def pytest_configure(config):
    # 在测试模块收集前装配隔离，覆盖旧 WSGI 的导入期容器创建。
    if any("tests/external" in arg.replace("\\", "/") for arg in config.args):
        raise pytest.UsageError("外部验收需单独授权；当前测试入口仅允许非外部测试")
    # Python 在 Windows 首次查询系统版本会执行 cmd /c ver（非工程程序）。
    platform.uname()
    sys.addaudithook(_protect_user_runtime)
    from engine_agent.composition import container

    original = container._load_settings
    temporary = tempfile.TemporaryDirectory(prefix="engine-agent-pytest-")
    config._engine_agent_temporary = temporary
    patch = pytest.MonkeyPatch()
    config._engine_agent_patch = patch
    from_env = container.Settings.from_env.__func__

    def isolated_from_env(cls, environ=None, *, project_root=None, warn_legacy=True):
        if environ is None and project_root is None:
            environ, project_root = {}, Path(temporary.name)
        return from_env(cls, environ, project_root=project_root, warn_legacy=warn_legacy)

    patch.setattr(container.Settings, "from_env", classmethod(isolated_from_env))

    def isolated_settings(settings, *, environ, project_root):
        if settings is None and environ is None and project_root is None:
            return container.Settings.from_env(
                {}, project_root=Path(temporary.name), warn_legacy=False
            )
        return original(settings, environ=environ, project_root=project_root)

    patch.setattr(container, "_load_settings", isolated_settings)


def pytest_unconfigure(config):
    patch = getattr(config, "_engine_agent_patch", None)
    if patch is not None:
        patch.undo()
    temporary = getattr(config, "_engine_agent_temporary", None)
    if temporary is not None:
        temporary.cleanup()


def pytest_collection_modifyitems(config, items):
    excluded = [item for item in items if item.get_closest_marker("external_assets")]
    if excluded:
        items[:] = [item for item in items if item not in excluded]
        config.hook.pytest_deselected(items=excluded)


@pytest.fixture
def node_executable():
    """与既有前端行为测试一致：缺少 Node.js 时明确跳过。"""
    executable = shutil.which("node")
    if executable is None:
        pytest.skip("Node.js is required for frontend behavior tests")
    return executable


@pytest.fixture
def isolated_container(tmp_path):
    """真实 SQLite/registry 与临时目录；外部工作由用例单独注入。"""
    from engine_agent.composition.container import create_application_container
    from engine_agent.platform.settings import Settings

    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False),
        viewer_launcher=lambda **kwargs: True,
        monitor_launcher=lambda *args, **kwargs: None,
        recover_runtime=False,
    )
    yield container
    container.close()


def _remove_validation_caches() -> None:
    targets = []
    root_cache = PROJECT_ROOT / ".pytest_cache"
    if root_cache.is_dir():
        targets.append(root_cache)
    for root in SCANNED_ROOTS:
        if root.is_dir():
            targets.extend(
                path for path in root.rglob("*") if path.is_dir() and path.name in CACHE_NAMES
            )
    for target in sorted(set(targets), key=lambda path: len(path.parts), reverse=True):
        shutil.rmtree(target, ignore_errors=True)


def pytest_sessionstart(session) -> None:  # noqa: ARG001
    _remove_validation_caches()


def pytest_sessionfinish(session, exitstatus) -> None:  # noqa: ARG001
    _remove_validation_caches()
