"""
Build the RAG index of Palestinian planning laws.

  1. Downloads each source in sources.json (cached in data/rag/raw/)
  2. Splits it into articles (المادة / مادة) - or into pages for annex tables
  3. Adds any PDF / TXT / MD you put in data/docs/ (e.g. Nablus master-plan rules)
  4. Embeds every chunk with Ollama (bge-m3) and saves data/rag/chunks.json + embeddings.npy

Run:  .venv\\Scripts\\python src\\rag\\ingest.py
"""
import hashlib
import json
import re
import sys
from pathlib import Path

import numpy as np
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import CHUNKS, DOCS_DIR, EMBED_MODEL, RAG_DIR, VECTORS, clean, embed, normalize_ar  # noqa: E402

RAW = RAG_DIR / "raw"
MAX_CHARS = 1400
OVERLAP = 150
HEADERS = {"User-Agent": "Mozilla/5.0 (graduation project - Nablus planning RAG)"}


# --------------------------------------------------------------------------- download
def fetch(src):
    ext = ".html" if src["type"] == "maqam_html" else ".pdf"
    path = RAW / (src["id"] + ext)
    if path.exists() and path.stat().st_size > 1000:
        return path
    print(f"  downloading {src['url']}")
    r = requests.get(src["url"], headers=HEADERS, timeout=120)
    r.raise_for_status()
    path.write_bytes(r.content)
    return path


# --------------------------------------------------------------------------- splitting
def split_long(text):
    """Split a long article into overlapping pieces on line / clause boundaries."""
    if len(text) <= MAX_CHARS:
        return [text]
    parts, cur = [], ""
    for seg in re.split(r"(?<=[\n.؛])\s+|(?=\s\d{1,2}\s?[-.)]\s)|(?=\s[أ-ي]\s?\.\s)", text):
        if len(cur) + len(seg) > MAX_CHARS and cur:
            parts.append(cur.strip())
            cur = cur[-OVERLAP:] + " "
        cur += seg + " "
    if cur.strip():
        parts.append(cur.strip())
    return parts


def parse_maqam(path, src):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(path.read_text(encoding="utf-8", errors="replace"), "html.parser")
    out = []
    for dt in soup.select("dl.row > dt"):
        a = dt.find("a", href=re.compile(r"/item/\d+"))
        if not a:
            continue
        m = re.search(r"\((\d+)\)", a.get_text())
        art = m.group(1) if m else a.get_text(strip=True)
        dd = dt.find_next_sibling("dd")
        if dd is None:
            continue
        for junk in dd.select("script, style, button, .modal"):
            junk.decompose()
        text = clean(dd.get_text("\n", strip=True))
        if not text:
            continue
        url = requests.compat.urljoin(src["url"], a["href"])
        for i, piece in enumerate(split_long(text)):
            out.append({"article": art, "part": i + 1, "page": None, "url": url, "text": piece})
    return out


ALEFS = set("اأإآ")


def _fix_lam_alef(chars):
    """Arabic PDFs store the lam-alef ligature (لا/لأ/لإ/لآ) as a zero-width alef followed by lam.
    Swap them back to logical order: 'ال' -> 'لا'."""
    out, i = [], 0
    while i < len(chars):
        c = chars[i]
        nxt = chars[i + 1] if i + 1 < len(chars) else None
        if (c["c"] in ALEFS and nxt is not None and nxt["c"] == "ل"
                and abs(c["bbox"][2] - c["bbox"][0]) < 0.05):
            out += ["ل", c["c"]]
            i += 2
            continue
        out.append(c["c"])
        i += 1
    return "".join(out)


def pdf_pages(path):
    import fitz  # PyMuPDF
    pages = []
    for page in fitz.open(path):
        lines = []
        for block in page.get_text("rawdict")["blocks"]:
            for line in block.get("lines", []):
                chars = [ch for span in line["spans"] for ch in span["chars"]]
                lines.append(_fix_lam_alef(chars))
            lines.append("")
        pages.append(clean("\n".join(lines)))
    return pages


ART_RE = re.compile(r"(?:^|\n)[ \t]*(?:[\(\)][ \t]*(\d+)[ \t]*[\(\)][ \t]*(?:ال)?مـ?ادة|(?:ال)?مـ?ادة[ \t]*[\(\)][ \t]*(\d+)[ \t]*[\(\)])[ \t]*(?=\n|$)")


def parse_gazette(path, src):
    """Gazette PDFs: split by 'مادة (N)' headings, remember the page each article starts on."""
    pages = pdf_pages(path)
    full, starts = "", []
    for no, txt in enumerate(pages, 1):
        starts.append((len(full), no))
        full += txt + "\n"

    def page_of(pos):
        return max(p for s, p in starts if s <= pos)

    heads = list(ART_RE.finditer(full))
    out = []
    if not heads:                      # no articles -> one chunk per page
        for no, txt in enumerate(pages, 1):
            for i, piece in enumerate(split_long(txt)):
                if len(piece) > 40:
                    out.append({"article": None, "part": i + 1, "page": no, "url": src["url"], "text": piece})
        return out
    preamble = full[:heads[0].start()].strip()
    if len(preamble) > 80:
        out.append({"article": "ديباجة", "part": 1, "page": 1, "url": src["url"], "text": split_long(preamble)[0]})
    for k, h in enumerate(heads):
        end = heads[k + 1].start() if k + 1 < len(heads) else len(full)
        body = full[h.start():end].strip()
        for i, piece in enumerate(split_long(body)):
            out.append({"article": h.group(1) or h.group(2), "part": i + 1, "page": page_of(h.start()),
                        "url": src["url"], "text": piece})
    return out


