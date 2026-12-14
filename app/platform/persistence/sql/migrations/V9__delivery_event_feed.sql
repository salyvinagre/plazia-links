CREATE TABLE platform.integration_event_checkpoints (
    scope text PRIMARY KEY,
    token text,
    blocked_reason text,
    blocked_digest text
);

CREATE TABLE platform.integration_event_receipts (
    scope text NOT NULL REFERENCES platform.integration_event_checkpoints(scope),
    event_id text NOT NULL,
    digest text NOT NULL,
    envelope jsonb,
    outcome text NOT NULL DEFAULT 'pending' CHECK (outcome IN ('pending', 'applied', 'quarantined')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 12),
    due_at timestamptz NOT NULL DEFAULT now(),
    last_error text,
    PRIMARY KEY (scope, event_id),
    CHECK ((outcome = 'applied') = (envelope IS NULL))
);

CREATE INDEX integration_event_receipts_due ON platform.integration_event_receipts (scope, due_at, event_id)
    WHERE outcome = 'pending';

ALTER TABLE platform.activation_emails
    ADD COLUMN delivery_intent jsonb,
    ADD COLUMN delivery_message_id text,
    ADD COLUMN delivery_revision bigint NOT NULL DEFAULT 0;

ALTER TABLE platform.integration_event_checkpoints ENABLE ROW LEVEL SECURITY;
ALTER TABLE platform.integration_event_receipts ENABLE ROW LEVEL SECURITY;
CREATE POLICY integration_event_checkpoints_worker ON platform.integration_event_checkpoints
    TO "${workerRole}" USING (true) WITH CHECK (true);
CREATE POLICY integration_event_receipts_worker ON platform.integration_event_receipts
    TO "${workerRole}" USING (true) WITH CHECK (true);
GRANT SELECT, INSERT, UPDATE ON platform.integration_event_checkpoints,
    platform.integration_event_receipts TO "${workerRole}";
GRANT UPDATE (delivery_intent, delivery_message_id, delivery_revision)
    ON platform.activation_emails TO "${workerRole}";
