"""Structured output envelope and formatting helpers for human & --agent/--json modes."""

from __future__ import annotations

import json
import sys
from typing import Any


EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2


def make_envelope(
    command: str,
    *,
    ok: bool = True,
    data: Any = None,
    warnings: list[str] | None = None,
    errors: list[str] | None = None,
) -> dict[str, Any]:
    """Build the canonical structured JSON envelope."""
    return {
        "ok": bool(ok),
        "command": command,
        "data": data if data is not None else {},
        "warnings": list(warnings or []),
        "errors": list(errors or []),
    }


def emit(
    command: str,
    *,
    ok: bool = True,
    data: Any = None,
    warnings: list[str] | None = None,
    errors: list[str] | None = None,
    json_mode: bool = False,
    human_text: str | None = None,
) -> int:
    """Print either structured JSON envelope or concise human-readable text and return exit code."""
    warnings_list = list(warnings or [])
    errors_list = list(errors or [])

    if json_mode:
        env = make_envelope(
            command,
            ok=ok,
            data=data,
            warnings=warnings_list,
            errors=errors_list,
        )
        print(json.dumps(env, indent=2, default=str))
    else:
        if human_text:
            print(human_text)
        elif data:
            print(json.dumps(data, indent=2, default=str))
        for w in warnings_list:
            print(f"[WARN] {w}", file=sys.stderr if not ok else sys.stdout)
        for e in errors_list:
            print(f"[ERROR] {e}", file=sys.stderr)

    return EXIT_OK if ok else EXIT_ERROR


def format_duration(seconds: float | int) -> str:
    """Format seconds as e.g. '7h 53m' or '42m 15s'."""
    total = max(0, int(round(float(seconds))))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"
