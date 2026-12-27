#!/usr/bin/env python3
"""LEGION Document Intelligence — Base Model Intelligence Layer.

Stages 4-8 of the pipeline, built to degrade honestly:

    4. Chunker      — region-granularity chunks (never splits a line), so
                      every chunk keeps {doc, page, bbox, region} links
    5. Embedder     — llama-swap /v1/embeddings (nomic-embed). Unavailable
                      backends are named, vector search then just says so.
    6. Graph        — a local GraphRAG-PATTERN graph: analyst entities +
                      regex facts become nodes; co-occurrence in a chunk
                      becomes edges; every node carries provenance links.
    7. Analyst      — LFM3 (instruction) via llama-swap chat: executive
                      summary, detailed summary, important words, entities,
                      facts, classification, suggested searches. Candidate
                      order: lfm3 -> lfm3-omni; whichever answered becomes
                      the analyst and is NAMED. Never silently faked.
    8. Search       — hybrid: vector (if embedder up) + lexical + graph,
                      fused with reciprocal-rank fusion. Plus term lookup
                      with exact source passages, and related documents.

TRACEABILITY LAW (owner canon): every extracted word or fact links back
to the exact document, page and text location.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

LLAMA_URL = os.environ.get("DOCINTEL_LLAMA_URL", "http://192.168.0.33:8180").rstrip("/")
ANALYST_CANDIDATES = [m.strip() for m in os.environ.get(
    "DOCINTEL_ANALYST_MODELS", "lfm3,lfm3-omni").split(",") if m.strip()]
EMBED_MODEL = os.environ.get("DOCINTEL_EMBED_MODEL", "nomic-embed")

CHUNK_TARGET = 500          # chars per chunk (region-granularity)
FACT_PATTERNS = [
    ("amount", re.compile(r"(?:AU\$|\$|€|£)\s?[\d,]+(?:\.\d{2})?")),
    ("date", re.compile(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b")),
    ("invoice_no", re.compile(r"#\s?[A-Z]{0,4}-?\d{3,}")),
]


def _http_json(method: str, url: str, payload=None, timeout=90):
    req = urllib.request.Request(url, method=method)
    req.add_header("Content-Type", "application/json")
    data = json.dumps(payload).encode() if payload is not None else None
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return 0, json.dumps({"error": f"{type(e).__name__}: {e}"})


# ---------------------------------------------------------------------------
# 4. chunker — region granularity keeps traceability intact
# ---------------------------------------------------------------------------
def chunk_regions(regions: list, doc_id: str) -> list:
    """Group reading-order regions into ~CHUNK_TARGET-char chunks.

    A region (a line with bbox) is never split; chunk text = ' '.join(lines).
    Each chunk keeps its regions (page + bbox + text) so anything later can
    point at exact pixels."""
    chunks, cur, size = [], [], 0
    for r in regions:
        t = r.get("text", "")
        if cur and size + len(t) > CHUNK_TARGET:
            chunks.append(cur)
            cur, size = [], 0
        cur.append(r)
        size += len(t) + 1
    if cur:
        chunks.append(cur)
    out = []
    for i, group in enumerate(chunks):
        out.append({
            "chunk_id": f"{doc_id}:c{i}",
            "doc_id": doc_id,
            "index": i,
            "text": " ".join(r["text"] for r in group),
            "regions": [{"region": regions.index(r), "page": r.get("page", 1),
                         "bbox_px": r.get("bbox_px"), "text": r["text"]} for r in group],
            "pages": sorted({r.get("page", 1) for r in group}),
        })
    return out


# ---------------------------------------------------------------------------
# 5. embedder — llama-swap /v1/embeddings, honest availability
# ---------------------------------------------------------------------------
class Embedder:
    def __init__(self):
        self.model = EMBED_MODEL
        self.available = None       # None = not probed yet
        self.last_error = None

    def probe(self, refresh=False) -> bool:
        if self.available and not refresh:
            return True
        st, body = _http_json("POST", LLAMA_URL + "/v1/embeddings",
                              {"model": self.model, "input": ["search_document: probe"]},
                              timeout=30)
        ok = False
        if st == 200:
            try:
                data = json.loads(body).get("data", [])
                ok = bool(data) and bool(data[0].get("embedding"))
            except Exception:
                ok = False
        self.available = ok
        self.last_error = None if ok else body[:200]
        return ok

    def embed(self, texts: list):
        """Return [[float]] or None (honestly unavailable)."""
        if not texts:
            return []
        if not self.probe():
            return None
        prefixed = ["search_document: " + t[:4000] for t in texts]
        st, body = _http_json("POST", LLAMA_URL + "/v1/embeddings",
                              {"model": self.model, "input": prefixed})
        if st != 200:
            self.available = False
            self.last_error = body[:200]
            return None
        try:
            data = sorted(json.loads(body).get("data", []), key=lambda d: d.get("index", 0))
            return [d["embedding"] for d in data]
        except Exception as e:
            self.last_error = f"embed parse: {e}"
            return None

    def query_vector(self, query: str):
        if not self.probe():
            return None
        st, body = _http_json("POST", LLAMA_URL + "/v1/embeddings",
                              {"model": self.model, "input": ["search_query: " + query[:4000]]})
        if st != 200:
            return None
        try:
            return json.loads(body)["data"][0]["embedding"]
        except Exception:
            return None

    def status(self):
        return {"model": self.model, "available": bool(self.available),
                "error": self.last_error}


# ---------------------------------------------------------------------------
# 7. analyst — LFM3 instruction model via llama-swap chat
# ---------------------------------------------------------------------------
ANALYST_PROMPT = """You are a document analyst. Below is text extracted from one document.
Produce ONLY a JSON object (no prose, no code fence) with exactly these keys:
{{"classification": "invoice|receipt|contract|manual|report|letter|other",
 "executive_summary": "2-3 sentence explanation of the document",
 "detailed_summary": "full breakdown: parties, items, amounts, dates, purpose",
 "important_words": ["technical terms and keywords present in the text"],
 "entities": [{{"name": "...", "type": "company|person|product|place|date|amount"}}],
 "facts": [{{"value": "...", "type": "date|amount|measurement|identifier"}}],
 "suggested_searches": ["search terms or questions a user might ask"]}}
