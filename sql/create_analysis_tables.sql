-- Tables for the live search (step 4): every searched place, its process log and its buildings.
-- Run ONCE in pgAdmin on database palestine_gis (as postgres).
--   1) Replace CHANGE_ME below with a password you choose for gis_writer.
--   2) Put the same password in .env:  PGWRITER_USER=gis_writer  PGWRITER_PASSWORD=...
--
-- gis_writer can only add / replace rows in these three tables (the dashboard saves each search).
-- gis_reader (the AI / MCP server) can only read them.

-- one row per analysed box
CREATE TABLE IF NOT EXISTS public.analyses (
    analysis_id   text PRIMARY KEY,                 -- same id as the folder data/cache/aoi/<id>
    place_name    text,                             -- name found by the place search (or "lat, lon")
    lat           double precision,
    lon           double precision,
    size_m        real,                             -- box size in metres
    old_date      date,                             -- date of the old image (Esri Wayback)
    new_date      date,                             -- date of the new image
    old_release   integer,
    new_release   integer,
    quality       text,                             -- accurate (4 geoai runs) / fast (1 run)
    device        text,                             -- CPU or GPU name
    n_new         integer,
    n_uncertain   integer,
    n_unchanged   integer,
    n_red         integer,
    n_yellow      integer,
    n_green       integer,
    new_area_m2   real,
    plan_found    boolean,                          -- approved master plan (GeoMOLG) in the box?
    communities   text,                             -- master-plan communities, e.g. "طلوزة (1989)"
    summary       text,
    risk_summary  text,
    image_old     text,                             -- file paths of the two images
    image_new     text,
    seconds       integer,                          -- processing time
    created_at    timestamptz DEFAULT now(),
    geom          geometry(Polygon, 28191)          -- the analysed box
);
CREATE INDEX IF NOT EXISTS analyses_geom_idx ON public.analyses USING gist (geom);

-- the process log: one row per step, as shown in the dashboard
CREATE TABLE IF NOT EXISTS public.analysis_steps (
    id           bigserial PRIMARY KEY,
    analysis_id  text REFERENCES public.analyses ON DELETE CASCADE,
    step_no      integer,
    step         text,                              -- geocode, dates, download_old, ..., risk
    status       text,                              -- ok / error
    message      text,
    created_at   timestamptz DEFAULT now()
);
CREATE INDEX IF NOT EXISTS analysis_steps_aid_idx ON public.analysis_steps (analysis_id);

-- every building found in the new image, with change type and risk
CREATE TABLE IF NOT EXISTS public.analysis_buildings (
    analysis_id          text REFERENCES public.analyses ON DELETE CASCADE,
    building_id          integer,
    change_type          text,                      -- new / uncertain / unchanged
    risk                 text,                      -- Red / Yellow / Green / no plan / -
    risk_score           integer,                   -- 0-100 %
    area_m2              real,
    zone                 text,                      -- master-plan land use
    community            text,
    plan_year            text,
    plan_ref             text,
    restricted_zone      text,
    restricted_share     real,
    outside_plan_share   real,
    dist_approved_road_m real,
    certainty            real,
    severity             real,
    size_factor          real,
    plan_clarity         real,
    similarity           real,
    old_natural          real,
    new_natural          real,
    old_detected         boolean,
    reason_ar            text,
    reason_en            text,
    change_reason_ar     text,
    change_reason_en     text,
    geom                 geometry(MultiPolygon, 28191),
    PRIMARY KEY (analysis_id, building_id)
);
CREATE INDEX IF NOT EXISTS analysis_buildings_geom_idx ON public.analysis_buildings USING gist (geom);

-- writer user for the dashboard
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'gis_writer') THEN
        CREATE ROLE gis_writer LOGIN PASSWORD 'CHANGE_ME';
    END IF;
END $$;
GRANT CONNECT ON DATABASE palestine_gis TO gis_writer;
GRANT USAGE ON SCHEMA public TO gis_writer;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.analyses, public.analysis_steps, public.analysis_buildings TO gis_writer;
GRANT USAGE ON SEQUENCE public.analysis_steps_id_seq TO gis_writer;
GRANT SELECT ON public.spatial_ref_sys TO gis_writer;
ALTER ROLE gis_writer SET statement_timeout = '60s';

-- the AI (MCP server) reads them
GRANT SELECT ON public.analyses, public.analysis_steps, public.analysis_buildings TO gis_reader;
