"""Step 5+6 – Spatial checks and risk classification.

For every new / uncertain building from verify_change.py, checks it against
the approved master plan (GeoMOLG) and the roads, and gives it a risk level:

    Red     clear conflict: mostly on an approved road, public-building land,
            state land, wadi buffer, cemetery, park, parking, archaeology,
            or outside the master plan
    Yellow  needs review: partly on a restricted zone, too close to an approved
            road (setback), or the change itself is uncertain (never Red)
    Green   no conflict found (permitted zone, e.g. residential)

Unchanged buildings are kept with risk "-" (not assessed).

Risk score (0-100%) = certainty x severity x size x plan clarity
    certainty     how sure we are the building is new (new 0.85-1, uncertain up to 0.5)
    severity      how serious the location is (approved road / wadi / archaeology 1.0,
                  public buildings / cemetery 0.9, state land 0.8, ..., setback up to 0.5,
                  outside plan 0.6)
    size          small objects count less (56 m2 -> 0.69, >=150 m2 -> 1.0)
    plan clarity  0.8 when the same spot is also a permitted zone (overlapping plans)
Level from the score: Red >= 60, Yellow 20-59 (or a setback/touch flag on a new
building), Green < 20 (low risk).

These are POTENTIAL violations for review, not confirmed ones: confirming one
needs the permit records and the competent authority.

Run (OSGeo4W Shell, project folder):

    python src\\risk_check.py ^
        --changes data\\processed\\changes_v3_2022_2026.gpkg ^
        --plan data\\raw\\vectors\\master_plan_area.gpkg ^
        --roads data\\raw\\vectors\\roads_buffer.gpkg ^
        --out data\\processed\\risk_2022_2026.gpkg
"""
import argparse
from pathlib import Path

import geopandas as gpd
import pandas as pd

# Master-plan zones where a new private building is a conflict (Arabic name -> English)
RESTRICTED = {
    "شارع مصدق": "approved road",
    "طريق مشاه": "pedestrian path",
    "مباني عامة": "public buildings zone",
    "اراضي دولة": "state land",
    "حرم واد": "wadi buffer",
    "مقابر": "cemetery",
    "حديقة عامة": "public park",
    "مواقف عامة": "public parking",
    "منطقة أثار": "archaeological area",
}
# How serious it is to build a new private building on each restricted zone (0..1)
SEVERITY = {
    "شارع مصدق": 1.0, "حرم واد": 1.0, "منطقة أثار": 1.0,
    "مباني عامة": 0.9, "مقابر": 0.9, "اراضي دولة": 0.8,
    "طريق مشاه": 0.7, "حديقة عامة": 0.7, "مواقف عامة": 0.6,
}
# Zones where building is allowed but with special conditions -> review
SPECIAL_WORDS = ["باحكام خاصة", "البلدة القديمة", "صناعي"]


def share(geom, union):
    if union is None or union.is_empty or geom.area == 0:
        return 0.0
    return geom.intersection(union).area / geom.area


