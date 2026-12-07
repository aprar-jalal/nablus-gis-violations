"""
Palestine GIS MCP server (Nablus pilot)
=======================================
Read-only tools that let an AI assistant query the PostGIS database `palestine_gis`.

* Every query runs in a READ-ONLY transaction with a time limit.
* Layer and column names are checked against the database before use (no free SQL).
* Inputs are longitude/latitude (WGS84). All measuring is done in EPSG:28191 (Palestine Grid, metres).
* Every answer carries units and the data source/date from `layer_catalogue`.

Connection settings come from environment variables:
  PGHOST (localhost)  PGPORT (5432)  PGDATABASE (palestine_gis)  PGUSER (gis_reader)  PGPASSWORD

Run a quick self-test (no AI needed):   python server.py --selftest
"""
import os
import sys
import json
from decimal import Decimal

import psycopg
from psycopg import sql

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rag"))

try:                                    # mcp >= 2
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:                     # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server

SRID = 28191
MAX_ROWS = 50
SKIP_COLS = {"geom", "id", "fid", "ogc_fid"}

mcp = _Server(
    "palestine-gis",
    instructions=(
        "Spatial data for the Nablus pilot (Palestine): approved master-plan land use (GeoMOLG), "
        "OpenStreetMap roads, schools, health facilities and parks, the municipal boundary, and "
        "detected new buildings with violation risk 2022-2026. Call list_layers first. "
        "Inputs are lon/lat (WGS84); distances are metres and areas are m2/dunams (1 dunam = 1000 m2). "
        "Use search_places to turn a place name into coordinates. Always cite the sources returned. "
        "osm_buildings is incomplete - never use it to count buildings. "
        "For any legal question (setbacks, building ratio, floors, permits, violations) call search_regulations "
        "and cite the law and article number."
    ),
)


# ----------------------------------------------------------------------------- helpers
def _connect():
    return psycopg.connect(
        host=os.getenv("PGHOST", "localhost"),
        port=os.getenv("PGPORT", "5432"),
        dbname=os.getenv("PGDATABASE", "palestine_gis"),
        user=os.getenv("PGUSER", "gis_reader"),
        password=os.getenv("PGPASSWORD", ""),
        options="-c default_transaction_read_only=on -c statement_timeout=20000",
        connect_timeout=10,
    )


