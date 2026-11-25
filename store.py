from contextlib import contextmanager
from functools import lru_cache
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3

ROOT = Path(__file__).parent
DEMO = os.getenv("MAILBUDDY_DEMO") == "1"
DEMO_POSTGRES = DEMO and os.getenv("MAILBUDDY_DEMO_POSTGRES") == "1"
POSTGRES = DEMO_POSTGRES or not DEMO
DEFAULT_SETTINGS = {
    "apps": {
        "SAP": {"team": "Identity Operations", "folder": "SAP", "timezone": "Asia/Kolkata",
                "weekend": "Enterprise on-call", "on_call": "Enterprise on-call",
                "windows": [{"zone": "Asia/Kolkata", "start": 8, "end": 18, "team": "Identity Operations APAC"}]},
        "DNS": {"team": "Web Services", "folder": "Web Services", "timezone": "Europe/London",
                "weekend": "Web Services on-call", "on_call": "Web Services on-call", "windows": []},
        "Royalties": {"team": "Royalties Support", "folder": "Royalties", "timezone": "America/New_York",
                      "weekend": "Finance on-call", "on_call": "Finance on-call", "windows": []},
    },
    "servicenow_cc": "notifications@example.test",
}


DEMO_DLS = {
    "SAP": "sap", "DNS": "web-services", "Royalties": "royalties",
}


def demo_routing():
    config = json.loads(dump(DEFAULT_SETTINGS))
    for app, prefix in DEMO_DLS.items():
        cfg = config["apps"][app]
        for key in ("app", "weekday", "weekend", "on_call"):
            cfg[f"{key}_dl"] = f"{prefix}-{key.replace('_', '-')}@example.test"
        for window in cfg["windows"]:
            window["dl"] = f"{prefix}-apac-support@example.test"
    return config


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Postgres:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, args=()):
        return self.connection.execute(sql.replace("?", "%s"), args)


@lru_cache(maxsize=2)
def pool(which):
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    size = int(os.getenv("DB_POOL_MAX", "12"))
    return ConnectionPool(os.environ[f"{which.upper()}_DATABASE_URL"], min_size=1,
                          max_size=size, max_waiting=64, timeout=5, open=True,
                          check=ConnectionPool.check_connection,
                          kwargs={"row_factory": dict_row, "connect_timeout": 5,
                                  "options": "-c statement_timeout=10000 -c lock_timeout=5000"},
                          name=f"mailbuddy-{which}")


def close_connections():
    if POSTGRES:
        for name in ("insights", "feedback"):
            if os.getenv(f"{name.upper()}_DATABASE_URL"):
                pool(name).close()
        pool.cache_clear()


@contextmanager
def db(which="insights"):
    if which not in ("insights", "feedback"):
        raise ValueError("Unknown data store")
    if not POSTGRES:
        directory = Path(os.getenv("MAILBUDDY_DATA_DIR", ROOT / "data"))
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        connection = sqlite3.connect(directory / f"{which}.sqlite3", timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()
    else:
        with pool(which).connection() as conn:
            yield Postgres(conn)


def validate_databases():
    identities = []
    for name in ("insights", "feedback"):
        with db(name) as conn:
            if POSTGRES:
                row = conn.execute("SELECT current_database() AS name, inet_server_addr() AS address, "
                                   "inet_server_port() AS port, current_setting('server_encoding') AS encoding").fetchone()
                if row["encoding"] not in {"UTF8", b"UTF8"}:
                    raise RuntimeError("Both PostgreSQL databases must use UTF-8")
                identities.append(row["name"])
    if len(identities) == 2 and identities[0] == identities[1]:
        raise RuntimeError("Insights and feedback must use distinct databases")


def migrate():
    validate_databases()
    units = {"insights": ("insights", "operations"), "feedback": ("feedback",)}
    for name, files in units.items():
        with db(name) as conn:
            if POSTGRES:
                conn.execute("SELECT pg_advisory_xact_lock(?)", (52413061,))
            else:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("BEGIN IMMEDIATE")
            conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
            for unit in files:
                if conn.execute("SELECT 1 FROM schema_migrations WHERE version=?", (unit,)).fetchone():
                    continue
                sql = (ROOT / "migrations" / f"{unit}.sql").read_text()
                for statement in sql.split(";"):
                    if statement.strip():
                        conn.execute(statement)
                conn.execute("INSERT INTO schema_migrations VALUES (?,?)", (unit, now()))
    with db() as conn:
        config = demo_routing() if DEMO else {"apps": {}, "routing_clusters": {}, "servicenow_cc": None}
        conn.execute("INSERT INTO settings VALUES (1,?,?,?) ON CONFLICT DO NOTHING", (dump(config), "system", now()))
        if DEMO:
            conn.execute("UPDATE settings SET value=? WHERE revision=1 AND value=? AND actor=?",
                         (dump(config), dump(DEFAULT_SETTINGS), "system"))


def readiness():
    with db("insights") as conn:
        conn.execute("SELECT revision FROM settings LIMIT 1").fetchone()
        conn.execute("SELECT message_id FROM work_overrides LIMIT 1").fetchone()
        conn.execute("SELECT digest FROM result_receipts LIMIT 1").fetchone()
    with db("feedback") as conn:
        conn.execute("SELECT id FROM feedback LIMIT 1").fetchone()


def settings(conn):
    row = conn.execute("SELECT * FROM settings ORDER BY revision DESC LIMIT 1").fetchone()
    return {**dict(row), "value": json.loads(row["value"])}


if __name__ == "__main__":
    try:
        migrate()
    finally:
        close_connections()
