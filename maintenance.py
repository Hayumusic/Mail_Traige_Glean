import argparse
from datetime import datetime, timedelta, timezone
import os
from uuid import uuid4

from store import POSTGRES, close_connections, db, now

POLICY_KEYS = {
    "historical_results": "RETENTION_HISTORICAL_DAYS",
    "feedback": "RETENTION_FEEDBACK_DAYS",
    "audit": "RETENTION_AUDIT_DAYS",
    "runs": "RETENTION_RUN_DAYS",
}


def policy():
    days = {kind: int(os.getenv(key, "0")) for kind, key in POLICY_KEYS.items()}
    if any(not 0 <= value <= 36500 for value in days.values()):
        raise ValueError("Retention periods must be between 0 and 36500 days")
    return days


def cutoff(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="microseconds")


def sweep(apply=False, actor="maintenance"):
    periods = policy()
    if apply and not os.getenv("RETENTION_APPROVAL_ID"):
        raise ValueError("Set an approved records policy before applying retention")
    counts = {}
    # Both the reviewer and retention paths take the insights write lock before
    # the feedback lock. Never remove a result that surviving feedback references.
    with db() as conn:
        if POSTGRES:
            conn.execute("SELECT pg_advisory_xact_lock(?)", (52413062,))
        else:
            conn.execute("BEGIN IMMEDIATE")
        with db("feedback") as feedback:
            if periods["feedback"]:
                boundary = cutoff(periods["feedback"])
                counts["feedback"] = feedback.execute(
                    "SELECT COUNT(*) AS count FROM feedback WHERE created_at<?", (boundary,)).fetchone()["count"]
                if apply:
                    feedback.execute("DELETE FROM feedback WHERE created_at<?", (boundary,))
            if periods["historical_results"]:
                historical = conn.execute("""SELECT r.message_id,r.revision FROM results r
                    JOIN current_results c ON c.message_id=r.message_id AND c.revision<>r.revision
                    WHERE r.saved_at<? ORDER BY r.message_id,r.revision""",
                    (cutoff(periods["historical_results"]),)).fetchall()
                counts["historical_results"] = 0
                for row in historical:
                    key = row["message_id"], row["revision"]
                    if apply:
                        conn.execute("UPDATE current_results SET revision=revision WHERE message_id=?", key[:1])
                    query = "SELECT 1 FROM feedback WHERE message_id=? AND result_revision=?"
                    args = key
                    if not apply and periods["feedback"]:
                        query += " AND created_at>=?"
                        args += (cutoff(periods["feedback"]),)
                    if feedback.execute(query + " LIMIT 1", args).fetchone():
                        continue
                    counts["historical_results"] += 1
                    if apply:
                        conn.execute("DELETE FROM results WHERE message_id=? AND revision=?", key)
                        conn.execute("""INSERT INTO result_receipts VALUES (?,?,'expired')
                                     ON CONFLICT(message_id,revision) DO UPDATE SET digest='expired'""", key)
            for table, column in (("audit", "at_time"), ("runs", "updated_at")):
                if not periods[table]:
                    continue
                boundary = cutoff(periods[table])
                counts[table] = conn.execute(
                    f"SELECT COUNT(*) AS count FROM {table} WHERE {column}<?", (boundary,)).fetchone()["count"]
                if apply:
                    conn.execute(f"DELETE FROM {table} WHERE {column}<?", (boundary,))
            timestamp = now()
            counts["expired_sessions"] = conn.execute(
                "SELECT COUNT(*) AS count FROM sessions WHERE expires<=?", (timestamp,)).fetchone()["count"]
            if apply:
                conn.execute("DELETE FROM sessions WHERE expires<=?", (timestamp,))
                conn.execute("INSERT INTO audit VALUES (?,?,?,?,?)",
                             (uuid4().hex, timestamp, actor, "retention_applied", os.environ["RETENTION_APPROVAL_ID"]))
    return {"mode": "applied" if apply else "preview", "periods_days": periods, "counts": counts}


if __name__ == "__main__":
    import json
    parser = argparse.ArgumentParser(description="Preview or apply records retention")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(sweep(args.apply), indent=2))
    finally:
        close_connections()
