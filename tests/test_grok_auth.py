"""Grok credential store fencing under concurrent refresh and logout."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from machina.security import grok_auth, store_fence


def _seed(path: Path, *, refresh_token: str = "refresh-1") -> dict:
    grok_auth._save(
        {
            "access_token": "access-1",
            "refresh_token": refresh_token,
            "expires_at": 0,
            "account_id": "acct-1",
        },
        path,
    )
    loaded = grok_auth.load_tokens(path)
    assert loaded is not None
    return loaded


def test_concurrent_refresh_replays_rotating_token_once(tmp_path, monkeypatch) -> None:
    path = tmp_path / "grok.json"
    tokens = _seed(path)
    calls: list[str] = []
    lock = threading.Lock()

    def fake_token_request(data: dict) -> dict:
        with lock:
            calls.append(str(data["refresh_token"]))
        time.sleep(0.05)
        return {"access_token": "access-2", "refresh_token": "refresh-2", "expires_in": 3600}

    monkeypatch.setattr(grok_auth, "_token_request", fake_token_request)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: grok_auth.refresh(tokens, path=path), range(2)))
    assert calls == ["refresh-1"]
    assert first["access_token"] == second["access_token"] == "access-2"
    assert grok_auth.load_tokens(path)["refresh_token"] == "refresh-2"


def test_refresh_does_not_resurrect_after_logout(tmp_path, monkeypatch) -> None:
    path = tmp_path / "grok.json"
    tokens = _seed(path)
    assert grok_auth.logout(path) is True
    assert not path.exists()
    calls: list[dict] = []
    monkeypatch.setattr(grok_auth, "_token_request", lambda data: calls.append(data) or {})
    with pytest.raises(grok_auth.GrokAuthError) as error:
        grok_auth.refresh(tokens, path=path)
    assert error.value.code == "grok_reauthorization_required"
    assert calls == []
    assert not path.exists()


def test_refresh_fenced_when_generation_bumps_during_exchange(tmp_path, monkeypatch) -> None:
    path = tmp_path / "grok.json"
    tokens = _seed(path)

    def fake_token_request(_data: dict) -> dict:
        store_fence.invalidate_credentials(path)
        return {"access_token": "access-2", "refresh_token": "refresh-2", "expires_in": 3600}

    monkeypatch.setattr(grok_auth, "_token_request", fake_token_request)
    with pytest.raises(grok_auth.GrokAuthError) as error:
        grok_auth.refresh(tokens, path=path)
    assert error.value.code == "grok_reauthorization_required"
    # The rejected response was not published; the pre-existing store is intact.
    assert grok_auth.load_tokens(path)["refresh_token"] == "refresh-1"


def test_device_login_publication_fenced_after_logout(tmp_path, monkeypatch) -> None:
    path = tmp_path / "grok.json"
    device = {"device_code": "d", "expires_in": 10, "interval": 1}

    def fake_token_request(_data: dict) -> dict:
        store_fence.invalidate_credentials(path)
        return {"access_token": "access-new", "refresh_token": "refresh-new", "expires_in": 3600}

    monkeypatch.setattr(grok_auth, "_token_request", fake_token_request)
    with pytest.raises(grok_auth.GrokAuthError) as error:
        grok_auth.poll_device_login(device, timeout=5, path=path)
    assert error.value.code == "grok_login_cancelled"
    assert not path.exists()
