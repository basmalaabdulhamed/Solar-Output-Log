
CREATE TABLE IF NOT EXISTS readings (
    id SERIAL PRIMARY KEY,
    reading_date DATE NOT NULL,
    panel_name TEXT NOT NULL,
    output_kwh DOUBLE PRECISION NOT NULL,
    ambient_temperature_avg_c DOUBLE PRECISION,
    module_temperature_avg_c DOUBLE PRECISION,
    irradiation_avg DOUBLE PRECISION,
    irradiation_max DOUBLE PRECISION,
    note TEXT
);
