"""OrcaSlicer single-instance MCP session lifecycle for macOS, Linux, and Windows."""

from __future__ import annotations

import base64
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from orca_cli.mcp_client import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    McpError,
    OrcaMcpClient,
    default_orca_datadir,
    read_discovery_file,
)

SESSION_CONFIG_PATH = Path(
    os.environ.get("ORCA_CLI_SESSION", Path.home() / ".config" / "orca-cli" / "session.json")
)
WINDOW_SIZE = (1600, 900)
STOP_TIMEOUT_S = 30

# Startup prompts that an unattended session auto-answers via `dialog_answer`.
STARTUP_PROMPTS: tuple[tuple[str, str, str], ...] = (
    ("system certificate", "yes", "Accepted system SSL certificate store prompt"),
    ("Previously unsaved items", "no", "Declined restoring previously unsaved items"),
)


@dataclass(frozen=True)
class PrinterSeed:
    vendor: str
    model: str
    nozzle: str
    filament: str
    preset: str


DEFAULT_PRINTER = PrinterSeed(
    vendor="Custom",
    model="Generic Klipper Printer",
    nozzle="0.4",
    filament="Generic PLA @System",
    preset="MyKlipper 0.4 nozzle",
)


def candidate_binary_paths(explicit: str | None = None) -> list[Path]:
    """Return prioritized OrcaSlicer executable candidate paths."""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env_bin = os.environ.get("ORCA_BIN")
    if env_bin:
        candidates.append(Path(env_bin).expanduser())

    if sys.platform == "darwin":
        candidates.extend(
            [
                Path("/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer"),
                Path.home() / "Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer",
            ]
        )
        # Local repo build paths (arm64/x86_64/universal/plain build)
        machine = platform.machine()
        arches = sorted(("arm64", "x86_64"), key=lambda a: a != machine) + ["universal"]
        repo_roots = [
            Path.home() / "Projects" / "OrcaSlicer",
        ]
        seen_roots: set[Path] = set()
        for repo in repo_roots:
            if repo in seen_roots:
                continue
            seen_roots.add(repo)
            for tree in [repo / "build" / a for a in arches] + [repo / "build"]:
                candidates.append(tree / "src/Release/OrcaSlicer.app/Contents/MacOS/OrcaSlicer")
                candidates.append(tree / "OrcaSlicer/OrcaSlicer.app/Contents/MacOS/OrcaSlicer")
    elif sys.platform == "win32":
        prog_files = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        local_app = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        candidates.extend(
            [
                prog_files / "OrcaSlicer" / "orca-slicer.exe",
                local_app / "Programs" / "OrcaSlicer" / "orca-slicer.exe",
            ]
        )
    else:
        # Linux standard locations, AppImages, and local repo builds
        candidates.extend(
            [
                Path("/usr/bin/orca-slicer"),
                Path("/usr/local/bin/orca-slicer"),
                Path("/opt/OrcaSlicer/orca-slicer"),
                Path("/opt/OrcaSlicer/bin/orca-slicer"),
                Path.home() / ".local" / "bin" / "orca-slicer",
            ]
        )
        apps_dir = Path.home() / "Applications"
        if apps_dir.is_dir():
            for appimg in sorted(apps_dir.glob("OrcaSlicer*.AppImage"), reverse=True):
                candidates.append(appimg)
        for repo in [Path.home() / "Projects" / "OrcaSlicer"]:
            candidates.append(repo / "build/src/Release/orca-slicer")
            candidates.append(repo / "build/package/bin/orca-slicer")

    for name in ("orca-slicer", "OrcaSlicer", "orca-slicer.exe"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))

    return candidates


def find_orca_binary(explicit: str | None = None) -> Path | None:
    """Locate the first existing OrcaSlicer binary."""
    for p in candidate_binary_paths(explicit):
        if p.is_file() and os.access(p, os.X_OK):
            return p.resolve()
    return None


