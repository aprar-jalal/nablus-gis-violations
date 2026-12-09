"""Imagery on demand: search a place -> download two dates of satellite images via API.

Used by the dashboard when the user searches a place. Nothing is stored in
advance: the place is turned into an area (OpenStreetMap Nominatim API) and the
images of that area are downloaded from the Esri World Imagery Wayback API.

    1. geocode     place name   -> lat/lon            (Nominatim API)
    2. area        lat/lon      -> box of SIZE metres (default 800 m)
    3. dates       Wayback config + tilemap API -> newest image and an image
                   about YEARS_BACK years older that really differs
    4. download    tiles of both dates (zoom 18, about 0.5 m/px), in parallel,
                   cached on disk so a second search of the same spot is instant
    5. save        old.jpg / new.jpg (+ .jgw world files, + GeoTIFF when rasterio
                   is installed) in data/cache/aoi/<id>/ and meta.json

Every step yields a progress event, so the dashboard can show the process live.

Test from the project folder (venv active):

    python src\\pipeline\\imagery.py "Rafidia, Nablus"
    python src\\pipeline\\imagery.py --lat 32.2305 --lon 35.2230 --size 600
"""
import argparse
import hashlib
import io
import json
import math
import queue
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from pathlib import Path

import numpy as np
import requests
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
if __package__ in (None, ""):                     # run as a script: still apply the PROJ fix
    import sys
    sys.path.insert(0, str(ROOT / "src"))
    import pipeline  # noqa: F401  (drops PostgreSQL's PROJ_LIB, see pipeline/__init__.py)
CACHE = ROOT / "data" / "cache"
AOI_DIR = CACHE / "aoi"
TILE_DIR = CACHE / "tiles"

UA = {"User-Agent": "uvd-graduation-project/1.0 (An-Najah National University)"}
NOMINATIM = "https://nominatim.openstreetmap.org/search"
WAYBACK_CONFIG = "https://s3-us-west-2.amazonaws.com/config.maptiles.arcgis.com/waybackconfig.json"
TILE_URL = ("https://wayback.maptiles.arcgis.com/arcgis/rest/services/World_Imagery/"
            "WMTS/1.0.0/default028mm/MapServer/tile/{release}/{z}/{y}/{x}")
TILEMAP_URL = ("https://wayback.maptiles.arcgis.com/arcgis/rest/services/World_Imagery/"
               "MapServer/tilemap/{release}/{z}/{y}/{x}")
# used only if the Wayback config cannot be read (the two releases we already know)
FALLBACK_RELEASES = [(3692, date(2026, 11, 18)), (7110, date(2022, 11, 2))]

ZOOM = 18
TILE = 256
ORIGIN = 20037508.342789244
MAX_SIZE_M = 2000          # biggest box we allow per search (2 x 2 km)
WORKERS = 8                # parallel tile downloads

_session = requests.Session()
_session.headers.update(UA)


# ----------------------------------------------------------------------------- helpers
def _get(url, timeout=30, retries=3, **kw):
    for i in range(retries):
        try:
            r = _session.get(url, timeout=timeout, **kw)
            if r.status_code == 200:
                return r
            if r.status_code == 404:
                return None
        except requests.RequestException:
            pass
        time.sleep(1.5 * (i + 1))
    return None


def lonlat_to_tile(lon, lat, z):
    n = 2 ** z
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n)
    return x, y


def tile_bounds_3857(x, y, z):
    size = 2 * ORIGIN / (2 ** z)
    left, top = -ORIGIN + x * size, ORIGIN - y * size
    return left, top - size, left + size, top  # W, S, E, N


def merc_to_lonlat(mx, my):
    lon = mx / ORIGIN * 180.0
    lat = math.degrees(2 * math.atan(math.exp(my / ORIGIN * math.pi)) - math.pi / 2)
    return lon, lat


def lonlat_to_merc(lon, lat):
    return lon / 180.0 * ORIGIN, math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)) / math.pi * ORIGIN


