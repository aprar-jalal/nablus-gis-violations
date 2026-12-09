"""Questions about the SELECTED study area (any place in Palestine), used by the MCP server.

The area is the box the user searched in the dashboard (data/cache/aoi/<area_id>/). It is known
a few seconds after the search starts, so these questions work while the building detection runs:

    area_summary                 area, image dates, master-plan communities, land use area + %   (Q3)
    landuse_at_point             planned land use at a point (default: centre of the area)       (Q1)
    landuse_zones                residential / commercial / green ... zones, largest first        (Q2, Q5)
    nearby_facilities            schools / health / parks with straight-line distances           (Q8, Q9, Q10)
    road_lengths                 length of mapped roads by type, km                              (Q11)
    zones_far_from_facilities    planned residential area more than N m from mapped schools      (Q15)

Master plan = GeoMOLG approved master plans (data/raw/vectors/master_plan.gpkg).
Services and roads = OpenStreetMap (live extract of the area, cached in osm.json).
All distances and areas are measured in EPSG:28191 (Palestine Grid, metres).
"""
import json
import math

import geopandas as gpd
import pandas as pd
from shapely.geometry import Point, box, mapping

from pipeline.context import _meta, get_context, get_osm

CRS = "EPSG:28191"
SRC_PLAN = {"layer": "master_plan", "title": "Approved master plans – land use", "source": "GeoMOLG (Ministry of Local Government)",
            "data_date": "GeoMOLG download 2025", "license": "GeoMOLG terms of use"}
SRC_OSM = {"layer": "openstreetmap", "title": "OpenStreetMap extract of the area", "source": "© OpenStreetMap contributors",
           "data_date": "live extract", "license": "ODbL"}
KINDS = {  # words that select land-use categories (Arabic names in the GeoMOLG layer)
    "residential": ["سكن"], "commercial": ["تجاري", "مركز"], "industrial": ["صناع", "حرف"],
    "green": ["حديقة", "خضراء", "ملاعب", "منتزه"], "agricultural": ["زراع"], "public": ["مباني عامة", "مقابر"],
    "roads": ["شارع", "طريق", "مواقف"], "archaeology": ["أثار", "اثار", "البلدة القديمة"],
}


# ----------------------------------------------------------------------------- helpers
def _area(area_id):
    if not area_id:
        raise ValueError("area_id is required: it is given at the start of the user message "
                         "([المنطقة المختارة … area_id: …]). Ask the user to choose an area first.")
    m = _meta(area_id)
    w, s, e, n = m["bbox"]
    return m, box(w, s, e, n), ((w + e) / 2, (s + n) / 2)


def _study(area_id):
    m, b, c = _area(area_id)
    return m, gpd.GeoSeries([b], crs=4326).to_crs(CRS).iloc[0], c


def _plan(area_id):
    ctx = get_context(area_id)
    feats = ctx["plan"]["features"]
    if not feats:
        return gpd.GeoDataFrame(columns=["LandUse_Arabic", "geometry"], geometry="geometry", crs=CRS), ctx
    return gpd.GeoDataFrame.from_features(feats, crs=4326).to_crs(CRS), ctx


def _osm(area_id, kind):
    r = get_osm(area_id)
    if not r.get("counts") and r.get("error"):
        raise RuntimeError(f"OpenStreetMap data of this area could not be downloaded: {r['error']}")
    feats = r["layers"][kind]["features"]
    if not feats:
        return gpd.GeoDataFrame(columns=["name", "geometry"], geometry="geometry", crs=CRS)
    return gpd.GeoDataFrame.from_features(feats, crs=4326).to_crs(CRS)


def _pt(lon, lat):
    return gpd.GeoSeries([Point(lon, lat)], crs=4326).to_crs(CRS).iloc[0]


def _geo(geom_28191, tol=1.0):
    """Shapely geometry in EPSG:28191 -> GeoJSON dict in lon/lat (lightly simplified for the map)."""
    g = gpd.GeoSeries([geom_28191.simplify(tol)], crs=CRS).to_crs(4326).iloc[0]
    return json.loads(json.dumps(mapping(g)))


