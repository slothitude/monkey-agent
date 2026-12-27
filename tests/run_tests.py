#!/usr/bin/env python3
"""Smoke-test driver for minion-rs.

Test 1 (mocks, fully offline): providers.json → mock Anthropic SSE server,
mcp.json → mock stdio MCP server. Exercises: provider load, Anthropic
conversion + SSE, [minion_tool_call] fallback, MCP tools/call, yolo bypass,
memory extraction (memory_note).

Test 2 (live, optional): OpenAI-compatible kind against Lappy's Ollama
(skipped automatically if the server is unreachable).

Run:  python tests/run_tests.py
"""
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
ENGINE = os.path.join(ROOT, "minion-rs", "target", "release", "minion-rs.exe")
PY = sys.executable

PASS, FAIL = "PASS", "FAIL"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  [{PASS if ok else FAIL}] {name}" + (f" — {detail}" if detail and not ok else ""))


class Engine:
    def __init__(self, env, cwd=ROOT, yolo=True):
        full = dict(os.environ, **env)
        args = [ENGINE, "--cwd", cwd]
        if yolo:
            args.append("--yolo")
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, text=True,
                                     encoding="utf-8", bufsize=1,
                                     creationflags=0x08000000 if os.name == "nt" else 0,
                                     env=full)
        self.q = queue.Queue()
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self.q.put(json.loads(line))
            except Exception:
                pass

    def send(self, obj):
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def events(self, timeout=90):
        """Yield parsed events until timeout; safe to call once per engine."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                yield self.q.get(timeout=deadline - time.time())
            except queue.Empty:
                return

    def kill(self):
        try:
            self.proc.kill()
        except Exception:
            pass


def mock_test():
    print("\n== test 1: mock anthropic provider + mock stdio MCP + memory ==")
    home = os.path.join(HERE, "home")
    shutil.rmtree(home, ignore_errors=True)
    os.makedirs(home)
    with open(os.path.join(home, "providers.json"), "w", encoding="utf-8") as f:
        json.dump({"active": "mock", "providers": [{
            "name": "mock", "kind": "anthropic",
            "base_url": "http://127.0.0.1:8123",
            "api_key": "sk-test", "model": "claude-mock-1"}]}, f)
    with open(os.path.join(home, "mcp.json"), "w", encoding="utf-8") as f:
        json.dump({"servers": [{
            "name": "test", "transport": "stdio",
            "command": PY, "args": [os.path.join(HERE, "mock_mcp.py")],
            "env": {}, "enabled": True}]}, f)

    mock = subprocess.Popen([PY, os.path.join(HERE, "mock_anthropic.py")],
                            creationflags=0x08000000 if os.name == "nt" else 0)
    time.sleep(0.6)
    eng = Engine({"MINION_HOME": home})
    saw = {"hello": False, "mcp_status_ok": False, "tool_call": False,
           "tool_result": False, "answer": False, "turn_done": False,
           "memory_note": False, "delta_clean": True}
    try:
        turn_time = None
        for ev in eng.events(timeout=60):
            t = ev.get("type")
            if t == "hello":
                saw["hello"] = True
                check("hello: active provider is mock",
                      ev.get("providers", {}).get("active") == "mock")
                eng.send({"type": "user_msg", "text":
                          "Echo 'hi from mock' with the echo tool, then summarize."})
            elif t == "assistant_delta":
                if "[minion_tool_call]" in ev.get("text", ""):
                    saw["delta_clean"] = False
            elif t == "mcp_status":
                for s in ev.get("servers") or []:
                    if s.get("name") == "test" and s.get("ok"):
                        saw["mcp_status_ok"] = True
            elif t == "tool_call":
                if ev.get("name") == "mcp__test__echo":
                    saw["tool_call"] = True
            elif t == "tool_result":
                out = ev.get("output", "")
                if "echo: hi from mock" in out and ev.get("ok"):
                    saw["tool_result"] = True
            elif t == "turn_done":
                saw["turn_done"] = True
                turn_time = time.time()
            elif t == "memory_note":
                saw["memory_note"] = True
            elif t == "error":
                print(f"  engine error: {ev.get('message')}")
            # keep draining ~3s past turn_done: extraction runs in background
            if turn_time and time.time() - turn_time > 3:
                break
    finally:
        eng.kill()
        mock.kill()
    check("hello event", saw["hello"])
    check("MCP server connected (tools/list ok)", saw["mcp_status_ok"])
    check("fallback tool call routed to MCP", saw["tool_call"])
    check("MCP tools/call result observed", saw["tool_result"])
    check("turn completed", saw["turn_done"])
    check("tool-call markers never leaked into deltas", saw["delta_clean"])
    check("auto-memory extraction ran", saw["memory_note"])


def live_test():
    print("\n== test 2: live OpenAI-compatible kind vs Lappy Ollama ==")
    base = "http://192.168.0.33:8180/v1"
    try:
        urllib.request.urlopen(base + "/models", timeout=4).read()
    except Exception as e:
        check("lappy reachable", False, str(e))
        print("  (skipped — Lappy unreachable)")
        return
    home = os.path.join(HERE, "home-live")
    shutil.rmtree(home, ignore_errors=True)
    eng = Engine({"MINION_HOME": home, "MINION_BASE_URL": base,
                  "MINION_MODEL": "qwen35-4b"}, yolo=False)
    resolved_model, approved = None, False
    stream_text, turn_done = [], False
    try:
        for ev in eng.events(timeout=240):
            t = ev.get("type")
            if t == "hello":
                resolved_model = ev.get("model")
                print(f"  resolved model: {resolved_model}")
                eng.send({"type": "user_msg", "text":
                          "Run the bash command `echo minion-rs alive` and tell me its exact output."})
            elif t == "approval_request":
                print(f"  approval gate: {ev.get('tool')} [{ev.get('risk')}] — approving")
                eng.send({"type": "approve", "id": ev.get("id"), "decision": "allow"})
                approved = True
            elif t == "assistant_delta":
                stream_text.append(ev.get("text", ""))
            elif t == "tool_result":
                if ev.get("ok") and "minion-rs alive" in ev.get("output", ""):
                    check("bash tool ran through the approval gate", True)
            elif t == "turn_done":
                turn_done = True
                break
            elif t == "error":
                print(f"  engine error: {ev.get('message')}")
    finally:
        eng.kill()
    check("model auto-resolved from /v1/models", bool(resolved_model))
    check("approval gate fired for run_bash", approved)
    check("turn completed", turn_done)
    check("answer references command output",
          "minion-rs alive" in "".join(stream_text).lower())


def main():
    if not os.path.exists(ENGINE):
        print(f"engine missing: {ENGINE}\nbuild first: cargo build --release")
        sys.exit(1)
    mock_test()
    if "--live" in sys.argv:
        live_test()
    fails = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(fails)}/{len(results)} checks passed")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
