# Load all Phase-1 layers into PostGIS (database palestine_gis) and build the layer catalogue.
# Uses the QGIS connection named "palestine_gis" (Browser > PostgreSQL), so no password is typed here.
# Run in the QGIS Python console:
# exec(open(QgsProject.instance().homePath() + "/src/load_to_postgis.py", encoding="utf-8").read())
import os, datetime, processing
from qgis.core import QgsVectorLayer, QgsProviderRegistry, QgsWkbTypes

import os
from qgis.core import QgsProject
# Repo folder = the folder of nablus_violations.qgz (open that project first)
ROOT = QgsProject.instance().homePath() or os.getcwd()
V = os.path.join(ROOT, "data", "raw", "vectors")
P = os.path.join(ROOT, "data", "processed")
CONN = "palestine_gis"
SCHEMA = "public"
OSM = ("OpenStreetMap via Overpass API", "https://www.openstreetmap.org", "(c) OpenStreetMap contributors, ODbL 1.0")
MOLG = ("GeoMOLG - Ministry of Local Government", "https://orthophotos.geomolg.ps/adaptor/rest/services/UrbanMasterPlans_Approved_03/MapServer/1",
        "Public GeoMOLG portal - cite the Ministry of Local Government")

# table, file|layer, title_en, title_ar, (source, url, license), data_date, notes
LAYERS = [
 ("nablus_boundary", os.path.join(V, "nablus_plan_boundary_v2.gpkg") + "|layername=boundary",
  "Nablus planning boundary (interim)", "حدود مخطط نابلس (مؤقت)", MOLG, "2013",
  "Dissolved from master plan N019; replace with the official LGU boundary when GeoMOLG is back online"),
 ("lgus", os.path.join(V, "lgus_nablus_area.gpkg") + "|layername=lgus",
  "Local government units (councils) in and around Nablus", "الهيئات المحلية في نابلس ومحيطها",
  ("GeoMOLG - Ministry of Local Government", "https://orthophotos.geomolg.ps/adaptor/rest/services/Communities_06/MapServer", "Public GeoMOLG portal"),
  None, "Used to tell which locality a point belongs to"),
 ("neighbourhoods", os.path.join(V, "nablus_quarters.gpkg") + "|layername=quarters",
  "Registered neighbourhoods (quarters) - Nablus", "أحياء التسوية - نابلس",
  ("GeoMOLG - Ministry of Local Government", "https://orthophotos.geomolg.ps/adaptor/rest/services", "Public GeoMOLG portal"),
  None, "For aggregating results by neighbourhood"),
 ("landuse", os.path.join(V, "nablus_landuse.gpkg") + "|layername=landuse",
  "Approved master plan land use - Nablus", "استعمالات الأراضي في المخطط الهيكلي المصادق - نابلس", MOLG, "2013",
  "Plan N019 approved 2013; 3,002 zones; fields LandUse_Arabic, area_m2, area_dunum"),
 ("osm_roads", os.path.join(V, "nablus_osm.gpkg") + "|layername=roads",
  "Roads (OSM)", "الطرق", OSM, None, "Lines clipped to boundary; highway = road class; length_m"),
 ("osm_buildings", os.path.join(V, "nablus_osm.gpkg") + "|layername=buildings",
  "Building footprints (OSM)", "المباني", OSM, None, "INCOMPLETE coverage in Nablus - do not use for building counts"),
 ("osm_schools", os.path.join(V, "nablus_osm.gpkg") + "|layername=schools",
  "Schools and education (OSM)", "المدارس والتعليم", OSM, None, "Points (polygons converted to centroids)"),
 ("osm_health", os.path.join(V, "nablus_osm.gpkg") + "|layername=health",
  "Health facilities (OSM)", "المرافق الصحية", OSM, None, "Hospitals, clinics, doctors, pharmacies"),
 ("osm_parks", os.path.join(V, "nablus_osm.gpkg") + "|layername=parks",
  "Parks and open space (OSM)", "الحدائق والمساحات المفتوحة", OSM, None, "Parks, gardens, playgrounds, pitches; area_m2"),
 ("violation_risk_2022_2026", os.path.join(P, "risk_v5_2022_2026.gpkg") + "|layername=risk_v5",
  "Detected building change and violation risk 2022-2026 (pilot area)", "التغيرات العمرانية ونسبة خطورة المخالفة 2022-2026",
  ("Project analysis: Esri Wayback imagery + geoai + verification + master plan rules", "", "Project output"),
  "2026", "Pilot study box only; risk_score 0-100, risk Red/Yellow/Green"),
]

