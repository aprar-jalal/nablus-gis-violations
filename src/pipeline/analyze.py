"""Search a place -> images (API) -> buildings -> which ones are new. Streams every step.

    steps 1-4  imagery.fetch_imagery     place, dates, download old + new image
    step 5     detect.detect_buildings   buildings in the NEW image (geoai)
    step 6     detect.detect_buildings   buildings in the OLD image (helps avoid false "new")
    step 7     change.classify           new / unchanged / uncertain + reason (verify_change rules)
    step 8     risk.assess_area          master plan check: Red / Yellow / Green + risk % (risk_check rules)

The buildings found by geoai are sent to the map right after each detection (blue outlines),
and replaced by the final, risk-coloured result at the end.

Results are saved beside the images in data/cache/aoi/<id>/:
    buildings.gpkg     all buildings with change_type (EPSG:3857)
    buildings.geojson  same, in lon/lat for the map
and a second search of the same box is served from there.

Test from the project folder (venv active):
    python src\\pipeline\\analyze.py "Rafidia, Nablus" --size 500
"""
import argparse
import json
import queue
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pipeline import detect  # noqa: E402
from pipeline.imagery import AOI_DIR, fetch_imagery, lonlat_to_merc  # noqa: E402


def _with_heartbeat(step, message, fn, *args, **kw):
    """Run fn in a thread; yield a 'running' event every 2 s (elapsed time, optional progress).
    The function's return value is in the last event under 'value'."""
    q = queue.Queue()
    kw_cb = kw.pop("progress_kw", None)
    if kw_cb:
        kw[kw_cb] = lambda i, n: q.put((i, n))
    t0 = time.time()
    with ThreadPoolExecutor(1) as one:
        fut = one.submit(fn, *args, **kw)
        last = (None, None)
        while not fut.done():
            try:
                last = q.get(timeout=2)
            except queue.Empty:
                pass
            ev = {"step": step, "status": "running", "message": f"{message} {time.time() - t0:.0f} s"}
            if last[0] is not None:
                ev["message"] += f" · {last[0]}/{last[1]}"
                ev["progress"] = last[0] / last[1]
            yield ev
        yield {"step": step, "status": "_value", "value": fut.result(), "seconds": time.time() - t0}


def _ensure_tif(out: Path, label: str, info: dict):
    """GeoTIFF of old/new image for the detector (older caches only have the .jpg)."""
    tif = out / f"{label}.tif"
    if tif.exists():
        return tif
    import numpy as np
    import rasterio
    from PIL import Image
    from rasterio.transform import from_bounds
    arr = np.asarray(Image.open(out / f"{label}.jpg").convert("RGB"))
    (s, w), (n, e) = info["bounds"]
    (x0, y0), (x1, y1) = lonlat_to_merc(w, s), lonlat_to_merc(e, n)
    h, wd = arr.shape[:2]
    with rasterio.open(tif, "w", driver="GTiff", width=wd, height=h, count=3, dtype="uint8", crs="EPSG:3857",
                       transform=from_bounds(x0, y0, x1, y1, wd, h), photometric="RGB") as dst:
        dst.write(arr.transpose(2, 0, 1))
    return tif


def _layer(gdf, path: Path, aid: str):
    """Save buildings as lon/lat GeoJSON for the map and return its URL."""
    path.write_text(gdf.to_crs(4326).to_json(drop_id=True), encoding="utf-8")
    return f"/aoi/{aid}/{path.name}"


def _risk_step(b, out_dir):
    """Step 8: master plan check. Yields events; the last one has status '_value' = (b, info)."""
    from pipeline.risk import assess_area
    for ev in _with_heartbeat("risk", "Checking the approved master plan (GeoMOLG) and scoring the risk…",
                              assess_area, b):
        if ev["status"] == "_value":
            yield {"status": "_value", "value": ev["value"]}
        else:
            yield ev


