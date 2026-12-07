# Download the Nablus municipal boundary (GeoMOLG Communities_06, layer 2 "LGUs")
# Run in the QGIS Python console:
# exec(open(QgsProject.instance().homePath() + "/src/get_nablus_boundary.py", encoding="utf-8").read())
import os
from qgis.core import (QgsVectorLayer, QgsProject, QgsVectorFileWriter,
                       QgsCoordinateReferenceSystem, QgsCoordinateTransformContext)

import os
from qgis.core import QgsProject
# Repo folder = the folder of nablus_violations.qgz (open that project first)
ROOT = QgsProject.instance().homePath() or os.getcwd()
OUT = os.path.join(ROOT, "data", "raw", "vectors", "nablus_boundary.gpkg")
URL = "https://orthophotos.geomolg.ps/adaptor/rest/services/Communities_06/MapServer/2"
NAME = "نابلس"

src = QgsVectorLayer(f"crs='EPSG:28191' url='{URL}'", "LGUs", "arcgisfeatureserver")
if not src.isValid():
    raise Exception("Could not open the GeoMOLG LGUs layer - check the internet and try again")

print("Fields:", [f.name() for f in src.fields()])
print("Total LGUs:", src.featureCount())

# Find features whose text attributes equal (or, failing that, contain) the name
exact, partial = [], []
for f in src.getFeatures():
    vals = [str(v).strip() for v in f.attributes() if isinstance(v, str)]
    if NAME in vals:
        exact.append(f.id())
    elif any(NAME in v for v in vals):
        partial.append(f.id())

ids = exact or partial
print("Exact matches:", len(exact), "| partial matches:", len(partial))
for f in src.getFeatures(ids):
    print("  id", f.id(), dict(zip([x.name() for x in src.fields()], f.attributes())))
if not ids:
    raise Exception("No feature named " + NAME)

src.selectByIds(ids)
opts = QgsVectorFileWriter.SaveVectorOptions()
opts.driverName = "GPKG"
opts.layerName = "boundary"
opts.onlySelectedFeatures = True
res = QgsVectorFileWriter.writeAsVectorFormatV3(src, OUT, QgsCoordinateTransformContext(), opts)
print("Write result:", res)

lyr = QgsVectorLayer(OUT + "|layername=boundary", "nablus_boundary", "ogr")
for f in lyr.getFeatures():
    print("Saved feature area: %.2f km2" % (f.geometry().area() / 1e6))
QgsProject.instance().addMapLayer(lyr)
print("Done ->", OUT)