def find_profiles_dir(binary: Path | None = None) -> Path | None:
    """Locate OrcaSlicer's bundled `resources/profiles` directory."""
    search: list[Path] = []
    if binary:
        if sys.platform == "darwin":
            # .../OrcaSlicer.app/Contents/MacOS/OrcaSlicer -> Contents/Resources/profiles
            search.append(binary.parent.parent / "Resources" / "profiles")
        search.append(binary.parent.parent / "resources" / "profiles")
        search.append(binary.parent / "resources" / "profiles")
        search.append(binary.parent.parent / "share" / "OrcaSlicer" / "profiles")
    if sys.platform == "darwin":
        search.extend(
            [
                Path("/Applications/OrcaSlicer.app/Contents/Resources/profiles"),
                Path.home() / "Applications/OrcaSlicer.app/Contents/Resources/profiles",
            ]
        )
    elif sys.platform == "win32":
        prog_files = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        search.append(prog_files / "OrcaSlicer" / "resources" / "profiles")
    else:
        search.extend(
            [
                Path("/usr/share/OrcaSlicer/profiles"),
                Path("/usr/local/share/OrcaSlicer/profiles"),
                Path("/opt/OrcaSlicer/resources/profiles"),
            ]
        )
    search.append(Path.home() / "Projects" / "OrcaSlicer" / "resources" / "profiles")
    for path in search:
        if path.is_dir():
            return path
    return None


def resolve_printer_seed(
    printer_spec: str | None = None,
    vendor: str = "Custom",
    filament: str | None = None,
    profiles_dir: Path | None = None,
) -> PrinterSeed:
    """Resolve `--printer '<model>@<nozzle>'` (e.g. 'Voron 2.4 350@0.4') into a `PrinterSeed`."""
    if not printer_spec:
        return PrinterSeed(
            vendor=DEFAULT_PRINTER.vendor,
            model=DEFAULT_PRINTER.model,
            nozzle=DEFAULT_PRINTER.nozzle,
            filament=filament or DEFAULT_PRINTER.filament,
            preset=DEFAULT_PRINTER.preset,
        )

    model, _, nozzle = printer_spec.partition("@")
    model = model.strip()
    nozzle = (nozzle or "0.4").strip()

    if profiles_dir and (profiles_dir / f"{vendor}.json").is_file():
        try:
            index = json.loads((profiles_dir / f"{vendor}.json").read_text(encoding="utf-8"))
            found_models = [m for m in index.get("machine_model_list", []) if m.get("name") == model]
            defaults: list[str] = []
            if found_models:
                m_doc = json.loads((profiles_dir / vendor / found_models[0]["sub_path"]).read_text(encoding="utf-8"))
                defaults = [f for f in m_doc.get("default_materials", "").split(";") if f]
            for item in index.get("machine_list", []):
                preset = json.loads((profiles_dir / vendor / item["sub_path"]).read_text(encoding="utf-8"))
                diam = preset.get("printer_variant") or (preset.get("nozzle_diameter") or [None])[0]
                if (
                    preset.get("instantiation") == "true"
                    and preset.get("printer_model") == model
                    and str(diam) == nozzle
                ):
                    return PrinterSeed(
                        vendor=vendor,
                        model=model,
                        nozzle=nozzle,
                        filament=filament or (defaults[0] if defaults else "Generic PLA @System"),
                        preset=preset["name"],
                    )
        except (OSError, json.JSONDecodeError, KeyError, TypeError):
            pass

    # Fallback when profile JSON isn't present locally (e.g. non-standard build layout or custom model)
    default_fil = filament or (f"Bambu PLA Basic @{vendor} {model.split()[-1]}" if vendor == "BBL" else "Generic PLA @System")
    return PrinterSeed(
        vendor=vendor,
        model=model,
        nozzle=nozzle,
        filament=default_fil,
        preset=f"{model} {nozzle} nozzle",
    )


def work_area_origin() -> tuple[int, int]:
    """Return top-left corner of the main display's visible work area (macOS AppKit)."""
    if sys.platform != "darwin":
        return 0, 0
    script = (
        'ObjC.import("AppKit"); '
        "var s = $.NSScreen.screens.objectAtIndex(0), f = s.frame, v = s.visibleFrame; "
        "JSON.stringify([v.origin.x - f.origin.x, f.origin.y + f.size.height - v.origin.y - v.size.height])"
    )
    try:
        out = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", script],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout
        x, y = json.loads(out)
        return round(x), round(y)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return 0, 0


