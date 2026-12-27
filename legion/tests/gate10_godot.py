#!/usr/bin/env python3
"""LEGION Gate 10 — the Godot bridge: LEGION builds a real game.

The owner's objective, verbatim: "pinball 3d adventure game". This gate
proves the moment a Legion monkey BUILDS it:

  1. the bridge (legion/bridge_godot.py) assimilates as godot-builder*
     through the standard harness flow and shows up in discovery with the
     godot capability, honestly online;
  2. a project contract ("Pinball Adventure <ts>") is created + activated
     with the builder as participant;
  3. delegation through the contract kernel creates a REAL task assigned
     to the builder (requester = contract owner);
  4. the bridge picks the task up, GENERATES a complete Godot 4.8 project
     under legion/godot-workspace/pinball-adventure/ and VERIFIES it with
     the engine headless (--import, --check-only, a short --quit-after run
     that must print "[pinball] boot" with zero script errors), then
     completes the task with its evidence in the result;
  5. FILE TRUTH: project.godot + scenes/main.tscn + scripts/main.gd exist;
     main.gd carries the boot truth line and the quest;
  6. ENGINE TRUTH: the verify run log holds "[pinball] boot" and no
     SCRIPT ERROR / Parse Error lines (degraded honestly to
     generation-only if the engine binary was not found);
  7. KERNEL TRUTH: the project shows active in the executive state, the
     contract detail carries the delegated task in its history, and
     /v1/activity contains the contract-delegate audit;
  8. both new files ast-parse and py_compile clean.

Prints GATE-PASS: gate10 on success (full, or degraded generation-only
with an honest note when no engine binary exists on the box).
"""
import ast
import json
import os
import py_compile
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)                      # legion/
BRIDGE = os.path.join(REPO, "bridge_godot.py")
WORKSPACE = os.path.normpath(os.path.join(REPO, "godot-workspace"))
PROJECT = os.path.join(WORKSPACE, "pinball-adventure")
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
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}
    except urllib.error.URLError as e:
        return 0, {"error": str(e)}


