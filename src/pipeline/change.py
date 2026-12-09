"""Which detected buildings are new? – same rules and thresholds as src/verify_change.py.

Detect once in the new image, then for every building compare the spot in both images:

    detected in the old image too, or the patch looks the same  -> unchanged
    mostly deep shadow / strongly blue (pool) in the new image  -> uncertain
    natural ground (soil/vegetation) in the old image AND
    built surface in the new image                              -> new
    anything else                                               -> uncertain (needs review)

The images here are in Web Mercator (EPSG:3857), where 1 map unit is 1/cos(lat) metres
on the ground, so all distances and areas are converted with k = 1/cos(lat).
"""
import math
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from verify_change import (best_similarity, blue_share, dark_share, gray,  # noqa: E402
                           natural_share, read_patch)

# same defaults as verify_change.py
MARGIN_M, MAX_SHIFT_M = 3.0, 5.0
SAME, NATURAL, NEW_NATURAL_MAX, MIN_AREA_M2 = 0.55, 0.6, 0.1, 40.0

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
REASON_NEW = ("natural ground (soil/vegetation) in the old image, built surface in the new image",
              "كانت أرضاً طبيعية (تربة/نباتات) في الصورة القديمة، وأصبحت سطحاً مبنياً في الصورة الحديثة")
REASON_SAME = ("the same building is visible in the old image",
               "المبنى نفسه ظاهر في الصورة القديمة")


def classify(new_b: gpd.GeoDataFrame, old_b, new_tif: Path, old_tif: Path, lat: float, progress=None):
    """new_b / old_b: buildings detected in the new / old image (old_b may be None).
    Returns new_b with change_type, measures and a reason in English and Arabic."""
    k = 1 / math.cos(math.radians(lat))                 # metres -> Web Mercator units
    with rasterio.open(new_tif) as s_new, rasterio.open(old_tif) as s_old:
        crs = s_new.crs
        px = abs(s_new.transform.a)
        shift_px = max(1, int(round(MAX_SHIFT_M * k / px)))
        b = new_b.to_crs(crs)
        b = b[b.geometry.is_valid & (b.area / k ** 2 >= MIN_AREA_M2)].reset_index(drop=True)

        old_union = None
        if old_b is not None and len(old_b):
            old_union = old_b.to_crs(crs).union_all().buffer(3 * k)

        rows = []
        for i, geom in enumerate(b.geometry):
            x0, y0, x1, y1 = geom.bounds
            m, pad = MARGIN_M * k, shift_px * px
            box = (x0 - m - pad, y0 - m - pad, x1 + m + pad, y1 + m + pad)
            new_arr, old_arr = read_patch(s_new, box), read_patch(s_old, box)
            rows.append(dict(
                similarity=best_similarity(gray(old_arr), gray(new_arr), shift_px),
                old_natural=natural_share(s_old, geom), new_natural=natural_share(s_new, geom),
                new_dark=dark_share(s_new, geom), new_blue=blue_share(s_new, geom),
                old_detected=bool(old_union is not None and geom.intersection(old_union).area / geom.area > 0.2)))
            if progress and (i % 10 == 0 or i == len(b) - 1):
                progress(i + 1, len(b))

    for col in ("similarity", "old_natural", "new_natural", "new_dark", "new_blue"):
        b[col] = np.round([r[col] for r in rows], 3) if rows else []
    b["old_detected"] = [r["old_detected"] for r in rows]

    def label(r):
        if r.old_detected or r.similarity >= SAME:
            return "unchanged", None
        if r.new_dark > 0.5:
            return "uncertain", "shadow"
        if r.new_blue > 0.3:
            return "uncertain", "pool"
        if r.old_natural >= NATURAL and r.new_natural <= NEW_NATURAL_MAX:
            return "new", None
        if r.old_natural >= NATURAL:
            return "uncertain", "still_natural"
        if r.old_natural < 0.25:
            return "uncertain", "built_before"
        return "uncertain", "partly_built"

    lab = [label(r) for r in b.itertuples()] if len(b) else []
    b["change_type"] = [t for t, _ in lab]
    b["uncertain_group"] = [g for _, g in lab]
    b["reason_en"] = [GROUPS[g][0] if g else (REASON_NEW[0] if t == "new" else REASON_SAME[0]) for t, g in lab]
    b["reason_ar"] = [GROUPS[g][1] if g else (REASON_NEW[1] if t == "new" else REASON_SAME[1]) for t, g in lab]
    b["area_m2"] = (b.area / k ** 2).round(1)
    b["building_id"] = range(1, len(b) + 1)
    return b
