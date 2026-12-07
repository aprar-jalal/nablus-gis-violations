# Download OpenStreetMap data for Nablus (roads, buildings, schools, health, parks)
# and save it to data/raw/vectors/nablus_osm.gpkg in EPSG:28191, clipped to the boundary.
# Run in the QGIS Python console:
# exec(open(QgsProject.instance().homePath() + "/src/get_nablus_osm.py", encoding="utf-8").read())
import os, json, urllib.request, urllib.parse, datetime
from qgis.PyQt.QtCore import QVariant
from qgis.core import (QgsVectorLayer, QgsProject, QgsField, QgsFeature, QgsGeometry,
                       QgsPointXY, QgsCoordinateReferenceSystem, QgsCoordinateTransform,
                       QgsVectorFileWriter)

import os
from qgis.core import QgsProject
# Repo folder = the folder of nablus_violations.qgz (open that project first)
ROOT = QgsProject.instance().homePath() or os.getcwd()
VEC = os.path.join(ROOT, "data", "raw", "vectors")
BOUNDARY = os.path.join(VEC, "nablus_boundary.gpkg")
if not os.path.exists(BOUNDARY):
    BOUNDARY = os.path.join(VEC, "nablus_plan_boundary_v2.gpkg")
OUT = os.path.join(VEC, "nablus_osm.gpkg")
SERVERS = ["https://overpass-api.de/api/interpreter",
           "https://overpass.private.coffee/api/interpreter",
           "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
           "https://overpass.kumi.systems/api/interpreter"]

wgs = QgsCoordinateReferenceSystem("EPSG:4326")
pal = QgsCoordinateReferenceSystem("EPSG:28191")
to_pal = QgsCoordinateTransform(wgs, pal, QgsProject.instance())

bl = QgsVectorLayer(BOUNDARY + "|layername=boundary", "b", "ogr")
bgeom = QgsGeometry.unaryUnion([f.geometry() for f in bl.getFeatures()])
bwgs = QgsGeometry(bgeom); bwgs.transform(QgsCoordinateTransform(bl.crs(), wgs, QgsProject.instance()))
r = bwgs.boundingBox()
bb = "%f,%f,%f,%f" % (r.yMinimum(), r.xMinimum(), r.yMaximum(), r.xMaximum())
print("Boundary:", os.path.basename(BOUNDARY), "| bbox", bb)

PARTS = {
  "roads":     'way["highway"]({bb});',
  "buildings": 'way["building"]({bb});',
  "pois":      'nwr["amenity"~"^(school|kindergarten|college|university|hospital|clinic|doctors|pharmacy|health_post|dentist)$"]({bb}); nwr["healthcare"]({bb}); nwr["leisure"~"^(park|playground|garden|pitch|sports_centre)$"]({bb});',
}
import time
els, seen, osm_date = [], set(), None
for part, body in PARTS.items():
    q = "[out:json][timeout:180];(" + body.format(bb=bb) + ");out tags geom;"
    data = None
    for attempt in range(2):
        for s in SERVERS:
            try:
                print("[%s] %s (try %d) ..." % (part, s.split("/")[2], attempt + 1))
                req = urllib.request.Request(s, data=urllib.parse.urlencode({"data": q}).encode(),
                                             headers={"User-Agent": "nablus-grad-project (QGIS)"})
                raw = urllib.request.urlopen(req, timeout=300).read().decode("utf-8", "replace")
                try:
                    data = json.loads(raw)
                except ValueError:
                    print("   not JSON:", raw[:150].replace("\n", " "))
                    continue
                if data.get("remark"):
                    print("   server remark:", data["remark"][:150])
                break
            except Exception as e:
                print("   failed:", e)
        if data is not None:
            break
        print("   all servers busy, waiting 20 s ...")
        time.sleep(20)
    if data is None:
        raise Exception("Overpass failed for part '%s' - try again later" % part)
    osm_date = osm_date or data.get("osm3s", {}).get("timestamp_osm_base")
    n = 0
    for el in data["elements"]:
        key = (el["type"], el["id"])
        if key not in seen:
            seen.add(key); els.append(el); n += 1
    print("   ok:", n, "elements")
osm_date = osm_date or str(datetime.date.today())
print("Elements received:", len(els), "| OSM data as of", osm_date)
print("Elements received:", len(els), "| OSM data as of", osm_date)

def pts(el):
    return [to_pal.transform(QgsPointXY(p["lon"], p["lat"])) for p in el.get("geometry", []) if p]