def crop_to_bbox(arr, b3857, bbox):
    """Cut the tile mosaic to exactly the search box (lon/lat), so the image sits inside the box lines."""
    h, w = arr.shape[:2]
    px, py = (b3857[2] - b3857[0]) / w, (b3857[3] - b3857[1]) / h
    (mx0, my0), (mx1, my1) = lonlat_to_merc(bbox[0], bbox[1]), lonlat_to_merc(bbox[2], bbox[3])
    c0 = max(0, int(round((mx0 - b3857[0]) / px)))
    c1 = min(w, int(round((mx1 - b3857[0]) / px)))
    r0 = max(0, int(round((b3857[3] - my1) / py)))
    r1 = min(h, int(round((b3857[3] - my0) / py)))
    out = arr[r0:r1, c0:c1]
    bounds = (b3857[0] + c0 * px, b3857[3] - r1 * py, b3857[0] + c1 * px, b3857[3] - r0 * py)
    return out, bounds


def box_around(lat, lon, size_m):
    """Square box of size_m metres centred on lat/lon -> (W, S, E, N) in degrees."""
    half = size_m / 2
    dlat = half / 111_320
    dlon = half / (111_320 * math.cos(math.radians(lat)))
    return lon - dlon, lat - dlat, lon + dlon, lat + dlat


# ----------------------------------------------------------------------------- 1. geocode
COUNTRY = "ps"   # the system works in Palestine only (the master plans come from GeoMOLG)
# rough boxes (W, S, E, N) of the West Bank and the Gaza Strip, for clicks on the map
PALESTINE_BOXES = [(34.88, 31.34, 35.58, 32.56), (34.21, 31.21, 34.57, 31.60)]


def in_palestine(lat, lon):
    return any(w <= lon <= e and s <= lat <= n for w, s, e, n in PALESTINE_BOXES)


SETTLEMENT_TYPES = {"city", "town", "village", "hamlet", "suburb", "neighbourhood", "quarter",
                    "locality", "isolated_dwelling", "municipality", "administrative", "residential"}


def bidi(text):
    """Keep an Arabic name in its own direction inside an English message (Unicode isolate)."""
    return f"\u2068{text}\u2069"


def geocode(query, limit=5):
    """Place name -> list of candidates [{name, lat, lon, bbox}] in Palestine (Nominatim API).
    Towns / villages / neighbourhoods first, so "عصيرة الشمالية" is the town and not a road
    that carries the same name. Only Palestine is searched (no same-name places abroad)."""
    base = {"q": query, "format": "jsonv2", "limit": limit, "accept-language": "ar,en", "countrycodes": COUNTRY}
    r = _get(NOMINATIM, params={**base, "featureType": "settlement"})
    if r is None:
        raise RuntimeError("Place search (Nominatim) is not reachable")
    hits = r.json()
    if not hits:                                  # not a town: any place (street, university, ...)
        time.sleep(1)                             # Nominatim allows 1 request per second
        r = _get(NOMINATIM, params=base)
        hits = r.json() if r is not None else []
    # settlements before roads/buildings, otherwise keep Nominatim's order
    hits = sorted(hits, key=lambda p: 0 if (p.get("addresstype") in SETTLEMENT_TYPES
                                            or p.get("type") in SETTLEMENT_TYPES) else 1)
    out = []
    for p in hits:
        s, n, w, e = map(float, p["boundingbox"])
        out.append({"name": p.get("display_name", query), "lat": float(p["lat"]), "lon": float(p["lon"]),
                    "bbox": [w, s, e, n], "type": p.get("type")})
    return out


# ----------------------------------------------------------------------------- 3. dates
def list_releases():
    """All Wayback releases, newest first: [(release_id, date)]. Cached for a day."""
    cache = CACHE / "wayback_releases.json"
    if cache.exists() and time.time() - cache.stat().st_mtime < 86400:
        data = json.loads(cache.read_text())
        return [(int(k), date.fromisoformat(v)) for k, v in data]
    r = _get(WAYBACK_CONFIG)
    if r is None:
        return FALLBACK_RELEASES
    out = []
    for rid, info in r.json().items():
        m = re.search(r"(\d{4}-\d{2}-\d{2})", info.get("itemTitle", ""))
        if m:
            out.append((int(rid), date.fromisoformat(m.group(1))))
    out.sort(key=lambda t: t[1], reverse=True)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps([(k, v.isoformat()) for k, v in out]))
    return out or FALLBACK_RELEASES


