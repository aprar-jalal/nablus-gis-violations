"""Map layers and numbers for the selected area (everything on the page follows the searched box).

    master plan   GeoMOLG approved master plans (data/raw/vectors/master_plan.gpkg, whole West Bank),
                  clipped to the box, with the area of every land use in dunams
    OpenStreetMap roads, schools, health facilities, parks – downloaded live for the box
                  (Overpass API, several servers tried)

Saved as data/cache/aoi/<id>/context.json, so it is built once per area.
"""
import json
import time
from pathlib import Path

import requests

from pipeline.imagery import AOI_DIR, UA

OVERPASS = ["https://overpass-api.de/api/interpreter",
            "https://overpass.kumi.systems/api/interpreter",
            "https://overpass.private.coffee/api/interpreter",
            "https://maps.mail.ru/osm/tools/overpass/api/interpreter"]
SCHOOL = "school|kindergarten|college|university"
HEALTH = "hospital|clinic|doctors|pharmacy|health_post|dentist"
PARK = "park|garden|playground|pitch|sports_centre"


def _plan_layer(bbox):
    """Master-plan zones clipped to the box (lon/lat GeoJSON) + land-use summary in dunams."""
    import geopandas as gpd
    from shapely.geometry import box
    from pipeline.risk import CRS, load_plan

    w, s, e, n = bbox
    aoi = gpd.GeoSeries([box(w, s, e, n)], crs=4326).to_crs(CRS)
    plan = load_plan(aoi.total_bounds, margin=0)
    if not len(plan):
        return {"type": "FeatureCollection", "features": []}, [], []
    plan = gpd.clip(plan, aoi.iloc[0])
    plan = plan[~plan.geometry.is_empty & plan.geom_type.isin(["Polygon", "MultiPolygon"])].copy()
    plan["area_m2"] = plan.geometry.area.round(0)
    keep = [c for c in ("LandUse_Arabic", "CommunityName_Arabic", "ApprovalYear", "Status_Arabic", "Ref_MOLG",
                        "area_m2") if c in plan.columns]
    gj = json.loads(plan[keep + ["geometry"]].to_crs(4326).to_json(drop_id=True))
    uses = (plan.groupby("LandUse_Arabic").area_m2.sum().sort_values(ascending=False) / 1000).round(1)
    landuse = [{"use": k, "dunum": float(v)} for k, v in uses.items()]
    comm = (plan.groupby("CommunityName_Arabic").agg(area=("area_m2", "sum"), year=("ApprovalYear", "max"))
            .sort_values("area", ascending=False))
    communities = [{"name": k, "year": (str(r.year).split(".")[0] if r.year == r.year else None),
                    "dunum": round(float(r.area) / 1000, 1)} for k, r in comm.iterrows()]
    return gj, landuse, communities


def _overpass(bbox):
    w, s, e, n = bbox
    b = f"{s},{w},{n},{e}"
    q = f"""[out:json][timeout:60];
(
  way["highway"]({b});
  nwr["amenity"~"^({SCHOOL})$"]({b});
  nwr["amenity"~"^({HEALTH})$"]({b});
  nwr["healthcare"]({b});
  way["leisure"~"^({PARK})$"]({b});
);
out geom;"""
    last = None
    for url in OVERPASS:
        try:
            r = requests.post(url, data={"data": q}, headers=UA, timeout=35)
            if r.status_code == 200 and r.headers.get("content-type", "").startswith("application/json"):
                return r.json().get("elements", [])
            last = f"{url}: HTTP {r.status_code}"
        except requests.RequestException as ex:
            last = f"{url}: {type(ex).__name__}"
        time.sleep(0.5)
    raise RuntimeError(f"OpenStreetMap (Overpass) not reachable – {last}")


def _osm_layers(bbox):
    """roads (lines), schools / health (points), parks (polygons) as lon/lat GeoJSON."""
    out = {k: {"type": "FeatureCollection", "features": []} for k in ("roads", "schools", "health", "parks")}
    for el in _overpass(bbox):
        t = el.get("tags", {})
        name = t.get("name:ar") or t.get("name") or t.get("name:en")
        if el["type"] == "node":
            pt = [el["lon"], el["lat"]]
        elif "geometry" in el:
            coords = [[p["lon"], p["lat"]] for p in el["geometry"]]
            xs, ys = [c[0] for c in coords], [c[1] for c in coords]
            pt = [sum(xs) / len(xs), sum(ys) / len(ys)]
        elif "bounds" in el:
            bd = el["bounds"]
            pt, coords = [(bd["minlon"] + bd["maxlon"]) / 2, (bd["minlat"] + bd["maxlat"]) / 2], None
        else:
            continue
        amen = t.get("amenity", "")
        if amen in SCHOOL.split("|"):
            out["schools"]["features"].append({"type": "Feature", "geometry": {"type": "Point", "coordinates": pt},
                                               "properties": {"name": name, "type": amen}})
        elif amen in HEALTH.split("|") or "healthcare" in t:
            out["health"]["features"].append({"type": "Feature", "geometry": {"type": "Point", "coordinates": pt},
                                              "properties": {"name": name, "type": amen or t.get("healthcare")}})
        elif el["type"] == "way" and "highway" in t and "geometry" in el:
            out["roads"]["features"].append({"type": "Feature",
                                             "geometry": {"type": "LineString", "coordinates": coords},
                                             "properties": {"name": name, "highway": t["highway"]}})
        elif el["type"] == "way" and "leisure" in t and "geometry" in el and len(coords) >= 4:
            if coords[0] != coords[-1]:
                coords = coords + [coords[0]]
            out["parks"]["features"].append({"type": "Feature",
                                             "geometry": {"type": "Polygon", "coordinates": [coords]},
                                             "properties": {"name": name, "leisure": t["leisure"]}})
    return out


