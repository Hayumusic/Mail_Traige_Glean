CREATE TABLE IF NOT EXISTS settings (
  revision INTEGER PRIMARY KEY, value TEXT NOT NULL, actor TEXT NOT NULL, saved_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS results (
  message_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK (revision > 0),
  received_at TEXT NOT NULL, saved_at TEXT NOT NULL, payload TEXT NOT NULL,
  PRIMARY KEY (message_id, revision)
);
CREATE TABLE IF NOT EXISTS current_results (
  message_id TEXT PRIMARY KEY, revision INTEGER NOT NULL,
  FOREIGN KEY (message_id,revision) REFERENCES results(message_id,revision)
);
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, state TEXT NOT NULL, updated_at TEXT NOT NULL, summary TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
  event_id TEXT PRIMARY KEY, at_time TEXT NOT NULL, actor TEXT NOT NULL,
  kind TEXT NOT NULL, target TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY, principal TEXT NOT NULL, csrf TEXT NOT NULL, expires TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS results_saved ON results(saved_at);
