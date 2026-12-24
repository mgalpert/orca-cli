"""Tests for OrcaMcpClient over a real local mock HTTP JSON-RPC 2.0 server."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from orca_cli.mcp_client import McpError, OrcaMcpClient, PROTOCOL_VERSION


class MockMcpServer:
    """In-process HTTP server speaking OrcaSlicer's exact JSON-RPC 2.0 MCP wire protocol."""

    def __init__(self, expected_token: str = "test-secret-token") -> None:
        self.expected_token = expected_token
        self.calls: list[dict[str, Any]] = []
        self.job_polls = 0
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def _make_handler(self):
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_POST(self):
                if self.path != "/mcp":
                    self.send_response(404)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length", "0"))
                raw_req = self.rfile.read(length) if length else b"{}"
                auth = self.headers.get("Authorization", "")
                if parent.expected_token and auth != f"Bearer {parent.expected_token}":
                    body_bytes = b"unauthorized"
                    self.send_response(401)
                    self.send_header("Content-Length", str(len(body_bytes)))
                    self.end_headers()
                    self.wfile.write(body_bytes)
                    return
                proto = self.headers.get("MCP-Protocol-Version")
                req = json.loads(raw_req.decode("utf-8"))
                parent.calls.append({"headers": {"proto": proto}, "req": req})

                method = req.get("method")
                params = req.get("params") or {}
                req_id = req.get("id")

                if method == "ping":
                    resp = {"jsonrpc": "2.0", "id": req_id, "result": {}}
                elif method == "initialize":
                    resp = {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"protocolVersion": PROTOCOL_VERSION, "serverInfo": {"name": "OrcaSlicer-Mock"}},
                    }
                elif method == "tools/list":
                    resp = {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "tools": [
                                {"name": "app_state", "description": "Get app state"},
                                {"name": "plate_slice", "description": "Slice plates"},
                            ]
                        },
                    }
                elif method == "tools/call":
                    tool = params.get("name")
                    args = params.get("arguments") or {}
                    resp = {"jsonrpc": "2.0", "id": req_id, "result": parent.handle_tool(tool, args)}
                else:
                    resp = {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Method not found: {method}"},
                    }

                raw = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        return Handler

    def handle_tool(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        if tool == "app_state":
            return {"content": [{"type": "text", "text": json.dumps({"tab": "prepare", "dialogs": []})}]}
        if tool == "plate_slice":
            self.job_polls = 0
            return {"content": [{"type": "text", "text": json.dumps({"status": "running", "job": "job-42"})}]}
        if tool == "app_wait":
            if args.get("for") == "job" and args.get("job") == "job-42":
                self.job_polls += 1
                if self.job_polls < 2:
                    return {"content": [{"type": "text", "text": json.dumps({"status": "running", "job": "job-42"})}]}
                return {"content": [{"type": "text", "text": json.dumps({"status": "done", "sliced_plates": [0]})}]}
            return {"content": [{"type": "text", "text": json.dumps({"satisfied": True})}]}
        if tool == "blocked_op":
            return {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "status": "blocked_by_dialog",
                                "job": "job-99",
                                "dialogs": [{"title": "Confirm Reset"}],
                            }
                        ),
                    }
                ]
            }
        if tool == "fail_op":
            return {"isError": True, "content": [{"type": "text", "text": "boom from slicer"}]}
        if tool == "tool_call":
            inner_tool = args.get("tool")
            inner_args = args.get("args") or {}
            return {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps({"routed_via_tool_call": True, "tool": inner_tool, "args": inner_args, "generation": 3}),
                    }
                ]
            }
        return {"content": [{"type": "text", "text": json.dumps({"echo_tool": tool, "echo_args": args})}]}

    def __enter__(self) -> "MockMcpServer":
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._server.shutdown()
        self._server.server_close()


def test_mcp_protocol_headers_ping_initialize_and_tools():
    with MockMcpServer() as srv:
        client = OrcaMcpClient(port=srv.port, token="test-secret-token", timeout=5)
        assert client.ping() == {}
        init = client.initialize()
        assert init["protocolVersion"] == PROTOCOL_VERSION
        tools = client.list_tools()
        assert [t["name"] for t in tools] == ["app_state", "plate_slice"]
        assert srv.calls[0]["headers"]["proto"] == PROTOCOL_VERSION


def test_mcp_auth_failure():
    with MockMcpServer(expected_token="good-tok") as srv:
        client = OrcaMcpClient(port=srv.port, token="wrong-tok", timeout=5)
        with pytest.raises(McpError, match="HTTP 401"):
            client.ping()


def test_mcp_auto_wait_async_job_and_unlisted_tool_call():
    with MockMcpServer() as srv:
        client = OrcaMcpClient(port=srv.port, token="test-secret-token", timeout=5)
        # plate_slice is in ASYNC_JOB_TOOLS so wait=None auto-polls app_wait until done
        res = client.call("plate_slice", {"plates": "current"})
        assert res == {"status": "done", "sliced_plates": [0]}
        assert srv.job_polls == 2

        # design_new is unlisted in catalog -> automatically routed through tool_call
        cad_res = client.call("design_new", {"discard_changes": True})
        assert cad_res["routed_via_tool_call"] is True
        assert cad_res["tool"] == "design_new"


def test_mcp_blocked_by_dialog_and_tool_error():
    with MockMcpServer() as srv:
        client = OrcaMcpClient(port=srv.port, token="test-secret-token", timeout=5)
        with pytest.raises(McpError, match="blocked by dialog"):
            client.call("blocked_op", {}, wait=True)
        with pytest.raises(McpError, match="boom from slicer"):
            client.call("fail_op", {})


def test_mcp_from_datadir_discovery(tmp_path: Path):
    with MockMcpServer(expected_token="disc-tok") as srv:
        mcp_dir = tmp_path / "mcp"
        mcp_dir.mkdir()
        (mcp_dir / "server.json").write_text(
            json.dumps({"port": srv.port, "token": "disc-tok"}),
            encoding="utf-8",
        )
        client = OrcaMcpClient.from_datadir(datadir=tmp_path, verify_ping=True)
        assert client.port == srv.port
        assert client.call("app_state")["tab"] == "prepare"
