#!/usr/bin/env python3
"""LEGION Gate 8 — the contract layer (contract governance slice 1).

Proves that promises in LEGION are governed objects, not vibes:
  1. two members assimilated through the harness flow (ids captured);
  2. a project contract creates as a draft with its body echoed back;
  3. the kernel refuses to delegate on a draft contract (403 naming it);
  4. activation flips draft -> active;
  5. delegation creates a real task, assigned to the participant;
  6. delegating to a non-participant is refused (403 naming the rule);
  7. prohibitions bite even on a substring match (403 naming the rule);
  8. a child contract dies with its parent — cancel cascades, audited;
  9. the fulfil law: no evidence -> 409, evidence -> fulfilled;
 10. the breach law: breach marks the contract and poisons its participants;
 11. executive state gains contracts counts and keeps history/ledger intact.

Runs against the LIVE node. Prints GATE-PASS: gate8 on success.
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
    except urllib.error.URLError as e:
        return 0, {"error": str(e)}


def err_text(d):
    """The kernel's refusal text, wherever in the body it is carried."""
    if isinstance(d, dict):
        for key in ("error", "message", "detail", "reason"):
            if isinstance(d.get(key), str) and d[key]:
                return d[key]
        return json.dumps(d)
    return str(d)


def names_rule(d, *words):
    """True when a refusal names one of the kernel's rule words."""
    text = err_text(d).lower()
    return any(w in text for w in words)


def member_id_of(reg, name):
    """Parse the member id from the register response when it carries one,
    else find the fresh member by name in the admin member list."""
    mid = reg.get("member_id") if isinstance(reg, dict) else None
    if mid:
        return mid
    _, d = call("GET", "/v1/members", ADMIN)
    items = d.get("items", []) if isinstance(d, dict) else []
    hit = next((x for x in items if x.get("name") == name), None)
    if hit:
        return hit.get("id")
    _, d2 = call("GET", "/v1/discovery", ADMIN)  # older builds list via discovery
    items2 = d2.get("items", []) if isinstance(d2, dict) else []
    hit2 = next((x for x in items2 if x.get("name") == name), None)
    return hit2.get("id") if hit2 else None


def child_count_of(rec):
    """A list row carries the child count (child_count; the detail view may
    instead carry a children list) — read either shape honestly."""
    if not isinstance(rec, dict):
        return None
    if "child_count" in rec:
        return rec.get("child_count")
    kids = rec.get("children")
    return len(kids) if isinstance(kids, list) else None


