"""Tests for session seeding, 0600 permissions, binary discovery, and attach/detach lifecycle."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from orca_cli.session import (
    attach_session,
    find_orca_binary,
    load_session,
    resolve_printer_seed,
    save_session,
    seed_datadir,
    session_status,
    stop_session,
)
from tests.test_mcp_client import MockMcpServer


def test_seed_datadir_prevents_keychain_prompt_and_is_idempotent(tmp_path: Path):
    dd = tmp_path / "isolated_datadir"
    seed = resolve_printer_seed("Bambu Lab H2C@0.4", vendor="BBL")
    assert seed.model == "Bambu Lab H2C"
    assert seed.nozzle == "0.4"
    assert seed.vendor == "BBL"

    created = seed_datadir(dd, seed)
    assert created is True
    conf = json.loads((dd / "OrcaSlicer.conf").read_text(encoding="utf-8"))
    assert conf["firstguide"]["finish"] is True
    assert conf["app"]["use_encrypted_token_file"] is True
    assert conf["app"]["check_for_updates"] is False
    assert conf["app"]["show_daily_tips"] is False
    assert conf["models"][0]["model"] == "Bambu Lab H2C"

    # Second call preserves existing conf
    assert seed_datadir(dd, seed) is False


def test_session_file_permissions_0600(tmp_path: Path):
    sess_file = tmp_path / "session.json"
    save_session({"port": 13619, "token": "ephemeral-secret", "attached": True}, path=sess_file)
    mode = stat.S_IMODE(os.stat(sess_file).st_mode)
    assert mode == 0o600
    loaded = load_session(sess_file)
    assert loaded["token"] == "ephemeral-secret"


def test_attach_status_and_detach_session(tmp_path: Path):
    sess_file = tmp_path / "session.json"
    datadir = tmp_path / "orca_datadir"
    (datadir / "mcp").mkdir(parents=True)

    with MockMcpServer(expected_token="attach-tok") as srv:
        (datadir / "mcp" / "server.json").write_text(
            json.dumps({"port": srv.port, "token": "attach-tok"}),
            encoding="utf-8",
        )
        attached = attach_session(datadir=datadir, session_path=sess_file)
        assert attached["attached"] is True
        assert attached["port"] == srv.port

        st = session_status(session_path=sess_file)
        assert st["reachable"] is True
        assert st["attached"] is True

        stopped = stop_session(session_path=sess_file)
        assert stopped["stopped"] is True
        assert stopped["detached"] is True
        assert not sess_file.exists()


def test_find_orca_binary_explicit_and_env(tmp_path: Path, monkeypatch):
    fake_bin = tmp_path / "OrcaSlicer"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)

    assert find_orca_binary(str(fake_bin)) == fake_bin.resolve()

    monkeypatch.setenv("ORCA_BIN", str(fake_bin))
    assert find_orca_binary(None) == fake_bin.resolve()
