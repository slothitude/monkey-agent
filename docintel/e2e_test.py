#!/usr/bin/env python3
"""LEGION Document Intelligence — full end-to-end endpoint sweep.

House gate conventions: call()/check(), steps, GATE-PASS / GATE-FAIL (exit 1).
Expects the service already running on :8620 (spawns it if not).
"""
import base64
import io
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

if hasattr(sys.stdout, "reconfigure"):  # cp1252 consoles can't print ✓/✗
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
SERVICE = os.path.join(HERE, "docintel_service.py")
PY = os.path.join(HERE, "venv", "Scripts", "python.exe") if os.name == "nt" else \
    os.path.join(HERE, "venv", "bin", "python")
BASE = "http://127.0.0.1:" + os.environ.get("DOCINTEL_PORT", "8620")

_steps = []


def check(name, ok, detail=""):
    _steps.append((name, bool(ok)))
    mark = "✓" if ok else "✗"
    line = f"  {mark} {name}"
    if detail:
        line += f" — {detail}"
    print(line if ok else line)
    return bool(ok)


def call(path, data=None, method=None, headers=None, timeout=180, raw=False):
    url = BASE + path
    req = urllib.request.Request(url, method=method or ("POST" if data is not None else "GET"))
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
            body = r.read()
            return r.status, (body if raw else json.loads(body))
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            return e.code, (body if raw else json.loads(body))
        except Exception:
            return e.code, {}
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ValueError) as e:
        return 0, {"error": f"{type(e).__name__}: {e}"}