def analyze_area(query=None, lat=None, lon=None, size_m=800, years_back=4, old_year=None, detect_old=True,
                 quality="accurate", label=None):
    """Run the analysis (_analyze_area) and save the result to PostGIS at the end (step 9).
    Saving needs PGWRITER_USER / PGWRITER_PASSWORD in .env (sql/create_analysis_tables.sql);
    without them the search works the same and only the files in data/cache/aoi/ are kept."""
    from pipeline import store
    steps = []
    for ev in _analyze_area(query, lat, lon, size_m, years_back, old_year, detect_old, quality, label):
        if ev.get("status") in ("ok", "error") and ev.get("step") != "done":
            steps.append({"step": ev["step"], "status": ev["status"], "message": ev.get("message", "")})
        if ev.get("step") == "done" and ev.get("result", {}).get("analysis"):
            result = ev["result"]
            meta_f = AOI_DIR / result["id"] / "meta.json"
            cached = any(st["message"].startswith("Already analysed") for st in steps)
            if cached and result.get("steps"):
                steps = result["steps"]                    # keep the log of the run that produced the result
            elif not cached and meta_f.exists():           # remember the full log for later saves
                meta = json.loads(meta_f.read_text(encoding="utf-8"))
                meta["steps"] = steps
                meta_f.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
            yield from _save_step(store, result, steps)
        yield ev


def _save_step(store, result, steps):
    """Step 9: save to PostGIS (not fatal if it fails)."""
    if not store.configured():
        yield {"step": "save", "status": "error",
               "message": "Not saved to the database: add PGWRITER_USER / PGWRITER_PASSWORD to .env "
                          "(run sql/create_analysis_tables.sql first). Files are kept in data/cache/aoi/."}
        return
    yield {"step": "save", "status": "running", "message": "Saving to PostGIS…"}
    try:
        import geopandas as gpd
        f = AOI_DIR / result["id"] / "buildings.gpkg"
        b = gpd.read_file(f) if f.exists() else None
        n = store.save(result, b, steps)
        yield {"step": "save", "status": "ok",
               "message": f"Saved to PostGIS: analysis {result['id']} with {n} buildings "
                          f"(tables analyses, analysis_buildings, analysis_steps)"}
    except Exception as e:
        yield {"step": "save", "status": "error", "message": f"Not saved to the database: {type(e).__name__}: {e}"}


