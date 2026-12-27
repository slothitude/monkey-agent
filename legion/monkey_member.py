#!/usr/bin/env python3
"""monkey_member.py — LEGION assimilation connector for Monkey instances.

The Army-of-Monkeys law (legion/ARCHITECTURE.md §0a): Monkey is a repeatable
member blueprint. Each running Monkey instance = one LEGION member with its
own permanent identity, harness and MINION_HOME.

This connector performs the ten-step assimilation contract (ARCHITECTURE §6):
register identity, authenticate, report availability (heartbeat daemon),
advertise capabilities, receive messages (poll mailbox), send messages,
receive authorised tasks, report progress, return results, respect revocation
(a revoked credential simply fails to authenticate — daemon exits).

Usage:
  # one-time registration (returns a credential, stored in the monkey's home):
  python monkey_member.py register --url http://127.0.0.1:8601 \
      --name Monkey-002 --harness-cred <harness-credential> \
      --capabilities rust,coding --model qwen3 \
      --home C:\\monkey-homes\\monkey-002

  # heartbeat daemon (run alongside the Monkey GUI/engine):
  python monkey_member.py daemon --home C:\\monkey-homes\\monkey-002 \
      --url http://127.0.0.1:8601 --presence online

  # send / read mail:
  python monkey_member.py send --home ... --url ... --to <member-id> --text "ping"
  python monkey_member.py inbox --home ... --url ...
"""
import argparse
import json
import os
import sys
import time
import urllib.request
import urllib.error

STATE_FILE = "legion_member.json"


def load_state(home):
    p = os.path.join(home, STATE_FILE)
    if not os.path.exists(p):
        sys.exit(f"no {STATE_FILE} in {home} — run `register` first")
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def save_state(home, state):
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, STATE_FILE), "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def call(url, method, path, token, body=None):
    req = urllib.request.Request(url.rstrip("/") + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data, timeout=15) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def cmd_register(a):
    caps = [c.strip() for c in (a.capabilities or "").split(",") if c.strip()]
    harness_id = a.harness_id
    if not harness_id:
        # resolve: if the credential unlocks exactly one harness, use it
        status, out = call(a.url, "GET", "/v1/harnesses", a.harness_cred)
        items = out.get("items", []) if status == 200 else []
        if len(items) == 1:
            harness_id = items[0]["id"]
        else:
            sys.exit("--harness-id required (could not resolve it from the credential)")
    status, out = call(a.url, "POST", "/v1/members/register", a.harness_cred, {
        "name": a.name, "member_type": a.type, "capabilities": caps,
        "model": a.model or "", "description": a.description or "",
        "harness_id": harness_id,
    })
    if status != 201:
        sys.exit(f"registration refused ({status}): {out.get('error')}")
    state = {"url": a.url, "member_id": out["member_id"], "credential": out["credential"],
             "name": a.name, "capabilities": caps, "registered_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    save_state(a.home, state)
    print(f"assimilated ✓  member {out['member_id']}")
    print(f"  credential stored in {os.path.join(a.home, STATE_FILE)}")
    if out.get("environment"):
        print(f"  environment: {out['environment']}")


def heartbeat(state, presence):
    status, out = call(state["url"], "POST",
                       f"/v1/members/{state['member_id']}/heartbeat",
                       state["credential"], {"presence": presence})
    return status == 200, out


def cmd_daemon(a):
    state = load_state(a.home)
    print(f"[monkey-member] {state['name']} ({state['member_id']}) joining {state['url']}")
    seen = 0
    while True:
        ok, out = heartbeat(state, a.presence)
        if not ok:
            err = str(out.get("error", ""))
            if "authentication required" in err or "no such member" in err:
                print("[monkey-member] credential no longer valid (revoked?) — standing down")
                sys.exit(2)  # respect revocation: revoked credentials cannot reconnect
            print(f"[monkey-member] heartbeat hiccup: {err}")
        else:
            print(f"[monkey-member] presence: {out.get('presence')}")
            if out.get("presence") in ("revoked", "suspended"):
                print(f"[monkey-member] administrative state {out.get('presence')} — standing down")
                sys.exit(2)
        # mailbox poll (receive messages)
        status, inbox = call(state["url"], "GET",
                             f"/v1/messages?to={state['member_id']}&since={seen}",
                             state["credential"])
        for m in inbox.get("items", []):
            seen = max(seen, m.get("seq", seen))
            print(f"[monkey-member] mail from {m.get('from')} [{m.get('type')}]: "
                  f"{json.dumps(m.get('payload', {}))[:120]}")
        time.sleep(a.interval)


def cmd_send(a):
    state = load_state(a.home)
    status, out = call(state["url"], "POST", "/v1/messages", state["credential"], {
        "from": state["member_id"], "to": a.to, "type": a.type,
        "payload": {"text": a.text},
    })
    if status == 201:
        print(f"sent ✓ {out['message_id']} (conversation {out['conversation_id']})")
    else:
        sys.exit(f"refused ({status}): {out.get('error')}")


def cmd_inbox(a):
    state = load_state(a.home)
    status, inbox = call(state["url"], "GET",
                         f"/v1/messages?to={state['member_id']}", state["credential"])
    for m in inbox.get("items", []):
        print(f"[{m.get('timestamp')}] {m.get('from')} [{m.get('type')}] {json.dumps(m.get('payload', {}))}")
    if not inbox.get("items"):
        print("mailbox empty")


def main():
    p = argparse.ArgumentParser(description="LEGION assimilation connector for Monkey instances")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("register")
    r.add_argument("--url", default="http://127.0.0.1:8601")
    r.add_argument("--name", required=True)
    r.add_argument("--harness-cred", required=True, help="credential of the OWNING harness")
    r.add_argument("--harness-id", default="", help="harness id (resolved from credential if omitted)")
    r.add_argument("--type", default="native", choices=["native", "external", "remote", "service"])
    r.add_argument("--capabilities", default="")
    r.add_argument("--model", default="")
    r.add_argument("--description", default="")
    r.add_argument("--home", required=True, help="this Monkey instance's MINION_HOME / identity dir")

    d = sub.add_parser("daemon")
    d.add_argument("--url", default="http://127.0.0.1:8601")
    d.add_argument("--home", required=True)
    d.add_argument("--presence", default="online",
                   choices=["online", "busy", "idle", "unavailable"])
    d.add_argument("--interval", type=float, default=30.0)

    s = sub.add_parser("send")
    s.add_argument("--url", default="http://127.0.0.1:8601")
    s.add_argument("--home", required=True)
    s.add_argument("--to", required=True, help="recipient member id (or ask the directory)")
    s.add_argument("--type", default="member.hello")
    s.add_argument("--text", required=True)

    i = sub.add_parser("inbox")
    i.add_argument("--url", default="http://127.0.0.1:8601")
    i.add_argument("--home", required=True)

    a = p.parse_args()
    {"register": cmd_register, "daemon": cmd_daemon,
     "send": cmd_send, "inbox": cmd_inbox}[a.cmd](a)


if __name__ == "__main__":
    main()
