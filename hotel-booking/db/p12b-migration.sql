CREATE TABLE IF NOT EXISTS decisions (
    gid text PRIMARY KEY,
    decision text NOT NULL CHECK (decision IN ('rollback', 'commit')),
    reservation_id text NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz
);