def holder(release, z, x, y):
    """Which release really stores this tile (Wayback keeps a tile only where it changed).
    Returns None when there is no imagery at this zoom."""
    r = _get(TILEMAP_URL.format(release=release, z=z, y=y, x=x), timeout=20)
    if r is None:
        return release
    try:
        info = r.json()
    except ValueError:
        return release
    if info.get("data", [1])[0] == 0:
        return None
    return int((info.get("select") or [release])[0])


def choose_dates(bbox, years_back=4, old_year=None, z=ZOOM, max_checks=40):
    """Pick the newest image and an older one that really differs, for the box centre."""
    rel = list_releases()
    dates = dict(rel)
    cx, cy = lonlat_to_tile((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2, z)

    new_id = holder(rel[0][0], z, cx, cy)
    if new_id is None:
        raise RuntimeError("No high-resolution imagery (zoom 18) for this place")
    new_date = dates.get(new_id, rel[0][1])

    # Target date for the old image: old_year, or years_back before the newest release.
    # Check releases closest to the target first (both directions), and only older than the new image.
    latest = rel[0][1]
    target = date(old_year, 6, 30) if old_year else date(latest.year - years_back, latest.month, 1)
    older = [(rid, d) for rid, d in rel if d < new_date]
    older.sort(key=lambda t: abs((t[1] - target).days))
    cand = older[:max_checks]
    with ThreadPoolExecutor(WORKERS) as pool:          # ask the tilemap API for all candidates at once
        holders = list(pool.map(lambda t: holder(t[0], z, cx, cy), cand))
    checked, seen = 0, {}
    for (rid, d), old_id in zip(cand, holders):        # still pick the one closest to the target
        checked += 1
        seen[d.isoformat()] = old_id
        if old_id and old_id != new_id:
            return {"new": {"release": new_id, "date": new_date.isoformat()},
                    "old": {"release": old_id, "date": dates.get(old_id, d).isoformat()},
                    "checked": checked}
    sharp = [k for k, v in seen.items() if v]
    raise RuntimeError(
        f"No older sharp image that differs from the newest ({new_date}). Checked {checked} of "
        f"{len(rel)} releases around {target}; sharp ones: {', '.join(sorted(sharp)[:6]) or 'none'}. "
        "This place may only have one high-resolution image so far - try another place or a bigger box.")


# ----------------------------------------------------------------------------- 4. download
def _tile(release, z, x, y):
    """One 256x256 RGB tile (disk cache -> tilemap -> tile API). None if missing."""
    f = TILE_DIR / str(release) / str(z) / f"{x}_{y}.jpg"
    if f.exists():
        return np.asarray(Image.open(f).convert("RGB"))
    src = holder(release, z, x, y)
    if src is None:
        return None
    r = _get(TILE_URL.format(release=src, z=z, y=y, x=x))
    if r is None:
        return None
    img = Image.open(io.BytesIO(r.content)).convert("RGB")
    f.parent.mkdir(parents=True, exist_ok=True)
    img.save(f, quality=92)
    return np.asarray(img)


def download(release, bbox, z=ZOOM, progress=None):
    """Mosaic of all tiles covering bbox -> (uint8 array HxWx3, (W, S, E, N) in EPSG:3857, missing)."""
    w, s, e, n = bbox
    x0, y0 = lonlat_to_tile(w, n, z)
    x1, y1 = lonlat_to_tile(e, s, z)
    jobs = [(x, y) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)]
    mosaic = np.zeros(((y1 - y0 + 1) * TILE, (x1 - x0 + 1) * TILE, 3), np.uint8)
    done = missing = 0
    with ThreadPoolExecutor(WORKERS) as pool:
        futs = {pool.submit(_tile, release, z, x, y): (x, y) for x, y in jobs}
        for fut in as_completed(futs):
            x, y = futs[fut]
            arr = fut.result()
            if arr is None:
                missing += 1
            else:
                r, c = (y - y0) * TILE, (x - x0) * TILE
                mosaic[r:r + TILE, c:c + TILE] = arr[:TILE, :TILE]
            done += 1
            if progress and (done % 8 == 0 or done == len(jobs)):
                progress(done, len(jobs))
    left, _, _, top = tile_bounds_3857(x0, y0, z)
    _, bottom, right, _ = tile_bounds_3857(x1, y1, z)
    return mosaic, (left, bottom, right, top), missing


