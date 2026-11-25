"""Compare synthetic source and restored PostgreSQL records without printing their contents."""
import argparse
import json
import psycopg

TABLES = {
    "insights": ("current_results", "results", "result_receipts", "settings", "audit", "runs", "work_overrides"),
    "feedback": ("feedback",),
}


def rows(dbname, table):
    with psycopg.connect(dbname=dbname) as conn:
        with conn.cursor() as cursor:
            ordering = "1,2" if table in {"results","result_receipts","work_overrides"} else "1"
            cursor.execute(f"SELECT * FROM {table} ORDER BY {ordering}")
            return cursor.fetchall()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-prefix", default="mailbuddy_")
    parser.add_argument("--restore-prefix", default="mailbuddy_restore_")
    args = parser.parse_args()
    report = {}
    for store, tables in TABLES.items():
        for table in tables:
            source = rows(args.source_prefix + store, table)
            restored = rows(args.restore_prefix + store, table)
            assert source == restored, f"Restore differs in {table}"
            report[table] = len(restored)
    with psycopg.connect(dbname=args.restore_prefix+"insights") as conn:
        revisions = set(conn.execute("SELECT message_id,revision FROM results").fetchall())
        tls = conn.execute("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()").fetchone()[0]
    with psycopg.connect(dbname=args.restore_prefix+"feedback") as conn:
        reviews = conn.execute("SELECT message_id,result_revision FROM feedback").fetchall()
    assert tls, "Restore verification requires TLS"
    assert all(review in revisions for review in reviews), "Orphan feedback"
    print(json.dumps({"status":"pass","tables":report,"orphan_feedback":0,"tls":tls},indent=2))


if __name__ == "__main__":
    main()
