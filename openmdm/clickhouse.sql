-- One row per meter channel per day, with the day's intervals in an array.
-- Rows are only ever added. The highest load_id or run_id is the current version.
CREATE TABLE IF NOT EXISTS raw_block (
    read_date     Date,
    meter_id      String,
    channel       LowCardinality(String),
    load_id       UInt64,
    interval_min  UInt16,
    start_reg     Decimal(18, 3),
    end_reg       Decimal(18, 3),
    vals          Array(Nullable(Decimal(18, 3))) CODEC(ZSTD)
) ENGINE = MergeTree PARTITION BY toYYYYMM(read_date)
ORDER BY (read_date, meter_id, channel, load_id) SETTINGS index_granularity = 1024;

CREATE TABLE IF NOT EXISTS load_issue (
    load_id  UInt64,
    kind     LowCardinality(String),
    meter_id String,
    channel  String,
    detail   String
) ENGINE = MergeTree ORDER BY (load_id, kind);

-- Copy of the Postgres meter register, for joins.
CREATE TABLE IF NOT EXISTS meter_channel (
    meter_id      String,
    channel       LowCardinality(String),
    unit          LowCardinality(String),
    service_class LowCardinality(String),
    interval_min  UInt16,
    register_max  Decimal(18, 3),
    max_kw        Float64,              -- 0: use the VEE profile's limit
    synced_at     DateTime64(6)
) ENGINE = ReplacingMergeTree(synced_at) ORDER BY (meter_id, channel);

-- status: VAL validated, EST estimated, NVE needs verification or editing,
--         NE waiting for the next read. Only VAL and EST may be billed.
-- method: ESB like-day estimate, ESC like-day estimate scaled to the register,
--         VER verified by a person, EDT edited by a person.
-- fail bits: 1 spike, 2 sum check, 4 missing, 8 negative, 16 zero run,
--            32 kVARh without kWh, 64 maximum demand, 256 zeros for many days.
--            (1, 2 and 64 match the IESO codes; the others are our own.)
CREATE TABLE IF NOT EXISTS vee_block (
    profile          LowCardinality(String),
    read_date        Date,
    meter_id         String,
    channel          LowCardinality(String),
    run_id           UInt64,
    profile_version  UInt32,
    load_id          UInt64,             -- 0: no raw record arrived
    interval_min     UInt16,
    start_reg        Nullable(Decimal(18, 3)),
    end_reg          Nullable(Decimal(18, 3)),
    vals             Array(Nullable(Decimal(18, 3))) CODEC(ZSTD),
    status           Array(LowCardinality(String)) CODEC(ZSTD),
    method           Array(LowCardinality(String)) CODEC(ZSTD),
    fail             Array(UInt16) CODEC(ZSTD),
    created_at       DateTime DEFAULT now()
) ENGINE = MergeTree PARTITION BY toYYYYMM(read_date)
ORDER BY (profile, read_date, meter_id, channel, run_id) SETTINGS index_granularity = 1024;

-- Set only when a person made this version.
ALTER TABLE vee_block ADD COLUMN IF NOT EXISTS author String;
ALTER TABLE vee_block ADD COLUMN IF NOT EXISTS reason String;

-- Current validated intervals, one row each:
--   SELECT * FROM intervals(profile='strict', from='2026-12-01', to='2026-12-02')
CREATE OR REPLACE VIEW intervals AS
SELECT meter_id, channel,
       toDateTime(read_date, 'Etc/GMT+5') + toIntervalMinute((i - 1) * interval_min) AS start_time,
       v AS value, s AS status, m AS method, f AS fail
FROM (
    SELECT * FROM vee_block
    WHERE profile = {profile:String} AND read_date BETWEEN {from:Date} AND {to:Date}
    ORDER BY run_id DESC LIMIT 1 BY read_date, meter_id, channel
) ARRAY JOIN vals AS v, status AS s, method AS m, fail AS f, arrayEnumerate(vals) AS i;

-- Which version of each day's reads a billing run used.
CREATE TABLE IF NOT EXISTS bill_read (
    bill_run_id  UInt64,
    meter_id     String,
    channel      LowCardinality(String),
    read_date    Date,
    run_id       UInt64
) ENGINE = MergeTree ORDER BY (bill_run_id, meter_id, channel, read_date);