def seed_datadir(datadir: str | Path, printer: PrinterSeed) -> bool:
    """Seed an isolated datadir's `OrcaSlicer.conf` so OrcaSlicer starts cleanly without prompts.

    Sets `use_encrypted_token_file: true` to prevent macOS keychain prompts, skips the setup
    wizard, disables update checks and daily tips, and places the window inside the work area.
    Returns True if created, False if `OrcaSlicer.conf` already existed.
    """
    dd = Path(datadir)
    dd.mkdir(parents=True, exist_ok=True)
    conf_path = dd / "OrcaSlicer.conf"
    if conf_path.exists():
        return False

    x, y = work_area_origin()
    width, height = WINDOW_SIZE
    conf_data = {
        "firstguide": {"finish": True},
        "models": [
            {
                "model": printer.model,
                "nozzle_diameter": printer.nozzle,
                "vendor": printer.vendor,
            }
        ],
        "filaments": [printer.filament],
        "presets": {"machine": printer.preset},
        "app": {
            "check_for_updates": False,
            "show_daily_tips": False,
            "use_encrypted_token_file": True,
            "window_mainframe": f"{x}; {y}; {width}; {height}; 0",
        },
    }
    conf_path.write_text(json.dumps(conf_data, indent=2) + "\n", encoding="utf-8")
    return True


def save_session(data: dict[str, Any], path: Path | None = None) -> Path:
    """Persist session JSON with strict `0600` permissions (contains local bearer token)."""
    target = path or SESSION_CONFIG_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)
    os.chmod(target, 0o600)
    return target


def load_session(path: Path | None = None) -> dict[str, Any] | None:
    """Load persisted session metadata if present."""
    target = path or SESSION_CONFIG_PATH
    if not target.is_file():
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def remove_session(path: Path | None = None) -> None:
    target = path or SESSION_CONFIG_PATH
    target.unlink(missing_ok=True)


def is_pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def stop_process_group(pid: int, timeout: float = STOP_TIMEOUT_S) -> bool:
    """Send SIGTERM to process group, wait up to `timeout` s, then SIGKILL if still alive."""
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return True

    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            pass
        if not is_pid_alive(pid):
            return True
        time.sleep(0.1)

    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return not is_pid_alive(pid)


def answer_startup_prompts(client: OrcaMcpClient) -> list[str]:
    """Auto-answer known startup dialogs (SSL cert store, unsaved restore)."""
    answered: list[str] = []
    try:
        dialogs = client.call("app_state", wait=False).get("dialogs") or []
    except (McpError, OSError):
        return answered
    for dialog in dialogs:
        msg = dialog.get("message") or ""
        for phrase, button, note in STARTUP_PROMPTS:
            if phrase in msg:
                try:
                    client.call(
                        "dialog_answer",
                        {"dialog": {"title": dialog.get("title", "")}, "button": button},
                        wait=False,
                    )
                    answered.append(note)
                except (McpError, OSError):
                    return answered
    return answered


def wait_until_ready(client: OrcaMcpClient, timeout: float = 120.0) -> tuple[bool, list[str]]:
    """Wait until `app_wait {for: "ready"}` succeeds, auto-answering startup dialogs."""
    deadline = time.time() + timeout
    notes: list[str] = []
    while time.time() < deadline:
        try:
            res = client.call("app_wait", {"for": "ready", "timeout_s": 2}, timeout=10, wait=False)
            ready = bool(res.get("satisfied"))
        except (McpError, OSError):
            time.sleep(0.5)
            continue
        answered = answer_startup_prompts(client)
        notes.extend(answered)
        if ready and not answered:
            return True, notes
    return False, notes


