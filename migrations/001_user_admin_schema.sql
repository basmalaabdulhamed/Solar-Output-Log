-- Phase 1 Migration: User/Admin, Regions, Plants, and Readings Ownership
-- Backward-compatible & idempotent for PostgreSQL.
-- Preserves all existing readings rows (new foreign-key columns are nullable).

BEGIN;

-- 1. Users table (authentication and role-based access control)
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    username VARCHAR(80) NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role VARCHAR(20) NOT NULL DEFAULT 'user',
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_users_role CHECK (role IN ('admin', 'user'))
);

-- 2. Regions table
CREATE TABLE IF NOT EXISTS regions (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 3. Plants / stations associated with regions
CREATE TABLE IF NOT EXISTS plants (
    id SERIAL PRIMARY KEY,
    region_id INTEGER NOT NULL REFERENCES regions(id) ON DELETE RESTRICT,
    name VARCHAR(120) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_plants_region_name UNIQUE (region_id, name)
);

CREATE INDEX IF NOT EXISTS idx_plants_region_id ON plants(region_id);

-- 4. Extend existing readings table with nullable associations
-- Existing historical / Kaggle rows remain valid with NULL user_id, region_id, and plant_id.
ALTER TABLE readings
    ADD COLUMN IF NOT EXISTS user_id INTEGER;

ALTER TABLE readings
    ADD COLUMN IF NOT EXISTS region_id INTEGER;

ALTER TABLE readings
    ADD COLUMN IF NOT EXISTS plant_id INTEGER;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_readings_user_id'
          AND conrelid = 'readings'::regclass
    ) THEN
        ALTER TABLE readings
            ADD CONSTRAINT fk_readings_user_id
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_readings_region_id'
          AND conrelid = 'readings'::regclass
    ) THEN
        ALTER TABLE readings
            ADD CONSTRAINT fk_readings_region_id
            FOREIGN KEY (region_id) REFERENCES regions(id) ON DELETE RESTRICT;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_readings_plant_id'
          AND conrelid = 'readings'::regclass
    ) THEN
        ALTER TABLE readings
            ADD CONSTRAINT fk_readings_plant_id
            FOREIGN KEY (plant_id) REFERENCES plants(id) ON DELETE RESTRICT;
    END IF;
END $$;

-- 5. Indexes for user-scoped queries, regional/plant analytics, and date filtering
CREATE INDEX IF NOT EXISTS idx_readings_user_id ON readings(user_id);
CREATE INDEX IF NOT EXISTS idx_readings_region_id ON readings(region_id);
CREATE INDEX IF NOT EXISTS idx_readings_plant_id ON readings(plant_id);
CREATE INDEX IF NOT EXISTS idx_readings_reading_date ON readings(reading_date);

COMMIT;