def _meta(aid):
    """meta.json when the images are done, else info.json (written as soon as the box and dates are known)."""
    for name in ("meta.json", "info.json"):
        f = AOI_DIR / aid / name
        if f.exists():
            return json.loads(f.read_text(encoding="utf-8"))
    raise FileNotFoundError(aid)


def get_context(aid: str):
    """Fast part: area size, dates and the master plan (GeoMOLG) of the area <aid>. Cached in context.json."""
    import math
    f = AOI_DIR / aid / "context.json"
    if f.exists():
        ctx = json.loads(f.read_text(encoding="utf-8"))
        if "plan" in ctx and "osm" not in ctx:        # file of the current format
            return ctx
    meta = _meta(aid)
    w, s, e, n = meta["bbox"]
    area_km2 = (e - w) * 111.32 * math.cos(math.radians((s + n) / 2)) * (n - s) * 110.57
    ctx = {"id": aid, "name": meta.get("name"), "bbox": meta["bbox"], "area_km2": round(area_km2, 2),
           "old_date": meta["old"]["date"], "new_date": meta["new"]["date"], "errors": []}
    try:
        ctx["plan"], ctx["landuse"], ctx["communities"] = _plan_layer(meta["bbox"])
        f.write_text(json.dumps(ctx, ensure_ascii=False), encoding="utf-8")
    except Exception as ex:
        ctx["plan"], ctx["landuse"], ctx["communities"] = {"type": "FeatureCollection", "features": []}, [], []
        ctx["errors"].append(f"master plan: {type(ex).__name__}: {ex}")
    return ctx


LOCAL_OSM = AOI_DIR.parents[1] / "raw" / "vectors" / "nablus_osm.gpkg"   # Phase-1 extract (Nablus)


def _osm_local(bbox):
    """Fallback when the live OpenStreetMap service cannot be reached: the dated Nablus extract
    downloaded in Phase 1 (data/raw/vectors/nablus_osm.gpkg), clipped to the area."""
    import geopandas as gpd
    from shapely.geometry import box
    if not LOCAL_OSM.exists():
        return None
    w, s, e, n = bbox
    aoi = gpd.GeoSeries([box(w, s, e, n)], crs=4326).to_crs(28191)
    x0, y0, x1, y1 = aoi.total_bounds
    out, date, any_hit = {}, None, False
    for key, layer in (("roads", "roads"), ("schools", "schools"), ("health", "health"), ("parks", "parks")):
        g = gpd.read_file(LOCAL_OSM, layer=layer, bbox=(x0, y0, x1, y1))
        if len(g):
            any_hit = True
            g = gpd.clip(g, aoi.iloc[0])
            date = date or (str(g["osm_date"].iloc[0]) if "osm_date" in g and len(g) else None)
        feats = []
        for _, r in g.to_crs(4326).iterrows():
            name = r.get("name_ar") or r.get("name")
            geom = r.geometry
            if key in ("schools", "health"):
                pt = geom.representative_point()
                feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [pt.x, pt.y]},
                              "properties": {"name": name, "type": r.get("amenity") or r.get("healthcare")}})
            else:
                gj = json.loads(gpd.GeoSeries([geom]).to_json())["features"][0]["geometry"]
                props = {"name": name, "highway": r.get("highway")} if key == "roads" else {"name": name, "leisure": r.get("leisure")}
                feats.append({"type": "Feature", "geometry": gj, "properties": props})
        out[key] = {"type": "FeatureCollection", "features": feats}
    return (out, date) if any_hit else None


def get_osm(aid: str):
    """Slow part: OpenStreetMap roads / schools / health / parks of the area. Cached in osm.json
    (a failed download is not cached, so the next visit tries again)."""
    f = AOI_DIR / aid / "osm.json"
    if f.exists():
        return json.loads(f.read_text(encoding="utf-8"))
    bbox = _meta(aid)["bbox"]
    try:
        layers = _osm_layers(bbox)
        source = "OpenStreetMap (live, Overpass API)"
    except Exception as ex:
        print(f"[osm] live OpenStreetMap failed for area {aid}: {ex}", flush=True)
        local = _osm_local(bbox)
        if not local:
            return {"error": str(ex), "counts": None}
        layers, date = local
        source = f"OpenStreetMap – local Nablus extract ({date})"
        print(f"[osm] using the local Nablus extract instead", flush=True)
    out = {"layers": layers, "counts": {k: len(v["features"]) for k, v in layers.items()}, "source": source}
    f.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out
