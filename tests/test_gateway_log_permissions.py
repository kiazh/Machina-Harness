"""Gateway logs are not world-readable; rotation/reopen preserves 0600."""

from __future__ import annotations

import logging
import os
import stat

import machina.gateway.server as gw


def test_gateway_log_dir_and_file_permissions(tmp_path, monkeypatch):
    home = tmp_path / "machina_home"
    monkeypatch.setenv("MACHINA_HOME", str(home))
    log_dir = home / "logs"
    log_file = log_dir / "gateway.log"

    # re-run setup in isolation
    gw._setup_gateway_logging()

    dmode = stat.S_IMODE(os.stat(log_dir).st_mode)
    assert dmode == 0o700, oct(dmode)
    assert log_file.exists()
    fmode = stat.S_IMODE(os.stat(log_file).st_mode)
    assert fmode == 0o600, oct(fmode)


def test_secure_handler_reopen_and_rollover_preserve_0600(tmp_path):
    log_file = tmp_path / "gateway.log"
    handler = gw._SecureRotatingFileHandler(
        str(log_file), maxBytes=50, backupCount=2, encoding="utf-8"
    )
    logger = logging.getLogger("test-secure")
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    for _ in range(200):
        logger.debug("filling the log to force rotation " * 4)
    handler.flush()
    handler.close()

    def mode(p):
        return stat.S_IMODE(os.stat(p).st_mode)

    assert mode(log_file) == 0o600, oct(mode(log_file))
    for i in (1, 2):
        bak = tmp_path / f"gateway.log.{i}"
        if bak.exists():
            assert mode(bak) == 0o600, (bak, oct(mode(bak)))

    # reopen preserves
    handler2 = gw._SecureRotatingFileHandler(
        str(log_file), maxBytes=50, backupCount=2, encoding="utf-8"
    )
    assert mode(log_file) == 0o600
    handler2.close()
