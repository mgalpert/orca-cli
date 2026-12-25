"""Main CLI entrypoint for `orca-cli`."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Sequence

from orca_cli import __version__
from orca_cli.catalog import (
    ASYNC_JOB_TOOLS,
    build_example_args,
    catalog_index,
    filter_catalog,
    load_catalog,
    merge_live_tools,
    save_catalog_cache,
    summarize_groups,
)
from orca_cli.config import (
    AUDIENCE_MODES,
    SESSION_MODES,
    WORKFLOW_PROFILES,
    config_path,
    load_config,
    reset_config,
)
from orca_cli.doctor import format_doctor_human, run_doctor
from orca_cli.inspect3mf import format_inspect_human, inspect_3mf
from orca_cli.mcp_client import DEFAULT_PORT, McpError
from orca_cli.onboarding import (
    format_onboarding_human,
    onboarding_questions,
    run_onboarding,
)
from orca_cli.output import EXIT_OK, EXIT_USAGE, emit
from orca_cli.qa import run_qa_gate
from orca_cli.session import (
    SESSION_CONFIG_PATH,
    load_session,
    resolve_client,
    session_status,
    start_session,
    stop_session,
)
from orca_cli.workflows import (
    capture_screenshot,
    parse_key_value_overrides,
    run_cad_plan,
    run_safe_send,
    run_slice_workflow,
)


def _add_global_flags(parser: argparse.ArgumentParser, *, suppress_defaults: bool = False) -> None:
    d_none = argparse.SUPPRESS if suppress_defaults else None
    parser.add_argument(
        "--agent",
        "--json",
        dest="json_mode",
        action="store_true",
        default=d_none,
        help="Emit structured machine-readable JSON envelope {ok, command, data, warnings, errors}.",
    )
    parser.add_argument(
        "--human",
        dest="json_mode",
        action="store_false",
        default=d_none,
        help="Force human-readable terminal output (overrides default_json in config).",
    )
    parser.add_argument("--port", type=int, default=d_none, help=f"OrcaSlicer MCP port (default: session or {DEFAULT_PORT}).")
    parser.add_argument("--token", default=d_none, help="OrcaSlicer MCP bearer token (overrides session/env).")
    parser.add_argument("--bin", dest="orca_bin", default=d_none, help="Explicit path to OrcaSlicer binary.")
    parser.add_argument("--datadir", default=d_none, help="OrcaSlicer datadir path.")
    parser.add_argument("--timeout", type=float, default=d_none, help="HTTP / readiness timeout in seconds.")


def build_parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="orca-cli",
        description="Agent-first CLI for OrcaSlicer Nightly's 242-command native MCP server, offline .3mf inspection, declarative parametric CAD, and pre-print QA.",
    )
    root.add_argument("--version", action="version", version=f"orca-cli {__version__}")
    _add_global_flags(root, suppress_defaults=False)

    # Parent carrying global flags so they work AFTER subcommands too!
    sub_global = argparse.ArgumentParser(add_help=False)
    _add_global_flags(sub_global, suppress_defaults=True)

    sub = root.add_subparsers(dest="command", required=True)

    # init / onboard
    p_init = sub.add_parser(
        "init",
        aliases=["onboard"],
        parents=[sub_global],
        help="Interactive setup wizard to configure workflow, OrcaSlicer path, session mode, and default printer.",
    )
    p_init.add_argument(
        "--questions",
        action="store_true",
        help="Output the structured onboarding questions and auto-detected host defaults without modifying config.",
    )
    p_init.add_argument(
        "--non-interactive",
        action="store_true",
        help="Apply provided flags and auto-detected defaults without interactive prompts.",
    )
    p_init.add_argument("--workflow", choices=tuple(WORKFLOW_PROFILES.keys()), help="Primary workflow focus.")
    p_init.add_argument("--session-mode", choices=tuple(SESSION_MODES.keys()), help="Default MCP session mode.")
    p_init.add_argument("--printer", help="Default printer & nozzle for isolated sessions (e.g. 'Voron 2.4 350@0.4').")
    p_init.add_argument("--vendor", help="Default printer vendor profile (e.g. Voron, Prusa, BBL, Creality, Custom).")
    p_init.add_argument("--filament", help="Default filament preset (e.g. 'Generic PLA').")
    p_init.add_argument("--audience", choices=tuple(AUDIENCE_MODES.keys()), help="Primary CLI user (human, agent, both).")
    cad_grp = p_init.add_mutually_exclusive_group()
    cad_grp.add_argument("--cad", dest="cad_enabled", action="store_true", default=None, help="Enable --cad by default on session start.")
    cad_grp.add_argument("--no-cad", dest="cad_enabled", action="store_false", help="Disable --cad by default on session start.")

    # config
    p_cfg = sub.add_parser("config", parents=[sub_global], help="Inspect or reset saved orca-cli onboarding configuration.")
    cfg_sub = p_cfg.add_subparsers(dest="config_action", required=True)
    cfg_sub.add_parser("show", parents=[sub_global], help="Show current saved configuration.")
    cfg_sub.add_parser("reset", parents=[sub_global], help="Remove saved configuration file.")

    # doctor
    sub.add_parser("doctor", parents=[sub_global], help="Check config, OrcaSlicer binary, vendor profiles, live MCP server, and command catalog.")

    # agent-context
    sub.add_parser("agent-context", parents=[sub_global], help="Emit compact JSON context describing orca-cli, config, active session, and command categories.")

    # session
    p_sess = sub.add_parser("session", parents=[sub_global], help="Manage OrcaSlicer MCP single-instance sessions.")
    sess_sub = p_sess.add_subparsers(dest="session_action", required=True)

    p_start = sess_sub.add_parser("start", parents=[sub_global], help="Start or attach to an OrcaSlicer MCP session.")
    mode_grp = p_start.add_mutually_exclusive_group()
    mode_grp.add_argument("--isolated", action="store_true", help="Force an isolated seeded datadir (overrides saved session_mode).")
    mode_grp.add_argument("--user-profile", action="store_true", help="Use user's real OrcaSlicer datadir instead of an isolated seeded datadir.")
    mode_grp.add_argument("--attach", action="store_true", help="Attach to an already-running OrcaSlicer --mcp instance via discovery file or --port.")
    sess_cad_grp = p_start.add_mutually_exclusive_group()
    sess_cad_grp.add_argument("--cad", dest="cad", action="store_true", default=None, help="Enable OrcaSlicer Design (CAD) tab commands.")
    sess_cad_grp.add_argument("--no-cad", dest="cad", action="store_false", help="Disable OrcaSlicer Design (CAD) tab commands.")
    p_start.add_argument("--unrestricted-scripts", action="store_true", help="Enable unrestricted Python scripts (script_run).")
    p_start.add_argument("--printer", help="Seed isolated datadir with '<model>@<nozzle>' (e.g. 'Voron 2.4 350@0.4').")
    p_start.add_argument("--vendor", help="Vendor name for --printer seeding (e.g. Voron, Prusa, BBL, Custom).")
    p_start.add_argument("--filament", help="Default filament preset for isolated datadir seeding.")
    p_start.add_argument("extra", nargs="*", help="Extra arguments forwarded to OrcaSlicer.")

    p_stop = sess_sub.add_parser("stop", parents=[sub_global], help="Stop managed OrcaSlicer session (or detach if attached).")
    p_stop.add_argument("--force", action="store_true", help="Force-kill even if session was attached.")

    sess_sub.add_parser("status", parents=[sub_global], help="Check active OrcaSlicer MCP session health.")

    # tools
    p_tools = sub.add_parser("tools", parents=[sub_global], help="List/search all 242 native OrcaSlicer MCP commands (live or offline).")
    p_tools.add_argument("--search", "-s", help="Substring search across tool name, title, and description.")
    p_tools.add_argument("--group", "-g", help="Filter by command group (e.g. Design, Plates, Objects, 'Presets and settings').")
    p_tools.add_argument("--recommended", action="store_true", help="Filter to command groups matching your configured workflow from `orca-cli init`.")
    p_tools.add_argument("--refresh", action="store_true", help="Refresh catalog from live MCP server and save to cache.")

    # describe
    p_desc = sub.add_parser("describe", parents=[sub_global], help="Show full schema, args, description, and example for any native OrcaSlicer command.")
    p_desc.add_argument("tool", help="Exact native command key (e.g. plate_slice, sketch_new, window_screenshot).")

    # call
    p_call = sub.add_parser("call", parents=[sub_global], help="Call any of the 242 native OrcaSlicer MCP commands directly.")
    p_call.add_argument("tool", help="Native OrcaSlicer command name.")
    p_call.add_argument("json_args", nargs="?", default="{}", help="JSON object of arguments (default: '{}').")
    wait_grp = p_call.add_mutually_exclusive_group()
    wait_grp.add_argument("--wait", dest="wait", action="store_true", default=None, help="Follow async job envelope via app_wait until complete.")
    wait_grp.add_argument("--no-wait", dest="wait", action="store_false", help="Return immediately even for known async jobs.")

    # inspect
    p_insp = sub.add_parser("inspect", parents=[sub_global], help="Pure-offline .3mf analyzer (plates, ETA, weight, settings, GUI-reset audit).")
    p_insp.add_argument("file", help="Path to .3mf file.")

    # slice
    p_slice = sub.add_parser("slice", parents=[sub_global], help="1-command end-to-end slicing workflow via live OrcaSlicer MCP.")
    p_slice.add_argument("file", help="Input .stl, .step, or .3mf file.")
    p_slice.add_argument("--auto-start", action="store_true", help="Automatically start an OrcaSlicer MCP session if none is active.")
    p_slice.add_argument("--printer", help="Machine preset name to select.")
    p_slice.add_argument("--process", help="Process preset name to select.")
    p_slice.add_argument("--filament", help="Filament preset name to select.")
    p_slice.add_argument("--filament-slot", type=int, default=1, help="1-based filament slot (default: 1).")
    p_slice.add_argument("--set", dest="overrides", action="append", default=[], metavar="KEY=VALUE", help="Override process setting (repeatable).")
    p_slice.add_argument("--orient", action="store_true", help="Run object_auto_orient before slicing.")
    p_slice.add_argument("--arrange", action="store_true", help="Run object_arrange before slicing.")
    p_slice.add_argument("--plate", default="current", help="Plate index (0-based), 'current', or 'all' (default: current).")
    p_slice.add_argument("--export-3mf", help="Export sliced .3mf to this path.")
    p_slice.add_argument("--export-gcode", help="Export G-code to this path.")
    p_slice.add_argument("--screenshot", help="Save native Preview screenshot PNG to this path.")

    # qa
    p_qa = sub.add_parser("qa", parents=[sub_global], help="Pre-print QA gate (offline .3mf inspect + optional OrcaSlicer Prepare/Preview screenshots).")
    p_qa.add_argument("file", help="Path to .3mf file.")
    p_qa.add_argument("--screenshot-dir", help="Open in OrcaSlicer MCP and capture Prepare/Preview screenshots + live plate_slice_stats.")

    # cad
    p_cad = sub.add_parser("cad", parents=[sub_global], help="Run a declarative multi-step parametric CAD plan over OrcaSlicer's Design commands.")
    p_cad.add_argument("plan", help="Path to JSON CAD plan file.")
    p_cad.add_argument("--export-step", help="Export resulting CAD body to STEP file.")
    p_cad.add_argument("--export-3mf", help="Commit to plate and export .3mf project.")
    p_cad.add_argument("--commit-to-plate", action="store_true", help="Commit CAD bodies to the slicer build plate.")
    p_cad.add_argument("--print-check", action="store_true", help="Run body_print_check after CAD steps.")
    p_cad.add_argument("--screenshot", help="Capture native screenshot PNG after CAD steps.")
    p_cad.add_argument("--dry-run", action="store_true", help="Validate CAD plan offline against the 242-command catalog without calling OrcaSlicer.")

    # screenshot
    p_shot = sub.add_parser("screenshot", parents=[sub_global], help="Capture native OrcaSlicer screenshot via window_screenshot.")
    p_shot.add_argument("out", help="Output .png path.")
    p_shot.add_argument("--target", default="main", choices=("main", "canvas", "dialog"), help="Capture target (default: main).")

    # send
    p_send = sub.add_parser("send", parents=[sub_global], help="Safe OrcaSlicer handoff: runs QA first, defaults to --dry-run, NEVER starts a physical print.")
    p_send.add_argument("file", help="Path to .3mf file.")
    dry_grp = p_send.add_mutually_exclusive_group()
    dry_grp.add_argument("--dry-run", dest="dry_run", action="store_true", default=True, help="Preview handoff plan without launching/sending (default).")
    dry_grp.add_argument("--no-dry-run", dest="dry_run", action="store_false", help="Open OrcaSlicer's Send dialog (requires --confirm).")
    p_send.add_argument("--confirm", action="store_true", help="Open OrcaSlicer Send dialog without clicking Print (used with --no-dry-run).")

    return root


def _resolve_json_mode(args: argparse.Namespace, cfg: dict[str, Any] | None) -> bool:
    if args.json_mode is not None:
        return bool(args.json_mode)
    return bool(cfg and cfg.get("default_json"))


def _cmd_init(args: argparse.Namespace, json_mode: bool) -> int:
    if args.questions:
        qdata = onboarding_questions(explicit_bin=args.orca_bin)
        lines = ["=== orca-cli onboarding questions ==="]
        for q in qdata["questions"]:
            lines.append(f"  - {q['id']} ({q['flag']}): {q['prompt']} [default={q['default']!r}]")
        return emit("init", ok=True, data=qdata, json_mode=json_mode, human_text="\n".join(lines))

    # Avoid hanging on stdin when invoked with --agent/--json, --non-interactive, or non-TTY stdin
    interactive = not args.non_interactive and not json_mode and sys.stdin.isatty()
    res = run_onboarding(
        interactive=interactive,
        workflow=args.workflow,
        session_mode=args.session_mode,
        orca_bin=args.orca_bin,
        printer=args.printer,
        vendor=args.vendor,
        filament=args.filament,
        audience=args.audience,
        cad_enabled=args.cad_enabled,
    )
    return emit(
        "init",
        ok=True,
        data=res,
        json_mode=json_mode,
        human_text=format_onboarding_human(res),
    )


def _cmd_config(args: argparse.Namespace, json_mode: bool) -> int:
    action = args.config_action
    if action == "show":
        cfg = load_config()
        data = {
            "configured": cfg is not None,
            "path": str(config_path()),
            "config": cfg,
        }
        if cfg is None:
            human = f"No config saved at {config_path()}. Run `orca-cli init` to configure defaults."
        else:
            human = f"Config ({config_path()}):\n{json.dumps(cfg, indent=2)}"
        return emit("config show", ok=True, data=data, json_mode=json_mode, human_text=human)

    if action == "reset":
        removed = reset_config()
        data = {"removed": removed, "path": str(config_path())}
        human = f"Removed {config_path()}." if removed else f"No config file existed at {config_path()}."
        return emit("config reset", ok=True, data=data, json_mode=json_mode, human_text=human)

    return EXIT_USAGE


def _cmd_agent_context(args: argparse.Namespace, json_mode: bool, cfg: dict[str, Any] | None) -> int:
    cmds, src = load_catalog()
    groups = summarize_groups(cmds)
    sess = load_session()
    data = {
        "schema_version": "2",
        "cli": {
            "name": "orca-cli",
            "version": __version__,
            "description": "Agent-first CLI for OrcaSlicer Nightly's 242-command native MCP server, offline .3mf inspection, declarative parametric CAD, and pre-print QA.",
            "json_flag": "--agent (alias: --json)",
            "envelope": {"ok": "bool", "command": "str", "data": "object", "warnings": "list[str]", "errors": "list[str]"},
            "exit_codes": {"0": "success", "1": "runtime_or_qa_failure", "2": "usage_error"},
        },
        "safety": {
            "physical_print_auto_start": False,
        },
        "config": {
            "configured": cfg is not None,
            "path": str(config_path()),
            "workflow": cfg.get("workflow") if cfg else None,
            "session_mode": cfg.get("session_mode") if cfg else None,
            "printer": cfg.get("printer") if cfg else None,
            "vendor": cfg.get("vendor") if cfg else None,
            "filament": cfg.get("filament") if cfg else None,
            "cad_enabled": cfg.get("cad_enabled") if cfg else None,
            "recommended_groups": cfg.get("recommended_groups") if cfg else None,
            "recommended_commands": cfg.get("recommended_commands") if cfg else None,
            "onboarding_hint": None if cfg else "Run `orca-cli init --questions --agent` to interview the user, then apply via `orca-cli init --non-interactive ...`.",
        },
        "session": {
            "session_file": str(SESSION_CONFIG_PATH),
            "configured": sess is not None,
            "port": sess.get("port") if sess else None,
            "attached": sess.get("attached") if sess else None,
            "pid": sess.get("pid") if sess else None,
        },
        "commands": [
            {"name": "init", "offline": True, "summary": "Interactive or --non-interactive setup wizard (or --questions for agent-led onboarding)."},
            {"name": "config", "subcommands": ["show", "reset"], "offline": True, "summary": "Show or reset saved user defaults."},
            {"name": "doctor", "offline": True, "summary": "Environment, config, OrcaSlicer binary, vendor profiles, and live MCP health checks."},
            {"name": "agent-context", "offline": True, "summary": "Compact capability, config, and session overview for AI agents."},
            {"name": "session", "subcommands": ["start", "stop", "status"], "summary": "Manage OrcaSlicer MCP lifecycle (isolated seeded datadir, --user-profile, --attach)."},
            {"name": "tools", "offline": True, "summary": "List/search all 242 OrcaSlicer MCP commands (live or bundled; supports --recommended)."},
            {"name": "describe", "offline": True, "summary": "Inspect full schema & example args for any native MCP command."},
            {"name": "call", "offline": False, "summary": "Call any native OrcaSlicer command with automatic unlisted tool_call routing and async job wait."},
            {"name": "inspect", "offline": True, "summary": "Fast offline .3mf analyzer (plates, ETA, weight, filament maps, bounding boxes, GUI-reset audit)."},
            {"name": "slice", "offline": False, "summary": "End-to-end slicing workflow (import/open -> presets -> overrides -> orient/arrange -> slice -> stats -> export -> screenshot)."},
            {"name": "qa", "offline": True, "summary": "Pre-print QA gate (offline .3mf inspect + optional --screenshot-dir live Prepare/Preview verification)."},
            {"name": "cad", "offline": False, "summary": "Declarative multi-step CAD runner over 102 Design commands (--dry-run validates offline)."},
            {"name": "screenshot", "offline": False, "summary": "Native OrcaSlicer screenshot via window_screenshot."},
            {"name": "send", "offline": True, "summary": "Safe OrcaSlicer handoff (QA-gated, defaults to --dry-run, never auto-starts a physical print)."},
        ],
        "mcp_catalog": {
            "source": src,
            "total_commands": len(cmds),
            "async_auto_wait_tools": sorted(ASYNC_JOB_TOOLS),
            "groups": groups,
        },
    }
    if json_mode:
        return emit("agent-context", ok=True, data=data, json_mode=True)
    print(json.dumps(data, indent=2))
    return EXIT_OK


def _cmd_doctor(args: argparse.Namespace, json_mode: bool) -> int:
    rep = run_doctor(
        explicit_bin=args.orca_bin,
        port=args.port,
        token=args.token,
        datadir=args.datadir,
    )
    return emit(
        "doctor",
        ok=True,
        data=rep,
        warnings=rep.get("warnings"),
        json_mode=json_mode,
        human_text=format_doctor_human(rep),
    )


def _cmd_session(args: argparse.Namespace, json_mode: bool, cfg: dict[str, Any] | None) -> int:
    action = args.session_action
    timeout = args.timeout if args.timeout is not None else 120.0
    if action == "start":
        saved_mode = (cfg or {}).get("session_mode") or "isolated"
        if args.isolated:
            eff_user_profile = False
            eff_attach = False
        elif args.user_profile:
            eff_user_profile = True
            eff_attach = False
        elif args.attach:
            eff_user_profile = False
            eff_attach = True
        else:
            eff_user_profile = saved_mode == "user-profile"
            eff_attach = saved_mode == "attach"

        eff_bin = args.orca_bin or (cfg.get("orca_bin") if cfg else None)
        eff_printer = args.printer if args.printer is not None else (cfg.get("printer") if cfg else None)
        eff_vendor = args.vendor or (cfg.get("vendor") if cfg else None) or "Custom"
        eff_filament = args.filament if args.filament is not None else (cfg.get("filament") if cfg else None)
        eff_cad = args.cad if args.cad is not None else bool((cfg or {}).get("cad_enabled", False))

        res = start_session(
            binary=eff_bin,
            datadir=args.datadir,
            user_profile=eff_user_profile,
            attach=eff_attach,
            port=args.port if args.port is not None else DEFAULT_PORT,
            token=args.token,
            printer=eff_printer,
            vendor=eff_vendor,
            filament=eff_filament,
            cad=eff_cad,
            unrestricted_scripts=args.unrestricted_scripts,
            timeout=timeout,
            extra_args=args.extra,
        )
        human = f"OrcaSlicer MCP session ready at {res['url']} (pid={res.get('pid')}, datadir={res.get('datadir')})"
        return emit("session start", ok=True, data=res, json_mode=json_mode, human_text=human)

    if action == "status":
        st = session_status(
            port=args.port,
            token=args.token,
            datadir=args.datadir,
            timeout=args.timeout if args.timeout is not None else 10.0,
        )
        ok = bool(st.get("reachable"))
        human = (
            f"Session active: {st['url']} (pid={st.get('pid')}, attached={st.get('attached')})"
            if ok
            else f"Session not reachable: {st.get('error') or st.get('message')}"
        )
        return emit("session status", ok=ok, data=st, json_mode=json_mode, human_text=human)

    if action == "stop":
        res = stop_session(force=args.force)
        human = res.get("message") or f"Stopped OrcaSlicer session (pid={res.get('pid')})."
        return emit("session stop", ok=True, data=res, json_mode=json_mode, human_text=human)

    return EXIT_USAGE


def _cmd_tools(args: argparse.Namespace, json_mode: bool, cfg: dict[str, Any] | None) -> int:
    cmds, src = load_catalog()
    warnings: list[str] = []

    if args.refresh:
        client = resolve_client(
            port=args.port,
            token=args.token,
            datadir=args.datadir,
            timeout=args.timeout or 30.0,
        )
        live = client.list_tools()
        cmds = merge_live_tools(cmds, live)
        cache_path = save_catalog_cache(cmds)
        src = f"live->cache:{cache_path}"

    filtered = filter_catalog(cmds, search=args.search, group=args.group)
    if args.recommended:
        rec_groups = (cfg or {}).get("recommended_groups")
        if rec_groups:
            allowed = {g.lower() for g in rec_groups}
            filtered = [c for c in filtered if str(c.get("group") or "").lower() in allowed]
        else:
            warnings.append("No saved onboarding config; showing all matching tools (run `orca-cli init` to tailor --recommended).")

    summary_items = [
        {
            "key": c["key"],
            "group": c.get("group"),
            "listed": bool(c.get("listed", True)),
            "read_only": bool(c.get("read_only", False)),
            "destructive": bool(c.get("destructive", False)),
            "summary": (c.get("description") or "").splitlines()[0][:120],
        }
        for c in filtered
    ]
    lines = [f"Showing {len(summary_items)} of {len(cmds)} commands (source={src}):"]
    for it in summary_items:
        tag = "" if it["listed"] else " [tool_call]"
        lines.append(f"  {it['key']:32s} ({it['group']}){tag} - {it['summary'][:72]}")
    return emit(
        "tools",
        ok=True,
        data={
            "source": src,
            "total": len(cmds),
            "count": len(summary_items),
            "groups": summarize_groups(filtered),
            "tools": summary_items,
        },
        warnings=warnings,
        json_mode=json_mode,
        human_text="\n".join(lines),
    )


def _cmd_describe(args: argparse.Namespace, json_mode: bool) -> int:
    cmds, src = load_catalog()
    idx = catalog_index(cmds)
    rec = idx.get(args.tool)
    if not rec:
        near = [k for k in idx if args.tool.lower() in k.lower()][:8]
        return emit(
            "describe",
            ok=False,
            data={"tool": args.tool, "suggestions": near},
            errors=[f"Unknown tool {args.tool!r}. Suggestions: {near}"],
            json_mode=json_mode,
        )

    schema = rec.get("input_schema") or {"type": "object", "properties": {}}
    example = build_example_args(schema)
    data = {
        "key": rec["key"],
        "title": rec.get("title"),
        "group": rec.get("group"),
        "listed": bool(rec.get("listed", True)),
        "auto_wait": rec["key"] in ASYNC_JOB_TOOLS,
        "read_only": bool(rec.get("read_only", False)),
        "destructive": bool(rec.get("destructive", False)),
        "idempotent": bool(rec.get("idempotent", False)),
        "description": rec.get("description", ""),
        "input_schema": schema,
        "example_args": example,
        "example_cli": f"orca-cli call {rec['key']} '{json.dumps(example)}'",
        "catalog_source": src,
    }
    props = schema.get("properties") or {}
    req = set(schema.get("required") or [])
    lines = [
        f"=== {rec['key']} ({rec.get('group')}) ===",
        f"Listed: {data['listed']} | Read-only: {data['read_only']} | Destructive: {data['destructive']} | Auto-wait: {data['auto_wait']}",
        "",
        rec.get("description", ""),
        "",
        "Arguments:",
    ]
    if not props:
        lines.append("  (none)")
    else:
        for pname, pspec in props.items():
            req_s = " [required]" if pname in req else ""
            ptype = pspec.get("type", "any")
            pdesc = (pspec.get("description") or "").replace("\n", " ")[:120]
            lines.append(f"  - {pname} ({ptype}){req_s}: {pdesc}")
    lines.append(f"\nExample:\n  {data['example_cli']}")
    return emit("describe", ok=True, data=data, json_mode=json_mode, human_text="\n".join(lines))


def _cmd_call(args: argparse.Namespace, json_mode: bool) -> int:
    try:
        parsed_args = json.loads(args.json_args) if args.json_args else {}
        if not isinstance(parsed_args, dict):
            raise ValueError("json_args must decode to a JSON object")
    except (json.JSONDecodeError, ValueError) as exc:
        return emit("call", ok=False, errors=[f"Invalid JSON arguments: {exc}"], json_mode=json_mode)

    client = resolve_client(
        port=args.port,
        token=args.token,
        datadir=args.datadir,
        timeout=args.timeout or 120.0,
    )
    res = client.call(args.tool, parsed_args, wait=args.wait)
    return emit(
        "call",
        ok=True,
        data={"tool": args.tool, "args": parsed_args, "result": res},
        json_mode=json_mode,
        human_text=json.dumps(res, indent=2),
    )


def _cmd_inspect(args: argparse.Namespace, json_mode: bool) -> int:
    report = inspect_3mf(args.file)
    return emit(
        "inspect",
        ok=report["passed"],
        data=report,
        warnings=report["warnings"],
        errors=report["issues"],
        json_mode=json_mode,
        human_text=format_inspect_human(report),
    )


def _cmd_slice(args: argparse.Namespace, json_mode: bool, cfg: dict[str, Any] | None) -> int:
    overrides = parse_key_value_overrides(args.overrides) if args.overrides else None
    try:
        client = resolve_client(
            port=args.port,
            token=args.token,
            datadir=args.datadir,
            timeout=args.timeout or 120.0,
        )
        client.ping(timeout=5.0)
    except McpError:
        if not args.auto_start:
            raise
        saved_mode = (cfg or {}).get("session_mode") or "isolated"
        start_session(
            binary=args.orca_bin or (cfg.get("orca_bin") if cfg else None),
            datadir=args.datadir,
            user_profile=saved_mode == "user-profile",
            attach=saved_mode == "attach",
            port=args.port if args.port is not None else DEFAULT_PORT,
            token=args.token,
            printer=(cfg.get("printer") if cfg else None),
            vendor=(cfg.get("vendor") if cfg else None) or "Custom",
            filament=(cfg.get("filament") if cfg else None),
            cad=bool((cfg or {}).get("cad_enabled", False)),
            timeout=args.timeout or 120.0,
        )
        client = resolve_client(port=args.port, token=args.token, datadir=args.datadir, timeout=args.timeout or 120.0)

    res = run_slice_workflow(
        client,
        args.file,
        printer=args.printer,
        process=args.process,
        filament=args.filament,
        filament_slot=args.filament_slot,
        settings=overrides,
        orient=args.orient,
        arrange=args.arrange,
        plate=args.plate,
        export_3mf=args.export_3mf,
        export_gcode=args.export_gcode,
        screenshot=args.screenshot,
    )
    return emit(
        "slice",
        ok=True,
        data=res,
        json_mode=json_mode,
        human_text=json.dumps(res, indent=2),
    )


def _cmd_qa(args: argparse.Namespace, json_mode: bool) -> int:
    client = None
    if args.screenshot_dir:
        client = resolve_client(
            port=args.port,
            token=args.token,
            datadir=args.datadir,
            timeout=args.timeout or 120.0,
        )
    rep = run_qa_gate(
        args.file,
        screenshot_dir=args.screenshot_dir,
        client=client,
    )
    lines = [format_inspect_human(rep["offline_inspect"])]
    if rep.get("orca_screenshots"):
        sc = rep["orca_screenshots"]
        lines.append(f"\nScreenshots: prepare={sc['prepare_screenshot']} preview={sc['preview_screenshot']}")
    lines.append(f"\nQA GATE: {'PASS' if rep['passed'] else 'FAIL'} ({len(rep['issues'])} issue(s), {len(rep['warnings'])} warning(s))")

    return emit(
        "qa",
        ok=rep["passed"],
        data=rep,
        warnings=rep["warnings"],
        errors=rep["issues"],
        json_mode=json_mode,
        human_text="\n".join(lines),
    )


def _cmd_cad(args: argparse.Namespace, json_mode: bool) -> int:
    client = None
    if not args.dry_run:
        client = resolve_client(
            port=args.port,
            token=args.token,
            datadir=args.datadir,
            timeout=args.timeout or 120.0,
        )
    res = run_cad_plan(
        client,
        args.plan,
        export_step=args.export_step,
        export_3mf=args.export_3mf,
        commit_to_plate=args.commit_to_plate,
        print_check=args.print_check,
        screenshot=args.screenshot,
        dry_run=args.dry_run,
    )
    errs = res.get("validation_errors") or ([res["error"]] if res.get("error") else [])
    return emit(
        "cad",
        ok=bool(res.get("ok")),
        data=res,
        errors=errs,
        json_mode=json_mode,
        human_text=json.dumps(res, indent=2),
    )


def _cmd_screenshot(args: argparse.Namespace, json_mode: bool) -> int:
    client = resolve_client(
        port=args.port,
        token=args.token,
        datadir=args.datadir,
        timeout=args.timeout or 60.0,
    )
    res = capture_screenshot(client, args.out, target=args.target)
    return emit(
        "screenshot",
        ok=True,
        data=res,
        json_mode=json_mode,
        human_text=f"Saved screenshot ({args.target}) -> {res['path']}",
    )


def _cmd_send(args: argparse.Namespace, json_mode: bool) -> int:
    client = None
    if not args.dry_run and args.confirm:
        client = resolve_client(
            port=args.port,
            token=args.token,
            datadir=args.datadir,
            timeout=args.timeout or 120.0,
        )
    res = run_safe_send(
        args.file,
        dry_run=args.dry_run,
        confirm=args.confirm,
        client=client,
    )
    ok = res["qa_passed"] and res["action"] not in ("blocked_by_qa", "requires_confirm")
    if res["action"] == "dry_run":
        ok = res["qa_passed"]
    human = f"send (dry_run={res['dry_run']}): {res['action']} — {res.get('planned_action') or res.get('message', '')}"
    return emit(
        "send",
        ok=ok,
        data=res,
        warnings=res.get("qa_warnings"),
        errors=res.get("qa_issues") if not res["qa_passed"] else ([] if ok else [res.get("message", "")]),
        json_mode=json_mode,
        human_text=human,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE

    cfg = load_config()
    json_mode = _resolve_json_mode(args, cfg)
    cmd = args.command
    try:
        if cmd in ("init", "onboard"):
            return _cmd_init(args, json_mode)
        if cmd == "config":
            return _cmd_config(args, json_mode)
        if cmd == "doctor":
            return _cmd_doctor(args, json_mode)
        if cmd == "agent-context":
            return _cmd_agent_context(args, json_mode, cfg)
        if cmd == "session":
            return _cmd_session(args, json_mode, cfg)
        if cmd == "tools":
            return _cmd_tools(args, json_mode, cfg)
        if cmd == "describe":
            return _cmd_describe(args, json_mode)
        if cmd == "call":
            return _cmd_call(args, json_mode)
        if cmd == "inspect":
            return _cmd_inspect(args, json_mode)
        if cmd == "slice":
            return _cmd_slice(args, json_mode, cfg)
        if cmd == "qa":
            return _cmd_qa(args, json_mode)
        if cmd == "cad":
            return _cmd_cad(args, json_mode)
        if cmd == "screenshot":
            return _cmd_screenshot(args, json_mode)
        if cmd == "send":
            return _cmd_send(args, json_mode)
        return EXIT_USAGE
    except (FileNotFoundError, ValueError, McpError, RuntimeError) as exc:
        return emit(cmd, ok=False, errors=[str(exc)], json_mode=json_mode)
    except KeyboardInterrupt:
        return emit(cmd, ok=False, errors=["Interrupted"], json_mode=json_mode)


if __name__ == "__main__":
    sys.exit(main())
