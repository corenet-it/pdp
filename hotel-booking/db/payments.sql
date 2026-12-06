CREATE TABLE IF NOT EXISTS deposits (
    reservation_id text PRIMARY KEY,
    amount numeric(12, 2) NOT NULL CHECK (amount > 0),
    currency text NOT NULL CHECK (currency = 'EUR'),
    created_at timestamptz NOT NULL DEFAULT now()
);
