#!/usr/bin/env python3
"""LEGION Gate 3 — Assimilation of an external brain (ROADMAP 4.7).

Proves a brain that knows nothing about LEGION can participate as a member:
  1. the bridge animates a registered member (big-llm gpt lane / LM Studio);
  2. the member's presence comes from the bridge's authenticated heartbeats;
  3. a collective member sends it member.query mail (default-deny respected:
     grants are explicit);
  4. the brain answers through its own wire; the reply lands in the
     questioner's mailbox as member.response with reply_to correlation.

Runs against the LIVE node. Prints GATE-PASS: gate3 on success.
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
import urllib.error

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
EXE = os.path.normpath(os.path.join(HERE, "..", "target", "release", "legion-core.exe"))
PY = sys.executable
URL = "http://127.0.0.1:8601"
ADMIN = os.environ.get("LEGION_TOKEN", "monkey-army")
BUS = ("nats://137.23.15.204:8784", os.environ.get("LEGION_BUS_TOKEN", ""))
steps = []


def check(name, cond, detail=""):
    steps.append((name, bool(cond)))
    print(f"  {'✓' if cond else '✗ FAIL'} {name}" + (f" — {detail}" if detail and not cond else ""))
    return cond


def call(method, path, token=None, body=None):
    req = urllib.request.Request(URL + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data, timeout=15) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def main():
    # the live node must be up and bus-connected
    s, h = call("GET", "/health")
    check("live node up", s == 200 and h.get("ok"))
    check("live node bus-connected", h.get("transport", {}).get("connected") is True)

    # brain selection: prefer lmstudio (local, fast), fall back to big-llm gpt
    member_name, brain, lane = "lmstudio-lfm3-omni-2b", "lmstudio", "lfm3-omni-2b"
    s, d = call("GET", "/v1/discovery", ADMIN)
    names = {m["name"] for m in d.get("items", [])}
    if member_name not in names:
        if "big-llm-gpt" in names:
            member_name, brain, lane = "big-llm-gpt", "bigllm", "gpt"
        else:
            sys.exit("no bridgeable member registered (run assimilate_locals.py)")

    # spawn the bridge
    bridge = subprocess.Popen(
        [PY, os.path.join(HERE, "..", "bridge_bigllm.py"),
         "--url", URL, "--admin-token", ADMIN, "--member-name", member_name,
         "--brain", brain, "--lane", lane,
         "--bus-url", BUS[0], "--bus-token", BUS[1]],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        cwd=os.path.dirname(HERE))
    try:
        # wait for its first heartbeat → presence online
        s, d = call("GET", "/v1/discovery", ADMIN)
        mid = next(m["id"] for m in d["items"] if m["name"] == member_name)
        online = False
        for _ in range(20):
            s, m = call("GET", f"/v1/members/{mid}", ADMIN)
            if m.get("available"):
                online = True
                break
            time.sleep(0.5)
        check("bridge heartbeats member online (honest presence)", online)

        # a fresh collective member asks the brain
        hname = f"harness-g3-{int(time.time())}"
        _, hh = call("POST", "/v1/harnesses", ADMIN, {"name": hname})
        _, lst = call("GET", "/v1/harnesses", ADMIN)
        hid = next(x["id"] for x in lst["items"] if x["name"] == hname)
        _, asker = call("POST", "/v1/members/register", hh["credential"], {
            "name": f"AskMonkey-{int(time.time())}", "harness_id": hid,
            "member_type": "native", "capabilities": ["gate3"]})
        a_id, a_cred = asker["member_id"], asker["credential"]
        call("POST", "/v1/permissions", ADMIN, {"from": a_id, "to": mid, "action": "message"})
        call("POST", "/v1/permissions", ADMIN, {"from": mid, "to": a_id, "action": "message"})

        question = "Reply with exactly one word: what city is the Eiffel Tower in?"
        s, sent = call("POST", "/v1/messages", a_cred, {
            "from": a_id, "to": mid, "type": "member.query", "payload": {"text": question}})
        check("member.query accepted (grants explicit)", s == 201)

        # poll for the brain's answer
        answer_msg = None
        for _ in range(80):
            s, inbox = call("GET", f"/v1/messages?to={a_id}", a_cred)
            hits = [m for m in inbox.get("items", [])
                    if m.get("type") == "member.response" and m.get("from") == mid
                    and m.get("reply_to") == sent.get("message_id")]
            if hits:
                answer_msg = hits[0]
                break
            time.sleep(0.5)
        text = (answer_msg or {}).get("payload", {}).get("text", "")
        check("brain answered via its own wire (member.response)", bool(answer_msg),
              f"last text: {text[:100]}")
        check("answer is correct and correlated (reply_to)",
              "paris" in text.lower() and answer_msg.get("reply_to") == sent.get("message_id"),
              f"text: {text[:100]}")

        # audit trail
        s, act = call("GET", "/v1/activity", ADMIN)
        tail = json.dumps(act)
        check("audit trail records the exchange", "message" in tail)

        failed = [n for n, ok in steps if not ok]
        print()
        if failed:
            print(f"GATE-FAIL: gate3 — {len(failed)} check(s) failed: {failed}")
            sys.exit(1)
        print(f"GATE-PASS: gate3 — {len(steps)}/{len(steps)} checks green. "
              f"An external brain answered as a member without changing its model. Made by monkeys 🐒")
    finally:
        bridge.kill()


if __name__ == "__main__":
    main()
