from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from machina.api import auth
from machina.api.routes import rpc
from machina.api.routes.models import RpcRequest
from machina.gateway.errors import RpcError
from machina.gateway.features._common import _require_local_transport
from machina.gateway.local_transport import allow_notch_local
from machina.resident import token


def test_notch_token_is_created_private_and_stable(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "notch.token"
    monkeypatch.setenv("MACHINA_NOTCH_TOKEN_FILE", str(target))
    monkeypatch.delenv("MACHINA_NOTCH_TOKEN", raising=False)

    first = token.ensure_notch_token()
    second = token.ensure_notch_token()

    assert first == second
    assert target.read_text(encoding="utf-8").strip() == first
    if os.name != "nt":
        assert oct(os.stat(target).st_mode & 0o777) == "0o600"
    assert token.is_notch_token(first)
    assert token.is_notch_token(" " + first + "\n")
    assert not token.is_notch_token("wrong")


def test_concurrent_setup_publishes_one_private_token(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "notch.token"
    monkeypatch.setenv("MACHINA_NOTCH_TOKEN_FILE", str(target))
    monkeypatch.delenv("MACHINA_NOTCH_TOKEN", raising=False)
    starting = threading.Barrier(2)
    second_generator = threading.Event()
    generated = []
    published_modes = []
    replace = os.replace

    def create(_length):
        generated.append(len(generated) + 1)
        identifier = generated[-1]
        if identifier > 1:
            second_generator.set()
        second_generator.wait(timeout=0.2)
        return f"fixture-generated-{identifier}"

    def publish(source, destination):
        if Path(destination) == target:
            published_modes.append(os.stat(source).st_mode & 0o777)
        return replace(source, destination)

    def start():
        starting.wait(timeout=2)
        return token.ensure_notch_token()

    monkeypatch.setattr(token.secrets, "token_urlsafe", create)
    monkeypatch.setattr(token.os, "replace", publish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(start) for _ in range(2)]
        first, second = [operation.result(timeout=5) for operation in results]
    assert first == second == "fixture-generated-1"
    assert generated == [1]
    if os.name != "nt":
        assert published_modes == [0o600]
    else:
        assert len(published_modes) == 1
    assert token.is_notch_token(first)


def test_setup_repairs_an_empty_token_file_from_an_old_install(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "notch.token"
    target.write_text("", encoding="utf-8")
    monkeypatch.setenv("MACHINA_NOTCH_TOKEN_FILE", str(target))
    monkeypatch.delenv("MACHINA_NOTCH_TOKEN", raising=False)
    created = token.ensure_notch_token()
    assert token.is_notch_token(created)
    if os.name != "nt":
        assert target.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(os.name == "nt", reason="requires writable POSIX permissions")
def test_setup_repairs_permissions_without_changing_the_existing_token(tmp_path: Path, monkeypatch):
    target = tmp_path / "notch.token"
    target.write_text("existing-local-token\n", encoding="utf-8")
    target.chmod(0o644)
    monkeypatch.setenv("MACHINA_NOTCH_TOKEN_FILE", str(target))
    monkeypatch.delenv("MACHINA_NOTCH_TOKEN", raising=False)
    assert token.read_notch_token() is None
    assert token.ensure_notch_token() == "existing-local-token"
    assert target.stat().st_mode & 0o777 == 0o600
    assert token.is_notch_token("existing-local-token")


@pytest.mark.skipif(os.name == "nt", reason="requires writable POSIX permissions and symlinks")
def test_setup_replaces_a_link_without_reading_or_changing_the_other_file(
    tmp_path: Path, monkeypatch
):
    unrelated = tmp_path / "other.txt"
    unrelated.write_text("not a token", encoding="utf-8")
    unrelated.chmod(0o600)
    target = tmp_path / "notch.token"
    target.symlink_to(unrelated)
    monkeypatch.setenv("MACHINA_NOTCH_TOKEN_FILE", str(target))
    monkeypatch.delenv("MACHINA_NOTCH_TOKEN", raising=False)
    assert token.read_notch_token() is None
    new = token.ensure_notch_token()
    assert token.is_notch_token(new)
    assert not target.is_symlink()
    assert unrelated.read_text(encoding="utf-8") == "not a token"


def test_notch_transport_allows_local_only_methods() -> None:
    class RemoteGateway:
        _local_only = False

    with pytest.raises(RpcError):
        _require_local_transport(RemoteGateway(), "resident.status")

    with allow_notch_local():
        _require_local_transport(RemoteGateway(), "resident.status")


@pytest.mark.asyncio
async def test_rpc_auth_accepts_the_notch_token(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "notch.token"
    monkeypatch.setenv("MACHINA_NOTCH_TOKEN_FILE", str(target))
    monkeypatch.delenv("MACHINA_NOTCH_TOKEN", raising=False)
    value = token.ensure_notch_token()

    await auth.require_rpc_auth(None, None, value)


@pytest.mark.asyncio
async def test_notch_rpc_reads_are_scoped_to_the_resident(monkeypatch) -> None:
    from machina.resident import store

    session_id = "846a633f-60d9-42f5-80fe-b381835fafb4"

    async def get_profile():
        return {"session_id": session_id}

    async def call(method, params):
        return {"method": method}

    monkeypatch.setattr(store, "get_profile", get_profile)
    monkeypatch.setattr(rpc, "is_notch_token", lambda value: value == "test-notch")
    request = SimpleNamespace(
        headers={"x-machina-notch": "test-notch"},
        app=SimpleNamespace(state=SimpleNamespace(gateway=SimpleNamespace(call=call))),
    )
    for method in ("session.history", "approvals.list"):
        result = await rpc.rpc_dispatch(
            RpcRequest(method=method, params={"sessionId": session_id}), request
        )
        assert result == {"result": {"method": method}}
        with pytest.raises(HTTPException) as error:
            await rpc.rpc_dispatch(RpcRequest(method=method), request)
        assert error.value.status_code == 403
    with pytest.raises(HTTPException) as error:
        await rpc.rpc_dispatch(RpcRequest(method="session.create"), request)
    assert error.value.status_code == 403