def _clean(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v


def _q(query, params=None):
    with _connect() as c, c.cursor() as cur:
        cur.execute(query, params or ())
        if cur.description is None:
            return []
        cols = [d.name for d in cur.description]
        return [_clean(dict(zip(cols, r))) for r in cur.fetchall()]


_CAT = None


def _catalogue():
    global _CAT
    if _CAT is None:
        rows = _q("SELECT * FROM public.layer_catalogue ORDER BY table_name")
        _CAT = {r["table_name"]: r for r in rows}
    return _CAT


def _layer(name):
    cat = _catalogue()
    if name not in cat:
        raise ValueError(f"Unknown layer '{name}'. Available: {', '.join(cat)}")
    return name


def _columns(table):
    rows = _q(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema='public' AND table_name=%s ORDER BY ordinal_position",
        (table,),
    )
    return {r["column_name"]: r["data_type"] for r in rows if r["column_name"] not in SKIP_COLS}


def _attr_list(table, alias="t"):
    return sql.SQL(", ").join(sql.Identifier(alias, c) for c in _columns(table))


def _filters(table, filters, alias="t"):
    """{"amenity": "school"} or {"highway": ["primary","secondary"]} -> SQL AND ... and params."""
    if not filters:
        return sql.SQL(""), []
    cols = _columns(table)
    parts, params = [], []
    for col, val in filters.items():
        if col not in cols:
            raise ValueError(f"Column '{col}' is not in {table}. Columns: {', '.join(cols)}")
        if isinstance(val, list):
            parts.append(sql.SQL("{} = ANY(%s)").format(sql.Identifier(alias, col)))
        else:
            parts.append(sql.SQL("{}::text = %s").format(sql.Identifier(alias, col)))
            val = str(val)
        params.append(val)
    return sql.SQL(" AND ") + sql.SQL(" AND ").join(parts), params


def _source(*tables):
    cat = _catalogue()
    return [
        {
            "layer": t,
            "title": cat[t].get("title_en"),
            "source": cat[t].get("source"),
            "data_date": cat[t].get("data_date"),
            "license": cat[t].get("license"),
            "note": cat[t].get("notes"),
        }
        for t in tables if t in cat
    ]


PT = sql.SQL("ST_Transform(ST_SetSRID(ST_MakePoint(%s, %s), 4326), {srid})").format(srid=sql.Literal(SRID))
LONLAT = sql.SQL(
    "round(ST_X(ST_Transform(ST_PointOnSurface(t.geom),4326))::numeric,6) AS lon, "
    "round(ST_Y(ST_Transform(ST_PointOnSurface(t.geom),4326))::numeric,6) AS lat"
)


def _locality(lon, lat):
    cat = _catalogue()
    out = {}
    if "lgus" in cat:
        r = _q(sql.SQL("SELECT {a} FROM public.lgus t WHERE ST_Contains(t.geom, {pt}) LIMIT 1").format(
            a=_attr_list("lgus"), pt=PT), (lon, lat))
        out["locality"] = r[0] if r else None
    if "nablus_boundary" in cat:
        r = _q(sql.SQL("SELECT EXISTS (SELECT 1 FROM public.nablus_boundary WHERE ST_Contains(geom, {pt})) AS inside").format(pt=PT), (lon, lat))
        out["inside_nablus"] = r[0]["inside"]
    return out


# ----------------------------------------------------------------------------- tools
@mcp.tool()
def list_layers() -> dict:
    """List every layer in the database with title (EN/AR), geometry type, feature count, source, date and notes."""
    return {"layers": list(_catalogue().values()),
            "crs": f"EPSG:{SRID} (Palestine 1923 / Palestine Grid, metres)"}


@mcp.tool()
def describe_layer(layer: str) -> dict:
    """Show a layer's columns and the most common values of its text columns (use these values in filters)."""
    t = _layer(layer)
    cols = _columns(t)
    values = {}
    for c, typ in cols.items():
        if typ in ("text", "character varying"):
            rows = _q(sql.SQL("SELECT {c} AS v, count(*) AS n FROM public.{t} WHERE {c} IS NOT NULL "
                              "GROUP BY 1 ORDER BY 2 DESC LIMIT 15").format(c=sql.Identifier(c), t=sql.Identifier(t)))
            values[c] = rows
    ext = _q(sql.SQL("SELECT count(*) AS features, "
                     "ST_AsText(ST_Transform(ST_SetSRID(ST_Extent(geom),{s}),4326)) AS extent_wgs84 "
                     "FROM public.{t}").format(s=sql.Literal(SRID), t=sql.Identifier(t)))[0]
    return {"layer": t, "columns": cols, "common_values": values, **ext, "sources": _source(t)}


@mcp.tool()
def search_places(text: str, layer: str | None = None, limit: int = 10) -> dict:
    """Find features whose name contains `text` (Arabic or English), e.g. 'النجاح', 'Rafidia hospital'.
    Returns their coordinates so they can be used in the other tools. Searches all layers with a name column unless `layer` is given."""
    tables = [_layer(layer)] if layer else list(_catalogue())
    hits = []
    for t in tables:
        cols = [c for c in _columns(t) if c in ("name", "name_ar", "landuse_arabic", "communityname_arabic")]
        if not cols:
            continue
        cond = sql.SQL(" OR ").join(sql.SQL("{} ILIKE %s").format(sql.Identifier("t", c)) for c in cols)
        rows = _q(sql.SQL("SELECT {a}, {ll} FROM public.{t} t WHERE {cond} LIMIT %s").format(
            a=_attr_list(t), ll=LONLAT, t=sql.Identifier(t), cond=cond),
            [f"%{text}%"] * len(cols) + [min(limit, MAX_ROWS)])
        for r in rows:
            r["layer"] = t
        hits += rows
    return {"query": text, "matches": hits[:limit], "count": len(hits[:limit]),
            "sources": _source(*{h["layer"] for h in hits[:limit]})}


@mcp.tool()
def land_use_at_point(lon: float, lat: float) -> dict:
    """What the approved master plan allows at a location: land-use zone, plan reference/year,
    zone area in dunams, whether the point is inside Nablus, and its local council (if loaded)."""
    rows = _q(sql.SQL("SELECT {a}, round(ST_Area(t.geom)::numeric) AS zone_area_m2, "
                      "round((ST_Area(t.geom)/1000)::numeric,2) AS zone_area_dunum "
                      "FROM public.landuse t WHERE ST_Intersects(t.geom, {pt})").format(
        a=_attr_list("landuse"), pt=PT), (lon, lat))
    note = None
    if not rows:
        note = "No approved master-plan zone covers this point (outside the Nablus plan, or not zoned)."
    elif len(rows) > 1:
        note = "More than one zone covers this point (overlapping plans) - treat the answer as uncertain."
    return {"point": {"lon": lon, "lat": lat}, "zones": rows, "note": note,
            **_locality(lon, lat), "units": "m2 / dunam (1 dunam = 1000 m2)",
            "sources": _source("landuse", "nablus_boundary", "lgus")}


@mcp.tool()
def nearest_feature(layer: str, lon: float, lat: float, n: int = 3,
                    filters: dict | None = None) -> dict:
    """The n nearest features of a layer to a location, with straight-line distance in metres.
    Example: layer='osm_schools', filters={'amenity': 'school'}; layer='osm_roads', filters={'highway': ['primary','secondary']}."""
    t = _layer(layer)
    where, params = _filters(t, filters)
    rows = _q(sql.SQL("SELECT {a}, {ll}, round(ST_Distance(t.geom, {pt})::numeric,1) AS distance_m "
                      "FROM public.{t} t WHERE TRUE {w} ORDER BY t.geom <-> {pt} LIMIT %s").format(
        a=_attr_list(t), ll=LONLAT, pt=PT, t=sql.Identifier(t), w=where),
        [lon, lat] + params + [lon, lat, max(1, min(n, MAX_ROWS))])
    return {"from": {"lon": lon, "lat": lat}, "layer": t, "results": rows,
            "units": "metres, straight line (not along roads)", "sources": _source(t)}


@mcp.tool()
def features_within_distance(layer: str, lon: float, lat: float, radius_m: float,
                             filters: dict | None = None, limit: int = 20) -> dict:
    """Count and list features of a layer within radius_m metres of a location (nearest first)."""
    t = _layer(layer)
    where, params = _filters(t, filters)
    base = sql.SQL("FROM public.{t} t WHERE ST_DWithin(t.geom, {pt}, %s) {w}").format(
        t=sql.Identifier(t), pt=PT, w=where)
    total = _q(sql.SQL("SELECT count(*) AS n ") + base, [lon, lat, radius_m] + params)[0]["n"]
    rows = _q(sql.SQL("SELECT {a}, {ll}, round(ST_Distance(t.geom, {pt})::numeric,1) AS distance_m ").format(
        a=_attr_list(t), ll=LONLAT, pt=PT) + base + sql.SQL(" ORDER BY distance_m LIMIT %s"),
        [lon, lat, lon, lat, radius_m] + params + [min(limit, MAX_ROWS)])
    rows.sort(key=lambda r: r["distance_m"])
    return {"from": {"lon": lon, "lat": lat}, "radius_m": radius_m, "layer": t, "count": total,
            "shown": len(rows), "results": rows, "sources": _source(t)}


@mcp.tool()
def aggregate_by(layer: str, group_field: str, filters: dict | None = None,
                 lon: float | None = None, lat: float | None = None, radius_m: float | None = None) -> dict:
    """Group a layer by a column and return count, total area (m2, dunams, % of total) or length (km).
    Optionally only inside a circle (lon, lat, radius_m), clipped to the circle.
    Example: layer='landuse', group_field='landuse_arabic' -> land-use mix of Nablus."""
    t = _layer(layer)
    if group_field not in _columns(t):
        raise ValueError(f"Column '{group_field}' not in {t}. Columns: {', '.join(_columns(t))}")
    where, params = _filters(t, filters)
    geom = sql.SQL("t.geom")
    gparams = []
    if None not in (lon, lat, radius_m):
        geom = sql.SQL("ST_Intersection(t.geom, ST_Buffer({pt}, %s))").format(pt=PT)
        gparams = [lon, lat, radius_m]
        where = sql.SQL(" AND ST_DWithin(t.geom, {pt}, %s)").format(pt=PT) + where
        params = [lon, lat, radius_m] + params
    rows = _q(sql.SQL(
        "WITH g AS (SELECT {f} AS grp, {geom} AS gm FROM public.{t} t WHERE TRUE {w}) "
        "SELECT grp, count(*) AS count, "
        "round(sum(ST_Area(gm))::numeric) AS area_m2, round((sum(ST_Area(gm))/1000)::numeric,1) AS area_dunum, "
        "round((sum(ST_Length(gm))/1000)::numeric,2) AS length_km "
        "FROM g GROUP BY grp ORDER BY area_m2 DESC NULLS LAST, count DESC").format(
        f=sql.Identifier("t", group_field), geom=geom, t=sql.Identifier(t), w=where), gparams + params)
    tot = sum(r["area_m2"] or 0 for r in rows)
    for r in rows:
        r["share_pct"] = round(100 * (r["area_m2"] or 0) / tot, 1) if tot else None
        for k in ("area_m2", "area_dunum", "length_km", "share_pct"):
            if not r[k]:
                r.pop(k)
    return {"layer": t, "group_field": group_field, "groups": rows,
            "area_filter": None if radius_m is None else {"lon": lon, "lat": lat, "radius_m": radius_m},
            "units": "count; m2; dunam; km; % of total area", "sources": _source(t)}


@mcp.tool()
def violation_risks(risk: str | None = None, min_score: float = 0, limit: int = 20) -> dict:
    """New/changed buildings detected between 2022 and 2026 (pilot area) with violation risk.
    risk: 'Red', 'Yellow' or 'Green'. Returns score 0-100, zone, reasons (EN/AR) and location."""
    t = _layer("violation_risk_2022_2026")
    cols = _columns(t)
    keep = [c for c in ("building_id", "change_type", "risk", "risk_score", "zone", "restricted_zone",
                        "area_m2", "dist_approved_road_m", "reason_en", "reason_ar") if c in cols]
    params, w = [min_score], sql.SQL("t.risk_score >= %s AND t.risk <> '-'")
    if risk:
        w += sql.SQL(" AND t.risk = %s")
        params.append(risk)
    rows = _q(sql.SQL("SELECT {a}, {ll} FROM public.{t} t WHERE {w} ORDER BY t.risk_score DESC LIMIT %s").format(
        a=sql.SQL(", ").join(sql.Identifier("t", c) for c in keep), ll=LONLAT, t=sql.Identifier(t), w=w),
        params + [min(limit, MAX_ROWS)])
    summary = _q(sql.SQL("SELECT risk, change_type, count(*) AS n FROM public.{t} "
                         "WHERE risk <> '-' GROUP BY 1,2 ORDER BY 1,2").format(t=sql.Identifier(t)))
    return {"summary": summary, "results": rows,
            "note": "Detection is from satellite imagery; Red = likely conflict with the approved plan, needs field check.",
            "sources": _source(t, "landuse")}


@mcp.tool()
def feature_geometry(layer: str, lon: float, lat: float, max_distance_m: float = 50) -> dict:
    """GeoJSON geometry (WGS84) and attributes of the feature of `layer` nearest to a location, for drawing on a map."""
    t = _layer(layer)
    rows = _q(sql.SQL("SELECT {a}, round(ST_Distance(t.geom,{pt})::numeric,1) AS distance_m, "
                      "ST_AsGeoJSON(ST_Transform(t.geom,4326),6)::json AS geometry "
                      "FROM public.{t} t WHERE ST_DWithin(t.geom,{pt},%s) ORDER BY t.geom <-> {pt} LIMIT 1").format(
        a=_attr_list(t), pt=PT, t=sql.Identifier(t)), [lon, lat, lon, lat, max_distance_m, lon, lat])
    return {"layer": t, "feature": rows[0] if rows else None, "sources": _source(t)}


@mcp.tool()
def search_regulations(query: str, k: int = 5, source: str | None = None) -> dict:
    """Search Palestinian planning laws (RAG) and return the most relevant articles with citations.
    Covers: Building and Planning Regulation No. 6 of 2011 + its annexed tables (setbacks, building ratio,
    floors, plot sizes, fees per zone) + its 2020 amendment; Planning Law No. 79 of 1966; Regulation No. 1 of 2016
    for land outside master plans + 2018 amendment; Local Authorities Law No. 1 of 1997; and any Nablus plan
    documents added by the user. Use it for every 'what does the law/regulation say' question (setbacks,
    heights, building ratio, permits, violations, fees, zone definitions). Ask in Arabic for best results.
    Quote the article number and law name from 'citation' in the answer; an amendment overrides the original."""
    try:
        from search import search as _rag_search
    except Exception as e:
        return {"error": f"RAG module not available: {e}"}
    try:
        out = _rag_search(query, k=k, source=source)
    except FileNotFoundError as e:
        return {"error": str(e)}
    for r in out["results"]:
        r["text"] = r["text"][:1500]
    out["note"] = "Answer only from these texts; if they do not contain the answer, say so."
    return out


# ----------------------------------------------------------------------------- main
def _selftest():
    lon, lat = 35.2215, 32.2280          # near An-Najah new campus, inside the pilot box
    tests = [
        ("list_layers", lambda: {"n_layers": len(list_layers()["layers"])}),
        ("describe_layer(osm_schools)", lambda: {k: v for k, v in describe_layer("osm_schools").items() if k in ("features", "columns")}),
        ("search_places('النجاح')", lambda: [(m["layer"], m.get("name"), m["lon"], m["lat"]) for m in search_places("النجاح", limit=3)["matches"]]),
        ("land_use_at_point", lambda: land_use_at_point(lon, lat)),
        ("nearest_feature(osm_health)", lambda: [(r.get("name"), r["distance_m"]) for r in nearest_feature("osm_health", lon, lat, 3)["results"]]),
        ("features_within_distance(schools,1000m)", lambda: features_within_distance("osm_schools", lon, lat, 1000)["count"]),
        ("aggregate_by(landuse) top 5", lambda: aggregate_by("landuse", "landuse_arabic")["groups"][:5]),
        ("violation_risks(Red)", lambda: violation_risks("Red")["results"]),
    ]
    ok = 0
    for name, fn in tests:
        try:
            print(f"\n== {name}\n", json.dumps(fn(), ensure_ascii=False, indent=1, default=str)[:1500])
            ok += 1
        except Exception as e:
            print(f"\n== {name}\n   FAILED: {type(e).__name__}: {e}")
    print(f"\n{ok}/{len(tests)} tests passed")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
    else:
        mcp.run()
