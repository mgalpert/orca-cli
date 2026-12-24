"""High-level OrcaSlicer workflows: slice, parametric CAD runner, screenshot, and safe send."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from orca_cli.catalog import catalog_index
from orca_cli.inspect3mf import inspect_3mf
from orca_cli.mcp_client import McpError, OrcaMcpClient
from orca_cli.qa import BAMBU_STUDIO_BIN


def parse_key_value_overrides(items: list[str]) -> dict[str, Any]:
    """Parse `--set key=value` pairs into a dict with light JSON/scalar coercion."""
    out: dict[str, Any] = {}
    for raw in items:
        if "=" not in raw:
            raise ValueError(f"Invalid --set override (expected key=value): {raw!r}")
        k, v = raw.split("=", 1)
        k = k.strip()
        v = v.strip()
        if not k:
            raise ValueError(f"Empty key in --set override: {raw!r}")
        # Keep percentage strings like "15%" as strings; parse bools/numbers/JSON arrays if valid
        if v.lower() in ("true", "false"):
            out[k] = v.lower() == "true"
        elif v.startswith(("[", "{")):
            try:
                out[k] = json.loads(v)
            except json.JSONDecodeError:
                out[k] = v
        else:
            out[k] = v
    return out


def _dismiss_unsaved_changes_dialogs(client: OrcaMcpClient) -> list[str]:
    """Dismiss any open UnsavedChangesDialog (e.g. modified presets) with 'Discard'."""
    dismissed: list[str] = []
    for _ in range(4):
        state = client.call("app_state", {}, wait=False)
        dialogs = state.get("dialogs") or []
        handled = False
        for dlg in dialogs:
            cls = str(dlg.get("class") or "")
            title = str(dlg.get("title") or "")
            buttons = [str(b.get("label") or "") for b in (dlg.get("buttons") or [])]
            if "UnsavedChangesDialog" in cls or "unsaved changes" in title.lower():
                choice = "Discard" if "Discard" in buttons else (buttons[0] if buttons else "Discard")
                client.call("dialog_answer", {"button": choice}, wait=False)
                dismissed.append(f"{title or cls} -> {choice}")
                handled = True
                time.sleep(0.15)
                break
        if not handled:
            break
    return dismissed


def open_project_clean(client: OrcaMcpClient, path: str | Path) -> dict[str, Any]:
    """Open a `.3mf` project cleanly, auto-discarding any preset-modified `UnsavedChangesDialog`."""
    _dismiss_unsaved_changes_dialogs(client)
    res = client.call(
        "project_open",
        {"path": str(path), "discard_changes": True, "silent": True},
        wait=False,
    )
    if isinstance(res, dict) and res.get("job"):
        job_id = str(res["job"])
        deadline = time.monotonic() + 120.0
        while time.monotonic() < deadline:
            waited = client.call("app_wait", {"for": "job", "job": job_id, "timeout_s": 2}, wait=False)
            status = waited.get("status")
            if status == "blocked_by_dialog":
                dismissed = _dismiss_unsaved_changes_dialogs(client)
                if dismissed:
                    continue
                raise McpError(
                    f"project_open: blocked by dialog {waited.get('dialog_title')!r} (job {job_id})",
                    waited,
                )
            if status in ("running", "timeout", None):
                _dismiss_unsaved_changes_dialogs(client)
                continue
            if status == "failed":
                raise McpError(waited.get("error") or f"project_open failed (job {job_id})", waited)
            if status == "done":
                _dismiss_unsaved_changes_dialogs(client)
                return waited.get("result") if isinstance(waited.get("result"), dict) else waited
            return waited
        raise McpError(f"Timed out waiting for project_open job {job_id}")
    _dismiss_unsaved_changes_dialogs(client)
    return res


def run_slice_workflow(
    client: OrcaMcpClient,
    input_path: str | Path,
    *,
    printer: str | None = None,
    process: str | None = None,
    filament: str | None = None,
    filament_slot: int = 1,
    settings: dict[str, Any] | None = None,
    orient: bool = False,
    arrange: bool = False,
    plate: str | int = "current",
    export_3mf: str | Path | None = None,
    export_gcode: str | Path | None = None,
    screenshot: str | Path | None = None,
    timeout_s: int = 1800,
) -> dict[str, Any]:
    """End-to-end 1-command slicing workflow via live OrcaSlicer MCP."""
    src = Path(input_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Input file not found: {src}")

    steps: list[dict[str, Any]] = []
    suffix = src.suffix.lower()

    # 1. Open project or start clean + import geometry
    if suffix == ".3mf":
        res = open_project_clean(client, src)
        steps.append({"step": "project_open", "result": res})
    else:
        _dismiss_unsaved_changes_dialogs(client)
        client.call("project_new", {"discard_changes": True, "silent": True}, wait=False)
        res = client.call(
            "project_import",
            {"paths": [str(src)], "silent": True},
            wait=True,
        )
        steps.append({"step": "project_import", "result": res})

    # 2. Optional preset selection
    if printer:
        res = client.call("preset_select", {"type": "machine", "name": printer}, wait=False)
        steps.append({"step": "preset_select(machine)", "result": res})
    if process:
        res = client.call("preset_select", {"type": "process", "name": process}, wait=False)
        steps.append({"step": "preset_select(process)", "result": res})
    if filament:
        res = client.call(
            "preset_select",
            {"type": "filament", "name": filament, "filament_slot": filament_slot},
            wait=False,
        )
        steps.append({"step": "preset_select(filament)", "result": res})

    # 3. Optional settings overrides
    if settings:
        res = client.call(
            "settings_set",
            {"type": "process", "target": "global", "values": settings},
            wait=False,
        )
        steps.append({"step": "settings_set", "result": res})

    # 4. Optional auto-orient & arrange
    if orient:
        res = client.call("object_auto_orient", {}, wait=True)
        steps.append({"step": "object_auto_orient", "result": res})
    if arrange:
        res = client.call("object_arrange", {}, wait=True)
        steps.append({"step": "object_arrange", "result": res})

    # 5. Slice
    plate_arg: str | int = plate
    if isinstance(plate, str) and plate.isdigit():
        plate_arg = int(plate)
    slice_res = client.call(
        "plate_slice",
        {"plates": plate_arg, "preview": True, "timeout_s": timeout_s},
        wait=True,
        wait_timeout=float(timeout_s) + 60.0,
    )
    steps.append({"step": "plate_slice", "result": slice_res})

    # 6. Slice stats
    stats_args: dict[str, Any] = {}
    if isinstance(plate_arg, int):
        stats_args["plate"] = plate_arg
    stats = client.call("plate_slice_stats", stats_args, wait=False)
    steps.append({"step": "plate_slice_stats", "result": stats})

    # 7. Optional exports
    exported: dict[str, str] = {}
    if export_3mf:
        out_3mf = Path(export_3mf).expanduser().resolve()
        out_3mf.parent.mkdir(parents=True, exist_ok=True)
        exp_args: dict[str, Any] = {
            "format": "sliced_3mf",
            "path": str(out_3mf),
            "overwrite": True,
            "silent": True,
        }
        if plate_arg == "all":
            exp_args["plates"] = "all"
        client.call("project_export", exp_args, wait=True)
        exported["3mf"] = str(out_3mf)

    if export_gcode:
        out_gc = Path(export_gcode).expanduser().resolve()
        out_gc.parent.mkdir(parents=True, exist_ok=True)
        client.call(
            "project_export",
            {
                "format": "gcode",
                "path": str(out_gc),
                "overwrite": True,
                "silent": True,
            },
            wait=True,
        )
        exported["gcode"] = str(out_gc)

    # 8. Optional native preview screenshot
    if screenshot:
        shot_path = Path(screenshot).expanduser().resolve()
        shot_path.parent.mkdir(parents=True, exist_ok=True)
        client.call("view_set", {"tab": "preview"}, wait=False)
        client.call(
            "window_screenshot",
            {
                "target": "main",
                "save_path": str(shot_path),
                "overwrite": True,
                "include_image": False,
            },
            wait=False,
        )
        exported["screenshot"] = str(shot_path)

    return {
        "input": str(src),
        "plate": plate_arg,
        "stats": stats,
        "exported": exported,
        "steps_executed": [s["step"] for s in steps],
    }


def validate_cad_plan(plan: dict[str, Any]) -> list[str]:
    """Validate a declarative CAD plan against the bundled OrcaSlicer command catalog."""
    errors: list[str] = []
    if not isinstance(plan, dict):
        return ["CAD plan root must be a JSON object."]

    steps = plan.get("steps")
    if not isinstance(steps, list) or not steps:
        return ["CAD plan must contain a non-empty 'steps' array."]

    index = catalog_index()
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            errors.append(f"Step {idx}: must be an object with 'tool' and optional 'args'.")
            continue
        tool = step.get("tool")
        if not isinstance(tool, str) or not tool:
            errors.append(f"Step {idx}: missing non-empty 'tool' string.")
            continue
        if tool not in index:
            errors.append(f"Step {idx}: unknown OrcaSlicer tool {tool!r}.")
            continue
        args = step.get("args", {})
        if args is not None and not isinstance(args, dict):
            errors.append(f"Step {idx} ({tool}): 'args' must be a JSON object.")
            continue
        schema = index[tool].get("input_schema") or {}
        required = schema.get("required") or []
        for req_key in required:
            if req_key not in (args or {}):
                errors.append(f"Step {idx} ({tool}): missing required argument {req_key!r}.")
    return errors


def run_cad_plan(
    client: OrcaMcpClient | None,
    plan_path: str | Path,
    *,
    export_step: str | Path | None = None,
    export_3mf: str | Path | None = None,
    commit_to_plate: bool = False,
    print_check: bool = False,
    screenshot: str | Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Validate and execute a declarative multi-step parametric CAD plan over OrcaSlicer MCP."""
    src = Path(plan_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"CAD plan file not found: {src}")

    plan = json.loads(src.read_text(encoding="utf-8"))
    validation_errors = validate_cad_plan(plan)
    if validation_errors:
        return {
            "ok": False,
            "plan": str(src),
            "name": plan.get("name") if isinstance(plan, dict) else None,
            "validation_errors": validation_errors,
            "steps": [],
        }

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "plan": str(src),
            "name": plan.get("name"),
            "step_count": len(plan["steps"]),
            "tools": [s["tool"] for s in plan["steps"]],
        }

    if client is None:
        raise McpError("Live OrcaSlicer MCP session required to execute CAD plan (pass --dry-run to validate offline).")

    _dismiss_unsaved_changes_dialogs(client)
    results: list[dict[str, Any]] = []
    last_generation: int | None = None

    if plan.get("new_design", False):
        t0 = time.monotonic()
        res = client.call("design_new", {"discard_changes": True}, wait=False)
        if isinstance(res, dict) and isinstance(res.get("generation"), int):
            last_generation = res["generation"]
        results.append(
            {
                "index": -1,
                "tool": "design_new",
                "ok": True,
                "ms": round((time.monotonic() - t0) * 1000),
                "result": res,
            }
        )

    for idx, step in enumerate(plan["steps"]):
        tool = step["tool"]
        args = dict(step.get("args") or {})
        if args.get("generation") == "auto":
            if last_generation is not None:
                args["generation"] = last_generation
            else:
                args.pop("generation", None)

        t0 = time.monotonic()
        try:
            res = client.call(tool, args, wait=True)
            if isinstance(res, dict) and isinstance(res.get("generation"), int):
                last_generation = res["generation"]
            results.append(
                {
                    "index": idx,
                    "tool": tool,
                    "ok": True,
                    "ms": round((time.monotonic() - t0) * 1000),
                    "result": res,
                }
            )
        except McpError as exc:
            results.append(
                {
                    "index": idx,
                    "tool": tool,
                    "args": args,
                    "ok": False,
                    "ms": round((time.monotonic() - t0) * 1000),
                    "error": str(exc),
                }
            )
            return {
                "ok": False,
                "plan": str(src),
                "name": plan.get("name"),
                "failed_step": idx,
                "failed_tool": tool,
                "error": str(exc),
                "steps": results,
            }

    post_actions: dict[str, Any] = {}
    if print_check:
        post_actions["body_print_check"] = client.call("body_print_check", {"body": 0}, wait=False)

    if export_step:
        out_step = Path(export_step).expanduser().resolve()
        out_step.parent.mkdir(parents=True, exist_ok=True)
        post_actions["export_step"] = client.call(
            "design_export_step",
            {"path": str(out_step), "overwrite": True},
            wait=False,
        )
        post_actions["export_step_path"] = str(out_step)

    if commit_to_plate or export_3mf:
        post_actions["commit_to_plate"] = client.call("design_commit_to_plate", {}, wait=True)

    if export_3mf:
        out_3mf = Path(export_3mf).expanduser().resolve()
        out_3mf.parent.mkdir(parents=True, exist_ok=True)
        post_actions["export_3mf"] = client.call(
            "project_export",
            {"format": "3mf", "path": str(out_3mf), "overwrite": True, "silent": True},
            wait=True,
        )
        post_actions["export_3mf_path"] = str(out_3mf)

    if screenshot:
        shot_path = Path(screenshot).expanduser().resolve()
        shot_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            client.call("view_set", {"tab": "prepare" if commit_to_plate else "design"}, wait=False)
        except McpError:
            pass
        post_actions["screenshot"] = client.call(
            "window_screenshot",
            {
                "target": "main",
                "save_path": str(shot_path),
                "overwrite": True,
                "include_image": False,
            },
            wait=False,
        )
        post_actions["screenshot_path"] = str(shot_path)

    return {
        "ok": True,
        "plan": str(src),
        "name": plan.get("name"),
        "generation": last_generation,
        "steps_completed": len(results),
        "steps": results,
        "post_actions": post_actions,
    }


