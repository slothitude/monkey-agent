#!/usr/bin/env python3
"""One-shot live ask through the Monkey engine against a real provider.

Usage: python ask_bigllm.py [home] [prompt]
Prints every event type as it arrives, then the assistant text.
"""
import json
import os
import subprocess
import sys
import threading

HOME = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "home2")
PROMPT = sys.argv[2] if len(sys.argv) > 2 else "Reply with exactly one word: pong"
ENGINE = os.path.join(os.path.dirname(__file__), "..", "minion-rs",
                      "target", "release", "minion-rs.exe")

env = dict(os.environ, MINION_HOME=os.path.abspath(HOME))
p = subprocess.Popen([os.path.abspath(ENGINE), "--cwd", os.path.dirname(__file__)],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                     encoding="utf-8", bufsize=1, env=env)

answer = []
done = threading.Event()


def reader():
    for line in p.stdout:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = ev.get("type")
        if t == "assistant_delta":
            answer.append(ev.get("text", ""))
            print("delta:", repr(ev.get("text", ""))[:80])
        elif t == "error":
            print("ERROR:", ev.get("message"))
        elif t == "tool_call":
            print("tool:", ev.get("name"))
        elif t in ("hello", "turn_done", "mcp_status", "sessions_list"):
            print("event:", t)
        if t == "turn_done":
            done.set()
    done.set()


threading.Thread(target=reader, daemon=True).start()
p.stdin.write(json.dumps({"type": "user_msg", "text": PROMPT}) + "\n")
p.stdin.flush()

done.wait(timeout=240)
try:
    p.kill()
except Exception:
    pass
print("-" * 50)
print("ASSISTANT:", "".join(answer) or "(empty)")
