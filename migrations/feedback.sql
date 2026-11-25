CREATE TABLE IF NOT EXISTS feedback (
  id TEXT PRIMARY KEY, message_id TEXT NOT NULL, result_revision INTEGER NOT NULL,
  issue_id TEXT NOT NULL, field TEXT NOT NULL, verdict TEXT NOT NULL CHECK
    (verdict IN ('Correct','Partially Correct','Incorrect','Not Enough Evidence')),
  original_value TEXT NOT NULL, corrected_value TEXT, notes TEXT NOT NULL,
  actor TEXT NOT NULL, role TEXT NOT NULL, created_at TEXT NOT NULL,
  reuse_status TEXT NOT NULL DEFAULT 'not_shared'
);
CREATE INDEX IF NOT EXISTS feedback_message ON feedback(message_id,result_revision,issue_id);
