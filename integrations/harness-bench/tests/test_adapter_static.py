from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

ADAPTER_DIR = Path(__file__).resolve().parents[1]
CONTRACT_ROUND = """
def run_contract_round():
    return ["--add-host", "host.docker.internal:host-gateway",]
"""


def load_module(filename: str, name: str):
    spec = importlib.util.spec_from_file_location(name, ADAPTER_DIR / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_config_renderer_produces_expected_json() -> None:
    installer = load_module("install.py", "machina_harness_bench_install")
    rendered = installer.render_config(
        base_url="http://proxy.local/v1/",
        model="deepseek-flash",
        max_tokens=32768,
        temperature=0.5,
        context_window=200000,
        max_agent_turns=150,
    )
    assert json.loads(rendered) == {
        "base_url": "http://proxy.local/v1",
        "model": "deepseek-flash",
        "max_tokens": 32768,
        "temperature": 0.5,
        "context_window": 200000,
        "max_agent_turns": 150,
    }


def test_runtime_patch_is_idempotent() -> None:
    installer = load_module("install.py", "machina_harness_bench_install_patch")
    source = """SPECS = {
    "claude-code": HarnessSpec(
        harness_id="claude-code",
    ),
}

def render_harness_config(spec):
    return json.dumps(config)
    raise ValueError(f"no config renderer for {spec.harness_id}")
"""
    patched = installer.patch_runtime(source + CONTRACT_ROUND)
    assert installer.patch_runtime(patched) == patched
    compile(patched, "harness_runtime.py", "exec")
    assert patched.count('"machina": HarnessSpec(') == 1
    assert patched.count('if spec.harness_id == "machina":') == 1
    assert 'config_name="config.json"' in patched
    assert 'protocol="chat_completions"' in patched
    assert "trace_complete=False" in patched
    assert patched.count("def _container_host_gateway(") == 1


def test_patched_runtime_renderer_produces_expected_json() -> None:
    installer = load_module("install.py", "machina_harness_bench_renderer")
    source = """import json
import os

class HarnessSpec:
    def __init__(self, harness_id, **kwargs):
        self.harness_id = harness_id

SPECS = {
    "claude-code": HarnessSpec(harness_id="claude-code"),
}

def render_harness_config(
    spec, *, base_url, model, max_tokens, temperature,
    thinking="high", context_window=200000, max_agent_turns=150
):
    base_url = base_url.rstrip("/")
    raise ValueError(f"no config renderer for {spec.harness_id}")
    """
    patched = installer.patch_runtime(source + CONTRACT_ROUND)
    namespace: dict[str, object] = {"HARNESS_DOCKER_DIR": Path("docker/harnesses")}
    exec(compile(patched, "harness_runtime.py", "exec"), namespace)
    renderer = namespace["render_harness_config"]
    rendered = renderer(
        namespace["SPECS"]["machina"],
        base_url="http://proxy.local/v1/",
        model="deepseek-flash",
        max_tokens=32768,
        temperature=0.5,
        context_window=200000,
        max_agent_turns=150,
    )
    assert json.loads(rendered) == {
        "base_url": "http://proxy.local/v1",
        "model": "deepseek-flash",
        "max_tokens": 32768,
        "temperature": 0.5,
        "context_window": 200000,
        "max_agent_turns": 150,
    }


def test_incompatible_checkout_is_left_untouched(tmp_path: Path) -> None:
    installer = load_module("install.py", "machina_harness_bench_install_incompatible")
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "harness_runtime.py").write_text("incompatible runtime\n", encoding="utf-8")
    (tools / "model_budget_proxy.py").write_text("incompatible proxy\n", encoding="utf-8")
    docker_dir = tmp_path / "docker" / "harnesses" / "machina"
    docker_dir.mkdir(parents=True)
    existing_wheel = docker_dir / "machina-old.whl"
    existing_wheel.write_bytes(b"old wheel")
    wheel = tmp_path / "machina-new.whl"
    wheel.write_bytes(b"new wheel")

    with pytest.raises(ValueError, match="SPECS insertion point"):
        installer.install(tmp_path, wheel)

    assert list(docker_dir.iterdir()) == [existing_wheel]
    assert existing_wheel.read_bytes() == b"old wheel"


def test_entrypoint_uses_no_embedded_upstream_secret() -> None:
    source = (ADAPTER_DIR / "entrypoint.sh").read_text(encoding="utf-8")
    assert 'CUSTOM_API_KEY="local-vllm-no-auth"' in source
    assert "DEEPSEEK_API_KEY" not in source
    assert re.search(r"sk-[A-Za-z0-9]{16,}", source) is None
    assert re.search(r"Bearer\s+[A-Za-z0-9._-]{16,}", source) is None


def test_run_script_defaults() -> None:
    runner = load_module("run.py", "machina_harness_bench_run")
    args = runner.build_parser().parse_args(["--harness-bench", "/tmp/harness-bench"])
    assert args.model == "deepseek-flash"
    assert args.base_url == "https://api.deepseek.com/v1"
    assert args.workers == 4
    assert args.tasks is None


def test_runner_preserves_existing_wheel_on_install_failure(tmp_path: Path, monkeypatch) -> None:
    runner = load_module("run.py", "machina_harness_bench_run_failure")
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "run_benchmark.py").touch()
    docker_dir = tmp_path / "docker" / "harnesses" / "machina"
    docker_dir.mkdir(parents=True)
    existing_wheel = docker_dir / "machina-test.whl"
    existing_wheel.write_bytes(b"old wheel")

    def run(command, **kwargs):
        if command[:2] == ["uv", "build"]:
            (Path(command[-1]) / existing_wheel.name).write_bytes(b"new wheel")
        else:
            raise RuntimeError("install failed")

    monkeypatch.setattr(runner, "run", run)
    with pytest.raises(RuntimeError, match="install failed"):
        runner.main(["--harness-bench", str(tmp_path)])

    assert existing_wheel.read_bytes() == b"old wheel"
