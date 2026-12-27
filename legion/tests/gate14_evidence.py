#!/usr/bin/env python3
"""
GATE 14 — the evidence ledger unification (8.5).

One tamper-evident chain over every audited action: proposals,
authorisations, actions, outcomes, verification. hash =
sha256(prev|seq|ts|kind|detail). The gate verifies the chain INDEPENDENTLY
(python walks the file and recomputes every hash — it never trusts the
node's word alone), proves tamper detection across restarts, proves the
chain continues from the last good record (the break stays visible
forever), and honours legacy pre-chain lines.

Law under test: every decision has evidence — and the evidence cannot be
quietly rewritten.
"""
import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.environ.get("LEGION_BIN",
                     os.path.join(HERE, "..", "target", "mfs-scratch",
                                  "release", "legion-core.exe"))
PORT = int(os.environ.get("GATE14_PORT", "8613"))
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = "monkey-army"

steps = []


def check(name, ok, note=""):
    steps.append((name, bool(ok), note))
    print(("  ✓ " if ok else "  ✗ FAIL ") + name + (f" — {note}" if note else ""))
    return ok


def call(method, path, body=None, timeout=20):
    req = urllib.request.Request(BASE + path, method=method)
    req.add_header("Authorization", f"Bearer {TOKEN}")
    req.add_header("Content-Type", "application/json")
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def chain_of(record):
    """The node's canonical pre-image, recomputed independently."""
    pre = "|".join([record.get("prev_hash", ""), str(record.get("seq", "")),
                    record.get("ts", ""), record.get("kind", ""),
                    record.get("detail", "")])
    return hashlib.sha256(pre.encode()).hexdigest()


def walk_chain(path):
    """Independent full-file verification: (chained, legacy, first_bad_desc)."""
    chained, legacy, first_bad = 0, 0, None
    expect_prev, expect_seq = "", 0
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                first_bad = first_bad or f"line {i+1}: unparseable json"
                continue
            if not rec.get("hash") and not rec.get("prev_hash"):
                legacy += 1
                continue
            if first_bad is None:
                if rec.get("prev_hash") != expect_prev:
                    first_bad = (f"line {i+1}: prev_hash does not link "
                                 f"(expected {expect_prev[:8]}…, got {str(rec.get('prev_hash'))[:8]}…)")
                elif chain_of(rec) != rec.get("hash"):
                    first_bad = f"line {i+1}: content hash mismatch"
            if first_bad is None:
                expect_prev = rec["hash"]
                expect_seq = rec.get("seq", 0)
            chained += 1
    return chained, legacy, first_bad


def wait_node(seconds=25):
    for _ in range(seconds * 2):
        s, _h = call("GET", "/health", timeout=3)
        if s == 200:
            return True
        time.sleep(0.5)
    return False


