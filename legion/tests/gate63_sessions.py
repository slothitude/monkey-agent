#!/usr/bin/env python3
"""LEGION gate 6.3 — conversation ingestion (monkey sessions -> fabric).

A fake sessions dir (tests/home63/sessions/) is seeded with Monkey session
files in the EXACT shape minion-rs/src/sessions.rs persists: flat
<id>.json files of {id, messages:[{role, content}], title, model,
created_at, updated_at, cwd}. Then:

  1. a fresh member ingests them via session_ingest.ingest_sessions —
     one knowledge item per session: kind "conversation", tags ["session"],
     access "private", source "session:<id>";
  2. an immediate re-run skips everything (content-hash state, no
     duplicates);
  3. one session file changes — it is re-ingested as a NEW item with the
     same source (the node has no knowledge update/delete route; the
     newest digest is the one to trust — asserted honestly below);
  4. a second fresh member's list shows NO session items — private ACLs
     hold for conversation ingestion too.

Runs against the LIVE node. Prints GATE-PASS: gate63 on success.
"""
import json
import os
import shutil
import sys
import time
import urllib.request
import urllib.error

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))  # session_ingest
import session_ingest  # noqa: E402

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


def write_session(sdir, sid, title, turns, model="claude-monkey-1"):
    """One Monkey session file, field names straight from sessions.rs."""
    now = time.time()
    data = {"id": sid, "messages": turns, "title": title, "model": model,
            "created_at": now, "updated_at": now, "cwd": str(sdir)}
    with open(os.path.join(sdir, f"{sid}.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    return data


def session_sources(items, sids):
    """Knowledge items whose source is session:<one of ours>."""
    want = {f"session:{s}" for s in sids}
    return [k for k in items if k.get("source") in want]


def main():
    ts = int(time.time())

    # the live node must be up
    s, h = call("GET", "/health")
    check("live node up", s == 200 and h.get("ok"), str(h)[:120])

    # ---- the fake sessions dir (exact sessions.rs shape) -----------------
    home = os.path.join(HERE, "home63")
    sdir = os.path.join(home, "sessions")
    shutil.rmtree(home, ignore_errors=True)
    os.makedirs(sdir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(ts))
    sids = [f"{stamp}-{ts & 0xffffff:06x}{i}" for i in ("a", "b", "c")]
    write_session(sdir, sids[0], "How do I reach the collective?", [
        {"role": "system", "content": "You are Monkey."},
        {"role": "user", "content": "How do I reach the collective?"},
        {"role": "assistant", "content": "Set MINION_LEGION_URL and the connector assimilates you."},
    ])
    write_session(sdir, sids[1], "Gate 6 planning 🐒", [
        {"role": "user", "content": "What is left in gate 6?"},
        {"role": "assistant", "content": "6.3 conversation ingestion — sessions become fabric."},
        {"role": "user", "content": "Who sees them?"},
        {"role": "assistant", "content": "Chat history is private by default (6.2 ACLs)."},
    ])
    write_session(sdir, sids[2], "", [  # untitled session — title falls back to id
        {"role": "user", "content": "ping"},
    ])
    check("fake sessions seeded (3 files, sessions.rs shape)",
          all(os.path.isfile(os.path.join(sdir, f"{s}.json")) for s in sids))

    # ---- fresh harness + owner + outsider (standard flow) ----------------
    hname = f"g63-harness-{ts}"
    s, hh = call("POST", "/v1/harnesses", ADMIN, {"name": hname})
    check("harness registered", s == 201 and hh.get("credential"), str(hh)[:120])
    _, lst = call("GET", "/v1/harnesses", ADMIN)
    hid = next(x["id"] for x in lst["items"] if x["name"] == hname)
    m = {}
    for tag in ("Owner", "Outsider"):
        s, reg = call("POST", "/v1/members/register", hh["credential"], {
            "name": f"G63{tag}-{ts}", "harness_id": hid,
            "member_type": "native", "capabilities": ["gate63"]})
        check(f"{tag} registered", s == 201 and reg.get("member_id") and reg.get("credential"),
              str(reg)[:120])
        m[tag] = reg
    o_id, o_cred = m["Owner"]["member_id"], m["Owner"]["credential"]

    # ---- 1: ingest -> one private conversation item per session ----------
    out = session_ingest.ingest_sessions(sdir, URL, o_cred,
                                         contributed_by=o_id)
    check("first ingest: 3 ingested, 0 errors",
          out["ingested"] == 3 and not out["errors"], str(out)[:160])

    _, mine = call("GET", "/v1/knowledge", o_cred)
    items = session_sources(mine.get("items", []), sids)
    check("owner sees 3 items with source session:<id>", len(items) == 3,
          f"got {len(items)} of {len(mine.get('items', []))} total")
    check("items are kind=conversation, access=private, tagged session",
          all(k.get("kind") == "conversation" and k.get("access") == "private"
              and "session" in k.get("tags", []) for k in items),
          str([(k.get("kind"), k.get("access"), k.get("tags")) for k in items])[:160])
    check("titles are 'session: <title or id>'",
          all(k.get("title", "").startswith("session: ") for k in items),
          str([k.get("title") for k in items])[:160])

    # ---- 2: re-run -> everything skipped, no duplicates -------------------
    out = session_ingest.ingest_sessions(sdir, URL, o_cred,
                                         contributed_by=o_id)
    _, mine2 = call("GET", "/v1/knowledge", o_cred)
    n2 = len(session_sources(mine2.get("items", []), sids))
    check("re-run: 3 skipped, 0 ingested (content-hash state)",
          out["skipped"] == 3 and out["ingested"] == 0, str(out)[:160])
    check("no duplicates after re-run (still 3 session items)", n2 == 3,
          f"got {n2}")

    # ---- 3: a changed session is re-ingested (honest: NEW item) ----------
    p = os.path.join(sdir, f"{sids[1]}.json")
    with open(p, encoding="utf-8") as f:
        data = json.load(f)
    data["messages"].append({"role": "user",
                             "content": "Update after review: ingestion landed."})
    data["updated_at"] = time.time()
    with open(p, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    out = session_ingest.ingest_sessions(sdir, URL, o_cred,
                                         contributed_by=o_id)
    _, mine3 = call("GET", "/v1/knowledge", o_cred)
    items3 = session_sources(mine3.get("items", []), sids)
    fresh = [k for k in items3
             if k.get("source") == f"session:{sids[1]}"
             and "Update after review" in k.get("content", "")]
    check("changed session re-ingested, unchanged two skipped",
          out["ingested"] == 1 and out["skipped"] == 2, str(out)[:160])
    check("changed session carries a NEW item with the same source "
          "(no update route — newest digest co-exists with the stale one)",
          len(items3) >= 3 and bool(fresh), f"{len(items3)} session items; "
          f"fresh-digest found: {bool(fresh)}")
    print("  (honest note: 6.3 replaces-by-republication — the state skips "
          "unchanged files; a changed session CONTRIBUTES A NEW item with the "
          "same source 'session:<id>' since the node offers no knowledge "
          "update/delete; readers trust the newest digest)")

    # ---- 4: ACL — a second member sees NO private session items ----------
    _, theirs = call("GET", "/v1/knowledge", m["Outsider"]["credential"])
    leaked = [k for k in theirs.get("items", [])
              if str(k.get("source", "")).startswith("session:")]
    check("outsider sees NO session items (private ACLs hold)", not leaked,
          f"{len(leaked)} leaked: {[k.get('source') for k in leaked][:5]}")

    failed = [n for n, ok in steps if not ok]
    print()
    if failed:
        print(f"GATE-FAIL: gate63 — {len(failed)} failed: {failed}")
        sys.exit(1)
    print(f"GATE-PASS: gate63 — {len(steps)}/{len(steps)} checks green. "
          f"Monkey chats become private fabric, once per change. "
          f"Made by monkeys 🐒")


if __name__ == "__main__":
    main()
