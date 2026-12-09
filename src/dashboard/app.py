"""
Nablus Planning Assistant - dashboard backend
=============================================
FastAPI app that connects three parts:

    Browser (Arabic chat + Leaflet map)  <->  this backend  <->  Ollama LLM (local)
                                                   |
                                                   +--> MCP server (src/mcp_server/server.py)
                                                          |-> PostGIS tools (land use, distances, ...)
                                                          +-> search_regulations (RAG over planning laws)

Run:   .venv\\Scripts\\python src\\dashboard\\app.py      then open http://127.0.0.1:8000
Settings are read from the .env file in the project root.
"""
import asyncio
import json
import os
import re
import sys
import time
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import psycopg
import requests
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]
try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass

from mcp import ClientSession, StdioServerParameters  # noqa: E402
sys.path.insert(0, str(ROOT / "src"))
from pipeline import detect as detector  # noqa: E402
from pipeline.analyze import analyze_area  # noqa: E402
from pipeline.imagery import AOI_DIR, geocode  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")
NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "16384"))
MAX_STEPS = 8
TOOL_TEXT_LIMIT = 7000
SERVER = ROOT / "src" / "mcp_server" / "server.py"
STATIC = Path(__file__).parent / "static"

SYSTEM_PROMPT = """أنت "مساعد التخطيط العمراني لمدينة نابلس". تجيب باللغة العربية الفصحى المبسطة (أو بالإنجليزية إذا سأل المستخدم بالإنجليزية).

قواعد إلزامية:
1. لا تخترع أي رقم أو مسافة أو مساحة أو نص قانوني. كل معلومة يجب أن تأتي من نتائج الأدوات.
2. للأسئلة المكانية (استعمال الأرض، المسافات، المدارس، المراكز الصحية، الطرق، الحدائق، المخالفات) استخدم أدوات قاعدة البيانات.
   - إذا ذكر المستخدم اسم مكان، استخدم search_places أولاً للحصول على الإحداثيات (lon, lat).
   - مركز مدينة نابلس (دوار الشهداء) تقريباً: lon=35.2620, lat=32.2215.
3. للأسئلة القانونية (الارتدادات، نسبة البناء، عدد الطوابق، الترخيص، المخالفات، الرسوم) استخدم search_regulations واذكر اسم النظام ورقم المادة. التعديل يُقدَّم على النص الأصلي.
4. الأسئلة المركبة (مثلاً: هل يجوز البناء هنا؟) تحتاج الأداتين: land_use_at_point لمعرفة المنطقة، ثم search_regulations لأحكام تلك المنطقة.
5. اذكر الوحدات (متر، دونم = 1000 م²) والمصادر وتاريخ البيانات في نهاية الإجابة تحت عنوان "المصادر".
6. طبقة osm_buildings غير مكتملة: لا تستخدمها لعد المباني.
7. نتائج كشف المخالفات من صور الأقمار الصناعية مؤشرات أولية وتحتاج تحققاً ميدانياً.
8. إذا لم تجد الأدوات الإجابة فقل ذلك بوضوح.
9. الأماكن التي حللها المستخدم بالبحث (أي بلدة أو قرية في فلسطين) محفوظة في قاعدة البيانات: للأسئلة عن المباني الجديدة
   أو الخطرة في مكان ما، أو عن مبنى برقم (مثل #44)، أو عن كيفية الوصول للنتيجة، استخدم list_analyses و analysis_buildings
   و analysis_process، ثم search_regulations لذكر المادة القانونية المتعلقة بالسبب.
10. إذا بدأت رسالة المستخدم بـ [المنطقة المختارة: … — area_id: …] فالسؤال عن هذه المنطقة: استخدم أدوات area_* مع نفس area_id
   (area_summary للمساحات والنسب، area_landuse_at_point لاستعمال الأرض عند نقطة أو في المركز، area_landuse_zones للمناطق السكنية
   والتجارية والخضراء، area_nearby_facilities للمدارس والمرافق الصحية والحدائق، area_road_lengths للطرق،
   area_zones_far_from_facilities للمناطق البعيدة عن المدارس). لا تستخدم أدوات طبقات نابلس القديمة لهذه المنطقة.
   هذه الأدوات تعمل حتى قبل انتهاء تحليل المخالفات. إذا سُئلت عن المخالفات ولم يكتمل التحليل بعد فقل إنها ستظهر عند انتهائه.
اجعل الإجابة منظمة ومختصرة (نقاط أو جدول صغير عند الحاجة).
11. اكتب الإجابة كلها بالعربية فقط (أو بالإنجليزية إذا كان السؤال بالإنجليزية). ممنوع منعاً باتاً استخدام الصينية أو أي لغة أخرى،
   ولا تنسخ نتائج الأدوات الخام (JSON أو ResultSet) في الإجابة."""

