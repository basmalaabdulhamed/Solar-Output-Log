-- Rollback for 001_user_admin_schema.sql
--
-- WARNING — DESTRUCTIVE FOR POST-MIGRATION DATA:
--   * Dropping readings.user_id, readings.region_id, and readings.plant_id
--     permanently deletes all user/region/plant associations on readings.
--   * Dropping plants, regions, and users permanently deletes all accounts,
--     roles, regions, and solar plants created after Phase 1 was applied.
--   * Pre-existing readings rows and their original columns (reading_date,
--     panel_name, output_kwh, note, weather columns) are preserved.
--
-- REQUIRED BEFORE RUNNING:
--   1. Take a full backup: pg_dump -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -Fc "$DB_NAME" > backup_before_rollback.dump
--   2. Explicitly confirm by running:
--      psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -v ON_ERROR_STOP=1 \
--           -c "SET app.confirm_destructive_rollback = 'YES';" \
--           -f migrations/001_user_admin_schema_rollback.sql

BEGIN;

DO $$
BEGIN
    IF COALESCE(current_setting('app.confirm_destructive_rollback', true), '') <> 'YES' THEN
        RAISE EXCEPTION
            'Destructive rollback aborted. Take a pg_dump backup first, then set app.confirm_destructive_rollback = ''YES'' in the same session to proceed.';
    END IF;
END $$;

DROP INDEX IF EXISTS idx_readings_reading_date;
DROP INDEX IF EXISTS idx_readings_plant_id;
DROP INDEX IF EXISTS idx_readings_region_id;
DROP INDEX IF EXISTS idx_readings_user_id;

ALTER TABLE readings DROP CONSTRAINT IF EXISTS fk_readings_plant_id;
ALTER TABLE readings DROP CONSTRAINT IF EXISTS fk_readings_region_id;
ALTER TABLE readings DROP CONSTRAINT IF EXISTS fk_readings_user_id;

-- DESTRUCTIVE: drops user/region/plant associations recorded after Phase 1
ALTER TABLE readings DROP COLUMN IF EXISTS plant_id;
ALTER TABLE readings DROP COLUMN IF EXISTS region_id;
ALTER TABLE readings DROP COLUMN IF EXISTS user_id;

-- DESTRUCTIVE: drops all post-Phase-1 plants, regions, and user accounts
DROP INDEX IF EXISTS idx_plants_region_id;
DROP TABLE IF EXISTS plants;
DROP TABLE IF EXISTS regions;
DROP TABLE IF EXISTS users;

COMMIT;