def _page_chars(page):
    """All characters of a page in logical (reading) order with their boxes, lam-alef fixed."""
    out = []
    for b in page.get_text("rawdict")["blocks"]:
        for li, line in enumerate(b.get("lines", [])):
            chars = [ch for span in line["spans"] for ch in span["chars"]]
            i = 0
            while i < len(chars):
                c, nxt = chars[i], chars[i + 1] if i + 1 < len(chars) else None
                if (c["c"] in ALEFS and nxt is not None and nxt["c"] == "ل"
                        and abs(c["bbox"][2] - c["bbox"][0]) < 0.05):
                    out += [("ل", nxt["bbox"], id(line)), (c["c"], nxt["bbox"], id(line))]
                    i += 2
                    continue
                out.append((c["c"], c["bbox"], id(line)))
                i += 1
    return out


def _cell_text(chars, box):
    x0, y0, x1, y1 = box
    txt, last = [], None
    for c, bb, line in chars:
        cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
        if x0 <= cx <= x1 and y0 <= cy <= y1:
            if last is not None and line != last:
                txt.append(" ")
            txt.append(c)
            last = line
    return re.sub(r"\s+", " ", "".join(txt).replace("\u0640", "")).strip()


def _table_markdown(table, chars):
    rows = []
    for r in table.rows:
        rows.append([_cell_text(chars, c) if c else "" for c in reversed(r.cells)])   # first column = rightmost
    rows = [r for r in rows if any(r)]
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    lines = []
    for k, r in enumerate(rows):
        r = r + [""] * (width - len(r))
        lines.append("| " + " | ".join(c or " " for c in r) + " |")
        if k == 0:
            lines.append("|" + "---|" * width)
    return "\n".join(lines)


def parse_tables(path, src):
    """Annex tables of Regulation 6 (zones: building ratio, floors, height, setbacks; plot sizes; fees).
    Each page that holds a real table becomes one chunk: the page's heading text + the table(s) as markdown."""
    import fitz
    doc = fitz.open(path)
    texts = pdf_pages(path)
    out = []
    for no, page in enumerate(doc, 1):
        tables = [t for t in page.find_tables().tables if t.row_count >= 3 and t.col_count >= 3]
        if not tables:
            continue
        chars = _page_chars(page)
        md = "\n\n".join(_table_markdown(t, chars) for t in tables)
        head = " ".join(l for l in texts[no - 1].splitlines()
                        if ("جدول" in l or "مـادة" in l or "مادة" in l) and len(l) < 120)[:300]
        body = f"الجدول الملحق بنظام الأبنية والتنظيم رقم (6) لسنة 2011 - صفحة {no}\n{head}\n\n{md}"
        for i, piece in enumerate(split_long(body) if len(body) > 4000 else [body]):
            out.append({"article": "الجداول الملحقة", "part": i + 1, "page": no, "url": src["url"], "text": piece})
    return out


def local_docs():
    """Your own documents in data/docs/ (PDF, TXT, MD)."""
    out = []
    for f in sorted(DOCS_DIR.glob("*")):
        src = {"id": "local_" + re.sub(r"\W+", "_", f.stem)[:40], "title_ar": f.stem, "title_en": f.stem,
               "url": f"file:///{f.as_posix()}", "status": "وثيقة محلية أضافها المستخدم"}
        if f.suffix.lower() == ".pdf":
            chunks = parse_gazette(f, src)
        elif f.suffix.lower() in (".txt", ".md"):
            chunks = [{"article": None, "part": i + 1, "page": None, "url": src["url"], "text": p}
                      for i, p in enumerate(split_long(clean(f.read_text(encoding="utf-8", errors="replace"))))]
        else:
            continue
        print(f"  {f.name}: {len(chunks)} chunks")
        out.append((src, chunks))
    return out


PARSERS = {"maqam_html": parse_maqam, "pdf_gazette": parse_gazette, "pdf_tables": parse_tables}


# --------------------------------------------------------------------------- main
def main():
    RAW.mkdir(parents=True, exist_ok=True)
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    sources = json.loads((Path(__file__).parent / "sources.json").read_text(encoding="utf-8"))
    collected = []
    for src in sources:
        print(f"[{src['id']}] {src['title_en']}")
        try:
            chunks = PARSERS[src["type"]](fetch(src), src)
        except Exception as e:
            print(f"  !! skipped: {type(e).__name__}: {e}")
            continue
        arts = len({c['article'] for c in chunks})
        print(f"  {len(chunks)} chunks ({arts} articles/sections)")
        if chunks:
            print("  sample:", chunks[min(1, len(chunks) - 1)]["text"][:160].replace("\n", " "))
        collected.append((src, chunks))
    print("[data/docs] your own documents")
    collected += local_docs()

    records = []
    for src, chunks in collected:
        for c in chunks:
            label = f"المادة ({c['article']})" if c["article"] and str(c["article"]).isdigit() else (c["article"] or "")
            rec = {**{k: src.get(k) for k in ("title_ar", "title_en", "status")}, "source_id": src["id"], **c,
                   "label": label}
            rec["id"] = hashlib.md5((src["id"] + str(c["article"]) + str(c["part"]) + str(c["page"])).encode()).hexdigest()[:12]
            records.append(rec)
    if not records:
        sys.exit("No chunks - check your internet connection.")

    print(f"\nEmbedding {len(records)} chunks with Ollama model '{EMBED_MODEL}' ...")
    texts = [f"{r['title_ar']} - {r['label']}\n{r['text']}" for r in records]
    vecs = np.array(embed(texts), dtype="float32")
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-9
    np.save(VECTORS, vecs)
    CHUNKS.write_text(json.dumps(records, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Saved {len(records)} chunks -> {CHUNKS}")
    print(f"Saved vectors {vecs.shape} -> {VECTORS}")


if __name__ == "__main__":
    main()