# qwen2.5 sometimes drifts into Chinese – such an answer is rewritten in Arabic before it reaches the user
_CJK = re.compile(r"[\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uff00-\uffef]")


def _wrong_language(text: str) -> bool:
    return len(_CJK.findall(text or "")) >= 3

state = {}


# ----------------------------------------------------------------------------- MCP connection
@asynccontextmanager
async def lifespan(app: FastAPI):
    stack = AsyncExitStack()
    params = StdioServerParameters(command=sys.executable, args=[str(SERVER)], env=dict(os.environ))
    read, write = await stack.enter_async_context(stdio_client(params))
    session = await stack.enter_async_context(ClientSession(read, write))
    await session.initialize()
    tools = (await session.list_tools()).tools
    state["session"] = session
    state["tools"] = tools
    state["ollama_tools"] = [{"type": "function", "function": {
        "name": t.name, "description": (t.description or "")[:1200],
        "parameters": (getattr(t, "input_schema", None) or getattr(t, "inputSchema", None)
                       or {"type": "object", "properties": {}})}} for t in tools]
    state["lock"] = asyncio.Lock()
    print(f"MCP server connected: {len(tools)} tools -> {[t.name for t in tools]}")
    print(f"LLM: Ollama '{OLLAMA_MODEL}' at {OLLAMA_URL}")
    try:
        yield
    finally:
        await stack.aclose()


app = FastAPI(title="Nablus Planning Assistant", lifespan=lifespan)


# ----------------------------------------------------------------------------- helpers
def _db():
    return psycopg.connect(
        host=os.getenv("PGHOST", "localhost"), port=os.getenv("PGPORT", "5432"),
        dbname=os.getenv("PGDATABASE", "palestine_gis"), user=os.getenv("PGUSER", "gis_reader"),
        password=os.getenv("PGPASSWORD", ""), connect_timeout=10,
        options="-c default_transaction_read_only=on -c statement_timeout=30000")


def _ollama_chat(messages, tools=None):
    body = {"model": OLLAMA_MODEL, "messages": messages, "stream": False,
            "options": {"temperature": 0.2, "num_ctx": NUM_CTX}}
    if tools:
        body["tools"] = tools
    r = requests.post(f"{OLLAMA_URL}/api/chat", json=body, timeout=600)
    if r.status_code != 200:
        raise RuntimeError(f"Ollama error {r.status_code}: {r.text[:300]}")
    return r.json()["message"]


async def _call_tool(name, args):
    async with state["lock"]:
        res = await state["session"].call_tool(name, args)
    text = "\n".join(getattr(c, "text", "") for c in res.content if getattr(c, "text", None))
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        data = {"text": text}
    if getattr(res, "isError", False) or getattr(res, "is_error", False):
        data = {"error": text}
    return text, data


def _collect(obj, mapitems, sources, citations, tool):
    """Walk a tool result and pull out map points/geometries, data sources and legal citations."""
    if isinstance(obj, dict):
        if tool == "search_regulations" and "citation" in obj:
            citations.append({k: obj.get(k) for k in ("citation", "url", "law", "article", "page", "score")}
                             | {"snippet": (obj.get("text") or "")[:400]})
            return
        if "source" in obj and "layer" in obj and "data_date" in obj:
            sources.append({k: obj.get(k) for k in ("layer", "title", "source", "data_date", "license")})
            return
        if isinstance(obj.get("geometry"), dict) and "type" in obj["geometry"]:
            props = {k: v for k, v in obj.items() if k != "geometry" and not isinstance(v, (dict, list))}
            mapitems.append({"type": "Feature", "geometry": obj["geometry"], "properties": props})
        elif isinstance(obj.get("lon"), (int, float)) and isinstance(obj.get("lat"), (int, float)):
            label = next((obj[k] for k in ("name_ar", "name", "landuse_arabic", "risk", "building_id")
                          if obj.get(k) not in (None, "")), "")
            props = {k: v for k, v in obj.items() if not isinstance(v, (dict, list))}
            props["_label"] = str(label)
            props["_tool"] = tool
            mapitems.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [obj["lon"], obj["lat"]]},
                             "properties": props})
        for k, v in obj.items():
            if k in ("from", "point") and isinstance(v, dict) and "lon" in v:
                mapitems.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [v["lon"], v["lat"]]},
                                 "properties": {"_label": "موقع الاستعلام", "_query": True}})
            elif k != "geometry":
                _collect(v, mapitems, sources, citations, tool)
    elif isinstance(obj, list):
        for v in obj:
            _collect(v, mapitems, sources, citations, tool)


