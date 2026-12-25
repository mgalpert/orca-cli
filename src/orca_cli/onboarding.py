"""Interactive & agent-friendly onboarding for `orca-cli init`."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable

from orca_cli.config import (
    AUDIENCE_MODES,
    COMMON_VENDORS,
    SESSION_MODES,
    WORKFLOW_PROFILES,
    build_config_record,
    config_path,
    detect_user_orca_defaults,
    load_config,
    save_config,
)
from orca_cli.doctor import check_macos_quarantine
from orca_cli.session import find_orca_binary, find_profiles_dir


def onboarding_questions(
    *,
    explicit_bin: str | None = None,
    existing_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return structured onboarding questions with auto-detected host defaults.

    Used both to drive the interactive terminal prompt and to let AI agents ask the user
    conversationally (`orca-cli init --questions --agent`) before applying answers via
    `orca-cli init --non-interactive ...`.
    """
    existing = existing_config if existing_config is not None else (load_config() or {})
    detected_bin = find_orca_binary(explicit_bin or existing.get("orca_bin"))
    profiles_dir = find_profiles_dir(detected_bin)
    user_orca = detect_user_orca_defaults()
    quarantine = check_macos_quarantine(detected_bin) if detected_bin else {"applicable": sys.platform == "darwin", "quarantined": None}

    default_workflow = existing.get("workflow") or ("all" if detected_bin else "inspect")
    default_session_mode = existing.get("session_mode") or "isolated"
    default_printer = existing.get("printer") or user_orca.get("printer_spec") or ""
    default_vendor = existing.get("vendor") or user_orca.get("vendor") or "Custom"
    default_filament = existing.get("filament") or user_orca.get("filament") or "Generic PLA"
    default_audience = existing.get("audience") or "both"

    questions = [
        {
            "id": "workflow",
            "flag": "--workflow",
            "prompt": "What are you mainly using orca-cli for?",
            "default": default_workflow,
            "choices": [
                {"value": k, "label": v["label"]}
                for k, v in WORKFLOW_PROFILES.items()
            ],
        },
        {
            "id": "orca_bin",
            "flag": "--bin",
            "prompt": "Path to your OrcaSlicer 2.6+ Nightly binary (blank to auto-detect or stay offline-only)",
            "default": str(detected_bin) if detected_bin else "",
            "detected": str(detected_bin) if detected_bin else None,
        },
        {
            "id": "session_mode",
            "flag": "--session-mode",
            "prompt": "How should orca-cli manage OrcaSlicer MCP sessions?",
            "default": default_session_mode,
            "choices": [
                {"value": k, "label": v}
                for k, v in SESSION_MODES.items()
            ],
        },
        {
            "id": "printer",
            "flag": "--printer",
            "prompt": "Default printer & nozzle for isolated sessions (e.g. 'Voron 2.4 350@0.4', 'Prusa MK4S@0.4', 'Bambu Lab P1S@0.4'; blank for Generic Klipper)",
            "default": default_printer,
        },
        {
            "id": "vendor",
            "flag": "--vendor",
            "prompt": f"Printer vendor profile ({', '.join(COMMON_VENDORS[:7])}, etc.)",
            "default": default_vendor,
        },
        {
            "id": "filament",
            "flag": "--filament",
            "prompt": "Default filament preset (e.g. 'Generic PLA', 'Generic PETG', 'Generic ABS')",
            "default": default_filament,
        },
        {
            "id": "audience",
            "flag": "--audience",
            "prompt": "Who will mainly run orca-cli?",
            "default": default_audience,
            "choices": [
                {"value": k, "label": v}
                for k, v in AUDIENCE_MODES.items()
            ],
        },
    ]

    return {
        "detected": {
            "orca_bin": str(detected_bin) if detected_bin else None,
            "profiles_dir": str(profiles_dir) if profiles_dir else None,
            "quarantine": quarantine,
            "user_orca_conf": user_orca,
        },
        "config_path": str(config_path()),
        "already_configured": bool(existing),
        "questions": questions,
    }


def _prompt_choice(
    prompt: str,
    choices: list[dict[str, str]],
    default: str,
    input_fn: Callable[[str], str],
    out_fn: Callable[[str], None],
) -> str:
    out_fn(f"\n{prompt}")
    default_idx = 1
    for i, ch in enumerate(choices, 1):
        marker = " (default)" if ch["value"] == default else ""
        if ch["value"] == default:
            default_idx = i
        out_fn(f"  {i}. {ch['value']:12s} - {ch['label']}{marker}")

    valid_values = {ch["value"]: ch["value"] for ch in choices}
    while True:
        raw = input_fn(f"Choose [1-{len(choices)} or name, default={default_idx}]: ").strip()
        if not raw:
            return default
        if raw.isdigit():
            idx = int(raw)
            if 1 <= idx <= len(choices):
                return choices[idx - 1]["value"]
        low = raw.lower()
        if low in valid_values:
            return valid_values[low]
        out_fn(f"  Please enter a number 1-{len(choices)} or one of: {', '.join(valid_values)}")


