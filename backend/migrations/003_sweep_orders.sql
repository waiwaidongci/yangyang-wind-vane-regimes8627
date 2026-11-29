CREATE TABLE sweep_orders (
    id uuid PRIMARY KEY,
    name text NOT NULL UNIQUE,
    pattern_run_id uuid NOT NULL REFERENCES runs(id),
    angles jsonb NOT NULL CHECK (jsonb_typeof(angles) = 'array'),
    neighbors integer NOT NULL DEFAULT 8 CHECK (neighbors BETWEEN 5 AND 15),
    approved jsonb NOT NULL,
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE sweep_ledger (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id uuid NOT NULL REFERENCES sweep_orders(id),
    actor_id uuid NOT NULL REFERENCES users(id),
    kind text NOT NULL CHECK (kind IN ('reading','reclassify','advance')),
    angle_index integer,
    direction text CHECK (direction IN ('up','down')),
    reading jsonb,
    mode text,
    note text,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (
        (kind = 'reading' AND angle_index IS NOT NULL AND direction IS NOT NULL AND reading IS NOT NULL)
        OR (kind = 'reclassify' AND angle_index IS NOT NULL AND mode IS NOT NULL)
        OR (kind = 'advance')
    )
);
