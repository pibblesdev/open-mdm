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
    password_hash  text                          -- none for people who only sign in with Google
);
ALTER TABLE app_user ALTER COLUMN password_hash DROP NOT NULL;
-- The email is only used for the first sign-in. After that Google's permanent ID decides, as emails can change hands.
ALTER TABLE app_user ADD COLUMN IF NOT EXISTS google_email text UNIQUE;
ALTER TABLE app_user ADD COLUMN IF NOT EXISTS google_sub text UNIQUE;
CREATE TABLE IF NOT EXISTS app_session (
    token_hash  text PRIMARY KEY,
    username    text NOT NULL REFERENCES app_user ON DELETE CASCADE,
    expires_at  timestamptz NOT NULL
);
-- Rates are never edited in place: a change is a new row with its own dates.
CREATE TABLE IF NOT EXISTS tariff (
    code            text NOT NULL,
    rate_class      text NOT NULL,       -- 'prices' for province-wide electricity prices
    effective_from  date NOT NULL,
    effective_to    date NOT NULL CHECK (effective_to >= effective_from),
    params          jsonb NOT NULL,
    PRIMARY KEY (code, effective_from)
);
CREATE TABLE IF NOT EXISTS account (
    account_id   text PRIMARY KEY,
    meter_id     text NOT NULL REFERENCES meter,
    rate_class   text NOT NULL,
    plan         text NOT NULL CHECK (plan IN ('tou', 'tiered', 'ulo', 'market')),
    active_from  date NOT NULL,
    active_to    date CHECK (active_to >= active_from)
);
ALTER TABLE account ADD COLUMN IF NOT EXISTS net_metering boolean NOT NULL DEFAULT false;   -- has an agreement
-- An account's row holds the terms it opened with. Later ones go here, and apply to billing periods starting on or after starts_on.
CREATE TABLE IF NOT EXISTS account_change (
    change_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id   text NOT NULL REFERENCES account,
    field        text NOT NULL CHECK (field IN ('rate_class', 'plan', 'net_metering')),
    value        text NOT NULL,
    received_on  date NOT NULL,                 -- when the notice was given
    starts_on    date NOT NULL CHECK (starts_on >= received_on),
    cancelled    boolean NOT NULL DEFAULT false
);
CREATE UNIQUE INDEX IF NOT EXISTS account_change_current ON account_change (account_id, field, received_on) WHERE NOT cancelled;
CREATE TABLE IF NOT EXISTS account_log (
    log_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id  text NOT NULL REFERENCES account,
    at          timestamptz NOT NULL DEFAULT now(),
    author      text NOT NULL,
    entry       text NOT NULL
);
CREATE INDEX IF NOT EXISTS account_log_account ON account_log (account_id);
CREATE INDEX IF NOT EXISTS account_meter ON account (meter_id);
-- A meter has one account at a time. Checked at the end of a transaction, so a move can be saved in any order.
CREATE EXTENSION IF NOT EXISTS btree_gist;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'one_account_at_a_time' AND conrelid = 'account'::regclass) THEN
        ALTER TABLE account ADD CONSTRAINT one_account_at_a_time
            EXCLUDE USING gist (meter_id WITH =, daterange(active_from, active_to, '[]') WITH &&) DEFERRABLE INITIALLY DEFERRED;
    END IF;
END $$;
CREATE TABLE IF NOT EXISTS market_price (
    price_date  date NOT NULL,
    hour        int  NOT NULL CHECK (hour BETWEEN 0 AND 23),   -- hour of the read day, UTC-5
    price       numeric NOT NULL,                              -- $/kWh, including global adjustment
    PRIMARY KEY (price_date, hour)
);
CREATE TABLE IF NOT EXISTS bill_run (
    bill_run_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    period_start  date NOT NULL,
    period_end    date NOT NULL CHECK (period_end >= period_start),
    profile       text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now()
);
-- Bills are never changed. A correction is a new bill that replaces an earlier one.
CREATE TABLE IF NOT EXISTS bill (
    bill_id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    bill_run_id   bigint NOT NULL REFERENCES bill_run,
    account_id    text NOT NULL REFERENCES account,
    period_start  date NOT NULL,
    period_end    date NOT NULL,
    replaces      bigint UNIQUE REFERENCES bill,
    detail        jsonb NOT NULL,          -- usage, lines and rate versions
    total         numeric(14, 2) NOT NULL,
    amount_due    numeric(14, 2) NOT NULL  -- for a correction, the difference from the bill it replaces
);
CREATE UNIQUE INDEX IF NOT EXISTS bill_original ON bill (account_id, period_start) WHERE replaces IS NULL;
CREATE INDEX IF NOT EXISTS bill_run_bills ON bill (bill_run_id);
CREATE TABLE IF NOT EXISTS bill_hold (
    bill_run_id  bigint NOT NULL REFERENCES bill_run,
    account_id   text NOT NULL REFERENCES account,
    reason       text NOT NULL,
    PRIMARY KEY (bill_run_id, account_id)
);
