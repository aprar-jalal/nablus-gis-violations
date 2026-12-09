"""Report of one analysed area (Arabic) – web page and PDF with the same content.

    GET /api/aoi/<id>/report       -> HTML page
    GET /api/aoi/<id>/report.pdf   -> PDF (ReportLab, real Arabic text)

The report follows the project requirements (Palestine GIS + MCP + RAG + PCBS): it answers the 26 questions
for the selected area where the data exist and says clearly which data are missing, then gives the violation
analysis, the layer catalogue, the data checks of the area and the method. The two map pictures are drawn
with Pillow and saved beside the images (report_new.jpg, report_old.jpg).
"""
import html
import json
import math
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from pipeline.imagery import AOI_DIR, lonlat_to_merc

RISK_RGB = {"Red": (192, 57, 43), "Yellow": (224, 165, 38), "Green": (46, 139, 87)}
RISK_AR = {"Red": "خطورة عالية", "Yellow": "تحتاج مراجعة", "Green": "خطورة منخفضة", "no plan": "لا يوجد مخطط", "-": "-"}
CHANGE_AR = {"new": "جديد", "uncertain": "غير مؤكد", "unchanged": "قائم سابقاً"}
STEP_AR = {"geocode": "البحث عن المكان", "dates": "اختيار تاريخي الصور", "download_old": "تحميل الصورة القديمة",
           "download_new": "تحميل الصورة الحديثة", "detect_new": "كشف المباني في الصورة الحديثة (geoai)",
           "detect_old": "كشف المباني في الصورة القديمة (geoai)", "change": "تحديد المباني الجديدة",
           "risk": "فحص المخطط الهيكلي وحساب الخطورة", "save": "الحفظ في قاعدة البيانات"}
E = lambda x: html.escape("" if x is None else str(x))


