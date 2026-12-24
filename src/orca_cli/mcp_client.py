"""Pure-stdlib JSON-RPC 2.0 HTTP client for OrcaSlicer Nightly's native MCP server."""

from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from orca_cli.catalog import ASYNC_JOB_TOOLS, is_unlisted_command

DEFAULT_PORT = 13619
DEFAULT_HOST = "127.0.0.1"
PROTOCOL_VERSION = "2025-11-25"


class McpError(RuntimeError):
    """Raised when the OrcaSlicer MCP server returns an HTTP, JSON-RPC, or tool error."""

    def __init__(self, message: str, payload: Any = None):
        super().__init__(message)
        self.payload = payload


def default_orca_datadir(exe: str | None = None) -> Path:
    """Return OrcaSlicer's default user datadir (matching McpStdioBridge.cpp)."""
    if exe:
        exe_path = os.path.abspath(exe) if sys.platform in ("win32", "darwin") else os.path.realpath(exe)
        folder = os.path.dirname(exe_path)
        if sys.platform == "darwin":
            for _ in range(3):
                folder = os.path.dirname(folder)
        portable = Path(folder) / "data_dir"
        if portable.exists():
            return portable
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", "."))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "OrcaSlicer"


def read_discovery_file(datadir: str | Path) -> dict[str, Any]:
    """Read `<datadir>/mcp/server.json` written by OrcaSlicer `--mcp`."""
    path = Path(datadir) / "mcp" / "server.json"
    if not path.is_file():
        raise McpError(
            f"Discovery file not found: {path}. Start OrcaSlicer with --mcp "
            f"(or enable MCP server in Preferences -> AI features)."
        )
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        port = int(info["port"])
        token = str(info.get("token", ""))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise McpError(f"Invalid discovery file {path}: {exc}") from exc
    return {"port": port, "token": token, "path": str(path), "raw": info}