def _lonlat(geom_28191):
    p = gpd.GeoSeries([geom_28191.representative_point()], crs=CRS).to_crs(4326).iloc[0]
    return round(p.x, 6), round(p.y, 6)


def _match(use, kind=None, words=None):
    ws = list(words or []) + KINDS.get(kind or "", [])
    return any(w in str(use) for w in ws)


# ----------------------------------------------------------------------------- tools
def area_summary(area_id):
    m, study, (lon, lat) = _study(area_id)
    plan, ctx = _plan(area_id)
    total = study.area
    covered = plan.union_all().area if len(plan) else 0.0
    uses = []
    if len(plan):
        g = plan.assign(a=plan.area).groupby("LandUse_Arabic").a.sum().sort_values(ascending=False)
        uses = [{"land_use": k, "area_dunum": round(v / 1000, 2), "percent_of_study_area": round(100 * v / total, 1)}
                for k, v in g.items()]
    return {"area_id": area_id, "place": m.get("name"), "center": {"lon": round(lon, 6), "lat": round(lat, 6)},
            "study_area_km2": round(total / 1e6, 3), "study_area_dunum": round(total / 1000, 1),
            "old_image": m["old"]["date"], "new_image": m["new"]["date"],
            "master_plan_communities": ctx.get("communities", []),
            "land_use": uses,
            "outside_master_plan": {"area_dunum": round((total - covered) / 1000, 1),
                                    "percent": round(100 * (total - covered) / total, 1)},
            "units": "dunam = 1000 m2; areas measured in EPSG:28191",
            "note": "No approved master plan covers this area." if not len(plan) else
                    "Part of the area is outside the approved master plan coverage." if total - covered > 0.02 * total else None,
            "sources": [SRC_PLAN]}


def landuse_at_point(area_id, lon=None, lat=None):
    from pipeline.risk import load_plan
    m, study, (clon, clat) = _study(area_id)
    lon, lat = (lon, lat) if lon is not None and lat is not None else (clon, clat)
    p = _pt(lon, lat)
    plan = load_plan((p.x, p.y, p.x, p.y), margin=5)
    hit = plan[plan.contains(p)] if len(plan) else plan
    out = {"point": {"lon": round(lon, 6), "lat": round(lat, 6)},
           "point_is": "centre of the selected area" if (lon, lat) == (clon, clat) else "given point",
           "inside_selected_area": bool(study.contains(p)), "sources": [SRC_PLAN]}
    if not len(hit):
        out["result"] = "The point is outside the approved master plans (no land-use designation)."
        return out
    r = hit.iloc[0]
    out["result"] = {"land_use": r.get("LandUse_Arabic"), "community": r.get("CommunityName_Arabic"),
                     "approval_year": str(r.get("ApprovalYear") or "").split(".")[0], "status": r.get("Status_Arabic"),
                     "plan_reference": r.get("Ref_MOLG"), "zone_area_dunum": round(r.geometry.area / 1000, 2),
                     "geometry": _geo(r.geometry)}
    return out


def landuse_zones(area_id, kind=None, words=None, top_n=10):
    """kind: residential, commercial, industrial, green, agricultural, public, roads, archaeology.
    words: extra Arabic words of the category (e.g. ["سكن ب"]). Largest zones first."""
    plan, _ = _plan(area_id)
    if not len(plan):
        return {"count": 0, "results": [], "note": "No approved master plan covers this area.", "sources": [SRC_PLAN]}
    sel = plan[plan.LandUse_Arabic.apply(lambda u: _match(u, kind, words))] if (kind or words) else plan
    if not len(sel):
        cats = sorted(plan.LandUse_Arabic.dropna().unique().tolist())
        return {"count": 0, "results": [], "note": f"No zone of this category in the area. Categories present: {cats}",
                "sources": [SRC_PLAN]}
    sel = sel.assign(a=sel.area).sort_values("a", ascending=False)
    res = []
    for i, (_, r) in enumerate(sel.head(min(int(top_n or 10), 50)).iterrows(), 1):
        lon, lat = _lonlat(r.geometry)
        res.append({"rank": i, "land_use": r.LandUse_Arabic, "community": r.get("CommunityName_Arabic"),
                    "area_dunum": round(r.a / 1000, 2), "lon": lon, "lat": lat, "geometry": _geo(r.geometry)})
    return {"count": len(sel), "total_area_dunum": round(sel.a.sum() / 1000, 2), "results": res,
            "units": "dunam (inside the selected area)", "sources": [SRC_PLAN]}