def _dedupe(items, key):
    seen, out = set(), []
    for it in items:
        k = key(it)
        if k not in seen:
            seen.add(k)
            out.append(it)
    return out


# ----------------------------------------------------------------------------- chat
class ChatIn(BaseModel):
    message: str
    history: list[dict] = []


@app.post("/api/chat")
async def chat(body: ChatIn):
    t0 = time.time()
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    for h in body.history[-6:]:
        if h.get("role") in ("user", "assistant") and h.get("content") and not _wrong_language(str(h["content"])):
            messages.append({"role": h["role"], "content": str(h["content"])[:4000]})
    english = not re.search(r"[\u0600-\u06ff]", body.message) and re.search(r"[A-Za-z]{3}", body.message)
    messages.append({"role": "user", "content": body.message + ("\n\n(Answer in English.)" if english else "\n\n(أجب بالعربية فقط.)")})

    steps, mapitems, sources, citations = [], [], [], []
    answer = None
    try:
        for _ in range(MAX_STEPS):
            msg = await asyncio.to_thread(_ollama_chat, messages, state["ollama_tools"])
            calls = msg.get("tool_calls") or []
            messages.append({"role": "assistant", "content": msg.get("content", ""), "tool_calls": calls} if calls
                            else {"role": "assistant", "content": msg.get("content", "")})
            if not calls:
                answer = msg.get("content", "")
                break
            for c in calls:
                fn = c.get("function", {})
                name, args = fn.get("name"), fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {}
                t1 = time.time()
                try:
                    text, data = await _call_tool(name, args)
                except Exception as e:
                    text, data = json.dumps({"error": f"{type(e).__name__}: {e}"}), {"error": str(e)}
                _collect(data, mapitems, sources, citations, name)
                steps.append({"tool": name, "args": args, "ms": int((time.time() - t1) * 1000),
                              "error": data.get("error") if isinstance(data, dict) else None,
                              "preview": text[:600]})
                messages.append({"role": "tool", "tool_name": name, "content": text[:TOOL_TEXT_LIMIT]})
        if answer is None:      # too many steps: ask for a final answer without tools
            messages.append({"role": "user", "content": "اكتب الإجابة النهائية الآن اعتماداً على نتائج الأدوات أعلاه."})
            answer = (await asyncio.to_thread(_ollama_chat, messages, None)).get("content", "")
        # language guard: rewrite an answer that drifted into Chinese (up to 2 tries), then drop any leftover characters
        for _ in range(2):
            if not _wrong_language(answer):
                break
            fix = messages + [{"role": "assistant", "content": answer},
                              {"role": "user", "content": ("Rewrite the whole answer in English only." if english else
                                                           "أعد كتابة الإجابة كاملة باللغة العربية فقط، بدون أي كلمة صينية، "
                                                           "واعتمد فقط على نتائج الأدوات أعلاه.")}]
            answer = (await asyncio.to_thread(_ollama_chat, fix, None)).get("content", "")
        if _wrong_language(answer):
            answer = _CJK.sub("", answer)
    except requests.ConnectionError:
        raise HTTPException(503, f"Ollama is not running at {OLLAMA_URL}. Start the Ollama app and try again.")
    except RuntimeError as e:
        raise HTTPException(502, str(e))

    return {
        "answer": answer,
        "steps": steps,
        "map": {"type": "FeatureCollection",
                "features": _dedupe(mapitems, lambda f: json.dumps(f["geometry"], sort_keys=True))[:300]},
        "sources": _dedupe(sources, lambda s: s["layer"]),
        "citations": _dedupe(citations, lambda c: c["citation"])[:8],
        "model": OLLAMA_MODEL,
        "seconds": round(time.time() - t0, 1),
    }


# ----------------------------------------------------------------------------- map layers
LAYERS = {
    "boundary": ("SELECT name_ar, {g} FROM public.nablus_boundary", 0),
    "landuse": ("SELECT landuse_arabic, ref_molg, approvalyear, round(area_dunum::numeric,2) AS area_dunum, {g} "
                "FROM public.landuse", 2),
    "roads": ("SELECT highway, name, {g} FROM public.osm_roads", 1),
    "schools": ("SELECT amenity, name, name_ar, {g} FROM public.osm_schools", 0),
    "health": ("SELECT amenity, healthcare, name, name_ar, {g} FROM public.osm_health", 0),
    "parks": ("SELECT leisure, name, round(area_m2::numeric) AS area_m2, {g} FROM public.osm_parks", 0),
    "risk": ("SELECT building_id, change_type, risk, risk_score, zone, reason_ar, reason_en, "
             "round(area_m2::numeric,1) AS area_m2, {g} FROM public.violation_risk_2022_2026 WHERE risk <> '-'", 0),
}
_layer_cache = {}


