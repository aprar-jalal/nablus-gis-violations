"""Step 2 – Image preprocessing.

Reprojects an aerial image to the working CRS, clips it to the study area,
and cuts it into square tiles for the detection model.

Example:
    python src/preprocess.py --image data/raw/imagery/2025.tif \
        --aoi data/raw/vectors/study_area.gpkg --out data/processed/2025
"""
import argparse
from pathlib import Path

import geopandas as gpd
import rasterio
from rasterio.mask import mask
from rasterio.warp import calculate_default_transform, reproject, Resampling
from rasterio.windows import Window


def reproject_raster(src_path: Path, dst_path: Path, dst_crs: str) -> Path:
    with rasterio.open(src_path) as src:
        if src.crs and src.crs.to_string() == dst_crs:
            return src_path
        transform, width, height = calculate_default_transform(
            src.crs, dst_crs, src.width, src.height, *src.bounds
        )
        meta = src.meta.copy()
        meta.update(crs=dst_crs, transform=transform, width=width, height=height)
        with rasterio.open(dst_path, "w", **meta) as dst:
            for band in range(1, src.count + 1):
                reproject(
                    source=rasterio.band(src, band),
                    destination=rasterio.band(dst, band),
                    src_transform=src.transform,
                    src_crs=src.crs,
                    dst_transform=transform,
                    dst_crs=dst_crs,
                    resampling=Resampling.bilinear,
                )
    return dst_path


def clip_to_aoi(src_path: Path, aoi_path: Path, dst_path: Path) -> Path:
    with rasterio.open(src_path) as src:
        aoi = gpd.read_file(aoi_path).to_crs(src.crs)
        out_img, out_transform = mask(src, aoi.geometry, crop=True)
        meta = src.meta.copy()
        meta.update(height=out_img.shape[1], width=out_img.shape[2], transform=out_transform)
        with rasterio.open(dst_path, "w", **meta) as dst:
            dst.write(out_img)
    return dst_path


def make_tiles(src_path: Path, tiles_dir: Path, size: int, overlap: int) -> int:
    tiles_dir.mkdir(parents=True, exist_ok=True)
    step = size - overlap
    count = 0
    with rasterio.open(src_path) as src:
        for row in range(0, src.height, step):
            for col in range(0, src.width, step):
                win = Window(col, row, min(size, src.width - col), min(size, src.height - row))
                data = src.read(window=win)
                if data.max() == 0:  # empty (outside AOI)
                    continue
                meta = src.meta.copy()
                meta.update(width=win.width, height=win.height, transform=src.window_transform(win))
                with rasterio.open(tiles_dir / f"tile_{row}_{col}.tif", "w", **meta) as dst:
                    dst.write(data)
                count += 1
    return count


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--image", required=True, type=Path)
    p.add_argument("--aoi", required=True, type=Path, help="study area polygon (gpkg/shp/geojson)")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--crs", default="EPSG:28191", help="working CRS, match your planning layers")
    p.add_argument("--tile-size", type=int, default=1024)
    p.add_argument("--overlap", type=int, default=128)
    a = p.parse_args()

    a.out.mkdir(parents=True, exist_ok=True)
    reproj = reproject_raster(a.image, a.out / "reprojected.tif", a.crs)
    clipped = clip_to_aoi(reproj, a.aoi, a.out / "clipped.tif")
    n = make_tiles(clipped, a.out / "tiles", a.tile_size, a.overlap)
    print(f"Done: {clipped} and {n} tiles in {a.out / 'tiles'}")


if __name__ == "__main__":
    main()
