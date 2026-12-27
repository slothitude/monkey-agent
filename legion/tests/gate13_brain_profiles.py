#!/usr/bin/env python3
"""LEGION Gate 13 — Brain Profiles (Master Spec §12).

A model is not a member; a model is a resource a member may use. A brain
profile = {primary model, alternatives, mode one_shot|agent|vision,
interface, fallback stop|next|loop}. Changing the model never changes the
member's identity. Big-LLM stays an EXTERNAL gateway — integrated, never
absorbed: the catalogue is a VIEW, never authority.

Proves (against THROWAWAY scratch nodes this gate spawns itself):
    1. member setup through the harness lane; GET brain -> the honest
       default profile {primary "", mode one_shot, fallback stop} and the
       honest designation context (is_brain false, brain_source "none");
    2. PUT profile -> 200; GET reflects all five fields; the audit trail
       carries "brain-profile-set";
    3. NEGATIVE law: mode "yolo" -> 400 naming mode; fallback "explode" ->
       400 naming fallback; PUT by the member's OWN credential -> 403
       admin-only; GET with a foreign member credential -> 403; a refused
       PUT leaves the stored profile untouched;
    4. IDENTITY law: id/name/member_type/harness/model/capabilities/
       parent_id/fingerprint_sig/personality deep-equal before vs after the
       profile change — the model is a resource, identity is untouched;
    5. /v1/bigllm/models UNCONFIGURED -> 503 with the exact honest error
       (the catalogue is hidden, not faked) — the scratch node is launched
       with LEGION_BIGLLM_URL unset;
    6. CONFIGURED probe: a stdlib mock gateway on :8599 + a SECOND scratch
       node (:8612, throwaway dir) carrying LEGION_BIGLLM_URL/TOKEN ->
       200 count 2 gateway "big-llm" with the Bearer token forwarded;
       kill the mock -> 502 unreachable (and the 502 itself proves NO
       caching — a cached list would keep answering 200);
    7. designation tie-break: two executive members with the SAME
       created_at (forced via a second-boundary-aligned register, verified)
       -> the finder picks the OLDEST id (unchanged law); a profile on the
       other one does NOT move the pick — profile does not override
       designation (designation is collective; the profile personal).

House conventions: call/check/steps, GATE-PASS: gate13 / GATE-FAIL exit 1,
honest URLError handling, LEGION_URL env override like gate11 (points the
MAIN profile checks at a running node — the runner takes responsibility for
that node; the bigllm probes ALWAYS run on the gate's own scratch instances
because they need controlled env). Each scratch instance gets its own
throwaway data dir + port, and the gate only ever kills what it spawned.
"""
import ast
import json
import os
import py_compile
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
LEGION_DIR = os.path.dirname(HERE)
TOKEN = ADMIN = os.environ.get("LEGION_TOKEN", "monkey-army")
PORT_A = int(os.environ.get("GATE13_PORT_A", "8611"))
PORT_B = int(os.environ.get("GATE13_PORT_B", "8612"))
PORT_MOCK = int(os.environ.get("GATE13_PORT_MOCK", "8599"))
DATA_A = os.path.join(HERE, "gate13-data-a")
DATA_B = os.path.join(HERE, "gate13-data-b")
MOCK_TOKEN = "gate13-mock-token"
UNCONFIGURED_ERROR = ("big-llm gateway not configured (LEGION_BIGLLM_URL) — "
                      "the external brain catalogue is hidden, not faked")
UNREACHABLE_HINT = ("the external brain service is down — models are a "
                    "resource, availability is not authority")

# LEGION_URL override (gate11 pattern): main checks target this node when set
URL = os.environ.get("LEGION_URL", "").rstrip("/") or f"http://127.0.0.1:{PORT_A}"
URL_A = f"http://127.0.0.1:{PORT_A}"
URL_B = f"http://127.0.0.1:{PORT_B}"

steps = []


def check(name, cond, detail=""):
    steps.append((name, bool(cond)))
    print(f"  {'✓' if cond else '✗ FAIL'} {name}" + (f" — {detail}" if detail and not cond else ""))
    return bool(cond)


def call(method, path, token=ADMIN, body=None, timeout=60, base=None):
    req = urllib.request.Request((base or URL) + path, method=method)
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
        for key in ("error", "message", "detail", "reason", "hint"):
            if isinstance(d.get(key), str) and d[key]:
                return d[key]
        return json.dumps(d)
    return str(d)