@app.get("/api/layers/{name}")
def layer(name: str):
    if name not in LAYERS:
        raise HTTPException(404, f"Unknown layer. Available: {list(LAYERS)}")
    if name not in _layer_cache:
        q, tol = LAYERS[name]
        g = (f"ST_Transform(ST_SimplifyPreserveTopology(geom,{tol}),4326) AS g" if tol
             else "ST_Transform(geom,4326) AS g")
        sql = ("SELECT json_build_object('type','FeatureCollection','features', COALESCE(json_agg(json_build_object("
               "'type','Feature','geometry',ST_AsGeoJSON(t.g,6)::json,'properties',to_jsonb(t) - 'g')),'[]'::json)) "
               f"FROM ({q.format(g=g)}) t")
        try:
            with _db() as c, c.cursor() as cur:
                cur.execute(sql)
                _layer_cache[name] = cur.fetchone()[0]
        except Exception as e:
            raise HTTPException(500, f"Database error: {e}")
    return JSONResponse(_layer_cache[name])


# ----------------------------------------------------------------------------- stats + health
@app.get("/api/stats")
def stats():
    out = {}
    try:
        with _db() as c, c.cursor() as cur:
            cur.execute("SELECT table_name, title_en, title_ar, feature_count, source, data_date FROM public.layer_catalogue ORDER BY table_name")
            out["catalogue"] = [dict(zip(["table", "title_en", "title_ar", "count", "source", "date"], r)) for r in cur.fetchall()]
            cur.execute("SELECT round((ST_Area(geom)/1e6)::numeric,2) FROM public.nablus_boundary LIMIT 1")
            out["area_km2"] = float(cur.fetchone()[0])
            cur.execute("SELECT landuse_arabic, round((sum(ST_Area(geom))/1000)::numeric) AS dunum FROM public.landuse "
                        "GROUP BY 1 ORDER BY 2 DESC LIMIT 8")
            out["landuse_top"] = [{"use": r[0], "dunum": float(r[1])} for r in cur.fetchall()]
            cur.execute("SELECT risk, count(*) FROM public.violation_risk_2022_2026 WHERE risk <> '-' GROUP BY 1")
            out["risk"] = {r[0]: r[1] for r in cur.fetchall()}
            cur.execute("SELECT count(*) FILTER (WHERE change_type='new') FROM public.violation_risk_2022_2026")
            out["new_buildings"] = cur.fetchone()[0]
            cur.execute("SELECT (SELECT count(*) FROM public.osm_schools WHERE amenity IN ('school','kindergarten')),"
                        "(SELECT count(*) FROM public.osm_health),"
                        "(SELECT round((sum(ST_Area(geom))/1000)::numeric,1) FROM public.osm_parks)")
            s, h, p = cur.fetchone()
            out.update(schools=s, health=h, parks_dunum=float(p or 0))
    except Exception as e:
        raise HTTPException(500, f"Database error: {e}")
    return out


@app.get("/api/health")
def health():
    h = {"model": OLLAMA_MODEL, "mcp_tools": [t.name for t in state.get("tools", [])]}
    try:
        tags = requests.get(f"{OLLAMA_URL}/api/tags", timeout=5).json().get("models", [])
        names = [m["name"] for m in tags]
        h["ollama"] = "ok"
        h["ollama_models"] = names
        h["model_installed"] = any(n == OLLAMA_MODEL or n.split(":")[0] == OLLAMA_MODEL for n in names)
    except Exception as e:
        h["ollama"] = f"not reachable: {type(e).__name__}"
    try:
        with _db() as c, c.cursor() as cur:
            cur.execute("SELECT count(*) FROM public.layer_catalogue")
            h["database"] = f"ok ({cur.fetchone()[0]} layers)"
    except Exception as e:
        h["database"] = f"error: {e}"
    h["detector"] = detector.status()[1]
    chunks = ROOT / "data" / "rag" / "chunks.json"
    h["rag"] = f"ok ({len(json.loads(chunks.read_text(encoding='utf-8')))} chunks)" if chunks.exists() else "not built - run src/rag/ingest.py"
    return h


# ----------------------------------------------------------------------------- search a place -> imagery via API
@app.get("/api/geocode")
def api_geocode(q: str):
    """Place name -> candidate places (OpenStreetMap Nominatim)."""
    try:
        return {"results": geocode(q)}
    except Exception as e:
        raise HTTPException(502, str(e))


