"""Shared helpers for the RAG: paths, Arabic normalisation, Ollama embeddings."""
import os
import re
import unicodedata
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]          # project root
RAG_DIR = ROOT / "data" / "rag"
DOCS_DIR = ROOT / "data" / "docs"                   # put your own PDFs/TXT here (e.g. Nablus plan rules)
CHUNKS = RAG_DIR / "chunks.json"
VECTORS = RAG_DIR / "embeddings.npy"

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
EMBED_MODEL = os.getenv("OLLAMA_EMBED_MODEL", "bge-m3")

_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ]")   # harakat + tatweel


def clean(text: str) -> str:
    """Fix PDF presentation forms and whitespace; keep the text readable."""
    text = unicodedata.normalize("NFKC", text or "")
    text = text.replace("‏", "").replace("‎", "").replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def normalize_ar(text: str) -> str:
    """Aggressive normalisation used only for keyword matching."""
    t = clean(text).lower()
    t = _DIACRITICS.sub("", t)
    t = re.sub("[إأآٱ]", "ا", t)
    t = t.replace("ى", "ي").replace("ة", "ه").replace("ؤ", "و").replace("ئ", "ي")
    t = re.sub(r"[()\[\]{}«»\"'،؛:.,!?؟\-–/\\]", " ", t)
    return t


_STOP = set("في من على الى إلى عن ان أن او أو و ال هذا هذه التي الذي ما لا مع كل بعد قبل عند وفق حسب".split())


def tokens(text: str):
    toks = []
    for w in normalize_ar(text).split():
        if w.startswith("وال") and len(w) > 4:
            w = w[3:]
        elif w.startswith("ال") and len(w) > 3:
            w = w[2:]
        if w and w not in _STOP:
            toks.append(w)
    return toks


def embed(texts, batch=16, timeout=300):
    """Embed a list of texts with the Ollama embedding model. Returns list[list[float]]."""
    out = []
    for i in range(0, len(texts), batch):
        r = requests.post(f"{OLLAMA_URL}/api/embed",
                          json={"model": EMBED_MODEL, "input": texts[i:i + batch]}, timeout=timeout)
        r.raise_for_status()
        out += r.json()["embeddings"]
    return out
