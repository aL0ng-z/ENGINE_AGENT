"""从实际wheel安装目录读取涡轮契约和模板，不依赖源码资源目录。"""

import os
import json
import socket
import time

import httpx
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest


@pytest.mark.integration
def test_installed_wheel_contains_usable_turbine_resources(tmp_path):
    source_root = Path(__file__).resolve().parents[2]
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    for name in ("pyproject.toml", "README.md"):
        shutil.copy2(source_root / name, checkout / name)
    shutil.copytree(
        source_root / "src", checkout / "src",
        ignore=shutil.ignore_patterns("*.egg-info", "__pycache__"),
    )
    environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1"}

    def python(*arguments, cwd):
        completed = subprocess.run(
            [sys.executable, "-B", *arguments], cwd=cwd, env=environment,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        assert completed.returncode == 0, (completed.stdout + completed.stderr)[-12000:]
        return completed.stdout

    python("-c", "from setuptools.build_meta import build_wheel; build_wheel('dist')", cwd=checkout)
    wheel, = (checkout / "dist").glob("*.whl")
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        assert not any("var/assets" in name or Path(name).suffix.lower() in {
            ".exe", ".dll", ".pt", ".pth", ".npy", ".res", ".def", ".cgns",
        } for name in names)
    installed = tmp_path / "installed"
    python("-m", "pip", "install", "--no-deps", "--no-index", "--target", str(installed), str(wheel), cwd=tmp_path)
    python("-I", "-c", """
import sys
from pathlib import Path
target = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(target))
import engine_agent
assert Path(engine_agent.__file__).resolve().is_relative_to(target)
from engine_agent.engineering.turbine.pipeline.resources import load_resource_bundle
from engine_agent.engineering.turbine.design.parameter_space import load_parameter_space
bundle = load_resource_bundle()
assert bundle.repository_root.is_relative_to(target)
assert load_parameter_space().dimension == 66
assert (bundle.baseline_package / 'baseline.json').is_file()
assert next(bundle.baseline_package.rglob('*.geomTurbo')).is_file()
assert (bundle.mesh_template / 'README.md').is_file()
assert (bundle.cfx_template / 'cfx_build.pre').is_file()
assert bundle.cfdpost_template.is_file()
assert next(bundle.repository_root.glob('examples/*.csv')).is_file()
""", str(installed), cwd=tmp_path)


    # 从 wheel 安装目录的 console_scripts 启动，子进程均在仓库外工作。
    program = "import sys;from importlib.metadata import distribution;name=sys.argv.pop(1);sys.exit(distribution('engine-agent').entry_points.select(name=name)[0].load()())"
    def port():
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            return listener.getsockname()[1]

    web_port, viewer_port, mcp_port = port(), port(), port()
    environment.update(PYTHONPATH=str(installed), PYTHONUTF8="1",
                       ENGINE_AGENT_DATA_DIR=str(tmp_path / "runtime"),
                       ENGINE_AGENT_MCP_URL=f"http://127.0.0.1:{mcp_port}/mcp",
                       OPENAI_API_KEY="", OPENAI_MODEL_NAME="")
    def command(name, *args):
        return [sys.executable, "-c", program, "engine-agent-" + name, *args]

    def cli(name, *args):
        result = subprocess.run(command(name, *args), cwd=tmp_path, env=environment,
                                capture_output=True, timeout=90)
        assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
        return json.loads(result.stdout.decode("utf-8"))

    children = []
    def start(name, probe_port, path):
        log_path = tmp_path / (name + ".log")
        with log_path.open("wb") as log:
            child = subprocess.Popen(command(name, "--port", str(probe_port)),
                cwd=tmp_path, env=environment, stdout=log, stderr=log,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        children.append(child)
        with httpx.Client(trust_env=False) as http:
            until = time.monotonic() + 90
            while time.monotonic() < until and child.poll() is None:
                try:
                    response = http.get(f"http://127.0.0.1:{probe_port}{path}", timeout=3)
                    if response.is_success:
                        return
                except httpx.TransportError:
                    pass
                time.sleep(0.2)
        pytest.fail(log_path.read_text(encoding="utf-8", errors="replace")[-4000:])

    try:
        start("web", web_port, "/api/status")
        assert cli("mcp", "status")["service"] == "EngineAgent Engineering"
        start("viewer", viewer_port, "/healthz")
        inventory = cli("storage", "inspect")
        assert "calls" in inventory["database"]["table_counts"]
        assert "agent_tasks" in inventory["agent_database"]["table_counts"]
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=10)
        cli("mcp", "stop")
        until = time.monotonic() + 15
        while time.monotonic() < until:
            try:
                with socket.create_connection(("127.0.0.1", mcp_port), timeout=1):
                    time.sleep(0.1)
            except OSError:
                break