@app.get("/api/imagery/stream")
def imagery_stream(q: str | None = None, lat: float | None = None, lon: float | None = None,
                   size: float = 800, years_back: int = 4, old_year: int | None = None, detect_old: bool = True,
                   quality: str = "accurate", label: str | None = None):
    """Search a place (or give lat/lon): download two dates of imagery (Esri Wayback), detect the
    buildings and find the new ones. Streams every step to the browser as Server-Sent Events,
    so the user sees the process live."""
    if not q and (lat is None or lon is None):
        raise HTTPException(400, "Give q (place name) or lat and lon")

    def events():
        try:
            for ev in analyze_area(q, lat, lon, size, years_back, old_year, detect_old, quality, label):
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except Exception as e:
            err = {"step": "error", "status": "error", "message": f"{type(e).__name__}: {e}"}
            yield f"data: {json.dumps(err, ensure_ascii=False)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _aid(aid):
    import re
    if not re.fullmatch(r"[0-9a-f]{12}", aid) or not any((AOI_DIR / aid / f).exists() for f in ("meta.json", "info.json")):
        raise HTTPException(404, "Unknown area")
    return aid


@app.get("/api/aoi/{aid}/context")
def aoi_context(aid: str):
    """Fast: area size, image dates and the master plan (GeoMOLG) clipped to the searched area."""
    from pipeline.context import get_context
    return JSONResponse(get_context(_aid(aid)))


@app.get("/api/areas")
def saved_areas():
    """Every analysed area (newest first), so the user can go back to it with one click."""
    import re
    out = []
    for f in AOI_DIR.glob("*/meta.json"):
        try:
            m = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            continue
        a = m.get("analysis")
        if not a:
            continue
        r = re.search(r"(\d+) Red, (\d+) Yellow", a.get("risk") or "")
        name = (m.get("name") or "").replace("\u2068", "").replace("\u2069", "")
        out.append({"id": m["id"], "name": "، ".join(name.split(",")[:2]).strip(), "lat": m["lat"], "lon": m["lon"],
                    "size_m": m.get("size_m"), "quality": a.get("quality") or "accurate", "created": m.get("created"),
                    "new": a.get("new"), "red": int(r.group(1)) if r else None, "yellow": int(r.group(2)) if r else None,
                    "new_date": m["new"]["date"]})
    out.sort(key=lambda x: x.get("created") or "", reverse=True)
    return {"areas": out}


@app.get("/api/aoi/{aid}/report")
def aoi_report(aid: str):
    """Arabic report of an analysed area (process + results) as a web page."""
    from fastapi.responses import HTMLResponse
    from pipeline.report import build_report
    if not (AOI_DIR / _aid(aid) / "meta.json").exists():
        raise HTTPException(404, "The analysis of this area is not finished yet")
    return HTMLResponse(build_report(aid))


@app.get("/api/aoi/{aid}/report.pdf")
def aoi_report_pdf(aid: str):
    """The same report as a PDF file (real Arabic text, A4) – downloaded by the browser."""
    from urllib.parse import quote
    from fastapi.responses import Response
    if not (AOI_DIR / _aid(aid) / "meta.json").exists():
        raise HTTPException(404, "The analysis of this area is not finished yet")
    try:
        from pipeline.report import build_pdf
        pdf = build_pdf(aid)
    except ImportError as e:
        raise HTTPException(500, f"PDF libraries missing ({e.name}). Run: .venv\\Scripts\\pip install reportlab arabic-reshaper python-bidi")
    meta = json.loads((AOI_DIR / aid / "meta.json").read_text(encoding="utf-8"))
    place = "_".join((meta.get("name") or "").replace("\u2068", "").replace("\u2069", "").replace(",", " ").split()[:3])
    fname = f"تقرير_{place}_{aid}.pdf"
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f"attachment; filename=report_{aid}.pdf; filename*=UTF-8''{quote(fname)}"})


@app.get("/api/aoi/{aid}/osm")
def aoi_osm(aid: str):
    """Slower: OpenStreetMap roads, schools, health facilities and parks of the searched area."""
    from pipeline.context import get_osm
    return JSONResponse(get_osm(_aid(aid)))


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
AOI_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/aoi", StaticFiles(directory=AOI_DIR), name="aoi")   # downloaded images of searched places


if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("DASHBOARD_PORT", "8000"))
    print(f"Open http://127.0.0.1:{port}")
    uvicorn.run(app, host="127.0.0.1", port=port)
