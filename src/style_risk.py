# Style the risk result in QGIS with 3 colors: Red / Yellow / Green (unchanged = transparent).
# Run from the QGIS Python Console with ONE line:
#   exec(open(QgsProject.instance().homePath() + "/src/style_risk.py", encoding="utf-8").read())

from qgis.PyQt.QtGui import QColor
from qgis.core import (QgsProject, QgsVectorLayer, QgsFillSymbol,
                       QgsRendererCategory, QgsCategorizedSymbolRenderer)
from qgis.utils import iface

import os
from qgis.core import QgsProject
# Repo folder = the folder of nablus_violations.qgz (open that project first)
PROJECT = QgsProject.instance().homePath() or os.getcwd()
RISK = PROJECT + r"\data\processed\risk_v5_2022_2026.gpkg"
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

# risk layer: 3 colors
lyr = QgsVectorLayer(RISK, "Risk 2022-2026", "ogr")
if not lyr.isValid():
    raise Exception("Could not load " + RISK)

styles = [
    ("Red",    "#d62828", "Red - clear conflict"),
    ("Yellow", "#fcbf49", "Yellow - needs review"),
    ("Green",  "#2a9d8f", "Green - low risk"),
    ("-",      "#00000000", "Unchanged (not assessed)"),
]
cats = []
for value, color, label in styles:
    sym = QgsFillSymbol.createSimple({"color": color, "outline_color": "#222222", "outline_width": "0.4"})
    if value == "Red":
        sym.symbolLayer(0).setStrokeColor(QColor("#ffffff"))
        sym.symbolLayer(0).setStrokeWidth(1.0)
    cats.append(QgsRendererCategory(value, sym, label))

lyr.setRenderer(QgsCategorizedSymbolRenderer("risk", cats))
project.addMapLayer(lyr)
lyr.saveStyleToDatabase("default", "Risk 3 colors", True, "")
iface.mapCanvas().setExtent(lyr.extent())
iface.mapCanvas().refresh()

counts = {}
for f in lyr.getFeatures():
    counts[f["risk"]] = counts.get(f["risk"], 0) + 1
print("Counts:", counts)

# show the risk score (%) as a label on buildings with score >= 20
from qgis.core import QgsPalLayerSettings, QgsVectorLayerSimpleLabeling, QgsTextFormat, QgsTextBufferSettings
lab = QgsPalLayerSettings()
lab.isExpression = True
lab.fieldName = "CASE WHEN \"risk_score\" >= 20 THEN '#' || \"building_id\" || '  ' || \"risk_score\" || '%' END"
fmt = QgsTextFormat(); fmt.setSize(9); fmt.setColor(QColor("#000000"))
buf = QgsTextBufferSettings(); buf.setEnabled(True); buf.setSize(1); buf.setColor(QColor("#ffffff")); fmt.setBuffer(buf)
lab.setFormat(fmt)
lyr.setLabeling(QgsVectorLayerSimpleLabeling(lab)); lyr.setLabelsEnabled(True); lyr.triggerRepaint()
print("Highest scores:", sorted([(f["risk_score"], f["building_id"]) for f in lyr.getFeatures() if f["risk_score"]], reverse=True)[:8])
