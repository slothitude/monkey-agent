#!/usr/bin/env python3
"""LEGION Gate 6 — knowledge ACL acceptance (ROADMAP 6.x, spec §42 spirit).

One fresh harness, three members: OwnerA, OwnerB, Outsider.
OwnerA contributes three items under its own member credential
(contributed_by is included in the body — provenance is mandatory):

  - one "collective"    — the whole collective reads it;
  - one "private"       — only OwnerA reads it;
  - one "project:alpha" — project-scoped visibility.

Assertions (full list + defensive client-side filtering; the search route
shape may differ between builds, so /v1/knowledge/search?q= is probed but
ACL verdicts are made on the complete list each principal sees):
  - Outsider's list contains the collective item's title;
  - Outsider's list does NOT contain the private or the project title;
  - OwnerA sees all three of their own.

Runs against the LIVE node. Prints GATE-PASS: gate6 on success.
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
    Callers filter client-side on titles either way."""
    if q:
        s, d = call("GET", f"/v1/knowledge/search?q={q}", token)
        if s == 200 and isinstance(d, dict):
            return d.get("items", [])
        s, d = call("GET", f"/v1/knowledge?q={q}", token)
    else:
        s, d = call("GET", "/v1/knowledge", token)
    return d.get("items", []) if s == 200 and isinstance(d, dict) else []


def titles_of(items):
    return {k.get("title") for k in items}


def main():
    ts = int(time.time())

    # the live node must be up
    s, h = call("GET", "/health")
    check("live node up", s == 200 and h.get("ok"), str(h)[:120])

    # fresh harness + OwnerA / OwnerB / Outsider
    hname = f"g6-harness-{ts}"
    s, hh = call("POST", "/v1/harnesses", ADMIN, {"name": hname})
    check("harness registered (credential returned once)",
          s == 201 and hh.get("credential"), str(hh)[:120])
    _, lst = call("GET", "/v1/harnesses", ADMIN)
    hid = next(x["id"] for x in lst["items"] if x["name"] == hname)
    m = {}
    for tag in ("OwnerA", "OwnerB", "Outsider"):
        s, reg = call("POST", "/v1/members/register", hh["credential"], {
            "name": f"G6{tag}-{ts}", "harness_id": hid,
            "member_type": "native", "capabilities": ["gate6"]})
        check(f"{tag} registered", s == 201 and reg.get("member_id") and reg.get("credential"),
              str(reg)[:120])
        m[tag] = reg
    a_id, a_cred = m["OwnerA"]["member_id"], m["OwnerA"]["credential"]

    # OwnerA contributes the three visibility tiers under its own credential
    titles = {
        "collective": f"Gate6 collective fact {ts}",
        "private":    f"Gate6 private fact {ts}",
        "project":    f"Gate6 project fact {ts}",
    }
    spec = (
        ("collective", "collective",    "visible to every member of the collective"),
        ("private",    "private",       "only OwnerA may read this"),
        ("project",    "project:alpha", "scoped to project alpha"),
    )
    posted = True
    for key, access, content in spec:
        s, out = call("POST", "/v1/knowledge", a_cred, {
            "title": titles[key], "content": content, "kind": "fact",
            "tags": ["gate6", f"gate6-{ts}"], "access": access,
            "contributed_by": a_id})
        if s != 201:
            posted = False
            print(f"  (POST /v1/knowledge access={access} -> {s} {str(out)[:100]})")
    check("OwnerA contributed collective + private + project:alpha items", posted)

    # Outsider's view: collective visible, private and project NOT leaked.
    # ACL verdicts use the FULL list (a narrowed q-search could hide the
    # private item for the wrong reason and fake a pass).
    outs = knowledge_items(m["Outsider"]["credential"])
    seen = titles_of(outs)
    check("Outsider sees the collective item", titles["collective"] in seen,
          f"{len(outs)} items visible")
    check("Outsider CANNOT see the private item", titles["private"] not in seen,
          "private title leaked")
    check("Outsider CANNOT see the project:alpha item", titles["project"] not in seen,
          "project title leaked")

    # OwnerA sees all three of their own
    own = titles_of(knowledge_items(a_cred))
    check("OwnerA sees all three of their own items",
          all(titles[k] in own for k in ("collective", "private", "project")),
          f"missing: {[titles[k] for k in ('collective', 'private', 'project') if titles[k] not in own]}")

    # OwnerB exists in the same harness (second member of the collective);
    # their view is printed for the record but asserted nowhere — the §42
    # contract fixes assertions on Outsider and OwnerA only.
    b_seen = titles_of(knowledge_items(m["OwnerB"]["credential"]))
    print(f"  (OwnerB sees {len(b_seen)} items; project visible: {titles['project'] in b_seen})")

    failed = [n for n, ok in steps if not ok]
    print()
    if failed:
        print(f"GATE-FAIL: gate6 — {len(failed)} check(s) failed: {failed}")
        sys.exit(1)
    print(f"GATE-PASS: gate6 — {len(steps)}/{len(steps)} checks green. "
          f"Collective knowledge is shared, private knowledge is not. Made by monkeys 🐒")


if __name__ == "__main__":
    main()
