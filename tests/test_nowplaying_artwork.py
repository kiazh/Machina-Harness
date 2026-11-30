from __future__ import annotations

import pytest

from machina.core import nowplaying


@pytest.fixture(autouse=True)
def _clear_artwork_cache():
    nowplaying._artwork_cache.clear()
    yield
    nowplaying._artwork_cache.clear()


def test_spotify_probe_returns_real_artwork_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nowplaying, "_app_running", lambda app: True)

    def fake_osascript(script: str, timeout: float = 3.0):
        assert "artwork url of current track" in script
        return (
            0,
            "\x1f".join(
                [
                    "playing",
                    "Drive",
                    "The Cars",
                    "Heartbeat City",
                    "213000",
                    "42.5",
                    "https://i.scdn.co/image/cover.jpg",
                ]
            ),
            "",
        )

    monkeypatch.setattr(nowplaying, "_osascript", fake_osascript)
    probe = nowplaying._media_app_probe("Spotify")
    assert probe is not None
    assert probe["title"] == "Drive"
    assert probe["artist"] == "The Cars"
    assert probe["artworkUrl"] == "https://i.scdn.co/image/cover.jpg"


def test_music_probe_without_artwork_keeps_track(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nowplaying, "_app_running", lambda app: True)

    def fake_osascript(script: str, timeout: float = 3.0):
        assert 'set artUrl to "" as text' in script
        return (
            0,
            "\x1f".join(["playing", "Drive", "The Cars", "", "213", "42.5", ""]),
            "",
        )

    monkeypatch.setattr(nowplaying, "_osascript", fake_osascript)
    probe = nowplaying._media_app_probe("Music")
    assert probe is not None
    assert probe["title"] == "Drive"
    assert probe["artworkUrl"] is None


def test_artwork_cache_reuses_the_first_cover_for_the_same_track() -> None:
    first = nowplaying._finish(
        {"source": "Spotify", "title": "Drive", "artist": "The Cars", "album": "Heartbeat City"},
        artwork_url="https://i.scdn.co/image/first.jpg",
    )
    second = nowplaying._finish(
        {"source": "Spotify", "title": "Drive", "artist": "The Cars", "album": "Heartbeat City"},
        artwork_url="https://i.scdn.co/image/second.jpg",
    )
    assert first["artworkUrl"] == "https://i.scdn.co/image/first.jpg"
    assert second["artworkUrl"] == "https://i.scdn.co/image/first.jpg"
    assert len(nowplaying._artwork_cache) == 1


def test_artwork_data_url_is_accepted_for_sources_without_https() -> None:
    entry = nowplaying._finish(
        {"source": "Music", "title": "Drive", "artist": "The Cars", "album": ""},
        artwork_data="data:image/jpeg;base64,QUJD",
    )
    assert entry["artwork"] == "data:image/jpeg;base64,QUJD"
    assert entry["artworkUrl"] is None


def test_artwork_absence_does_not_remove_track_fields() -> None:
    entry = nowplaying._finish(
        {"source": "Spotify", "title": "Drive", "artist": "The Cars", "album": "Heartbeat City"}
    )
    assert entry["title"] == "Drive"
    assert entry["artist"] == "The Cars"
    assert entry["artworkUrl"] is None
    assert entry["artwork"] is None


def test_music_artwork_data_is_bounded_and_cleaned(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    art = tmp_path / "cover.img"
    art.write_bytes(b"\xff\xd8fakejpeg")
    monkeypatch.setattr(nowplaying, "_osascript", lambda script, timeout=3.0: (0, str(art), ""))
    data = nowplaying._music_artwork_data()
    assert data is not None and data.startswith("data:image/jpeg;base64,")
    assert not art.exists()
    assert len(data) <= 400_000
