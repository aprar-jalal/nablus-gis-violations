"""Step 4 – Change detection between two dates.

For every building in the NEW layer:
  - new        : overlaps no old building (overlap < --new-overlap of its area)
  - expanded   : overlaps an old building and grew by more than --growth
  - unchanged  : everything else

Example:
    python src/change_detection.py --old data/processed/2022/buildings.gpkg \
        --new data/processed/2025/buildings.gpkg --out data/processed/changes.gpkg
"""
import argparse
from pathlib import Path

import geopandas as gpd


def classify(old: gpd.GeoDataFrame, new: gpd.GeoDataFrame, new_overlap: float, growth: float):
    old = old[["geometry"]].copy()
    old["old_area"] = old.geometry.area
    new = new.copy()
    new["new_id"] = range(1, len(new) + 1)
    new["area_m2"] = new.geometry.area

    inter = gpd.overlay(new[["new_id", "geometry"]], old, how="intersection", keep_geom_type=True)
    inter["ov_area"] = inter.geometry.area
    stats = inter.groupby("new_id").agg(ov_area=("ov_area", "sum"), old_area=("old_area", "sum"))

    new = new.merge(stats, left_on="new_id", right_index=True, how="left").fillna({"ov_area": 0, "old_area": 0})
    new["overlap_ratio"] = new["ov_area"] / new["area_m2"]
    new["added_area_m2"] = (new["area_m2"] - new["old_area"]).clip(lower=0)

    def label(r):
        if r.overlap_ratio < new_overlap:
            return "new"
        if r.old_area > 0 and r.area_m2 > r.old_area * (1 + growth):
            return "expanded"
        return "unchanged"

    new["change_type"] = new.apply(label, axis=1)
    new.loc[new.change_type == "new", "added_area_m2"] = new["area_m2"]
    return new


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--old", required=True, type=Path)
    p.add_argument("--new", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--crs", default="EPSG:28191")
    p.add_argument("--new-overlap", type=float, default=0.2)
    p.add_argument("--growth", type=float, default=0.2, help="0.2 = 20%% larger counts as expansion")
    a = p.parse_args()

    old = gpd.read_file(a.old).to_crs(a.crs)
    new = gpd.read_file(a.new).to_crs(a.crs)
    res = classify(old, new, a.new_overlap, a.growth)
    res.to_file(a.out, driver="GPKG")
    print(res["change_type"].value_counts().to_string())
    print(f"Saved to {a.out}")


if __name__ == "__main__":
    main()