def main():
    ts = int(time.time())
    print("Gate 8 — Contracts (contract governance slice 1)")

    # ---- 0. the live node --------------------------------------------------
    s, h = call("GET", "/health")
    check("live node up", s == 200 and bool(h.get("ok")), f"status {s}: {str(h)[:120]}")

    # ---- 1. harness + the two participants ---------------------------------
    hname = f"gate8-harness-{ts}"
    s, hh = call("POST", "/v1/harnesses", ADMIN, {"name": hname})
    check("harness registered (credential returned once)",
          s == 201 and bool(hh.get("credential")), f"status {s}: {str(hh)[:120]}")
    _, lst = call("GET", "/v1/harnesses", ADMIN)
    hid = hh.get("harness_id") or next(
        (x.get("id") for x in lst.get("items", []) if x.get("name") == hname), None)
    check("harness id resolved (register echo or GET /v1/harnesses)",
          bool(hid), str(lst)[:160])
    if not (hh.get("credential") and hid):
        print("GATE-FAIL: gate8 — could not stand up the harness")
        sys.exit(1)
    hcred = hh["credential"]

    def make_member(name, caps):
        s, reg = call("POST", "/v1/members/register", hcred, {
            "name": name, "harness_id": hid, "member_type": "native",
            "capabilities": caps})
        return s, reg, member_id_of(reg, name)

    n1, n2 = f"G8Coder-{ts}", f"G8Scout-{ts}"
    s, r1, m1 = make_member(n1, ["coding", "gate8"])
    check("member one assimilated (coding/gate8, credential issued)",
          s == 201 and bool(m1) and bool(r1.get("credential")),
          f"status {s}: {str(r1)[:120]} id={m1}")
    s, r2, m2 = make_member(n2, ["research", "gate8"])
    check("member two assimilated (research/gate8, credential issued)",
          s == 201 and bool(m2) and bool(r2.get("credential")),
          f"status {s}: {str(r2)[:120]} id={m2}")
    if not (m1 and m2):
        print("GATE-FAIL: gate8 — could not assimilate the two participants")
        sys.exit(1)

    # ---- 2. the project contract -------------------------------------------
    s, c = call("POST", "/v1/contracts", ADMIN, {
        "kind": "project", "title": "Build the website",
        "objective": "ship the collective's public site",
        "participants": [m1, m2],
        "obligations": ["design the pages", "deploy the static build"],
        "permissions": ["task"],
        "prohibitions": ["delete production database"],
        "conditions": ["review before deploy"],
        "completion": "site deployed and tested"})
    check("project contract created (201 with an id)",
          s == 201 and bool(c.get("id")), f"status {s}: {str(c)[:160]}")
    pid = c.get("id")
    check("record echoes kind/title and is born a draft",
          c.get("kind") == "project" and c.get("title") == "Build the website"
          and c.get("status") == "draft",
          f"kind={c.get('kind')} title={c.get('title')!r} status={c.get('status')}")
    if not pid:
        print("GATE-FAIL: gate8 — the project contract did not create; "
              "nothing downstream can be proven")
        sys.exit(1)
    s, rec = call("GET", f"/v1/contracts/{pid}", ADMIN)
    check("GET detail returns the stored draft record",
          s == 200 and rec.get("id") == pid and rec.get("status") == "draft",
          f"status {s}: {str(rec)[:140]}")

    # ---- 3. the kernel refuses a draft contract -----------------------------
    s, d0 = call("POST", f"/v1/contracts/{pid}/delegate", ADMIN, {
        "member_id": m1, "title": "Premature task",
        "description": "delegation attempt before activation"})
    check("delegate on a DRAFT contract refused (403 naming draft/inactive)",
          s == 403 and names_rule(d0, "draft", "inactive", "not active", "activat"),
          f"status {s}: {err_text(d0)[:140]}")

    # ---- 4. activation ------------------------------------------------------
    s, a = call("POST", f"/v1/contracts/{pid}/activate", ADMIN, {})
    check("activate accepted (200)", s == 200, f"status {s}: {str(a)[:120]}")
    s, rec2 = call("GET", f"/v1/contracts/{pid}", ADMIN)
    check("contract is now ACTIVE", s == 200 and rec2.get("status") == "active",
          f"status={rec2.get('status')} (http {s})")

    # ---- 5. delegation becomes a real task ----------------------------------
    s, dl = call("POST", f"/v1/contracts/{pid}/delegate", ADMIN, {
        "member_id": m1, "title": "Research the design",
        "description": "gather the palette, typography and layout the site needs"})
    check("delegate on the active contract succeeds (200)",
          s == 200, f"status {s}: {err_text(dl)[:140]}")
    _, tv = call("GET", "/v1/tasks", ADMIN)
    titems = tv.get("items", []) if isinstance(tv, dict) else []
    hit = [t for t in titems
           if t.get("assignee_id") == m1
           and "research the design" in str(t.get("title", "")).lower()]
    check("the delegated task exists, assigned to the participant", bool(hit),
          f"looking for 'Research the design' assigned to {m1} "
          f"among {len(titems)} tasks")

    # ---- 6. non-participants stay outside -----------------------------------
    n3 = f"G8Outsider-{ts}"
    s, r3, m3 = make_member(n3, ["testing", "gate8"])
    check("third member assimilated (kept OUT of the contract)",
          s == 201 and bool(m3), f"status {s}: {str(r3)[:120]} id={m3}")
    s, d3 = call("POST", f"/v1/contracts/{pid}/delegate", ADMIN, {
        "member_id": m3 or "gate8-no-such-member", "title": "Sneak the outsider in",
        "description": "non-participant delegation attempt"})
    check("delegate to a NON-participant refused (403 naming the participant rule)",
          s == 403 and names_rule(d3, "participant"),
          f"status {s}: {err_text(d3)[:140]}")

    # ---- 7. prohibitions bite even on a substring ---------------------------
    s, d4 = call("POST", f"/v1/contracts/{pid}/delegate", ADMIN, {
        "member_id": m1, "title": "delete production database backup",
        "description": "substring prohibition probe"})
    check("PROHIBITED action refused (403 naming prohibition, substring match)",
          s == 403 and names_rule(d4, "prohibit", "forbidden"),
          f"status {s}: {err_text(d4)[:140]}")

    # ---- 8. nested loops: children inherit the parent's fate ----------------
    s, child = call("POST", "/v1/contracts", ADMIN, {
        "kind": "work", "title": "Write the homepage copy",
        "objective": "first governed slice of the website project",
        "participants": [m2], "obligations": ["draft the copy"],
        "permissions": ["task"], "prohibitions": [], "conditions": [],
        "completion": "copy merged", "parent_id": pid})
    check("child contract created under the project (201)",
          s == 201 and bool(child.get("id")), f"status {s}: {str(child)[:140]}")
    cid = child.get("id")
    _, lc = call("GET", "/v1/contracts", ADMIN)
    citems = lc.get("items", []) if isinstance(lc, dict) else []
    proj_row = next((x for x in citems if x.get("id") == pid), None)
    child_row = next((x for x in citems if x.get("id") == cid), None)
    check("list is newest-first (the fresh child leads)",
          bool(citems) and (citems[0] or {}).get("id") == cid,
          f"first id={(citems[0] or {}).get('id') if citems else None}, expected {cid}")
    check("list rows carry parent_id + child count (project shows 1 child)",
          child_count_of(proj_row) == 1 and child_row is not None
          and child_row.get("parent_id") == pid,
          f"project child_count={child_count_of(proj_row)}; child parent_id="
          f"{child_row.get('parent_id') if child_row else None}")
    s, cx = call("POST", f"/v1/contracts/{pid}/cancel", ADMIN, {})
    check("project cancelled", s == 200, f"status {s}: {str(cx)[:120]}")
    s, krec = call("GET", f"/v1/contracts/{cid}", ADMIN)
    check("cancel CASCADES — the child contract is cancelled too",
          s == 200 and krec.get("status") == "cancelled",
          f"child status={krec.get('status')} (http {s})")
    _, act = call("GET", "/v1/activity", ADMIN)
    check("the cascade is audited (contract-cascade in the activity feed)",
          "cascade" in json.dumps(act).lower(), "no 'cascade' found in /v1/activity")

    # ---- 9. the fulfil law: no evidence, no fulfilment ----------------------
    s, fc = call("POST", "/v1/contracts", ADMIN, {
        "kind": "work", "title": f"Polish the footer {ts}",
        "objective": "a small governed unit of work",
        "participants": [m1], "obligations": [], "permissions": ["task"],
        "prohibitions": [], "conditions": [], "completion": "footer polished"})
    fid = fc.get("id") if s == 201 else None
    check("fulfil-law contract created", s == 201 and bool(fid),
          f"status {s}: {str(fc)[:120]}")
    if not fid:
        print("GATE-FAIL: gate8 — could not mint the fulfil-law contract")
        sys.exit(1)
    call("POST", f"/v1/contracts/{fid}/activate", ADMIN, {})
    s, f0 = call("POST", f"/v1/contracts/{fid}/fulfil", ADMIN, {})
    check("fulfil with NO evidence refused (409)",
          s == 409, f"status {s}: {err_text(f0)[:120]}")
    s, ev = call("POST", f"/v1/contracts/{fid}/evidence", ADMIN,
                 {"item": "footer reviewed on staging — screenshots attached"})
    check("evidence appended", s in (200, 201), f"status {s}: {str(ev)[:120]}")
    s, frec = call("GET", f"/v1/contracts/{fid}", ADMIN)
    evs = frec.get("evidence") if isinstance(frec, dict) else None
    check("the evidence list holds the timestamped item", isinstance(evs, list) and bool(evs),
          f"evidence={str(evs)[:120]}")
    s, f1 = call("POST", f"/v1/contracts/{fid}/fulfil", ADMIN, {})
    check("fulfil WITH evidence succeeds (200)", s == 200,
          f"status {s}: {err_text(f1)[:120]}")
    s, frec2 = call("GET", f"/v1/contracts/{fid}", ADMIN)
    check("contract status is FULFILLED", s == 200 and frec2.get("status") == "fulfilled",
          f"status={frec2.get('status')} (http {s})")

    # ---- 10. the breach law --------------------------------------------------
    s, bc = call("POST", "/v1/contracts", ADMIN, {
        "kind": "work", "title": f"Ship the release notes {ts}",
        "objective": "governed work that this test will breach",
        "participants": [m2], "obligations": [], "permissions": ["task"],
        "prohibitions": [], "conditions": [], "completion": "notes shipped"})
    bid = bc.get("id") if s == 201 else None
    check("breach-law contract created", s == 201 and bool(bid),
          f"status {s}: {str(bc)[:120]}")
    if not bid:
        print("GATE-FAIL: gate8 — could not mint the breach-law contract")
        sys.exit(1)
    call("POST", f"/v1/contracts/{bid}/activate", ADMIN, {})
    s, br = call("POST", f"/v1/contracts/{bid}/breach", ADMIN, {"reason": "test"})
    check("breach accepted (200)", s == 200, f"status {s}: {err_text(br)[:120]}")
    s, brec = call("GET", f"/v1/contracts/{bid}", ADMIN)
    check("contract status is BREACHED", s == 200 and brec.get("status") == "breached",
          f"status={brec.get('status')} (http {s})")
    s, d5 = call("POST", f"/v1/contracts/{bid}/delegate", ADMIN, {
        "member_id": m2, "title": "Task into a breached contract",
        "description": "breach-poisoning probe"})
    check("delegating into a BREACHED contract refused (403 naming breached)",
          s == 403 and names_rule(d5, "breach"),
          f"status {s}: {err_text(d5)[:140]}")

    # ---- 11. the executive sees the contract layer ---------------------------
    s, st = call("GET", "/v1/executive/state", ADMIN)
    col0 = st.get("collective") if isinstance(st, dict) else {}
    cc = (col0 or {}).get("contracts")
    check("executive state carries contracts counts (active/draft/breached)",
          s == 200 and isinstance(cc, dict)
          and all(k in cc for k in ("active", "draft", "breached"))
          and all(isinstance(cc[k], int) for k in ("active", "draft", "breached")),
          f"status {s}: contracts={str(cc)[:140]}")
    col = st.get("collective") if isinstance(st, dict) else None
    check("collective self-state fields still intact",
          isinstance(col, dict) and all(
              k in col for k in ("tasks", "members", "approvals_pending",
                                 "knowledge_items", "uncertainties")),
          str(col)[:140])
    check("executive ledger still present in state",
          isinstance(st.get("ledger"), dict) if isinstance(st, dict) else False,
          str(st.get("ledger") if isinstance(st, dict) else None)[:120])
    s, hist = call("GET", "/v1/executive/history", ADMIN)
    hitems = hist.get("items", []) if isinstance(hist, dict) else hist
    check("executive history still readable",
          s == 200 and isinstance(hitems, list), f"status {s}: {str(hist)[:120]}")

    failed = [n for n, ok in steps if not ok]
    print()
    if failed:
        print(f"GATE-FAIL: gate8 — {len(failed)} failed: {failed}")
        sys.exit(1)
    print(f"GATE-PASS: gate8 — {len(steps)}/{len(steps)} checks green. "
          f"Contracts govern, delegate, cascade, fulfil and breach. Made by monkeys 🐒")


if __name__ == "__main__":
    main()
