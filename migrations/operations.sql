CREATE TABLE IF NOT EXISTS work_overrides (
  message_id TEXT NOT NULL, issue_id TEXT NOT NULL, source_work_id TEXT NOT NULL,
  work_id TEXT NOT NULL, application TEXT NOT NULL, reason TEXT NOT NULL,
  actor TEXT NOT NULL, changed_at TEXT NOT NULL, PRIMARY KEY (message_id, issue_id)
);
CREATE TABLE IF NOT EXISTS result_receipts (
  message_id TEXT NOT NULL, revision INTEGER NOT NULL, digest TEXT NOT NULL,
  PRIMARY KEY (message_id, revision)
);
CREATE INDEX IF NOT EXISTS result_order ON results(received_at, message_id);
CREATE INDEX IF NOT EXISTS run_order ON runs(updated_at);
CREATE INDEX IF NOT EXISTS audit_order ON audit(at_time);
