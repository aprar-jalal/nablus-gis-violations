"""Hybrid search (meaning + keywords) over the planning-law chunks built by ingest.py."""
import json
import math
import sys
from collections import Counter
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import CHUNKS, VECTORS, embed, tokens  # noqa: E402

_INDEX = None


class _Index:
    def __init__(self):
        if not CHUNKS.exists():
            raise FileNotFoundError("RAG index not built yet - run: python src/rag/ingest.py")
        self.chunks = json.loads(CHUNKS.read_text(encoding="utf-8"))
        self.vecs = np.load(VECTORS) if VECTORS.exists() else None
        # BM25 statistics
        self.docs = [Counter(tokens(f"{c['title_ar']} {c['label']} {c['text']}")) for c in self.chunks]
        self.lens = np.array([sum(d.values()) for d in self.docs], dtype=float)
        self.avg = self.lens.mean() if len(self.lens) else 1
        df = Counter(t for d in self.docs for t in d)
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def bm25(self, query, k1=1.4, b=0.75):
        q = tokens(query)
        s = np.zeros(len(self.docs))
        for i, d in enumerate(self.docs):
            for t in q:
                f = d.get(t)
                if f:
                    s[i] += self.idf[t] * f * (k1 + 1) / (f + k1 * (1 - b + b * self.lens[i] / self.avg))
        return s


def _index():
    global _INDEX
    if _INDEX is None:
        _INDEX = _Index()
    return _INDEX


def _norm(x):
    rng = x.max() - x.min()
    return (x - x.min()) / rng if rng > 0 else np.zeros_like(x)


def search(query: str, k: int = 5, source: str | None = None):
    idx = _index()
    kw = _norm(idx.bm25(query))
    mode = "keyword only"
    score = kw
    if idx.vecs is not None:
        try:
            q = np.array(embed([query])[0], dtype="float32")
            q /= np.linalg.norm(q) + 1e-9
            sem = _norm(idx.vecs @ q)
            score = 0.65 * sem + 0.35 * kw
            mode = "hybrid (bge-m3 + BM25)"
        except Exception as e:          # Ollama down -> keywords still work
            mode = f"keyword only (embedding failed: {type(e).__name__})"
    if source:
        mask = np.array([c["source_id"] == source for c in idx.chunks])
        score = np.where(mask, score, -1)
    order = np.argsort(-score)[:max(1, min(k, 15))]
    hits = []
    for i in order:
        c = idx.chunks[i]
        hits.append({
            "score": round(float(score[i]), 3),
            "law": c["title_ar"], "law_en": c["title_en"], "status": c["status"],
            "article": c["label"], "page": c["page"], "part": c["part"],
            "citation": "، ".join(x for x in (c["title_ar"], c["label"], f"صفحة {c['page']}" if c["page"] else "") if x),
            "url": c["url"], "text": c["text"],
        })
    return {"query": query, "mode": mode, "results": hits}


def sources():
    idx = _index()
    out = {}
    for c in idx.chunks:
        s = out.setdefault(c["source_id"], {"title_ar": c["title_ar"], "title_en": c["title_en"], "chunks": 0})
        s["chunks"] += 1
    return out


if __name__ == "__main__":
    q = " ".join(sys.argv[1:]) or "ما هي الارتدادات المسموحة في منطقة سكن ب"
    for h in search(q, 5)["results"]:
        print(f"\n[{h['score']}] {h['citation']}\n  {h['text'][:300]}")
