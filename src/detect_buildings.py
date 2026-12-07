"""Step 3 – Building detection with SAM (segment-geospatial).

Uses LangSAM (GroundingDINO + SAM) with the text prompt "building", so no
training data is needed for a first test. Output is a polygon layer with area.

Example:
    python src/detect_buildings.py --image data/processed/2025/tiles/tile_0_0.tif \
        --out data/processed/2025/buildings_test.gpkg

Tips:
- Start with ONE tile, open the result in QGIS over the image, and tune
  --box-threshold / --text-threshold before running the full image.
- A GPU (Colab / Kaggle) makes this much faster.
- If accuracy is too low, the next step is fine-tuning a U-Net / YOLO-seg
  on your ground-truth buildings.
- segment-geospatial changes between versions; if a call fails, check its docs
  for the current LangSAM / raster_to_vector names.
"""
import argparse
from pathlib import Path

import geopandas as gpd


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--image", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--prompt", default="building")
    p.add_argument("--box-threshold", type=float, default=0.24)
    p.add_argument("--text-threshold", type=float, default=0.24)
    p.add_argument("--min-area", type=float, default=20.0, help="drop polygons smaller than this (m²)")
    a = p.parse_args()

    from samgeo.text_sam import LangSAM  # imported here so --help works without the model

    a.out.parent.mkdir(parents=True, exist_ok=True)
    mask_tif = a.out.with_suffix(".mask.tif")

    sam = LangSAM()
    sam.predict(
        str(a.image),
        a.prompt,
        box_threshold=a.box_threshold,
        text_threshold=a.text_threshold,
        output=str(mask_tif),
    )
    sam.raster_to_vector(str(mask_tif), str(a.out))

    gdf = gpd.read_file(a.out)
    gdf = gdf[gdf.geometry.is_valid]
    gdf["area_m2"] = gdf.geometry.area  # assumes a projected CRS in meters
    gdf = gdf[gdf["area_m2"] >= a.min_area].reset_index(drop=True)
    gdf["building_id"] = gdf.index + 1
    gdf.to_file(a.out, driver="GPKG")
    print(f"Saved {len(gdf)} buildings to {a.out}")


if __name__ == "__main__":
    main()
