#!/usr/bin/env python3
"""LEGION 4.2 proof — Monkey auto-assimilation + mail-in daemon.

The connector (gui/legion_connector.py) runs here without the tk window
(stubbed chat sink): it assimilates a Monkey member against the live node,
heartbeats, receives member.query mail from the seed monkey, auto-answers
through Monkey's OWN provider (LM Studio via the test providers.json) and
delivers member.response back through the directory.

Prints GATE-PASS: monkey-member.
"""
import json
import os
import sys
import threading
import time
import urllib.request
import urllib.error

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "gui"))

TEST_HOME = os.path.join(HERE, "home3")
os.makedirs(TEST_HOME, exist_ok=True)
os.environ["MINION_HOME"] = TEST_HOME
with open(os.path.join(TEST_HOME, "providers.json"), "w", encoding="utf-8") as f:
    json.dump({"active": "lmstudio", "providers": [{
        "name": "lmstudio", "kind": "openai",
        "base_url": "http://127.0.0.1:1234/v1", "api_key": "lm-studio",
        "model": "lfm3-omni-2b"}]}, f)

URL = "http://127.0.0.1:8601"
ADMIN = os.environ.get("LEGION_TOKEN", "monkey-army")
steps = []


def check(name, cond, detail=""):
    steps.append((name, bool(cond)))
    print(f"  {'✓' if cond else '✗ FAIL'} {name}" + (f" — {detail}" if detail and not cond else ""))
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


class FakeRoot:
    def after(self, *_a):
        try:
            _a[-1]()
        except Exception:
            pass


class FakeApp:
    def __init__(self):
        self.root = FakeRoot()
        self.mail = []

    def legion_mail(self, sender, text, answer):
        self.mail.append((sender, text, answer))


# fresh identity file each run so the register path is exercised
idf = os.path.join(TEST_HOME, "legion_member.json")
if os.path.exists(idf):
    os.remove(idf)

import legion_connector as lc  # noqa: E402

app = FakeApp()
url = URL
cred = ADMIN

# run the connector in a thread, like the GUI does
conn = lc.Connector(app, url, cred)
t = threading.Thread(target=conn.run, daemon=True)
t.start()

# wait for assimilation (identity file appears)
ok = False
for _ in range(30):
    if os.path.exists(idf):
        ok = True
        break
    time.sleep(0.5)
check("connector assimilated (identity persisted)", ok)

with open(idf, encoding="utf-8") as f:
    ident = json.load(f)
mid = ident["member_id"]

# honest presence from the heartbeat loop
online = False
for _ in range(30):
    _, m = call("GET", f"/v1/members/{mid}", ADMIN)
    if m.get("available"):
        online = True
        break
    time.sleep(0.5)
check("Monkey member online via connector heartbeats", online)

# grants: seed monkey <-> Monkey member, both directions
_, lst = call("GET", "/v1/discovery", ADMIN)
seed = next(x["id"] for x in lst["items"] if x["name"] == "monkey")
for f_, t_ in ((seed, mid), (mid, seed)):
    call("POST", "/v1/permissions", ADMIN, {"from": f_, "to": t_, "action": "message"})

# the seed monkey asks Monkey a question
s, sent = call("POST", "/v1/messages", ADMIN, {
    "from": seed, "to": mid, "type": "member.query",
    "payload": {"text": "Reply with exactly one word: what is 2+2?"}})
check("seed monkey sent member.query to Monkey", s == 201)

# the connector answers through Monkey's own provider
answer = None
for _ in range(120):
    _, inbox = call("GET", f"/v1/messages?to={seed}", ADMIN)
    hits = [m for m in inbox.get("items", [])
            if m.get("type") == "member.response" and m.get("from") == mid
            and m.get("reply_to") == sent.get("message_id")]
    if hits:
        answer = hits[0]["payload"].get("text", "")
        break
    time.sleep(0.5)
check("Monkey answered via its own provider (member.response)",
      bool(answer), f"answer: {answer!r}")
check("answer correct + chat sink got the mail",
      "2" in (answer or "") and len(app.mail) >= 1
      and all("2" in a for _, _, a in app.mail),
      f"chat sink: {app.mail}")

failed = [n for n, ok in steps if not ok]
print()
if failed:
    print(f"GATE-FAIL: monkey-member — {len(failed)} failed: {failed}")
    sys.exit(1)
print("GATE-PASS: monkey-member — Monkey answers the collective with its own "
      "brain and renders the exchange in its chat. Made by monkeys 🐒")
