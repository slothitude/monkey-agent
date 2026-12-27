#!/usr/bin/env python3
"""LEGION Gate 1 — Identity (acceptance test, ARCHITECTURE §7).

Boots a fresh single-node legion-core, then proves:
  1. two independent harnesses register;
  2. each harness assimilates a member (Monkey-001, Monkey-002);
  3. both heartbeats report presence;
  4. Monkey-001 discovers Monkey-002 by capability;
  5. messaging a→b is DENIED by default (discovery ≠ permission);
  6. after an admin grant, a→b delivers (and b reads its mailbox);
  7. revoking Monkey-002's credential kills its authentication;
  8. knowledge fabric: contribute → challenge preserved → supersede chains.

Prints GATE-PASS: gate1 on success.
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import urllib.error

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
EXE = os.path.normpath(os.path.join(HERE, "..", "target", "release", "legion-core.exe"))
PORT = "8650"
URL = f"http://127.0.0.1:{PORT}"
ADMIN = "gate1-admin-token"
DATA = os.path.join(HERE, "gate1-data")
steps = []


def check(name, cond, detail=""):
    steps.append((name, bool(cond), detail))
    print(f"  {'✓' if cond else '✗ FAIL'} {name}" + (f" — {detail}" if detail and not cond else ""))
    return cond


def call(method, path, token=None, body=None):
    req = urllib.request.Request(URL + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data, timeout=10) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def main():
    if not os.path.exists(EXE):
        sys.exit(f"legion-core.exe not built — cargo build --release first ({EXE})")
    shutil.rmtree(DATA, ignore_errors=True)
    env = dict(os.environ, LEGION_TOKEN=ADMIN)
    proc = subprocess.Popen([EXE, "--port", PORT, "--data", DATA],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    try:
        # wait for the node
        for _ in range(50):
            try:
                s, _ = call("GET", "/health")
                if s == 200:
                    break
            except Exception:
                pass
            time.sleep(0.2)
        else:
            sys.exit("legion-core did not come up")

        print("Gate 1 — Identity (two-member LEGION)")
        # 1. two harnesses
        s, ha = call("POST", "/v1/harnesses", ADMIN, {"name": "harness-alpha", "host": "rog"})
        check("harness-alpha registered", s == 201 and ha.get("credential"))
        s, hb_ = call("POST", "/v1/harnesses", ADMIN, {"name": "harness-beta", "host": "lappy"})
        check("harness-beta registered", s == 201 and hb_.get("credential"))
        cred_a, cred_b = ha["credential"], hb_["credential"]
        id_a, id_b = ha.get("harness_id"), hb_.get("harness_id")
        s, lst = call("GET", "/v1/harnesses", ADMIN)
        if not (id_a and id_b):
            byname = {h["name"]: h["id"] for h in lst.get("items", [])}
            id_a, id_b = byname["harness-alpha"], byname["harness-beta"]

        # 2. members (the army's first two monkeys)
        s, m1 = call("POST", "/v1/members/register", cred_a, {
            "name": "Monkey-001", "harness_id": id_a, "member_type": "native",
            "capabilities": ["architecture", "coding"], "model": "qwen3"})
        check("Monkey-001 assimilated (native, env record)", s == 201 and m1.get("environment"))
        s, m2 = call("POST", "/v1/members/register", cred_b, {
            "name": "Monkey-002", "harness_id": id_b, "member_type": "native",
            "capabilities": ["rust", "coding"], "model": "glm"})
        check("Monkey-002 assimilated", s == 201)
        a_id, b_id = m1["member_id"], m2["member_id"]

        # 3. heartbeats -> presence
        s, r = call("POST", f"/v1/members/{a_id}/heartbeat", m1["credential"], {"presence": "online"})
        check("Monkey-001 heartbeat -> online", s == 200 and r.get("presence") == "online")
        s, r = call("POST", f"/v1/members/{b_id}/heartbeat", m2["credential"], {"presence": "busy"})
        check("Monkey-002 heartbeat -> busy", s == 200 and r.get("presence") == "busy")

        # 4. capability discovery (real filter now: rust -> only Monkey-002)
        s, d = call("GET", "/v1/discovery?capability=rust", m1["credential"])
        names = [m["name"] for m in d.get("items", [])]
        check("Monkey-001 discovers Monkey-002 by capability", "Monkey-002" in names, str(names))
        check("capability filter excludes non-matching members", "Monkey-001" not in names, str(names))

        # 5. default-deny messaging
        s, r = call("POST", "/v1/messages", m1["credential"], {
            "from": a_id, "to": b_id, "type": "member.hello", "payload": {"text": "ping"}})
        check("a→b messaging DENIED by default", s == 403)

        # 6. admin grant -> delivered
        s, _ = call("POST", "/v1/permissions", ADMIN, {"from": a_id, "to": b_id, "action": "message"})
        s, r = call("POST", "/v1/messages", m1["credential"], {
            "from": a_id, "to": b_id, "type": "member.hello", "payload": {"text": "ping"}})
        check("a→b messaging delivered after grant", s == 201)
        s, inbox = call("GET", f"/v1/messages?to={b_id}", m2["credential"])
        got = [m for m in inbox.get("items", []) if m.get("payload", {}).get("text") == "ping"]
        delivered = any(m.get("status") == "delivered" for m in got)
        check("Monkey-002 mailbox holds the ping (delivered)", bool(got) and delivered)

        # 7. revocation kills authentication
        s, _ = call("POST", f"/v1/members/{b_id}/suspend", ADMIN)
        s, r = call("POST", f"/v1/members/{b_id}/heartbeat", m2["credential"], {})
        check("suspended member reports suspended presence", s == 200 and r.get("presence") == "suspended")
        s, _ = call("PATCH", f"/v1/members/{b_id}", ADMIN, {"admin_status": "revoked"})
        s, r = call("POST", f"/v1/members/{b_id}/heartbeat", m2["credential"], {})
        check("revoked credential cannot authenticate", s == 401)

        # 8. knowledge fabric smoke
        s, k1 = call("POST", "/v1/knowledge", m1["credential"], {
            "title": "Use Rust for LEGION core", "content": "stdlib http keeps the build offline-friendly",
            "kind": "decision", "contributed_by": a_id, "source": "task:gate1", "confidence": 0.8,
            "tags": ["rust", "infra"]})
        check("knowledge contributed with provenance", s == 201)
        s, kq = call("GET", "/v1/knowledge?q=rust", m1["credential"])
        check("fabric retrieval finds it", any(i["title"].startswith("Use Rust") for i in kq.get("items", [])))
        s, _ = call("POST", f"/v1/knowledge/{kq['items'][0]['id']}/challenge", ADMIN,
                    {"by": a_id, "note": "what about Go?"})
        s, kq = call("GET", "/v1/knowledge?q=rust", ADMIN)
        item = kq["items"][0]
        check("challenge preserved (status challenged, claim kept)", item["status"] == "challenged" and item["content"])
        s, _ = call("POST", "/v1/knowledge", ADMIN, {
            "title": "Use Rust (confirmed) with axum later", "content": "same decision, ratified",
            "kind": "decision", "contributed_by": a_id, "source": "task:gate1",
            "supersedes": item["id"], "tags": ["rust"]})
        s, kq = call("GET", "/v1/knowledge?q=rust", ADMIN)
        old = next((i for i in kq["items"] if i["id"] == item["id"]), None)
        check("supersede chains old -> new (no silent merge)", old and old["status"] == "superseded")

        failed = [n for n, ok, _ in steps if not ok]
        print()
        if failed:
            print(f"GATE-FAIL: gate1 — {len(failed)} check(s) failed: {failed}")
            sys.exit(1)
        print(f"GATE-PASS: gate1 — {len(steps)}/{len(steps)} checks green. "
              f"Two independent harnesses, two members, discovery, deny→allow, revocation, fabric. Made by monkeys 🐒")
    finally:
        proc.kill()
        shutil.rmtree(DATA, ignore_errors=True)


if __name__ == "__main__":
    main()
