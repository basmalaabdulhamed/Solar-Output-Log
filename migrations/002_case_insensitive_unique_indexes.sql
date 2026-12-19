-- Phase 3 Hardening Migration: Case-Insensitive Unique Indexes
-- Additive & idempotent for PostgreSQL.
-- Leaves 001_user_admin_schema.sql and all existing readings rows untouched.
--
-- Pre-check (run before applying if data already exists):
--   SELECT LOWER(username), COUNT(*) FROM users GROUP BY LOWER(username) HAVING COUNT(*) > 1;
--   SELECT LOWER(name), COUNT(*) FROM regions GROUP BY LOWER(name) HAVING COUNT(*) > 1;
--   SELECT region_id, LOWER(name), COUNT(*) FROM plants GROUP BY region_id, LOWER(name) HAVING COUNT(*) > 1;

BEGIN;

CREATE UNIQUE INDEX IF NOT EXISTS uq_users_username_lower
    ON users (LOWER(username));

CREATE UNIQUE INDEX IF NOT EXISTS uq_regions_name_lower
    ON regions (LOWER(name));

CREATE UNIQUE INDEX IF NOT EXISTS uq_plants_region_name_lower
    ON plants (region_id, LOWER(name));

COMMIT;
