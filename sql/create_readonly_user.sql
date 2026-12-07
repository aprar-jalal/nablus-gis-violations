-- Read-only database user for the MCP server (the AI can read, never change or delete).
-- 1) Replace CHANGE_ME with a password you choose.  2) Run in pgAdmin on database palestine_gis.
CREATE ROLE gis_reader LOGIN PASSWORD 'CHANGE_ME';
GRANT CONNECT ON DATABASE palestine_gis TO gis_reader;
GRANT USAGE ON SCHEMA public TO gis_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO gis_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO gis_reader;
ALTER ROLE gis_reader SET default_transaction_read_only = on;
ALTER ROLE gis_reader SET statement_timeout = '20s';
