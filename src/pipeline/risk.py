"""Risk of the new / uncertain buildings of a searched area – same rules as src/risk_check.py.

The approved master plans of all West Bank communities (GeoMOLG, data/raw/vectors/master_plan.gpkg,
57k zones) are read only around the searched box (spatial index), so this works for any
Palestinian community that has an approved plan:

    Red     mostly on an approved road / public land / wadi buffer / cemetery / archaeology,
            or outside the approved plan
    Yellow  touches a restricted zone, too close to an approved road, or the change is uncertain
    Green   permitted zone (e.g. residential)
    risk_score 0-100 %  = certainty x severity x size x plan clarity

If the box has no approved plan at all, the buildings are marked "no plan" (not scored).
"""
import sys
from pathlib import Path

import geopandas as gpd
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from risk_check import assess  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PLAN = ROOT / "data" / "raw" / "vectors" / "master_plan.gpkg"
CRS = "EPSG:28191"          # Palestine Grid, metres – same as risk_check.py


def load_plan(bounds_28191, margin=100):
    """Master-plan zones that touch the box (+ margin), from the big GeoMOLG layer."""
    if not PLAN.exists():
        raise FileNotFoundError(f"Master plan file not found: {PLAN}")
    x0, y0, x1, y1 = bounds_28191
    plan = gpd.read_file(PLAN, bbox=(x0 - margin, y0 - margin, x1 + margin, y1 + margin))
    if len(plan):
        plan = plan.to_crs(CRS)
        plan["geometry"] = plan.geometry.make_valid()
    return plan


def assess_area(b: gpd.GeoDataFrame):
    """b: buildings from change.classify (any CRS). Returns (b with risk columns, info dict)."""
    g = b.to_crs(CRS).copy()
    # reprojection can leave a tiny self-touch in a footprint (GEOS "side location conflict"): repair it
    bad = ~g.geometry.is_valid
    if bad.any():
        g.loc[bad, "geometry"] = g.loc[bad, "geometry"].buffer(0)
    box = g.total_bounds if len(g) else None
    plan = load_plan(box) if box is not None else gpd.GeoDataFrame()

    out = b.copy()
    out = out.rename(columns={"reason_en": "change_reason_en", "reason_ar": "change_reason_ar"})
    if not len(plan):
        out["risk"] = ["-" if t == "unchanged" else "no plan" for t in out.change_type]
        out["risk_score"] = None
        out["reason_ar"] = "لا يوجد مخطط هيكلي مصادق لهذه المنطقة في بيانات وزارة الحكم المحلي"
        out["reason_en"] = "no approved master plan for this area in the GeoMOLG data"
        return out, {"plan": False, "communities": []}

    # risk_check.assess expects these column names for uncertain buildings
    g["uncertain_reason_en"] = g["reason_en"].where(g.change_type == "uncertain")
    g["uncertain_reason_ar"] = g["reason_ar"].where(g.change_type == "uncertain")
    recs = pd.DataFrame(assess(g.reset_index(drop=True), plan), index=out.index)
    for col in recs.columns:
        out[col] = recs[col]

    # the community the buildings are in (most buildings first); else the one with most zones in the box
    comm = out.loc[out.change_type != "unchanged", "community"].dropna().value_counts()
    if not len(comm):
        comm = out["community"].dropna().value_counts()
    if not len(comm) and "CommunityName_Arabic" in plan:
        comm = plan.groupby("CommunityName_Arabic").geometry.count().sort_values(ascending=False)
    years = plan.groupby("CommunityName_Arabic").ApprovalYear.max() if "ApprovalYear" in plan else {}
    info = {"plan": True, "zones": len(plan),
            "communities": [{"name": n, "year": (str(years.get(n)) if len(years) else None)} for n in comm.index[:3]]}
    return out, info
