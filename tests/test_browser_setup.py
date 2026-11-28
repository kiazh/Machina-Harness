from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from machina import browser_setup


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reports", "channel", "expected_installs", "ready"),
    [
        ([{"ok": True}], "", 0, True),
        ([{"ok": False, "status": "unavailable"}, {"ok": True}], "", 1, True),
        (
            [{"ok": False, "status": "unavailable"}, {"ok": False, "status": "error"}],
            "",
            1,
            False,
        ),
        ([{"ok": False, "status": "unavailable"}], "chrome", 0, False),
        ([{"ok": False, "status": "failed"}], "", 0, False),
    ],
)
async def test_setup_checks_real_availability_before_installing(
    monkeypatch, reports, channel, expected_installs, ready
):
    monkeypatch.setenv("MACHINA_BROWSER_CHANNEL", channel)
    check = AsyncMock(side_effect=reports)
    install = AsyncMock(return_value=True)
    monkeypatch.setattr(browser_setup, "_smoke_check", check)
    monkeypatch.setattr(browser_setup, "_install_chromium", install)

    assert await browser_setup.prepare_browser() is ready
    assert check.await_count == len(reports)
    assert install.await_count == expected_installs


@pytest.mark.parametrize(
    ("installer", "ui_step"),
    [
        ("install.sh", 'run_animated "Installing UI dependencies"'),
        ("install.ps1", 'Write-Step "Installing UI dependencies"'),
    ],
)
def test_full_installers_check_browser_before_installing_ui_dependencies(installer, ui_step):
    source = (Path(__file__).resolve().parents[1] / installer).read_text(encoding="utf-8")
    browser = source.index("-m machina.browser_setup")
    assert source.index("pip install -e") < browser < source.index(ui_step)
