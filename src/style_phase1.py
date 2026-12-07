# Style the PostGIS layers and order the layer panel.
# exec(open(QgsProject.instance().homePath() + "/src/style_phase1.py", encoding="utf-8").read())
from qgis.PyQt.QtGui import QColor
from qgis.core import (QgsProject, QgsFillSymbol, QgsLineSymbol, QgsMarkerSymbol,
                       QgsCategorizedSymbolRenderer, QgsRendererCategory,
                       QgsRuleBasedRenderer, QgsSingleSymbolRenderer)

prj = QgsProject.instance()
def lyr(name):
    l = prj.mapLayersByName(name)
    return l[0] if l else None

# 1. Boundary: outline only
b = lyr("nablus_boundary")
if b:
    b.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple(
        {"style": "no", "outline_color": "#7a0019", "outline_width": "0.9", "outline_style": "dash"})))

# 2. Land use: one colour per use, by keyword
RULES = [  # (keyword, colour) - first match wins
    ("شارع", "#bdbdbd"), ("طريق", "#d9d9d9"), ("مواقف", "#9e9e9e"),
    ("تجاري", "#e31a1c"), ("مركز", "#e31a1c"),
    ("صناع", "#8e44ad"), ("حرف", "#b07cc6"),
    ("زراع", "#b8e186"), ("حديقة", "#33a02c"), ("خضراء", "#33a02c"), ("ملاعب", "#66bd63"),
    ("مباني عامة", "#1f78b4"), ("دولة", "#a6cee3"), ("مقابر", "#636363"),
    ("أثار", "#8c510a"), ("اثار", "#8c510a"), ("البلدة القديمة", "#bf812d"),
    ("واد", "#4dd0e1"), ("مخيم", "#f4a6c6"), ("فنادق", "#fb9a99"), ("سياح", "#fb9a99"),
    ("سكن أ", "#fdae61"), ("سكن ا", "#fdae61"), ("سكن ب", "#fee08b"),
    ("سكن ج", "#fff3b0"), ("سكن د", "#fffbe0"), ("سكن", "#fee08b"),
]
lu = lyr("landuse")
if lu:
    fld = next((f for f in lu.fields().names() if f.lower() == "landuse_arabic"), None)
    if fld is None:
        print("landuse fields:", lu.fields().names())
    else:
        idx = lu.fields().indexOf(fld)
        values = sorted(v for v in lu.uniqueValues(idx) if v)
        cats = []
        for v in values:
            col = next((c for k, c in RULES if k in v), "#f0e6d2")
            s = QgsFillSymbol.createSimple({"color": col, "outline_color": "#ffffff", "outline_width": "0.05"})
            cats.append(QgsRendererCategory(v, s, v))
        lu.setRenderer(QgsCategorizedSymbolRenderer(fld, cats))
        lu.setOpacity(0.55)
        print("landuse: %d land-use classes coloured" % len(cats))

# 3. Roads by class
r = lyr("osm_roads")
if r:
    root = QgsRuleBasedRenderer.Rule(None)
    for label, expr, col, w in [
        ("Main roads", "\"highway\" IN ('motorway','trunk','primary','primary_link','trunk_link')", "#c0392b", "1.2"),
        ("Secondary / tertiary", "\"highway\" IN ('secondary','tertiary','secondary_link','tertiary_link')", "#e67e22", "0.8"),
        ("Local streets", "\"highway\" IN ('residential','unclassified','living_street','service')", "#555555", "0.4"),
        ("Paths and other", "ELSE", "#9e9e9e", "0.25")]:
        rule = QgsRuleBasedRenderer.Rule(QgsLineSymbol.createSimple({"line_color": col, "line_width": w}),
                                         label=label, filterExp=None if expr == "ELSE" else expr)
        if expr == "ELSE": rule.setIsElse(True)
        root.appendChild(rule)
    r.setRenderer(QgsRuleBasedRenderer(root))

# 4. Points and parks
for name, props in [
    ("osm_schools", {"name": "triangle", "color": "#1f78b4", "size": "3.2", "outline_color": "white"}),
    ("osm_health",  {"name": "cross_fill", "color": "#e31a1c", "size": "3.6", "outline_color": "white"})]:
    l = lyr(name)
    if l: l.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple(props)))
p = lyr("osm_parks")
if p:
    p.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple(
        {"color": "#1a9850", "outline_color": "#00441b", "outline_width": "0.3"})))

# 5. Remove the old small-box master plan, then order the panel (top -> bottom)
for old in prj.mapLayersByName("Master plan (study area)"):
    prj.removeMapLayer(old.id())
tree = prj.layerTreeRoot()
order = ["Risk 2022-2026", "osm_schools", "osm_health", "osm_roads", "osm_parks",
         "nablus_boundary", "study_area", "landuse", "2026", "2022", "OpenStreetMap"]
for pos, name in enumerate(order):
    node = tree.findGroup(name)
    if node is None:
        ls = prj.mapLayersByName(name)
        node = tree.findLayer(ls[0].id()) if ls else None
    if node is None:
        continue
    clone = node.clone()
    tree.insertChildNode(pos, clone)
    node.parent().removeChildNode(node)

for l in prj.mapLayers().values():
    l.triggerRepaint()
iface.layerTreeView().refreshLayerSymbology(lu.id()) if lu else None
print("Styled and ordered. Save with Ctrl+S.")