def read_text(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def py_clean(path):
    """ast.parse + py_compile both clean; cfile goes to temp (no __pycache__
    litter next to the source)."""
    src = read_text(path)
    ast.parse(src)
    py_compile.compile(path, cfile=os.path.join(
        tempfile.gettempdir(), "gate10_%s.pyc" % abs(hash(path))), doraise=True)
    return True


def main():
    ts = int(time.time())
    print("Gate 10 — the Godot bridge (LEGION builds a pinball 3d adventure game)")

    s, h = call("GET", "/health")
    check("live node up", s == 200 and bool(h.get("ok")), f"status {s}: {str(h)[:120]}")
    if not (s == 200 and h.get("ok")):
        print("GATE-FAIL: gate10 — the LEGION node is not reachable")
        sys.exit(1)

    bridge = None
    degraded = False
    try:
        # ---- (1) spawn the bridge, wait for the builder in discovery -------
        bridge = subprocess.Popen(
            [sys.executable, BRIDGE, "--url", URL, "--admin-token", ADMIN,
             "--once", "--workspace", WORKSPACE],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            cwd=REPO)
        mid = ""
        online = False
        deadline = time.time() + 30
        while time.time() < deadline and not mid:
            s, d = call("GET", "/v1/discovery?capability=godot&available=true")
            for m in (d.get("items", []) if isinstance(d, dict) else []):
                if str(m.get("name", "")).startswith("godot-builder"):
                    mid = m.get("id", "")
                    online = bool(m.get("available"))
                    break
            if not mid:
                time.sleep(1.0)
        check("bridge assimilated — godot-builder* in discovery, available",
              bool(mid) and online, "no godot-builder member appeared within 30s")
        if not mid:
            bridge.kill()  # before any pipe read — reading a live pipe blocks
            out = bridge.stdout.read() if bridge.stdout else ""
            print(out[-1500:])
            print("GATE-FAIL: gate10 — the bridge never assimilated")
            sys.exit(1)

        # ---- (2) the project contract --------------------------------------
        s, c = call("POST", "/v1/contracts", ADMIN, {
            "kind": "project", "title": f"Pinball Adventure {ts}",
            "objective": "Build a pinball 3d adventure game",
            "participants": [mid], "permissions": ["task"],
            "completion": "a verified Godot project exists with import+run evidence"})
        pid = c.get("id") if isinstance(c, dict) else None
        check("project contract created (201 with an id)", s == 201 and bool(pid),
              f"status {s}: {str(c)[:140]}")
        if not pid:
            print("GATE-FAIL: gate10 — the project contract did not create")
            sys.exit(1)
        s, a = call("POST", f"/v1/contracts/{pid}/activate", ADMIN, {})
        s, rec = call("GET", f"/v1/contracts/{pid}", ADMIN)
        check("contract activated (draft -> active)",
              s == 200 and rec.get("status") == "active",
              f"status={rec.get('status')} (http {s})")

        # ---- (3) delegation through the kernel ------------------------------
        s, dl = call("POST", f"/v1/contracts/{pid}/delegate", ADMIN, {
            "member_id": mid,
            "title": "Build a pinball 3d adventure game",
            "description": "3D pinball table: ball, flippers, bumpers, "
                           "quest bumpers, treasure, score UI; Godot 4.8 compat"})
        task_id = dl.get("task_id") if isinstance(dl, dict) else None
        check("delegate accepted (200 with task_id)", s == 200 and bool(task_id),
              f"status {s}: {str(dl)[:140]}")
        if not task_id:
            print("GATE-FAIL: gate10 — delegation did not produce a task")
            sys.exit(1)

        # ---- (4) the bridge builds; poll until completed ---------------------
        status, result = "", ""
        deadline = time.time() + 180
        while time.time() < deadline:
            _, tv = call("GET", "/v1/tasks", ADMIN)
            row = next((t for t in tv.get("items", []) if t.get("id") == task_id), None)
            if row:
                status = row.get("status", "")
                result = row.get("result", "")
                if status in ("completed", "failed"):
                    break
            time.sleep(3.0)
        check("task completed by the bridge (within 180s)", status == "completed",
              f"last status={status or 'unknown'}")
        degraded = "engine: not found" in result
        if status == "completed" and not degraded:
            check("result carries import evidence", "import ok" in result,
                  f"result: {result[:200]}")
        elif status == "completed" and degraded:
            print("  (i) engine binary not found — degraded generation-only run")

        # ---- (5) FILE TRUTH --------------------------------------------------
        proj_godot = os.path.join(PROJECT, "project.godot")
        main_tscn = os.path.join(PROJECT, "scenes", "main.tscn")
        main_gd = os.path.join(PROJECT, "scripts", "main.gd")
        godot_txt = read_text(proj_godot) if os.path.isfile(proj_godot) else ""
        gd_txt = read_text(main_gd) if os.path.isfile(main_gd) else ""
        check("project.godot exists (Pinball Adventure, compat renderer)",
              os.path.isfile(proj_godot) and 'config/name="Pinball Adventure"' in godot_txt
              and 'renderer/rendering_method="gl_compatibility"' in godot_txt,
              f"exists={os.path.isfile(proj_godot)}")
        check("scenes/main.tscn exists", os.path.isfile(main_tscn),
              str(main_tscn))
        check("scripts/main.gd exists and carries the boot truth line + quest",
              os.path.isfile(main_gd) and "[pinball] boot" in gd_txt
              and "quest" in gd_txt.lower(),
              f"exists={os.path.isfile(main_gd)}")

        # ---- (6) ENGINE TRUTH -------------------------------------------------
        run_log = os.path.join(PROJECT, "verify", "run.log")
        if degraded:
            print("  (i) ENGINE TRUTH skipped honestly — no engine binary on "
                  "this box; the gate passes generation-only (degraded)")
        elif os.path.isfile(run_log):
            run_txt = read_text(run_log)
            boot_ok = "[pinball] boot" in run_txt
            errs = [ln for ln in run_txt.splitlines()
                    if "SCRIPT ERROR" in ln or "Parse Error" in ln]
            check("engine truth: run log holds '[pinball] boot', zero script errors",
                  boot_ok and not errs,
                  f"boot={boot_ok} errors={errs[:2]}")
            if "[pinball] quest_complete" in run_txt:
                print("  (i) bonus evidence: the headless demo played the quest "
                      "end-to-end ([pinball] quest_complete in the run log)")
        else:
            check("engine truth: verify run log exists", False,
                  f"missing {run_log} (result said: {result[:120]})")

        # ---- (7) KERNEL TRUTH --------------------------------------------------
        s, st = call("GET", "/v1/executive/state", ADMIN)
        col = st.get("collective", {}) if isinstance(st, dict) else {}
        cc = col.get("contracts", {}) if isinstance(col, dict) else {}
        check("executive state shows the active project (contracts.active >= 1)",
              s == 200 and isinstance(cc, dict) and cc.get("active", 0) >= 1,
              f"contracts={str(cc)[:120]}")
        s, crec = call("GET", f"/v1/contracts/{pid}", ADMIN)
        hist = crec.get("history", []) if isinstance(crec, dict) else []
        delegated = [e for e in hist
                     if isinstance(e, dict)
                     and e.get("event") == "delegated"
                     and task_id in str(e.get("detail", ""))]
        check("contract history carries the delegated task (evidence trail)",
              s == 200 and bool(delegated),
              f"history events={[e.get('event') for e in hist if isinstance(e, dict)]}")
        s, act = call("GET", "/v1/activity", ADMIN)
        check("activity feed holds the contract-delegate audit",
              s == 200 and "contract-delegate" in json.dumps(act),
              "no 'contract-delegate' in /v1/activity")

        # ---- (8) both files parse + compile clean ------------------------------
        ok_bridge = ok_gate = False
        try:
            ok_bridge = py_clean(BRIDGE)
        except Exception as e:
            print(f"  (bridge compile error: {e})")
        try:
            ok_gate = py_clean(os.path.abspath(__file__))
        except Exception as e:
            print(f"  (gate compile error: {e})")
        check("bridge_godot.py + gate10_godot.py ast.parse + py_compile clean",
              ok_bridge and ok_gate)
    finally:
        if bridge is not None:
            bridge.kill()

    failed = [n for n, ok in steps if not ok]
    print()
    if failed:
        print(f"GATE-FAIL: gate10 — {len(failed)} failed: {failed}")
        sys.exit(1)
    mode = ("degraded generation-only — no engine binary on this box"
            if degraded else
            "full — engine verified the project with import + run evidence")
    print(f"GATE-PASS: gate10 — {len(steps)}/{len(steps)} checks green ({mode}). "
          f"A Legion monkey assimilated, took a delegated task and BUILT a real "
          f"game: Pinball Adventure. Made by monkeys 🐒")


if __name__ == "__main__":
    main()
