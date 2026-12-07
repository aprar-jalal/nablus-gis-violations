# Nablus GIS — Urban Expansion & Potential Building Violations

Graduation project (An-Najah National University, Spatial Data Analysis).
It detects new buildings in Nablus from satellite images of **2022 and 2026**, checks each one against the
**approved master plan** (GeoMOLG), gives it a **0–100 % violation-risk score** (Red / Yellow / Green), and
adds an AI assistant (MCP server + RAG over the Palestinian planning laws + a local LLM) that answers planning
questions in Arabic.

> The system flags **potential** violations only. A real violation can only be confirmed by the municipality
> (permits, field visit).

![Study area in QGIS: 2026 image, master-plan land use, OSM layers and risk labels](docs/preview_study_area.png)

---

## 1. Open the map in QGIS (no setup needed)

1. Install **QGIS 3.34 or newer** (made with QGIS 3.44 LTR): <https://qgis.org/download/>
2. Get this repo: green **Code** button → **Download ZIP**, then unzip it
   (or `git clone https://github.com/aprar-jalal/nablus-gis-violations.git`).
3. Double-click **`nablus_violations.qgz`** (or QGIS → Project → Open).

That's it. Every layer is read from files inside this folder with relative paths, so the project works from any
folder on any computer. Only the **OpenStreetMap** background needs internet.

| Layer in QGIS | File |
|---|---|
| 2022, 2026 (satellite images, 0.5 m, EPSG:28191) | `data/processed/2022/2022.tif`, `data/processed/2026/2026.tif` |
| Risk 2022-2026 (Red / Yellow / Green + score labels) | `data/processed/risk_v5_2022_2026.gpkg` |
| changes_v3 (new / uncertain / unchanged buildings) | `data/processed/changes_v3_2022_2026.gpkg` |
| study_area (yellow box) | `data/raw/vectors/study_area.gpkg` |
| landuse, nablus_boundary, osm_roads, osm_schools, osm_health, osm_parks | `data/gis/palestine_gis.gpkg` |

`data/gis/palestine_gis.gpkg` is a copy of the PostGIS database tables, so the project opens **without
PostgreSQL**. Coordinate system: **EPSG:28191 (Palestine 1923 / Palestine Grid, metres)**.

> If QGIS shows a "Handle Unavailable Layers" window, the folder was probably not unzipped fully — unzip the
> whole repo and open the project from inside it.

---

## 2. Results in short

- Study area: Al-Juneid, next to An-Najah's new campus (~1.5 km²).
- 14 new buildings detected between 2022 and 2026 (13 real after visual check).
- Risk: 2 Red (e.g. **#104, 80 %**: new building on a planned road), 8 Yellow, the rest Green.
- Nablus master plan: plan N019 (2013), 3,002 zones, 29.8 km².

---

## 3. Optional: PostGIS database (for the AI tools)

Needed only for the MCP server / dashboard, not for the map.

1. Install PostgreSQL 14+ with PostGIS, create a database `palestine_gis`, run `CREATE EXTENSION postgis;`
2. In QGIS: Browser → PostgreSQL → New Connection named **`palestine_gis`** (localhost, 5432).
3. Open `nablus_violations.qgz`, then in the QGIS Python console run:
   ```python
   exec(open(QgsProject.instance().homePath() + "/src/load_to_postgis.py", encoding="utf-8").read())
   ```
   This loads 8 tables + `layer_catalogue` (source, date and licence of every layer).
4. Create the read-only user for the AI: `sql/create_readonly_user.sql` (choose your own password).

## 4. Optional: MCP server, RAG and dashboard

```bash
python -m venv .venv
.venv\Scripts\pip install -r src\mcp_server\requirements.txt      # Windows
copy env.example .env                                              # then put your gis_reader password in .env
.venv\Scripts\python src\mcp_server\server.py --selftest           # 8/8 tests should pass
```

- **LLM:** install [Ollama](https://ollama.com/download), then `ollama pull qwen2.5:7b` and `ollama pull bge-m3`.
- **RAG:** the law index is already built (`data/rag/chunks.json`, `embeddings.npy`). To rebuild it:
  `.venv\Scripts\python src\rag\ingest.py`. Put extra PDFs (e.g. Nablus plan rules) in `data/docs/`.
- **Dashboard:** `.venv\Scripts\python src\dashboard\app.py` → open <http://127.0.0.1:8000>
  (Arabic chat + map + KPIs; the chat needs Ollama and the database).

Never commit `.env` — it holds your database password (it is in `.gitignore`).

---

## 5. Repo layout

```
nablus_violations.qgz        QGIS project (open this)
data/
  gis/palestine_gis.gpkg     PostGIS tables as a GeoPackage (land use, boundary, OSM, risk)
  raw/imagery/               original Esri Wayback downloads (EPSG:3857)
  raw/vectors/               study area, Nablus master plan, OSM extract, roads, boundary
  processed/                 clipped images (EPSG:28191), building detections, change and risk results, check images
  rag/                       RAG index of the planning laws
src/
  download_imagery.py, preprocess.py, detect_buildings.py, verify_change.py, risk_check.py   detection pipeline
  get_nablus_osm.py, get_nablus_boundary.py, get_geomolg_admin.py, load_to_postgis.py         data foundation (run in QGIS)
  style_*.py                 QGIS styling scripts
  mcp_server/server.py       MCP server (10 read-only tools)
  rag/                       law download, chunking, hybrid search
  dashboard/                 FastAPI + Leaflet Arabic dashboard
notebooks/detect_buildings_colab.ipynb   building detection on Google Colab (GPU)
sql/                         PostGIS SQL (read-only user, checks)
docs/                        preview image
```

**Not included:** `data/raw/vectors/master_plan.gpkg` (all 57,118 GeoMOLG plan zones of Palestine, 163 MB — over
GitHub's 100 MB limit; not needed by the project). Download it from the GeoMOLG ArcGIS REST service
`UrbanMasterPlans_Approved_03/MapServer/1` if you need other cities.

## 6. Data sources and credits

| Data | Source | Terms |
|---|---|---|
| Satellite images 2022 / 2026 | Esri World Imagery Wayback | © Esri and its data providers — academic use only |
| Approved master plan (land use) | GeoMOLG, Ministry of Local Government | Public portal — cite the Ministry |
| Roads, schools, health, parks, buildings | OpenStreetMap (5 Dec 2026) | © OpenStreetMap contributors, ODbL 1.0 |
| Planning laws (RAG) | Al-Maqam legal database, An-Najah University | Public legislation |

OSM buildings are **incomplete** in Nablus — do not use them for building counts.