def _prompt_text(
    prompt: str,
    default: str,
    input_fn: Callable[[str], str],
    out_fn: Callable[[str], None],
) -> str:
    shown = default if default else "none"
    raw = input_fn(f"\n{prompt}\n  [{shown}]: ").strip()
    if raw == "-":
        return ""
    return raw if raw else default


def build_next_steps(cfg: dict[str, Any], detected: dict[str, Any]) -> list[str]:
    """Generate tailored next-step commands based on the user's onboarding choices."""
    steps: list[str] = []
    quarantine = detected.get("quarantine") or {}
    if quarantine.get("quarantined") and quarantine.get("hint"):
        steps.append(f"Clear macOS quarantine first: {quarantine['hint']}")

    wf = cfg["workflow"]
    json_suffix = "" if cfg.get("default_json") else " --agent"

    if wf == "inspect":
        steps.append(f"Inspect any .3mf offline: orca-cli inspect path/to/model.3mf{json_suffix}")
        steps.append(f"Run offline pre-print QA: orca-cli qa path/to/model.3mf{json_suffix}")
        steps.append("Browse OrcaSlicer's 242 MCP commands offline: orca-cli tools --search slice")
    else:
        if not cfg.get("orca_bin") and not detected.get("orca_bin"):
            steps.append(
                "Install OrcaSlicer 2.6+ Nightly (https://github.com/OrcaSlicer/OrcaSlicer/releases) "
                "or pass --bin / set ORCA_BIN for live MCP commands."
            )
        else:
            steps.append(f"Start an OrcaSlicer MCP session: orca-cli session start{json_suffix}")
        if wf in ("cad", "all"):
            steps.append(f"Browse all 102 parametric CAD commands: orca-cli tools --group Design{json_suffix}")
            steps.append(f"Validate a CAD plan offline: orca-cli cad plan.json --dry-run{json_suffix}")
        if wf in ("slicing", "all"):
            steps.append(
                f"Slice a model end-to-end: orca-cli slice part.stl --orient --arrange --export-3mf out.3mf{json_suffix}"
            )
            steps.append(f"Inspect any .3mf offline: orca-cli inspect out.3mf{json_suffix}")

    if cfg.get("audience") in ("agent", "both"):
        steps.append("Give your AI agent compact context: orca-cli agent-context")
    return steps