def capture_screenshot(
    client: OrcaMcpClient,
    out_path: str | Path,
    *,
    target: str = "main",
) -> dict[str, Any]:
    """Capture a native OrcaSlicer screenshot via `window_screenshot`."""
    dest = Path(out_path).expanduser().resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    res = client.call(
        "window_screenshot",
        {
            "target": target,
            "save_path": str(dest),
            "overwrite": True,
            "include_image": False,
        },
        wait=False,
    )
    return {"path": str(dest), "target": target, "result": res}


def run_safe_send(
    threemf_path: str | Path,
    *,
    via: str = "auto",
    dry_run: bool = True,
    open_app: bool = False,
    confirm: bool = False,
    client: OrcaMcpClient | None = None,
) -> dict[str, Any]:
    """Safe handoff router: runs offline QA first, defaults to `--dry-run`, NEVER auto-starts a physical print."""
    target = Path(threemf_path).expanduser().resolve()
    qa_report = inspect_3mf(target)

    resolved_via = via
    if via == "auto":
        # Prefer Bambu Studio for Bambu Lab H2C / cloud-bound .3mf handoff when installed
        if qa_report.get("is_h2c") and BAMBU_STUDIO_BIN.is_file():
            resolved_via = "bambu-studio"
        else:
            resolved_via = "orca"

    summary: dict[str, Any] = {
        "file": str(target),
        "via": resolved_via,
        "dry_run": dry_run,
        "qa_passed": qa_report["passed"],
        "qa_issues": qa_report["issues"],
        "qa_warnings": qa_report["warnings"],
        "physical_print_started": False,
    }

    if not qa_report["passed"]:
        summary["action"] = "blocked_by_qa"
        summary["message"] = "Blocked by offline QA failures. Fix issues before handoff."
        return summary

    if dry_run:
        if resolved_via == "bambu-studio":
            summary["action"] = "dry_run"
            summary["planned_action"] = (
                f"Would open {target.name} in Bambu Studio (with --open --no-dry-run) "
                f"for human review and Bambu Cloud / Bambu Handy send."
            )
        else:
            summary["action"] = "dry_run"
            summary["planned_action"] = (
                f"Would open {target.name} in OrcaSlicer MCP and open the Send dialog "
                f"(never clicking Start Print automatically)."
            )
        return summary

    if resolved_via == "bambu-studio":
        if not open_app:
            summary["action"] = "skipped_missing_open_flag"
            summary["message"] = "Pass --open with --via bambu-studio --no-dry-run to open the file in Bambu Studio."
            return summary
        if not BAMBU_STUDIO_BIN.is_file():
            raise RuntimeError(f"Bambu Studio not found at {BAMBU_STUDIO_BIN}")
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-a", "BambuStudio", str(target)])
        else:
            subprocess.Popen([str(BAMBU_STUDIO_BIN), str(target)])
        summary["action"] = "opened_in_bambu_studio"
        summary["message"] = "Opened .3mf in Bambu Studio for human review. No print command was sent."
        return summary

    # via == "orca"
    if not confirm:
        summary["action"] = "requires_confirm"
        summary["message"] = (
            "Safety guard: pass --confirm to open OrcaSlicer's Send dialog (still requires manual human confirmation in GUI; no physical print is started)."
        )
        return summary
    if client is None:
        raise McpError("Active OrcaSlicer MCP session required for `--via orca --no-dry-run --confirm`.")

    client.call("project_open", {"path": str(target), "discard_changes": True, "silent": True}, wait=True)
    dlg = client.call("printer_send", {"plates": "current"}, wait=False)
    summary["action"] = "opened_orca_send_dialog"
    summary["dialog"] = dlg
    summary["message"] = "Opened OrcaSlicer Send dialog for human review. Physical print was NOT started."
    return summary
