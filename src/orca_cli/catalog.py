"""Bundled + cached + live OrcaSlicer 242-command MCP catalog."""

from __future__ import annotations

import importlib.resources
import json
import os
from pathlib import Path
from typing import Any

CACHE_CATALOG_PATH = Path(
    os.environ.get("ORCA_CLI_CACHE_DIR", Path.home() / ".cache" / "orca-cli")
) / "command_catalog.json"

# Tools known to return async job envelopes or block on long-running slicer/IO operations.
ASYNC_JOB_TOOLS: frozenset[str] = frozenset(
    {
        "plate_slice",
        "project_open",
        "project_import",
        "project_save",
        "project_export",
        "object_arrange",
        "object_auto_orient",
        "object_fix",
        "replay_run",
        "calibration_generate_test",
    }
)


def _load_bundled_catalog() -> list[dict[str, Any]]:
    data_file = importlib.resources.files("orca_cli.data").joinpath("command_catalog.json")
    raw = json.loads(data_file.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        return list(raw.get("commands", []))
    return list(raw)


def load_catalog(prefer_cache: bool = True) -> tuple[list[dict[str, Any]], str]:
    """Load command catalog from user cache (if refreshed) or bundled package data."""
    if prefer_cache and CACHE_CATALOG_PATH.is_file():
        try:
            raw = json.loads(CACHE_CATALOG_PATH.read_text(encoding="utf-8"))
            cmds = raw.get("commands", []) if isinstance(raw, dict) else raw
            if isinstance(cmds, list) and cmds:
                return cmds, f"cache:{CACHE_CATALOG_PATH}"
        except (OSError, json.JSONDecodeError):
            pass
    return _load_bundled_catalog(), "bundled"


def save_catalog_cache(commands: list[dict[str, Any]]) -> Path:
    """Persist a refreshed catalog to the user cache."""
    CACHE_CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_CATALOG_PATH.write_text(
        json.dumps({"commands": commands}, indent=2),
        encoding="utf-8",
    )
    return CACHE_CATALOG_PATH


def catalog_index(commands: list[dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
    """Return a dict mapping tool key -> command record."""
    if commands is None:
        commands, _ = load_catalog()
    return {c["key"]: c for c in commands if "key" in c}


def is_unlisted_command(tool: str) -> bool:
    """True when the catalog marks a command as unlisted (e.g., Design CAD commands routed via tool_call)."""
    rec = catalog_index().get(tool)
    if rec is None:
        return False
    return not bool(rec.get("listed", True))


def merge_live_tools(
    bundled: list[dict[str, Any]],
    live_tools: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge live `tools/list` results into the catalog, preserving groups & unlisted Design commands."""
    by_key = {c["key"]: dict(c) for c in bundled if "key" in c}
    for lt in live_tools:
        key = lt.get("name") or lt.get("key")
        if not key:
            continue
        if key in by_key:
            entry = by_key[key]
            if lt.get("description"):
                entry["description"] = lt["description"]
            if lt.get("inputSchema"):
                entry["input_schema"] = lt["inputSchema"]
            entry["listed"] = True
            entry["live"] = True
        else:
            by_key[key] = {
                "key": key,
                "title": lt.get("title", key),
                "group": lt.get("group", "Live"),
                "description": lt.get("description", ""),
                "input_schema": lt.get("inputSchema", {"type": "object", "properties": {}}),
                "listed": True,
                "read_only": bool((lt.get("annotations") or {}).get("readOnlyHint", False)),
                "destructive": bool((lt.get("annotations") or {}).get("destructiveHint", False)),
                "idempotent": bool((lt.get("annotations") or {}).get("idempotentHint", False)),
                "live": True,
            }
    return list(by_key.values())


def filter_catalog(
    commands: list[dict[str, Any]],
    *,
    search: str | None = None,
    group: str | None = None,
) -> list[dict[str, Any]]:
    """Filter commands by substring search (key/title/description) and/or group (case-insensitive)."""
    results = commands
    if group:
        g_low = group.lower()
        results = [
            c for c in results
            if g_low in (c.get("group") or "").lower()
        ]
    if search:
        q = search.lower()
        results = [
            c for c in results
            if q in (c.get("key") or "").lower()
            or q in (c.get("title") or "").lower()
            or q in (c.get("description") or "").lower()
        ]
    return results


def summarize_groups(commands: list[dict[str, Any]]) -> dict[str, int]:
    """Return {group_name: count} preserving catalog order."""
    counts: dict[str, int] = {}
    for c in commands:
        g = c.get("group") or "Other"
        counts[g] = counts.get(g, 0) + 1
    return counts


def build_example_args(schema: dict[str, Any]) -> dict[str, Any]:
    """Construct a compact example arguments dict from a JSON Schema."""
    props = (schema or {}).get("properties") or {}
    required = set((schema or {}).get("required") or [])
    example: dict[str, Any] = {}
    keys = [k for k in props if k in required] or list(props.keys())[:3]
    for k in keys:
        spec = props[k]
        if "default" in spec:
            example[k] = spec["default"]
        elif "enum" in spec and spec["enum"]:
            example[k] = spec["enum"][0]
        else:
            t = spec.get("type")
            if isinstance(t, list):
                t = t[0] if t else "string"
            if t == "integer":
                example[k] = spec.get("minimum", 0)
            elif t == "number":
                example[k] = spec.get("minimum", 1.0)
            elif t == "boolean":
                example[k] = True
            elif t == "array":
                example[k] = []
            elif t == "object":
                example[k] = {}
            else:
                example[k] = f"<{k}>"
    return example