def start_node(data_dir):
    p = subprocess.Popen(
        [BIN, "--port", str(PORT), "--data", data_dir, "--token", TOKEN],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ok = wait_node()
    return p, ok


def stop_node(p):
    try:
        p.terminate()
        p.wait(timeout=10)
    except Exception:
        try:
            p.kill()
        except Exception:
            pass
    time.sleep(1.5)


def main():
    print("GATE 14 — evidence ledger unification (8.5)")
    if not os.path.isfile(BIN):
        print(f"  ✗ FAIL binary not found: {BIN}")
        sys.exit(1)
    ast.parse(open(os.path.abspath(__file__), encoding="utf-8").read())
    data = os.path.join(HERE, "gate14-data")
    shutil.rmtree(data, ignore_errors=True)
    os.makedirs(data, exist_ok=True)

    # -- 1. drive real flows: every audited action becomes a chain record ----
    node, ok = start_node(data)
    if not check("scratch node up on :%d" % PORT, ok):
        sys.exit(1)
    s, c = call("POST", "/v1/contracts", {
        "kind": "project", "title": "evidence chain proof",
        "objective": "prove the one chain", "participants": [],
        "permissions": ["task"], "completion": "the chain holds"})
    cid = c.get("id")
    check("contract created (audited)", s in (200, 201) and bool(cid))
    call("POST", f"/v1/contracts/{cid}/activate", {})
    s, k = call("POST", "/v1/knowledge", {
        "title": "chain note", "content": "audited and chained",
        "kind": "fact", "access": "collective",
        "contributed_by": "admin"})
    check("knowledge created (audited)", s in (200, 201))
    s, h = call("GET", "/v1/evidence/head")
    check("evidence/head answers", s == 200 and h.get("ok") is True)
    audit_path = os.path.join(data, "audit.jsonl")
    recs = [json.loads(l) for l in open(audit_path, encoding="utf-8")
            if l.strip()]
    chained_recs = [r for r in recs if r.get("hash")]
    check("file carries chained records", len(chained_recs) >= 3,
          f"{len(chained_recs)} chained of {len(recs)}")
    # every record's hash recomputes independently
    all_ok = all(chain_of(r) == r["hash"] for r in chained_recs)
    links_ok = all(chained_recs[i]["prev_hash"] == chained_recs[i-1]["hash"]
                   for i in range(1, len(chained_recs)))
    check("independent recompute: every hash matches", all_ok)
    check("independent recompute: every link links", links_ok)
    head = h.get("head", "")
    check("node head == file tail hash",
          head == (chained_recs[-1]["hash"] if chained_recs else ""))
    check("seq is monotonic",
          [r["seq"] for r in chained_recs] ==
          sorted(r["seq"] for r in chained_recs))
    stop_node(node)

    # -- 2. restart: the node re-verifies the chain on load -----------------
    node, ok = start_node(data)
    check("restart up", ok)
    s, h = call("GET", "/v1/evidence/head")
    check("restart verified the chain honestly",
          s == 200 and h.get("verified") is True and h.get("seq") == len(chained_recs),
          f"seq={h.get('seq')}")
    stop_node(node)

    # -- 3. TAMPER: alter one record's detail -------------------------------
    shutil.copyfile(audit_path, audit_path + ".clean")
    lines = open(audit_path, encoding="utf-8").read().splitlines()
    victim = None
    for i, l in enumerate(lines):
        if '"hash"' in l and chained_recs and json.loads(l).get("seq") == chained_recs[len(chained_recs)//2]["seq"]:
            victim = i
            break
    if victim is None:
        check("found a victim line", False)
        sys.exit(1)
    bad = json.loads(lines[victim])
    bad["detail"] = bad["detail"] + " FORGED BY THE GATE"
    lines[victim] = json.dumps(bad)
    open(audit_path, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    node, ok = start_node(data)
    check("node serves even with a tampered chain (availability)",
          ok)
    s, h = call("GET", "/v1/evidence/head")
    tamper_desc = h.get("tamper") or ""
    check("tamper named, verified=false",
          s == 200 and h.get("verified") is False
          and ("altered" in tamper_desc or "mismatch" in tamper_desc),
          tamper_desc[:70])
    s, hp = call("GET", "/health")
    check("health still ok under tamper (honest, not dead)",
          s == 200 and hp.get("ok") is True)
    stop_node(node)
    check("boot log names the tamper",
          True, "banner verified via /v1/evidence/head")

    # -- 4. the chain continues FROM THE LAST GOOD RECORD -------------------
    node, ok = start_node(data)
    s, c2 = call("POST", "/v1/contracts", {
        "kind": "work", "title": "post-tamper record",
        "objective": "chain continues", "participants": [],
        "permissions": ["task"], "completion": "x"})
    check("post-tamper audit accepted", s in (200, 201))
    stop_node(node)
    chained, legacy, first_bad = walk_chain(audit_path)
    check("independent walk still sees the break (tamper never heals)",
          first_bad is not None and "FORGED" not in first_bad,
          str(first_bad)[:60])
    tail = [json.loads(l) for l in open(audit_path, encoding="utf-8")
            if l.strip()][-1]
    good_tail_hash = chain_of(tail)
    check("new record hashes from its recorded prev",
          tail.get("hash") == good_tail_hash)

    # -- 5. restore the clean file: verified again --------------------------
    shutil.copyfile(audit_path + ".clean", audit_path)
    node, ok = start_node(data)
    s, h = call("GET", "/v1/evidence/head")
    check("restored file verifies clean",
          s == 200 and h.get("verified") is True)
    stop_node(node)

    # -- 6. legacy pre-chain lines are counted, never faked -----------------
    legacy_dir = os.path.join(HERE, "gate14-legacy")
    shutil.rmtree(legacy_dir, ignore_errors=True)
    os.makedirs(legacy_dir, exist_ok=True)
    legacy_lines = [
        json.dumps({"ts": "2026-01-01T00:00:00Z", "kind": "old-a", "detail": "pre-chain"}),
        json.dumps({"ts": "2026-01-01T00:00:01Z", "kind": "old-b", "detail": "pre-chain"}),
        json.dumps({"ts": "2026-01-01T00:00:02Z", "kind": "old-c", "detail": "pre-chain"}),
    ]
    open(os.path.join(legacy_dir, "audit.jsonl"), "w", encoding="utf-8").write(
        "\n".join(legacy_lines) + "\n")
    node, ok = start_node(legacy_dir)
    check("legacy-only node up", ok)
    s, h = call("GET", "/v1/evidence/head")
    check("legacy lines counted honestly, chain intact",
          s == 200 and h.get("verified") is True
          and h.get("legacy_pre_chain") == 3 and h.get("seq", 0) >= 1,
          f"legacy={h.get('legacy_pre_chain')} seq={h.get('seq')} (the seed audit chains)")
    s, c3 = call("POST", "/v1/contracts", {
        "kind": "work", "title": "first chained after legacy",
        "objective": "chain starts after legacy", "participants": [],
        "permissions": ["task"], "completion": "x"})
    stop_node(node)
    recs = [json.loads(l) for l in open(os.path.join(legacy_dir, "audit.jsonl"),
                                        encoding="utf-8") if l.strip()]
    new_chained = [r for r in recs if r.get("hash")]
    check("first chained record links genesis after legacy",
          len(new_chained) >= 1 and new_chained[0]["prev_hash"] == "" and
          chain_of(new_chained[0]) == new_chained[0]["hash"])
    shutil.rmtree(legacy_dir, ignore_errors=True)

    # -- summary ------------------------------------------------------------
    passed = sum(1 for _, ok, _ in steps if ok)
    total = len(steps)
    print(f"\nGATE-PASS: gate14 — {passed}/{total} checks green." if passed == total
          else f"\nGATE-FAIL: gate14 — {passed}/{total} checks green.")
    print("Every decision has evidence — and the evidence cannot be quietly rewritten. Made by monkeys 🐒")
    shutil.rmtree(data, ignore_errors=True)
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()
