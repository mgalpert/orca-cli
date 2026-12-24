"""Strictly read-only Bambu Lab H2C integration via `bambu-pp-cli`.

SAFETY INVARIANTS:
- ONLY read-only `bambu-pp-cli` subcommands (`printer raw`, `printer status`, `ams active`,
  `ams runway`) may ever be invoked here.
- NEVER print, log, return, or embed `BAMBU_ACCESS_CODE` or raw environment secrets.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

BAMBU_ENV_FILE = Path(
    os.environ.get("BAMBU_PP_ENV_FILE", Path.home() / ".config" / "bambu-pp-cli" / "env")
)

# Allowlist of strictly read-only bambu-pp-cli subcommand prefixes.
_READ_ONLY_ALLOWED: tuple[tuple[str, ...], ...] = (
    ("printer", "raw"),
    ("printer", "status"),
    ("ams", "active"),
    ("ams", "runway"),
    ("agent-context",),
    ("version",),
)

_SENSITIVE_SUBSTRINGS = ("BAMBU_ACCESS_CODE", "access_code", "password", "token")


def find_bambu_pp_cli() -> str | None:
    """Locate `bambu-pp-cli` on PATH or `~/.local/bin`."""
    found = shutil.which("bambu-pp-cli")
    if found:
        return found
    local_bin = Path.home() / ".local" / "bin" / "bambu-pp-cli"
    if local_bin.is_file() and os.access(local_bin, os.X_OK):
        return str(local_bin)
    return None


def _redact_error(text: str) -> str:
    """Ensure stderr/error messages never leak credential values."""
    secret = os.environ.get("BAMBU_ACCESS_CODE")
    cleaned = text.strip()
    if secret and len(secret) >= 4:
        cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def run_bambu_readonly(args: list[str], timeout: float = 20.0) -> tuple[dict[str, Any] | None, str | None]:
    """Execute a strictly allowlisted read-only `bambu-pp-cli` command and return parsed JSON."""
    if not any(tuple(args[: len(prefix)]) == prefix for prefix in _READ_ONLY_ALLOWED):
        raise ValueError(f"Refused non-read-only bambu-pp-cli command: {args}")

    cli = find_bambu_pp_cli()
    if not cli:
        return None, "bambu-pp-cli not found on PATH or ~/.local/bin"

    cmd_parts = [shlex.quote(cli)] + [shlex.quote(a) for a in args]
    if "--agent" not in args and args[0] not in ("agent-context", "version"):
        cmd_parts.append("--agent")

    # Quietly source the local env file inside a subshell if present; never echo env vars.
    if BAMBU_ENV_FILE.is_file():
        shell_cmd = (
            f"set -a && source {shlex.quote(str(BAMBU_ENV_FILE))} >/dev/null 2>&1 && set +a && "
            + " ".join(cmd_parts)
        )
        proc = subprocess.run(
            ["/bin/zsh", "-c", shell_cmd],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    else:
        proc = subprocess.run(
            [cli, *args, *([] if ("--agent" in args or args[0] in ("agent-context", "version")) else ["--agent"])],
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    if proc.returncode != 0:
        err = _redact_error(proc.stderr or proc.stdout or f"bambu-pp-cli exited with {proc.returncode}")
        return None, err

    try:
        return json.loads(proc.stdout), None
    except json.JSONDecodeError as exc:
        return None, f"Invalid JSON from bambu-pp-cli: {exc}"


def extract_print_payload(raw_envelope: dict[str, Any]) -> dict[str, Any]:
    """Unwrap `bambu-pp-cli printer raw --agent` envelope into the inner `print` telemetry dict."""
    res = raw_envelope.get("results", raw_envelope)
    if isinstance(res, dict) and "raw" in res:
        res = res["raw"]
    if isinstance(res, dict) and "print" in res and isinstance(res["print"], dict):
        return res["print"]
    return res if isinstance(res, dict) else {}


def parse_nozzles(print_obj: dict[str, Any]) -> dict[str, Any]:
    """Summarize docked H2C Vortek nozzles (0.4mm HS01 Standard vs HH01 High-Flow, etc.)."""
    nozzle_info = (print_obj.get("device") or {}).get("nozzle", {}).get("info") or []
    parsed: list[dict[str, Any]] = []
    std_04 = []
    hf_04 = []
    for n in nozzle_info:
        if not isinstance(n, dict):
            continue
        item = {
            "id": n.get("id"),
            "diameter": n.get("diameter"),
            "type": n.get("type"),
            "fila_id": n.get("fila_id") or None,
            "color": _normalize_hex(n.get("color_m")),
            "wear": n.get("wear"),
        }
        parsed.append(item)
        if item["diameter"] == 0.4 and item["type"] == "HS01":
            std_04.append(item)
        elif item["diameter"] == 0.4 and item["type"] == "HH01":
            hf_04.append(item)
    return {
        "total": len(parsed),
        "standard_04_hs01_count": len(std_04),
        "high_flow_04_hh01_count": len(hf_04),
        "nozzles": parsed,
    }


def _normalize_hex(color: str | None) -> str | None:
    if not color:
        return None
    s = str(color).strip().lstrip("#").upper()
    if len(s) == 8:
        if s == "00000000":
            return None
        s = s[:6]
    if len(s) == 6:
        return f"#{s}"
    return f"#{s}" if s else None


def parse_ams_units(print_obj: dict[str, Any]) -> dict[str, Any]:
    """Parse AMS units and trays with color hex, material, remaining %, and estimated grams."""
    ams_root = print_obj.get("ams") or {}
    units_raw = ams_root.get("ams") or []
    units: list[dict[str, Any]] = []
    flat_trays: list[dict[str, Any]] = []

    for u in units_raw:
        if not isinstance(u, dict):
            continue
        uid = str(u.get("id", "?"))
        trays_out = []
        for t in u.get("tray") or []:
            if not isinstance(t, dict):
                continue
            tid = str(t.get("id", "?"))
            tray_type = t.get("tray_type") or ""
            color_hex = _normalize_hex(t.get("tray_color"))
            remain_pct = t.get("remain")
            try:
                remain_pct_num = int(remain_pct) if remain_pct is not None and int(remain_pct) >= 0 else None
            except (ValueError, TypeError):
                remain_pct_num = None
            try:
                spool_wt_g = float(t.get("tray_weight") or 1000)
            except (ValueError, TypeError):
                spool_wt_g = 1000.0
            est_g = round(spool_wt_g * (remain_pct_num / 100.0), 1) if remain_pct_num is not None else None
            slot_label = f"AMS{int(uid) + 1}-{chr(ord('A') + int(tid))}" if uid.isdigit() and tid.isdigit() else f"AMS{uid}-{tid}"
            rec = {
                "unit_id": uid,
                "tray_id": tid,
                "slot": slot_label,
                "loaded": bool(tray_type),
                "type": tray_type or None,
                "sub_brand": t.get("tray_sub_brands") or None,
                "color": color_hex,
                "remain_percent": remain_pct_num,
                "spool_weight_g": spool_wt_g,
                "estimated_remaining_g": est_g,
                "nozzle_temp_min": t.get("nozzle_temp_min"),
                "nozzle_temp_max": t.get("nozzle_temp_max"),
            }
            trays_out.append(rec)
            if rec["loaded"]:
                flat_trays.append(rec)
        units.append(
            {
                "id": uid,
                "temperature_c": u.get("temp"),
                "humidity_index": u.get("humidity"),
                "humidity_raw_percent": u.get("humidity_raw"),
                "trays": trays_out,
            }
        )

    return {
        "units_count": len(units),
        "loaded_trays_count": len(flat_trays),
        "units": units,
        "loaded_trays": flat_trays,
    }


def get_h2c_status(timeout: float = 20.0) -> tuple[dict[str, Any] | None, str | None]:
    """Fetch read-only live H2C status + docked nozzles + AMS summary."""
    raw_env, err = run_bambu_readonly(["printer", "raw"], timeout=timeout)
    if err or raw_env is None:
        return None, err or "Failed to query live H2C"

    p = extract_print_payload(raw_env)
    nozzles = parse_nozzles(p)
    ams = parse_ams_units(p)

    # Also grab clean status if available (optional enrichment)
    status_env, _ = run_bambu_readonly(["printer", "status"], timeout=min(10.0, timeout))
    status_res = (status_env or {}).get("results") or {}

    return (
        {
            "state": p.get("gcode_state") or status_res.get("state"),
            "print_error": p.get("print_error", 0),
            "job": status_res.get("job") or {
                "name": p.get("subtask_name"),
                "percent": p.get("mc_percent"),
                "remaining_minutes": p.get("mc_remaining_time"),
                "current_layer": p.get("layer_num"),
                "total_layers": p.get("total_layer_num"),
            },
            "temperatures": status_res.get("temperatures") or {
                "bed_temper": p.get("bed_temper"),
                "bed_target_temper": p.get("bed_target_temper"),
                "nozzle_temper": p.get("nozzle_temper"),
                "nozzle_target_temper": p.get("nozzle_target_temper"),
            },
            "nozzles": nozzles,
            "ams": ams,
            "read_only": True,
        },
        None,
    )


def get_h2c_ams(timeout: float = 20.0) -> tuple[dict[str, Any] | None, str | None]:
    """Fetch read-only H2C AMS unit/tray inventory and runway info."""
    raw_env, err = run_bambu_readonly(["printer", "raw"], timeout=timeout)
    if err or raw_env is None:
        return None, err or "Failed to query live H2C AMS"
    p = extract_print_payload(raw_env)
    ams = parse_ams_units(p)
    runway_env, runway_err = run_bambu_readonly(["ams", "runway"], timeout=min(10.0, timeout))
    ams["runway"] = (runway_env or {}).get("results") if not runway_err else None
    ams["read_only"] = True
    return ams, None


def format_h2c_status_human(status: dict[str, Any]) -> str:
    noz = status["nozzles"]
    ams = status["ams"]
    job = status.get("job") or {}
    lines = [
        f"=== Bambu Lab H2C Status (read-only) ===",
        f"State:    {status.get('state')} | print_error={status.get('print_error')}",
        f"Job:      {job.get('name') or '(none)'} ({job.get('percent')}% | layer {job.get('current_layer')}/{job.get('total_layers')})",
        f"Nozzles:  total={noz['total']} | 0.4mm HS01 (Std)={noz['standard_04_hs01_count']} | 0.4mm HH01 (HF)={noz['high_flow_04_hh01_count']}",
        f"AMS:      {ams['units_count']} unit(s), {ams['loaded_trays_count']} loaded tray(s)",
    ]
    for t in ams["loaded_trays"]:
        rem = f"{t['remain_percent']}% (~{t['estimated_remaining_g']}g)" if t["remain_percent"] is not None else "unknown%"
        lines.append(f"  {t['slot']:7s} {t['color'] or '???????'}  {t['sub_brand'] or t['type'] or '':12s} {rem}")
    return "\n".join(lines)
