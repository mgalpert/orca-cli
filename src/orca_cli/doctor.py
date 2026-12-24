"""System diagnostics for `orca-cli doctor`."""

from __future__ import annotations

import platform
import subprocess
import sys
from pathlib import Path
from typing import Any

from orca_cli.catalog import load_catalog
from orca_cli.h2c import find_bambu_pp_cli, run_bambu_readonly
from orca_cli.qa import BAMBU_STUDIO_BIN
from orca_cli.session import (
    candidate_binary_paths,
    find_orca_binary,
    find_profiles_dir,
    session_status,
)


def _check_macos_quarantine(app_path: Path) -> dict[str, Any]:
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
            "hint": f"Run `xattr -dr com.apple.quarantine {bundle}` if blocked by Gatekeeper." if quarantined else None,
        }
    except OSError:
        return {"applicable": True, "quarantined": None}


def _check_macos_screen_recording() -> dict[str, Any]:
    if sys.platform != "darwin":
        return {"applicable": False}
    # Non-intrusive check via Quartz/CoreGraphics preflight if pyobjc/swift isn't needed:
    # `tccutil` can't read TCC without FDA, so we note native OrcaSlicer `window_screenshot`
    # does NOT require macOS Screen Recording permission!
    return {
        "applicable": True,
        "native_orca_screenshot_needs_permission": False,
        "note": "OrcaSlicer's native MCP `window_screenshot` captures directly from the app window without requiring macOS Screen Recording permission.",
    }


def _check_h2c_profiles(profiles_dir: Path | None) -> dict[str, Any]:
    if not profiles_dir:
        return {"found": False, "profiles_dir": None, "h2c_profiles": [], "h2c_profile_count": 0}
    bbl_dir = profiles_dir / "BBL"
    matches: list[str] = []
    if bbl_dir.is_dir():
        for p in sorted(bbl_dir.rglob("*H2C*.json")):
            matches.append(str(p.relative_to(profiles_dir)))
    if matches:
        return {
            "found": True,
            "format": "json",
            "profiles_dir": str(profiles_dir),
            "h2c_profiles": matches[:20],
            "h2c_profile_count": len(matches),
        }
    # Installed macOS/Windows OrcaSlicer bundles pack vendor profiles in `.opc` (ZCRO) archives
    bbl_opc = profiles_dir / "BBL.opc"
    if bbl_opc.is_file():
        return {
            "found": True,
            "format": "opc_archive",
            "profiles_dir": str(profiles_dir),
            "h2c_profiles": ["BBL.opc (packed vendor bundle; includes Bambu Lab H2C)"],
            "h2c_profile_count": 1,
        }
    return {
        "found": False,
        "format": "none",
        "profiles_dir": str(profiles_dir),
        "h2c_profiles": [],
        "h2c_profile_count": 0,
    }


def run_doctor(
    *,
    explicit_bin: str | None = None,
    port: int | None = None,
    token: str | None = None,
    datadir: str | None = None,
) -> dict[str, Any]:
    """Run comprehensive environment, MCP, profile, and H2C health checks."""
    orca_bin = find_orca_binary(explicit_bin)
    profiles_dir = find_profiles_dir(orca_bin)
    h2c_prof = _check_h2c_profiles(profiles_dir)
    mcp_stat = session_status(port=port, token=token, datadir=datadir, timeout=5.0)
    bambu_cli = find_bambu_pp_cli()
    bambu_ok = False
    bambu_err = None
    if bambu_cli:
        data, err = run_bambu_readonly(["version"], timeout=5.0)
        if err is None:
            bambu_ok = True
        else:
            # `bambu-pp-cli version` may print plain text rather than JSON; treat exit 0 as ok
            proc = subprocess.run([bambu_cli, "version"], capture_output=True, text=True, timeout=5.0)
            bambu_ok = proc.returncode == 0
            if not bambu_ok:
                bambu_err = err

    catalog_cmds, catalog_src = load_catalog()
    bambu_studio_found = BAMBU_STUDIO_BIN.is_file()

    quarantine = _check_macos_quarantine(orca_bin) if orca_bin else {"applicable": sys.platform == "darwin", "quarantined": None}
    screen_rec = _check_macos_screen_recording()

    warnings: list[str] = []
    if not orca_bin:
        warnings.append(
            "OrcaSlicer binary not found (install OrcaSlicer Nightly at /Applications/OrcaSlicer.app or set ORCA_BIN). "
            "Offline commands (`inspect`, `tools`, `describe`, `qa` offline, `h2c`) still work."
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
        "orcaslicer": {
            "found": orca_bin is not None,
            "binary": str(orca_bin) if orca_bin else None,
            "searched": [str(p) for p in candidate_binary_paths(explicit_bin)[:6]],
            "quarantine": quarantine,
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
        "h2c_profiles": h2c_prof,
        "bambu_pp_cli": {
            "found": bambu_cli is not None,
            "path": bambu_cli,
            "healthy": bambu_ok,
            "error": bambu_err,
        },
        "bambu_studio": {
            "found": bambu_studio_found,
            "binary": str(BAMBU_STUDIO_BIN) if bambu_studio_found else None,
        },
        "macos_screen_recording": screen_rec,
        "warnings": warnings,
    }


def format_doctor_human(report: dict[str, Any]) -> str:
    orca = report["orcaslicer"]
    mcp = report["mcp_session"]
    cat = report["catalog"]
    h2c = report["h2c_profiles"]
    bpp = report["bambu_pp_cli"]
    bs = report["bambu_studio"]

    def mark(ok: bool) -> str:
        return "OK" if ok else "MISS"

    lines = [
        "=== orca-cli doctor ===",
        f"[{mark(orca['found'])}] OrcaSlicer binary:   {orca['binary'] or 'not found'}",
        f"[{mark(mcp['reachable'])}] Live MCP server:    {mcp['url'] if mcp['reachable'] else 'not running'}",
        f"[OK]   Command catalog:    {cat['command_count']} commands ({cat['source']})",
        f"[{mark(h2c['found'])}] H2C profiles:       {h2c['h2c_profile_count']} found ({h2c['profiles_dir'] or 'no profiles dir'})",
        f"[{mark(bpp['found'] and bpp['healthy'])}] bambu-pp-cli:       {bpp['path'] or 'not found'}",
        f"[{mark(bs['found'])}] Bambu Studio:       {bs['binary'] or 'not found'}",
    ]
    return "\n".join(lines)
