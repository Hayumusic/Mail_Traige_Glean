"""Synthetic HTTP-contract pressure check against explicitly isolated test stores."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
from time import perf_counter
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
from app import app
from seed import sample
from store import DEMO, db

TOKEN = os.environ.get("GLEAN_INGEST_TOKEN")
AUTH = {"Authorization": f"Bearer {TOKEN}"}
CSRF = {"X-CSRF-Token": "local-demo"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--records", type=int, default=400)
    parser.add_argument("--workers", type=int, default=20)
    args = parser.parse_args()
    if not DEMO or not TOKEN or os.getenv("MAILBUDDY_SYNTHETIC_PRESSURE") != "1":
        raise SystemExit("Use an isolated synthetic demo explicitly enabled for pressure testing.")
    if not 1 <= args.records <= 5000 or not 1 <= args.workers <= 32:
        raise SystemExit("Invalid test bounds")
    prefix = "pressure-" + uuid4().hex[:10]
    started = perf_counter()

    def timed(method, path, **kwargs):
        before = perf_counter()
        response = client.request(method, path, **kwargs)
        if response.status_code != 200:
            raise RuntimeError(f"{method} {path}: {response.status_code}: {response.text[:250]}")
        return response.json(), (perf_counter()-before)*1000

    def payload(index, revision=1):
        value = sample(index % 6, revision)
        message = f"{prefix}-{index}"
        value.update(message_id=message, conversation_id=message)
        value["run"]["id"] = f"{message}-{revision}"
        return value

    def process(index):
        post = "/api/v1/glean/results"
        value = payload(index)
        delivered, ingest = timed("POST", post, json=value, headers=AUTH)
        measurements = [("ingest", ingest)]
        if delivered["state"] != "available":
            raise RuntimeError("First delivery was not accepted")
        if index % 5 == 0:
            duplicate, took = timed("POST", post, json=value, headers=AUTH)
            if duplicate["state"] != "duplicate":
                raise RuntimeError("Retry produced another version")
            measurements.append(("retry", took))
            new, took = timed("POST", post, json=payload(index,3), headers=AUTH)
            if new["state"] != "available":
                raise RuntimeError("New result did not become current")
            measurements.append(("refresh", took))
            old, took = timed("POST", post, json=payload(index,2), headers=AUTH)
            if old["state"] != "older_revision":
                raise RuntimeError("Stale result overwrote the current result")
            measurements.append(("stale", took))
            result, took = timed("POST", "/api/v1/feedback", headers=CSRF, json={
                "id": f"{prefix}-review-{index}", "message_id":value["message_id"], "revision":1,
                "issue_id":"main","field":"request_type","verdict":"Correct","notes":"Synthetic pressure review"})
            if result["state"] != "saved":
                raise RuntimeError("Feedback not stored")
            measurements.append(("feedback", took))
        if index % 4 == 0:
            _, took = timed("GET","/api/v1/work?limit=25")
            measurements.append(("queue", took))
        if index % 10 == 0:
            _, took = timed("GET","/api/v1/dashboard")
            measurements.append(("dashboard", took))
        return measurements

    timings = {}
    with TestClient(app) as client:
        mode, _ = timed("GET","/api/v1/ready")
        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            for result in executor.map(process, range(args.records)):
                for name, milliseconds in result:
                    timings.setdefault(name, []).append(milliseconds)
        with db() as conn:
            current = {row["message_id"]:row["revision"] for row in conn.execute(
                "SELECT message_id,revision FROM current_results WHERE message_id LIKE ?", (prefix+"-%",))}
        expected = {f"{prefix}-{i}":3 if i % 5 == 0 else 1 for i in range(args.records)}
        if current != expected:
            raise RuntimeError("Current result count/revisions differ from expected")
        with db("feedback") as conn:
            reviews = conn.execute("SELECT COUNT(*) AS count FROM feedback WHERE id LIKE ? AND result_revision=1",
                                   (prefix+"-review-%",)).fetchone()["count"]
        if reviews != sum(index % 5 == 0 for index in range(args.records)):
            raise RuntimeError("Feedback count or version link differs from expected")
    statistics = {name: {"requests":len(values),"p50_ms":round(sorted(values)[len(values)//2],1),
                         "p95_ms":round(sorted(values)[int((len(values)-1)*.95)],1),"max_ms":round(max(values),1)}
                  for name,values in timings.items()}
    print(json.dumps({"stores":mode["stores"],"unique_results":len(current),"linked_feedback":reviews,
                      "workers":args.workers,"unexpected_responses":0,"seconds":round(perf_counter()-started,2),
                      "operations":statistics},indent=2))


if __name__ == "__main__":
    main()
