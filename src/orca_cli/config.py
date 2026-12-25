"""Persistent user preferences for `orca-cli` (`~/.config/orca-cli/config.json`)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from orca_cli.mcp_client import default_orca_datadir

CONFIG_SCHEMA_VERSION = 1

WORKFLOW_PROFILES: dict[str, dict[str, Any]] = {
    "slicing": {
        "label": "Slicing & exporting (.stl / .step / .3mf -> sliced .3mf / G-code)",
        "cad_enabled": False,
        "needs_live_mcp": True,
        "recommended_groups": [
            "The project",
            "Objects",
            "Plates",
            "Presets and settings",
            "Filaments",
            "Printers and prints",
        ],
        "recommended_commands": [
            "session start",
            "slice",
            "inspect",
            "qa",
            "screenshot",
            "send",
        ],
    },
    "inspect": {
        "label": "Offline .3mf inspection & pre-print QA (no live OrcaSlicer needed)",
        "cad_enabled": False,
        "needs_live_mcp": False,
        "recommended_groups": [
            "The project",
            "Plates",
            "Presets and settings",
        ],
        "recommended_commands": [
            "inspect",
            "qa",
            "tools",
            "describe",
        ],
    },
    "cad": {
        "label": "Parametric CAD design via OrcaSlicer's Design tab (102 CAD commands)",
        "cad_enabled": True,
        "needs_live_mcp": True,
        "recommended_groups": [
            "Design",
            "The project",
            "Plates",
            "View and windows",
        ],
        "recommended_commands": [
            "session start --cad",
            "cad",
            "tools --group Design",
            "screenshot",
            "slice",
        ],
    },
    "all": {
        "label": "Full suite (slicing + offline QA + parametric CAD + raw 242 MCP commands)",
        "cad_enabled": True,
        "needs_live_mcp": True,
        "recommended_groups": [
            "The project",
            "Objects",
            "Plates",
            "Presets and settings",
            "Filaments",
            "Design",
            "Printers and prints",
            "Plugins",
        ],
        "recommended_commands": [
            "doctor",
            "session start",
            "slice",
            "inspect",
            "qa",
            "cad",
            "tools",
            "call",
        ],
    },
}

SESSION_MODES: dict[str, str] = {
    "isolated": "Isolated temp datadir per session (recommended; safe, no keychain prompts)",
    "user-profile": "Use your real OrcaSlicer profile (keeps custom printers, filaments & LAN config)",
    "attach": "Attach to an already-running OrcaSlicer --mcp instance",
}

AUDIENCE_MODES: dict[str, str] = {
    "both": "Human terminal output by default, structured JSON with --agent (recommended)",
    "agent": "Default to structured --agent JSON output on every command (for agent-only setups)",
    "human": "Clean human-readable terminal output",
}

COMMON_VENDORS: tuple[str, ...] = (
    "Custom",
    "BBL",
    "Prusa",
    "Voron",
    "Creality",
    "Elegoo",
    "Qidi",
    "Flashforge",
    "Anycubic",
    "RatRig",
    "Sovol",
)


def config_path(explicit: str | Path | None = None) -> Path:
    """Resolve the active config file path (honoring `ORCA_CLI_CONFIG`)."""
    if explicit is not None:
        return Path(explicit).expanduser()
    env_path = os.environ.get("ORCA_CLI_CONFIG")
    if env_path:
        return Path(env_path).expanduser()
    return Path.home() / ".config" / "orca-cli" / "config.json"


def load_config(path: str | Path | None = None) -> dict[str, Any] | None:
    """Load persisted user configuration, or return None if not yet initialized."""
    target = config_path(path)
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def save_config(cfg: dict[str, Any], path: str | Path | None = None) -> Path:
    """Atomically write user configuration JSON."""
    target = config_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(cfg)
    payload["schema_version"] = CONFIG_SCHEMA_VERSION
    payload["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return target


def reset_config(path: str | Path | None = None) -> bool:
    """Delete persisted configuration file if present. Returns True if removed."""
    target = config_path(path)
    if target.is_file():
        target.unlink(missing_ok=True)
        return True
    return False


def detect_user_orca_defaults() -> dict[str, Any]:
    """Read non-sensitive printer/filament defaults from the user's real `OrcaSlicer.conf` if present."""
    conf_file = default_orca_datadir() / "OrcaSlicer.conf"
    if not conf_file.is_file():
        return {"found": False, "conf_path": str(conf_file)}
    try:
        raw = json.loads(conf_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"found": False, "conf_path": str(conf_file)}

    models = raw.get("models") or []
    first_model = models[0] if models and isinstance(models[0], dict) else {}
    vendor = first_model.get("vendor")
    model = first_model.get("model")
    nozzle = first_model.get("nozzle_diameter")
    printer_spec = f"{model}@{nozzle or '0.4'}" if model else None
    presets = raw.get("presets") or {}
    filaments = raw.get("filaments") or []
    first_filament = filaments[0] if filaments and isinstance(filaments[0], str) else None

    return {
        "found": True,
        "conf_path": str(conf_file),
        "vendor": vendor,
        "model": model,
        "nozzle": nozzle,
        "printer_spec": printer_spec,
        "machine_preset": presets.get("machine") if isinstance(presets, dict) else None,
        "filament": first_filament,
    }


def build_config_record(
    *,
    workflow: str = "all",
    session_mode: str = "isolated",
    orca_bin: str | None = None,
    printer: str | None = None,
    vendor: str | None = None,
    filament: str | None = None,
    audience: str = "both",
    cad_enabled: bool | None = None,
) -> dict[str, Any]:
    """Validate and construct a normalized config dict."""
    if workflow not in WORKFLOW_PROFILES:
        raise ValueError(f"Unknown workflow {workflow!r}. Choose from: {', '.join(WORKFLOW_PROFILES)}")
    if session_mode not in SESSION_MODES:
        raise ValueError(f"Unknown session_mode {session_mode!r}. Choose from: {', '.join(SESSION_MODES)}")
    if audience not in AUDIENCE_MODES:
        raise ValueError(f"Unknown audience {audience!r}. Choose from: {', '.join(AUDIENCE_MODES)}")

    wf = WORKFLOW_PROFILES[workflow]
    resolved_cad = wf["cad_enabled"] if cad_enabled is None else bool(cad_enabled)

    return {
        "schema_version": CONFIG_SCHEMA_VERSION,
        "workflow": workflow,
        "recommended_groups": list(wf["recommended_groups"]),
        "recommended_commands": list(wf["recommended_commands"]),
        "session_mode": session_mode,
        "cad_enabled": resolved_cad,
        "orca_bin": str(Path(orca_bin).expanduser()) if orca_bin else None,
        "printer": printer.strip() if printer and printer.strip() else None,
        "vendor": vendor.strip() if vendor and vendor.strip() else None,
        "filament": filament.strip() if filament and filament.strip() else None,
        "audience": audience,
        "default_json": audience == "agent",
    }