Only use information present in the text.

DOCUMENT TEXT:
{text}"""


class Analyst:
    def __init__(self):
        self.candidates = ANALYST_CANDIDATES
        self.active = None
        self.last_probe = []

    def probe(self, refresh=False) -> dict:
        if self.active and not refresh:
            return {"ok": True, "model": self.active}
        trace = []
        for model in self.candidates:
            st, body = _http_json("POST", LLAMA_URL + "/v1/chat/completions",
                                  {"model": model, "max_tokens": 8,
                                   "messages": [{"role": "user", "content": "Reply with one word: ready"}]},
                                  timeout=45)
            ok = False
            try:
                ok = st == 200 and bool((json.loads(body).get("choices") or [{}])[0]
                                        .get("message", {}).get("content", "").strip())
            except Exception:
                ok = False
            trace.append({"model": model, "status": st, "accepted": ok,
                          "error": None if ok else body[:160]})
            if ok:
                self.active = model
                self.last_probe = trace
                return {"ok": True, "model": model, "probed": trace}
        self.active = None
        self.last_probe = trace
        return {"ok": False, "model": None, "probed": trace,
                "error": "no analyst model answered (see probe trace)"}

    def status(self):
        return {"model": self.active, "candidates": self.candidates,
                "probe": self.last_probe}

    def analyze(self, text: str) -> dict:
        """One analyst pass -> {ok, model, analysis} honest."""
        p = self.probe()
        if not p.get("ok"):
            return {"ok": False, "model": None, "reason": p.get("error"), "probe": p.get("probed")}
        st, body = _http_json("POST", LLAMA_URL + "/v1/chat/completions", {
            "model": self.active,
            "messages": [{"role": "user", "content": ANALYST_PROMPT.format(text=text[:16000])}],
            "max_tokens": 1400,
            "temperature": 0.1,
        })
        if st != 200:
            return {"ok": False, "model": self.active, "reason": f"HTTP {st}: {body[:180]}"}
        try:
            content = (json.loads(body).get("choices") or [{}])[0].get("message", {}).get("content", "")
        except Exception:
            content = ""
        m = re.search(r"\{.*\}", content or "", re.S)
        if not m:
            return {"ok": False, "model": self.active,
                    "reason": "analyst returned no JSON object", "raw": content[:300]}
        try:
            analysis = json.loads(m.group(0))
        except Exception as e:
            return {"ok": False, "model": self.active, "reason": f"analyst JSON parse: {e}",
                    "raw": content[:300]}
        if not isinstance(analysis, dict):
            analysis = {"summary": str(analysis)[:400]}
        return {"ok": True, "model": self.active, "analysis": analysis}


# ---------------------------------------------------------------------------
# 6. knowledge graph — GraphRAG pattern, local store, provenance on nodes
# ---------------------------------------------------------------------------
def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")[:60] or "x"


class KnowledgeGraph:
    def __init__(self, index_dir: str):
        self.path = os.path.join(index_dir, "graph.json")
        self.lock = threading.Lock()
        self.g = {"nodes": {}, "edges": [], "updated": None}
        self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                self.g = json.load(f)
            self.g.setdefault("nodes", {})
            self.g.setdefault("edges", [])
        except Exception:
            self.g = {"nodes": {}, "edges": [], "updated": None}

    def save(self):
        self.g["updated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.g, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def add_document(self, doc_id: str, analysis: dict, chunks: list):
        """Entities + facts become nodes; same-chunk co-occurrence becomes edges."""
        with self.lock:
            added = 0
            mentions = []  # (node_id, chunk)
            for ent in (analysis or {}).get("entities", []):
                name, etype = str(ent.get("name", "")).strip(), str(ent.get("type", "entity"))
                if not name or len(name) < 2:
                    continue
                nid = f"{etype}:{_slug(name)}"
                node = self.g["nodes"].setdefault(nid, {
                    "id": nid, "label": name, "type": etype, "docs": {}, "source": "lfm3"})
                node["docs"][doc_id] = node["docs"].get(doc_id) or self._first_mention(name, chunks)
                added += 1
                mentions.append((nid, name))
            for f in (analysis or {}).get("facts", []):
                val, ftype = str(f.get("value", "")).strip(), str(f.get("type", "fact"))
                if not val:
                    continue
                nid = f"fact:{_slug(val)}"
                node = self.g["nodes"].setdefault(nid, {
                    "id": nid, "label": val, "type": ftype, "docs": {}, "source": "lfm3"})
                node["docs"][doc_id] = node["docs"].get(doc_id) or self._first_mention(val, chunks)
                added += 1
                mentions.append((nid, val))
            # deterministic regex facts — work even with the analyst down
            all_text = " ".join(c["text"] for c in chunks)
            for ftype, pat in FACT_PATTERNS:
                for m in sorted(set(pat.findall(all_text)))[:8]:
                    val = m if isinstance(m, str) else m[0]
                    nid = f"fact:{_slug(val)}"
                    node = self.g["nodes"].setdefault(nid, {
                        "id": nid, "label": val, "type": ftype, "docs": {}, "source": "regex"})
                    node["docs"][doc_id] = node["docs"].get(doc_id) or self._first_mention(val, chunks)
                    added += 1
                    mentions.append((nid, val))
            # same-chunk co-occurrence edges
            existing = {(e["from"], e["to"]) for e in self.g["edges"]}
            for c in chunks:
                ids = [nid for nid, name in mentions
                       if name.lower() in c["text"].lower()]
                for i in range(len(ids)):
                    for j in range(i + 1, len(ids)):
                        a, b = sorted((ids[i], ids[j]))
                        if (a, b) not in existing:
                            self.g["edges"].append({"from": a, "to": b, "kind": "co-occurs",
                                                    "chunk": c["chunk_id"]})
                            existing.add((a, b))
            self.save()
            return {"nodes_added": added, "nodes_total": len(self.g["nodes"]),
                    "edges_total": len(self.g["edges"])}

    @staticmethod
    def _first_mention(name: str, chunks: list):
        low = name.lower()
        for c in chunks:
            pos = c["text"].lower().find(low)
            if pos >= 0:
                best = None
                for r in c["regions"]:
                    if r["text"].lower() and name.lower() in r["text"].lower():
                        best = r
                        break
                r = best or (c["regions"][0] if c["regions"] else {})
                return {"chunk_id": c["chunk_id"], "page": r.get("page", 1),
                        "bbox_px": r.get("bbox_px"), "region_text": (r.get("text") or "")[:200]}
        return {"chunk_id": chunks[0]["chunk_id"] if chunks else None, "page": 1,
                "bbox_px": None, "region_text": ""}

    def match(self, query: str) -> list:
        q = query.lower()
        hits = []
        for nid, node in self.g["nodes"].items():
            if q in node["label"].lower():
                hits.append(node)
        return hits

    def stats(self):
        types = {}
        for n in self.g["nodes"].values():
            types[n["type"]] = types.get(n["type"], 0) + 1
        return {"nodes": len(self.g["nodes"]), "edges": len(self.g["edges"]),
                "entity_types": types, "updated": self.g.get("updated")}


# ---------------------------------------------------------------------------
# 8. hybrid search — vector + lexical + graph fused by RRF
# ---------------------------------------------------------------------------
class Searcher:
    def __init__(self, index_dir: str, embedder: Embedder, graph: KnowledgeGraph):
        self.chunks_path = os.path.join(index_dir, "chunks.jsonl")
        self.embedder = embedder
        self.graph = graph
        self.lock = threading.Lock()

    def append_chunks(self, chunks: list, vectors=None):
        with self.lock:
            with open(self.chunks_path, "a", encoding="utf-8") as f:
                for i, c in enumerate(chunks):
                    row = dict(c)
                    row["vector"] = vectors[i] if vectors else None
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def load_chunks(self) -> list:
        try:
            with open(self.chunks_path, encoding="utf-8") as f:
                return [json.loads(line) for line in f if line.strip()]
        except FileNotFoundError:
            return []

    @staticmethod
    def _cosine(a, b):
        try:
            num = sum(x * y for x, y in zip(a, b))
            da = (sum(x * x for x in a)) ** 0.5
            db = (sum(y * y for y in b)) ** 0.5
            return num / (da * db) if da and db else 0.0
        except Exception:
            return 0.0

    def search(self, query: str, mode: str = "hybrid", k: int = 8) -> dict:
        chunks = self.load_chunks()
        if not chunks:
            return {"ok": True, "mode": mode, "hits": [],
                    "note": "knowledge base empty — run a /v1/read first"}
        legs = {}
        # lexical leg
        terms = [t for t in re.split(r"\W+", query.lower()) if len(t) > 2]
        lex = []
        for c in chunks:
            low = c["text"].lower()
            score = sum(low.count(t) for t in terms)
            if score:
                lex.append((score, c))
        lex.sort(key=lambda x: -x[0])
        legs["lexical"] = [c for _, c in lex[:k]]
        # vector leg (only when the embedder answers)
        if mode in ("hybrid", "vector"):
            qv = self.embedder.query_vector(query)
            if qv:
                scored = sorted(((self._cosine(qv, c.get("vector") or []), c) for c in chunks
                                 if c.get("vector")), key=lambda x: -x[0])[:k]
                legs["vector"] = [c for s, c in scored if s > 0.05]
        # graph leg
        if mode in ("hybrid", "graph"):
            gdoc_ids = []
            for node in self.graph.match(query):
                gdoc_ids.extend(node["docs"].keys())
            if gdoc_ids:
                seen = set()
                gchunks = []
                for c in chunks:
                    if c["doc_id"] in gdoc_ids and c["chunk_id"] not in seen:
                        seen.add(c["chunk_id"])
                        gchunks.append(c)
                legs["graph"] = gchunks[:k]

        # reciprocal-rank fusion
        rrf = {}
        contrib = {}
        for leg, cs in legs.items():
            for rank, c in enumerate(cs):
                s = 1.0 / (12 + rank)
                rrf[c["chunk_id"]] = rrf.get(c["chunk_id"], 0) + s
                contrib.setdefault(c["chunk_id"], []).append(leg)
        order = sorted(rrf.items(), key=lambda x: -x[1])[:k]
        by_id = {c["chunk_id"]: c for c in chunks}
        hits = []
        for cid, score in order:
            c = by_id.get(cid)
            if not c:
                continue
            r0 = (c.get("regions") or [{}])[0]
            hits.append({"doc_id": c["doc_id"], "chunk_id": cid, "score": round(score, 4),
                         "text": c["text"][:400], "pages": c.get("pages", []),
                         "page": r0.get("page"), "bbox_px": r0.get("bbox_px"),
                         "matched_by": contrib.get(cid, []),
                         "vector_rank": "vector" in contrib.get(cid, [])})
        used = [leg for leg, cs in legs.items() if cs]
        return {"ok": True, "mode": mode, "hits": hits,
                "legs_used": used,
                "note": None if "vector" in used else
                "vector leg unavailable (embedder down or no vectors stored) — fused without it"}

    def lookup(self, term: str, k: int = 8) -> dict:
        """Term lookup: exact source passages + graph nodes, traceable."""
        low = term.lower()
        passages = []
        for c in self.load_chunks():
            if low in c["text"].lower():
                for r in c.get("regions", []):
                    if low in (r.get("text") or "").lower():
                        passages.append({"doc_id": c["doc_id"], "chunk_id": c["chunk_id"],
                                         "page": r.get("page"), "bbox_px": r.get("bbox_px"),
                                         "region_text": r.get("text", "")[:250],
                                         "chunk_text": c["text"][:300]})
                        break
            if len(passages) >= k:
                break
        graph_hits = [{"id": n["id"], "label": n["label"], "type": n["type"],
                       "docs": list(n["docs"].values())[:2]}
                      for n in self.graph.match(term)][:5]
        return {"ok": True, "term": term, "passages": passages, "graph_nodes": graph_hits,
                "note": None if passages or graph_hits else "term not found in the knowledge base"}

    def related(self, doc_id: str, k: int = 5) -> dict:
        chunks = self.load_chunks()
        mine = [c for c in chunks if c["doc_id"] == doc_id and c.get("vector")]
        if mine:
            qv = [sum(vals) / len(vals) for vals in zip(*(c["vector"] for c in mine))]
            others = [c for c in chunks if c["doc_id"] != doc_id and c.get("vector")]
            best = {}
            for c in others:
                s = self._cosine(qv, c["vector"])
                best[c["doc_id"]] = max(best.get(c["doc_id"], 0.0), s)
            ranked = sorted(best.items(), key=lambda x: -x[1])[:k]
            return {"ok": True, "doc_id": doc_id, "method": "vector-centroid-cosine",
                    "related": [{"doc_id": d, "score": round(s, 4)} for d, s in ranked]}
        # entity-overlap fallback — honest about the method
        counts = {}
        for nid, node in self.graph.g["nodes"].items():
            if doc_id in node["docs"]:
                for other in node["docs"]:
                    if other != doc_id:
                        counts[other] = counts.get(other, 0) + 1
        ranked = sorted(counts.items(), key=lambda x: -x[1])[:k]
        return {"ok": True, "doc_id": doc_id, "method": "entity-overlap",
                "related": [{"doc_id": d, "score": s} for d, s in ranked],
                "note": None if ranked else "no other documents indexed yet"}


# ---------------------------------------------------------------------------
# orchestrator — stages 4..8 for one completed read, with honest timings
# ---------------------------------------------------------------------------
class Intelligence:
    def __init__(self, index_dir: str):
        os.makedirs(index_dir, exist_ok=True)
        os.makedirs(os.path.join(index_dir, "analyses"), exist_ok=True)
        self.index_dir = index_dir
        self.embedder = Embedder()
        self.analyst = Analyst()
        self.graph = KnowledgeGraph(index_dir)
        self.searcher = Searcher(index_dir, self.embedder, self.graph)

    def process(self, doc_id: str, ocr_text: str, markdown: str, regions: list) -> dict:
        t = {}
        t0 = time.time()
        chunks = chunk_regions(regions, doc_id)
        t["chunking"] = round(time.time() - t0, 2)

        t0 = time.time()
        vectors = None
        embed_ok = False
        if chunks:
            vectors = self.embedder.embed([c["text"] for c in chunks])
            embed_ok = vectors is not None
        t["embedding"] = round(time.time() - t0, 2)

        t0 = time.time()
        analysis, a_model = None, None
        a = self.analyst.analyze((markdown or ocr_text or "")[:16000])
        if a.get("ok"):
            analysis = a["analysis"]
            a_model = a["model"]
        t["understanding"] = round(time.time() - t0, 2)

        t0 = time.time()
        gstats = self.graph.add_document(doc_id, analysis or {}, chunks)
        t["graph"] = round(time.time() - t0, 2)

        self.searcher.append_chunks(chunks, vectors)
        with open(os.path.join(self.index_dir, "analyses", doc_id + ".json"), "w",
                  encoding="utf-8") as f:
            json.dump({"doc_id": doc_id, "analysis": analysis, "analyst": a_model,
                       "analyst_ok": bool(analysis), "reason": a.get("reason"),
                       "traceability": self._trace(analysis, chunks)}, f, ensure_ascii=False)

        return {
            "ok": True,
            "chunks": [{"chunk_id": c["chunk_id"], "pages": c["pages"], "text": c["text"][:200]}
                       for c in chunks],
            "chunk_count": len(chunks),
            "embeddings": {"ok": embed_ok, "model": self.embedder.model,
                           "vectors": len(vectors) if vectors else 0,
                           "error": None if embed_ok else self.embedder.last_error},
            "analysis": analysis,
            "analyst": {"ok": bool(analysis), "model": a_model, "reason": a.get("reason")},
            "graph": gstats,
            "timings": t,
            "traceability": self._trace(analysis, chunks),
        }

    @staticmethod
    def _trace(analysis: dict, chunks: list) -> list:
        """TRACEABILITY LAW: map important words/facts to exact locations."""
        links = []
        items = []
        for w in (analysis or {}).get("important_words", [])[:20]:
            items.append(("important_word", str(w)))
        for fact in (analysis or {}).get("facts", [])[:20]:
            items.append(("fact", str(fact.get("value", ""))))
        for kind, term in items:
            term_low = term.lower().strip()
            if len(term_low) < 2:
                continue
            for c in chunks:
                pos = c["text"].lower().find(term_low)
                if pos >= 0:
                    r = next((r for r in c["regions"]
                              if term_low in (r.get("text") or "").lower()),
                             c["regions"][0] if c["regions"] else {})
                    links.append({"kind": kind, "term": term,
                                  "doc_id": c["doc_id"], "chunk_id": c["chunk_id"],
                                  "page": r.get("page"), "bbox_px": r.get("bbox_px"),
                                  "region_text": (r.get("text") or "")[:200]})
                    break
        return links

    def health(self) -> dict:
        return {"analyst": self.analyst.status(),
                "embedder": self.embedder.status(),
                "graph": self.graph.stats()}
