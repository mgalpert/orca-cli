"""System diagnostics for `orca-cli doctor`."""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from orca_cli.catalog import load_catalog
from orca_cli.config import config_path, load_config
from orca_cli.session import (
    candidate_binary_paths,
    find_orca_binary,
    find_profiles_dir,
    session_status,
)


def check_macos_quarantine(app_path: Path) -> dict[str, Any]:
    """Check whether a macOS `.app` bundle has `com.apple.quarantine` set."""
    if sys.platform != "darwin":
        return {"applicable": False}
    bundle = app_path
    for parent in app_path.parents:
        if parent.suffix == ".app":
            bundle = parent
            break
    try:
        r = subprocess.run(
            ["xattr", "-p", "com.apple.quarantine", str(bundle)],
            capture_output=True,
            text=True,
            timeout=5,
        )
        quarantined = r.returncode == 0 and bool(r.stdout.strip())
        return {
            "applicable": True,
            "bundle": str(bundle),
            "quarantined": quarantined,
            "hint": (
                f"Run `xattr -dr com.apple.quarantine {bundle}` if blocked by macOS Gatekeeper."
                if quarantined
                else None
            ),
        }
    except OSError:
        return {"applicable": True, "quarantined": None}


def _check_macos_screen_recording() -> dict[str, Any]:
    if sys.platform != "darwin":
        return {"applicable": False}
    return {
        "applicable": True,
        "native_orca_screenshot_needs_permission": False,
        "note": (
            "OrcaSlicer's native MCP `window_screenshot` captures directly from the app window "
            "without requiring macOS Screen Recording permission."
        ),
    }


def _check_profiles(profiles_dir: Path | None) -> dict[str, Any]:
    """Inspect bundled OrcaSlicer vendor profiles (`.opc` archives or `.json` indexes)."""
    if not profiles_dir or not profiles_dir.is_dir():
        return {
            "found": False,
            "format": "none",
            "profiles_dir": None,
            "vendor_count": 0,
            "vendors": [],
        }

    opc_vendors = sorted(p.stem for p in profiles_dir.glob("*.opc") if p.is_file())
    json_vendors = sorted(
        p.stem
        for p in profiles_dir.glob("*.json")
        if p.is_file() and (profiles_dir / p.stem).is_dir()
    )
    all_vendors = sorted(set(opc_vendors) | set(json_vendors))
    if opc_vendors and json_vendors:
        fmt = "mixed"
    elif opc_vendors:
        fmt = "opc_archive"
    elif json_vendors:
        fmt = "json"
    else:
        fmt = "none"

    return {
        "found": bool(all_vendors),
        "format": fmt,
        "profiles_dir": str(profiles_dir),
        "vendor_count": len(all_vendors),
        "vendors": all_vendors,
    }


