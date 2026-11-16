"""从实际wheel安装目录读取涡轮契约和模板，不依赖源码资源目录。"""

import os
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
