-- 0.9.0a3: only dependency waits stop after 30 looks; event and pipeline-run waits keep
-- polling until their own deadline.
ALTER TABLE AUD_GATE_WAITS DROP CONSTRAINT ck_gate_wait_looks;

ALTER TABLE AUD_GATE_WAITS ADD CONSTRAINT ck_gate_wait_looks
    CHECK (LOOKS >= 0 AND (WAIT_KIND <> 'DEPENDENCY' OR LOOKS <= 30));
