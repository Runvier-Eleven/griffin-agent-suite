#!/usr/bin/env python3
"""Minimal zero-dependency stdio JSON-RPC 2.0 MCP server harness."""

from __future__ import annotations

import json
import sys
from typing import Any, Callable, Dict, List, Optional

PROTOCOL_VERSION = "2024-11-05"


def _write_response(response: Dict[str, Any], framed: bool) -> None:
    payload = json.dumps(response, ensure_ascii=False, separators=(",", ":"))
    if framed:
        data = payload.encode("utf-8")
        sys.stdout.buffer.write(
            f"Content-Length: {len(data)}\r\n\r\n".encode("ascii") + data
        )
    else:
        sys.stdout.write(payload + "\n")
    sys.stdout.flush()


def serve_mcp(
    server_info: Dict[str, str],
    tools: List[Dict[str, Any]],
    call_tool_fn: Callable[[str, Dict[str, Any]], Any],
    on_shutdown: Optional[Callable[[], None]] = None,
) -> int:
    def handle_message(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        method = msg.get("method")
        req_id = msg.get("id")
        is_notification = "id" not in msg

        if method == "initialize":
            return (
                None
                if is_notification
                else {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": server_info,
                    },
                }
            )
        if method == "notifications/initialized":
            return None
        if method == "ping":
            return None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return (
                None
                if is_notification
                else {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}
            )
        if method == "tools/call":
            params = msg.get("params") or {}
            name = str(params.get("name") or "")
            arguments = params.get("arguments") or {}
            try:
                res = call_tool_fn(name, arguments)
                text = (
                    res
                    if isinstance(res, str)
                    else json.dumps(res, ensure_ascii=False, indent=2)
                )
                result = {
                    "content": [{"type": "text", "text": text}],
                    "isError": False,
                }
            except Exception as exc:
                result = {
                    "content": [{"type": "text", "text": f"工具调用失败: {exc}"}],
                    "isError": True,
                }
            return (
                None
                if is_notification
                else {"jsonrpc": "2.0", "id": req_id, "result": result}
            )
        if method == "shutdown":
            return None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "exit":
            raise SystemExit(0)
        if method is None:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32600, "message": "Invalid Request"},
            }
        if is_notification:
            return None
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    stdin = sys.stdin.buffer
    framed_mode = False
    while True:
        line = stdin.readline()
        if not line:
            break
        stripped = line.strip()
        if not stripped:
            continue
        framed = False
        if stripped.lower().startswith(b"content-length:"):
            framed = True
            framed_mode = True
            try:
                length = int(stripped.split(b":", 1)[1].strip())
            except ValueError:
                continue
            while True:
                header = stdin.readline()
                if not header or header in (b"\r\n", b"\n"):
                    break
            body = stdin.read(length)
            if not body:
                break
            raw = body.decode("utf-8", errors="replace")
        else:
            raw = stripped.decode("utf-8", errors="replace")

        try:
            msg = json.loads(raw)
        except json.JSONDecodeError as exc:
            _write_response(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                },
                framed,
            )
            continue
        try:
            response = handle_message(msg)
        except SystemExit:
            break
        if response is not None:
            _write_response(response, framed or framed_mode)

    if on_shutdown is not None:
        try:
            on_shutdown()
        except Exception:
            pass
    return 0
