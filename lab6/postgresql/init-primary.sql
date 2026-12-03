CREATE ROLE replicator WITH REPLICATION LOGIN PASSWORD 'lab_replication_password';
SELECT pg_create_physical_replication_slot('standby_slot');

CREATE TABLE repair_requests (
    id BIGSERIAL PRIMARY KEY,
    car_model TEXT NOT NULL,
    issue TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
