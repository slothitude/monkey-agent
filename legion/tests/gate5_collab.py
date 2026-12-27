#!/usr/bin/env python3
"""LEGION Gate 5 — collaboration acceptance (ROADMAP 5.1/5.3/5.4, spec §41 spirit).

HTTP-only proof — no bus subscriptions, the mailspool stays authoritative:
  1. fresh harness + two members: Worker (rust-capable) and Manager;
  2. explicit grants both ways, message AND task (default-deny respected);
  3. Manager creates a capability-matched task -> 201 AND Worker appears in
     candidates (5.1);
  4. admin assigns Worker; Worker reports progress, then completes with
     detail "the answer is 42" -> task_status transitions assigned ->
     in_progress -> completed;
  5. the fabric auto-records the result: a knowledge item with provenance
     source == "task:<id>" whose content carries the answer (5.3);
  6. Worker raises an approval.request; admin sees it pending in the
     approvals queue and decides "approved" -> an approval.response envelope
     lands back in the Worker's mailbox, reply_to == the approval id (5.4).

Runs against the LIVE node. Prints GATE-PASS: gate5 on success.
"""
import json
import os
import sys
import time
import urllib.request
import urllib.error

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

URL = "http://127.0.0.1:8601"
ADMIN = os.environ.get("LEGION_TOKEN", "monkey-army")
steps = []


def check(name, cond, detail=""):
    steps.append((name, bool(cond)))
    print(f"  {'✓' if cond else '✗ FAIL'} {name}" + (f" — {detail}" if detail and not cond else ""))
    return bool(cond)


def call(method, path, token=ADMIN, body=None, timeout=60):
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


def knowledge_items(token, q=""):
    """Defensive knowledge read: /v1/knowledge/search?q= if that route
    exists, else /v1/knowledge (server-side q honoured when supported).
    Callers filter client-side on source/title either way."""
    if q:
        s, d = call("GET", f"/v1/knowledge/search?q={q}", token)
        if s == 200 and isinstance(d, dict):
            return d.get("items", [])
        s, d = call("GET", f"/v1/knowledge?q={q}", token)
    else:
        s, d = call("GET", "/v1/knowledge", token)
    return d.get("items", []) if s == 200 and isinstance(d, dict) else []


