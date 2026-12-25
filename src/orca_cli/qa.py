"""Pre-print QA gate combining offline .3mf inspection and optional live OrcaSlicer MCP verification."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from orca_cli.inspect3mf import inspect_3mf
from orca_cli.mcp_client import McpError, OrcaMcpClient


def capture_orca_qa_artifacts(
    client: OrcaMcpClient,
    threemf_path: Path,
    screenshot_dir: Path,
) -> dict[str, Any]:
    """Open `.3mf` in OrcaSlicer MCP, capture Prepare & Preview screenshots, and read live `plate_slice_stats`."""
    from orca_cli.workflows import open_project_clean

    screenshot_dir.mkdir(parents=True, exist_ok=True)
    open_res = open_project_clean(client, threemf_path)

    prepare_png = screenshot_dir / f"{threemf_path.stem}_prepare.png"
    client.call("view_set", {"tab": "prepare"}, wait=False)
    prep_shot = client.call(
        "window_screenshot",
        {
            "target": "main",
            "save_path": str(prepare_png),
            "overwrite": True,
            "include_image": False,
        },
        wait=False,
    )

    client.call("view_set", {"tab": "preview"}, wait=False)
    stats: dict[str, Any] | None = None
    stats_error: str | None = None
    try:
        stats = client.call("plate_slice_stats", {}, wait=False)
    except McpError as exc:
        stats_error = str(exc)

    preview_png = screenshot_dir / f"{threemf_path.stem}_preview.png"
    prev_shot = client.call(
        "window_screenshot",
        {
            "target": "main",
            "save_path": str(preview_png),
            "overwrite": True,
            "include_image": False,
        },
        wait=False,
    )

    return {
        "project_open": open_res,
        "prepare_screenshot": str(prepare_png),
        "prepare_meta": prep_shot,
        "preview_screenshot": str(preview_png),
        "preview_meta": prev_shot,
        "plate_slice_stats": stats,
        "plate_slice_stats_error": stats_error,
    }


def run_qa_gate(
    threemf_path: str | Path,
    *,
    screenshot_dir: str | Path | None = None,
    client: OrcaMcpClient | None = None,
) -> dict[str, Any]:
    """Execute the pre-print QA gate (offline .3mf inspection + optional live MCP screenshots/stats)."""
    target = Path(threemf_path).expanduser().resolve()
    inspect_rep = inspect_3mf(target)
    all_issues = list(inspect_rep["issues"])
    all_warnings = list(inspect_rep["warnings"])

    result: dict[str, Any] = {
        "file": str(target),
        "offline_inspect": inspect_rep,
        "orca_screenshots": None,
    }

    if screenshot_dir:
        if client is None:
            all_issues.append("--screenshot-dir requires an active OrcaSlicer MCP session.")
        else:
            shot_data = capture_orca_qa_artifacts(client, target, Path(screenshot_dir).expanduser().resolve())
            result["orca_screenshots"] = shot_data

    result["issues"] = all_issues
    result["warnings"] = all_warnings
    result["passed"] = len(all_issues) == 0
    return result
