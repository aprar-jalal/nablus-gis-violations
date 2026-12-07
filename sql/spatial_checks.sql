-- Step 5 – first spatial checks (run after loading the layers with load_to_postgis.py)
-- Tables expected: building_changes, master_plan, land_use, roads
-- Rename columns (e.g. land_use.use_type) to match your real data.

-- Spatial indexes
CREATE INDEX IF NOT EXISTS building_changes_gix ON building_changes USING GIST (geom);
CREATE INDEX IF NOT EXISTS master_plan_gix ON master_plan USING GIST (geom);
CREATE INDEX IF NOT EXISTS land_use_gix ON land_use USING GIST (geom);
CREATE INDEX IF NOT EXISTS roads_gix ON roads USING GIST (geom);

-- New/expanded buildings with their spatial checks
SELECT
  b.new_id,
  b.change_type,
  round(b.added_area_m2::numeric, 1)                                  AS added_area_m2,
  EXISTS (SELECT 1 FROM master_plan m WHERE ST_Within(b.geom, m.geom)) AS inside_master_plan,
  (SELECT l.use_type FROM land_use l
     WHERE ST_Intersects(b.geom, l.geom)
     ORDER BY ST_Area(ST_Intersection(b.geom, l.geom)) DESC LIMIT 1)   AS land_use,
  EXISTS (SELECT 1 FROM roads r WHERE ST_Intersects(b.geom, r.geom))   AS overlaps_road
FROM building_changes b
WHERE b.change_type IN ('new', 'expanded');
