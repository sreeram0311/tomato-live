-- Tomato Live: database schema (PostgreSQL)

CREATE TABLE users (
  id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  role          TEXT NOT NULL CHECK (role IN ('customer','restaurant','rider','admin')),
  email         TEXT UNIQUE,
  password_hash TEXT,
  lat           DOUBLE PRECISION,
  lng           DOUBLE PRECISION,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE riders (
  user_id  BIGINT PRIMARY KEY REFERENCES users(id),
  capacity INT NOT NULL DEFAULT 2 CHECK (capacity > 0),
  load     INT NOT NULL DEFAULT 0,
  CHECK (load >= 0 AND load <= capacity)          -- never more than capacity
);

CREATE TABLE orders (
  id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  customer_id     BIGINT NOT NULL REFERENCES users(id),
  restaurant_id   BIGINT NOT NULL REFERENCES users(id),
  rider_id        BIGINT REFERENCES riders(user_id),
  status          TEXT NOT NULL DEFAULT 'PLACED'
                  CHECK (status IN ('PLACED','ACCEPTED','READY','PICKED_UP','DELIVERED','CANCELLED')),
  total           NUMERIC(10,2) NOT NULL CHECK (total >= 0),
  paid            BOOLEAN NOT NULL DEFAULT false,
  idempotency_key TEXT NOT NULL,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (customer_id, idempotency_key)           -- no duplicate orders
);

CREATE TABLE offers (
  id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  order_id   BIGINT NOT NULL REFERENCES orders(id),
  rider_id   BIGINT NOT NULL REFERENCES riders(user_id),
  status     TEXT NOT NULL DEFAULT 'PENDING'
             CHECK (status IN ('PENDING','ACCEPTED','EXPIRED','CANCELLED')),
  expires_at TIMESTAMPTZ NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- never two riders for one order: at most one live offer per order
CREATE UNIQUE INDEX one_live_offer_per_order
  ON offers (order_id) WHERE status IN ('PENDING','ACCEPTED');

-- payment messages already handled, so a repeat is never processed twice
CREATE TABLE IF NOT EXISTS payment_events (
  id          TEXT PRIMARY KEY,
  order_id    BIGINT NOT NULL REFERENCES orders(id),
  received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
