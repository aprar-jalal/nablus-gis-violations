# Download from GeoMOLG (when the server is up):
#   1) local-council boundaries (LGUs) around Nablus -> official Nablus boundary + neighbours
#   2) registered neighbourhoods (quarters) inside Nablus
# Then run load_to_postgis.py again.
# exec(open(QgsProject.instance().homePath() + "/src/get_geomolg_admin.py", encoding="utf-8").read())
import os, json, urllib.request, urllib.parse
from qgis.core import (QgsVectorLayer, QgsVectorFileWriter, QgsProject, QgsCoordinateReferenceSystem,
                       QgsCoordinateTransform)

import os
from qgis.core import QgsProject
# Repo folder = the folder of nablus_violations.qgz (open that project first)
ROOT = QgsProject.instance().homePath() or os.getcwd()
V = os.path.join(ROOT, "data", "raw", "vectors")
BASE = "https://orthophotos.geomolg.ps/adaptor/rest/services"
NAME = "نابلس"

def get(url, **params):
    if params: url += "?" + urllib.parse.urlencode(params)
    raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "QGIS"}), timeout=120).read().decode("utf-8", "replace")
    if raw.lstrip().startswith("<"):
        raise Exception("GeoMOLG is still down (returned an HTML error page). Try again later.")
    return json.loads(raw)

# Search area = our interim plan boundary, as a WGS84 envelope with a margin
bl = QgsVectorLayer(os.path.join(V, "nablus_plan_boundary_v2.gpkg") + "|layername=boundary", "b", "ogr")
r = QgsCoordinateTransform(bl.crs(), QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance()).transformBoundingBox(bl.extent())
env = "%f,%f,%f,%f" % (r.xMinimum() - 0.01, r.yMinimum() - 0.01, r.xMaximum() + 0.01, r.yMaximum() + 0.01)

def query(layer_url):
    feats, offset = [], 0
    while True:
        d = get(layer_url + "/query", where="1=1", geometry=env, geometryType="esriGeometryEnvelope",
                inSR=4326, spatialRel="esriSpatialRelIntersects", outFields="*", outSR=4326,
                resultOffset=offset, resultRecordCount=1000, f="geojson")
        feats += d.get("features", [])
        if not d.get("exceededTransferLimit") and not d.get("properties", {}).get("exceededTransferLimit"):
            return feats
        offset += 1000

def save(feats, out, layer):
    tmp = os.path.join(V, "_tmp_%s.geojson" % layer)
    json.dump({"type": "FeatureCollection", "features": feats}, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
    src = QgsVectorLayer(tmp, layer, "ogr")
    o = QgsVectorFileWriter.SaveVectorOptions()
    o.driverName, o.layerName = "GPKG", layer
    o.ct = QgsCoordinateTransform(src.crs(), QgsCoordinateReferenceSystem("EPSG:28191"), QgsProject.instance())
    res = QgsVectorFileWriter.writeAsVectorFormatV3(src, out, QgsProject.instance().transformContext(), o)
    del src
    try: os.remove(tmp)
    except Exception: pass
    print("  saved %d -> %s (%s)" % (len(feats), os.path.basename(out), "ok" if res[0] == 0 else res))

# ---------- 1) LGU boundaries ----------
print("1) Local councils (Communities_06 / LGUs)")
svc = get(BASE + "/Communities_06/MapServer", f="json")
lgu_id = next((l["id"] for l in svc["layers"] if "LGU" in l["name"] or "الهيئات" in l["name"]), 2)
lgus = query(BASE + "/Communities_06/MapServer/%d" % lgu_id)
print("  councils in/around Nablus:", len(lgus))
for f in lgus:
    print("   -", {k: v for k, v in f["properties"].items() if isinstance(v, str)})
save(lgus, os.path.join(V, "lgus_nablus_area.gpkg"), "lgus")
nab = [f for f in lgus if any(isinstance(v, str) and v.strip() == NAME for v in f["properties"].values())]
if len(nab) == 1:
    save(nab, os.path.join(V, "nablus_boundary.gpkg"), "boundary")
else:
    print("  !! found %d features named %s - send me the list above" % (len(nab), NAME))

# ---------- 2) Neighbourhoods ----------
print("2) Registered neighbourhoods")
cat = get(BASE, f="json")
cands = [s["name"] for s in cat.get("services", []) if "quarter" in s["name"].lower() or "neigh" in s["name"].lower()]
print("  candidate services:", cands)
for sname in cands:
    stype = next(s["type"] for s in cat["services"] if s["name"] == sname)
    info = get("%s/%s/%s" % (BASE, sname, stype), f="json")
    for l in info.get("layers", []):
        if l.get("subLayerIds"): continue
        feats = query("%s/%s/%s/%d" % (BASE, sname, stype, l["id"]))
        print("  %s / %s: %d features" % (sname, l["name"], len(feats)))
        if feats:
            save(feats, os.path.join(V, "nablus_quarters.gpkg"), "quarters")
            break
print("Done. Next: run load_to_postgis.py again.")
