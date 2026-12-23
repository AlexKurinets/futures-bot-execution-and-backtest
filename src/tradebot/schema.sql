-- Event log for the execution service and the webhook gateway. Times are epoch seconds
-- on the simulated clock unless the column is a timestamptz.

CREATE TABLE IF NOT EXISTS targets (
    id            BIGSERIAL PRIMARY KEY,
    strategy      TEXT    NOT NULL,
    contract      TEXT    NOT NULL,
    qty           INTEGER NOT NULL,
    signal_ts     BIGINT  NOT NULL,
    stop_ticks    INTEGER,
    target_ticks  INTEGER,
    source        TEXT    NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS targets_source_id ON targets (source, id);

CREATE TABLE IF NOT EXISTS webhook_alerts (
    alert_id      TEXT PRIMARY KEY,
    strategy      TEXT,
    status        TEXT NOT NULL,
    payload       JSONB NOT NULL,
    received_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS orders (
    id              BIGSERIAL PRIMARY KEY,
    ref             TEXT    NOT NULL,
    strategy        TEXT    NOT NULL,
    contract        TEXT    NOT NULL,
    side            INTEGER NOT NULL,
    qty             INTEGER NOT NULL,
    leg             TEXT    NOT NULL,
    limit_price     DOUBLE PRECISION,
    status          TEXT    NOT NULL,          -- sent | held | rejected
    reason          TEXT,
    broker_order_id BIGINT,
    bar_ts          BIGINT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS orders_ref ON orders (ref);

CREATE TABLE IF NOT EXISTS executions (
    seq         BIGINT PRIMARY KEY,
    order_id    BIGINT,
    ref         TEXT,
    strategy    TEXT,
    contract    TEXT NOT NULL,
    side        INTEGER NOT NULL,
    qty         INTEGER NOT NULL,
    price       DOUBLE PRECISION NOT NULL,
    commission  DOUBLE PRECISION NOT NULL,
    ts          BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS risk_events (
    id          BIGSERIAL PRIMARY KEY,
    strategy    TEXT,
    check_name  TEXT NOT NULL,
    action      TEXT NOT NULL,
    detail      TEXT,
    ts          BIGINT
);

CREATE TABLE IF NOT EXISTS halts (
    id        BIGSERIAL PRIMARY KEY,
    strategy  TEXT NOT NULL,
    scope     TEXT NOT NULL,                  -- session | manual | kill | cleared
    reason    TEXT,
    ts        BIGINT
);

CREATE TABLE IF NOT EXISTS reconciliations (
    id          BIGSERIAL PRIMARY KEY,
    ts          BIGINT,
    contract    TEXT NOT NULL,
    broker_qty  INTEGER NOT NULL,
    ledger_qty  INTEGER NOT NULL,
    in_flight   INTEGER NOT NULL,
    ok          BOOLEAN NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id       BIGSERIAL PRIMARY KEY,
    ts       BIGINT,
    level    TEXT NOT NULL,
    message  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS connection (
    id      BIGSERIAL PRIMARY KEY,
    ts      BIGINT,
    event   TEXT NOT NULL,
    detail  TEXT
);
