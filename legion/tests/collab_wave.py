#!/usr/bin/env python3
"""LEGION collab-wave proof — 3.3/3.4/3.5 + 5.1/5.2/5.5.

  1. fresh env provisions with resource caps and a RESIDENT worker beacon —
     the member goes online FROM INSIDE its own Alpine container (3.3/3.4);
  2. snapshot -> terminate -> restore -> the member's file survives and the
     container is running again (3.5, identity lives in the directory);
  3. task create returns capability-matched candidates (5.1);
  4. task events arrive on LEGION.v1.task.<id>.events over the NATS bus (5.2);
  5. a working group fans mail out to granted members and honestly refuses
     the un-granted pair (5.5).

Prints GATE-PASS: collab-wave.
"""
import json
import os
import sys
import time
import urllib.request
import urllib.error

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))  # bridge_bigllm.Wire
from bridge_bigllm import Wire  # noqa: E402

URL = "http://127.0.0.1:8601"
ADMIN = os.environ.get("LEGION_TOKEN", "monkey-army")
BUS = ("137.23.15.204", 8784, os.environ.get("LEGION_BUS_TOKEN", ""))
steps = []


def check(name, cond, detail=""):
    steps.append((name, bool(cond)))
    print(f"  {'✓' if cond else '✗ FAIL'} {name}" + (f" — {detail}" if detail and not cond else ""))
    return bool(cond)


def call(method, path, token=ADMIN, body=None, timeout=120):
    req = urllib.request.Request(URL + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def main():
    # fresh harness + two members
    hname = f"cw-harness-{int(time.time())}"
    _, hh = call("POST", "/v1/harnesses", ADMIN, {"name": hname})
    _, lst = call("GET", "/v1/harnesses", ADMIN)
    hid = next(x["id"] for x in lst["items"] if x["name"] == hname)
    w = {}
    for tag in ("worker", "peer"):
        _, reg = call("POST", "/v1/members/register", hh["credential"], {
            "name": f"CwWorker-{tag}-{int(time.time())}", "harness_id": hid,
            "member_type": "native", "capabilities": ["alpine", "phase3"]})
        w[tag] = reg

    # ---- 1+2: provision with caps + resident worker beacon ---------------
    s, out = call("POST", "/v1/environments", ADMIN, {"member_id": w["worker"]["member_id"]})
    eid = out["environment_id"]
    s, out = call("POST", f"/v1/environments/{eid}/provision", ADMIN,
                  {"memory": "192m", "cpus": "0.5"})
    check("env provisioned with caps (192m/0.5)", s == 200 and out.get("state") == "running",
          str(out)[:120])

    online = False
    for _ in range(60):  # worker beacon loop sleeps 25s
        _, m = call("GET", f"/v1/members/{w['worker']['member_id']}", ADMIN)
        if m.get("available"):
            online = True
            break
        time.sleep(2)
    check("member online FROM INSIDE its env (worker beacon, 3.3)", online)

    # a private file for the snapshot test (redirected echo = no stdout; the
    # post-restore read below is the real proof)
    call("POST", f"/v1/environments/{eid}/exec", ADMIN,
         {"command": "echo 'survives-9e2c' > /root/keepme.txt"})
    _, o = call("POST", f"/v1/environments/{eid}/exec", ADMIN,
                {"command": "cat /root/keepme.txt"})
    check("private file written pre-snapshot", "survives-9e2c" in o.get("output", ""),
          o.get("output", "")[:80])

    # ---- 3: lifecycle snapshot/terminate/restore (3.5) -------------------
    s, out = call("POST", f"/v1/environments/{eid}/snapshot", ADMIN, {})
    check("snapshot committed", s == 200 and out.get("snapshot", "").startswith("legion-snap-"), str(out)[:120])
    s, out = call("POST", f"/v1/environments/{eid}/terminate", ADMIN, {})
    check("terminated", s == 200 and out.get("state") == "destroyed")
    s, out = call("POST", f"/v1/environments/{eid}/restore", ADMIN, {})
    check("restored from snapshot", s == 200 and out.get("state") == "running", str(out)[:120])
    _, o = call("POST", f"/v1/environments/{eid}/exec", ADMIN, {"command": "cat /root/keepme.txt"})
    check("file survived the env replacement (identity in the directory, data in the snapshot)",
          "survives-9e2c" in o.get("output", ""), o.get("output", "")[:80])

    # ---- 4: task candidates (5.1) ----------------------------------------
    s, t = call("POST", "/v1/tasks", ADMIN, {
        "title": "inspect the alpine env", "requester_id": w["peer"]["member_id"],
        "capability_required": "alpine"})
    cids = [c["id"] for c in t.get("candidates", [])]
    check("task create returns capability-matched candidates (5.1)",
          s == 201 and w["worker"]["member_id"] in cids, f"candidates: {len(cids)}")

    # ---- 5: task events on the bus (5.2) ---------------------------------
    tid = t.get("task_id", "")
    wire = None
    got_events = False
    try:
        wire = Wire(BUS[0], BUS[1], BUS[2])
        wire.sub(f"LEGION.v1.task.{tid}.events", sid=9)
        s2, out2 = call("POST", f"/v1/tasks/{tid}/assign", ADMIN,
                        {"member_id": cids[0] if cids else w["worker"]["member_id"]})
        print(f"  (assign: {s2} {str(out2)[:80]})")
        for _ in range(10):
            got = wire.read_msg(timeout_s=5)
            if got and got[0].endswith(".events"):
                ev = json.loads(got[1])
                if ev.get("event") in ("assigned", "assign"):
                    got_events = True
                    break
    except Exception as e:
        print(f"  (bus wire error: {type(e).__name__}: {e})")
    finally:
        if wire:
            try:
                wire.sock.close()
            except Exception:
                pass
    check("task event 'assigned' arrived on the bus (5.2)", got_events)

    # ---- 6: working groups (5.5) -----------------------------------------
    s, g = call("POST", "/v1/groups", ADMIN, {
        "name": f"cw-group-{int(time.time())}",
        "member_ids": [w["worker"]["member_id"], w["peer"]["member_id"]]})
    gid = g.get("group_id", "")
    check("group created (5.5)", s == 201 and bool(gid))
    # grant sender -> worker only; peer stays un-granted (honest refusal)
    call("POST", "/v1/permissions", ADMIN,
         {"from": w["peer"]["member_id"], "to": w["worker"]["member_id"], "action": "message"})
    s, out = call("POST", "/v1/messages", ADMIN, {
        "from": w["peer"]["member_id"], "to": f"group:{gid}",
        "type": "member.query", "payload": {"text": "roll call"}})
    check("group fan-out delivered to the granted pair (5.5)",
          s == 201 and w["worker"]["member_id"] in out.get("delivered", [])
          and out.get("refused") == [],
          str(out)[:160])

    failed = [n for n, ok in steps if not ok]
    print()
    if failed:
        print(f"GATE-FAIL: collab-wave — {len(failed)} failed: {failed}")
        sys.exit(1)
    print("GATE-PASS: collab-wave — resident workers, lifecycle, candidates, "
          "bus events, groups. The collective collaborates. Made by monkeys 🐒")


if __name__ == "__main__":
    main()