OFFICIAL = os.path.join(V, "nablus_boundary.gpkg")
if os.path.exists(OFFICIAL):
    LAYERS[0] = ("nablus_boundary", OFFICIAL + "|layername=boundary", "Nablus municipal boundary (official LGU)",
                 "حدود بلدية نابلس (رسمية)", ("GeoMOLG - Ministry of Local Government",
                 "https://orthophotos.geomolg.ps/adaptor/rest/services/Communities_06/MapServer", "Public GeoMOLG portal"),
                 None, "Official LGU boundary")
conn = QgsProviderRegistry.instance().providerMetadata("postgres").createConnection(CONN)
rows = []
for table, path, ten, tar, (src, url, lic), date, notes in LAYERS:
    lyr = QgsVectorLayer(path, table, "ogr")
    if not lyr.isValid():
        print("SKIP (cannot open):", path); continue
    if date is None and "osm_date" in lyr.fields().names():
        f = next(lyr.getFeatures(), None)
        date = (f["osm_date"] or "")[:10] if f else None
    if lyr.geometryType() != QgsWkbTypes.PointGeometry:   # mixed single/multi parts -> all Multi
        lyr = processing.run("native:promotetomulti", {"INPUT": lyr, "OUTPUT": "memory:" + table})["OUTPUT"]
    processing.run("native:importintopostgis", {
        "INPUT": lyr, "DATABASE": CONN, "SCHEMA": SCHEMA, "TABLENAME": table,
        "PRIMARY_KEY": "id", "GEOMETRY_COLUMN": "geom", "ENCODING": "UTF-8",
        "OVERWRITE": True, "CREATEINDEX": True, "LOWERCASE_NAMES": True,
        "DROP_STRING_LENGTH": True, "FORCE_SINGLEPART": False})
    n = conn.executeSql(f'SELECT count(*), max(ST_SRID(geom)), max(GeometryType(geom)) FROM {SCHEMA}."{table}"')[0]
    print("%-26s %6s rows  SRID %s  %s" % (table, n[0], n[1], n[2]))
    rows.append((table, ten, tar, n[2], n[1], n[0], src, url, date, lic, notes))

conn.executeSql(f"""
DROP TABLE IF EXISTS {SCHEMA}.layer_catalogue;
CREATE TABLE {SCHEMA}.layer_catalogue (
  table_name text PRIMARY KEY, title_en text, title_ar text, geom_type text, srid int,
  feature_count int, source text, source_url text, data_date text, license text,
  notes text, loaded_at timestamp DEFAULT now());""")
q = lambda v: "NULL" if v is None else "'" + str(v).replace("'", "''") + "'"
for r in rows:
    conn.executeSql(f"INSERT INTO {SCHEMA}.layer_catalogue (table_name,title_en,title_ar,geom_type,srid,feature_count,source,source_url,data_date,license,notes) VALUES ({','.join(q(v) for v in r)})")
print("\nlayer_catalogue:")
for r in conn.executeSql(f"SELECT table_name, feature_count, srid, data_date FROM {SCHEMA}.layer_catalogue ORDER BY table_name"):
    print("  ", r)
print("Done. Refresh Browser > PostgreSQL > palestine_gis > public to see the tables.")
