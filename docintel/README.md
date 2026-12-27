# LEGION Document Intelligence (docintel)

A **standalone** digital scanner / reader / verifier service — a reusable
"photocopier with a brain". Works entirely on its own; LEGION federation is
optional and its absence never breaks anything.

Location note: this build lives at `minion\docintel\` (NOT `Desktop\docintel`)
because the session sandbox only allows writes inside `minion`. Everything is
relocatable via `DOCINTEL_HOME`.

---

## Run

```
docintel\venv\Scripts\python.exe docintel\docintel_service.py
```

- Port `8620` (override `DOCINTEL_PORT`). GUI dashboard: **http://127.0.0.1:8620/**
- Health: `GET /healthz`
- Self-contained venv (never touches the house runtime python). The OCR model
  (OCRia-nano 1.5.2, ~99 MB incl. onnxruntime) lives in `docintel\models\`,
  relocated via `LITEPARSE_MODEL_DIR`.
- First `/v1/read` pulls the model once if `models\` is empty (~77 s on this
  machine), then ~1–3 s/page CPU-only.

## Pipeline (stage → stage, all timings recorded per document)

1. **Acquire (OpenCV)** — decode → find page (contours → polygon approx,
   tight-epsilon first; rotated min-area-rect fallback; flat scans detected as
   `full-page-scan` when the paper is the frame) → perspective flatten →
   Hough median-angle deskew → shadow removal via background illumination →
   CLAHE + denoise + unsharp (**B**) → adaptive threshold (**C**). Three
   versions are always kept: **A** original colour (rectified), **B**
   OCR-enhanced, **C** binary.
2. **Quality gate** — corners visible? blur (Laplacian variance)? glare
   (specular hotspots, not plain white paper)? washed-out/blank (bright AND
   inkless)? ink coverage? resolution? Verdict `ok` or honest
   `re-shoot-needed` **before** any OCR garbage is produced. `/v1/read`
   refuses with `{"ok": false, "error": "re-shoot-needed"}` unless
   `force=true`; the refusal is still persisted as an auditable record.
3. **OCR (LiteParse + OCRia-nano, 32M params, CPU)** — markdown + JSON +
   text + per-region bboxes. The engine parses **both** the enhanced (B) and
   the rectified colour (A) page and keeps the more informative result
   (digits weighted up — invoices live on numbers); the record names which
   version fed it (`ocr.input_used`).
4. **Verify (two lanes, honest about which ran)** — every text region is
   checked against the rectified **original colour** crop (never the binary):
   - **Vision lane**: qwen35-4b → glm-ocr → omni-look (order probes recorded
     in `healthz`). On this host today **no llama-swap model accepts images**
     (mmproj missing / backends down), so decisions are honestly
     `unverified` — never faked. Override with `DOCINTEL_VISION_MODELS`.
   - **Jev lane**: MiniCPM-OCR-Jev `POST /v1/score`, on-demand only when
     `DOCINTEL_JEV_URL` is set (currently not configured → named in
     `healthz`).
5. **Intelligence (Base-Model layer)** — Scan→OCR→Verify→**Chunk→Embed→
   Graph→Understand→Summarise→Index→Search**. Region-granularity chunks (each
   carries page + bbox + region text), GraphRAG-style local knowledge graph
   (co-occurrence edges + deterministic fact extraction: amounts, dates,
   invoice numbers), hybrid search = lexical + vector + graph legs fused by
   reciprocal rank, and the **LFM3** analyst (instruction model, `lfm3-omni`
   on this host): executive + detailed summary, important words, entities,
   facts, classification, suggested searches.
   - **Traceability law**: every extracted word/fact links back to
     doc → chunk → page → bbox → region text (see `intelligence.traceability`
     and `/v1/lookup` passages).
6. **Optional LEGION federation** — `POST /v1/knowledge` when
   `LEGION_URL`+`LEGION_TOKEN` are configured; absence/down = a note in the
   record, never a failure. (Never run or killed by docintel.)

## Endpoints

| Method | Path | What |
|---|---|---|
| GET  | `/` | Neon dashboard GUI (single-file HTML) |
| GET  | `/healthz` | `{ok, verifiers:{vision,jev}, ocr, quality_gate}` |
| POST | `/v1/scan` | raw bytes \| `{"image_b64"}` \| `{"pdf_b64"}` → quality report + A/B/C images + rectified page; original bytes echoed & stored |
| POST | `/v1/read` | full pipeline + verification + intelligence + record |
| POST | `/v1/verify` | re-verify an existing record's regions |
| GET  | `/v1/records` · `/v1/records/{id}` | auditable archive (append-only; DELETE → 405) |
| GET  | `/v1/graph` · `/v1/related/{id}` | knowledge graph, related documents |
| POST | `/v1/search` | `{query, mode: hybrid\|vector\|lexical\|graph}` |
| POST | `/v1/lookup` | `{term}` → passages with page/bbox provenance |
| POST | `/v1/analyst` | `{text}` → LFM3 analysis (exec/detailed summary, entities…) |

Every response is `{ok, ...}` or `{ok:false, error}` — even handler crashes
return an honest 500 envelope.

## Auditable record (never discarded)

`records\<doc-UTC-sha8>.json`: source bytes (preserved) + sha256, A/B/C
images, OCR markdown/text/regions, per-region verifications
(candidate/score/verifier/model/status), decision + reason, chunk/graph/
analysis/analyst block, `model_versions` (ocr, liteparse, opencv, vision
verifier, jev, analyst, embedder), `decided_at`.

## Test

```
python legion\tests\gate12_docintel.py     # house gate — GATE-PASS 22/22
python docintel\e2e_test.py                # full endpoint sweep
```

## Packaging

- **Windows EXE**: `docintel\build_exe.py` → PyInstaller onedir bundle with
  the GUI HTML + model dir as data. Smoke-test: run the exe, hit `/healthz`.
- **Android**: the GUI ships as an installable **PWA**
  (`manifest.webmanifest` + service worker, offline shell). A *native* APK
  would need the Android SDK (e.g. Chaquopy embedding the python service) —
  documented honestly in README; docintel does not fake one.

## Honest boundaries (this host, 2026-12-27)

**UPDATE 2026-12-28 — the vision lane is LIVE:** `qwen35-vision` carries the
mmproj on llama-swap and answers images in ~5 s; it now LEADS the canon
order (`verify.py` CANON_CANDIDATES) and reads were verified end to end
(gate15: avg score 1.0 on most hard cases). The notes below remain as the
record of what was down when.

**UPDATE 2026-12-28 — handwriting & poor-quality scans are MEASURED
(gate15, 5/5):** script-font handwriting (Segoe Script, Lucida
Handwriting) reads **3/3 with verified score 1.0** — even rotated 6°,
shadowed, blurred, JPEG'd. Low-res JPEG mush (35% quality, 45% scale),
glare + 9° skew, coffee stains, and 55% faded ink all yield their needles
(scores 0.8–1.0). The one honest miss: a physically **crumpled** sheet —
garbled extraction (#4923 vs #4821), vision score 0.3, decision honestly
`unverified`. The quality gate flags most photo-conditions `re-shoot-needed`
(advisory; `force:true` reads proceed and the record carries both the
warning and the result).

- Vision verification lane (2026-12-27 record): **was unavailable** — every
  llama-swap vision candidate rejected images (`qwen35-4b`/`qwen35-vision`/
  `minicpm5` need mmproj; `glm-ocr` backend fork/exec fails; `omni-look`
  context lacks logits; `d1-omni` is a decision model). Decisions were
  `unverified`, the probe trace named every error. Fixed by the live
  mmproj on `qwen35-vision` — zero code change, as predicted.
- `nomic-embed` (`/v1/embeddings`) backend is down → vector search degrades
  to lexical+graph hybrid (still RRF-fused, honestly labelled).
- Analyst uses `lfm3-omni` (the `lfm3` backend shares the broken fork/exec).
- Jev lane not configured (`DOCINTEL_JEV_URL` unset) — on-demand by design.
- Handwriting: tested against script fonts, not human cursive on paper —
  real-world samples remain the final word (feed the scanner real paper).
