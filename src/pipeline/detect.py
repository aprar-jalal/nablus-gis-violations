"""Building detection on one image – geoai Mask R-CNN (building_footprints_usa.pth), tuned for
Palestinian villages and towns.

The model was trained on US imagery and missed many beige concrete roofs here
(Talluza / Asira test, 500 m box: 91 buildings found with the Colab settings, 22 s on a 2-core test machine).
Tests on that image gave this recipe:

    1. contrast stretch (2–98 % per band + gamma 1.2) so our bright, hazy images
       look more like its training images; confidence 0.2; up to 300 buildings per tile
    2. "accurate": run 4 times on the image rotated 0/90/180/270° and keep a pixel
       if any run marks it as building (test-time augmentation)
    3. drop shapes that are mostly trees / grass / shadow (false boxes in olive groves)

    fast     = 1 run      100 buildings   21 s   (same speed as the Colab settings)
    accurate = 4 runs     124 buildings   78 s
    (384 px tiles with 50 % overlap found 144 but took 214 s – too slow on a laptop CPU)

Runs on the GPU when PyTorch sees one (NVIDIA + CUDA build of torch), otherwise on the CPU.

Install once in the project venv:
    .venv\\Scripts\\pip install geoai-py
"""
import math
import os
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / "models"
MODEL_NAME = "building_footprints_usa.pth"
SETTINGS = dict(confidence_threshold=0.2, mask_threshold=0.45, min_object_area=100,
                overlap=0.25, chip_size=(512, 512))
MAX_PER_TILE = 300
MIN_AREA_M2 = 30
MAX_VEGETATION = 0.5          # drop a shape if half or more of it is trees / grass / deep shadow
ROTATIONS = {"accurate": 4, "fast": 1}
VERSION = 3                    # change when the settings change, so cached results are recomputed

_extractor = None


def status():
    """(ready, text) – is geoai installed, and does it use a GPU?"""
    try:
        import torch  # noqa: F401
        import geoai  # noqa: F401
    except ImportError as e:
        return False, f"geoai is not installed ({e.name}). Run: .venv\\Scripts\\pip install geoai-py"
    import torch
    dev = f"GPU ({torch.cuda.get_device_name(0)})" if torch.cuda.is_available() else "CPU"
    return True, dev


def _get_extractor():
    global _extractor
    if _extractor is None:
        import geoai
        local = MODELS / MODEL_NAME
        _extractor = geoai.BuildingFootprintExtractor(model_path=str(local) if local.exists() else MODEL_NAME)
        _extractor.model.roi_heads.detections_per_img = MAX_PER_TILE
    return _extractor


def _stretch(arr):
    """Per-band 2–98 % contrast stretch + gamma 1.2 (uint8 in, uint8 out)."""
    out = np.empty(arr.shape, np.uint8)
    for i in range(3):
        band = arr[i].astype("float32")
        lo, hi = np.percentile(band, (2, 98))
        x = np.clip((band - lo) / max(hi - lo, 1.0), 0, 1)
        out[i] = (x ** 1.2 * 255).astype(np.uint8)
    return out


def vegetation_share(src, geom):
    """Share of a footprint that is green (trees, grass) or deep shadow – i.e. not a roof."""
    from rasterio.mask import mask as rio_mask
    arr, _ = rio_mask(src, [geom], crop=True, filled=False)
    valid = ~arr.mask.any(0)
    r, g, b = arr.data[:3].astype("float32")
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    d = mx - mn + 1e-6
    sat = (mx - mn) / (mx + 1e-6)
    hue = np.where(mx == r, ((g - b) / d) % 6, np.where(mx == g, (b - r) / d + 2, (r - g) / d + 4)) * 60
    veg = (sat > 0.12) & (hue >= 60) & (hue <= 170) & (mx < 200)
    dark = mx < 60
    return float((veg | dark)[valid].mean()) if valid.any() else 0.0


def detect_buildings(image_tif: Path, out_gpkg: Path, lat: float, min_area_m2: float = MIN_AREA_M2,
                     quality: str = "accurate", progress=None):
    """Detect buildings in a GeoTIFF (EPSG:3857). Returns a GeoDataFrame in the image CRS
    with building_id and area_m2 (true square metres, corrected for Web Mercator)."""
    import geoai
    import geopandas as gpd
    import rasterio

    ex = _get_extractor()
    image_tif, out_gpkg = Path(image_tif), Path(out_gpkg)
    work = out_gpkg.with_suffix("")                       # e.g. .../detect_new  (prefix for temp files)
    runs = ROTATIONS.get(quality, 4)

    with rasterio.open(image_tif) as src:
        arr = _stretch(src.read([1, 2, 3]))
        prof = src.profile.copy()
    prof.update(count=3, dtype="uint8", nodata=None)

    votes = None
    for k in range(runs):                                  # test-time augmentation: 0/90/180/270°
        rot = np.rot90(arr, k=k, axes=(1, 2))
        p = prof.copy()
        p.update(width=rot.shape[2], height=rot.shape[1])
        tin, tmask = f"{work}_in{k}.tif", f"{work}_mask{k}.tif"
        with rasterio.open(tin, "w", **p) as dst:
            dst.write(rot)
        ex.generate_masks(tin, output_path=tmask, **SETTINGS)
        with rasterio.open(tmask) as m:
            mk = np.rot90(m.read(1) > 0, k=-k)
        votes = mk if votes is None else (votes | mk)
        for f in (tin, tmask):
            try:
                os.remove(f)
            except OSError:
                pass
        if progress:
            progress(k + 1, runs)

    merged = f"{work}_masks.tif"
    p = prof.copy()
    p.update(count=2, nodata=0)
    with rasterio.open(merged, "w", **p) as dst:
        band = votes.astype(np.uint8) * 255
        dst.write(band, 1)
        dst.write(band, 2)
    geojson = out_gpkg.with_suffix(".geojson")
    geoai.orthogonalize(input_path=merged, output_path=str(geojson), epsilon=1.0)

    g = gpd.read_file(geojson)
    g = g[g.geometry.notna() & g.geometry.is_valid].copy()
    k2 = math.cos(math.radians(lat)) ** 2                  # Web Mercator area -> true m²
    g["area_m2"] = (g.geometry.area * k2).round(1)
    g = g[g["area_m2"] >= min_area_m2]
    if len(g):
        with rasterio.open(image_tif) as src:
            g = g.to_crs(src.crs)
            g["vegetation"] = [round(vegetation_share(src, x), 3) for x in g.geometry]
        g = g[g["vegetation"] < MAX_VEGETATION]
    g = g.reset_index(drop=True)
    g["building_id"] = g.index + 1
    g = g[["building_id", "area_m2", "geometry"]]
    if out_gpkg.exists():
        os.remove(out_gpkg)
    g.to_file(out_gpkg, driver="GPKG")
    return g
