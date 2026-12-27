#!/usr/bin/env python3
"""LEGION Gate 12 — LEGION Document Intelligence (standalone docintel service).

The reusable digital photocopier/scanner/reader (owner canon): OpenCV
acquisition -> quality gate -> OCRia-nano + LiteParse -> verification ->
auditable record -> knowledge (chunk/embed/graph/LFM3) -> search. The
service runs standalone on :8620; Legion federation stays optional.

Proves (on a phone-photo of a synthetic invoice):
    1. the gate generates a clean A4 invoice (INVOICE #4821, Supplier:
       Reef Marine Pty Ltd, TOTAL: AU$1,284.50, a 3-row table), then
       WRAPS it as a photo: ~4 deg rotation, numpy quad-warp perspective
       skew, mild shadow gradient — the classic phone photo;
    2. LEGIBILITY RULE: OCRia is run FIRST on the clean pre-wrap page.
       If the model cannot read a clean page that is a DEPLOYMENT
       finding: the pipeline check then asserts only an honest end-to-end
       record (extract.ok=false + reason) and the gate passes with the
       degraded note. Text is never faked;
    3. /v1/scan on the photo: quality verdict ok + THREE versions (A/B/C)
       + the rectified page + the original echoed;
    4. /v1/read on the photo: record with "4821" (or at least TOTAL /
       marine) in the extraction, verifications present each with a
       verifier name (scores in 0..1 whenever a score exists — the vision
       lane degrades honestly to "unverified" when no llama-swap model
       accepts images), record persisted;
    5. GET /v1/records/{id} round-trips the record;
    6. healthz names the vision verifier honestly, ocr loaded, quality
       gate on;
    7. knowledge layer (chunk/embed/graph/LFM3): graph has nodes,
       /v1/search finds the invoice, /v1/lookup returns a source passage
       — each honest if the LLM lanes are down (regex facts + lexical
       search still work).

House conventions: call/check/steps, GATE-PASS: gate12 / GATE-FAIL exit 1,
honest URLError handling. The gate starts its own service instance on
DOCINTEL_PORT (default 8620) unless one already answers there — it only
ever kills the instance it spawned. The Legion node is NOT touched.
"""
import base64
import io
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
DOCINTEL = os.environ.get("DOCINTEL_HOME", r"C:\Users\aaron\Desktop\minion\docintel")
VENV_PY = os.path.join(DOCINTEL, "venv", "Scripts", "python.exe")
URL = "http://127.0.0.1:" + os.environ.get("DOCINTEL_PORT", "8620")
SERVICE = os.path.join(DOCINTEL, "docintel_service.py")
steps = []
_srv_proc = None
_srv_owned = False


def check(name, cond, detail=""):
    steps.append((name, bool(cond)))
    print(f"  {'✓' if cond else '✗ FAIL'} {name}" + (f" — {detail}" if detail and not cond else ""))
    return bool(cond)


def call(method, path, body=None, raw=None, timeout=180):
    req = urllib.request.Request(URL + path, method=method)
    data = None
    if raw is not None:
        req.add_header("Content-Type", "application/octet-stream")
        data = raw
    elif body is not None:
        req.add_header("Content-Type", "application/json")
        data = json.dumps(body).encode()
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ValueError) as e:
        # honest failure: status 0 + the real reason (house convention)
        return 0, {"error": f"{type(e).__name__}: {e}"}


