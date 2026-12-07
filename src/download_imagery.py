"""Step 4 – Download the two aerial images (Esri World Imagery Wayback).

Downloads the imagery tiles for the study area for each release and stitches
them into one GeoTIFF per date. Uses only rasterio + numpy (already in your
QGIS Python), no extra installs.

Run from the project folder, in the OSGeo4W Shell:

    python src\\download_imagery.py

Output (EPSG:3857, about 0.5 m per pixel at zoom 18):
    data/raw/imagery/2022.tif   (Wayback release 2022-11-02)
    data/raw/imagery/2026.tif   (Wayback release 2026-11-18)

Options:
    --zoom 17          coarser (~1.2 m/px); zoom 18 is the most this area has
    --bbox W S E N     another area (lon/lat)

Source to cite in the report: "Esri World Imagery Wayback, releases
2022-11-02 and 2026-11-18".

Note: older releases (2020-2021) of this area only go up to zoom 17
(~1.2 m/px), too blurry for buildings, so the old date is 2022-11-02, the
first release with zoom-18 imagery here.
"""
import argparse
import json
import math
import sys
import time
import urllib.request
import warnings
from pathlib import Path

import numpy as np
import rasterio
from rasterio.io import MemoryFile
from rasterio.transform import from_bounds

# Al-Juneid north slope, Nablus (lon/lat) – same as study_area.gpkg
DEFAULT_BBOX = (35.2160, 32.2255, 35.2300, 32.2360)

# date label -> Wayback release ID (from the Wayback app URL "active=...")
RELEASES = {
    "2022": 7110,   # 2022-11-02
    "2026": 3692,   # 2026-11-18
}

TILE_URL = ("https://wayback.maptiles.arcgis.com/arcgis/rest/services/World_Imagery/"
            "WMTS/1.0.0/default028mm/MapServer/tile/{release}/{z}/{y}/{x}")
# Wayback stores a tile only in the release where it last changed; the
# tilemap endpoint says which release actually holds it ("select").
TILEMAP_URL = ("https://wayback.maptiles.arcgis.com/arcgis/rest/services/World_Imagery/"
               "MapServer/tilemap/{release}/{z}/{y}/{x}")
TILE_SIZE = 256
ORIGIN = 20037508.342789244  # Web Mercator half-width in meters


def lonlat_to_tile(lon, lat, z):
    n = 2 ** z
    x = int((lon + 180.0) / 360.0 * n)
    lat_r = math.radians(lat)
    y = int((1.0 - math.asinh(math.tan(lat_r)) / math.pi) / 2.0 * n)
    return x, y


def tile_bounds_3857(x, y, z):
    size = 2 * ORIGIN / (2 ** z)
    left = -ORIGIN + x * size
    top = ORIGIN - y * size
    return left, top - size, left + size, top  # W, S, E, N


def fetch(url, retries=3):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (graduation project)"})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except Exception as e:  # network hiccup: wait and retry
            if attempt == retries - 1:
                return None
            time.sleep(2)


def resolve(release, z, y, x, fetch_fn):
    """Return the release that really holds this tile, or None if no tile."""
    raw = fetch_fn(TILEMAP_URL.format(release=release, z=z, y=y, x=x))
    if not raw:
        return release
    try:
        info = json.loads(raw)
    except ValueError:
        return release
    if info.get("data", [1])[0] == 0:
        return None
    return (info.get("select") or [release])[0]


def decode(data):
    """JPEG/PNG bytes -> (3, 256, 256) uint8 array, using rasterio's GDAL."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # tiles have no georeference, that is expected
        with MemoryFile(data) as mem, mem.open() as src:
            arr = src.read()
    if arr.shape[0] >= 3:
        return arr[:3]
    return np.repeat(arr[:1], 3, axis=0)


def download(release, bbox, z, out_path, fetch_fn=fetch):
    w, s, e, n = bbox
    x0, y0 = lonlat_to_tile(w, n, z)  # top-left tile
    x1, y1 = lonlat_to_tile(e, s, z)  # bottom-right tile
    nx, ny = x1 - x0 + 1, y1 - y0 + 1
    print(f"Release {release}: {nx} x {ny} = {nx * ny} tiles at zoom {z}")

    mosaic = np.zeros((3, ny * TILE_SIZE, nx * TILE_SIZE), dtype=np.uint8)
    done = missing = 0
    sources = set()
    for ty in range(y0, y1 + 1):
        for tx in range(x0, x1 + 1):
            src = resolve(release, z, ty, tx, fetch_fn)
            data = fetch_fn(TILE_URL.format(release=src, z=z, y=ty, x=tx)) if src else None
            if src:
                sources.add(src)
            if not data:
                missing += 1
            if data:
                tile = decode(data)
                r, c = (ty - y0) * TILE_SIZE, (tx - x0) * TILE_SIZE
                mosaic[:, r:r + TILE_SIZE, c:c + TILE_SIZE] = tile[:, :TILE_SIZE, :TILE_SIZE]
            done += 1
            print(f"\r  {done}/{nx * ny}", end="", flush=True)
    print()
    print(f"  imagery taken from Wayback release(s): {sorted(sources)}")
    if missing:
        print(f"  WARNING: {missing} tiles missing (black squares). Try --zoom 17.")

    left, _, _, top = tile_bounds_3857(x0, y0, z)
    _, bottom, right, _ = tile_bounds_3857(x1, y1, z)
    transform = from_bounds(left, bottom, right, top, mosaic.shape[2], mosaic.shape[1])

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(out_path, "w", driver="GTiff", width=mosaic.shape[2], height=mosaic.shape[1],
                       count=3, dtype="uint8", crs="EPSG:3857", transform=transform,
                       compress="deflate", photometric="RGB") as dst:
        dst.write(mosaic)
    print(f"  saved {out_path}  ({mosaic.shape[2]} x {mosaic.shape[1]} px)")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--zoom", type=int, default=18)
    p.add_argument("--bbox", type=float, nargs=4, default=DEFAULT_BBOX, metavar=("W", "S", "E", "N"))
    p.add_argument("--out-dir", type=Path, default=Path("data/raw/imagery"))
    a = p.parse_args()

    for label, release in RELEASES.items():
        download(release, tuple(a.bbox), a.zoom, a.out_dir / f"{label}.tif")
    print("Done. Open both in QGIS and check they line up.")


if __name__ == "__main__":
    sys.exit(main())