def run_onboarding(
    *,
    interactive: bool = True,
    workflow: str | None = None,
    session_mode: str | None = None,
    orca_bin: str | None = None,
    printer: str | None = None,
    vendor: str | None = None,
    filament: str | None = None,
    audience: str | None = None,
    cad_enabled: bool | None = None,
    cfg_path: str | Path | None = None,
    input_fn: Callable[[str], str] = input,
    out_fn: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Run interactive or non-interactive onboarding and persist `~/.config/orca-cli/config.json`."""
    existing = load_config(cfg_path) or {}
    meta = onboarding_questions(explicit_bin=orca_bin, existing_config=existing)
    q_by_id = {q["id"]: q for q in meta["questions"]}
    detected = meta["detected"]

    if interactive:
        out_fn("=== orca-cli setup ===")
        if detected["orca_bin"]:
            out_fn(f"Detected OrcaSlicer: {detected['orca_bin']}")
        else:
            out_fn("No OrcaSlicer Nightly binary auto-detected (offline commands still work without it).")
        if (detected.get("quarantine") or {}).get("quarantined"):
            out_fn(f"Note: {detected['quarantine']['hint']}")

        chosen_workflow = workflow or _prompt_choice(
            q_by_id["workflow"]["prompt"],
            q_by_id["workflow"]["choices"],
            q_by_id["workflow"]["default"],
            input_fn,
            out_fn,
        )

        needs_live = WORKFLOW_PROFILES[chosen_workflow]["needs_live_mcp"]

        if orca_bin is not None:
            chosen_bin = orca_bin
        elif needs_live:
            chosen_bin = _prompt_text(
                q_by_id["orca_bin"]["prompt"],
                q_by_id["orca_bin"]["default"],
                input_fn,
                out_fn,
            )
        else:
            chosen_bin = q_by_id["orca_bin"]["default"]

        if session_mode is not None:
            chosen_session_mode = session_mode
        elif needs_live:
            chosen_session_mode = _prompt_choice(
                q_by_id["session_mode"]["prompt"],
                q_by_id["session_mode"]["choices"],
                q_by_id["session_mode"]["default"],
                input_fn,
                out_fn,
            )
        else:
            chosen_session_mode = q_by_id["session_mode"]["default"]

        if printer is not None:
            chosen_printer = printer
        elif needs_live and chosen_session_mode == "isolated":
            chosen_printer = _prompt_text(
                q_by_id["printer"]["prompt"],
                q_by_id["printer"]["default"],
                input_fn,
                out_fn,
            )
        else:
            chosen_printer = q_by_id["printer"]["default"]

        if vendor is not None:
            chosen_vendor = vendor
        elif chosen_printer and chosen_session_mode == "isolated":
            # Infer smart vendor default from printer name if obvious
            inferred_vendor = _infer_vendor(chosen_printer, q_by_id["vendor"]["default"])
            chosen_vendor = _prompt_text(
                q_by_id["vendor"]["prompt"],
                inferred_vendor,
                input_fn,
                out_fn,
            )
        else:
            chosen_vendor = q_by_id["vendor"]["default"]

        if filament is not None:
            chosen_filament = filament
        elif needs_live and chosen_session_mode == "isolated":
            chosen_filament = _prompt_text(
                q_by_id["filament"]["prompt"],
                q_by_id["filament"]["default"],
                input_fn,
                out_fn,
            )
        else:
            chosen_filament = q_by_id["filament"]["default"]

        chosen_audience = audience or _prompt_choice(
            q_by_id["audience"]["prompt"],
            q_by_id["audience"]["choices"],
            q_by_id["audience"]["default"],
            input_fn,
            out_fn,
        )
    else:
        chosen_workflow = workflow or q_by_id["workflow"]["default"]
        chosen_bin = orca_bin if orca_bin is not None else q_by_id["orca_bin"]["default"]
        chosen_session_mode = session_mode or q_by_id["session_mode"]["default"]
        chosen_printer = printer if printer is not None else q_by_id["printer"]["default"]
        chosen_vendor = (
            vendor
            if vendor is not None
            else (_infer_vendor(chosen_printer, q_by_id["vendor"]["default"]) if chosen_printer else q_by_id["vendor"]["default"])
        )
        chosen_filament = filament if filament is not None else q_by_id["filament"]["default"]
        chosen_audience = audience or q_by_id["audience"]["default"]

    cfg = build_config_record(
        workflow=chosen_workflow,
        session_mode=chosen_session_mode,
        orca_bin=chosen_bin or None,
        printer=chosen_printer or None,
        vendor=chosen_vendor or None,
        filament=chosen_filament or None,
        audience=chosen_audience,
        cad_enabled=cad_enabled,
    )
    saved_to = save_config(cfg, path=cfg_path)
    next_steps = build_next_steps(cfg, detected)

    return {
        "config_path": str(saved_to),
        "config": cfg,
        "detected": detected,
        "next_steps": next_steps,
    }


def _infer_vendor(printer_spec: str, fallback: str) -> str:
    low = printer_spec.lower()
    mapping = (
        ("bambu", "BBL"),
        ("prusa", "Prusa"),
        ("voron", "Voron"),
        ("creality", "Creality"),
        ("elegoo", "Elegoo"),
        ("qidi", "Qidi"),
        ("flashforge", "Flashforge"),
        ("anycubic", "Anycubic"),
        ("ratrig", "RatRig"),
        ("sovol", "Sovol"),
    )
    for needle, vend in mapping:
        if needle in low:
            return vend
    return fallback


def format_onboarding_human(result: dict[str, Any]) -> str:
    cfg = result["config"]
    lines = [
        "",
        "=== orca-cli configured ===",
        f"Saved config:   {result['config_path']}",
        f"Workflow:       {cfg['workflow']} (CAD={'on' if cfg['cad_enabled'] else 'off'})",
        f"Session mode:   {cfg['session_mode']}",
        f"OrcaSlicer bin: {cfg.get('orca_bin') or '(auto-detect)'}",
        f"Printer:        {cfg.get('printer') or '(Generic Klipper / active preset)'}"
        + (f" [{cfg['vendor']}]" if cfg.get("printer") and cfg.get("vendor") else ""),
        f"Filament:       {cfg.get('filament') or '(default)'}",
        f"Output mode:    {'JSON by default' if cfg.get('default_json') else 'human (JSON with --agent)'}",
        f"Focus groups:   {', '.join(cfg.get('recommended_groups') or [])}",
        "",
        "Recommended next steps:",
    ]
    for step in result.get("next_steps") or []:
        lines.append(f"  - {step}")
    return "\n".join(lines)