def attach_session(
    *,
    datadir: str | Path | None = None,
    port: int | None = None,
    token: str | None = None,
    timeout: float = 30.0,
    session_path: Path | None = None,
) -> dict[str, Any]:
    """Attach to an already-running OrcaSlicer `--mcp` server via discovery file or explicit port/token."""
    discovered_path: str | None = None
    resolved_datadir = str(Path(datadir).expanduser().resolve()) if datadir else str(default_orca_datadir())

    if port is None:
        info = read_discovery_file(resolved_datadir)
        port = int(info["port"])
        token = token if token is not None else info["token"]
        discovered_path = info["path"]
    else:
        token = token or os.environ.get("ORCA_MCP_TOKEN", "")

    client = OrcaMcpClient(port=port, token=token or "", timeout=timeout)
    client.ping(timeout=min(10.0, timeout))
    state = client.call("app_state", wait=False)

    record = {
        "attached": True,
        "host": DEFAULT_HOST,
        "port": port,
        "token": token or "",
        "pid": None,
        "datadir": resolved_datadir,
        "discovery_file": discovered_path,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    save_session(record, path=session_path)
    return {
        "attached": True,
        "url": client.url,
        "port": port,
        "datadir": resolved_datadir,
        "session_file": str(session_path or SESSION_CONFIG_PATH),
        "app_state": state,
    }


def start_session(
    *,
    binary: str | None = None,
    datadir: str | None = None,
    user_profile: bool = False,
    attach: bool = False,
    port: int = DEFAULT_PORT,
    token: str | None = None,
    printer: str | None = None,
    vendor: str = "Custom",
    filament: str | None = None,
    cad: bool = False,
    unrestricted_scripts: bool = False,
    timeout: float = 120.0,
    extra_args: list[str] | None = None,
    session_path: Path | None = None,
) -> dict[str, Any]:
    """Start (or attach to) an OrcaSlicer MCP session and wait until ready."""
    if attach:
        return attach_session(
            datadir=datadir,
            port=port if port != DEFAULT_PORT else None,
            token=token,
            timeout=timeout,
            session_path=session_path,
        )

    exe = find_orca_binary(binary)
    if not exe:
        raise RuntimeError(
            "OrcaSlicer binary not found. Install OrcaSlicer 2.6+ Nightly, "
            "run `orca-cli init`, set ORCA_BIN, or pass --bin <path>."
        )

    existing = load_session(session_path)
    if existing and not existing.get("attached") and is_pid_alive(existing.get("pid")):
        # Check if already healthy
        try:
            c = OrcaMcpClient(port=existing["port"], token=existing.get("token", ""), timeout=5.0)
            c.ping(timeout=3.0)
            return {
                "already_running": True,
                "url": c.url,
                "port": existing["port"],
                "pid": existing.get("pid"),
                "datadir": existing.get("datadir"),
                "session_file": str(session_path or SESSION_CONFIG_PATH),
            }
        except Exception:
            pass

    ephemeral_token = (
        token
        or os.environ.get("ORCA_MCP_TOKEN")
        or base64.b16encode(os.urandom(32)).decode("ascii").lower()
    )

    if user_profile:
        target_datadir = default_orca_datadir(str(exe))
        seeded = False
    elif datadir:
        target_datadir = Path(datadir).expanduser().resolve()
        profiles = find_profiles_dir(exe)
        seed = resolve_printer_seed(printer, vendor=vendor, filament=filament, profiles_dir=profiles)
        seeded = seed_datadir(target_datadir, seed)
    else:
        target_datadir = Path(tempfile.mkdtemp(prefix="orca-cli-datadir-"))
        profiles = find_profiles_dir(exe)
        seed = resolve_printer_seed(printer, vendor=vendor, filament=filament, profiles_dir=profiles)
        seeded = seed_datadir(target_datadir, seed)

    env = dict(os.environ, ORCA_MCP_TOKEN=ephemeral_token)
    if sys.platform.startswith("linux"):
        for bundle in ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt"):
            if os.path.exists(bundle):
                env.setdefault("SSL_CERT_FILE", bundle)
                break

    flags: list[str] = ["--datadir", str(target_datadir), "--mcp", "--mcp-port", str(port)]
    if cad:
        flags.append("--cad")
    if unrestricted_scripts:
        flags.append("--unrestricted-scripts")
    if extra_args:
        flags.extend(extra_args)

    log_path = target_datadir / "mcp-launch.log"
    target_datadir.mkdir(parents=True, exist_ok=True)
    log_fh = open(log_path, "w", encoding="utf-8")
    try:
        proc = subprocess.Popen(
            [str(exe), *flags],
            env=env,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    finally:
        log_fh.close()

    record = {
        "attached": False,
        "host": DEFAULT_HOST,
        "port": int(port),
        "token": ephemeral_token,
        "pid": proc.pid,
        "binary": str(exe),
        "datadir": str(target_datadir),
        "user_profile": user_profile,
        "cad": cad,
        "unrestricted_scripts": unrestricted_scripts,
        "log_file": str(log_path),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    save_session(record, path=session_path)

    client = OrcaMcpClient(port=port, token=ephemeral_token, timeout=timeout)
    ready, prompt_notes = wait_until_ready(client, timeout=timeout)
    if not ready:
        raise RuntimeError(
            f"OrcaSlicer (pid {proc.pid}) did not become ready within {timeout:.0f}s. See {log_path}"
        )

    state = client.call("app_state", wait=False)
    return {
        "already_running": False,
        "attached": False,
        "url": client.url,
        "port": int(port),
        "pid": proc.pid,
        "binary": str(exe),
        "datadir": str(target_datadir),
        "seeded": seeded,
        "cad": cad,
        "prompt_notes": prompt_notes,
        "log_file": str(log_path),
        "session_file": str(session_path or SESSION_CONFIG_PATH),
        "app_state": state,
    }


def session_status(
    *,
    port: int | None = None,
    token: str | None = None,
    datadir: str | None = None,
    timeout: float = 10.0,
    session_path: Path | None = None,
) -> dict[str, Any]:
    """Inspect active session status (PID, MCP ping, app_state)."""
    sess = load_session(session_path)
    eff_port = port or (sess.get("port") if sess else None)
    eff_token = token if token is not None else (sess.get("token", "") if sess else os.environ.get("ORCA_MCP_TOKEN", ""))

    if eff_port is None and datadir:
        try:
            info = read_discovery_file(datadir)
            eff_port = info["port"]
            eff_token = info["token"]
        except McpError:
            pass

    if eff_port is None:
        return {
            "active": False,
            "reachable": False,
            "session_file": str(session_path or SESSION_CONFIG_PATH),
            "message": "No active orca-cli session.",
        }

    pid = sess.get("pid") if sess else None
    pid_alive = is_pid_alive(pid) if pid else None
    client = OrcaMcpClient(port=eff_port, token=eff_token or "", timeout=timeout)
    reachable = False
    state: dict[str, Any] | None = None
    error: str | None = None
    try:
        client.ping(timeout=min(5.0, timeout))
        reachable = True
        state = client.call("app_state", timeout=min(10.0, timeout), wait=False)
    except Exception as exc:
        error = str(exc)

    return {
        "active": bool(sess is not None),
        "reachable": reachable,
        "attached": bool(sess.get("attached")) if sess else False,
        "url": client.url,
        "port": eff_port,
        "pid": pid,
        "pid_alive": pid_alive,
        "datadir": (sess or {}).get("datadir"),
        "binary": (sess or {}).get("binary"),
        "cad": (sess or {}).get("cad"),
        "session_file": str(session_path or SESSION_CONFIG_PATH),
        "app_state": state,
        "error": error,
    }


def stop_session(*, force: bool = False, session_path: Path | None = None) -> dict[str, Any]:
    """Stop the managed OrcaSlicer instance (or detach from an attached instance)."""
    sess = load_session(session_path)
    if not sess:
        return {"stopped": False, "message": "No active session to stop."}

    pid = sess.get("pid")
    attached = bool(sess.get("attached"))
    stopped_proc = False

    if attached and not force:
        remove_session(session_path)
        return {
            "stopped": True,
            "detached": True,
            "message": "Detached from external OrcaSlicer MCP session (process left running).",
        }

    if pid:
        stopped_proc = stop_process_group(int(pid))
    remove_session(session_path)
    return {
        "stopped": True,
        "detached": False,
        "pid": pid,
        "process_exited": stopped_proc,
        "datadir": sess.get("datadir"),
    }


def resolve_client(
    *,
    port: int | None = None,
    token: str | None = None,
    datadir: str | None = None,
    timeout: float = 120.0,
    session_path: Path | None = None,
) -> OrcaMcpClient:
    """Resolve an `OrcaMcpClient` from explicit flags, saved session, or discovery file."""
    if port is not None:
        tok = token if token is not None else os.environ.get("ORCA_MCP_TOKEN", "")
        if not tok:
            sess = load_session(session_path)
            if sess and sess.get("port") == port:
                tok = sess.get("token", "")
        return OrcaMcpClient(port=port, token=tok, timeout=timeout)

    if datadir:
        return OrcaMcpClient.from_datadir(datadir=datadir, timeout=timeout, verify_ping=False)

    sess = load_session(session_path)
    if sess:
        return OrcaMcpClient(
            port=int(sess["port"]),
            token=token if token is not None else str(sess.get("token", "")),
            host=str(sess.get("host", DEFAULT_HOST)),
            timeout=timeout,
        )

    # Last chance: check OrcaSlicer's default user datadir discovery file
    try:
        return OrcaMcpClient.from_datadir(timeout=timeout, verify_ping=False)
    except McpError:
        raise McpError(
            "No active OrcaSlicer MCP session found. Run `orca-cli session start` "
            "(or `orca-cli session start --attach` if OrcaSlicer is already running with --mcp)."
        ) from None
