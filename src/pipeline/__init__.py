"""Analysis pipeline: imagery on demand, building detection, change detection.

PostgreSQL/PostGIS on Windows sets PROJ_LIB / PROJ_DATA (and sometimes GDAL_DATA) to its own,
older copy of the projection database. rasterio and pyproj then fail with
"proj.db contains DATABASE.LAYOUT.VERSION.MINOR = 2 whereas a number >= 6 is expected".
They ship their own, correct copy, so we drop those settings for this program only
(nothing changes for PostgreSQL itself). This runs before rasterio is imported.
"""
import os

for _var in ("PROJ_LIB", "PROJ_DATA", "GDAL_DATA"):
    _val = os.environ.get(_var, "")
    if _var in os.environ and (not _val.strip() or "postgres" in _val.lower() or "postgis" in _val.lower()):
        os.environ.pop(_var, None)
