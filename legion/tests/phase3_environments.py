#!/usr/bin/env python3
"""LEGION Phase 3 proof — one AI, one Alpine (MVP criteria 9 & 10).

Two members (EnvWorker-alpha / EnvWorker-beta) each own an Alpine container
provisioned on Lappy by the node's ssh-docker driver. Everything below runs
INSIDE the containers (busybox wget -> socat -> tunnel -> node):

  1. alpha writes a private file in its own environment;
  2. beta CANNOT read it            -> MVP #10 (no cross-env private access);
  3. alpha sends member.query mail  -> the directory carries it;
  4. beta reads its inbox inside its env and answers member.response;
  5. alpha reads the answer inside its env.

Prints GATE-PASS: phase3 on success.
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
    print(f"  {'✓' if cond else '✗ FAIL'} {name}" + (f" — {detail}" if detail else ""))
    return bool(cond)


def call(method, path, token=ADMIN, body=None, timeout=90):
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


def env_of(member_id):
    s, envs = call("GET", "/v1/environments")
    return next(e for e in envs["items"] if e["member_id"] == member_id)


def exec_in(env_id, script):
    s, out = call("POST", f"/v1/environments/{env_id}/exec", ADMIN, {"command": script})
    return s, out.get("output", "").strip()


def wget_cmd(method, path, cred, body=None):
    """busybox wget one-liner hitting the node from inside a container"""
    url = f"http://172.17.0.1:18602{path}"
    hdr = f"--header='Authorization: Bearer {cred}'"
    if body is None:
        return f"wget -qO- -T 20 {hdr} '{url}'"
    return (f"wget -qO- -T 20 {hdr} --header='Content-Type: application/json' "
            f"--post-data='{body}' '{url}'")


def main():
    # fresh harness + two members
    hname = f"p3-harness-{int(time.time())}"
    _, hh = call("POST", "/v1/harnesses", ADMIN, {"name": hname})
    _, lst = call("GET", "/v1/harnesses", ADMIN)
    hid = next(x["id"] for x in lst["items"] if x["name"] == hname)
    members = {}
    for tag in ("alpha", "beta"):
        s, reg = call("POST", "/v1/members/register", hh["credential"], {
            "name": f"P3Worker-{tag}-{int(time.time())}", "harness_id": hid,
            "member_type": "native", "capabilities": ["alpine", "phase3"]})
        if "member_id" not in reg:
            check(f"register P3Worker-{tag}", False, str(reg)[:120])
        members[tag] = reg
    a_id, a_cred = members["alpha"]["member_id"], members["alpha"]["credential"]
    b_id, b_cred = members["beta"]["member_id"], members["beta"]["credential"]

    # their environments (fresh, provisioned on Lappy).
    # Provision ROTATES the member credential (credentials are hashed at rest,
    # so the server can only re-issue fresh plaintext here — returned once).
    env_ids = {}
    for tag, mid, old_cred in (("alpha", a_id, a_cred), ("beta", b_id, b_cred)):
        s, out = call("POST", "/v1/environments", ADMIN, {"member_id": mid})
        env_ids[tag] = out["environment_id"]
        s, out = call("POST", f"/v1/environments/{env_ids[tag]}/provision", ADMIN, {})
        check(f"env-{tag} provisioned ({out.get('state')})", s == 200 and out.get("state") == "running")
        fresh = out.get("member_credential") or ""
        if fresh:
            members[tag]["credential"] = fresh
    a_cred = members["alpha"]["credential"]
    b_cred = members["beta"]["credential"]

    # grants both ways
    for f, t in ((a_id, b_id), (b_id, a_id)):
        call("POST", "/v1/permissions", ADMIN, {"from": f, "to": t, "action": "message"})

    # 1. alpha's private file, written inside its own Alpine env
    exec_in(env_ids["alpha"], "echo 'alpha-private-4f8a2c' > /root/env-secret.txt")
    _, out = exec_in(env_ids["alpha"], "cat /root/env-secret.txt")
    check("alpha reads its own secret inside its env", "4f8a2c" in out, out[:80])

    # 2. isolation: beta cannot see it
    _, out = exec_in(env_ids["beta"], "cat /root/env-secret.txt 2>&1; echo RC=$?")
    check("beta CANNOT read alpha's private file (MVP #10)",
          "4f8a2c" not in out and "No such file" in out, out[:80])

    # 3. alpha (inside its env) sends mail to beta through the directory
    body = ('{"from":"%s","to":"%s","type":"member.query",'
            '"payload":{"text":"what is 7 times 6, answer with just the number"}}' % (a_id, b_id))
    exec_in(env_ids["alpha"], wget_cmd("POST", "/v1/messages", a_cred, body))
    time.sleep(1.0)

    # 4. beta (inside its env) reads its inbox and answers
    _, inbox_js = exec_in(env_ids["beta"], wget_cmd("GET", f"/v1/messages?to={b_id}", b_cred))
    try:
        inbox = json.loads(inbox_js)
        query = next(m for m in inbox["items"] if m["type"] == "member.query" and m["from"] == a_id)
    except Exception as e:
        query = None
        check("beta sees alpha's mail inside its env", False, f"{type(e).__name__}: {inbox_js[:80]}")
    if query:
        check("beta sees alpha's mail inside its env", True)
        answer = "42"
        rbody = ('{"from":"%s","to":"%s","type":"member.response","reply_to":"%s",'
                 '"payload":{"text":"%s"}}' % (b_id, a_id, query["message_id"], answer))
        exec_in(env_ids["beta"], wget_cmd("POST", "/v1/messages", b_cred, rbody))
        time.sleep(1.0)

    # 5. alpha (inside its env) reads the answer
    _, reply_js = exec_in(env_ids["alpha"], wget_cmd("GET", f"/v1/messages?to={a_id}", a_cred))
    got42 = '"42"' in reply_js.replace("\\", "")
    check("alpha reads beta's answer (42) inside its env", got42, reply_js[:120])

    # audit
    s, act = call("GET", "/v1/activity", ADMIN)
    tail = json.dumps(act)
    check("audit trail records env provisioning + exec", "environment" in tail)

    failed = [n for n, ok in steps if not ok]
    print()
    if failed:
        print(f"GATE-FAIL: phase3 — {len(failed)} failed: {failed}")
        sys.exit(1)
    print(f"GATE-PASS: phase3 — {len(steps)}/{len(steps)}. "
          f"Two members, two independent Alpine environments, no cross-env files. Made by monkeys 🐒")


if __name__ == "__main__":
    main()