class OrcaMcpClient:
    """Minimal, zero-dependency HTTP JSON-RPC 2.0 client for OrcaSlicer's MCP server."""

    def __init__(
        self,
        port: int = DEFAULT_PORT,
        token: str = "",
        host: str = DEFAULT_HOST,
        timeout: float = 120.0,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.token = token
        self.timeout = float(timeout)
        self.url = f"http://{self.host}:{self.port}/mcp"
        self._id = 0
        self.exact_numbers = False

    @classmethod
    def from_datadir(
        cls,
        datadir: str | Path | None = None,
        exe: str | None = None,
        timeout: float = 120.0,
        verify_ping: bool = True,
    ) -> "OrcaMcpClient":
        """Attach to a running OrcaSlicer MCP server via `<datadir>/mcp/server.json`."""
        target_dir = Path(datadir) if datadir else default_orca_datadir(exe)
        info = read_discovery_file(target_dir)
        client = cls(port=info["port"], token=info["token"], timeout=timeout)
        if verify_ping:
            try:
                client.ping(timeout=10.0)
            except Exception as exc:
                raise McpError(
                    f"OrcaSlicer MCP server did not respond on port {info['port']} "
                    f"(from {info['path']}): {exc}"
                ) from exc
        return client

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send a JSON-RPC 2.0 request to OrcaSlicer's `/mcp` endpoint."""
        self._id += 1
        body: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": self._id,
            "method": method,
        }
        if params is not None:
            body["params"] = params

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        req = urllib.request.Request(
            self.url,
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw_bytes = resp.read() or b"{}"
                reply = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except OSError:
                err_body = exc.reason or ""
            raise McpError(f"HTTP {exc.code}: {err_body}") from None
        except urllib.error.URLError as exc:
            raise McpError(f"Cannot reach OrcaSlicer MCP at {self.url}: {exc.reason}") from None
        except TimeoutError as exc:
            raise McpError(f"Timed out talking to OrcaSlicer MCP at {self.url}") from exc
        except json.JSONDecodeError as exc:
            raise McpError(f"Invalid JSON reply from OrcaSlicer MCP: {exc}") from exc

        if "error" in reply:
            err = reply["error"]
            msg = err.get("message", "JSON-RPC error") if isinstance(err, dict) else str(err)
            raise McpError(msg, err)
        return reply.get("result", {})

    def ping(self, timeout: float = 10.0) -> dict[str, Any]:
        return self.request("ping", timeout=timeout)

    def initialize(self) -> dict[str, Any]:
        return self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "orca-cli", "version": "0.1.0"},
            },
        )

    def list_tools(self) -> list[dict[str, Any]]:
        return list(self.request("tools/list").get("tools", []))

    def call_raw(
        self,
        tool: str,
        args: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        start = time.monotonic()
        result: dict[str, Any] | None = None
        try:
            params: dict[str, Any] = {"name": tool, "arguments": args or {}}
            if self.exact_numbers:
                params["_meta"] = {"orcaslicer/exact_numbers": True}
            result = self.request("tools/call", params, timeout=timeout)
            return result
        finally:
            log_path = os.environ.get("ORCA_MCP_CALL_LOG")
            if log_path:
                ok = result is not None and not result.get("isError")
                try:
                    with open(log_path, "a", encoding="utf-8") as fh:
                        fh.write(
                            json.dumps(
                                {
                                    "tool": tool,
                                    "ms": round((time.monotonic() - start) * 1000),
                                    "ok": ok,
                                }
                            )
                            + "\n"
                        )
                except OSError:
                    pass

    def call_with_text(
        self,
        tool: str,
        args: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> tuple[dict[str, Any], list[str]]:
        """Invoke an MCP tool and decode its primary JSON content plus any extra text blocks."""
        result = self.call_raw(tool, args or {}, timeout=timeout)
        texts = [
            c["text"]
            for c in result.get("content", [])
            if isinstance(c, dict) and c.get("type") == "text"
        ]
        primary = texts[0] if texts else ""
        if result.get("isError"):
            raise McpError(primary or f"Tool {tool} reported an error", result)
        if primary:
            try:
                data = json.loads(primary)
                if not isinstance(data, dict):
                    data = {"value": data}
            except json.JSONDecodeError:
                data = {"text": primary}
        else:
            data = {}
        return data, texts[1:]

    def call(
        self,
        tool: str,
        args: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
        wait: bool | None = None,
        wait_timeout: float = 600.0,
        via_tool_call: bool | None = None,
    ) -> dict[str, Any]:
        """Call any native OrcaSlicer command (listed or unlisted), optionally awaiting async jobs.

        - Unlisted commands (e.g., all 102 Design CAD commands) are automatically routed via
          `tool_call(tool=..., args=...)` unless `via_tool_call=False`.
        - If `wait` is None, automatically waits when `tool` is in `ASYNC_JOB_TOOLS` and the
          server returns a `running` job envelope.
        """
        use_tool_call = is_unlisted_command(tool) if via_tool_call is None else via_tool_call
        if use_tool_call and tool != "tool_call":
            data, _ = self.call_with_text(
                "tool_call",
                {"tool": tool, "args": args or {}},
                timeout=timeout,
            )
        else:
            data, _ = self.call_with_text(tool, args or {}, timeout=timeout)

        should_wait = (tool in ASYNC_JOB_TOOLS) if wait is None else wait
        if isinstance(data, dict) and data.get("status") == "blocked_by_dialog":
            if should_wait:
                titles = ", ".join(
                    f'"{d.get("title", "")}"' for d in (data.get("dialogs") or [])
                )
                raise McpError(
                    f"{tool}: blocked by dialog {titles} (job {data.get('job')})",
                    data,
                )
            return data

        if should_wait and isinstance(data, dict) and data.get("status") == "running" and "job" in data:
            return self.await_job(data, timeout=wait_timeout)
        return data

    def await_job(self, result: dict[str, Any], timeout: float = 600.0) -> dict[str, Any]:
        """Poll `app_wait {for: "job"}` until a running job completes."""
        deadline = time.time() + timeout
        current = result
        while (
            isinstance(current, dict)
            and current.get("status") in ("running", "blocked_by_dialog")
            and "job" in current
        ):
            if current.get("status") == "blocked_by_dialog":
                titles = ", ".join(
                    f'"{d.get("title", "")}"' for d in (current.get("dialogs") or [])
                )
                raise McpError(
                    f"Job {current.get('job')} blocked by dialog {titles}",
                    current,
                )
            remaining = deadline - time.time()
            if remaining <= 0:
                raise McpError(
                    f"Job {current.get('job')} did not finish within {timeout:.0f}s",
                    current,
                )
            step_timeout = min(45, max(1, int(remaining)))
            current, _ = self.call_with_text(
                "app_wait",
                {"for": "job", "job": current["job"], "timeout_s": step_timeout},
                timeout=step_timeout + 15,
            )
        return current

    def call_images(
        self,
        tool: str,
        args: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> tuple[dict[str, Any], list[bytes]]:
        """Invoke a tool returning image blocks and decode base64 PNG payloads."""
        result = self.call_raw(tool, args or {}, timeout=timeout)
        if result.get("isError"):
            texts = [c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"]
            raise McpError(texts[0] if texts else f"Tool {tool} failed", result)
        data: dict[str, Any] = {}
        images: list[bytes] = []
        for block in result.get("content", []):
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                try:
                    data = json.loads(block["text"])
                except json.JSONDecodeError:
                    data = {"text": block["text"]}
            elif block.get("type") == "image" and block.get("data"):
                images.append(base64.b64decode(block["data"]))
        return data, images

    def ready(self, timeout: float = 120.0) -> bool:
        """Wait until `app_wait {for: "ready"}` reports satisfied."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                res, _ = self.call_with_text("app_wait", {"for": "ready", "timeout_s": 2}, timeout=10)
                if res.get("satisfied"):
                    return True
            except (McpError, OSError):
                time.sleep(0.5)
        return False