def names_rule(d, *words):
    text = err_text(d).lower()
    return any(w in text for w in words)


def port_busy(port):
    s = socket.socket()
    s.settimeout(1.0)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def find_bin():
    env = os.environ.get("LEGION_BIN", "")
    if env and os.path.isfile(env):
        return env
    for parts in (("target", "brain-scratch", "release", "legion-core.exe"),
                  ("target", "mfs-scratch", "release", "legion-core.exe"),
                  ("target", "release", "legion-core.exe")):
        p = os.path.join(LEGION_DIR, *parts)
        if os.path.isfile(p):
            return p
    return None


class ScratchNode:
    """A throwaway legion-core instance on its own port + data dir.

    The gate only ever kills what it spawns: a port that already answers is
    refused honestly, never reused.
    """

    def __init__(self, port, data_dir, bigllm_url=None, bigllm_token=None):
        self.port = port
        self.data_dir = data_dir
        self.bigllm_url = bigllm_url
        self.bigllm_token = bigllm_token
        self.proc = None
        self.url = f"http://127.0.0.1:{port}"

    def start(self, bin_path):
        if port_busy(self.port):
            raise RuntimeError(
                f"port {self.port} already answers — refusing to reuse a node we did not spawn")
        if os.path.isdir(self.data_dir):
            shutil.rmtree(self.data_dir, ignore_errors=True)
        os.makedirs(self.data_dir, exist_ok=True)
        env = dict(os.environ)
        for k in ("LEGION_BIGLLM_URL", "LEGION_BIGLLM_TOKEN", "LEGION_NATS",
                  "LEGION_NATS_TOKEN", "LEGION_FED_SECRET", "LEGION_TOKEN_FILE",
                  "LEGION_EXEC_TICK_SECS"):
            env.pop(k, None)
        env["LEGION_EXEC_TICK_SECS"] = "0"
        if self.bigllm_url is not None:
            env["LEGION_BIGLLM_URL"] = self.bigllm_url
        if self.bigllm_token is not None:
            env["LEGION_BIGLLM_TOKEN"] = self.bigllm_token
        log = open(os.path.join(self.data_dir, "node.log"), "wb")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        self.proc = subprocess.Popen(
            [bin_path, "--port", str(self.port), "--data", self.data_dir, "--token", TOKEN],
            stdout=log, stderr=log, env=env, cwd=LEGION_DIR, creationflags=flags)
        deadline = time.time() + 40.0
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"scratch node :{self.port} exited early (code {self.proc.returncode}):\n"
                    + self.log_tail())
            try:
                with urllib.request.urlopen(self.url + "/health", timeout=2) as r:
                    if json.loads(r.read().decode() or "{}").get("ok"):
                        return
            except urllib.error.HTTPError:
                pass
            except urllib.error.URLError:
                pass
            except Exception:
                pass
            time.sleep(0.25)
        raise RuntimeError(f"scratch node :{self.port} never answered /health:\n" + self.log_tail())

    def log_tail(self, n=15):
        try:
            with open(os.path.join(self.data_dir, "node.log"), "r",
                      encoding="utf-8", errors="replace") as f:
                return "".join(f.readlines()[-n:])
        except OSError:
            return "(no log)"

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=10)
            except Exception:
                pass


# ---- mock big-llm gateway (stdlib only) -------------------------------------

MOCK_AUTH_SEEN = ["(no request reached the mock)"]


