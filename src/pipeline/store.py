"""Save an analysed place to PostGIS: analyses (one row), analysis_steps (process log),
analysis_buildings (every building with change type and risk).

Uses the writer user from .env (created by sql/create_analysis_tables.sql):
    PGWRITER_USER=gis_writer
    PGWRITER_PASSWORD=...
If these are not set, nothing is saved and the search still works (files in data/cache/aoi/).
Saving the same analysis again replaces it.
"""
import os

CRS = 28191

BUILDING_COLS = ["change_type", "risk", "risk_score", "area_m2", "zone", "community", "plan_year", "plan_ref",
                 "restricted_zone", "restricted_share", "outside_plan_share", "dist_approved_road_m", "certainty",
                 "severity", "size_factor", "plan_clarity", "similarity", "old_natural", "new_natural",
                 "old_detected", "reason_ar", "reason_en", "change_reason_ar", "change_reason_en"]


def configured():
    return bool(os.getenv("PGWRITER_USER") and os.getenv("PGWRITER_PASSWORD"))


def _connect():
    import psycopg
    return psycopg.connect(
        host=os.getenv("PGHOST", "localhost"), port=os.getenv("PGPORT", "5432"),
        dbname=os.getenv("PGDATABASE", "palestine_gis"),
        user=os.getenv("PGWRITER_USER"), password=os.getenv("PGWRITER_PASSWORD"), connect_timeout=10)


def _val(v):
    """numpy / pandas values -> plain Python (None for NaN)."""
    if v is None:
        return None
    try:
        import pandas as pd
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(v, "item"):
        return v.item()
    return v


def save(meta: dict, buildings, steps: list):
    """meta = the analysis result (meta.json), buildings = GeoDataFrame (any CRS), steps = list of events.
    Returns the number of buildings written."""
    from shapely.geometry import MultiPolygon, box
    from shapely.ops import transform as shp_transform
    from pyproj import Transformer

    a = meta.get("analysis", {})
    plan = a.get("plan") or {}
    to28191 = Transformer.from_crs(4326, CRS, always_xy=True).transform
    w, s, e, n = meta["bbox"]
    aoi = shp_transform(to28191, box(w, s, e, n))
    rc = {}
    if buildings is not None and "risk" in buildings:
        rc = buildings["risk"].value_counts().to_dict()
    comm = ", ".join(f"{c['name']} ({c['year']})" for c in plan.get("communities", [])) or None

    row = dict(analysis_id=meta["id"], place_name=meta.get("name"), lat=meta.get("lat"), lon=meta.get("lon"),
               size_m=meta.get("size_m"), old_date=meta["old"]["date"], new_date=meta["new"]["date"],
               old_release=meta["old"]["release"], new_release=meta["new"]["release"],
               quality=a.get("quality"), device=a.get("device"),
               n_new=a.get("new"), n_uncertain=a.get("uncertain"), n_unchanged=a.get("unchanged"),
               n_red=rc.get("Red", 0), n_yellow=rc.get("Yellow", 0), n_green=rc.get("Green", 0),
               new_area_m2=a.get("new_area_m2"), plan_found=plan.get("plan"), communities=comm,
               summary=a.get("summary"), risk_summary=a.get("risk"),
               image_old=meta["old"].get("url"), image_new=meta["new"].get("url"), seconds=a.get("seconds"))
    cols = list(row)

    with _connect() as c, c.cursor() as cur:
        cur.execute("DELETE FROM public.analyses WHERE analysis_id = %s", (meta["id"],))   # replaces, cascades
        cur.execute(f"INSERT INTO public.analyses ({', '.join(cols)}, geom) "
                    f"VALUES ({', '.join(['%s'] * len(cols))}, ST_GeomFromWKB(%s, {CRS}))",
                    [_val(row[k]) for k in cols] + [aoi.wkb])
        for i, ev in enumerate(steps, 1):
            cur.execute("INSERT INTO public.analysis_steps (analysis_id, step_no, step, status, message) "
                        "VALUES (%s, %s, %s, %s, %s)",
                        (meta["id"], i, ev.get("step"), ev.get("status"),
                         (ev.get("message") or "").replace("⁨", "").replace("⁩", "")))
        nb = 0
        if buildings is not None and len(buildings):
            g = buildings.to_crs(CRS)
            have = [k for k in BUILDING_COLS if k in g.columns]
            sql = (f"INSERT INTO public.analysis_buildings (analysis_id, building_id, {', '.join(have)}, geom) "
                   f"VALUES (%s, %s, {', '.join(['%s'] * len(have))}, ST_Multi(ST_GeomFromWKB(%s, {CRS})))")
            data = []
            for _, r in g.iterrows():
                geom = r.geometry
                if geom is None or geom.is_empty:
                    continue
                if not geom.is_valid:
                    geom = geom.buffer(0)
                if geom.geom_type == "Polygon":
                    geom = MultiPolygon([geom])
                vals = [_val(r[k]) for k in have]
                if "plan_year" in have:              # stored as text
                    j = have.index("plan_year")
                    vals[j] = None if vals[j] is None else str(vals[j]).split(".")[0]
                data.append([meta["id"], int(r["building_id"])] + vals + [geom.wkb])
            cur.executemany(sql, data)
            nb = len(data)
        c.commit()
    return nb