def main():
    ts = int(time.time())

    # the live node must be up
    s, h = call("GET", "/health")
    check("live node up", s == 200 and h.get("ok"), str(h)[:120])

    # fresh harness + Worker + Manager
    hname = f"g5-harness-{ts}"
    s, hh = call("POST", "/v1/harnesses", ADMIN, {"name": hname})
    check("harness registered (credential returned once)",
          s == 201 and hh.get("credential"), str(hh)[:120])
    _, lst = call("GET", "/v1/harnesses", ADMIN)
    hid = next(x["id"] for x in lst["items"] if x["name"] == hname)
    roles = {"worker": ["rust", "gate5"], "manager": ["gate5"]}
    m = {}
    for tag, caps in roles.items():
        s, reg = call("POST", "/v1/members/register", hh["credential"], {
            "name": f"G5{tag.capitalize()}-{ts}", "harness_id": hid,
            "member_type": "native", "capabilities": caps})
        check(f"{tag} registered", s == 201 and reg.get("member_id") and reg.get("credential"),
              str(reg)[:120])
        m[tag] = reg
    w_id, w_cred = m["worker"]["member_id"], m["worker"]["credential"]
    mgr_id = m["manager"]["member_id"]

    # grants both ways — communication AND delegation are authorised explicitly
    granted = True
    for f, t in ((w_id, mgr_id), (mgr_id, w_id)):
        for action in ("message", "task"):
            s, _ = call("POST", "/v1/permissions", ADMIN,
                        {"from": f, "to": t, "action": action})
            granted = granted and s == 201
    check("explicit grants both ways (message + task)", granted)

    # Manager delegates a capability-matched task (5.1)
    s, t = call("POST", "/v1/tasks", m["manager"]["credential"], {
        "title": f"compute the deep-thought answer {ts}",
        "requester_id": mgr_id,
        "capability_required": "rust"})
    tid = t.get("task_id", "")
    cand_ids = [c["id"] for c in t.get("candidates", [])]
    check("task created; Worker appears in capability-matched candidates (5.1)",
          s == 201 and bool(tid) and w_id in cand_ids,
          f"status {s}, candidates: {cand_ids}")
    print(f"  (candidates: {[c.get('name') for c in t.get('candidates', [])]})")

    # admin assigns; Worker works the task over plain HTTP
    s, out = call("POST", f"/v1/tasks/{tid}/assign", ADMIN, {"member_id": w_id})
    check("admin assigned Worker (task_status=assigned)",
          s == 200 and out.get("task_status") == "assigned", str(out)[:120])

    s, out = call("POST", f"/v1/tasks/{tid}/progress", w_cred, {"detail": "thinking"})
    check("Worker reported progress (task_status=in_progress)",
          s == 200 and out.get("task_status") == "in_progress", str(out)[:120])

    s, out = call("POST", f"/v1/tasks/{tid}/complete", w_cred,
                  {"detail": "the answer is 42"})
    check("Worker completed (task_status=completed)",
          s == 200 and out.get("task_status") == "completed", str(out)[:120])

    # the fabric auto-recorded the result with provenance (5.3)
    kitem = None
    for _ in range(10):
        for k in knowledge_items(ADMIN, q="task"):   # search route first, if it exists
            if k.get("source") == f"task:{tid}":
                kitem = k
                break
        if not kitem:                                # then scan the whole fabric
            for k in knowledge_items(ADMIN):
                if k.get("source") == f"task:{tid}":
                    kitem = k
                    break
        if kitem:
            break
        time.sleep(1)
    check("fabric recorded the result with provenance source=task:<id> (5.3)",
          bool(kitem), f"no knowledge item with source task:{tid}")
    if kitem:
        blob = json.dumps(kitem.get("content", "")) + json.dumps(kitem.get("title", ""))
        check("recorded knowledge carries the answer (42)", "42" in blob, str(kitem)[:160])

    # approval workflow — human oversight is authoritative (5.4)
    ap_text = f"publish phase-5 result {ts}"
    s, sent = call("POST", "/v1/messages", w_cred, {
        "from": w_id, "to": "admin", "type": "approval.request",
        "payload": {"text": ap_text}})
    if s != 201:
        # some builds keep the strict directory check — address a real member instead
        s, sent = call("POST", "/v1/messages", w_cred, {
            "from": w_id, "to": mgr_id, "type": "approval.request",
            "payload": {"text": ap_text}})
    check("approval.request envelope accepted", s == 201, str(sent)[:120])

    ap = None
    approvals_seen = ""
    for _ in range(10):
        s, q = call("GET", "/v1/approvals", ADMIN)
        approvals_seen = json.dumps(q)[:200]
        if s == 200:
            for a in q.get("items", []):
                if a.get("status", "pending") == "pending" and (
                        a.get("from") == w_id or ap_text in json.dumps(a)):
                    ap = a
                    break
        if ap:
            break
        time.sleep(1)
    check("admin queue shows the request pending (5.4)", bool(ap), approvals_seen)

    if ap:
        aid = ap["id"]
        s, out = call("POST", f"/v1/approvals/{aid}/decide", ADMIN,
                      {"decision": "approved", "note": "phase-5 acceptance"})
        check("admin decided 'approved'", s == 200, str(out)[:120])

        resp = None
        inbox = {}
        for _ in range(10):
            s, inbox = call("GET", f"/v1/messages?to={w_id}", w_cred)
            hits = [x for x in inbox.get("items", []) if x.get("type") == "approval.response"]
            if hits:
                resp = hits[0]
                break
            time.sleep(1)
        check("approval.response landed in the requester's mailbox (5.4)", bool(resp),
              json.dumps(inbox)[:160])
        if resp:
            check("response decision is approved",
                  resp.get("payload", {}).get("decision") == "approved",
                  json.dumps(resp.get("payload", {}))[:120])
            check("response correlates to the approval (reply_to == approval id)",
                  resp.get("reply_to") == aid,
                  f"reply_to={resp.get('reply_to')!r} expected {aid!r}")

    failed = [n for n, ok in steps if not ok]
    print()
    if failed:
        print(f"GATE-FAIL: gate5 — {len(failed)} check(s) failed: {failed}")
        sys.exit(1)
    print(f"GATE-PASS: gate5 — {len(steps)}/{len(steps)} checks green. "
          f"Delegation, fabric provenance, human oversight — the collective works. Made by monkeys 🐒")


if __name__ == "__main__":
    main()
