"""Freshness and coverage gates for the generated HTTP/JSON-RPC client."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from machina.platform.contract import CORE_OPERATION_METHODS
from tools.generate_platform_client import (
    CANCEL_OPERATION,
    DEFAULT_OUTPUT,
    ROOT,
    SSE_OPERATION,
    TRANSPORT_SPECIFIC_OPERATIONS,
    client_methods,
    method_name,
    render,
)


def test_generated_platform_client_is_current() -> None:
    generated = DEFAULT_OUTPUT.read_text(encoding="utf-8")
    assert generated == render()


def test_generator_check_command_passes() -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        item for item in (str(ROOT), env.get("PYTHONPATH", "")) if item
    )
    result = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "generate_platform_client.py"), "--check"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "is current" in result.stdout


def test_every_core_operation_has_exactly_one_client_method() -> None:
    methods = client_methods()
    assert set(methods) == set(CORE_OPERATION_METHODS)
    assert len(set(methods.values())) == len(methods)
    for operation, method in methods.items():
        assert method == method_name(operation)
        assert f'"{operation}": "{method}"' in render()


def test_client_methods_send_canonical_names_not_implementation_names() -> None:
    rendered = render()
    for operation, implementation in CORE_OPERATION_METHODS.items():
        if operation in TRANSPORT_SPECIFIC_OPERATIONS:
            assert f'request<T>("{operation}",' not in rendered
            continue
        assert f'request<T>("{operation}",' in rendered
        if implementation != operation:
            assert implementation not in rendered, (
                f"{operation} must send its canonical name, not {implementation}"
            )


def test_transport_specific_operations_use_dedicated_routes() -> None:
    rendered = render()
    assert f'request<T>("{SSE_OPERATION}",' not in rendered
    assert f'request<T>("{CANCEL_OPERATION}",' not in rendered
    assert "api/v1/sessions/${encodeURIComponent(sessionId)}/prompt`" in rendered
    assert "api/v1/sessions/${encodeURIComponent(sessionId)}/cancel`" in rendered
    assert "AsyncIterable<PlatformEvent>" in rendered
    assert "Promise<PlatformCancelResult>" in rendered
    assert "yield* readSseEvents(response);" in rendered
    assert "readonly body?: PlatformReadableStream | null;" in rendered
    assert (
        f'Exclude<\n  PlatformClientOperation,\n  "{CANCEL_OPERATION}" | "{SSE_OPERATION}"\n>'
        in rendered
    )


def test_generated_client_stays_dependency_free() -> None:
    rendered = render()
    assert 'from "' not in rendered
    assert "require(" not in rendered


def test_repository_root_contains_the_generated_client() -> None:
    assert DEFAULT_OUTPUT == (
        Path(__file__).resolve().parents[1] / "packages" / "contracts" / "src" / "client.ts"
    )
