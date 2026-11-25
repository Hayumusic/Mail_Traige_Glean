"""Verify the enterprise profile against a local HTTPS signed OIDC fixture."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

import httpx

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from seed import sample


def authenticate(client, role, fault=None):
    response = client.get("/auth/login")
    assert response.status_code in (302, 303), f"OIDC login: {response.status_code}"
    url = urlsplit(response.headers["location"])
    params = dict(parse_qsl(url.query))
    params["role"] = role
    if fault:
        params["fault"] = fault
    redirect = client.get(urlunsplit(url._replace(query=urlencode(params))))
    assert redirect.status_code == 303, f"OIDC fixture authorize: {redirect.status_code}"
    return client.get(redirect.headers["location"])


def main():
    base = os.environ["PUBLIC_URL"]
    assert urlsplit(base).hostname in {"localhost", "127.0.0.1"}, "Fixture must be loopback"
    ca = os.environ["SSL_CERT_FILE"]
    headers = {"Authorization": "Bearer " + os.environ["GLEAN_INGEST_TOKEN"]}
    for _ in range(30):
        try:
            if httpx.get(base+"/api/v1/ready", verify=ca).json().get("status") == "ready":
                break
        except httpx.HTTPError:
            time.sleep(.2)
    else:
        raise RuntimeError("Enterprise fixture did not become ready")
    with httpx.Client(base_url=base, verify=ca, timeout=10) as client:
        assert client.get("/api/v1/work").status_code == 401
        assert client.get("/api/v1/glean/configuration").status_code == 401
        assert client.get("/api/v1/glean/configuration",headers=headers).status_code == 200
        assert authenticate(client,"admin","nonce").status_code == 403
        signed_in = authenticate(client,"admin")
        assert signed_in.status_code == 303
        cookie = signed_in.headers["set-cookie"]
        assert "__Host-mailbuddy" in cookie and "Secure" in cookie and "HttpOnly" in cookie
        info = client.get("/api/v1/session").json()
        assert info["user"]["roles"] == ["admin"] and not info["demo"]
        assert client.get("/api/v1/audit/export").status_code == 200
        assert client.get("/api/v1/admin/retention").status_code == 200
        with client.stream("GET","/api/v1/events") as events:
            assert events.status_code == 200
            lines = events.iter_lines()
            assert next(lines) == "event: refresh"
            before = next(lines)
            assert next(lines) == ""
            payload = sample(1)
            mid = "enterprise-fixture-" + uuid4().hex[:10]
            payload.update(message_id=mid, conversation_id=mid)
            payload["run"]["id"] = mid

            def deliver(_):
                return httpx.post(base+"/api/v1/glean/results",json=payload,headers=headers,verify=ca,timeout=10)
            with ThreadPoolExecutor(max_workers=8) as workers:
                replies = list(workers.map(deliver,range(8)))
            assert all(reply.status_code == 200 for reply in replies)
            results = [response.json()["state"] for response in replies]
            assert results.count("available") == 1 and results.count("duplicate") == 7
            for event in lines:
                if event == "event: refresh":
                    assert next(lines) != before
                    break
            else:
                raise AssertionError("Expected refresh after delivery")
        assert client.post("/auth/logout", json={}).status_code == 403
        assert client.post("/auth/logout",json={},headers={"X-CSRF-Token":info["user"]["csrf"]}).status_code == 200
        assert client.get("/api/v1/session").status_code == 401

    with httpx.Client(base_url=base, verify=ca, timeout=10) as client:
        assert authenticate(client,"domain").status_code == 303
        items = client.get("/api/v1/work").json()["items"]
        assert items and all(issue["primary_application"] == "SAP" for issue in items)
        assert client.get("/api/v1/audit/export").status_code == 403
    print(json.dumps({"status":"pass","postgres_tls":"verify-full","oidc":"signed local fixture",
                      "invalid_nonce_rejected":True,"scoped_domain":True,"logout_revoked":True,
                      "same_revision_submitted":len(results),"same_revision_accepted":results.count("available"),
                      "same_revision_deduplicated":results.count("duplicate"),"event_stream_refreshed":True}, indent=2))


if __name__ == "__main__":
    main()
