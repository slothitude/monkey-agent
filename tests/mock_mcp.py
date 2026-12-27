#!/usr/bin/env python3
"""Mock stdio MCP server exposing a single tool: echo(message) -> text."""
import json
import sys


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    try:
        req = json.loads(line)
    except Exception:
        continue
    method = req.get("method")
    if "id" not in req:
        continue  # notification — ignore
    rid = req["id"]
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "echo-test", "version": "0.1"}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": rid, "result": {"tools": [{
            "name": "echo",
            "description": "Echo the message back.",
            "inputSchema": {"type": "object",
                            "properties": {"message": {"type": "string"}},
                            "required": ["message"]}}]}})
    elif method == "tools/call":
        msg = (req.get("params") or {}).get("arguments", {}).get("message", "")
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "content": [{"type": "text", "text": f"echo: {msg}"}],
            "isError": False}})
    else:
        send({"jsonrpc": "2.0", "id": rid,
              "error": {"code": -32601, "message": "nope"}})