# ----------------------------------------------------------------------------- 5. save
def save(arr, b3857, out_base: Path):
    """Write <out_base>.jpg + .jgw world file (EPSG:3857), and a GeoTIFF if rasterio exists."""
    out_base.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr).save(out_base.with_suffix(".jpg"), quality=88)
    h, w = arr.shape[:2]
    px, py = (b3857[2] - b3857[0]) / w, (b3857[3] - b3857[1]) / h
    out_base.with_suffix(".jgw").write_text(
        f"{px}\n0\n0\n{-py}\n{b3857[0] + px / 2}\n{b3857[3] - py / 2}\n")
    try:
        import rasterio
        from rasterio.transform import from_bounds
        with rasterio.open(out_base.with_suffix(".tif"), "w", driver="GTiff", width=w, height=h, count=3,
                           dtype="uint8", crs="EPSG:3857", transform=from_bounds(*b3857, w, h),
                           compress="deflate", photometric="RGB") as dst:
            dst.write(arr.transpose(2, 0, 1))
    except ImportError:
        pass


# ----------------------------------------------------------------------------- whole step, with progress
def aoi_id(bbox, old, new):
    key = f"v2|{[round(v, 5) for v in bbox]}|{old}|{new}"   # v2 = images cropped to the box
    return hashlib.sha1(key.encode()).hexdigest()[:12]