class MockGateway(BaseHTTPRequestHandler):
    def do_GET(self):
        MOCK_AUTH_SEEN[0] = self.headers.get("Authorization", "(none)")
        if self.path.startswith("/v1/models"):
            body = json.dumps({"data": [{"id": "mock-brain-a"}, {"id": "mock-brain-b"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            body = b'{"error":"not found"}'
            self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, *args):
        pass  # quiet


def start_mock():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT_MOCK), MockGateway)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def stop_mock(srv):
    try:
        srv.shutdown()
        srv.server_close()
    except Exception:
        pass
    time.sleep(0.3)  # let the listening socket actually close


def register_same_second_pair(hcred, ts, attempt):
    """Two executive members registered back-to-back just past a second
    boundary so now_iso()'s one-second resolution lands them on the SAME
    created_at. Returns (e1, e2, ca1, ca2) member ids + created stamps."""
    frac = time.time() % 1.0
    time.sleep(max(0.05, 1.05 - frac))
    ids = []
    for i in (1, 2):
        _, reg = call("POST", "/v1/members/register", hcred, {
            "name": f"G13Exec-{ts}-{attempt}-{i}", "harness_id": HID[0],
            "member_type": "native", "capabilities": ["executive"]})
        ids.append(reg.get("member_id"))
    cas = []
    for mid in ids:
        _, m = call("GET", f"/v1/members/{mid}", ADMIN)
        cas.append(m.get("created_at"))
    return ids[0], ids[1], cas[0], cas[1]


HID = [None]  # harness id shared with the pair-registration helper


def main():
    print("Gate 13 — brain profiles: a model is a resource, never the member")
    bin_path = find_bin()
    node_a = node_b = None
    mock = None
    mock_spawned = False
    ok_all = True
    try:
        if not check("scratch binary located", bool(bin_path),
                     "build it first (target\\brain-scratch\\release\\legion-core.exe) "
                     "or set LEGION_BIN"):
            print("GATE-FAIL: gate13 — no binary to test")
            sys.exit(1)
        use_override = bool(os.environ.get("LEGION_URL"))
        # node A is ALWAYS spawned by this gate: the unconfigured probe (e)
        # needs a node launched with LEGION_BIGLLM_URL unset, and without the
        # LEGION_URL override it also carries the main profile checks
        node_a = ScratchNode(PORT_A, DATA_A)  # bigllm env deliberately absent
        node_a.start(bin_path)
        s, h = call("GET", "/health")
        check("scratch node up (LEGION_BIGLLM_URL unset)", s == 200 and bool(h.get("ok")),
              f"status {s}: {str(h)[:120]}")

        # ---- a. member setup through the harness lane ------------------------
        ts = int(time.time())
        hname = f"gate13-harness-{ts}"
        _, hh = call("POST", "/v1/harnesses", ADMIN, {"name": hname})
        _, lst = call("GET", "/v1/harnesses", ADMIN)
        hid = hh.get("harness_id") or next(
            (x.get("id") for x in lst.get("items", []) if x.get("name") == hname), None)
        hcred = hh.get("credential")
        check("harness stood up (credential returned once)", bool(hid and hcred),
              f"{str(hh)[:120]}")
        HID[0] = hid

        _, reg = call("POST", "/v1/members/register", hcred, {
            "name": f"G13Brain-{ts}", "harness_id": hid, "member_type": "native",
            "capabilities": ["coding", "gate13"]})
        mid, mcred = reg.get("member_id"), reg.get("credential")
        check("member assimilated (credential returned once)", bool(mid and mcred),
              f"{str(reg)[:140]}")

        _, mb = call("GET", f"/v1/members/{mid}/brain", ADMIN)
        bp = mb.get("brain_profile") or {}
        default_ok = s == 200 and mb.get("member_id") == mid \
            and bp.get("primary") == "" and bp.get("alternatives") == [] \
            and bp.get("mode") == "one_shot" and bp.get("interface") == "" \
            and bp.get("fallback") == "stop"
        check("GET brain: the honest default profile "
              "{primary \"\", alternatives [], mode one_shot, interface \"\", fallback stop}",
              default_ok, f"status {s}: {str(mb)[:200]}")
        des = mb.get("designation") or {}
        check("GET brain: designation context honest (is_brain false, brain_source none)",
              des.get("is_brain") is False and des.get("brain_source") == "none",
              f"{str(des)[:120]}")

        # identity snapshot BEFORE any profile change (identity law, check d)
        _, before = call("GET", f"/v1/members/{mid}", ADMIN)
        ident_fields = ["id", "name", "member_type", "harness_id", "model",
                        "capabilities", "parent_id", "fingerprint_sig", "personality"]
        before_ident = {k: before.get(k) for k in ident_fields}

        # ---- b. the profile PUT ----------------------------------------------
        s, out = call("PUT", f"/v1/brain/{mid}", ADMIN, {
            "primary": "lfm3-omni-2b",
            "alternatives": ["qwen35-vision", "minicpm5"],
            "mode": "agent", "fallback": "next"})
        check("PUT profile -> 200", s == 200 and out.get("ok") is True,
              f"status {s}: {str(out)[:160]}")

        _, mb2 = call("GET", f"/v1/members/{mid}/brain", ADMIN)
        bp2 = mb2.get("brain_profile") or {}
        five_ok = (bp2.get("primary") == "lfm3-omni-2b"
                   and bp2.get("alternatives") == ["qwen35-vision", "minicpm5"]
                   and bp2.get("mode") == "agent"
                   and bp2.get("interface") == ""
                   and bp2.get("fallback") == "next")
        check("GET brain reflects all five profile fields", five_ok, f"{str(bp2)[:200]}")

        _, act = call("GET", "/v1/activity", ADMIN)
        tail = " | ".join(f"{x.get('kind')} {x.get('detail')}"
                          for x in (act.get("items", []) if isinstance(act, dict) else [])[:80])
        check("audit carries brain-profile-set", "brain-profile-set" in tail, tail[:200])

        # ---- c. NEGATIVE law --------------------------------------------------
        s, out = call("PUT", f"/v1/brain/{mid}", ADMIN, {"mode": "yolo"})
        check("NEGATIVE: PUT mode 'yolo' -> 400 naming mode",
              s == 400 and names_rule(out, "mode"), f"status {s}: {err_text(out)[:120]}")
        _, mb3 = call("GET", f"/v1/members/{mid}/brain", ADMIN)
        check("a refused PUT leaves the stored profile untouched (mode still agent)",
              (mb3.get("brain_profile") or {}).get("mode") == "agent",
              str(mb3.get("brain_profile"))[:120])

        s, out = call("PUT", f"/v1/brain/{mid}", ADMIN, {"fallback": "explode"})
        check("NEGATIVE: PUT fallback 'explode' -> 400 naming fallback",
              s == 400 and names_rule(out, "fallback"), f"status {s}: {err_text(out)[:120]}")

        s, out = call("PUT", f"/v1/brain/{mid}", mcred, {"primary": "self-service-model"})
        check("NEGATIVE: PUT by the member's OWN credential -> 403 admin-only",
              s == 403, f"status {s}: {err_text(out)[:120]}")

        _, freg = call("POST", "/v1/members/register", hcred, {
            "name": f"G13Foreign-{ts}", "harness_id": hid, "member_type": "native",
            "capabilities": ["gate13"]})
        fcred = freg.get("credential")
        s, out = call("GET", f"/v1/members/{mid}/brain", fcred)
        check("NEGATIVE: GET brain with a foreign member credential -> 403",
              s == 403, f"status {s}: {err_text(out)[:120]}")

        # ---- d. IDENTITY law --------------------------------------------------
        _, after = call("GET", f"/v1/members/{mid}", ADMIN)
        after_ident = {k: after.get(k) for k in ident_fields}
        drift = [k for k in ident_fields if before_ident.get(k) != after_ident.get(k)]
        check("IDENTITY law: id/name/type/harness/model/capabilities/parent_id/"
              "fingerprint/personality UNCHANGED by the profile change",
              not drift, f"drifted fields: {drift}")

        # ---- e. bigllm UNCONFIGURED on the unconfigured scratch node ----------
        s, out = call("GET", "/v1/bigllm/models", ADMIN, base=URL_A)
        check("UNCONFIGURED gateway -> 503 with the exact honest error "
              "(catalogue hidden, not faked)",
              s == 503 and out.get("ok") is False and out.get("error") == UNCONFIGURED_ERROR,
              f"status {s}: {err_text(out)[:200]}")

        # ---- f. CONFIGURED probe: mock gateway + second scratch node ----------
        try:
            if port_busy(PORT_MOCK):
                raise RuntimeError(f"port {PORT_MOCK} already answers — refusing to reuse it")
            mock = start_mock()
            mock_spawned = True
        except Exception as e:
            mock = None
            check("mock big-llm gateway started on :8599", False, str(e))
        if mock_spawned:
            node_b = ScratchNode(PORT_B, DATA_B,
                                 bigllm_url=f"http://127.0.0.1:{PORT_MOCK}",
                                 bigllm_token=MOCK_TOKEN)
            try:
                node_b.start(bin_path)
            except Exception as e:
                node_b = None
                check("configured scratch node :8612 up (LEGION_BIGLLM_URL set)", False, str(e))
            if node_b:
                MOCK_AUTH_SEEN[0] = "(no request reached the mock)"
                s, out = call("GET", "/v1/bigllm/models", ADMIN, base=URL_B)
                models = out.get("models") or []
                ids = {m.get("id") if isinstance(m, dict) else m for m in models}
                check("CONFIGURED gateway -> 200, count 2, gateway 'big-llm'",
                      s == 200 and out.get("ok") is True and out.get("count") == 2
                      and out.get("gateway") == "big-llm",
                      f"status {s}: {str(out)[:200]}")
                check("the catalogue lists the mock's models (mock-brain-a, mock-brain-b)",
                      {"mock-brain-a", "mock-brain-b"} <= ids, f"ids={sorted(ids)}")
                check("the proxy forwarded the Bearer token to the gateway",
                      MOCK_AUTH_SEEN[0] == f"Bearer {MOCK_TOKEN}",
                      f"gateway saw Authorization={MOCK_AUTH_SEEN[0]}")

                stop_mock(mock)
                mock_spawned = False
                s, out = call("GET", "/v1/bigllm/models", ADMIN, base=URL_B)
                check("mock killed -> 502 unreachable, honest error + hint "
                      "(and proof of NO caching — a cache would still answer 200)",
                      s == 502 and out.get("ok") is False
                      and err_text(out).startswith("big-llm gateway unreachable")
                      and out.get("hint") == UNREACHABLE_HINT,
                      f"status {s}: {str(out)[:220]}")

        # ---- g. designation tie-break -----------------------------------------
        pick_ok = False
        pick1 = other = None
        for attempt in range(1, 6):
            e1, e2, ca1, ca2 = register_same_second_pair(hcred, ts, attempt)
            if ca1 and ca1 == ca2:
                check("two executives share the exact same created_at "
                      f"({ca1})", True)
                _, exs = call("GET", "/v1/executive/state", ADMIN)
                pick1 = ((exs.get("brain") or {}).get("member_id"))
                pick_ok = pick1 in (e1, e2)
                if not pick_ok:
                    check("finder picks within the same-second executive pair "
                          "(no other executives on the scratch node)", False,
                          f"pick={pick1} pair={[e1, e2]} state={str(exs)[:160]}")
                else:
                    oldest = min(e1, e2)
                    check("finder picks the OLDEST id (unchanged law: created_at ties "
                          "resolve by id)", pick1 == oldest,
                          f"pick={pick1} pair={[e1, e2]} oldest={oldest}")
                    other = e2 if pick1 == e1 else e1
                    s2, _ = call("PUT", f"/v1/brain/{other}", ADMIN,
                                 {"primary": "lfm3-omni-2b", "mode": "agent"})
                    _, exs2 = call("GET", "/v1/executive/state", ADMIN)
                    pick2 = (exs2.get("brain") or {}).get("member_id")
                    check("profile on the NEWER one — finder STILL picks the oldest "
                          "(profile does not override designation)",
                          s2 == 200 and pick2 == pick1,
                          f"status {s2} before={pick1} after={pick2}")
                break
            # dud pair (a second boundary split the registrations): revoke both
            # honestly so the duds can never be designated
            for d in (e1, e2):
                if d:
                    call("PATCH", f"/v1/members/{d}", ADMIN, {"admin_status": "revoked"})
        if not pick_ok:
            check("designation tie-break: a same-second executive pair was formed", False,
                  "5 attempts failed to land two registrations on one created_at second")

        # ---- h. the gate is clean python --------------------------------------
        try:
            py_compile.compile(os.path.abspath(__file__), doraise=True)
            check("py_compile clean", True)
        except py_compile.PyCompileError as e:
            check("py_compile clean", False, str(e)[:200])
        try:
            with open(os.path.abspath(__file__), "r", encoding="utf-8") as f:
                ast.parse(f.read())
            check("ast.parse clean", True)
        except SyntaxError as e:
            check("ast.parse clean", False, str(e)[:200])

    finally:
        # the gate only ever kills what it spawned
        if node_a:
            node_a.stop()
        if node_b:
            node_b.stop()
        if mock_spawned and mock:
            stop_mock(mock)

    failed = [n for n, ok in steps if not ok]
    print()
    if failed:
        print(f"GATE-FAIL: gate13 — {len(failed)} failed: {failed}")
        sys.exit(1)
    print(f"GATE-PASS: gate13 — {len(steps)}/{len(steps)} checks green. "
          f"A model is not a member: the brain profile rides on the member and "
          f"never rewrites its identity; the big-llm catalogue is an honest "
          f"external VIEW (hidden when unconfigured, down when down); "
          f"designation stays collective — the profile personal. Made by monkeys 🐒")


if __name__ == "__main__":
    main()
