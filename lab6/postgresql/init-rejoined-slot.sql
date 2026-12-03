DO $$
BEGIN
    IF pg_is_in_recovery() THEN
        RAISE EXCEPTION 'Upstream must be the promoted primary, not a standby';
    END IF;
    IF EXISTS (
        SELECT FROM pg_replication_slots
        WHERE slot_name = 'rejoined_primary_slot' AND slot_type <> 'physical'
    ) THEN
        RAISE EXCEPTION 'Slot rejoined_primary_slot exists but is not physical';
    END IF;
END
$$;

SELECT pg_create_physical_replication_slot('rejoined_primary_slot')
WHERE NOT EXISTS (
    SELECT FROM pg_replication_slots WHERE slot_name = 'rejoined_primary_slot'
);