def ensure_service():
    st, _ = call("/healthz", timeout=5)
    if st == 200:
        print("  service already running — reusing it")
        return None
    env = dict(os.environ)
    env.setdefault("LITEPARSE_MODEL_DIR", os.path.join(HERE, "models"))
    proc = subprocess.Popen([PY, SERVICE], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(40):
        time.sleep(0.5)
        st, _ = call("/healthz", timeout=5)
        if st == 200:
            print("  spawned service pid", proc.pid)
            return proc
    raise SystemExit("GATE-FAIL: service did not come up")


def make_page_png():
    """Render a second, different document (a delivery docket)."""
    from PIL import Image, ImageDraw, ImageFont

    def font(sz, bold=False):
        for p in ([r"C:\Windows\Fonts\arialbd.ttf"] if bold else []) + \
                 ([r"C:\Windows\Fonts\arial.ttf"] if not bold else []):
            try:
                return ImageFont.truetype(p, sz)
            except Exception:
                continue
        return ImageFont.load_default()

    img = Image.new("RGB", (1654, 2338), "white")
    d = ImageDraw.Draw(img)
    d.text((160, 150), "REEFWORKS DELIVERY DOCKET", fill="black", font=font(88, True))
    d.text((160, 320), "DOCKET #DW-7741", fill="black", font=font(66, True))
    d.text((160, 460), "Site: Cairns Marina — Pontoon 4", fill="black", font=font(56))
    d.text((160, 580), "Received by: F. Nemo", fill="black", font=font(56))
    y = 760
    for row in [("Item", "Qty"), ("Anchor chain 10mm", "12 m"),
                ("Anode kit zinc", "6 pcs"), ("Bilge pump 12V", "2 units")]:
        x = 160
        for cell in row:
            d.text((x, y), cell, fill="black", font=font(54)); x += 800
        d.line((160, y + 78, 1500, y + 78), fill="black", width=4)
        y += 120
    d.text((160, y + 120), "TOTAL ITEMS: 20  —  Checked: AU$455.00", fill="black", font=font(64, True))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def main():
    print("=" * 72)
    print("LEGION Document Intelligence — e2e endpoint sweep (:8620)")
    print("=" * 72)
    proc = ensure_service()
    try:
        # --- 1. dashboard -------------------------------------------------
        st, body = call("/", timeout=10, raw=True)
        check("GET / serves the GUI dashboard",
              st == 200 and b"<!DOCTYPE html" in body[:64] and b"LEGION" in body)
        check("GUI references pipeline + PWA manifest",
              b"manifest" in body and b"pipeline" in body.lower())

        # --- 2. healthz ----------------------------------------------------
        st, h = call("/healthz", timeout=15)
        check("healthz ok with honest verifiers",
              st == 200 and h.get("ok") is True and "vision" in (h.get("verifiers") or {})
              and "jev" in (h.get("verifiers") or {}))
        check("healthz names ocr engine + quality gate",
              (h.get("ocr") or {}).get("engine") == "ocria-nano"
              and (h.get("ocr") or {}).get("loaded") is True
              and h.get("quality_gate") in (True, "on"))

        # --- 3. scan -------------------------------------------------------
        png = make_page_png()
        st, sc = call("/v1/scan", data=png, headers={"Content-Type": "application/octet-stream"})
        imgs = (sc.get("images") or {})
        check("scan: quality verdict ok + three versions + rectified page",
              st == 200 and sc.get("ok") is True
              and (sc.get("quality") or {}).get("verdict") == "ok"
              and all(k in imgs for k in ("colour", "enhanced", "binary"))
              and bool(sc.get("rectified")))
        check("scan echoes original bytes (preservation law)",
              base64.b64decode(sc.get("original_b64", "")) == png)
        check("scan reports model_versions",
              isinstance(sc.get("model_versions"), dict) and sc.get("model_versions"))

        # --- 4. read -------------------------------------------------------
        st, rd = call("/v1/read", data=png, headers={"Content-Type": "application/octet-stream"}, timeout=300)
        rid = rd.get("id")
        ocr = rd.get("ocr") or {}
        check("read: full pipeline ok with decision + reason",
              st == 200 and rd.get("ok") is True and rd.get("decision") in ("verified", "unverified")
              and bool(rd.get("decision_reason")))
        check("read: extraction legible (docket needles)",
              "7741" in (ocr.get("markdown") or "") or "TOTAL ITEMS" in (ocr.get("markdown") or ""))
        check("read: verifications carry verifier names",
              all((v or {}).get("verifier") for v in (rd.get("verifications") or []))
              and len(rd.get("verifications") or []) > 0)
        check("read: every score in 0..1",
              all(0.0 <= v.get("score", 0.0) <= 1.0 for v in (rd.get("verifications") or [])
                  if isinstance(v.get("score"), float)))

        # --- 5. refuse garbage honestly ------------------------------------
        st, bad = call("/v1/read", data=b"not an image at all",
                       headers={"Content-Type": "application/octet-stream"}, timeout=60)
        check("garbage bytes -> honest {ok:false} error (no fake page)",
              st in (200, 400, 415, 500) and bad.get("ok") is False and bool(bad.get("error")))

        # --- 6. records ----------------------------------------------------
        st, lst = call("/v1/records", timeout=15)
        ids = [r.get("id") for r in (lst.get("records") or [])]
        check("records list includes the new docket", rid in ids)
        st, rec = call("/v1/records/" + rid, timeout=15)
        check("record round-trip: source hash + images + ocr + intel + models",
              st == 200 and rec.get("source_sha256") and (rec.get("images") or {})
              and (rec.get("ocr") or {}).get("markdown") and rec.get("intelligence")
              and rec.get("model_versions"))
        st, _ = call("/v1/records/" + rid, method="DELETE", timeout=10)
        check("archive is append-only (DELETE -> 405)", st == 405)

        # --- 7. graph ------------------------------------------------------
        st, g = call("/v1/graph", timeout=15)
        nodes = g.get("nodes") or []
        check("graph has nodes with provenance", st == 200 and len(nodes) > 0
              and all(n.get("docs") for n in nodes[:5]))
        check("graph nodes link back to the docket",
              any(rid in (n.get("docs") or []) for n in nodes))

        # --- 8. search (all modes) ----------------------------------------
        st, sr = call("/v1/search", data=json.dumps({"query": "docket 7741 anchor"}).encode(),
                      headers={"Content-Type": "application/json"}, timeout=60)
        hits = sr.get("hits") or []
        check("hybrid search finds the docket",
              st == 200 and sr.get("ok") is True and len(hits) > 0
              and any("7741" in (h.get("text") or "") or "docket" in (h.get("text") or "").lower()
                      for h in hits))
        modes_ok = True
        for mode in ("lexical", "graph", "vector"):
            st, mr = call("/v1/search", data=json.dumps({"query": "anchor chain", "mode": mode}).encode(),
                          headers={"Content-Type": "application/json"}, timeout=60)
            if not (st == 200 and mr.get("ok") is True):
                modes_ok = False
            if mode == "vector":
                print(f"    [vector] ok:{mr.get('ok')} note:{str(mr.get('note'))[:70]} "
                      f"hits:{len(mr.get('hits') or [])}")
        check("search modes respond honestly (lexical/graph/vector)", modes_ok)

        # --- 9. lookup (traceability law) ----------------------------------
        st, lk = call("/v1/lookup", data=json.dumps({"term": "7741"}).encode(),
                      headers={"Content-Type": "application/json"}, timeout=60)
        passages = lk.get("passages") or []
        check("lookup returns provenance passages (doc/chunk/page/bbox)",
              st == 200 and len(passages) > 0
              and all(p.get("doc_id") and p.get("chunk_id") and p.get("page") is not None
                      and p.get("bbox_px") for p in passages))

        # --- 10. related ----------------------------------------------------
        st, rel = call("/v1/related/" + rid, timeout=15)
        check("related endpoint responds honestly",
              st == 200 and rel.get("ok") is True and "related" in rel)

        # --- 11. analyst (LFM3) ---------------------------------------------
        st, an = call("/v1/analyst",
                      data=json.dumps({"text": (ocr.get("markdown") or "")[:1500]}).encode(),
                      headers={"Content-Type": "application/json"}, timeout=180)
        a = an.get("analysis") or {}
        check("analyst answers via LFM3 lane with structured analysis",
              st == 200 and an.get("ok") is True and a and
              (a.get("summary") or a.get("executive_summary") or a.get("entities") or a.get("facts")))
        print(f"    [analyst] model={an.get('model')} keys={sorted(a.keys())[:8]}")

        # --- 12. verify endpoint --------------------------------------------
        st, vf = call("/v1/verify", data=json.dumps({"record_id": rid}).encode(),
                      headers={"Content-Type": "application/json"}, timeout=180)
        check("verify endpoint honest (vision lane down -> unverified)",
              st == 200 and vf.get("ok") is True
              and vf.get("decision") in ("verified", "unverified"))

        # --- 13. malformed input --------------------------------------------
        st, mj = call("/v1/search", data=b"{broken json",
                      headers={"Content-Type": "application/json"}, timeout=30)
        check("malformed JSON -> honest {ok:false}", st in (200, 400) and mj.get("ok") is False)

        # --- summary ---------------------------------------------------------
        passed = sum(1 for _, ok in _steps if ok)
        print("-" * 72)
        print(f"steps: {passed}/{len(_steps)} passed")
        if passed == len(_steps):
            print("GATE-PASS: docintel-e2e")
            return 0
        print("GATE-FAIL: docintel-e2e")
        return 1
    finally:
        if proc is not None:
            proc.terminate()


if __name__ == "__main__":
    sys.exit(main())
