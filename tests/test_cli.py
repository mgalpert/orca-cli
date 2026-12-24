"""CLI argument parsing, global flag positioning, --agent envelopes, and workflow integration tests."""

from __future__ import annotations

import json
from pathlib import Path

from orca_cli.cli import main
from tests.test_inspect3mf import _write_synthetic_3mf
from tests.test_mcp_client import MockMcpServer


def test_global_agent_flag_before_and_after_subcommand(capsys):
    rc1 = main(["--agent", "tools", "--group", "Design"])
    out1 = json.loads(capsys.readouterr().out)
    assert rc1 == 0
    assert out1["ok"] is True
    assert out1["command"] == "tools"
    assert out1["data"]["count"] == 102

    rc2 = main(["tools", "--search", "plate_slice", "--agent"])
    out2 = json.loads(capsys.readouterr().out)
    assert rc2 == 0
    assert out2["ok"] is True
    keys = [t["key"] for t in out2["data"]["tools"]]
    assert "plate_slice" in keys
    assert "plate_slice_stats" in keys


def test_agent_context_and_doctor_and_describe(capsys):
    rc = main(["agent-context", "--json"])
    env = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert env["ok"] is True
    assert env["data"]["mcp_catalog"]["total_commands"] == 242
    assert env["data"]["safety"]["bambu_h2c_mode"] == "read_only"

    rc_doc = main(["doctor", "--agent"])
    doc = json.loads(capsys.readouterr().out)
    assert rc_doc == 0
    assert doc["data"]["catalog"]["command_count"] == 242

    rc_desc = main(["describe", "plate_slice", "--agent"])
    desc = json.loads(capsys.readouterr().out)
    assert rc_desc == 0
    assert desc["data"]["key"] == "plate_slice"
    assert desc["data"]["auto_wait"] is True

    rc_missing = main(["describe", "totally_fake_tool", "--agent"])
    miss = json.loads(capsys.readouterr().out)
    assert rc_missing == 1
    assert miss["ok"] is False


def test_cli_inspect_and_safe_send_defaults(tmp_path: Path, capsys):
    good_3mf = _write_synthetic_3mf(
        tmp_path / "good.3mf",
        project_settings={
            "printer_model": "Bambu Lab H2C",
            "layer_height": "0.2",
            "filament_colour": ["#000000"],
            "filament_type": ["PLA"],
            "different_settings_to_system": ["", ""],
        },
        filament_maps="2",
        min_x=50.0,
    )

    rc = main(["inspect", str(good_3mf), "--agent"])
    env = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert env["ok"] is True
    assert env["data"]["passed"] is True

    # send defaults to --dry-run and NEVER starts a physical print
    rc_send = main(["send", str(good_3mf), "--agent"])
    send_env = json.loads(capsys.readouterr().out)
    assert rc_send == 0
    assert send_env["data"]["dry_run"] is True
    assert send_env["data"]["physical_print_started"] is False
    assert send_env["data"]["action"] == "dry_run"


def test_cli_slice_and_call_against_mock_server(tmp_path: Path, capsys):
    stl = tmp_path / "cube.stl"
    stl.write_text("solid cube\nendsolid cube\n", encoding="utf-8")
    out_3mf = tmp_path / "sliced.3mf"
    shot = tmp_path / "preview.png"

    with MockMcpServer(expected_token="cli-tok") as srv:
        rc = main(
            [
                "slice",
                str(stl),
                "--port",
                str(srv.port),
                "--token",
                "cli-tok",
                "--set",
                "layer_height=0.28",
                "--orient",
                "--arrange",
                "--export-3mf",
                str(out_3mf),
                "--screenshot",
                str(shot),
                "--agent",
            ]
        )
        env = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert env["ok"] is True
        assert "plate_slice" in env["data"]["steps_executed"]
        assert "object_auto_orient" in env["data"]["steps_executed"]
        assert "object_arrange" in env["data"]["steps_executed"]
        assert env["data"]["exported"]["3mf"] == str(out_3mf.resolve())
        assert env["data"]["exported"]["screenshot"] == str(shot.resolve())

        rc_call = main(["call", "app_state", "{}", "--port", str(srv.port), "--token", "cli-tok", "--agent"])
        call_env = json.loads(capsys.readouterr().out)
        assert rc_call == 0
        assert call_env["data"]["result"]["tab"] == "prepare"