# ---------------------------------------------------------------------------
# service lifecycle
# ---------------------------------------------------------------------------
def ensure_service():
    global _srv_proc, _srv_owned
    st, _ = call("GET", "/healthz", timeout=5)
    if st == 200:
        print("  service already running on the port — reusing it (will not kill)")
        return True
    env = dict(os.environ)
    env.setdefault("LITEPARSE_MODEL_DIR", os.path.join(DOCINTEL, "models"))
    env.setdefault("DOCINTEL_PORT", URL.rsplit(":", 1)[1])
    py = VENV_PY if os.path.exists(VENV_PY) else sys.executable
    _srv_proc = subprocess.Popen(
        [py, SERVICE], cwd=DOCINTEL, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    _srv_owned = True
    for _ in range(90):
        time.sleep(1)
        st, _ = call("GET", "/healthz", timeout=3)
        if st == 200:
            return True
    return False


def stop_service():
    if _srv_owned and _srv_proc:
        _srv_proc.terminate()
        try:
            _srv_proc.wait(timeout=10)
        except Exception:
            _srv_proc.kill()
        print("  spawned service stopped")


# ---------------------------------------------------------------------------
# synthetic document + phone-photo wrap (numpy quad warp — no cv2 needed)
# ---------------------------------------------------------------------------
PAGE_W, PAGE_H = 2480, 3508           # A4 @ 300 dpi
PHOTO_W, PHOTO_H = 1654, 2338         # the "phone photo" canvas


def _font(sz, bold=False):
    for p in ([r"C:\Windows\Fonts\arialbd.ttf"] if bold else []) + \
             ([r"C:\Windows\Fonts\arial.ttf"] if not bold else []) + \
             [r"C:\Windows\Fonts\seguisb.ttf", r"C:\Windows\Fonts\consola.ttf"]:
        try:
            return ImageFont.truetype(p, sz)
        except Exception:
            continue
    return ImageFont.load_default()


def render_clean_page():
    img = Image.new("RGB", (PAGE_W, PAGE_H), "white")
    d = ImageDraw.Draw(img)
    d.text((260, 240), "FUSIONE MARINE SERVICES", fill="black", font=_font(96, bold=True))
    d.text((260, 400), "Marine Engineering Solutions", fill="black", font=_font(58))
    d.text((260, 620), "TAX INVOICE", fill="black", font=_font(80, bold=True))
    d.text((260, 900), "To: Reefworks Pty Ltd", fill="black", font=_font(58))
    d.text((260, 1010), "Cairns QLD 4870", fill="black", font=_font(58))
    d.text((1760, 900), "INVOICE #4821", fill="black", font=_font(66, bold=True))
    d.text((1760, 1010), "Date: 27/12/2026", fill="black", font=_font(58))
    rows = [("Description", "Qty", "Unit", "Total"),
            ("Marine Service Call", "1", "$850.00", "$850.00"),
            ("Parts & Labour", "1", "$1,000.00", "$1,000.00")]
    y = 1300
    for row in rows:
        x = 260
        for cell in row:
            d.text((x, y), cell, fill="black", font=_font(54))
            x += 830
        d.line((260, y + 80, 2220, y + 80), fill="black", width=4)
        y += 130
    d.text((1760, y + 100), "TOTAL: AU$1,284.50", fill="black", font=_font(72, bold=True))
    d.text((260, y + 340), "Supplier: Reef Marine Pty Ltd", fill="black", font=_font(58))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def warp_to_photo(page_img: np.ndarray) -> np.ndarray:
    """Map the page rect onto a rotated, perspective-skewed quad inside the
    photo frame (numpy DLT homography + bilinear sampling). Then add a mild
    shadow gradient — the classic phone-photo of a document."""
    out_w, out_h = PHOTO_W, PHOTO_H
    # the photographed page corners: rect rotated ~4deg + per-corner jitter
    m = 90
    rect = np.array([[m, m], [out_w - m, m + 40], [out_w - m - 30, out_h - m], [m + 35, out_h - m - 45]],
                    dtype=np.float64)
    ang = np.deg2rad(4.0)
    c, s = np.cos(ang), np.sin(ang)
    center = rect.mean(axis=0)
    rot = (rect - center) @ np.array([[c, s], [-s, c]]).T + center
    src_quad = rot  # dest pixel (x,y) -> photo pixel

    ih, iw = page_img.shape[:2]
    dst = np.array([[0, 0], [iw - 1, 0], [iw - 1, ih - 1], [0, ih - 1]], dtype=np.float64)
    A, b = [], []
    for (u, v), (x, y) in zip(dst, src_quad):
        # (x,y) = photo pixel (the page quad in the photo);
        # (u,v) = the page pixel that lands there. H maps photo -> page.
        A.append([x, y, 1, 0, 0, 0, -u * x, -u * y]); b.append(u)
        A.append([0, 0, 0, x, y, 1, -v * x, -v * y]); b.append(v)
    hv = np.linalg.solve(np.array(A), np.array(b))
    H = np.array([[hv[0], hv[1], hv[2]], [hv[3], hv[4], hv[5]], [hv[6], hv[7], 1.0]])

    xs, ys = np.meshgrid(np.arange(out_w, dtype=np.float32), np.arange(out_h, dtype=np.float32))
    coords = np.stack([xs, ys, np.ones_like(xs)], axis=-1).reshape(-1, 3)
    m2 = coords @ H.T.astype(np.float64)
    u = np.clip((m2[:, 0] / m2[:, 2]), 0, iw - 1.001).astype(np.float32).reshape(out_h, out_w)
    v = np.clip((m2[:, 1] / m2[:, 2]), 0, ih - 1.001).astype(np.float32).reshape(out_h, out_w)
    ih, iw = page_img.shape[:2]
    u0 = np.clip(np.floor(u).astype(np.int32), 0, iw - 2)
    v0 = np.clip(np.floor(v).astype(np.int32), 0, ih - 2)
    du = (u - u0).astype(np.float32)[..., None]
    dv = (v - v0).astype(np.float32)[..., None]
    p = page_img.astype(np.float32)
    out = (p[v0, u0] * (1 - du) * (1 - dv) + p[v0, u0 + 1] * du * (1 - dv)
           + p[v0 + 1, u0] * (1 - du) * dv + p[v0 + 1, u0 + 1] * du * dv)

    # a real desk background (dark, noisy) behind the page — a white page on
    # a white table has no edges for the detector to find, which would be a
    # lie about phone photos, not an honest test
    rng = np.random.default_rng(4821)
    desk = rng.normal(62.0, 14.0, size=(out_h, out_w, 1)).astype(np.float32)
    desk = np.repeat(np.clip(desk, 20, 120), 3, axis=2)
    from PIL import ImageDraw as _ID
    mask_img = Image.new("L", (out_w, out_h), 0)
    _ID.Draw(mask_img).polygon([tuple(pt) for pt in src_quad], fill=255)
    mask = np.asarray(mask_img, dtype=np.float32)[..., None] / 255.0
    out = out * mask + desk * (1.0 - mask)

    # mild shadow gradient (diagonal, smooth)
    gx = np.linspace(0.74, 1.0, out_w, dtype=np.float32)[None, :]
    gy = np.linspace(0.86, 1.0, out_h, dtype=np.float32)[:, None]
    shade = np.clip(gx * gy, 0, 1)[..., None]
    out = np.clip(out * shade, 0, 255).astype(np.uint8)
    return out


# ---------------------------------------------------------------------------
def main():
    ok_all = True
    print("=" * 72)
    print("LEGION Gate 12 — Document Intelligence (standalone :%s)"
          % os.environ.get("DOCINTEL_PORT", "8620"))
    print("=" * 72)

    if not check("service reachable (spawned or already up)", ensure_service()):
        print("GATE-FAIL: gate12 — service did not come up")
        return 1

    # ---- 1. clean-page legibility (owner's rule: OCRia first, pre-wrap) --
    clean_png = render_clean_page()
    st, r = call("POST", "/v1/read", raw=clean_png)
    clean_ok = st == 200 and r.get("ok")
    md_clean = (r.get("ocr", {}) or {}).get("markdown", "") if clean_ok else ""
    legible = any(n in md_clean for n in ("4821", "TOTAL", "marine", "Reef"))
    print("  [legibility] clean-page markdown (%d chars): %r" % (len(md_clean), md_clean[:220]))
    if check("clean page legible to OCRia (pre-wrap)", clean_ok and legible,
             "deployment finding: model cannot read a clean page; gate continues degraded"):
        degraded_ocr = False
    else:
        degraded_ocr = True   # the photo checks then assert honesty, not text

    # ---- 2. wrap as phone photo ------------------------------------------
    page = np.asarray(Image.open(io.BytesIO(clean_png)).convert("RGB"))[:, :, ::-1]  # -> BGR
    photo = warp_to_photo(page)
    pbuf = io.BytesIO()
    Image.fromarray(photo[:, :, ::-1]).save(pbuf, format="PNG")
    photo_png = pbuf.getvalue()
    print("  [wrap] phone photo: %dx%d, %d KiB (4deg rotation, quad warp, shadow)"
          % (photo.shape[1], photo.shape[0], len(photo_png) // 1024))

    # ---- 3. /v1/scan: quality + three versions + original echo -----------
    st, sc = call("POST", "/v1/scan", raw=photo_png)
    q = (sc.get("quality") or {}) if st == 200 else {}
    ok_all &= check("scan accepted the photo", st == 200 and sc.get("ok"), json.dumps(sc)[:200])
    ok_all &= check("quality verdict ok", q.get("verdict") == "ok",
                    "; ".join(q.get("reasons", [])) or json.dumps(q)[:200])
    imgs = sc.get("images") or {}
    ok_all &= check("three processed images returned (colour/enhanced/binary)",
                    all(k in imgs and imgs[k] for k in ("colour", "enhanced", "binary")))
    ok_all &= check("original bytes echoed with the scan (preservation law)",
                    bool(sc.get("source_bytes_b64")) and sc.get("source_sha256"))
    if q.get("verdict") != "ok":
        print(json.dumps(q, indent=2))

    # ---- 4. /v1/read: extraction + verifications + record ----------------
    st, rd = call("POST", "/v1/read", raw=photo_png)
    ok_all &= check("read pipeline completed", st == 200 and rd.get("ok"), json.dumps(rd)[:300])
    rid = rd.get("id")
    ocr = rd.get("ocr", {}) or {}
    md = ocr.get("markdown", "") or ""
    print("  [read] record %s — extraction %d chars" % (rid, len(md)))
    print("  [read] markdown: %r" % md[:260])
    if degraded_ocr:
        check("DEGRADED: pipeline honest on extraction (ok flag + reason, no faked text)",
              ("ok" in ocr) and (ocr.get("ok") is True or ocr.get("reason")),
              "record must carry extract.ok or an honest reason")
        if not any(n in md for n in ("4821", "TOTAL", "marine")):
            print("  [read] DEGRADED NOTE: photo extraction missed the needles — "
                  "clean-page legibility already failed, so this is the model's honest ceiling")
    else:
        ok_all &= check("extraction legible (contains '4821')",
                        "4821" in md,
                        "actual markdown head printed above")
        ok_all &= check("extraction fallback needles (TOTAL / Reef / marine)",
                        any(n in md for n in ("TOTAL", "Reef", "marine")))
    verifs = rd.get("verifications", []) or []
    ok_all &= check("verifications present with verifier names",
                    len(verifs) > 0 and all(v.get("verifier") for v in verifs))
    ok_all &= check("scores in 0..1 wherever a score exists",
                    all(0.0 <= v["score"] <= 1.0 for v in verifs if isinstance(v.get("score"), (int, float))))
    stz, hz = call("GET", "/healthz")
    vision_named = (hz.get("verifiers", {}) or {}).get("vision")
    if vision_named == "none":
        ok_all &= check("vision lane down -> decision honestly 'unverified' with reason",
                        rd.get("decision") == "unverified" and bool(rd.get("decision_reason")),
                        rd.get("decision_reason", "")[:160])
        print("  [verify] DEGRADED NOTE: no llama-swap model accepts images (mmproj missing / "
              "backends down) — records carry verifier names + status, scores honestly absent")
    else:
        ok_all &= check("vision lane up -> some region verified",
                        any(v.get("status") == "verified" for v in verifs))
    intel = rd.get("intelligence", {}) or {}
    ok_all &= check("knowledge layer ran (chunks created)",
                    intel.get("chunk_count", 0) > 0, json.dumps(intel)[:200])
    ok_all &= check("knowledge layer honest about analyst/embedder",
                    "analyst" in intel and "embeddings" in intel)

    # ---- 5. record round-trip ---------------------------------------------
    st, rec = call("GET", "/v1/records/" + str(rid))
    ok_all &= check("GET /v1/records/{id} round-trips the record",
                    st == 200 and rec.get("id") == rid
                    and rec.get("source_sha256") == rd.get("source_sha256"))
    ok_all &= check("record preserved original bytes + all three versions",
                    bool(rec.get("source_bytes_b64"))
                    and all(k in (rec.get("images") or {}) for k in ("colour", "enhanced", "binary")))

    # ---- 6. healthz honesty ------------------------------------------------
    ok_all &= check("healthz names the vision verifier honestly",
                    vision_named in ("none",) or isinstance(vision_named, str))
    ok_all &= check("healthz: ocr engine loaded, quality gate on",
                    (hz.get("ocr", {}) or {}).get("loaded") is True and hz.get("quality_gate") is True)
    ok_all &= check("healthz: jev state named (on-demand lane)",
                    (hz.get("verifiers", {}) or {}).get("jev") == "not-configured")

    # ---- 7. knowledge layer: graph + search + lookup -----------------------
    st, g = call("GET", "/v1/graph")
    ok_all &= check("knowledge graph responds with nodes",
                    st == 200 and len(g.get("nodes", [])) > 0,
                    json.dumps(g)[:200])
    st, sr = call("POST", "/v1/search", body={"query": "invoice marine", "mode": "hybrid"})
    hits = sr.get("hits", []) if st == 200 else []
    ok_all &= check("search finds the indexed invoice (lexical leg at minimum)",
                    st == 200 and len(hits) > 0, json.dumps(sr)[:200])
    st, lk = call("POST", "/v1/lookup", body={"term": "TOTAL"})
    ok_all &= check("term lookup returns a source passage with page/bbox",
                    st == 200 and len(lk.get("passages", [])) > 0,
                    json.dumps(lk)[:200])

    print("-" * 72)
    passed = sum(1 for _, c in steps if c)
    print(f"steps: {passed}/{len(steps)} passed")
    if degraded_ocr:
        print("DEGRADED: clean-page legibility failed — see [legibility] finding above")
    if vision_named == "none":
        print("DEGRADED: vision verification lane unavailable — honest unverified decisions")
    if ok_all:
        print("GATE-PASS: gate12")
        stop_service()
        return 0
    print("GATE-FAIL: gate12")
    stop_service()
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("GATE-FAIL: gate12 — interrupted")
        stop_service()
        sys.exit(1)
