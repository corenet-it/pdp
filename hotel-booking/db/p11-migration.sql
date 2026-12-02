BEGIN;

CREATE TABLE IF NOT EXISTS idempotency_keys (
    key text PRIMARY KEY,
    request_hash text NOT NULL,
    reservation_id text REFERENCES reservations(id),
    created_at timestamptz NOT NULL DEFAULT now()
);

COMMIT;