def fetch_imagery(query=None, lat=None, lon=None, size_m=800, years_back=4, old_year=None, label=None):
    """Generator of progress events (dicts). The last one has step='done' with the result.

    Event: {"step": <name>, "status": "running"|"ok"|"error", "message": <text>, ...}
    """
    size_m = max(100, min(float(size_m), MAX_SIZE_M))
    t0 = time.time()

    # 1-2. place -> area
    if lat is None or lon is None:
        yield {"step": "geocode", "status": "running", "message": f"Searching for '{query}'…"}
        hits = geocode(query, limit=1)
        if not hits:
            yield {"step": "geocode", "status": "error",
                   "message": f"Place not found in Palestine: '{query}'. Try another spelling, e.g. with the town name."}
            return
        lat, lon, name = hits[0]["lat"], hits[0]["lon"], hits[0]["name"]
        # the centre of a town = the middle of its bounding box when it is small enough
        w, s, e, n = hits[0]["bbox"]
        if (e - w) < 0.08 and (n - s) < 0.08:
            lat, lon = (s + n) / 2, (w + e) / 2
    else:
        if not in_palestine(lat, lon):
            yield {"step": "geocode", "status": "error",
                   "message": "This point is outside Palestine. The system works in the West Bank and Gaza only."}
            return
        name = label or f"{lat:.5f}, {lon:.5f}"     # label: name of a saved area
    bbox = box_around(lat, lon, size_m)
    yield {"step": "geocode", "status": "ok", "message": f"Found: {bidi(name)}",
           "name": name, "lat": lat, "lon": lon, "bbox": bbox, "size_m": size_m}

    # 3. dates
    yield {"step": "dates", "status": "running", "message": "Finding the image dates (Esri Wayback)…"}
    try:
        pair = choose_dates(bbox, years_back=years_back, old_year=old_year)
    except RuntimeError as e:
        yield {"step": "dates", "status": "error", "message": str(e)}
        return
    # cache hit?
    aid = aoi_id(bbox, pair["old"]["release"], pair["new"]["release"])
    out = AOI_DIR / aid
    meta_f = out / "meta.json"
    # small info file right away, so the page can load the master plan / OSM of the area during the downloads
    out.mkdir(parents=True, exist_ok=True)
    (out / "info.json").write_text(json.dumps({"id": aid, "name": name, "lat": lat, "lon": lon, "bbox": bbox,
                                               "old": pair["old"], "new": pair["new"]}, ensure_ascii=False),
                                   encoding="utf-8")
    yield {"step": "dates", "status": "ok", "message": f"Old image {pair['old']['date']}, new image {pair['new']['date']}"
                                                       f" (checked {pair.get('checked', 1)} releases)",
           "id": aid, **pair}

    if meta_f.exists():
        meta = json.loads(meta_f.read_text(encoding="utf-8"))
        for label in ("old", "new"):              # put them on the map right away
            yield {"step": f"download_{label}", "status": "ok", "message": f"{meta[label]['date']} image (cache)",
                   "image": meta[label]}
        yield {"step": "done", "status": "ok", "message": f"Ready in {time.time() - t0:.1f} s", "result": meta}
        return

    # 4-5. download + save both dates
    result = {"id": aid, "name": name, "lat": lat, "lon": lon, "bbox": bbox, "size_m": size_m,
              "created": datetime.now().isoformat(timespec="seconds"), "source": "Esri World Imagery Wayback"}
    for label in ("old", "new"):
        rid, d = pair[label]["release"], pair[label]["date"]
        yield {"step": f"download_{label}", "status": "running", "message": f"Downloading the {d} image…"}
        # download in a thread so we can report tile progress while it runs
        q = queue.Queue()
        with ThreadPoolExecutor(1) as one:
            fut = one.submit(download, rid, bbox, ZOOM, lambda i, nmax: q.put((i, nmax)))
            while not fut.done() or not q.empty():
                try:
                    i, nmax = q.get(timeout=0.4)
                    yield {"step": f"download_{label}", "status": "running",
                           "message": f"Downloading the {d} image… {i}/{nmax} tiles", "progress": i / nmax}
                except queue.Empty:
                    pass
            arr, b, missing = fut.result()
        arr, b = crop_to_bbox(arr, b, bbox)          # keep only what is inside the search box
        save(arr, b, out / label)
        (w_, s_), (e_, n_) = merc_to_lonlat(b[0], b[1]), merc_to_lonlat(b[2], b[3])
        result[label] = {"date": d, "release": rid, "url": f"/aoi/{aid}/{label}.jpg",
                         "bounds": [[s_, w_], [n_, e_]], "width": arr.shape[1], "height": arr.shape[0],
                         "missing_tiles": missing}
        msg = f"{d} image: {arr.shape[1]} x {arr.shape[0]} px"
        if missing:
            msg += f" ({missing} tiles missing)"
        yield {"step": f"download_{label}", "status": "ok", "message": msg, "image": result[label]}

    meta_f.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    yield {"step": "done", "status": "ok", "message": f"Ready in {time.time() - t0:.1f} s", "result": result}


# ----------------------------------------------------------------------------- CLI test
def main():
    p = argparse.ArgumentParser(description="Download two dates of imagery for a searched place")
    p.add_argument("query", nargs="?", help="place name, e.g. 'Rafidia, Nablus'")
    p.add_argument("--lat", type=float)
    p.add_argument("--lon", type=float)
    p.add_argument("--size", type=float, default=800, help="box size in metres (max 2000)")
    p.add_argument("--years-back", type=int, default=4)
    p.add_argument("--old-year", type=int)
    a = p.parse_args()
    if not a.query and (a.lat is None or a.lon is None):
        p.error("give a place name or --lat and --lon")
    for ev in fetch_imagery(a.query, a.lat, a.lon, a.size, a.years_back, a.old_year):
        print(f"[{ev['step']:>12}] {ev['status']:<7} {ev['message']}")
        if ev["step"] == "done":
            print("Saved in", AOI_DIR / ev["result"]["id"])


if __name__ == "__main__":
    main()
