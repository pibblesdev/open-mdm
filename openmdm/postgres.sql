CREATE TABLE IF NOT EXISTS meter (
    meter_id       text PRIMARY KEY,
    service_class  text NOT NULL CHECK (service_class IN ('residential', 'commercial')),
    max_demand_kw  numeric CHECK (max_demand_kw > 0)   -- null: use the VEE profile's limit
);
CREATE TABLE IF NOT EXISTS meter_channel (
    meter_id      text NOT NULL REFERENCES meter,
    channel       text NOT NULL,
    unit          text NOT NULL,
    interval_min  int  NOT NULL CHECK (interval_min IN (5, 15, 30, 60)),
    register_max  numeric NOT NULL CHECK (register_max > 0),
    PRIMARY KEY (meter_id, channel)
);
CREATE TABLE IF NOT EXISTS file_load (
    load_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    file_name  text NOT NULL,
    sha256     text NOT NULL,
    read_date  date NOT NULL,
    records    int  NOT NULL,
    status     text NOT NULL DEFAULT 'loading' CHECK (status IN ('loading', 'loaded')),
    loaded_at  timestamptz NOT NULL DEFAULT now()
);
-- The same content can only ever be loaded once, whatever the file is called.
CREATE UNIQUE INDEX IF NOT EXISTS file_load_once ON file_load (sha256) WHERE status = 'loaded';
CREATE TABLE IF NOT EXISTS vee_profile (
    name     text NOT NULL,
    version  int  NOT NULL,
    params   jsonb NOT NULL,
    PRIMARY KEY (name, version)
);
CREATE TABLE IF NOT EXISTS vee_run (
    run_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    read_date   date NOT NULL,
    profile     text NOT NULL,
    version     int  NOT NULL,
    status      text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'done')),
    started_at  timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (profile, version) REFERENCES vee_profile
);
CREATE TABLE IF NOT EXISTS app_user (
    username       text PRIMARY KEY,
    password_hash  text NOT NULL
);
CREATE TABLE IF NOT EXISTS app_session (
    token_hash  text PRIMARY KEY,
    username    text NOT NULL REFERENCES app_user ON DELETE CASCADE,
    expires_at  timestamptz NOT NULL
);
