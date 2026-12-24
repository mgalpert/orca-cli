"""Complete pre-print QA gate combining offline .3mf inspection, live H2C cross-check,
OrcaSlicer MCP screenshot/stats verification, and optional Bambu Studio CLI cross-check."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from orca_cli.h2c import get_h2c_status
from orca_cli.inspect3mf import inspect_3mf
from orca_cli.mcp_client import McpError, OrcaMcpClient

BAMBU_STUDIO_BIN = Path("/Applications/BambuStudio.app/Contents/MacOS/BambuStudio")


def _norm_color(c: str | None) -> str:
    if not c:
        return ""
    s = str(c).strip().lstrip("#").upper()
    return f"#{s[:6]}" if len(s) >= 6 else f"#{s}"


def crosscheck_live_h2c(
    inspect_report: dict[str, Any],
    h2c_status: dict[str, Any],
) -> dict[str, Any]:
    """Cross-check an inspected `.3mf` against live read-only H2C state (pure logic, easy to test)."""
    issues: list[str] = []
    warnings: list[str] = []
    color_matches: list[dict[str, Any]] = []

    print_err = h2c_status.get("print_error", 0)
    if print_err and int(print_err) != 0:
        issues.append(f"Live H2C has active print_error={print_err} (resolve on printer before printing).")

    state = str(h2c_status.get("state") or "").upper()
    if state in ("RUNNING", "PREPARE", "PAUSE"):
        warnings.append(f"Live H2C is currently busy (gcode_state={state}).")

    noz = h2c_status.get("nozzles") or {}
    std_count = int(noz.get("standard_04_hs01_count", 0))
    hf_count = int(noz.get("high_flow_04_hh01_count", 0))
    if hf_count > 0:
        warnings.append(
            f"Live H2C has {hf_count} High-Flow (HH01) 0.4mm nozzle(s) docked — "
            f"avoid running mineral-filled Matte PLA through HH01 nozzles."
        )

    needed_by_color: dict[str, float] = {
        _norm_color(col): float(wt)
        for col, wt in (inspect_report.get("total_weight_by_color_g") or {}).items()
        if wt and float(wt) > 0.05
    }
    if len(needed_by_color) > std_count and std_count > 0:
        warnings.append(
            f"Project uses {len(needed_by_color)} color(s) but H2C has {std_count} Standard 0.4mm (HS01) nozzles — "
            f"expect AMS unload/purge swaps."
        )

    loaded_trays = (h2c_status.get("ams") or {}).get("loaded_trays") or []
    trays_by_color: dict[str, list[dict[str, Any]]] = {}
    for tray in loaded_trays:
        tc = _norm_color(tray.get("color"))
        if tc:
            trays_by_color.setdefault(tc, []).append(tray)

    for col, needed_g in needed_by_color.items():
        matching = trays_by_color.get(col, [])
        if not matching:
            warnings.append(
                f"Color {col} ({needed_g:.1f}g needed) not matched to any currently loaded AMS tray color."
            )
            color_matches.append(
                {
                    "color": col,
                    "needed_g": needed_g,
                    "matched_trays": [],
                    "total_available_g": 0.0,
                    "sufficient": False,
                }
            )
        else:
            avail_vals = [t.get("estimated_remaining_g") for t in matching if t.get("estimated_remaining_g") is not None]
            total_avail = round(sum(float(v) for v in avail_vals), 1) if avail_vals else None
            sufficient = True if total_avail is None else (total_avail >= needed_g)
            if total_avail is not None and total_avail < needed_g:
                issues.append(
                    f"Insufficient AMS filament for color {col}: need {needed_g:.1f}g, "
                    f"loaded tray(s) {[t['slot'] for t in matching]} have ~{total_avail:.1f}g remaining."
                )
            elif total_avail is not None and total_avail < needed_g * 1.15:
                warnings.append(
                    f"Tight filament margin for color {col}: need {needed_g:.1f}g, "
                    f"~{total_avail:.1f}g remaining across {[t['slot'] for t in matching]}."
                )
            color_matches.append(
                {
                    "color": col,
                    "needed_g": needed_g,
                    "matched_trays": [t["slot"] for t in matching],
                    "total_available_g": total_avail,
                    "sufficient": sufficient,
                }
            )

    return {
        "printer_state": h2c_status.get("state"),
        "print_error": print_err,
        "nozzles": {
            "standard_04_hs01_count": std_count,
            "high_flow_04_hh01_count": hf_count,
        },
        "color_matches": color_matches,
        "issues": issues,
        "warnings": warnings,
    }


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

    # Switch to preview; if not sliced inside OrcaSlicer session, read stats if available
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


def run_studio_crosscheck(
    threemf_path: Path,
    base_report: dict[str, Any],
    timeout: float = 300.0,
) -> dict[str, Any]:
    """Slice a copy via BambuStudio CLI and compare ETA, weight, and filament_maps delta."""
    if not BAMBU_STUDIO_BIN.is_file():
        return {"available": False, "error": f"BambuStudio not found at {BAMBU_STUDIO_BIN}"}

    with tempfile.TemporaryDirectory(prefix="orca-cli-studio-qa-") as tmp:
        out_name = f"{threemf_path.stem}_studio.3mf"
        out_3mf = Path(tmp) / out_name
        cmd = [
            str(BAMBU_STUDIO_BIN),
            "--slice",
            "0",
            "--outputdir",
            str(tmp),
            "--export-3mf",
            out_name,
            str(threemf_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0 or not out_3mf.is_file():
            return {
                "available": True,
                "ok": False,
                "returncode": proc.returncode,
                "stderr": (proc.stderr or proc.stdout)[-800:],
            }
        studio_rep = inspect_3mf(out_3mf)
        base_sec = base_report.get("total_prediction_seconds") or 0
        studio_sec = studio_rep.get("total_prediction_seconds") or 0
        base_wt = base_report.get("total_weight_g") or 0.0
        studio_wt = studio_rep.get("total_weight_g") or 0.0
        return {
            "available": True,
            "ok": True,
            "studio_eta": studio_rep.get("total_eta"),
            "studio_prediction_seconds": studio_sec,
            "eta_delta_seconds": studio_sec - base_sec,
            "studio_weight_g": studio_wt,
            "weight_delta_g": round(studio_wt - base_wt, 2),
            "studio_plates": [
                {
                    "index": p["index"],
                    "eta": p["eta"],
                    "weight_g": p["weight_g"],
                    "filament_maps": p["filament_maps"],
                }
                for p in studio_rep.get("plates", [])
            ],
        }


def run_qa_gate(
    threemf_path: str | Path,
    *,
    live_h2c: bool = False,
    studio_crosscheck: bool = False,
    screenshot_dir: str | Path | None = None,
    client: OrcaMcpClient | None = None,
) -> dict[str, Any]:
    """Execute the full pre-print QA gate."""
    target = Path(threemf_path).expanduser().resolve()
    inspect_rep = inspect_3mf(target)
    all_issues = list(inspect_rep["issues"])
    all_warnings = list(inspect_rep["warnings"])

    result: dict[str, Any] = {
        "file": str(target),
        "offline_inspect": inspect_rep,
        "live_h2c": None,
        "orca_screenshots": None,
        "studio_crosscheck": None,
    }

    if live_h2c:
        h2c_data, h2c_err = get_h2c_status()
        if h2c_err or h2c_data is None:
            all_warnings.append(f"Live H2C cross-check skipped: {h2c_err}")
            result["live_h2c"] = {"ok": False, "error": h2c_err}
        else:
            xc = crosscheck_live_h2c(inspect_rep, h2c_data)
            all_issues.extend(xc["issues"])
            all_warnings.extend(xc["warnings"])
            result["live_h2c"] = {"ok": len(xc["issues"]) == 0, **xc}

    if screenshot_dir:
        if client is None:
            all_issues.append("--screenshot-dir requires an active OrcaSlicer MCP session.")
        else:
            shot_data = capture_orca_qa_artifacts(client, target, Path(screenshot_dir).expanduser().resolve())
            result["orca_screenshots"] = shot_data

    if studio_crosscheck:
        sc = run_studio_crosscheck(target, inspect_rep)
        result["studio_crosscheck"] = sc
        if sc.get("ok") and abs(sc.get("eta_delta_seconds", 0)) > 600:
            all_warnings.append(
                f"BambuStudio CLI ETA differs by {sc['eta_delta_seconds']}s from input .3mf."
            )

    result["issues"] = all_issues
    result["warnings"] = all_warnings
    result["passed"] = len(all_issues) == 0
    return result