def _check_linux_flatpak() -> dict[str, Any]:
    if not sys.platform.startswith("linux"):
        return {"applicable": False}
    if not shutil.which("flatpak"):
        return {"applicable": True, "installed": False}
    try:
        r = subprocess.run(
            ["flatpak", "info", "io.github.softfever.OrcaSlicer"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return {"applicable": True, "installed": r.returncode == 0}
    except OSError:
        return {"applicable": True, "installed": False}


def run_doctor(
    *,
    explicit_bin: str | None = None,
    port: int | None = None,
    token: str | None = None,
    datadir: str | None = None,
) -> dict[str, Any]:
    """Run environment, config, OrcaSlicer binary, profile, and MCP health checks."""
    cfg = load_config()
    eff_bin = explicit_bin or (cfg.get("orca_bin") if cfg else None)
    orca_bin = find_orca_binary(eff_bin)
    profiles_dir = find_profiles_dir(orca_bin)
    profiles = _check_profiles(profiles_dir)
    mcp_stat = session_status(port=port, token=token, datadir=datadir, timeout=5.0)
    catalog_cmds, catalog_src = load_catalog()

    quarantine = (
        check_macos_quarantine(orca_bin)
        if orca_bin
        else {"applicable": sys.platform == "darwin", "quarantined": None}
    )
    screen_rec = _check_macos_screen_recording()
    flatpak = _check_linux_flatpak()

    warnings: list[str] = []
    if not cfg:
        warnings.append(
            "Not configured yet — run `orca-cli init` to set your workflow, printer, and session defaults."
        )
    if not orca_bin:
        if flatpak.get("installed"):
            warnings.append(
                "OrcaSlicer binary not found on PATH (Flatpak detected, which sandboxes --mcp). "
                "Install OrcaSlicer 2.6+ Nightly AppImage/binary or set ORCA_BIN. "
                "Offline commands (`inspect`, `tools`, `describe`, `qa`) still work."
            )
        else:
            warnings.append(
                "OrcaSlicer binary not found (install OrcaSlicer 2.6+ Nightly, set ORCA_BIN, or run `orca-cli init`). "
                "Offline commands (`inspect`, `tools`, `describe`, `qa`) still work."
            )
    if quarantine.get("quarantined"):
        warnings.append(quarantine["hint"] or "OrcaSlicer.app has macOS quarantine attribute set.")
    if not mcp_stat.get("reachable"):
        warnings.append("No live OrcaSlicer MCP server reachable right now (run `orca-cli session start` when ready).")

    return {
        "platform": {
            "os": sys.platform,
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "config": {
            "configured": cfg is not None,
            "path": str(config_path()),
            "workflow": cfg.get("workflow") if cfg else None,
            "session_mode": cfg.get("session_mode") if cfg else None,
            "printer": cfg.get("printer") if cfg else None,
            "cad_enabled": cfg.get("cad_enabled") if cfg else None,
            "default_json": cfg.get("default_json") if cfg else False,
        },
        "orcaslicer": {
            "found": orca_bin is not None,
            "binary": str(orca_bin) if orca_bin else None,
            "searched": [str(p) for p in candidate_binary_paths(eff_bin)[:6]],
            "quarantine": quarantine,
            "flatpak": flatpak,
        },
        "mcp_session": {
            "active": mcp_stat.get("active", False),
            "reachable": mcp_stat.get("reachable", False),
            "url": mcp_stat.get("url"),
            "pid": mcp_stat.get("pid"),
        },
        "catalog": {
            "command_count": len(catalog_cmds),
            "source": catalog_src,
        },
        "profiles": profiles,
        "macos_screen_recording": screen_rec,
        "warnings": warnings,
    }


def format_doctor_human(report: dict[str, Any]) -> str:
    orca = report["orcaslicer"]
    mcp = report["mcp_session"]
    cat = report["catalog"]
    prof = report["profiles"]
    cfg = report["config"]

    def mark(ok: bool) -> str:
        return "[OK]  " if ok else "[MISS]"

    cfg_status = (
        f"[OK]   Config:             workflow={cfg['workflow']}, session={cfg['session_mode']}"
        + (f", printer={cfg['printer']}" if cfg.get("printer") else "")
        if cfg["configured"]
        else "[INFO] Config:             not initialized (run `orca-cli init`)"
    )

    quar = orca.get("quarantine") or {}
    bin_line = orca["binary"] or "not found"
    if quar.get("quarantined"):
        bin_line += " [QUARANTINED]"

    prof_desc = (
        f"{prof['vendor_count']} vendor bundle(s) ({prof['profiles_dir']})"
        if prof["found"]
        else "not found"
    )

    lines = [
        "=== orca-cli doctor ===",
        cfg_status,
        f"{mark(orca['found'])} OrcaSlicer binary:   {bin_line}",
        f"{mark(prof['found'])} Vendor profiles:    {prof_desc}",
        f"{mark(mcp['reachable'])} Live MCP server:    {mcp['url'] if mcp['reachable'] else 'not running'}",
        f"[OK]   Command catalog:    {cat['command_count']} commands ({cat['source']})",
    ]
    return "\n".join(lines)
