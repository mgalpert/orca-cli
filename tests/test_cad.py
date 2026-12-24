"""Tests for declarative parametric CAD plan validation and execution."""

from __future__ import annotations

import json
from pathlib import Path

from orca_cli.mcp_client import OrcaMcpClient
from orca_cli.workflows import run_cad_plan, validate_cad_plan
from tests.test_mcp_client import MockMcpServer


def test_cad_plan_validation_offline():
    good = {
        "name": "valid_box",
        "new_design": True,
        "steps": [
            {"tool": "design_new", "args": {"discard_changes": True}},
            {"tool": "body_print_check", "args": {"body": 0}},
        ],
    }
    assert validate_cad_plan(good) == []

    bad = {
        "steps": [
            {"tool": "nonexistent_cad_tool", "args": {}},
            {"tool": "design_export_step", "args": {}},  # missing required 'path'
        ]
    }
    errs = validate_cad_plan(bad)
    assert any("unknown OrcaSlicer tool" in e for e in errs)
    assert any("missing required argument 'path'" in e for e in errs)


def test_cad_plan_execution_and_post_actions(tmp_path: Path):
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(
        json.dumps(
            {
                "name": "mock_bracket",
                "new_design": True,
                "steps": [
                    {"tool": "design_describe", "args": {"generation": "auto"}},
                    {"tool": "body_print_check", "args": {"body": 0, "generation": "auto"}},
                ],
            }
        ),
        encoding="utf-8",
    )

    # Dry-run works offline
    dry = run_cad_plan(None, plan_file, dry_run=True)
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert dry["step_count"] == 2

    # Live execution against mock MCP server
    step_out = tmp_path / "out.step"
    threemf_out = tmp_path / "out.3mf"
    shot_out = tmp_path / "cad.png"
    with MockMcpServer() as srv:
        client = OrcaMcpClient(port=srv.port, token="test-secret-token", timeout=5)
        res = run_cad_plan(
            client,
            plan_file,
            export_step=step_out,
            export_3mf=threemf_out,
            commit_to_plate=True,
            print_check=True,
            screenshot=shot_out,
        )
        assert res["ok"] is True
        assert res["generation"] == 3
        assert res["steps_completed"] == 3  # design_new + 2 steps
        assert res["post_actions"]["export_step_path"] == str(step_out.resolve())
        assert res["post_actions"]["export_3mf_path"] == str(threemf_out.resolve())
        assert res["post_actions"]["screenshot_path"] == str(shot_out.resolve())
