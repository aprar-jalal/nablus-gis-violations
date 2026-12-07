"""Step 4 (v2) – Change detection: detect once, verify in the old image.

Why: detecting buildings separately in each year and comparing the lists gave
many false "new" buildings, because the detector misses a different random part
of the buildings in each year. Here we only trust the NEW-year detections and,
for each building, compare the image patch at that spot in both years:

    detected in old year, or similar patch     -> existed (unchanged)
    different patch AND the spot was natural
    ground (soil / vegetation) in the old year
    AND it is built surface in the new year    -> new
    otherwise                                  -> uncertain (needs human review)

The natural-ground rule was added after a visual check: in dense areas tall
buildings look different between the two images (opposite shadows and lean),
so "different patch" alone flagged many old buildings as new. Real new
buildings sit on land that was soil or olive trees in the old image.

The correlation is searched over small shifts (default +-5 m), because the two
images are not perfectly aligned (different sun and viewing angle).

Run in the OSGeo4W Shell from the project folder:

    python src\\verify_change.py ^
        --new-buildings data\\processed\\2026\\buildings.gpkg ^
        --old-buildings data\\processed\\2022\\buildings.gpkg ^
        --old-image data\\processed\\2022\\clipped.tif ^
        --new-image data\\processed\\2026\\clipped.tif ^
        --out data\\processed\\changes.gpkg

Output: the 2026 buildings with columns
    change_type   new / unchanged / uncertain
    similarity    best image correlation (-1..1) between the two years
    old_detected  True if a building was detected there in the old year
    old_natural   share of the footprint that was soil/vegetation in the old year
    new_dark      share of the footprint that is deep shadow in the new year
    new_natural   share of the footprint that is still soil/vegetation in the new year
    new_blue      share of the footprint that is strongly blue (pool) in the new year
    uncertain_group      for uncertain buildings: shadow / pool / still_natural /
                         built_before / partly_built
    uncertain_reason_en  the reason in English
    uncertain_reason_ar  the reason in Arabic
    area_m2
"""
import argparse
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.mask import mask as rio_mask
from rasterio.windows import from_bounds


def read_patch(src, bounds):
    win = from_bounds(*bounds, transform=src.transform)
    arr = src.read([1, 2, 3], window=win, boundless=True, fill_value=0).astype("float32")
    return arr


def gray(arr):
    return 0.299 * arr[0] + 0.587 * arr[1] + 0.114 * arr[2]


def ncc(a, b):
    a = a - a.mean()
    b = b - b.mean()
    d = np.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / d) if d > 0 else 0.0


def best_similarity(old, new, max_shift):
    """Highest normalized cross-correlation of `new` (center) inside `old` over +-max_shift px."""
    h, w = new.shape[0] - 2 * max_shift, new.shape[1] - 2 * max_shift
    if h < 4 or w < 4:
        return 0.0
    center = new[max_shift:max_shift + h, max_shift:max_shift + w]
    if center.std() < 1e-3:
        return 0.0
    best = -1.0
    for dy in range(0, 2 * max_shift + 1):
        for dx in range(0, 2 * max_shift + 1):
            best = max(best, ncc(old[dy:dy + h, dx:dx + w], center))
    return best


def dark_share(src, geom):
    """Share of the footprint that is near-black (deep shadow) in `src`."""
    arr, _ = rio_mask(src, [geom], crop=True, filled=False)
    valid = ~arr.mask.any(0)
    mx = arr.data.astype("float32").max(0)
    return float((mx[valid] < 45).mean()) if valid.any() else 0.0


def blue_share(src, geom):
    """Share of the footprint that is strongly blue (swimming pools) in `src`."""
    arr, _ = rio_mask(src, [geom], crop=True, filled=False)
    valid = ~arr.mask.any(0)
    r, g, b = arr.data.astype("float32")
    blue = (b > r + 25) & (b > g + 5)
    return float(blue[valid].mean()) if valid.any() else 0.0