def _font(size):
    for f in ("C:/Windows/Fonts/arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            pass
    return ImageFont.load_default()


MIN_SHOW = 20   # map labels only above this % (same as the dashboard); the tables list every building


def _maps(folder: Path, meta, b):
    """report_old.jpg (old image) and report_new.jpg (new image + buildings coloured by risk, with #id)."""
    out = {}
    for label in ("old", "new"):
        src = folder / f"{label}.jpg"
        if not src.exists():
            continue
        img = Image.open(src).convert("RGB")
        if label == "new" and b is not None and len(b):
            (s, w), (n, e) = meta["new"]["bounds"]
            (x0, y0), (x1, y1) = lonlat_to_merc(w, s), lonlat_to_merc(e, n)
            W, H = img.size
            px = lambda x, y: ((x - x0) / (x1 - x0) * W, (y1 - y) / (y1 - y0) * H)
            over = Image.new("RGBA", img.size, (0, 0, 0, 0))
            d = ImageDraw.Draw(over)
            font = _font(max(12, W // 70))
            g = b.to_crs(3857)
            order = {"unchanged": 0, "Green": 1, "no plan": 1, "Yellow": 2, "Red": 3}
            g = g.assign(_o=[order.get(r.risk if r.change_type != "unchanged" else "unchanged", 1)
                             for r in g.itertuples()]).sort_values("_o")
            labels = []
            for r in g.itertuples():
                for poly in getattr(r.geometry, "geoms", [r.geometry]):
                    pts = [px(x, y) for x, y in poly.exterior.coords]
                    if r.change_type == "unchanged":
                        d.line(pts, fill=(255, 255, 255, 150), width=1)
                        continue
                    c = RISK_RGB.get(r.risk, (230, 126, 34))
                    fill = c + ((215,) if r.risk == "Red" else (90,))
                    d.polygon(pts, fill=fill, outline=c + (255,))
                    d.line(pts, fill=c + (255,), width=3)
                score = getattr(r, "risk_score", None)
                if r.change_type != "unchanged" and score is not None and score == score and score > MIN_SHOW:
                    labels.append((px(*r.geometry.representative_point().coords[0]), f"#{r.building_id} {int(score)}%",
                                   RISK_RGB.get(r.risk, (80, 80, 80))))
            for (x, y), t, c in labels:
                bb = d.textbbox((x + 8, y - 8), t, font=font)
                d.rectangle((bb[0] - 3, bb[1] - 2, bb[2] + 3, bb[3] + 2), fill=(255, 255, 255, 235))
                d.text((x + 8, y - 8), t, fill=c + (255,), font=font)
            img = Image.alpha_composite(img.convert("RGBA"), over).convert("RGB")
        img.thumbnail((1100, 1100))
        dst = folder / f"report_{label}.jpg"
        img.save(dst, quality=86)
        out[label] = f"/aoi/{folder.name}/{dst.name}"
    return out



# ============================================================================= the report content (one model, two outputs)
# The report answers the questions of the project requirements (Palestine GIS + MCP + RAG + PCBS) for the
# selected area, then gives the violation analysis, the layer catalogue, the data checks and the method.
# report_model() builds a list of blocks; build_report() draws them as HTML and build_pdf() as a PDF,
# so the web page and the PDF always contain exactly the same thing.
#   ("h", text)                      section title
#   ("q", number, question)          one question of the requirements
#   ("p", text) / ("note", text) / ("warn", text) / ("small", text)
#   ("kpis", [(label, value), ...])
#   ("maps", [(file, caption), ...])
#   ("table", header, rows, widths_mm, row_risks or None)
CRS_TXT = "EPSG:28191 (Palestine Grid، بالمتر)"
NO_DATA = "غير متوفر"


def _num(x, nd=1):
    try:
        return f"{float(x):,.{nd}f}"
    except (TypeError, ValueError):
        return "-"


def _rag_chunks():
    """The planning documents indexed for the RAG (data/rag/chunks.json) + the search function."""
    import sys
    rag = Path(__file__).resolve().parents[1] / "rag"
    if str(rag) not in sys.path:
        sys.path.insert(0, str(rag))
    from search import _index, search      # noqa: E402
    return _index().chunks, search


def _norm_use(t):
    t = str(t or "")
    for a, b in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ة", "ه"), ("ى", "ي"), ("(", " "), (")", " "), ("-", " ")):
        t = t.replace(a, b)
    return " ".join(t.split())


# land-use names of the GeoMOLG plan -> row of the tables annexed to Regulation No. 6 of 2011
_TABLE_KEYS = [("سكن ا مرتفع", "سكن ا مرتفع"), ("سكن ا", "سكن ا"), ("سكن ب", "سكن ب"), ("سكن ج", "سكن ج"), ("سكن د", "سكن د"),
               ("فلل", "فلل"), ("سكنيه عاليه", "السكنيه العاليه"), ("بلده القديمه", "البلده القديمه"), ("بلده قديمه", "البلده القديمه"), ("مباني عامه", "العامه"),
               ("سياحي", "السياحيه"), ("تجاري طولي", "التجاري الطولي"), ("معارض", "المعارض التجاريه"),
               ("مركز تجاري رئيسي", "المركز التجاري الرئيسي"), ("مركز تجاري فرعي", "المركز التجاري الفرعي"),
               ("تجاري محلي", "التجاري المحلي"), ("حرفي", "الصناعات الخفيفه والحرفيه"), ("صناعات خفيفه", "الصناعات الخفيفه والحرفيه"),
               ("صناع", "الصناعات"), ("سكن ريفي", "السكن الريفي"), ("ريفي", "السكن الريفي")]


def _regulation_rows(chunks):
    """Rows of tables 2 and 3 annexed to Regulation No. 6 of 2011: building %, floor %, floors, height, setbacks."""
    rows = {}
    for c in chunks:
        if c.get("source_id") != "reg6_2011_tables" or c.get("page") not in (31, 32, 33):
            continue
        for line in c["text"].splitlines():
            cells = [x.strip() for x in line.strip().strip("|").split("|")]
            if (len(cells) == 8 and cells[0] and not cells[0].startswith("فئة")
                    and (any(ch.isdigit() for ch in "".join(cells[1:])) or "حسب" in "".join(cells[1:]))):
                key = _norm_use(cells[0])
                rows.setdefault(key, {"name": cells[0], "cells": cells[1:], "page": c["page"], "url": c.get("url"),
                                      "law": c.get("title_ar")})
    return rows


def _regulation_for(use, rows):
    u = _norm_use(use)
    for word, row_key in _TABLE_KEYS:
        if word in u:
            for k, r in rows.items():
                if row_key in k:
                    return r
    return None


def report_model(aid: str):
    import geopandas as gpd
    import pandas as pd
    from pipeline import area_tools as T

    folder = AOI_DIR / aid
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    a = meta.get("analysis") or {}
    b = gpd.read_file(folder / "buildings.gpkg") if (folder / "buildings.gpkg").exists() else None
    if b is not None and b.crs is not None:
        b = b.to_crs(T.CRS)
    maps = _maps(folder, meta, b)
    name = (meta.get("name") or "").replace("⁨", "").replace("⁩", "")
    short = "، ".join(x.strip() for x in name.split(",")[:2])
    rc = b["risk"].value_counts().to_dict() if b is not None and "risk" in b else {}
    quality = {"accurate": "دقيق (4 تمريرات)", "fast": "سريع (تمريرة واحدة)"}.get(a.get("quality"), a.get("quality") or "-")
    B, checks = [], []          # blocks, data checks (acceptance tests of this area)

    def safe(label, fn):
        try:
            return fn()
        except Exception as ex:                       # one missing source must not stop the report
            B.append(("warn", f"تعذر حساب {label}: {type(ex).__name__}: {ex}"))
            checks.append((label, "خدمة البيانات غير متاحة", f"{type(ex).__name__}"))
            return None

    summ = safe("ملخص المنطقة", lambda: T.area_summary(aid)) or {}
    study_m2 = (summ.get("study_area_dunum") or 0) * 1000
    m, study, (clon, clat) = T._study(aid)
    study_m2 = study_m2 or study.area
    plan, ctx = T._plan(aid)
    has_plan = len(plan) > 0
    osm = {}
    try:
        osm = T.get_osm(aid)
    except Exception:
        pass
    osm_date = datetime.fromtimestamp((folder / "osm.json").stat().st_mtime).strftime("%Y-%m-%d") if (folder / "osm.json").exists() else None
    osm_src = (osm.get("source") or "OpenStreetMap") + (f" – تاريخ الاستخراج {osm_date}" if osm_date else "")
    comm = "، ".join(f"{c['name']} ({c.get('year') or '؟'})" for c in (ctx.get("communities") or [])[:4]) or "لا يوجد مخطط هيكلي مصادق"

    # ------------------------------------------------------------------ 0. study area
    B.append(("h", "1. منطقة الدراسة والبيانات"))
    B.append(("table", ["البند", "القيمة"], [
        ["المكان", name],
        ["طريقة تحديد المنطقة", "اسم مكان أو نقطة على الخريطة ← مربع حول المركز"],
        ["المركز (خط العرض، خط الطول)", f"{meta['lat']:.5f}, {meta['lon']:.5f}"],
        ["حجم المنطقة", f"{_num(meta.get('size_m'), 0)} م × {_num(meta.get('size_m'), 0)} م = {_num(study_m2 / 1000)} دونم ({_num(study_m2 / 1e6, 3)} كم²)"],
        ["المخطط الهيكلي المصادق (GeoMOLG)", comm],
        ["الصور الجوية", f"{meta['old']['date']} و {meta['new']['date']} (Esri World Imagery Wayback)"],
        ["بيانات الخدمات والطرق", osm_src],
        ["نظام الإحداثيات للمسافات والمساحات", CRS_TXT],
        ["الوحدات", "المساحة بالدونم (1 دونم = 1000 م²) أو م²، الأطوال بالكيلومتر، المسافات بالمتر (خط مستقيم)"]],
        [55, 125], None))

    # ------------------------------------------------------------------ summary
    B.append(("h", "2. ملخص النتائج"))
    kp = [("مساحة المنطقة", f"{_num(study_m2 / 1000)} دونم"), ("مبانٍ في الصورة الحديثة", len(b) if b is not None else 0),
          ("مبانٍ جديدة", f"{a.get('new', 0)} ({a.get('new_area_m2', 0)} م²)"), ("تغير غير مؤكد", a.get("uncertain", 0)),
          ("خطورة عالية (أحمر)", rc.get("Red", 0)), ("تحتاج مراجعة (أصفر)", rc.get("Yellow", 0)),
          ("خطورة منخفضة (أخضر)", rc.get("Green", 0))]
    if osm.get("counts"):
        kp += [("مدارس (OSM)", osm["counts"].get("schools", 0)), ("مرافق صحية (OSM)", osm["counts"].get("health", 0)),
               ("حدائق وملاعب (OSM)", osm["counts"].get("parks", 0))]
    B.append(("kpis", kp))
    B.append(("note", f"تم كشف {a.get('new', 0)} مبنى جديد بين صورتي {meta['old']['date']} و {meta['new']['date']}، منها "
                      f"{rc.get('Red', 0)} بخطورة عالية و {rc.get('Yellow', 0)} تحتاج مراجعة مقارنة بالمخطط الهيكلي المصادق. "
                      "هذه مخالفات محتملة تحتاج إلى تحقق ميداني ومقارنة برخص البناء من الجهة المختصة، وليست مخالفات مؤكدة."))
    if maps:
        B.append(("maps", [(folder / "report_old.jpg", f"الصورة القديمة – {meta['old']['date']}"),
                           (folder / "report_new.jpg", f"الصورة الحديثة – {meta['new']['date']} (المباني الجديدة ملونة حسب الخطورة)")]))
        B.append(("small", f"الألوان: أحمر = خطورة عالية · برتقالي = تحتاج مراجعة · أخضر = خطورة منخفضة · أبيض = مبنى قائم سابقاً. "
                           f"الرقم بجانب المبنى: رقمه · نسبة الخطورة (تظهر فقط فوق {MIN_SHOW}%)."))

    # ------------------------------------------------------------------ A. master plan (questions 1-7)
    B.append(("h", "3. المخطط الهيكلي واستعمالات الأرض (GeoMOLG) – الأسئلة 1–7"))
    if not has_plan:
        B.append(("warn", "لا يغطي أي مخطط هيكلي مصادق هذه المنطقة، لذلك لا يمكن الإجابة على أسئلة استعمال الأرض. "
                          "البناء هنا يخضع لنظام الأبنية والتنظيم للأراضي خارج حدود المخططات الهيكلية رقم (1) لسنة 2016."))
        checks.append(("موقع خارج تغطية المخطط", "المنطقة كلها خارج المخططات المصادقة", "تم الإبلاغ"))

    B.append(("q", 1, "ما استعمال الأرض المخطط عند النقطة المختارة (مركز المنطقة)؟"))
    r1 = safe("استعمال الأرض عند المركز", lambda: T.landuse_at_point(aid))
    if r1:
        res = r1.get("result")
        if isinstance(res, dict):
            B.append(("table", ["النقطة", "استعمال الأرض", "التجمع", "سنة المصادقة", "الحالة", "مرجع المخطط", "مساحة المنطقة (دونم)"],
                      [[f"{r1['point']['lat']}, {r1['point']['lon']}", res.get("land_use"), res.get("community"),
                        res.get("approval_year"), res.get("status"), res.get("plan_reference"), res.get("zone_area_dunum")]],
                      [30, 28, 24, 18, 30, 22, 28], None))
            B.append(("small", "المصدر: GeoMOLG – المخططات الهيكلية المصادقة. يمكن السؤال عن أي نقطة أخرى من تبويب الأسئلة في لوحة التحكم."))
        else:
            B.append(("p", "النقطة خارج المخططات الهيكلية المصادقة (لا يوجد تصنيف لاستعمال الأرض)."))

    B.append(("q", 2, "ما المناطق السكنية والتجارية داخل حدود المنطقة؟"))
    rows2 = []
    for kind, ar in (("residential", "سكني"), ("commercial", "تجاري")):
        z = safe(f"المناطق ال{ar}ة", lambda kind=kind: T.landuse_zones(aid, kind=kind, top_n=50)) or {}
        if z.get("count"):
            g = pd.DataFrame(z["results"]).groupby("land_use").area_dunum.agg(["count", "sum"]).sort_values("sum", ascending=False)
            for use, r in g.iterrows():
                rows2.append([ar, use, int(r["count"]), _num(r["sum"], 2), f"{100 * r['sum'] * 1000 / study_m2:.1f}%"])
        else:
            rows2.append([ar, "لا توجد مناطق من هذا النوع", "0", "0", "0%"])
    B.append(("table", ["النوع", "التصنيف", "عدد المضلعات", "المساحة (دونم)", "النسبة من المنطقة"], rows2, [22, 58, 30, 35, 35], None))

    B.append(("q", 3, "ما مساحة ونسبة كل استعمال أرض من كامل منطقة الدراسة؟"))
    if summ.get("land_use"):
        rows3 = [[u["land_use"], _num(u["area_dunum"], 2), f"{u['percent_of_study_area']}%"] for u in summ["land_use"]]
        out = summ.get("outside_master_plan") or {}
        rows3.append(["خارج تغطية المخطط الهيكلي", _num(out.get("area_dunum"), 1), f"{out.get('percent', 0)}%"])
        B.append(("table", ["استعمال الأرض", "المساحة (دونم)", "النسبة من المنطقة"], rows3, [90, 45, 45], None))
        tot = sum(u["percent_of_study_area"] for u in summ["land_use"])
        if tot > 101:
            B.append(("small", f"مجموع النسب {tot:.0f}% لأن مخططات لأكثر من تجمع تتداخل في جزء من المنطقة؛ مساحة \"خارج التغطية\" محسوبة من اتحاد المضلعات."))
        if (out.get("percent") or 0) > 2:
            checks.append(("جزء خارج تغطية المخطط", f"{out.get('percent')}% من المنطقة خارج المخطط", "تم الإبلاغ في السؤال 3"))
    else:
        B.append(("p", "لا توجد مضلعات مخطط هيكلي داخل المنطقة."))

    B.append(("q", 4, "هل تمتد المنطقة (أو المباني الجديدة) على أكثر من تصنيف لاستعمال الأرض؟"))
    if has_plan:
        n_uses = plan.LandUse_Arabic.nunique()
        B.append(("p", f"نعم، تمتد منطقة الدراسة على {n_uses} تصنيفاً مختلفاً (التفاصيل في جدول السؤال 3)."))
        if b is not None and len(b):
            nb = b[b.change_type != "unchanged"]
            multi = []
            for _, r in nb.iterrows():
                parts = plan[plan.intersects(r.geometry)]
                if parts.LandUse_Arabic.nunique() > 1:
                    pieces = []
                    for use, g in parts.groupby("LandUse_Arabic"):
                        ar = g.geometry.union_all().intersection(r.geometry).area
                        if ar > 0.5 and 100 * ar / r.geometry.area >= 1:      # ignore slivers along shared edges
                            pieces.append(f"{use} {100 * ar / r.geometry.area:.0f}%")
                    if len(pieces) > 1:
                        multi.append([f"#{r.building_id}", _num(r.geometry.area, 0), " · ".join(pieces)])
            if multi:
                B.append(("table", ["المبنى (جديد / غير مؤكد)", "المساحة م²", "أجزاؤه حسب التصنيف (النسبة من المبنى)"], multi, [30, 25, 125], None))
            else:
                B.append(("p", "كل مبنى جديد يقع بالكامل داخل تصنيف واحد."))

    B.append(("q", 5, "أين أكبر ثلاث مناطق خضراء في منطقة الدراسة؟"))
    z5 = safe("المناطق الخضراء", lambda: T.landuse_zones(aid, kind="green", top_n=3)) or {}
    if z5.get("count"):
        B.append(("table", ["الترتيب", "التصنيف", "التجمع", "المساحة (دونم)", "الموقع"],
                  [[r["rank"], r["land_use"], r.get("community"), _num(r["area_dunum"], 2), f"{r['lat']}, {r['lon']}"] for r in z5["results"]],
                  [18, 50, 35, 32, 45], None))
    else:
        B.append(("p", "لا يوجد تصنيف منطقة خضراء أو حديقة عامة في المخطط داخل هذه المنطقة."))
        checks.append(("بحث بلا نتائج", "لا توجد مناطق خضراء في المخطط", "تم الإبلاغ في السؤال 5"))

    B.append(("q", 6, "ما تصنيف قطعة أرض معينة (رقم القطعة والحوض)؟"))
    B.append(("p", "طبقة القطع والأحواض غير متوفرة للمشروع (لا تُنشر للعامة على GeoMOLG لهذه المنطقة)، لذلك لا يمكن البحث برقم القطعة. "
                   "عند توفرها تُقاطع القطعة مع المخطط وتُحسب نسب التصنيفات بنفس طريقة السؤال 4."))
    checks.append(("طبقة القطع", "غير متوفرة", "الإجابة توضح البيانات المطلوبة"))

    B.append(("q", 7, "ما مساحة تداخل المنطقة مع الشوارع المخططة؟"))
    if has_plan:
        roads_p = plan[plan.LandUse_Arabic.apply(lambda u: T._match(u, "roads"))]
        if len(roads_p):
            ra = roads_p.geometry.union_all().intersection(study).area
            rows7 = [[u, _num(g.geometry.union_all().intersection(study).area / 1000, 2)] for u, g in roads_p.groupby("LandUse_Arabic")]
            B.append(("table", ["تصنيف الطريق في المخطط", "المساحة (دونم)"], rows7, [100, 80], None))
            B.append(("p", f"مجموع الشوارع المخططة: {_num(ra / 1000, 2)} دونم = {100 * ra / study_m2:.1f}% من منطقة الدراسة."))
            if b is not None and len(b):
                nb = b[b.change_type != "unchanged"]
                hit = nb[nb.intersects(roads_p.geometry.union_all())]
                B.append(("p", f"عدد المباني الجديدة التي تتداخل مع شارع مخطط: {len(hit)}"
                               + (f" ({'، '.join('#' + str(x) for x in hit.building_id.head(15))})" if len(hit) else "") + "."))
        else:
            B.append(("p", "لا توجد شوارع مخططة في المخطط داخل هذه المنطقة."))
        B.append(("small", "الشوارع المخططة مأخوذة من تصنيفات الشوارع في المخطط الهيكلي (مضلعات وليست خطوط محور)."))

    # ------------------------------------------------------------------ B. OSM (questions 8-14)
    B.append(("h", "4. الخدمات والطرق والمباني (OpenStreetMap) – الأسئلة 8–14"))
    B.append(("small", f"المصدر: {osm_src}. النتائج تعتمد على ما هو مرسوم في OpenStreetMap داخل المنطقة فقط؛ "
                       "المرفق الذي يقع خارج حدود المنطقة غير مشمول، والمدرسة المرسومة كنقطة وكمضلع تُحسب مرة واحدة. © OpenStreetMap contributors."))
    if osm.get("error") and not osm.get("counts"):
        checks.append(("خدمة OpenStreetMap", "تعذر التحميل", osm.get("error")))

    B.append(("q", 8, "ما المدارس المرسومة ضمن 500 م من مركز المنطقة؟"))
    r8 = safe("المدارس", lambda: T.nearby_facilities(aid, "schools", radius_m=500, limit=20)) or {}
    if r8.get("results"):
        B.append(("table", ["المدرسة", "النوع", "المسافة (م)", "الموقع"],
                  [[r["name"], r.get("type"), r["distance_m"], f"{r['lat']}, {r['lon']}"] for r in r8["results"]], [70, 35, 30, 45], None))
    else:
        B.append(("p", "لا توجد مدارس مرسومة في OpenStreetMap ضمن 500 م من المركز داخل المنطقة."))
        checks.append(("بحث بلا نتائج", "لا مدارس ضمن 500 م", "تم الإبلاغ في السؤال 8"))

    B.append(("q", 9, "ما أقرب مركز صحي أو مستشفى (خط مستقيم)؟"))
    r9 = safe("المرافق الصحية", lambda: T.nearby_facilities(aid, "health", limit=5)) or {}
    if r9.get("results"):
        B.append(("table", ["الترتيب", "المرفق", "النوع", "المسافة (م)", "الموقع"],
                  [[i, r["name"], r.get("type"), r["distance_m"], f"{r['lat']}, {r['lon']}"] for i, r in enumerate(r9["results"], 1)],
                  [18, 62, 30, 25, 45], None))
    else:
        B.append(("p", "لا يوجد مرفق صحي مرسوم في OpenStreetMap داخل المنطقة. قد يوجد مرفق قريب خارج حدودها."))
        checks.append(("بحث بلا نتائج", "لا مرافق صحية مرسومة", "تم الإبلاغ في السؤال 9"))

    B.append(("q", 10, "كم عدد الحدائق والملاعب المرسومة داخل المنطقة؟"))
    r10 = safe("الحدائق والملاعب", lambda: T.nearby_facilities(aid, "parks", limit=30)) or {}
    if r10.get("results"):
        B.append(("p", f"العدد: {r10['count']}"))
        B.append(("table", ["الاسم", "النوع", "المسافة من المركز (م)", "الموقع"],
                  [[r["name"], r.get("type"), r["distance_m"], f"{r['lat']}, {r['lon']}"] for r in r10["results"]], [70, 35, 30, 45], None))
    else:
        B.append(("p", "العدد: 0 – لا توجد حدائق أو ملاعب مرسومة في OpenStreetMap داخل المنطقة."))

    B.append(("q", 11, "ما مجموع أطوال الطرق المرسومة حسب نوع الطريق؟"))
    r11 = safe("أطوال الطرق", lambda: T.road_lengths(aid)) or {}
    if r11.get("by_type"):
        rows11 = [[r["road_type"], _num(r["length_km"], 2)] for r in r11["by_type"]] + [["المجموع", _num(r11["total_km"], 2)]]
        B.append(("table", ["نوع الطريق (highway)", "الطول (كم)"], rows11, [100, 80], None))
    else:
        B.append(("p", "لا توجد طرق مرسومة داخل المنطقة."))

    B.append(("q", 12, "ما مساحة الأرض التي تغطيها المباني؟"))
    if b is not None and len(b):
        foot = b.geometry.union_all()
        nfoot = b[b.change_type != "unchanged"].geometry.union_all() if (b.change_type != "unchanged").any() else None
        B.append(("table", ["البند", "القيمة"], [
            ["عدد المباني (الصورة الحديثة)", len(b)],
            ["المساحة المغطاة بالمباني بعد دمج التداخل", f"{_num(foot.area, 0)} م² ({_num(foot.area / 1000, 2)} دونم)"],
            ["نسبة التغطية من منطقة الدراسة", f"{100 * foot.area / study_m2:.1f}%"],
            ["منها مبانٍ جديدة أو غير مؤكدة", f"{_num(nfoot.area if nfoot is not None else 0, 0)} م²"]], [90, 90], None))
        B.append(("small", "المصدر: بصمات المباني المكشوفة آلياً من الصورة الحديثة (geoai)، لأن طبقة مباني OpenStreetMap غير مكتملة في فلسطين."))
    else:
        B.append(("p", "لم تُكشف مبانٍ في هذه المنطقة."))

    B.append(("q", 13, "ما أقصر طريق مشي من الموقع إلى مدرسة؟"))
    B.append(("p", "هذا السؤال امتداد للمشروع التجريبي (يحتاج شبكة طرق ومسارات مشاة متصلة). غير مفعّل في هذا الإصدار؛ "
                   "يُعطى بدلاً منه المسافة بخط مستقيم في السؤال 8."))

    B.append(("q", 14, "ما المباني الواقعة ضمن 100 م من الطرق الرئيسية؟"))
    if b is not None and len(b):
        roads = safe("الطرق", lambda: T._osm(aid, "roads"))
        if roads is not None and len(roads):
            main = roads[roads.highway.isin(["motorway", "trunk", "primary", "secondary", "tertiary"])]
            used = main if len(main) else roads
            buf = used.geometry.buffer(100).union_all()
            inb = b[b.intersects(buf)]
            nnew = int((inb.change_type != "unchanged").sum())
            B.append(("p", f"الطرق المستخدمة: {'الطرق الرئيسية (primary/secondary/tertiary)' if len(main) else 'كل الطرق المرسومة (لا توجد طرق رئيسية)'} – "
                           f"{len(inb)} مبنى من أصل {len(b)} تتقاطع بصمته مع نطاق 100 م، منها {nnew} مبنى جديد أو غير مؤكد. "
                           "في لوحة التحكم يمكن اختيار طريق محدد من تبويب الأسئلة."))
        else:
            B.append(("p", "لا توجد طرق مرسومة لحساب النطاق."))

    # ------------------------------------------------------------------ C. maps + documents (questions 15-20)
    B.append(("h", "5. أسئلة تجمع الخرائط ووثائق التخطيط – الأسئلة 15–20"))
    B.append(("q", 15, "ما المناطق السكنية المخططة التي تبعد أكثر من 500 م عن المدارس المرسومة؟"))
    r15 = safe("المناطق البعيدة عن المدارس", lambda: T.zones_far_from_facilities(aid, "schools", 500)) or {}
    if r15.get("results") or r15.get("far_area_dunum"):
        B.append(("p", f"المدارس داخل المنطقة: {r15.get('facilities_in_area', 0)} · المساحة السكنية البعيدة أكثر من 500 م: "
                       f"{_num(r15.get('far_area_dunum'), 2)} دونم."))
        B.append(("table", ["التصنيف", "المساحة البعيدة (دونم)", "مساحة المنطقة (دونم)", "الموقع"],
                  [[r["land_use"], _num(r["far_area_dunum"], 2), _num(r["zone_area_dunum"], 2), f"{r['lat']}, {r['lon']}"] for r in r15["results"][:12]],
                  [55, 40, 40, 45], None))
        B.append(("small", "تنبيه: مدارس قريبة خارج حدود المنطقة غير مشمولة في الاستخراج، فقد تبدو الأطراف أبعد مما هي."))
    elif r15:
        B.append(("p", "كل المناطق السكنية المخططة تقع ضمن 500 م من مدرسة مرسومة (أو لا توجد مناطق سكنية)."))

    B.append(("q", 16, "كم مساحة بصمات المباني داخل كل تصنيف لاستعمال الأرض؟"))
    if has_plan and b is not None and len(b):
        rows16 = []
        foot = b.geometry.union_all()
        for use, g in plan.groupby("LandUse_Arabic"):
            ar = g.geometry.union_all().intersection(foot).area
            if ar >= 1:
                nb = b[(b.change_type != "unchanged") & b.intersects(g.geometry.union_all())]
                rows16.append([use, _num(ar, 0), f"{100 * ar / foot.area:.1f}%", len(nb)])
        out16 = foot.difference(plan.geometry.union_all()).area
        if out16 >= 1:
            rows16.append(["خارج المخطط", _num(out16, 0), f"{100 * out16 / foot.area:.1f}%", "-"])
        rows16.sort(key=lambda r: -float(str(r[1]).replace(",", "")))
        B.append(("table", ["استعمال الأرض", "مساحة المباني (م²)", "النسبة من كل المباني", "مبانٍ جديدة"], rows16, [70, 40, 40, 30], None))
    else:
        B.append(("p", "يحتاج مخططاً هيكلياً ومباني مكشوفة في المنطقة."))

    B.append(("q", 17, "أي حي فيه أكبر مساحة سكنية مخططة بعيدة أكثر من 500 م عن المدارس؟"))
    B.append(("p", "حدود الأحياء غير متوفرة لهذه المنطقة، لذلك يُعرض التجميع حسب التجمع السكاني في المخطط الهيكلي بدلاً منها "
                   "(السؤال 20). المساحة البعيدة الكلية في السؤال 15."))
    checks.append(("حدود الأحياء", "غير متوفرة", "استُبدلت بالتجمعات في المخطط"))

    # 18 + 19: RAG over the planning documents
    rows_reg, chunks, search = {}, None, None
    try:
        chunks, search = _rag_chunks()
        rows_reg = _regulation_rows(chunks)
    except Exception as ex:
        checks.append(("فهرس وثائق التخطيط (RAG)", "غير متاح", f"{type(ex).__name__}"))
    main_uses = [u["land_use"] for u in (summ.get("land_use") or []) if not T._match(u["land_use"], "roads")][:4]
    B.append(("q", 18, "ماذا يعني تصنيف استعمال الأرض الظاهر على الخريطة (مثل سكن ب)؟"))
    if main_uses and search:
        hits = search(f"أنواع استعمال الأراضي ضمن مناطق التنظيم المناطق السكنية {main_uses[0]}", k=2)
        defs = [h for h in hits["results"] if h["score"] > 0]
        if defs:
            h = defs[0]
            B.append(("p", f"أهم التصنيفات في المنطقة: {'، '.join(main_uses)}. يحدد {h['citation']} أنواع استعمال الأراضي ضمن مناطق التنظيم:"))
            B.append(("quote", h["text"][:600] + ("…" if len(h["text"]) > 600 else ""), h["citation"]))
            mode = "دلالي + كلمات مفتاحية (bge-m3 + BM25)" if hits["mode"].startswith("hybrid") else "كلمات مفتاحية فقط (نموذج التضمين غير متاح)"
            B.append(("small", f"طريقة البحث في الوثائق: {mode}."))
        else:
            B.append(("p", "لا يوجد مقطع مطابق في الوثائق المفهرسة."))
    elif not main_uses:
        B.append(("p", "لا يوجد تصنيف مخطط في المنطقة."))

    B.append(("q", 19, "ما متطلبات البناء التي تحددها الأنظمة لكل تصنيف في المنطقة؟"))
    if main_uses and rows_reg:
        rows19, missing, textual = [], [], []
        for use in dict.fromkeys(u["land_use"] for u in (summ.get("land_use") or []) if not T._match(u["land_use"], "roads")):
            r = _regulation_for(use, rows_reg)
            if not r:
                missing.append(use)
                continue
            c = r["cells"]
            if any(ch.isdigit() for ch in "".join(c)):
                rows19.append([use, c[0], c[1], c[2], c[3], c[4], c[5], c[6], f"ص {r['page']}"])
            else:                                   # e.g. old town: "as decided by the committee"
                textual.append(f"{use}: {' '.join(x for x in c if x)} (الجدول الملحق، ص {r['page']}).")
        if rows19:
            B.append(("table", ["التصنيف", "نسبة البناء", "النسبة الطابقية", "الطوابق", "الارتفاع م", "ارتداد أمامي م", "خلفي م", "جانبي م", "المرجع"],
                      rows19, [34, 19, 19, 15, 17, 20, 15, 15, 16], None))
            B.append(("small", "المصدر: الجداول الملحقة بنظام الأبنية والتنظيم للهيئات المحلية رقم (6) لسنة 2011 – الجدولان (2) و(3). "
                               "النسب والطوابق والارتفاع حدود عليا، والارتدادات حدود دنيا. التصنيف \"بأحكام خاصة\" قد يُعدّل هذه القيم وفق المخطط، "
                               "والتعديل اللاحق للنظام يُقدَّم على النص الأصلي."))
        for t in textual:
            B.append(("p", t))
        if missing:
            B.append(("p", "لا يوجد نص مطابق في الوثائق المفهرسة للتصنيفات: " + "، ".join(missing) + " (تحتاج وثيقة المخطط التفصيلية)."))
            checks.append(("تصنيف بلا نص في الوثائق", "، ".join(missing[:4]), "تم الإبلاغ في السؤال 19"))
    elif main_uses:
        B.append(("p", "فهرس الوثائق غير متاح حالياً."))

    B.append(("q", 20, "ملخص النتائج حسب التجمع (بدل الحي) مع المضلعات والمدارس"))
    if has_plan:
        rows20 = []
        sch = T._osm(aid, "schools") if osm.get("counts") else None
        for cname, g in plan.groupby("CommunityName_Arabic"):
            geom = g.geometry.union_all().intersection(study)
            if geom.area < 50:
                continue
            res = g[g.LandUse_Arabic.apply(lambda u: T._match(u, "residential"))]
            nb = b[(b.change_type != "unchanged") & b.intersects(geom)] if b is not None and len(b) else []
            red = int((nb["risk"] == "Red").sum()) if len(nb) else 0
            yel = int((nb["risk"] == "Yellow").sum()) if len(nb) else 0
            ns = int(sch.intersects(geom).sum()) if sch is not None and len(sch) else 0
            rows20.append([cname, _num(geom.area / 1000, 1), _num(res.geometry.union_all().intersection(study).area / 1000 if len(res) else 0, 1),
                           len(nb), red, yel, ns])
        rows20.sort(key=lambda r: -float(r[1].replace(",", "")))
        B.append(("table", ["التجمع", "المساحة (دونم)", "سكني (دونم)", "مبانٍ جديدة", "أحمر", "أصفر", "مدارس"], rows20,
                  [40, 25, 25, 25, 20, 20, 25], None))

    # ------------------------------------------------------------------ D. PCBS (questions 21-26)
    B.append(("h", "6. إحصاءات الجهاز المركزي للإحصاء الفلسطيني (PCBS) – الأسئلة 21–26"))
    B.append(("p", "جداول الجهاز المركزي للإحصاء (إسقاطات السكان 2017–2026، تعداد 2017 للأعمار والمساكن، الالتحاق بالمرحلة الأساسية) "
                   "لم تُستورد بعد في قاعدة بيانات المشروع، لذلك لا تُعرض قيم إحصائية في هذا التقرير بدلاً من تقدير أرقام غير موثقة."))
    B.append(("table", ["السؤال", "البيانات المطلوبة", "الحالة"], [
        ["21. السكان المتوقعون للتجمع في 2026", "إسقاطات السكان حسب رمز التجمع", NO_DATA],
        ["22. أكبر نمو سكاني 2020–2026", "الإسقاطات + حدود التجمعات المتوافقة", NO_DATA],
        ["23. نسبة الأعمار 5–14 في تعداد 2017", "جدول الفئات العمرية للتعداد", NO_DATA],
        ["24. نسبة الشقق من المساكن المأهولة 2017", "جدول المساكن للتعداد", NO_DATA],
        ["25. المدارس لكل 1000 نسمة", "السكان + مدارس OSM (متوفرة)", "المدارس فقط"],
        ["26. طلاب المرحلة الأساسية 2024/25", "الالتحاق حسب المحافظة (على مستوى المحافظة)", NO_DATA]], [70, 80, 30], None))
    B.append(("small", "عند الاستيراد: تُربط الجداول بالحدود عبر رمز التجمع (PCBS locality code)، ويُذكر نوع القيمة (تعداد / إسقاط / إحصاء إداري) "
                       "والجغرافيا والفترة والوحدة ورابط النشر. المنطقة المختارة أصغر من التجمع، فالقيم تكون على مستوى التجمع كاملاً."))
    checks.append(("إحصاءات PCBS", "غير مستوردة", "تم الإبلاغ في القسم 6"))

    # ------------------------------------------------------------------ E. violations
    B.append(("h", "7. تحليل التوسع العمراني والمخالفات المحتملة"))
    steps = meta.get("steps") or []
    rows = [[str(i), STEP_AR.get(x["step"], x["step"]), "✓" if x["status"] == "ok" else "!", x["message"]]
            for i, x in enumerate(steps, 1)] or [["-", "سجل الخطوات غير متوفر (تحليل قديم)", "", ""]]
    B.append(("table", ["#", "الخطوة", "الحالة", "النتيجة"], rows, [8, 55, 12, 105], None))
    B.append(("small", f"كشف المباني: geoai (Mask R-CNN) – الدقة: {quality} – على {a.get('device', '-')} · مدة المعالجة: {a.get('seconds', '-')} ث · "
                       f"الصور: Esri World Imagery Wayback (إصدار {meta['old'].get('release')} و {meta['new'].get('release')})"))
    B.append(("p", f"جميع المباني الجديدة وغير المؤكدة ونسبة خطورتها (مرتبة تنازلياً). على الخريطة تظهر ملونة فقط المباني التي تزيد نسبتها عن {MIN_SHOW}%."))
    rows, risks = [], []
    if b is not None and len(b):
        sel = b[b.change_type != "unchanged"].copy()
        sel["risk_score"] = sel["risk_score"].fillna(0)
        sel = sel.sort_values("risk_score", ascending=False)
        for (_, r), (_, r4) in zip(sel.iterrows(), sel.to_crs(4326).iterrows()):
            p = r4.geometry.representative_point()
            rows.append([f"#{r.building_id}", RISK_AR.get(r.risk, r.risk), f"{int(r.risk_score)}%", CHANGE_AR.get(r.change_type),
                         f"{r.area_m2:.0f}", r.get("zone") or "", r.get("reason_ar") or "", f"{p.y:.5f}, {p.x:.5f}"])
            risks.append(r.risk)
    if not rows:
        rows = [["-", "لم تُكشف مبانٍ جديدة في هذه المنطقة", "", "", "", "", "", ""]]
    B.append(("table", ["المبنى", "الخطورة", "النسبة", "التغير", "م²", "المنطقة في المخطط", "السبب", "الموقع"], rows,
              [15, 23, 14, 15, 11, 26, 46, 30], risks or None))

    # ------------------------------------------------------------------ F. layer catalogue
    B.append(("h", "8. سجل الطبقات ومصادر البيانات"))
    n_docs = len({c.get("source_id") for c in chunks}) if chunks else 0
    B.append(("table", ["الطبقة", "المصدر", "التغطية", "الحقول", "التاريخ / الإصدار", "قدرة الاستعلام"], [
        ["المخطط الهيكلي – استعمال الأرض", "GeoMOLG (وزارة الحكم المحلي)", "المخططات المصادقة في الضفة الغربية",
         "LandUse_Arabic، CommunityName_Arabic، ApprovalYear، Status_Arabic، Ref_MOLG", "تنزيل 2025؛ مخطط " + comm, "نقطة، تقاطع، مساحة، تجميع"],
        ["الشوارع المخططة", "GeoMOLG (تصنيفات الشوارع في المخطط)", "كالمخطط", "LandUse_Arabic", "كالمخطط", "تقاطع، مساحة"],
        ["الطرق، المدارس، الصحة، الحدائق", "OpenStreetMap (ODbL)", "منطقة الدراسة فقط", "name، highway، amenity، leisure",
         osm_date or "-", "مسافة، أقرب مرفق، أطوال، عدد"],
        ["الصور الجوية", "Esri World Imagery Wayback", "عالمية ~0.5 م/بكسل", "-",
         f"{meta['old']['date']} / {meta['new']['date']}", "عرض، كشف المباني"],
        ["بصمات المباني", "geoai (Mask R-CNN) من الصورة الحديثة", "منطقة الدراسة", "building_id، area_m2، change_type، risk، risk_score",
         meta["new"]["date"], "مساحة، تقاطع، تجميع"],
        ["وثائق التخطيط (RAG)", "قوانين وأنظمة التخطيط الفلسطينية", f"{n_docs} وثائق، {len(chunks) if chunks else 0} مقطعاً",
         "الوثيقة، المادة، الصفحة، الرابط", "حسب كل وثيقة", "بحث دلالي + كلمات"],
        ["القطع والأحواض", "-", NO_DATA, "-", "-", "-"],
        ["حدود الأحياء", "-", NO_DATA, "-", "-", "-"],
        ["إحصاءات PCBS", "الجهاز المركزي للإحصاء", "لم تُستورد", "-", "-", "-"]],
        [30, 30, 28, 40, 26, 26], None))

    # ------------------------------------------------------------------ G. data checks
    B.append(("h", "9. فحوصات جودة البيانات وحدودها لهذه المنطقة"))
    checks.insert(0, ("خدمة OpenStreetMap", osm.get("source") or "غير متاحة", "تحميل مباشر" if "live" in (osm.get("source") or "") else "بديل محلي أو غير متاح"))
    checks.insert(1, ("تغطية المخطط الهيكلي", f"{100 - (summ.get('outside_master_plan') or {}).get('percent', 100):.1f}% من المنطقة" if has_plan else "لا توجد",
                      "-"))
    seen, uniq = set(), []
    for c in checks:
        if c not in seen:
            seen.add(c)
            uniq.append(list(c))
    B.append(("table", ["الفحص", "النتيجة", "ملاحظة"], uniq, [60, 70, 50], None))

    # ------------------------------------------------------------------ H. method
    B.append(("h", "10. المنهجية والمصادر"))
    B.append(("table", ["المرحلة", "الطريقة"], [
        ["الصور", "صورتان جويتان لتاريخين من Esri World Imagery Wayback (حوالي 0.5 م/بكسل)، تُقصّان على حدود المنطقة."],
        ["كشف المباني", "نموذج geoai (Mask R-CNN) مع تحسين التباين، وفي الوضع الدقيق 4 تمريرات مع تدوير الصورة، ثم حذف الأشكال النباتية."],
        ["تحديد الجديد", "مقارنة كل مبنى بالصورة القديمة: التشابه، وهل كانت الأرض طبيعية، والظل والبرك ← جديد / غير مؤكد / قائم."],
        ["الخطورة", "تقاطع المبنى مع المخطط الهيكلي المصادق (GeoMOLG)؛ النسبة = اليقين × الشدة × الحجم × وضوح المخطط."],
        ["التحليل المكاني", f"خادم MCP للقراءة فقط وأدوات GIS (geopandas/PostGIS)؛ المسافات والمساحات في {CRS_TXT}."],
        ["الوثائق", "بحث RAG في وثائق التخطيط مع ذكر الوثيقة والمادة والصفحة."],
        ["المصادر", "GeoMOLG (وزارة الحكم المحلي) · Esri World Imagery Wayback · © OpenStreetMap contributors · نظام الأبنية والتنظيم رقم 6 لسنة 2011 وجداوله."]],
        [30, 150], None))
    B.append(("warn", "تنبيه: النتائج مؤشرات أولية مستخرجة آلياً من صور الأقمار الصناعية والبيانات المفتوحة. التأكيد يحتاج إلى سجلات "
                      "الترخيص والتحقق الميداني من الجهة المختصة."))

    title = "تقرير تحليل منطقة الدراسة: التخطيط والخدمات والمخالفات المحتملة"
    return {"title": title, "name": name, "short": short, "aid": aid, "blocks": B,
            "date": datetime.now().strftime("%Y-%m-%d %H:%M")}


# ============================================================================= HTML
def build_report(aid: str) -> str:
    M = report_model(aid)
    out = []
    for blk in M["blocks"]:
        k = blk[0]
        if k == "h":
            out.append(f"<h2>{E(blk[1])}</h2>")
        elif k == "q":
            out.append(f'<h3><span>س{blk[1]}</span> {E(blk[2])}</h3>')
        elif k == "p":
            out.append(f"<p>{E(blk[1])}</p>")
        elif k == "small":
            out.append(f'<p class="sub">{E(blk[1])}</p>')
        elif k == "note":
            out.append(f'<p class="note">{E(blk[1])}</p>')
        elif k == "warn":
            out.append(f'<p class="note warn">{E(blk[1])}</p>')
        elif k == "quote":
            out.append(f'<blockquote>{E(blk[1])}<cite>— {E(blk[2])}</cite></blockquote>')
        elif k == "kpis":
            out.append('<div class="kp">' + "".join(f'<div class="k"><b>{E(v)}</b><span>{E(l)}</span></div>' for l, v in blk[1]) + "</div>")
        elif k == "maps":
            out.append('<div class="maps">' + "".join(
                f'<figure><img src="/aoi/{aid}/{Path(f).name}"><figcaption>{E(c)}</figcaption></figure>' for f, c in blk[1]) + "</div>")
        elif k == "table":
            _, head, rows, _w, risks = blk
            h = "".join(f"<th>{E(x)}</th>" for x in head)
            body = "".join(f'<tr class="{E((risks or [None] * len(rows))[i] or "")}">' + "".join(f"<td>{E(c)}</td>" for c in r) + "</tr>"
                           for i, r in enumerate(rows))
            out.append(f"<table><tr>{h}</tr>{body}</table>")
    body = "\n".join(out)
    return f"""<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<title>تقرير المنطقة – {E(M['short'])}</title>
<style>
 @page{{size:A4;margin:14mm}}
 body{{font-family:"IBM Plex Sans Arabic","Segoe UI",Tahoma,sans-serif;color:#1f2a2e;margin:0;background:#f4f1ea;font-size:13px;line-height:1.7}}
 .page{{max-width:1000px;margin:0 auto;background:#fff;padding:28px 34px}}
 header{{border-bottom:3px solid #0f5c4d;padding-bottom:10px;margin-bottom:14px;display:flex;justify-content:space-between;align-items:flex-end;gap:12px}}
 h1{{margin:0;font-size:21px;color:#0f5c4d}} h2{{font-size:16px;color:#0f5c4d;margin:26px 0 8px;border-right:4px solid #c8742a;padding-right:8px}}
 h3{{font-size:13.5px;margin:14px 0 5px;color:#1f2a2e}} h3 span{{background:#0f5c4d;color:#fff;border-radius:6px;padding:1px 7px;font-size:12px;margin-left:4px}}
 p{{margin:4px 0}} .sub{{color:#6b7570;font-size:12px}}
 .kp{{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px;margin-bottom:8px}}
 .k{{background:#f7f3ea;border:1px solid #e7e1d4;border-radius:10px;padding:8px 10px}}.k b{{display:block;font-size:18px}}.k span{{color:#6b7570;font-size:12px}}
 table{{width:100%;border-collapse:collapse;margin:4px 0 6px;font-size:12.3px}} th,td{{border:1px solid #e7e1d4;padding:5px 7px;text-align:right;vertical-align:top}}
 th{{background:#0f5c4d;color:#fff;font-weight:600}} tr:nth-child(even) td{{background:#fbf9f4}}
 tr.Red td:first-child{{border-right:5px solid #c0392b}} tr.Yellow td:first-child{{border-right:5px solid #e0a526}} tr.Green td:first-child{{border-right:5px solid #2e8b57}}
 .maps{{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:8px}} figure{{margin:0}} figure img{{width:100%;border-radius:8px;border:1px solid #e7e1d4}}
 figcaption{{font-size:11.5px;color:#6b7570;text-align:center}}
 .note{{background:#eef6f2;border:1px solid #cfe5da;border-radius:10px;padding:8px 12px}} .warn{{background:#fdf5e3;border-color:#f3dca8}}
 blockquote{{margin:6px 0;background:#f7f3ea;border-right:4px solid #0f5c4d;padding:8px 12px;border-radius:6px}} cite{{display:block;color:#0f5c4d;font-style:normal;font-size:12px;margin-top:4px}}
 .bar{{position:sticky;top:0;background:#0f5c4d;color:#fff;padding:8px 16px;display:flex;justify-content:space-between;align-items:center;z-index:2}}
 .bar button{{background:#fff;color:#0f5c4d;border:0;border-radius:8px;padding:6px 14px;font:inherit;font-weight:600;cursor:pointer;margin-inline-start:6px}}
 .bar button:hover{{background:#e3efe9}}
 h2,h3,tr,.k,figure,.note,blockquote{{break-inside:avoid;page-break-inside:avoid}}
 @media print{{.bar{{display:none}} body{{background:#fff}} .page{{padding:0}} h2,h3{{break-after:avoid}}}}
</style></head><body>
<div class="bar"><span>تقرير المنطقة</span><span><a href="/api/aoi/{aid}/report.pdf"><button>⬇️ تحميل PDF</button></a><button onclick="window.print()">🖨️ طباعة</button></span></div>
<div class="page">
<header><div><h1>{E(M['title'])}</h1><div class="sub">{E(M['name'])}</div></div>
<div class="sub" style="text-align:left;white-space:nowrap">رقم التحليل: {E(aid)}<br>تاريخ التقرير: {M['date']}</div></header>
{body}
</div></body></html>"""

# ============================================================================= PDF (server-side, real text)
# ReportLab + arabic_reshaper (joins the Arabic letters) + python-bidi (right-to-left order).
# Install once:  .venv\Scripts\pip install reportlab arabic-reshaper python-bidi
FONTS = [("C:/Windows/Fonts/tahoma.ttf", "C:/Windows/Fonts/tahomabd.ttf"),
         ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
         ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")]


def _register_fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    if "AR" in pdfmetrics.getRegisteredFontNames():
        return
    for reg, bold in FONTS:
        if Path(reg).exists() and Path(bold).exists():
            pdfmetrics.registerFont(TTFont("AR", reg))
            pdfmetrics.registerFont(TTFont("AR-B", bold))
            return
    raise FileNotFoundError("No Arabic font found (Tahoma / Arial / DejaVu Sans)")


def _ar(text):
    """Arabic text ready for the PDF: letters joined + visual right-to-left order."""
    import arabic_reshaper
    from bidi.algorithm import get_display
    t = "" if text is None else str(text).replace("\u2068", "").replace("\u2069", "")
    return get_display(arabic_reshaper.reshape(t))


def _ar_lines(text, font, size, width):
    """Wrap Arabic text into lines that fit `width` (in logical order), then put each line in visual order.
    Wrapping first is needed: wrapping text that is already reversed puts the lines in the wrong order.
    English messages keep a left-to-right line; Arabic names marked with U+2068…U+2069 inside them are
    turned around on their own, so "Master plan: <name> (2013) · 13 Red" stays in the right order."""
    import re
    import arabic_reshaper
    from bidi.algorithm import get_display
    from reportlab.pdfbase.pdfmetrics import stringWidth
    raw = "" if text is None else str(text)
    plain = raw.replace("\u2068", "").replace("\u2069", "")
    first = next((ch for ch in plain if ch.isalpha()), "")
    base = "L" if first and ord(first) < 0x0590 else "R"
    t = raw if base == "L" else plain
    out = []
    for para in t.split("\n"):
        line = ""
        for word in para.split(" "):
            cand = (line + " " + word).strip()
            if line and stringWidth(arabic_reshaper.reshape(cand.replace("\u2068", "").replace("\u2069", "")), font, size) > width:
                out.append(line)
                line = word
            else:
                line = cand
        out.append(line)
    if base == "R":
        return [get_display(arabic_reshaper.reshape(x)) for x in out]
    vis = lambda seg: get_display(arabic_reshaper.reshape(seg), base_dir="R")
    res = []
    for x in out:
        if "\u2068" in x:
            x = re.sub("\u2068(.*?)(\u2069|$)", lambda m: vis(m.group(1)), x)
            x = x.replace("\u2069", "")
        else:
            x = get_display(arabic_reshaper.reshape(x.replace("\u2068", "").replace("\u2069", "")), base_dir="L")
        res.append(x)
    return res



def build_pdf(aid: str) -> bytes:
    import io
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (CondPageBreak, Image as RLImage, KeepTogether, Paragraph, SimpleDocTemplate, Spacer,
                                    Table, TableStyle)
    _register_fonts()
    M = report_model(aid)
    GREEN, ORANGE, LINE, SOFT = colors.HexColor("#0f5c4d"), colors.HexColor("#c8742a"), colors.HexColor("#e7e1d4"), colors.HexColor("#f7f3ea")
    GREY, INK = colors.HexColor("#6b7570"), colors.HexColor("#1f2a2e")
    RC = {"Red": colors.HexColor("#c0392b"), "Yellow": colors.HexColor("#e0a526"), "Green": colors.HexColor("#2e8b57")}

    def st(size=9.5, bold=False, align=TA_RIGHT, color=INK):
        return ParagraphStyle("x", fontName="AR-B" if bold else "AR", fontSize=size, leading=size * 1.55, alignment=align,
                              textColor=color, splitLongWords=0)

    def P(t, width=180 * mm, **k):
        sty = st(**k)
        lines = _ar_lines(t, sty.fontName, sty.fontSize, width * 0.97)
        return Paragraph("<br/>".join(html.escape(x) for x in lines), sty)

    def box(flow, bg, border, width=180 * mm):
        t = Table([[flow]], colWidths=[width])
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), bg), ("BOX", (0, 0), (-1, -1), 0.6, border),
                               ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                               ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
        return t

    def table(header, rows, widths_mm, risks=None):
        """RTL table: the first column is drawn on the right. Widths are scaled to the 180 mm text width."""
        f = 180 / sum(widths_mm)
        widths = [w * f * mm for w in widths_mm]
        cw = [x - 10 for x in widths]
        data = [[P(c, width=wd, size=8.3, bold=True, color=colors.white) for c, wd in reversed(list(zip(header, cw)))]]
        data += [[P(c, width=wd, size=8.3) for c, wd in reversed(list(zip(r, cw)))] for r in rows]
        t = Table(data, colWidths=list(reversed(widths)), repeatRows=1)
        style = [("BACKGROUND", (0, 0), (-1, 0), GREEN), ("GRID", (0, 0), (-1, -1), 0.4, LINE),
                 ("VALIGN", (0, 0), (-1, -1), "TOP"), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, SOFT]),
                 ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                 ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
        for i, rk in enumerate(risks or [], 1):
            if rk in RC:
                style.append(("LINEAFTER", (-1, i), (-1, i), 4, RC[rk]))
        t.setStyle(TableStyle(style))
        return t

    story = [P(M["title"], size=16, bold=True, color=GREEN), P(M["name"], size=9.5, color=GREY),
             P(f"رقم التحليل: {aid} · تاريخ التقرير: {M['date']}", size=8.5, color=GREY),
             Table([[""]], colWidths=[180 * mm], rowHeights=[2], style=[("LINEBELOW", (0, 0), (-1, -1), 2, GREEN)])]
    for blk in M["blocks"]:
        k = blk[0]
        if k == "h":
            story += [CondPageBreak(40 * mm), Spacer(1, 5 * mm), P(blk[1], size=12.5, bold=True, color=GREEN),
                      Table([[""]], colWidths=[180 * mm], rowHeights=[1.2], style=[("LINEBELOW", (0, 0), (-1, -1), 1.2, ORANGE)]),
                      Spacer(1, 2 * mm)]
        elif k == "q":
            story += [CondPageBreak(25 * mm), Spacer(1, 2.5 * mm), P(f"س{blk[1]} – {blk[2]}", size=9.8, bold=True)]
        elif k == "p":
            story.append(P(blk[1], size=9))
        elif k == "small":
            story.append(P(blk[1], size=7.8, color=GREY))
        elif k in ("note", "warn"):
            story += [Spacer(1, 1.5 * mm), box(P(blk[1], width=166 * mm, size=8.8),
                                               colors.HexColor("#eef6f2" if k == "note" else "#fdf5e3"),
                                               colors.HexColor("#cfe5da" if k == "note" else "#f3dca8")), Spacer(1, 1.5 * mm)]
        elif k == "quote":
            story += [box([P(blk[1], width=166 * mm, size=8.6), P("— " + blk[2], width=166 * mm, size=8, bold=True, color=GREEN)],
                          SOFT, LINE)]
        elif k == "kpis":
            cells = [[P(str(v), width=54 * mm, size=12.5, bold=True), P(l, width=54 * mm, size=8, color=GREY)] for l, v in blk[1]]
            grid = [cells[i:i + 3] for i in range(0, len(cells), 3)]
            grid = [list(reversed(r + [""] * (3 - len(r)))) for r in grid]
            kt = Table(grid, colWidths=[60 * mm] * 3)
            kt.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                                    ("BOX", (0, 0), (-1, -1), 0.4, LINE), ("INNERGRID", (0, 0), (-1, -1), 0.4, LINE),
                                    ("BACKGROUND", (0, 0), (-1, -1), SOFT), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
            story += [kt, Spacer(1, 2 * mm)]
        elif k == "maps":
            imgs, caps = [], []
            for f, cap in reversed(blk[1]):            # RTL: the first picture on the right
                if Path(f).exists():
                    imgs.append(RLImage(str(f), width=86 * mm, height=86 * mm))
                    caps.append(P(cap, width=86 * mm, size=7.8, align=TA_CENTER, color=GREY))
            if imgs:
                story.append(KeepTogether([Table([imgs, caps], colWidths=[90 * mm] * len(imgs))]))
        elif k == "table":
            _, head, rows, widths, risks = blk
            story.append(table(head, rows, widths, risks))

    def footer(canvas, doc):
        canvas.setFont("AR", 7.5)
        canvas.setFillColor(GREY)
        canvas.drawString(15 * mm, 8 * mm, f"{aid}  ·  {doc.page}")
        canvas.drawRightString(195 * mm, 8 * mm, _ar("مساعد التخطيط العمراني – فلسطين · © OpenStreetMap contributors · GeoMOLG"))

    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, rightMargin=15 * mm, leftMargin=15 * mm, topMargin=14 * mm, bottomMargin=14 * mm,
                      title=f"Report {aid}").build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
