#!/usr/bin/env python3
"""LEGION Gate 2 — Messaging over NATS (acceptance test, ROADMAP 2.7).

Proves, against the real house bus (house-node-x86):
  1. a node boots with --nats and reports transport connected;
  2. EGRESS: a message accepted via HTTP is published to the recipient's
     inbox subject on the bus (the test subscribes and catches the envelope);
  3. INGRESS: an envelope published on the bus is ingested into the
     directory mailspool (tagged metadata.via=bus) and readable via HTTP;
  4. PRINCIPLE 15: a node booted with NO bus (transport=mailspool) and a node
     pointed at an UNREACHABLE bus both still register, message, and serve —
     the directory never depends on the bus.

We never take down the shared house bus itself; unreachable-bus nodes stand
in for the outage case. Prints GATE-PASS: gate2 on success.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import urllib.error

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
EXE = os.path.normpath(os.path.join(HERE, "..", "target", "release", "legion-core.exe"))
BUS = "nats://137.23.15.204:8784"
BUS_TOKEN = os.environ.get("LEGION_BUS_TOKEN", "")
ADMIN = "gate2-admin-token"
steps = []


def check(name, cond, detail=""):
    steps.append((name, bool(cond)))
    print(f"  {'✓' if cond else '✗ FAIL'} {name}" + (f" — {detail}" if detail and not cond else ""))
    return cond


def call(url, method, path, token=None, body=None):
    req = urllib.request.Request(url.rstrip("/") + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data, timeout=10) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def boot_node(port, data, nats=None):
    args = [EXE, "--port", str(port), "--data", data, "--token", ADMIN]
    if nats:
        args += ["--nats", nats[0], "--nats-token", nats[1]]
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env=dict(os.environ))
    url = f"http://127.0.0.1:{port}"
    for _ in range(60):
        try:
            if call(url, "GET", "/health")[0] == 200:
                return proc, url
        except Exception:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"node on {port} did not come up")


class Wire:
    """Minimal NATS wire session — same shape the proof script validated."""

    def __init__(self):
        self.sock = socket.create_connection(("137.23.15.204", 8784), 10)
        self.f = self.sock.makefile("rb")
        info = self.f.readline().decode()
        if not info.startswith("INFO"):
            raise RuntimeError("no INFO greeting")
        conn = json.dumps({"verbose": False, "pedantic": False, "tls_required": False,
                           "auth_token": BUS_TOKEN, "lang": "py", "version": "0", "protocol": 1})
        self.sock.sendall(f"CONNECT {conn}\r\nPING\r\n".encode())
        ack = self.f.readline().decode()
        if not ack.startswith("PONG"):
            raise RuntimeError(f"handshake rejected: {ack}")

    def sub(self, subject):
        self.sock.sendall(f"SUB {subject} 1\r\nPING\r\n".encode())
        while True:
            line = self.f.readline().decode().strip()
            if line == "PONG":
                return

    def pub(self, subject, payload):
        self.sock.sendall(f"PUB {subject} {len(payload)}\r\n{payload}\r\n".encode())

    def read_msg(self, timeout_s=6):
        self.sock.settimeout(timeout_s)
        try:
            line = self.f.readline().decode().strip()
            if not line.startswith("MSG "):
                return None
            parts = line.split()
            n = int(parts[-1])
            payload = self.f.read(n)
            self.f.read(2)  # CRLF
            return json.loads(payload)
        except Exception:
            return None


def register_pair(url):
    hname = f"harness-g2-{int(time.time())}"
    _, h = call(url, "POST", "/v1/harnesses", ADMIN, {"name": hname})
    _, lst = call(url, "GET", "/v1/harnesses", ADMIN)
    hid = next(x["id"] for x in lst["items"] if x["name"] == hname)
    _, a = call(url, "POST", "/v1/members/register", h["credential"], {
        "name": f"GateA-{int(time.time())}", "harness_id": hid, "member_type": "native",
        "capabilities": ["gate2"]})
    _, b = call(url, "POST", "/v1/members/register", h["credential"], {
        "name": f"GateB-{int(time.time())}", "harness_id": hid, "member_type": "native",
        "capabilities": ["gate2"]})
    return a, b


def main():
    if not os.path.exists(EXE):
        sys.exit("legion-core.exe not built")
    data_a = os.path.join(HERE, "gate2-data-a")
    shutil.rmtree(data_a, ignore_errors=True)

    print("Gate 2 — Messaging over NATS")
    proc_a, url_a = boot_node(8652, data_a, nats=(BUS, BUS_TOKEN))
    try:
        # 1. transport connected
        connected = False
        for _ in range(20):
            _, h = call(url_a, "GET", "/health")
            t = h.get("transport", {})
            if t.get("impl") == "nats" and t.get("connected"):
                connected = True
                break
            time.sleep(0.5)
        check("node boots bus-connected (transport.impl=nats)", connected)

        a, b = register_pair(url_a)
        a_id, b_id = a["member_id"], b["member_id"]
        subject_b = f"LEGION.v1.member.{b_id}.inbox"

        # 2. EGRESS: subscribe b's inbox, send via HTTP, catch the envelope
        wire = Wire()
        wire.sub(subject_b)
        call(url_a, "POST", "/v1/permissions", ADMIN, {"from": a_id, "to": b_id, "action": "message"})
        s, sent = call(url_a, "POST", "/v1/messages", a["credential"], {
            "from": a_id, "to": b_id, "type": "member.hello", "payload": {"text": "over the bus"}})
        check("HTTP message accepted", s == 201)
        env = wire.read_msg()
        check("envelope arrived on the bus (egress)", bool(env) and
              env.get("payload", {}).get("text") == "over the bus", json.dumps(env or {})[:120])
        wire.sock.close()

        # 3. INGRESS: publish to a's inbox from the test, read via HTTP
        call(url_a, "POST", "/v1/permissions", ADMIN, {"from": b_id, "to": a_id, "action": "message"})
        wire2 = Wire()
        subject_a = f"LEGION.v1.member.{a_id}.inbox"
        env_in = {"message_id": "msg-bus-gate2-ingress", "from": b_id, "to": a_id,
                  "type": "member.hello", "payload": {"text": "ingress proof"}}
        wire2.pub(subject_a, json.dumps(env_in))
        got = None
        for _ in range(30):
            _, inbox = call(url_a, "GET", f"/v1/messages?to={a_id}", a["credential"])
            hits = [m for m in inbox.get("items", []) if m.get("message_id") == "msg-bus-gate2-ingress"]
            if hits:
                got = hits[0]
                break
            time.sleep(0.3)
        check("bus envelope ingested into the mailspool (ingress)", bool(got) and
              got.get("metadata", {}).get("via") == "bus", json.dumps(got or {})[:120])
        wire2.sock.close()

        # 4. PRINCIPLE 15 — no-bus node
        data_b = os.path.join(HERE, "gate2-data-b")
        shutil.rmtree(data_b, ignore_errors=True)
        proc_b, url_b = boot_node(8653, data_b, nats=None)
        try:
            _, h = call(url_b, "GET", "/health")
            check("no-bus node serves (transport=mailspool)", h.get("transport", {}).get("impl") == "mailspool")
            a2, b2 = register_pair(url_b)
            call(url_b, "POST", "/v1/permissions", ADMIN, {"from": a2["member_id"], "to": b2["member_id"]})
            s, _ = call(url_b, "POST", "/v1/messages", a2["credential"], {
                "from": a2["member_id"], "to": b2["member_id"], "type": "member.hello",
                "payload": {"text": "no bus needed"}})
            check("no-bus node delivers messages", s == 201)
        finally:
            proc_b.kill()
            shutil.rmtree(data_b, ignore_errors=True)

        # 5. PRINCIPLE 14 — unreachable-bus node still fully serves
        data_c = os.path.join(HERE, "gate2-data-c")
        shutil.rmtree(data_c, ignore_errors=True)
        proc_c, url_c = boot_node(8654, data_c, nats=("nats://127.0.0.1:59999", "nope"))
        try:
            _, h = call(url_c, "GET", "/health")
            t = h.get("transport", {})
            check("unreachable-bus node still serves (connected=false)",
                  h.get("ok") and t.get("impl") == "nats" and t.get("connected") is False)
            a3, b3 = register_pair(url_c)
            call(url_c, "POST", "/v1/permissions", ADMIN, {"from": a3["member_id"], "to": b3["member_id"]})
            s, _ = call(url_c, "POST", "/v1/messages", a3["credential"], {
                "from": a3["member_id"], "to": b3["member_id"], "type": "member.hello",
                "payload": {"text": "bus down, life goes on"}})
            check("unreachable-bus node delivers via mailspool", s == 201)
        finally:
            proc_c.kill()
            shutil.rmtree(data_c, ignore_errors=True)

        failed = [n for n, ok in steps if not ok]
        print()
        if failed:
            print(f"GATE-FAIL: gate2 — {len(failed)} check(s) failed: {failed}")
            sys.exit(1)
        print(f"GATE-PASS: gate2 — {len(steps)}/{len(steps)} checks green. "
              f"The collective rides the bus; the directory stands alone. Made by monkeys 🐒")
    finally:
        proc_a.kill()
        shutil.rmtree(data_a, ignore_errors=True)


if __name__ == "__main__":
    main()