def _analyze_area(query=None, lat=None, lon=None, size_m=800, years_back=4, old_year=None, detect_old=True,
                  quality="accurate", label=None):
    """quality: "accurate" (4 rotated runs of geoai on the new image) or "fast" (1 run)."""
    quality = quality if quality in detect.ROTATIONS else "accurate"
    result = None
    for ev in fetch_imagery(query, lat, lon, size_m, years_back, old_year, label):
        if ev["step"] == "done":
            result = ev["result"]
            break
        yield ev
        if ev["status"] == "error":
            return
    if result is None:
        return

    t0 = time.time()
    out = AOI_DIR / result["id"]
    meta_f = out / "meta.json"
    gj = out / "buildings.geojson"
    url = f"/aoi/{result['id']}/buildings.geojson"

    # analysed before? -> straight from the cache
    prev = result.get("analysis", {})
    # An area that was analysed before is always reused (also older runs without the quality/detector fields);
    # it is only redone when the earlier run was the "fast" mode and "accurate" is asked for now.
    upgrade = prev.get("quality") == "fast" and quality == "accurate"
    if gj.exists() and "risk" in prev and not upgrade:
        yield {"step": "risk", "status": "ok", "message": "Already analysed (cache): " + result["analysis"]["risk"]}
        yield {"step": "done", "status": "ok", "message": "Ready", "result": {**result, "buildings_url": url}}
        return

    ready, dev = detect.status()
    if not ready:
        yield {"step": "detect_new", "status": "error", "message": dev}
        yield {"step": "done", "status": "ok", "message": "Images ready – building detection is not installed yet",
               "result": result}
        return

    import geopandas as gpd
    from pipeline.change import classify

    new_tif, old_tif = _ensure_tif(out, "new", result["new"]), _ensure_tif(out, "old", result["old"])
    lat_c = result["lat"]

    # 5. buildings in the new image
    new_b = None
    runs = detect.ROTATIONS[quality]
    for ev in _with_heartbeat("detect_new", f"Detecting buildings in the {result['new']['date']} image on {dev}"
                              f" ({quality}: {runs} run{'s' if runs > 1 else ''})…",
                              detect.detect_buildings, new_tif, out / "detect_new.gpkg", lat_c,
                              quality=quality, progress_kw="progress"):
        if ev["status"] == "_value":
            new_b = ev["value"]
            yield {"step": "detect_new", "status": "ok",
                   "message": f"{len(new_b)} buildings in the {result['new']['date']} image ({ev['seconds']:.0f} s)",
                   "layer_url": _layer(new_b, out / "detected_new.geojson", result["id"]) if len(new_b) else None}
        else:
            yield ev
    if new_b is None or not len(new_b):
        yield {"step": "detect_new", "status": "error", "message": "No buildings found in the new image"}
        yield {"step": "done", "status": "ok", "message": "Images ready – no buildings found", "result": result}
        return

    # 6. buildings in the old image (optional)
    old_b = None
    if detect_old:
        for ev in _with_heartbeat("detect_old", f"Detecting buildings in the {result['old']['date']} image on {dev} (fast)…",
                                  detect.detect_buildings, old_tif, out / "detect_old.gpkg", lat_c,
                                  quality="fast", progress_kw="progress"):
            if ev["status"] == "_value":
                old_b = ev["value"]
                yield {"step": "detect_old", "status": "ok",
                       "message": f"{len(old_b)} buildings in the {result['old']['date']} image ({ev['seconds']:.0f} s)",
                       "layer_url": _layer(old_b, out / "detected_old.geojson", result["id"]) if len(old_b) else None}
            else:
                yield ev

    # 7. which are new?
    b = None
    for ev in _with_heartbeat("change", "Comparing every building with the old image…",
                              classify, new_b, old_b, new_tif, old_tif, lat_c, progress_kw="progress"):
        if ev["status"] == "_value":
            b = ev["value"]
        else:
            yield ev
    counts = b["change_type"].value_counts().to_dict()
    n_new, n_unc, n_same = counts.get("new", 0), counts.get("uncertain", 0), counts.get("unchanged", 0)
    new_area = float(b.loc[b.change_type == "new", "area_m2"].sum())
    summary = f"{n_new} new ({new_area:.0f} m²), {n_unc} uncertain, {n_same} unchanged"
    yield {"step": "change", "status": "ok", "message": summary}

    # 8. master plan + risk
    info = {"plan": False}
    try:
        for ev in _risk_step(b, out):
            if ev["status"] == "_value":
                b, info = ev["value"]
            else:
                yield ev
        if info["plan"]:
            rc = b["risk"].value_counts().to_dict()
            comm = ", ".join(f"\u2068{c['name']}\u2069 ({c['year']})" for c in info["communities"][:2])
            risk_summary = f"{rc.get('Red', 0)} Red, {rc.get('Yellow', 0)} Yellow, {rc.get('Green', 0)} Green"
            yield {"step": "risk", "status": "ok", "message": f"Master plan: {comm} · {risk_summary}"}
        else:
            risk_summary = "no approved master plan here"
            yield {"step": "risk", "status": "error",
                   "message": "No approved master plan for this area in the GeoMOLG data – showing new buildings only"}
    except Exception as e:
        risk_summary = f"plan check failed: {e}"
        yield {"step": "risk", "status": "error", "message": f"Master plan check failed: {type(e).__name__}: {e}"}

    # save
    if (out / "buildings.gpkg").exists():
        (out / "buildings.gpkg").unlink()
    b.to_file(out / "buildings.gpkg", driver="GPKG")
    gj.write_text(b.to_crs(4326).to_json(drop_id=True), encoding="utf-8")
    result["analysis"] = {"new": n_new, "uncertain": n_unc, "unchanged": n_same, "new_area_m2": round(new_area),
                          "summary": summary, "risk": risk_summary, "plan": info, "quality": quality, "detector": detect.VERSION,
                          "device": dev, "seconds": round(time.time() - t0)}
    meta_f.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    yield {"step": "done", "status": "ok", "message": f"Ready – {summary} · {risk_summary}",
           "result": {**result, "buildings_url": url}}


def main():
    p = argparse.ArgumentParser(description="Search a place and find its new buildings")
    p.add_argument("query", nargs="?")
    p.add_argument("--lat", type=float)
    p.add_argument("--lon", type=float)
    p.add_argument("--size", type=float, default=800)
    p.add_argument("--no-old", action="store_true", help="skip detection in the old image (faster)")
    p.add_argument("--fast", action="store_true", help="1 geoai run instead of 4 (faster, finds fewer buildings)")
    a = p.parse_args()
    if not a.query and (a.lat is None or a.lon is None):
        p.error("give a place name or --lat and --lon")
    last = None
    for ev in analyze_area(a.query, a.lat, a.lon, a.size, detect_old=not a.no_old,
                           quality="fast" if a.fast else "accurate"):
        if ev["status"] == "running" and ev["step"] == last:
            print(f"\r[{ev['step']:>12}] {ev['message']:<70}", end="", flush=True)
            continue
        print(f"\n[{ev['step']:>12}] {ev['status']:<7} {ev['message']}", end="", flush=True)
        last = ev["step"]
        if ev["step"] == "done":
            print("\nSaved in", AOI_DIR / ev["result"]["id"])


if __name__ == "__main__":
    main()