def assess(b, plan, osm_roads=None, red_share=0.2, setback=3.0):
    """Risk of every building in b (columns change_type, similarity, old_natural, area_m2,
    uncertain_group, uncertain_reason_en/ar) against the master plan polygons `plan`.
    Both in the same metric CRS. Returns one dict per building (same order as b).
    Used by main() below and by the dashboard search (src/pipeline/analyze.py)."""
    plan_union = plan.union_all()
    restricted = {ar: plan[plan.LandUse_Arabic == ar].union_all()
                  for ar in RESTRICTED if (plan.LandUse_Arabic == ar).any()}
    road_zone = restricted.get("شارع مصدق")
    permitted_union = plan[~plan.LandUse_Arabic.isin(list(RESTRICTED))].union_all()

    out = []
    for _, r in b.iterrows():
        g = r.geometry
        rec = {}
        hits = plan[plan.intersects(g)]
        if len(hits):
            ov = hits.assign(ov=hits.geometry.intersection(g).area)
            by_use = ov.groupby("LandUse_Arabic").ov.sum().sort_values(ascending=False)
            main = ov.sort_values("ov", ascending=False).iloc[0]
            rec["zone"] = by_use.index[0]
            rec["community"] = main.CommunityName_Arabic
            rec["plan_year"] = main.ApprovalYear
            rec["plan_ref"] = main.Ref_MOLG
        else:
            rec.update(zone=None, community=None, plan_year=None, plan_ref=None)

        rec["outside_plan_share"] = round(1 - share(g, plan_union), 3)
        worst, worst_share = None, 0.0
        for ar, u in restricted.items():
            s = share(g, u)
            if s > worst_share:
                worst, worst_share = ar, s
        rec["restricted_zone"] = worst
        rec["restricted_share"] = round(worst_share, 3)
        rec["dist_approved_road_m"] = round(g.distance(road_zone), 1) if road_zone is not None else None
        rec["osm_road_share"] = round(share(g, osm_roads), 3) if osm_roads is not None else None
        special = bool(rec["zone"]) and any(w in rec["zone"] for w in SPECIAL_WORDS)

        # ---- risk score (0-100) = certainty x severity x size x plan clarity ----
        # certainty: how sure we are that the building is new (0..1)
        if r.change_type == "new":
            certainty = 1.0 if r.similarity < 0.3 else 0.85
        elif r.change_type == "uncertain":
            dissim = min(max((0.55 - r.similarity) / 0.55, 0.0), 1.0)
            was_natural = min(r.old_natural / 0.6, 1.0)
            certainty = 0.5 * dissim * was_natural
            grp = r.get("uncertain_group")
            if grp in ("pool", "still_natural"):
                certainty *= 0.2
            elif grp == "shadow":
                certainty *= 0.6
        else:
            certainty = 0.0
        # severity: how serious the location is (0..1)
        sev_zone = worst_share * SEVERITY.get(worst, 0.0) if worst else 0.0
        if worst_share >= red_share and worst:
            sev_zone = max(sev_zone, SEVERITY[worst] * min(1.0, 0.6 + worst_share))
        d0 = rec["dist_approved_road_m"]
        sev_setback = 0.5 * (setback - d0) / setback if (d0 is not None and 0 < d0 < setback) else 0.0
        sev_outside = 0.6 * rec["outside_plan_share"]
        severity = max(sev_zone, sev_setback, sev_outside)
        # size: tiny objects (vehicles, sheds) count less
        size = min(max(0.5 + float(r.area_m2) / 300.0, 0.5), 1.0)
        # plan clarity: lower if the same spot is ALSO a permitted zone (overlapping plans)
        permitted_share = share(g, permitted_union)
        clarity = 0.8 if (worst_share >= red_share and permitted_share >= 0.5) else 1.0
        score = round(100 * certainty * severity * size * clarity)
        rec.update(certainty=round(certainty, 2), severity=round(severity, 2),
                   size_factor=round(size, 2), plan_clarity=clarity, risk_score=score)

        # ---- risk rules ----
        en, ar = [], []
        if r.change_type == "unchanged":
            risk = "-"
        else:
            if rec["outside_plan_share"] >= 0.5:
                en.append(f"{rec['outside_plan_share']:.0%} outside the approved master plan")
                ar.append(f"{rec['outside_plan_share']:.0%} خارج المخطط الهيكلي المصدق")
            if worst_share >= red_share:
                en.append(f"{worst_share:.0%} on {RESTRICTED[worst]}")
                ar.append(f"{worst_share:.0%} على {worst}")
            red = bool(en)
            yellow = []
            if not red and worst_share > 0:
                en.append(f"touches {RESTRICTED[worst]} ({worst_share:.0%})")
                ar.append(f"يتداخل مع {worst} ({worst_share:.0%})")
                yellow.append(1)
            d = rec["dist_approved_road_m"]
            if not red and d is not None and 0 < d < setback:
                en.append(f"{d} m from an approved road (setback check)")
                ar.append(f"على بعد {d} م من شارع مصدق (فحص الارتداد)")
                yellow.append(1)
            if special:   # informational only: building is allowed, special conditions apply
                en.append(f"note: zone with special provisions ({rec['zone']})")
                ar.append(f"ملاحظة: منطقة ذات أحكام خاصة ({rec['zone']})")
            if r.change_type == "uncertain":
                # the change itself is not confirmed, so never Red: send for review
                why_en = r.get("uncertain_reason_en") or "needs visual check"
                why_ar = r.get("uncertain_reason_ar") or "يحتاج فحص بصري"
                en.insert(0, f"change uncertain: {why_en}")
                ar.insert(0, f"التغير غير مؤكد: {why_ar}")
                yellow.append(1)
                red = False

            if red:
                risk = "Red"
            elif yellow:
                risk = "Yellow"
            else:
                risk = "Green"
                en.insert(0, f"permitted zone: {rec['zone']}")
                ar.insert(0, f"منطقة مسموح البناء فيها: {rec['zone']}")
        if risk != "-":
            # level from the score (the score decides; rules above give the reasons)
            keep_yellow = (risk == "Yellow" and r.change_type == "new")   # setback/touch flags on new buildings
            risk = "Red" if score >= 60 else ("Yellow" if score >= 20 or keep_yellow else "Green")
        rec["risk"] = risk
        rec["reason_en"] = "; ".join(en)
        rec["reason_ar"] = "؛ ".join(ar)
        out.append(rec)
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--changes", required=True, type=Path)
    p.add_argument("--plan", required=True, type=Path)
    p.add_argument("--roads", type=Path, help="optional OSM roads buffer")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--crs", default="EPSG:28191")
    p.add_argument("--red-share", type=float, default=0.2,
                   help="share of footprint on a restricted zone that makes it Red")
    p.add_argument("--setback", type=float, default=3.0,
                   help="meters; closer than this to an approved road -> Yellow "
                        "(placeholder: check the real setback in the regulations)")
    a = p.parse_args()

    b = gpd.read_file(a.changes).to_crs(a.crs)
    plan = gpd.read_file(a.plan).to_crs(a.crs)
    plan["geometry"] = plan.geometry.make_valid()

    osm_roads = gpd.read_file(a.roads).to_crs(a.crs).union_all() if a.roads else None
    out = assess(b, plan, osm_roads, red_share=a.red_share, setback=a.setback)

    res = pd.concat([b.reset_index(drop=True), pd.DataFrame(out)], axis=1)
    res = gpd.GeoDataFrame(res, geometry="geometry", crs=a.crs)
    res.to_file(a.out, driver="GPKG")

    print(pd.crosstab(res.change_type, res.risk).to_string())
    print("\nTop 15 by risk score:")
    top = res[res.change_type != "unchanged"].sort_values("risk_score", ascending=False).head(15)
    for _, r in top.iterrows():
        print(f"#{r.building_id:<4} score {r.risk_score:>3}%  {r.risk:<6} {r.change_type:<9} "
              f"(certainty {r.certainty}, severity {r.severity}, size {r.size_factor}, clarity {r.plan_clarity})  {r.reason_en[:70]}")
    print(f"\nSaved {a.out}")


if __name__ == "__main__":
    main()
