# Style the risk result in QGIS: new buildings by risk, uncertain buildings by group.
# Run from the QGIS Python Console with ONE line:
#   exec(open(QgsProject.instance().homePath() + "/src/style_risk_groups.py", encoding="utf-8").read())

from qgis.PyQt.QtGui import QColor
from qgis.core import (QgsProject, QgsVectorLayer, QgsFillSymbol,
                       QgsRendererCategory, QgsCategorizedSymbolRenderer)
from qgis.utils import iface

import os
from qgis.core import QgsProject
# Repo folder = the folder of nablus_violations.qgz (open that project first)
PROJECT = QgsProject.instance().homePath() or os.getcwd()
RISK = PROJECT + r"\data\processed\risk_v3_2022_2026.gpkg"
PLAN = PROJECT + r"\data\raw\vectors\master_plan_area.gpkg"

project = QgsProject.instance()

# remove old copies so there are no duplicates
for name in ["Risk 2022-2026", "Risk + uncertain groups", "risk_2022_2026 — risk",
             "master_plan_area", "Master plan (study area)"]:
    for old in project.mapLayersByName(name):
        project.removeMapLayer(old.id())

# master plan: white outlines only
plan = QgsVectorLayer(PLAN, "Master plan (study area)", "ogr")
if plan.isValid():
    plan.renderer().setSymbol(QgsFillSymbol.createSimple(
        {"style": "no", "outline_color": "#ffffff", "outline_width": "0.4"}))
    plan.setOpacity(0.6)
    project.addMapLayer(plan)

# risk layer: one color per class
lyr = QgsVectorLayer(RISK, "Risk + uncertain groups", "ogr")
if not lyr.isValid():
    raise Exception("Could not load " + RISK)

expr = "CASE WHEN \"change_type\" = 'uncertain' THEN \"uncertain_group\" ELSE \"risk\" END"
styles = [
    ("Red",           "#d62828", "NEW - Red: clear conflict"),
    ("Yellow",        "#f77f00", "NEW - Yellow: setback check"),
    ("Green",         "#2a9d8f", "NEW - Green: permitted"),
    ("partly_built",  "#9b5de5", "Uncertain - partly built (possible extension)"),
    ("shadow",        "#3a3a3a", "Uncertain - in shadow"),
    ("still_natural", "#90be6d", "Uncertain - still natural ground"),
    ("pool",          "#00b4d8", "Uncertain - pool"),
    ("built_before",  "#bdbdbd", "Uncertain - built before (probably old)"),
    ("-",             "#00000000", "Unchanged"),
]
cats = []
for value, color, label in styles:
    sym = QgsFillSymbol.createSimple({"color": color, "outline_color": "#111111", "outline_width": "0.3"})
    if value == "Red":
        sym.symbolLayer(0).setStrokeColor(QColor("#ffffff"))
        sym.symbolLayer(0).setStrokeWidth(1.0)
    cats.append(QgsRendererCategory(value, sym, label))

lyr.setRenderer(QgsCategorizedSymbolRenderer(expr, cats))
project.addMapLayer(lyr)
lyr.saveStyleToDatabase("default", "Risk + uncertain groups", True, "")
iface.mapCanvas().setExtent(lyr.extent())
iface.mapCanvas().refresh()

counts = {}
for f in lyr.getFeatures():
    k = f["uncertain_group"] if f["change_type"] == "uncertain" else f["risk"]
    counts[k] = counts.get(k, 0) + 1
print("Counts:", counts)
