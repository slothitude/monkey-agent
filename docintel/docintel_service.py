#!/usr/bin/env python3
"""LEGION Document Intelligence — the standalone service (:8620).

A reusable digital photocopier/scanner/reader for any Monkey or human.
Standalone by canon: it works WITHOUT Legion, keeps auditable evidence
(original bytes + transformations + candidates + scores + model versions
+ decision — never discarded), and only OPTIONALLY federates completed
reads to a Legion node.

Pipeline (POST /v1/read):
    1. scanner.acquire        — OpenCV: find paper, flatten, clean, judge
    2. quality gate           — honest "re-shoot-needed" refusal unless force
    3. OCRia-nano + LiteParse — markdown/text + structured regions (bboxes)
    4. verification           — each region's text verified against the
                                rectified ORIGINAL colour crop (never the
                                binary) via the vision lane; JEV lane on
                                demand when DOCINTEL_JEV_URL is configured
    5. record                 — persisted to records/<id>.json, id returned

Federation (optional): if LEGION_URL + LEGION_TOKEN are set and reachable,
a completed read is POSTed to /v1/knowledge (access collective,
provenance "document-intelligence", tags docintel/verified). Absent or
down Legion degrades with a note — it never fails a read.

Run:
    venv\\Scripts\\python.exe docintel_service.py          # port 8620
    DOCINTEL_PORT=9000 venv\\Scripts\\python.exe docintel_service.py

Endpoints:
    GET  /healthz
    POST /v1/scan                  body: raw image bytes | {"image_b64"} | {"pdf_b64"}
    POST /v1/read                  body: {"image_b64"|"pdf_b64", force?}
    POST /v1/verify                body: {"image_b64", "candidate_text", "category"?}
    GET  /v1/records               list
    GET  /v1/records/{id}          full auditable record
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
if getattr(sys, "frozen", False):
    # PyInstaller build: bundled read-only data in _MEIPASS, persistent state
    # (records/models/tmp) lives next to the exe so it survives restarts.
    RESOURCE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    BASE_DIR = os.path.dirname(sys.executable)
else:
    RESOURCE_DIR = BASE_DIR = HERE
sys.path.insert(0, HERE)

HOME = os.environ.get("DOCINTEL_HOME", BASE_DIR)
RECORDS_DIR = os.path.join(HOME, "records")
os.makedirs(RECORDS_DIR, exist_ok=True)
# LiteParse model cache lives with the service so the folder stays relocatable.
os.environ.setdefault("LITEPARSE_MODEL_DIR", os.path.join(HOME, "models"))
# Pin temp into our own home: LiteParse (Rust) uses the process temp dir for
# its workspace, and harness-managed temp dirs can be cleaned up or ACL'd
# against it mid-run. We OVERRIDE (not setdefault) deliberately.
_home_tmp = os.path.join(HOME, "tmp")
os.makedirs(_home_tmp, exist_ok=True)
for _var in ("TMP", "TEMP", "TMPDIR"):
    os.environ[_var] = _home_tmp

SERVICE_VERSION = "docintel-1.0.0"
PORT = int(os.environ.get("DOCINTEL_PORT", "8620"))
MAX_BODY = 64 * 1024 * 1024
MAX_VERIFY_REGIONS = 12          # regions verified per read (cost bound)
DECISION_THRESHOLD = 0.6
LEGION_URL = os.environ.get("LEGION_URL", "http://127.0.0.1:8601").rstrip("/")
LEGION_TOKEN = os.environ.get("LEGION_TOKEN", "").strip()

import scanner                    # noqa: E402  (needs the venv's cv2)
import verify as verify_mod       # noqa: E402
from intelligence import Intelligence   # noqa: E402  (chunk/embed/graph/analyst/search)


# ---------------------------------------------------------------------------
# OCR stage: OCRia-nano through LiteParse (loaded lazily, cached)
# ---------------------------------------------------------------------------
class OcrEngine:
    def __init__(self):
        self.lock = threading.Lock()
        self.loaded = False
        self.error = None
        self.pulled = False
        self.loaded_at = None
        self._liteparse = None

    def ensure_loaded(self) -> bool:
        with self.lock:
            if self.loaded or self.error:
                return self.loaded
            try:
                from liteparse import LiteParse, models  # noqa: F401
                t0 = time.time()
                models.pull("ocria-nano")            # idempotent; sha256 verified
                self.pulled = True
                self.pull_seconds = round(time.time() - t0, 1)
                self._liteparse = LiteParse
                self.loaded = True
                self.loaded_at = time.time()
                print(f"[docintel] ocria-nano ready (pull {self.pull_seconds}s)", flush=True)
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"[:400]
                print(f"[docintel] ocria-nano load FAILED: {self.error}", flush=True)
            return self.loaded

    @staticmethod
    def _gi(obj, name, default=None):
        """Get attr-or-key — LiteParse objects may surface as attrs or dicts."""
        if isinstance(obj, dict):
            return obj.get(name, default)
        return getattr(obj, name, default)

    def parse(self, path: str) -> dict:
        """Parse one image/pdf file -> {ok, markdown, text, text_items, pages_meta}."""
        if not self.ensure_loaded():
            return {"ok": False, "engine": "ocria-nano",
                    "reason": "ocr engine not available: " + str(self.error)[:200]}
        try:
            md_res = self._liteparse(ocr_backend="ocria-nano", output_format="markdown").parse(path)
            js_res = self._liteparse(ocr_backend="ocria-nano", output_format="json").parse(path)
        except Exception as e:
            return {"ok": False, "engine": "ocria-nano", "reason": f"{type(e).__name__}: {e}"[:300]}

        markdown = self._gi(md_res, "text", "") or ""
        pages = self._gi(js_res, "pages", []) or []
        text_items, pages_meta, full_text = [], {}, []
        for p in pages:
            pnum = int(self._gi(p, "page_num", self._gi(p, "pageNum", len(pages_meta) + 1)) or 0)
            pw = self._gi(p, "width", 0) or 0
            ph = self._gi(p, "height", 0) or 0
            if pw and ph:
                pages_meta[pnum] = {"width_pt": float(pw), "height_pt": float(ph)}
            for it in (self._gi(p, "text_items", self._gi(p, "textItems", [])) or []):
                txt = self._gi(it, "text", "")
                if txt is None:
                    continue
                text_items.append({
                    "page": pnum, "text": str(txt),
                    "x": float(self._gi(it, "x", 0) or 0),
                    "y": float(self._gi(it, "y", 0) or 0),
                    "w": float(self._gi(it, "width", self._gi(it, "w", 0)) or 0),
                    "h": float(self._gi(it, "height", self._gi(it, "h", 0)) or 0),
                })
                full_text.append(str(txt))
        return {"ok": True, "engine": "ocria-nano", "markdown": markdown,
                "text": "\n".join(full_text), "text_items": text_items,
                "pages_meta": pages_meta}


OCR = OcrEngine()
VISION = verify_mod.vision
JEV = verify_mod.jev
INTEL = Intelligence(os.path.join(HOME, "index"))


# ---------------------------------------------------------------------------
# region grouping (LiteParse structure -> verify-sized line regions)
# ---------------------------------------------------------------------------
def group_regions(text_items: list, pages_meta: dict, px_w: int, px_h: int) -> list:
    """Group text items into reading-order line regions with pixel bboxes."""
    if not text_items:
        return []
    page_meta = next(iter(pages_meta.values()), None) if pages_meta else None
    if page_meta and page_meta.get("width_pt"):
        sx = px_w / page_meta["width_pt"]
        sy = px_h / page_meta["height_pt"]
    else:
        sx = sy = 1.0

    lines = []  # each: {"page", "cy", "h", "items":[...]}
    for it in sorted(text_items, key=lambda i: (i["page"], i["y"], i["x"])):
        cy = it["y"] + it["h"] / 2.0
        placed = False
        for ln in lines:
            if ln["page"] == it["page"] and abs(cy - ln["cy"]) < 0.7 * max(ln["h"], it["h"], 4):
                ln["items"].append(it)
                n = len(ln["items"])
                ln["cy"] = (ln["cy"] * (n - 1) + cy) / n
                ln["h"] = max(ln["h"], it["h"])
                placed = True
                break
        if not placed:
            lines.append({"page": it["page"], "cy": cy, "h": it["h"], "items": [it]})

    lines.sort(key=lambda l: (l["page"], l["cy"]))
    regions = []
    for ln in lines:
        xs = [i["x"] for i in ln["items"]]
        ys = [i["y"] for i in ln["items"]]
        x2 = [i["x"] + max(i["w"], 1) for i in ln["items"]]
        y2 = [i["y"] + max(i["h"], 1) for i in ln["items"]]
        text = " ".join(i["text"] for i in sorted(ln["items"], key=lambda i: i["x"])).strip()
        if not text:
            continue
        regions.append({
            "text": text,
            "page": ln["page"],
            "bbox_pt": [round(min(xs), 1), round(min(ys), 1), round(max(x2), 1), round(max(y2), 1)],
            "bbox_px": [int(min(xs) * sx), int(min(ys) * sy),
                        int(max(x2) * sx), int(max(y2) * sy)],
        })
    return regions


def crop_region(page_img, bbox_px: list, margin: int = 10, max_side: int = 1600):
    """Crop a region from the rectified colour page -> png bytes (for evidence)."""
    import cv2
    h, w = page_img.shape[:2]
    x0 = max(0, int(bbox_px[0]) - margin)
    y0 = max(0, int(bbox_px[1]) - margin)
    x1 = min(w, int(bbox_px[2]) + margin)
    y1 = min(h, int(bbox_px[3]) + margin)
    if x1 - x0 < 2 or y1 - y0 < 2:
        return None
    crop = page_img[y0:y1, x0:x1]
    ch, cw = crop.shape[:2]
    if max(ch, cw) > max_side:
        scale = max_side / float(max(ch, cw))
        crop = cv2.resize(crop, (int(cw * scale), int(ch * scale)), interpolation=cv2.INTER_AREA)
    return scanner.encode_png(crop)


# ---------------------------------------------------------------------------
# optional LEGION federation — degrade with a note, never fail a read
# ---------------------------------------------------------------------------
def legion_sync(record: dict) -> dict:
    if not LEGION_TOKEN:
        return {"status": "not-configured",
                "note": "standalone mode (LEGION_TOKEN unset) — no federation attempted"}
    body = {
        "title": f"docintel read {record['id']}",
        "content": (record.get("ocr", {}).get("markdown") or
                    record.get("ocr", {}).get("text") or "(no text extracted)")[:20000],
        "access": "collective",
        "provenance": "document-intelligence",
        "tags": ["docintel", "verified" if record.get("decision") == "verified" else "unverified"],
        "metadata": {"record_id": record["id"], "decision": record.get("decision"),
                     "source_sha256": record.get("source_sha256")},
    }
    req = urllib.request.Request(LEGION_URL + "/v1/knowledge", method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + LEGION_TOKEN)
    try:
        with urllib.request.urlopen(req, data=json.dumps(body).encode(), timeout=6) as r:
            return {"status": "posted", "legion_status": r.status,
                    "note": "completed read POSTed as a collective knowledge item"}
    except Exception as e:
        return {"status": "failed", "note": f"legion unreachable or refused: {type(e).__name__}: {e}"[:200]}


# ---------------------------------------------------------------------------
# the full read pipeline
# ---------------------------------------------------------------------------
def run_read(image_bytes: bytes = None, pdf_bytes: bytes = None, force: bool = False) -> dict:
    import numpy as np

    t_start = time.time()
    rec = {
        "id": None, "created_at": _now(), "service_version": SERVICE_VERSION,
        "decision": "unverified", "decision_reason": "",
        "source_sha256": None, "source_bytes_b64": None,
        "images": {}, "scan": None, "ocr": {}, "verifications": [],
        "model_versions": {}, "decided_at": None, "legionsync": None,
        "elapsed_s": None,
    }

    # ---- source: preserve the original, always ---------------------------
    raw = image_bytes if image_bytes is not None else pdf_bytes
    rec["source_sha256"] = hashlib.sha256(raw).hexdigest()
    rec["source_bytes_b64"] = base64.b64encode(raw).decode()
    rec["source_kind"] = "pdf" if pdf_bytes is not None else "image"
    rec["id"] = ("doc-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
                 + "-" + rec["source_sha256"][:8])

    if image_bytes is not None:
        # ---- stage 1: acquisition ----------------------------------------
        acq = scanner.acquire(image_bytes)
        if not acq.get("ok"):
            rec["decision_reason"] = "acquisition failed: " + str(acq.get("error"))
            rec["decided_at"] = _now()
            resp = _finish(rec, persist=False)
            resp.update({"ok": False, "error": "acquisition failed: " + str(acq.get("error"))})
            return resp, 400
        rec["scan"] = acq["quality"]
        rec["images"] = {k: base64.b64encode(v).decode() for k, v in acq["images"].items()}

        # ---- stage 2: quality gate ---------------------------------------
        q = acq["quality"]
        if q["verdict"] != "ok" and not force:
            rec["decision_reason"] = ("quality gate refused: " + "; ".join(q["reasons"])
                                      + " — re-shoot needed (or pass force=true to proceed anyway)")
            rec["decided_at"] = _now()
            resp = _finish(rec, persist=True)      # honest refusal, still an auditable record
            resp.update({"ok": False, "error": "re-shoot-needed",
                         "quality": rec["scan"], "record_url": "/v1/records/" + rec["id"]})
            return resp, 200

        page = scanner.decode_image(acq["images"]["colour"])   # rectified colour (A)
        enh = scanner.decode_image(acq["images"]["enhanced"])  # B (OCR input)
        px_h, px_w = page.shape[:2]
    else:
        rec["scan"] = {"verdict": "skipped",
                       "reason": "pdf input bypasses photo acquisition (no page raster available)"}
        page = enh = None
        px_w = px_h = 0

    # ---- stage 3: OCRia-nano + LiteParse ---------------------------------
    # The canon feeds the enhanced page (B) to OCR; empirically OCRia reads
    # digits/amounts better off the rectified ORIGINAL colour page (A), so
    # the engine parses BOTH and keeps the more informative result — naming
    # honestly which version fed the OCR.
    stem = os.path.join(HOME, "tmp", "read_" + rec["source_sha256"][:12])
    os.makedirs(os.path.dirname(stem), exist_ok=True)
    variants = {}
    if image_bytes is not None:
        for key, blob in (("enhanced", acq["images"]["enhanced"]),
                          ("colour", acq["images"]["colour"])):
            vp = stem + "_" + key + ".png"
            with open(vp, "wb") as f:
                f.write(blob)
            variants[key] = vp
        raw_path = None
    else:
        raw_path = stem + ".pdf"
        with open(raw_path, "wb") as f:
            f.write(raw)
        variants["pdf"] = raw_path

    parsed, used_input = None, None
    for key, vp in variants.items():
        p = OCR.parse(vp)
        try:
            os.remove(vp)
        except OSError:
            pass
        if not p.get("ok"):
            parsed = parsed or p
            continue
        score = len(p.get("markdown", "")) * 2 + len(p.get("text", "")) \
            + sum(ch.isdigit() for ch in p.get("text", "")) * 8   # digits are gold on invoices
        if parsed is None or not parsed.get("ok") \
                or score > (len(parsed.get("markdown", "")) * 2 + len(parsed.get("text", ""))
                            + sum(ch.isdigit() for ch in parsed.get("text", "")) * 8):
            parsed, used_input = p, key
    if parsed is None:
        parsed = {"ok": False, "engine": "ocria-nano", "reason": "all parse variants failed"}

    ocr_block = {
        "engine": "ocria-nano", "ok": bool(parsed.get("ok")),
        "input_used": used_input or ("pdf" if pdf_bytes is not None else None),
        "markdown": parsed.get("markdown", "") if parsed.get("ok") else "",
        "text": parsed.get("text", "") if parsed.get("ok") else "",
        "regions": [], "region_count": 0,
    }
    if not parsed.get("ok"):
        ocr_block["reason"] = parsed.get("reason", "unknown parse failure")
        rec["ocr"] = ocr_block
        rec["decision_reason"] = "ocr failed honestly: " + ocr_block["reason"]
        rec["decided_at"] = _now()
        return _finish(rec, persist=True), 200
    rec["ocr"] = ocr_block

    regions = []
    if page is not None:
        regions = group_regions(parsed.get("text_items", []), parsed.get("pages_meta", {}), px_w, px_h)
    else:
        # pdf: no raster -> line grouping on point coords only, no crops
        regions = group_regions(parsed.get("text_items", []), parsed.get("pages_meta", {}), 0, 0)
        for r in regions:
            r.pop("bbox_px", None)
    ocr_block["regions"] = [
        {"index": i, "page": r["page"], "text": r["text"],
         **({"bbox_px": r["bbox_px"]} if "bbox_px" in r else {"bbox_pt": r["bbox_pt"]})}
        for i, r in enumerate(regions)]
    ocr_block["region_count"] = len(regions)

    # ---- stage 4: verification against the ORIGINAL colour crop ----------
    probe = VISION.probe()
    vision_trace = probe.get("probed", [])
    verifications = []
    with_images = [r for r in regions if "bbox_px" in r and page is not None]
    todo = [r for r in with_images if len(r["text"]) >= 2][:MAX_VERIFY_REGIONS]
    if regions and not with_images:
        verifications.append({"region": "document", "candidate": (ocr_block["text"] or "")[:200],
                              "verifier": "vision", "model": None, "score": None,
                              "status": "unverified",
                              "reason": "no pixel bbox available for region crops (pdf path)"})
    for r in todo:
        idx = regions.index(r)
        crop = crop_region(page, r["bbox_px"])
        if crop is None:
            verifications.append({"region": idx, "candidate": r["text"],
                                  "verifier": "vision", "model": None, "score": None,
                                  "status": "unverified", "reason": "empty crop"})
            continue
        v = VISION.verify(base64.b64encode(crop).decode(), r["text"])
        entry = {"region": idx, "candidate": r["text"], "verifier": "vision",
                 "model": v.get("model"), "score": v.get("score"),
                 "status": v.get("status", "unverified")}
        if v.get("ok"):
            entry["reason"] = v.get("reason", "")
            if JEV.configured:   # on-demand second lane, only when configured
                entry["jev"] = JEV.score(base64.b64encode(crop).decode(),
                                         base64.b64encode(scanner.encode_png(enh[
                                             max(0, r["bbox_px"][1]):max(1, r["bbox_px"][3]),
                                             max(0, r["bbox_px"][0]):max(1, r["bbox_px"][2])]
                                         )).decode() if enh is not None else crop,
                                         r["text"])
        else:
            entry["reason"] = v.get("error", "verifier did not run")
        verifications.append(entry)

    rec["verifications"] = verifications
    rec["vision_probe"] = vision_trace

    good = [v for v in verifications if v.get("status") == "verified"
            and isinstance(v.get("score"), (int, float)) and v["score"] >= DECISION_THRESHOLD]
    if VISION.active_model and good:
        rec["decision"] = "verified"
        rec["decision_reason"] = (f"{len(good)} region(s) verified by {VISION.active_model} "
                                  f"with score >= {DECISION_THRESHOLD} against the rectified colour crop")
    elif VISION.active_model:
        rec["decision"] = "unverified"
        rec["decision_reason"] = "vision verifier ran but no region reached the decision threshold"
    else:
        rec["decision"] = "unverified"
        errs = "; ".join(f"{t['model']}: {(t.get('error') or '')[:110]}" for t in vision_trace) or "no candidates"
        rec["decision_reason"] = "verification degraded honestly — no vision model accepted images (" + errs + ")"

    rec["model_versions"] = {
        "ocr": "OCRia-nano-1.5 (llamaindex/OCRia-nano, via LiteParse)",
        "liteparse": _pkg_version("liteparse"),
        "opencv": _pkg_version("opencv-python-headless") or scanner.__dict__.get("cv2").__version__,
        "vision_verifier": VISION.active_model,
        "jev": "configured -> " + JEV.url if JEV.configured else "not-configured (on-demand lane)",
    }
    rec["decided_at"] = _now()
    rec["elapsed_s"] = round(time.time() - t_start, 2)

    # ---- stages 4-8: chunk -> embed -> graph -> LFM3 understand -> index --
    try:
        rec["intelligence"] = INTEL.process(rec["id"], ocr_block.get("text", ""),
                                            ocr_block.get("markdown", ""),
                                            ocr_block.get("regions", []))
        rec["model_versions"]["analyst"] = rec["intelligence"]["analyst"].get("model")
        rec["model_versions"]["embedder"] = (rec["intelligence"]["embeddings"].get("model")
                                             if rec["intelligence"]["embeddings"].get("ok") else None)
    except Exception as e:
        rec["intelligence"] = {"ok": False, "reason": f"intelligence layer failed honestly: "
                                                      f"{type(e).__name__}: {e}"[:300]}

    rec["legionsync"] = legion_sync(rec)          # optional federation, never fatal
    return _finish(rec, persist=True), 200


def _base_model_versions() -> dict:
    """Model versions for scan-level responses (read adds analyst/embedder)."""
    return {
        "ocr": "OCRia-nano-1.5 (llamaindex/OCRia-nano, via LiteParse)",
        "liteparse": _pkg_version("liteparse"),
        "opencv": _pkg_version("opencv-python-headless") or scanner.__dict__.get("cv2").__version__,
        "vision_verifier": VISION.active_model,
        "jev": "configured -> " + JEV.url if JEV.configured else "not-configured (on-demand lane)",
    }


def reverify_record(record: dict) -> dict:
    """Re-verify a stored record's regions against its rectified colour page.

    /v1/verify with {"record_id"} — the honest re-check lane. Vision lane down
    => every entry 'unverified' with the probe reason, decision follows."""
    import numpy as np

    try:
        page = scanner.decode_image((record.get("images") or {}).get("colour"))
    except Exception:
        page = None
    regions = (record.get("ocr") or {}).get("regions") or []
    verifications = []
    if not regions:
        verifications.append({"region": "document", "candidate": (record.get("ocr") or {}).get("text", "")[:200],
                              "verifier": "vision", "model": None, "score": None,
                              "status": "unverified", "reason": "record has no region bboxes"})
    for i, r in enumerate(regions[:MAX_VERIFY_REGIONS]):
        if page is None or "bbox_px" not in r:
            verifications.append({"region": i, "candidate": r.get("text", ""), "verifier": "vision",
                                  "model": None, "score": None, "status": "unverified",
                                  "reason": "no pixel crop available"})
            continue
        crop = crop_region(page, r["bbox_px"])
        if crop is None:
            verifications.append({"region": i, "candidate": r.get("text", ""), "verifier": "vision",
                                  "model": None, "score": None, "status": "unverified",
                                  "reason": "empty crop"})
            continue
        v = VISION.verify(base64.b64encode(crop).decode(), r.get("text", ""))
        verifications.append({"region": i, "candidate": r.get("text", ""), "verifier": "vision",
                              "model": v.get("model"), "score": v.get("score"),
                              "status": v.get("status", "unverified"),
                              "reason": v.get("reason") or v.get("error") or ""})
    good = [v for v in verifications if v.get("status") == "verified"
            and isinstance(v.get("score"), (int, float)) and v["score"] >= DECISION_THRESHOLD]
    decision = "verified" if (VISION.active_model and good) else "unverified"
    reason = (f"{len(good)} region(s) verified by {VISION.active_model}" if good
              else "vision lane unavailable — honest unverified (probe trace in /healthz)")
    return {"ok": True, "record_id": record.get("id"), "decision": decision,
            "decision_reason": reason, "verifications": verifications,
            "model_versions": record.get("model_versions") or _base_model_versions()}


def _finish(rec: dict, persist: bool) -> dict:
    """Assign id, persist the record, return the API summary block."""
    if rec.get("id") is None:
        rec["id"] = "doc-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + rec["source_sha256"][:8]
    if persist:
        path = os.path.join(RECORDS_DIR, rec["id"] + ".json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False)
    summary = {k: rec[k] for k in ("id", "decision", "decision_reason", "source_sha256") if k in rec}
    if rec.get("scan"):
        summary["quality"] = rec["scan"]
    summary["ocr"] = {k: rec.get("ocr", {}).get(k) for k in ("ok", "engine", "region_count", "reason", "input_used") if k in rec.get("ocr", {})}
    summary["ocr"]["markdown"] = (rec.get("ocr", {}).get("markdown") or "")[:2000]
    summary["ocr"]["markdown_head"] = (rec.get("ocr", {}).get("markdown") or "")[:600]
    summary["verifications"] = rec.get("verifications", [])
    summary["model_versions"] = rec.get("model_versions", {})
    intel = rec.get("intelligence")
    if intel:
        summary["intelligence"] = {
            "ok": intel.get("ok", False), "reason": intel.get("reason"),
            "chunk_count": intel.get("chunk_count"),
            "analyst": intel.get("analyst"),
            "embeddings": intel.get("embeddings"),
            "graph": intel.get("graph"),
            "timings": intel.get("timings"),
            "traceability_count": len(intel.get("traceability", [])),
            "traceability_head": intel.get("traceability", [])[:6],
        }
    summary["legionsync"] = rec.get("legionsync")
    summary["elapsed_s"] = rec.get("elapsed_s")
    summary["record_url"] = "/v1/records/" + rec["id"]
    return {"ok": True, **summary}


def _pkg_version(name: str) -> str:
    try:
        from importlib.metadata import version
        return version(name)
    except Exception:
        return "unknown"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ---------------------------------------------------------------------------
# HTTP layer
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "docintel/" + SERVICE_VERSION

    def log_message(self, fmt, *args):
        print("[docintel] %s" % (fmt % args), flush=True)

    # -- helpers -----------------------------------------------------------
    def _json(self, code: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve_static(self, fpath: str, ctype: str):
        if not os.path.isfile(fpath):
            return self._json(404, {"ok": False, "error": f"missing static file: {os.path.basename(fpath)}"})
        with open(fpath, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ValueError(f"body too large ({length} > {MAX_BODY})")
        return self.rfile.read(length) if length else b""

    def _decode_image_body(self, body: bytes):
        """raw image bytes | {"image_b64":...} | {"pdf_b64":...} -> (image, pdf, err)"""
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "json" in ctype or body[:1] in (b"{", b"["):
            try:
                j = json.loads(body.decode("utf-8", "replace"))
            except Exception as e:
                return None, None, f"invalid json body: {e}"
            if not isinstance(j, dict):
                return None, None, "json body must be an object"
            if j.get("pdf_b64"):
                return None, _b64decode(j["pdf_b64"]), None
            if j.get("image_b64"):
                return _b64decode(j["image_b64"]), None, None
            return None, None, "json body needs image_b64 or pdf_b64"
        if not body:
            return None, None, "empty body — send raw image bytes or {\"image_b64\"}"
        return body, None, None

    # -- routes ------------------------------------------------------------
    def do_GET(self):
        try:
            self._route_get()
        except Exception as e:
            traceback.print_exc()
            try:
                self._json(500, {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]})
            except Exception:
                pass

    def do_POST(self):
        try:
            self._route_post()
        except Exception as e:
            traceback.print_exc()
            try:
                self._json(500, {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]})
            except Exception:
                pass

    def _route_get(self):
        path = self.path.split("?")[0]
        if path == "/healthz":
            return self._healthz()
        if path == "/v1/records":
            recs = []
            for name in sorted(os.listdir(RECORDS_DIR)):
                if not name.endswith(".json"):
                    continue
                try:
                    with open(os.path.join(RECORDS_DIR, name), encoding="utf-8") as f:
                        r = json.load(f)
                    recs.append({"id": r["id"], "decision": r.get("decision"),
                                 "decided_at": r.get("decided_at"),
                                 "source_sha256": r.get("source_sha256"),
                                 "source_kind": r.get("source_kind")})
                except Exception as e:
                    recs.append({"id": name[:-5], "error": f"unreadable record: {e}"})
            return self._json(200, {"ok": True, "count": len(recs), "records": recs})
        if path.startswith("/v1/records/"):
            rid = path[len("/v1/records/"):].strip("/")
            fpath = os.path.join(RECORDS_DIR, rid + ".json")
            if not rid or not os.path.isfile(fpath):
                return self._json(404, {"ok": False, "error": f"record not found: {rid}"})
            try:
                with open(fpath, encoding="utf-8") as f:
                    return self._json(200, {"ok": True, **json.load(f)})
            except Exception as e:
                return self._json(500, {"ok": False, "error": f"record unreadable: {e}"})
        if path in ("/", "/gui", "/index.html"):
            gui = os.path.join(RESOURCE_DIR, "docintel_gui.html")
            if os.path.isfile(gui):
                with open(gui, encoding="utf-8") as f:
                    body = f.read().encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            return self._json(200, {"ok": True, "service": "LEGION Document Intelligence",
                                    "version": SERVICE_VERSION,
                                    "endpoints": ["GET /healthz", "POST /v1/scan", "POST /v1/read",
                                                  "POST /v1/verify", "GET /v1/records",
                                                  "GET /v1/records/{id}", "POST /v1/search",
                                                  "POST /v1/lookup", "GET /v1/graph",
                                                  "GET /v1/related/{id}"],
                                    "note": "docintel_gui.html not found — JSON mode"})
        if path == "/manifest.webmanifest":
            return self._serve_static(os.path.join(RESOURCE_DIR, "manifest.webmanifest"),
                                      "application/manifest+json")
        if path == "/sw.js":
            return self._serve_static(os.path.join(RESOURCE_DIR, "sw.js"), "application/javascript")
        if path == "/icon.svg":
            return self._serve_static(os.path.join(RESOURCE_DIR, "icon.svg"), "image/svg+xml")
        if path == "/v1/graph":
            return self._json(200, {"ok": True,
                                    "stats": INTEL.graph.stats(),
                                    "nodes": list(INTEL.graph.g["nodes"].values()),
                                    "edges": INTEL.graph.g["edges"][:200]})
        if path.startswith("/v1/related/"):
            rid = path[len("/v1/related/"):].strip("/")
            return self._json(200, INTEL.searcher.related(rid))
        return self._json(404, {"ok": False, "error": f"no such path: {path}"})

    def _healthz(self):
        # cached state only — probing the vision candidates can take ~90s
        # (glm-ocr's broken backend), so healthz reports the last known
        # truth and refreshes in the background at most every 60s.
        if time.time() - VISION.last_probe_time > 60:
            threading.Thread(target=VISION.probe, kwargs={"refresh": True}, daemon=True).start()
        vstat = VISION.cached_status()
        probe = VISION.last_probe or []
        health = {
            "ok": True,
            "service": "LEGION Document Intelligence",
            "version": SERVICE_VERSION,
            "verifiers": {
                "vision": vstat.get("model") or "none",
                "vision_ok": bool(vstat.get("ok")),
                "vision_probe": probe,
                "jev": "configured" if JEV.configured else "not-configured",
            },
            "ocr": {"engine": "ocria-nano",
                    "loaded": bool(OCR.loaded),
                    "error": OCR.error},
            "quality_gate": True,
            "records": len([n for n in os.listdir(RECORDS_DIR) if n.endswith(".json")]),
            "intelligence": INTEL.health(),
            "chunks_indexed": len(INTEL.searcher.load_chunks()),
            "legion": {"url": LEGION_URL,
                       "federation": "configured" if LEGION_TOKEN else "not-configured (standalone)"},
        }
        return self._json(200, health)

    def _route_post(self):
        path = self.path.split("?")[0]
        try:
            body = self._read_body()
        except Exception as e:
            return self._json(400, {"ok": False, "error": f"body read failed: {e}"})

        if path == "/v1/scan":
            image, pdf, err = self._decode_image_body(body)
            if err:
                return self._json(400, {"ok": False, "error": err})
            if pdf is not None:
                return self._json(400, {"ok": False, "error":
                    "pdf bytes are not a photo — the acquisition gate judges rasters; "
                    "use /v1/read with pdf_b64 for direct OCR (unverified by scan)"})
            acq = scanner.acquire(image)
            if not acq.get("ok"):
                return self._json(400, {"ok": False, "error": acq.get("error", "acquisition failed")})
            return self._json(200, {
                "ok": True,
                "quality": acq["quality"],
                "corners": acq["corners"],
                "deskew_angle": acq["deskew_angle"],
                "images": {k: base64.b64encode(v).decode() for k, v in acq["images"].items()},
                "source_sha256": acq["source_sha256"],
                "source_bytes_b64": base64.b64encode(image).decode(),   # preservation law: echo the original
                "original_b64": base64.b64encode(image).decode(),       # alias of source_bytes_b64
                "rectified": base64.b64encode(acq["images"]["colour"]).decode(),
                "model_versions": _base_model_versions(),
            })

        if path == "/v1/read":
            image, pdf, err = self._decode_image_body(body)
            if err:
                return self._json(400, {"ok": False, "error": err})
            if image is None and pdf is None:
                return self._json(400, {"ok": False, "error": "no image/pdf payload"})
            force = False
            try:
                force = bool(json.loads(body.decode("utf-8", "replace")).get("force", False))
            except Exception:
                pass
            resp, code = run_read(image_bytes=image, pdf_bytes=pdf, force=force)
            return self._json(code, resp)

        if path == "/v1/verify":
            try:
                j = json.loads(body.decode("utf-8", "replace"))
            except Exception as e:
                return self._json(400, {"ok": False, "error": f"invalid json: {e}"})
            if j.get("record_id"):
                rid = str(j["record_id"])
                fpath = os.path.join(RECORDS_DIR, rid + ".json")
                if not os.path.isfile(fpath):
                    return self._json(404, {"ok": False, "error": f"record {rid} not found"})
                with open(fpath, encoding="utf-8") as f:
                    rec = json.load(f)
                return self._json(200, reverify_record(rec))
            img_b64 = j.get("image_b64")
            cand = j.get("candidate_text")
            if not img_b64 or not cand:
                return self._json(400, {"ok": False,
                                        "error": "need image_b64 and candidate_text, or record_id"})
            v = VISION.verify(img_b64, cand, j.get("category"))
            out = {"ok": True, "vision": v, "jev": None}
            if v.get("ok") and JEV.configured:
                out["jev"] = JEV.score(img_b64, img_b64, cand)
            out["score"] = v.get("score")
            out["verifier"] = v.get("model") or "vision(unavailable)"
            return self._json(200, out)

        if path == "/v1/search":
            try:
                j = json.loads(body.decode("utf-8", "replace"))
            except Exception as e:
                return self._json(400, {"ok": False, "error": f"invalid json: {e}"})
            query = str(j.get("query") or "").strip()
            if not query:
                return self._json(400, {"ok": False, "error": "need query"})
            return self._json(200, INTEL.searcher.search(query, mode=j.get("mode", "hybrid"),
                                                         k=int(j.get("k", 8))))

        if path == "/v1/lookup":
            try:
                j = json.loads(body.decode("utf-8", "replace"))
            except Exception as e:
                return self._json(400, {"ok": False, "error": f"invalid json: {e}"})
            term = str(j.get("term") or j.get("query") or "").strip()
            if not term:
                return self._json(400, {"ok": False, "error": "need term"})
            return self._json(200, INTEL.searcher.lookup(term))

        if path == "/v1/analyst":
            # direct analyst pass (document understanding on arbitrary text)
            try:
                j = json.loads(body.decode("utf-8", "replace"))
            except Exception as e:
                return self._json(400, {"ok": False, "error": f"invalid json: {e}"})
            text = str(j.get("text") or "").strip()
            if not text:
                return self._json(400, {"ok": False, "error": "need text"})
            return self._json(200, INTEL.analyst.analyze(text[:16000]))

        return self._json(404, {"ok": False, "error": f"no such path: {path}"})

    def do_DELETE(self):
        return self._json(405, {"ok": False, "error": "records are append-only evidence; deletion refused"})


def _b64decode(s: str) -> bytes:
    if isinstance(s, str):
        s = s.strip()
        if s.startswith("data:"):
            s = s.split(",", 1)[-1]
        s += "=" * (-len(s) % 4)
        return base64.b64decode(s)
    raise ValueError("b64 field must be a string")


def main():
    # warm the vision probe + ocr load in the background so healthz is instant
    threading.Thread(target=VISION.probe, daemon=True).start()
    threading.Thread(target=OCR.ensure_loaded, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"[docintel] LEGION Document Intelligence {SERVICE_VERSION} on http://127.0.0.1:{PORT}"
          f"  home={HOME}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
