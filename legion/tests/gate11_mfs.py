#!/usr/bin/env python3
"""LEGION Gate 11 — the Monkey Fingerprinting System (MFS v1).

One fingerprint format, two identity outcomes (owner canon):
  REPLICATE — the SAME monkey restored on a new device/harness: same
   permanent id (identity continuity: private fabric items stay attached),
   NEW credentials issued once — never copied;
  CLONE — a NEW monkey: new permanent id, traits inherited, ZERO permission
   grants (default-deny birthright), optional knowledge inheritance
   (collective/project only — the parent's private memory is the parent's
   mind).

Proves:
   1. harness + member assimilated (gate9 pattern), personality patched
      through the members PATCH route (admin-governed trait map);
   2. export: the blueprint carries format/version/identity/personality/
      capabilities/appearance/inheritance/integrity — and NO credential-
      shaped material anywhere in the JSON (swept);
   3. REPLICATE: suspend → import replicate → 200 with the SAME member_id,
      admin_status back to active, a NEW credential that WORKS (member-
      authed call) while the OLD credential is dead, and the private
      knowledge item still readable by the same id;
   4. CLONE: import clone {inherit_knowledge} → 200, NEW id ≠ original,
      parent_id == original, capabilities inherited, collective knowledge
      copied with "inherited: " titles (count matches), PRIVATE items NOT
      copied, and the clone default-denied messaging the parent;
   5. lineage surface: /v1/members/{id}/lineage for parent and child;
   6. NEGATIVE law: tampered capability byte + kept sig → 403 signature
      invalid; forged signed_by → 409 cross-node refused honestly;
      replicate a nonexistent id → 409; replicate a revoked monkey → 403;
      import with a member credential → 403 (admin-only).

The kernel's refusal ORDER is honest by design: the semantic gates
(cross-node signed_by, unknown monkey, revoked) fire BEFORE the
cryptographic gate so the refusal names the true cause — the signature
still gates every mutation.

Runs against the LIVE node (:8601). Prints GATE-PASS: gate11 on success.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import urllib.error

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

URL = os.environ.get("LEGION_URL", "http://127.0.0.1:8601")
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


def main():
    ts = int(time.time())
    print("Gate 11 — the monkey fingerprinting system (REPLICATE the same monkey / CLONE a new one)")

    s, h = call("GET", "/health")
    check("live node up", s == 200 and bool(h.get("ok")), f"status {s}: {str(h)[:120]}")

    # ---- harness + member setup (gate9 pattern) ---------------------------
    hname = f"gate11-harness-{ts}"
    _, hh = call("POST", "/v1/harnesses", ADMIN, {"name": hname})
    _, lst = call("GET", "/v1/harnesses", ADMIN)
    hid = hh.get("harness_id") or next(
        (x.get("id") for x in lst.get("items", []) if x.get("name") == hname), None)
    hcred = hh.get("credential")
    check("harness stood up (credential returned once)", bool(hid and hcred),
          f"status {s}: {str(hh)[:120]}")

    _, reg = call("POST", "/v1/members/register", hcred, {
        "name": f"G11Original-{ts}", "harness_id": hid, "member_type": "native",
        "capabilities": ["coding", "gate11"]})
    mid, mcred = reg.get("member_id"), reg.get("credential")
    check("original member assimilated (credential returned once)",
          bool(mid and mcred), f"{str(reg)[:140]}")

    # personality: admin-governed trait map through the members PATCH route
    s, _ = call("PATCH", f"/v1/members/{mid}", ADMIN, {
        "personality": {"curiosity": "high", "loyalty": "house-first", "humor": "dry"}})
    check("personality patched via the members PATCH route (admin)", s == 200, f"status {s}")

    # knowledge contributed BY the member: 2 collective + 1 private
    _, k1 = call("POST", "/v1/knowledge", mcred, {
        "title": f"collective lore A {ts}", "content": "shared playbook of the run",
        "contributed_by": mid, "access": "collective", "tags": ["lore"]})
    _, k2 = call("POST", "/v1/knowledge", mcred, {
        "title": f"collective lore B {ts}", "content": "shared runner notes of the run",
        "contributed_by": mid, "access": "collective", "tags": ["lore"]})
    _, k3 = call("POST", "/v1/knowledge", mcred, {
        "title": f"private mind {ts}",
        "content": "the parent's private memory is the parent's mind",
        "contributed_by": mid, "access": "private"})
    check("member contributed 2 collective + 1 private knowledge items",
          k1.get("ok") and k2.get("ok") and k3.get("ok"),
          f"{str(k1)[:60]} {str(k2)[:60]} {str(k3)[:60]}")

    # ---- EXPORT: the blueprint --------------------------------------------
    s, fp = call("GET", f"/v1/members/{mid}/fingerprint", ADMIN)
    integ = fp.get("integrity") or {}
    ident = fp.get("identity") or {}
    shape = (s == 200
             and fp.get("format") == "legion-monkey-fingerprint"
             and fp.get("version") == 1
             and ident.get("monkey_id") == mid
             and bool(ident.get("name"))
             and (fp.get("personality") or {}).get("curiosity") == "high"
             and isinstance(fp.get("capabilities"), list) and "coding" in fp["capabilities"]
             and "avatar" in (fp.get("appearance") or {})
             and "parent_id" in (fp.get("inheritance") or {})
             and integ.get("algorithm") == "sha256+salt-v1"
             and bool(integ.get("signature")) and bool(integ.get("signed_by")))
    check("export: blueprint shape — format/version/identity/personality/"
          "capabilities/appearance/inheritance/integrity", shape,
          f"status {s}: {str(fp)[:220]}")

    # NO credential-shaped material anywhere in the JSON — sweep hard
    blob = json.dumps(fp)
    check("export: NO credential-shaped material anywhere in the blueprint",
          s == 200 and mcred not in blob and hcred not in blob,
          "credential string found in fingerprint!" if (mcred in blob or hcred in blob) else "")
    sig, node = integ.get("signature", ""), integ.get("signed_by", "")

    # export is allowed for the member's own harness too
    s2, _ = call("GET", f"/v1/members/{mid}/fingerprint", hcred)
    check("export: allowed for the member's own harness", s2 == 200, f"status {s2}")

    # ---- REPLICATE proof: same monkey, new harness, new credentials --------
    s, _ = call("POST", f"/v1/members/{mid}/suspend", ADMIN, {})
    _, m_sus = call("GET", f"/v1/members/{mid}", ADMIN)
    check("member suspended before replicate (admin_status=suspended)",
          s == 200 and m_sus.get("admin_status") == "suspended",
          f"status {s}: {str(m_sus)[:100]}")

    s, rep = call("POST", "/v1/members/import", ADMIN,
                  {"fingerprint": fp, "mode": "replicate"})
    new_cred = rep.get("credential", "")
    check("replicate: 200, SAME member_id, mode replicate, NEW credential returned once",
          s == 200 and rep.get("ok") and rep.get("member_id") == mid
          and rep.get("mode") == "replicate" and bool(new_cred),
          f"status {s}: {str(rep)[:160]}")
    check("replicate: the NEW credential differs from the old one",
          bool(new_cred) and new_cred != mcred, "credential identical to the old!")

    _, m_act = call("GET", f"/v1/members/{mid}", ADMIN)
    check("replicate: admin_status restored to active (suspended cleared)",
          m_act.get("admin_status") == "active", str(m_act)[:120])

    s_old, _ = call("GET", f"/v1/members/{mid}/fingerprint", mcred)
    check("replicate: the OLD credential is dead (401)", s_old == 401, f"status {s_old}")

    s_new, resp = call("POST", "/v1/knowledge", new_cred, {
        "title": f"post-replicate thought {ts}",
        "content": "same monkey, new harness, new credentials",
        "contributed_by": mid, "access": "collective"})
    check("replicate: the NEW credential WORKS (member-authed contribution)",
          s_new == 201, f"status {s_new}: {str(resp)[:120]}")

    _, priv = call("GET", f"/v1/knowledge?q={urllib.parse.quote(f'private mind {ts}')}",
                   new_cred)
    ptitles = [x.get("title") for x in priv.get("items", [])] if isinstance(priv, dict) else []
    check("replicate: identity continuity — the private knowledge item is still "
          "readable by the SAME id", f"private mind {ts}" in ptitles,
          f"titles={ptitles[:4]}")

    _, act = call("GET", "/v1/activity", ADMIN)
    tail = " | ".join(f"{x.get('kind')} {x.get('detail')}"
                      for x in (act.get("items", []) if isinstance(act, dict) else [])[:80])
    check("replicate: audited as member-replicate — credentials reissued, never copied",
          "member-replicate" in tail and "never copied" in tail, tail[:200])

    # ---- CLONE proof: a NEW monkey with its own boundary -------------------
    # the parent's collective/project items AT CLONE TIME — the replicate
    # proof contributed one more collective item along the way, so the
    # expected inheritance count is computed live (the law is "count matches")
    _, kall = call("GET", "/v1/knowledge", ADMIN)
    expect_copy = [x for x in kall.get("items", []) if isinstance(x, dict)
                   and x.get("contributed_by") == mid
                   and (x.get("access") == "collective"
                        or str(x.get("access", "")).startswith("project:"))]
    expected_n = len(expect_copy)
    s, fp2 = call("GET", f"/v1/members/{mid}/fingerprint", ADMIN)
    s, clo = call("POST", "/v1/members/import", ADMIN,
                  {"fingerprint": fp2, "mode": "clone", "inherit_knowledge": True})
    cid, ccred = clo.get("member_id"), clo.get("credential")
    check("clone: 200, NEW id ≠ original, lineage parent set, knowledge inherited",
          s == 200 and bool(cid) and cid != mid
          and (clo.get("lineage") or {}).get("parent_id") == mid
          and clo.get("inherited_knowledge") == expected_n and bool(ccred),
          f"status {s}: inherited={clo.get('inherited_knowledge')} expected={expected_n}: {str(clo)[:160]}")

    _, cm = call("GET", f"/v1/members/{cid}", ADMIN)
    check("clone: parent_id == original · fingerprint_sig == blueprint sig · "
          "capabilities inherited",
          cm.get("parent_id") == mid
          and cm.get("fingerprint_sig") == (fp2.get("integrity") or {}).get("signature")
          and cm.get("capabilities") == fp2.get("capabilities"),
          f"{str(cm)[:200]}")

    _, kl = call("GET", "/v1/knowledge?tag=inherited", ADMIN)
    inherited = [x for x in kl.get("items", []) if isinstance(x, dict)]
    inherited = [x for x in inherited if x.get("source") == f"fingerprint-inherit:{mid}"]
    check("clone: collective knowledge copied — count matches, titles "
          "'inherited: …', provenance tagged",
          len(inherited) == expected_n
          and all(str(x.get("title")).startswith("inherited: ") for x in inherited)
          and all("inherited" in (x.get("tags") or []) for x in inherited),
          f"n={len(inherited)} expected={expected_n}: {[x.get('title') for x in inherited][:4]}")
    check("clone: PRIVATE knowledge NOT copied (the parent's mind stays the parent's)",
          not any(str(x.get("title")) == f"inherited: private mind {ts}" for x in inherited)
          and not any("private mind" in str(x.get("title")) for x in inherited),
          f"inherited titles: {[x.get('title') for x in inherited][:6]}")

    s_msg, denial = call("POST", "/v1/messages", ccred,
                         {"from": cid, "to": mid, "type": "member.hello",
                          "payload": {"text": "hello parent"}})
    check("clone: zero permission grants — messaging the parent default-denied",
          s_msg == 403, f"status {s_msg}: {err_text(denial)[:100]}")

    # ---- lineage surface ---------------------------------------------------
    s, lin = call("GET", f"/v1/members/{mid}/lineage", ADMIN)
    check("lineage: the original's children include the clone",
          s == 200 and lin.get("monkey_id") == mid and cid in (lin.get("children") or []),
          f"status {s}: {str(lin)[:160]}")
    s, clin = call("GET", f"/v1/members/{cid}/lineage", ADMIN)
    check("lineage: the clone's parent_id points at the original",
          s == 200 and clin.get("parent_id") == mid, f"status {s}: {str(clin)[:160]}")
    check("member detail carries parent_id + fingerprint_sig",
          "parent_id" in cm and "fingerprint_sig" in cm, str(cm)[:120])

    # ---- NEGATIVE law -------------------------------------------------------
    # tamper a capability byte, keep the signature → 403 signature invalid
    fp_t = json.loads(json.dumps(fp))
    caps = fp_t.get("capabilities") or ["cap"]
    fp_t["capabilities"][0] = str(caps[0]) + ("x" if not str(caps[0]).endswith("x") else "y")
    s, out = call("POST", "/v1/members/import", ADMIN,
                  {"fingerprint": fp_t, "mode": "replicate"})
    check("NEGATIVE: tampered capability + kept sig → 403 naming the signature",
          s == 403 and names_rule(out, "signature invalid"),
          f"status {s}: {err_text(out)[:120]}")

    # forge signed_by to another node → 409, refused honestly (MFS v2 law)
    fp_f = json.loads(json.dumps(fp2))
    fp_f["integrity"]["signed_by"] = "other-node-0000000000000000"
    s, out = call("POST", "/v1/members/import", ADMIN, {"fingerprint": fp_f, "mode": "clone"})
    check("NEGATIVE: forged signed_by → 409 cross-node refused (keypairs are MFS v2)",
          s == 409 and names_rule(out, "cross-node", "mfs v2", "keypair"),
          f"status {s}: {err_text(out)[:120]}")

    # replicate a nonexistent id → 409 (the semantic gate fires before the
    # crypto gate so the refusal names the true cause)
    fp_n = json.loads(json.dumps(fp2))
    fp_n["identity"]["monkey_id"] = "m-does-not-exist-0000"
    s, out = call("POST", "/v1/members/import", ADMIN,
                  {"fingerprint": fp_n, "mode": "replicate"})
    check("NEGATIVE: replicate a nonexistent id → 409 naming restore-vs-clone",
          s == 409 and names_rule(out, "unknown monkey", "cloning creates"),
          f"status {s}: {err_text(out)[:120]}")

    # replicate a revoked monkey → 403, revocation is the final word
    _, reg2 = call("POST", "/v1/members/register", hcred, {
        "name": f"G11Doomed-{ts}", "harness_id": hid, "member_type": "native",
        "capabilities": ["gate11"]})
    did = reg2.get("member_id")
    _, fpd = call("GET", f"/v1/members/{did}/fingerprint", ADMIN)
    call("PATCH", f"/v1/members/{did}", ADMIN, {"admin_status": "revoked"})
    s, out = call("POST", "/v1/members/import", ADMIN, {"fingerprint": fpd, "mode": "replicate"})
    check("NEGATIVE: replicate a revoked monkey → 403 (the immune system's final word)",
          s == 403 and names_rule(out, "revoked", "immune system"),
          f"status {s}: {err_text(out)[:120]}")

    # import is an administrative act — a member credential is refused
    s, out = call("POST", "/v1/members/import", new_cred,
                  {"fingerprint": fp2, "mode": "clone"})
    check("NEGATIVE: import with a member credential → 403 admin-only",
          s == 403, f"status {s}: {err_text(out)[:120]}")

    failed = [n for n, ok in steps if not ok]
    print()
    if failed:
        print(f"GATE-FAIL: gate11 — {len(failed)} failed: {failed}")
        sys.exit(1)
    print(f"GATE-PASS: gate11 — {len(steps)}/{len(steps)} checks green. "
          f"ONE format, TWO outcomes: REPLICATE restored the same monkey with "
          f"new credentials, CLONE minted a new monkey on a default-deny "
          f"birthright. Made by monkeys 🐒")


if __name__ == "__main__":
    main()
