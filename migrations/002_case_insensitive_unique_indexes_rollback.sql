-- Rollback for 002_case_insensitive_unique_indexes.sql
-- Removes ONLY the three case-insensitive unique indexes.
-- Does not delete any rows from users, regions, plants, or readings.

BEGIN;

DROP INDEX IF EXISTS uq_plants_region_name_lower;
DROP INDEX IF EXISTS uq_regions_name_lower;
DROP INDEX IF EXISTS uq_users_username_lower;

COMMIT;