def natural_share(src, geom):
    """Share of the footprint that is natural ground (soil/vegetation) in `src`:
    saturated colour with a brown-to-green hue (25-160 deg), so grey concrete,
    white roofs, deep shadow, bluish shaded roofs and red tiles do not count."""
    g = geom.buffer(-0.5)
    if g.is_empty or g.area < 5:
        g = geom
    arr, _ = rio_mask(src, [g], crop=True, filled=False)
    valid = ~arr.mask.any(0)
    r, gr, b = arr.data.astype("float32")
    mx = np.maximum(np.maximum(r, gr), b)
    mn = np.minimum(np.minimum(r, gr), b)
    sat = (mx - mn) / (mx + 1e-6)
    d = mx - mn + 1e-6
    hue = np.where(mx == r, ((gr - b) / d) % 6,
                   np.where(mx == gr, (b - r) / d + 2, (r - gr) / d + 4)) * 60
    nat = (sat > 0.18) & (mx > 40) & (mx < 235) & (hue >= 25) & (hue <= 160)
    return float(nat[valid].mean()) if valid.any() else 0.0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--new-buildings", required=True, type=Path)
    p.add_argument("--old-buildings", type=Path, help="optional: old-year detections")
    p.add_argument("--old-image", required=True, type=Path)
    p.add_argument("--new-image", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--margin", type=float, default=3.0, help="meters around each building")
    p.add_argument("--max-shift", type=float, default=5.0, help="meters of misalignment to search")
    p.add_argument("--same", type=float, default=0.55, help="similarity above this = existed")
    p.add_argument("--natural", type=float, default=0.6,
                   help="new only if at least this share of the spot was soil/vegetation in the old year")
    p.add_argument("--new-natural-max", type=float, default=0.1,
                   help="new only if at most this share is still soil/vegetation in the new year")
    p.add_argument("--min-area", type=float, default=40.0)
    a = p.parse_args()

    with rasterio.open(a.new_image) as s_new, rasterio.open(a.old_image) as s_old:
        crs = s_new.crs
        px = abs(s_new.transform.a)
        shift_px = max(1, int(round(a.max_shift / px)))

        b = gpd.read_file(a.new_buildings).to_crs(crs)
        b = b[b.geometry.is_valid & (b.area >= a.min_area)].reset_index(drop=True)

        old_union = None
        if a.old_buildings:
            old_union = gpd.read_file(a.old_buildings).to_crs(crs).union_all().buffer(3)

        sims, nats, new_nats, olds, darks, blues = [], [], [], [], [], []
        for geom in b.geometry:
            x0, y0, x1, y1 = geom.bounds
            m = a.margin
            pad = shift_px * px
            new_arr = read_patch(s_new, (x0 - m - pad, y0 - m - pad, x1 + m + pad, y1 + m + pad))
            old_arr = read_patch(s_old, (x0 - m - pad, y0 - m - pad, x1 + m + pad, y1 + m + pad))
            sims.append(best_similarity(gray(old_arr), gray(new_arr), shift_px))
            nats.append(natural_share(s_old, geom))
            new_nats.append(natural_share(s_new, geom))
            darks.append(dark_share(s_new, geom))
            blues.append(blue_share(s_new, geom))
            olds.append(bool(old_union is not None and geom.intersection(old_union).area / geom.area > 0.2))

    b["similarity"] = np.round(sims, 3)
    b["old_natural"] = np.round(nats, 3)
    b["new_dark"] = np.round(darks, 3)
    b["new_natural"] = np.round(new_nats, 3)
    b["new_blue"] = np.round(blues, 3)
    b["old_detected"] = olds
    b["area_m2"] = b.area.round(1)

    def label(r):
        if r.old_detected or r.similarity >= a.same:
            return "unchanged"
        if r.new_dark > 0.5:
            return "uncertain"          # mostly shadow in the new image, not a roof
        if r.new_blue > 0.3:
            return "uncertain"          # swimming pool, not a roof
        if r.old_natural >= a.natural and r.new_natural <= a.new_natural_max:
            return "new"            # natural ground in old year -> built surface in new year
        return "uncertain"

    b["change_type"] = b.apply(label, axis=1)

    # ---- why is it uncertain? one group per building ----
    GROUPS = {
        "shadow":        ("mostly shadow in the new image, roof not visible",
                          "معظم المبنى في الظل في الصورة الجديدة، السطح غير واضح"),
        "pool":          ("blue surface, probably a swimming pool",
                          "سطح أزرق، غالباً بركة سباحة"),
        "still_natural": ("still soil/vegetation in the new image, not a roof",
                          "ما زالت أرض طبيعية في الصورة الجديدة، ليست سطح مبنى"),
        "built_before":  ("already built-up in the old image; looks different (angle/shadow) -> probably an old building",
                          "كانت مبنية في الصورة القديمة، تبدو مختلفة بسبب زاوية التصوير والظل -> غالباً مبنى قديم"),
        "partly_built":  ("partly natural, partly built in the old image -> possible extension or edge of an old building",
                          "جزء طبيعي وجزء مبني في الصورة القديمة -> توسعة محتملة أو حافة مبنى قديم"),
    }

    def why(r):
        if r.change_type != "uncertain":
            return None
        if r.new_dark > 0.5:
            return "shadow"
        if r.new_blue > 0.3:
            return "pool"
        if r.old_natural >= a.natural and r.new_natural > a.new_natural_max:
            return "still_natural"
        if r.old_natural < 0.25:
            return "built_before"
        return "partly_built"

    b["uncertain_group"] = b.apply(why, axis=1)
    b["uncertain_reason_en"] = b["uncertain_group"].map(lambda g: GROUPS[g][0] if g else None)
    b["uncertain_reason_ar"] = b["uncertain_group"].map(lambda g: GROUPS[g][1] if g else None)
    b["building_id"] = range(1, len(b) + 1)
    b.to_file(a.out, driver="GPKG")

    counts = b["change_type"].value_counts()
    print(counts.to_string())
    print("\nuncertain by group:")
    print(b["uncertain_group"].value_counts().to_string())
    new = b[b.change_type == "new"]
    print(f"new buildings: {len(new)}, total new area {new.area_m2.sum():.0f} m2")
    print(f"Saved {a.out}")


if __name__ == "__main__":
    main()