def geom_of(el, want):
    """want: 'line', 'poly' or 'point'"""
    t = el["type"]
    if t == "node":
        g = QgsGeometry.fromPointXY(to_pal.transform(QgsPointXY(el["lon"], el["lat"])))
        return g if want == "point" else None
    if t == "way":
        p = pts(el)
        if len(p) < 2:
            return None
        if want == "line":
            return QgsGeometry.fromPolylineXY(p)
        if len(p) >= 4 and p[0] == p[-1]:
            g = QgsGeometry.fromPolygonXY([p]).makeValid()
            return g.centroid() if want == "point" else g
        return None
    if t == "relation":   # use the bounds centre as a point
        b = el.get("bounds")
        if want == "point" and b:
            return QgsGeometry.fromPointXY(to_pal.transform(QgsPointXY((b["minlon"]+b["maxlon"])/2, (b["minlat"]+b["maxlat"])/2)))
    return None

HEALTH = {"hospital", "clinic", "doctors", "pharmacy", "health_post", "dentist"}
EDU = {"school", "kindergarten", "college", "university"}
LEIS = {"park", "playground", "garden", "pitch", "sports_centre"}
layers = {
    "roads":     ("LineString", ["highway", "name", "name_ar", "width", "lanes", "surface", "oneway"], "line"),
    "buildings": ("Polygon",    ["building", "name", "levels", "amenity"], "poly"),
    "schools":   ("Point",      ["amenity", "name", "name_ar", "isced_level", "operator"], "point"),
    "health":    ("Point",      ["amenity", "healthcare", "name", "name_ar", "operator"], "point"),
    "parks":     ("Polygon",    ["leisure", "name", "name_ar"], "poly"),
}
rows = {k: [] for k in layers}
for el in els:
    tg = el.get("tags", {})
    hits = []
    if el["type"] == "way" and "highway" in tg: hits.append("roads")
    if el["type"] == "way" and "building" in tg: hits.append("buildings")
    if tg.get("amenity") in EDU: hits.append("schools")
    if tg.get("amenity") in HEALTH or "healthcare" in tg: hits.append("health")
    if tg.get("leisure") in LEIS and el["type"] == "way": hits.append("parks")
    for k in hits:
        g = geom_of(el, layers[k][2])
        if g is None or g.isEmpty():
            continue
        if k == "roads":
            if not g.intersects(bgeom): continue
            g = g.intersection(bgeom)
        elif not bgeom.intersects(g.centroid()):
            continue
        vals = []
        for fld in layers[k][1]:
            key = {"name_ar": "name:ar", "levels": "building:levels"}.get(fld, fld)
            vals.append(tg.get(key))
        rows[k].append((el["type"][0] + str(el["id"]), g, vals))

first = True
for k, (gtype, flds, _) in layers.items():
    ml = QgsVectorLayer(gtype + "?crs=EPSG:28191", k, "memory")
    pr = ml.dataProvider()
    fs = [QgsField("osm_id", QVariant.String)] + [QgsField(f, QVariant.String) for f in flds]
    fs += [QgsField("osm_date", QVariant.String), QgsField("source", QVariant.String)]
    if gtype == "Polygon": fs.append(QgsField("area_m2", QVariant.Double))
    if gtype == "LineString": fs.append(QgsField("length_m", QVariant.Double))
    pr.addAttributes(fs); ml.updateFields()
    feats = []
    for oid, g, vals in rows[k]:
        f = QgsFeature(ml.fields())
        a = [oid] + vals + [osm_date, "(c) OpenStreetMap contributors, ODbL"]
        if gtype == "Polygon": a.append(round(g.area(), 1))
        if gtype == "LineString": a.append(round(g.length(), 1))
        f.setAttributes(a); f.setGeometry(g); feats.append(f)
    pr.addFeatures(feats)
    o = QgsVectorFileWriter.SaveVectorOptions()
    o.driverName = "GPKG"; o.layerName = k
    o.actionOnExistingFile = (QgsVectorFileWriter.CreateOrOverwriteFile if first
                              else QgsVectorFileWriter.CreateOrOverwriteLayer)
    res = QgsVectorFileWriter.writeAsVectorFormatV3(ml, OUT, QgsProject.instance().transformContext(), o)
    first = False
    print("%-10s %6d features  %s" % (k, len(feats), "" if res[0] == 0 else res))
    QgsProject.instance().addMapLayer(QgsVectorLayer(OUT + "|layername=" + k, "osm_" + k, "ogr"))
print("Saved ->", OUT)