def nearby_facilities(area_id, kind="schools", lon=None, lat=None, radius_m=None, limit=10):
    """kind: schools, health, parks. Straight-line distance from a point (default: centre of the area)."""
    if kind not in ("schools", "health", "parks"):
        raise ValueError("kind must be schools, health or parks")
    m, study, (clon, clat) = _study(area_id)
    lon, lat = (lon, lat) if lon is not None and lat is not None else (clon, clat)
    p = _pt(lon, lat)
    f = _osm(area_id, kind)
    if not len(f):
        return {"count": 0, "results": [], "point": {"lon": lon, "lat": lat},
                "note": f"No {kind} are mapped in OpenStreetMap inside the selected area "
                        "(the extract covers only the area; a facility just outside it is not included).",
                "sources": [SRC_OSM]}
    f = f.assign(d=f.geometry.distance(p)).sort_values("d")
    if radius_m:
        f = f[f.d <= float(radius_m)]
    res = []
    for _, r in f.head(min(int(limit or 10), 50)).iterrows():
        x, y = _lonlat(r.geometry)
        res.append({"name": r.get("name") or "بدون اسم", "type": r.get("type") or r.get("leisure"),
                    "distance_m": round(r.d), "lon": x, "lat": y})
    return {"kind": kind, "count": len(f), "within_m": radius_m, "point": {"lon": round(lon, 6), "lat": round(lat, 6)},
            "results": res, "units": "straight-line distance in metres (EPSG:28191)",
            "note": "Only features mapped in OpenStreetMap inside the selected area.", "sources": [SRC_OSM]}


def road_lengths(area_id):
    m, study, _ = _study(area_id)
    roads = _osm(area_id, "roads")
    if not len(roads):
        return {"total_km": 0, "by_type": [], "note": "No roads mapped in this area.", "sources": [SRC_OSM]}
    roads = roads.assign(geometry=roads.geometry.intersection(study))
    roads = roads.assign(km=roads.geometry.length / 1000)
    g = roads.groupby("highway").km.sum().sort_values(ascending=False)
    return {"total_km": round(float(g.sum()), 2),
            "by_type": [{"road_type": k, "length_km": round(float(v), 2)} for k, v in g.items()],
            "units": "km, clipped to the selected area", "sources": [SRC_OSM]}


def zones_far_from_facilities(area_id, kind="schools", distance_m=500, zone_kind="residential"):
    plan, _ = _plan(area_id)
    if not len(plan):
        return {"note": "No approved master plan covers this area.", "results": [], "sources": [SRC_PLAN]}
    zones = plan[plan.LandUse_Arabic.apply(lambda u: _match(u, zone_kind))]
    fac = _osm(area_id, kind)
    near = fac.geometry.buffer(float(distance_m)).union_all() if len(fac) else None
    res, total = [], 0.0
    for _, r in zones.iterrows():
        far = r.geometry.difference(near) if near is not None else r.geometry
        if far.is_empty or far.area < 50:
            continue
        total += far.area
        lon, lat = _lonlat(far)
        res.append({"land_use": r.LandUse_Arabic, "far_area_dunum": round(far.area / 1000, 2),
                    "zone_area_dunum": round(r.geometry.area / 1000, 2), "lon": lon, "lat": lat, "geometry": _geo(far)})
    res.sort(key=lambda x: -x["far_area_dunum"])
    return {"zone_kind": zone_kind, "facility": kind, "distance_m": distance_m, "facilities_in_area": len(fac),
            "far_area_dunum": round(total / 1000, 2), "results": res[:30],
            "units": "dunam; straight-line buffers in EPSG:28191",
            "note": "Facilities just outside the selected area are not in the extract, so areas near the edge may look farther than they are.",
            "sources": [SRC_PLAN, SRC_OSM]}
