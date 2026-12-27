#!/usr/bin/env python3
"""Mock Anthropic Messages API (SSE) for offline smoke tests of minion-rs.

Scripted responses per call:
  call 1 → assistant text containing a [minion_tool_call] tag (tests the
           text-fallback parser + MCP routing)
  call 2 → plain final answer
  call 3+ → memory-extraction JSON (tests auto-memory)
"""
import json
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

count = 0


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        try:
            if self.path.startswith("/v1/models"):
                body = json.dumps({"data": [{"id": "claude-mock-1"},
                                            {"id": "claude-mock-2"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        except Exception:
            traceback.print_exc(file=sys.stderr)

    def do_POST(self):
        try:
            self._post()
        except Exception:
            traceback.print_exc(file=sys.stderr)

    def _post(self):
        global count
        count += 1
        n = int(self.headers.get("Content-Length", 0))
        self.rfile.read(n)
        if count == 1:
            text = ('[minion_tool_call]{"name": "mcp__test__echo", '
                    '"arguments": {"message": "hi from mock"}}[/minion_tool_call]')
        elif count == 2:
            text = "Echo complete. The MCP echo tool answered: hi from mock"
        else:
            text = json.dumps({
                "nodes": [{"label": "mock test", "type": "fact",
                           "content": "This session ran against the mock anthropic server."}],
                "edges": [],
            })

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def ev(data):
            self.wfile.write(f"event: x\ndata: {json.dumps(data)}\n\n".encode())

        ev({"type": "message_start", "message": {"usage": {"input_tokens": 10}}})
        ev({"type": "content_block_start", "index": 0,
            "content_block": {"type": "text"}})
        ev({"type": "content_block_delta", "index": 0,
            "delta": {"type": "text_delta", "text": text}})
        ev({"type": "content_block_stop", "index": 0})
        ev({"type": "message_delta", "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 20}})
        ev({"type": "message_stop"})
        self.wfile.flush()


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8123), H).serve_forever()
