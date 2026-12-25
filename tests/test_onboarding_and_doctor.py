"""Tests for onboarding (`orca-cli init`), config persistence, `tools --recommended`, and `doctor`."""

from __future__ import annotations

import json
from pathlib import Path

from orca_cli.cli import main
from orca_cli.config import load_config
from orca_cli.doctor import format_doctor_human, run_doctor
from orca_cli.onboarding import run_onboarding


def test_onboarding_questions_and_non_interactive_cli(tmp_path: Path, capsys, monkeypatch):
    cfg_file = tmp_path / "config.json"
    monkeypatch.setenv("ORCA_CLI_CONFIG", str(cfg_file))

    # 1. Agent can fetch structured onboarding questions without mutating config
    rc_q = main(["init", "--questions", "--agent"])
    q_env = json.loads(capsys.readouterr().out)
    assert rc_q == 0
    assert q_env["ok"] is True
    q_ids = [q["id"] for q in q_env["data"]["questions"]]
    assert q_ids == ["workflow", "orca_bin", "session_mode", "printer", "vendor", "filament", "audience"]
    assert not cfg_file.exists()

    # 2. Apply onboarding non-interactively
    rc_init = main(
        [
            "init",
            "--non-interactive",
            "--workflow",
            "cad",
            "--session-mode",
            "isolated",
            "--printer",
            "Voron 2.4 350@0.4",
            "--filament",
            "Generic PETG",
            "--audience",
            "agent",
            "--agent",
        ]
    )
    init_env = json.loads(capsys.readouterr().out)
    assert rc_init == 0
    assert init_env["ok"] is True
    saved = init_env["data"]["config"]
    assert saved["workflow"] == "cad"
    assert saved["cad_enabled"] is True
    assert saved["vendor"] == "Voron"  # auto-inferred from printer name
    assert saved["filament"] == "Generic PETG"
    assert saved["default_json"] is True
    assert "Design" in saved["recommended_groups"]
    assert cfg_file.is_file()

    # 3. Because audience == "agent", commands default to JSON without passing --agent!
    rc_tools = main(["tools", "--recommended"])
    tools_env = json.loads(capsys.readouterr().out)
    assert rc_tools == 0
    assert tools_env["ok"] is True
    assert tools_env["data"]["count"] < tools_env["data"]["total"]
    assert "Design" in tools_env["data"]["groups"]

    # 4. --human overrides default_json
    rc_human = main(["config", "show", "--human"])
    human_out = capsys.readouterr().out
    assert rc_human == 0
    assert "Config (" in human_out

    # 5. agent-context reflects saved onboarding config
    rc_ctx = main(["agent-context", "--agent"])
    ctx_env = json.loads(capsys.readouterr().out)
    assert rc_ctx == 0
    assert ctx_env["data"]["config"]["configured"] is True
    assert ctx_env["data"]["config"]["workflow"] == "cad"
    assert ctx_env["data"]["config"]["onboarding_hint"] is None

    # 6. config reset clears persisted config
    rc_rst = main(["config", "reset", "--agent"])
    rst_env = json.loads(capsys.readouterr().out)
    assert rc_rst == 0
    assert rst_env["data"]["removed"] is True
    assert load_config() is None


def test_interactive_onboarding_wizard_skips_session_questions_for_inspect(tmp_path: Path, monkeypatch):
    cfg_file = tmp_path / "interactive_config.json"
    monkeypatch.setenv("ORCA_CLI_CONFIG", str(cfg_file))

    # Pick workflow='inspect' (option 2), then audience='human' (option 3)
    answers = iter(["2", "3"])
    output_lines: list[str] = []

    res = run_onboarding(
        interactive=True,
        cfg_path=cfg_file,
        input_fn=lambda _prompt: next(answers),
        out_fn=output_lines.append,
    )
    assert res["config"]["workflow"] == "inspect"
    assert res["config"]["cad_enabled"] is False
    assert res["config"]["audience"] == "human"
    assert res["config"]["default_json"] is False
    assert any("inspect" in s for s in res["next_steps"])


def test_doctor_reports_vendor_profiles_and_clean_human_output(tmp_path: Path, monkeypatch):
    cfg_file = tmp_path / "doctor_config.json"
    monkeypatch.setenv("ORCA_CLI_CONFIG", str(cfg_file))

    # Fake OrcaSlicer layout with vendor .opc and .json profiles
    fake_root = tmp_path / "OrcaSlicer"
    bin_dir = fake_root / "bin"
    prof_dir = fake_root / "resources" / "profiles"
    bin_dir.mkdir(parents=True)
    prof_dir.mkdir(parents=True)
    (prof_dir / "Prusa.opc").write_bytes(b"opc")
    (prof_dir / "Voron.json").write_text("{}", encoding="utf-8")
    (prof_dir / "Voron").mkdir()
    fake_bin = bin_dir / "orca-slicer"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)

    rep = run_doctor(explicit_bin=str(fake_bin))
    assert rep["orcaslicer"]["found"] is True
    assert rep["profiles"]["found"] is True
    assert rep["profiles"]["format"] == "mixed"
    assert rep["profiles"]["vendors"] == ["Prusa", "Voron"]
    assert rep["config"]["configured"] is False
    assert any("orca-cli init" in w for w in rep["warnings"])

    human = format_doctor_human(rep)
    assert "Vendor profiles:" in human
    assert "2 vendor bundle(s)" in human
    assert "H2C" not in human
    assert "bambu-pp-cli" not in human
    assert "Bambu Studio" not in human
