import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
import re
import secrets
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

from authlib.integrations.starlette_client import OAuth
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from configuration_workbook import (APP_FIELDS, CLUSTER_FIELDS, LAYOUT_VERSION, MAX_UPLOAD, XLSX, export_application_configuration,
                                    export_configuration, normalize_template_headers,
                                    preview_configuration, template_layout, workbook_config)
from contract import ReportFailure, Result, Review, Settings, TemplateSetup, WorkAssociation, trusted_link
from store import (DEMO, DEMO_POSTGRES, ROOT, close_connections, db, dump, migrate, now, readiness,
                   settings, validate_databases)

ROLES = {"operations", "admin", "domain", "audit", "leadership"}
COOKIE = "mailbuddy-demo" if DEMO else "__Host-mailbuddy"
DEMO_IDENTITY = {"sub": "demo-reviewer", "name": "Demo reviewer", "roles": ["operations", "admin"],
                 "applications": [], "csrf": "local-demo"}
PUBLIC_URL = os.getenv("PUBLIC_URL", "http://127.0.0.1:8892").rstrip("/")
TOKEN = os.getenv("GLEAN_INGEST_TOKEN", "")
SOURCE_HOSTS = set(os.getenv("SOURCE_LINK_HOSTS", "outlook.office.com,outlook.office365.com").split(","))
KNOWLEDGE_HOSTS = set(os.getenv("KNOWLEDGE_LINK_HOSTS", "knowledge.example.test" if DEMO else "").split(","))
SECRET_PATTERN = re.compile(r"(?i)-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:password|secret|api[_ -]?key)\s*[:=]\s*\S+|\bBearer\s+[A-Za-z0-9_.-]{12,}")
OAUTH = OAuth()
if not DEMO:
    issuer = os.getenv("OIDC_ISSUER", "")
    OAUTH.register("enterprise", server_metadata_url=issuer.rstrip("/") + "/.well-known/openid-configuration",
                   client_id=os.getenv("OIDC_CLIENT_ID"), client_secret=os.getenv("OIDC_CLIENT_SECRET"),
                   client_kwargs={"scope": "openid profile email", "code_challenge_method": "S256"})


@asynccontextmanager
async def lifespan(app):
    if DEMO:
        migrate()
        from seed import seed
        seed(accept)
    else:
        from psycopg.conninfo import conninfo_to_dict
        needed = ("INSIGHTS_DATABASE_URL", "FEEDBACK_DATABASE_URL", "OIDC_ISSUER", "OIDC_CLIENT_ID",
                  "OIDC_CLIENT_SECRET", "OIDC_ROLE_MAP", "SESSION_SECRET", "GLEAN_INGEST_TOKEN")
        if (any(not os.getenv(key) for key in needed) or len(TOKEN) < 32 or
                len(os.getenv("SESSION_SECRET", "")) < 32 or urlsplit(PUBLIC_URL).scheme != "https" or
                not os.getenv("OIDC_ISSUER", "").startswith("https://") or
                any(urlsplit(os.environ[key]).scheme not in {"postgresql", "postgres"}
                    for key in ("INSIGHTS_DATABASE_URL", "FEEDBACK_DATABASE_URL"))):
            raise RuntimeError("Configure both databases, HTTPS, enterprise SSO and the ingestion secret")
        if any(conninfo_to_dict(os.environ[key]).get("sslmode") != "verify-full"
               for key in ("INSIGHTS_DATABASE_URL", "FEEDBACK_DATABASE_URL")):
            raise RuntimeError("Enterprise databases require sslmode=verify-full")
        validate_databases()
    readiness()
    try:
        yield
    finally:
        close_connections()



app = FastAPI(title="Mail Buddy Phase 1", lifespan=lifespan, docs_url="/api/docs" if DEMO else None,
              redoc_url=None, openapi_url="/api/openapi.json" if DEMO else None)
app.add_middleware(SessionMiddleware, secret_key=os.getenv("SESSION_SECRET") or secrets.token_hex(32),
                   https_only=not DEMO, same_site="lax", max_age=600)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"] if DEMO
                   else [urlsplit(PUBLIC_URL).hostname or "invalid"])


@app.middleware("http")
async def protect(request, call_next):
    if request.method in {"POST", "PUT"}:
        body_limit = {"/api/v1/settings/workbook/preview": MAX_UPLOAD, "/api/v1/settings": 4 * MAX_UPLOAD}.get(
            request.url.path, 256 * 1024)
        size = request.headers.get("content-length")
        if size is None or not size.isdigit() or int(size) > body_limit:
            return JSONResponse({"detail": "Request size missing or too large"}, status_code=413)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store" if not request.url.path.startswith("/static/") else "no-cache"
    response.headers["Content-Security-Policy"] = "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if not DEMO:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    return response


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    return JSONResponse({"detail": "Invalid request fields", "fields": [
        ".".join(str(part) for part in item["loc"]) for item in exc.errors()[:15]
    ]}, status_code=422)


def audit(conn, actor, kind, target):
    conn.execute("INSERT INTO audit VALUES (?,?,?,?,?)", (uuid4().hex, now(), actor, kind, target))


def viewer(request: Request):
    if DEMO:
        if request.client is None or request.client.host not in {"127.0.0.1", "::1", "testclient"}:
            raise HTTPException(403, "Demo access is local only")
        return DEMO_IDENTITY
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "Sign in to Mail Buddy")
    with db() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE token_hash=? AND expires>?",
                           (hashlib.sha256(token.encode()).hexdigest(), now())).fetchone()
    if not row:
        raise HTTPException(401, "Your session expired")
    return {**json.loads(row["principal"]), "csrf": row["csrf"]}


def browser_write(request, principal):
    if not secrets.compare_digest(request.headers.get("x-csrf-token", ""), principal["csrf"]):
        raise HTTPException(403, "Request verification failed")


def require_roles(principal, *roles):
    if not set(principal["roles"]).intersection(roles):
        raise HTTPException(403, "Your role cannot access this view")


def integration(request: Request, authorization: str = Header("")):
    if DEMO:
        viewer(request)
    if not TOKEN or not secrets.compare_digest(authorization, "Bearer " + TOKEN):
        raise HTTPException(401, "Invalid integration identity")


@app.get("/auth/login")
async def login(request: Request):
    if DEMO:
        return RedirectResponse("/")
    request.session.clear()
    return await OAUTH.enterprise.authorize_redirect(request, PUBLIC_URL + "/auth/callback")


@app.get("/auth/callback")
async def callback(request: Request):
    if DEMO:
        raise HTTPException(404)
    try:
        claims = (await OAUTH.enterprise.authorize_access_token(request))["userinfo"]
        mapping = json.loads(os.environ["OIDC_ROLE_MAP"])
        role_claim = claims.get("roles", [])
        roles = sorted({mapping.get(r) for r in role_claim if isinstance(r, str)} & ROLES)
        domains = claims.get("mailbuddy_applications", [])
        if (not roles or not isinstance(role_claim, list) or not isinstance(domains, list) or
                any(not isinstance(d, str) for d in domains) or
                claims["iss"].rstrip("/") != os.environ["OIDC_ISSUER"].rstrip("/")):
            raise ValueError()
        identity = {"sub": claims["iss"] + "|" + claims["sub"], "name": claims.get("name") or claims["sub"],
                    "roles": roles, "applications": domains}
    except Exception as exc:
        logging.getLogger("mailbuddy.auth").warning("OIDC callback rejected (%s)", type(exc).__name__)
        raise HTTPException(403, "Enterprise sign-in failed or your account has no Mail Buddy role") from None
    token, csrf = secrets.token_urlsafe(40), secrets.token_urlsafe(32)
    with db() as conn:
        conn.execute("INSERT INTO sessions VALUES (?,?,?,?)", (hashlib.sha256(token.encode()).hexdigest(),
                     dump(identity), csrf, (datetime.now(timezone.utc) + timedelta(hours=8)).isoformat()))
        audit(conn, identity["sub"], "sign_in", "session")
    request.session.clear()
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(COOKIE, token, secure=True, httponly=True, samesite="lax", max_age=28800)
    return response


@app.post("/auth/logout")
def logout(request: Request, principal=Depends(viewer)):
    browser_write(request, principal)
    if not DEMO:
        token = request.cookies.get(COOKIE, "")
        with db() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(token.encode()).hexdigest(),))
            audit(conn, principal["sub"], "sign_out", "session")
    result = JSONResponse({"ok": True})
    result.delete_cookie(COOKIE, secure=not DEMO, httponly=True, samesite="lax")
    return result


def canonical_application(name, apps):
    if not name or name in apps:
        return name
    key = name.casefold()
    return next((app for app, cfg in apps.items()
                 if key in {label.casefold() for label in (app, *cfg.get("aliases", []))}), name)


def application_route(issue, application, route, sdm_defaults):
    app = application or {}
    distribution = app.get("routing_dls") or ([app["app_dl"]] if app.get("app_dl") else [])
    if issue["request_type"] == "Access Request":
        distribution = [*distribution, *(app.get("access_request_dls") or [])]
    shifts = {shift: group for shift, group in (app.get("shift_smes") or {}).items()
              if group["names"] or group["emails"]}
    overrides = {shift: group for shift, group in (app.get("shift_sdms") or {}).items()
                 if group["names"] or group["emails"]}
    sdms = {}
    for shift in ("APAC", "UK", "US"):
        group = overrides.get(shift) or ((sdm_defaults or {}).get(shift) if shift in shifts else None)
        if group and (group["names"] or group["emails"]):
            sdms[shift] = {**group, "source": "Application" if shift in overrides else "Default"}
    sme_emails = [email for group in shifts.values() for email in group["emails"]]
    sdm_emails = [email for group in sdms.values() for email in group["emails"]]
    to_by_email = {email.casefold(): email for email in (distribution or sme_emails)}
    destinations = list(to_by_email.values())
    cc_sources = (sme_emails if distribution else []) + sdm_emails
    cc = list({email.casefold(): email for email in cc_sources if email.casefold() not in to_by_email}.values()) if destinations else []
    if not distribution and not shifts:
        basis = "Routing info not mapped"
    elif not destinations:
        basis = "SMEs mapped · email addresses missing"
    else:
        basis = "Application DL and mapped SMEs" if distribution and shifts else "Application DL" if distribution else "Mapped SMEs"
    return {**route, "policy": "application", "mode": "Application routing", "basis": basis,
            "coverage": app.get("coverage"), "team": app.get("team"), "shift_smes": shifts, "shift_sdms": sdms,
            "application_dls": distribution, "to": destinations, "cc": cc,
            "recommended_dl": destinations[0] if destinations else None,
            "app_dl": distribution[0] if distribution else None,
            "l2_escalation": app.get("l2_escalation")}


def route_for(issue, apps, instant, clusters=None, routing_mode="scheduled", sdm_defaults=None):
    application = apps.get(canonical_application(issue["primary_application"], apps))
    route = {"team": None, "basis": "Human routing review", "support_window": None,
             "mode": None, "recommended_dl": None, "app_dl": None, "weekday_dl": None,
             "weekend_dl": None, "on_call_dl": None, "matched_window_dl": None, "recommended_cc": None,
             "cluster": None, "l2_escalation": None}
    if routing_mode == "application":
        return application_route(issue, application, route, sdm_defaults)
    if not application:
        return route
    route.update(app_dl=application.get("app_dl"), l2_escalation=application.get("l2_escalation"))
    cfg = application
    if clusters is not None:
        requested = issue.get("routing_cluster")
        # A single published cluster needs no disambiguation. Otherwise require an explicit selection.
        cluster = next((key for key in clusters if requested and key.casefold() == requested.casefold()), None)
        if not requested and len(clusters) == 1:
            cluster = next(iter(clusters))
        if not cluster:
            route["basis"] = "Confirm routing cluster"
            return route
        route["cluster"] = cluster
        cfg = clusters[cluster]
    for key in ("weekday_dl", "weekend_dl", "on_call_dl"):
        route[key] = cfg.get(key)
    local = instant.astimezone(ZoneInfo(cfg["timezone"]))
    windows = cfg.get("windows", [])
    if local.weekday() >= 5:
        route.update(mode="Weekend", team=cfg.get("weekend"), recommended_dl=route["weekend_dl"],
                     basis="Weekend coverage rule", support_window=f"Sat–Sun · {cfg['timezone']}")
    else:
        for window in windows:
            local_time = instant.astimezone(ZoneInfo(window["zone"]))
            if local_time.weekday() < 5 and window["start"] <= local_time.hour < window["end"]:
                route.update(mode="Weekday window", team=window["team"], matched_window_dl=window.get("dl"),
                             recommended_dl=window.get("dl") or route["weekday_dl"],
                             basis="Matched support window" if window.get("dl") else "Matched window · default weekday DL",
                             support_window=f"Mon–Fri {window['start']:02d}:00–{window['end']:02d}:00 · {window['zone']}")
                break
        else:
            if windows:
                route.update(mode="After hours", team=cfg.get("on_call"), recommended_dl=route["on_call_dl"],
                             basis="Outside configured support windows", support_window=cfg["timezone"])
            else:
                route.update(mode="Weekday", team=cfg["team"], recommended_dl=route["weekday_dl"],
                             basis="Default weekday route", support_window=f"Mon–Fri · {cfg['timezone']}")
    if route["recommended_dl"] and route["app_dl"] and route["app_dl"].lower() != route["recommended_dl"].lower():
        route["recommended_cc"] = route["app_dl"]
    return route


def load_routing(conn, revision, cache):
    if revision not in cache:
        row = conn.execute("SELECT value FROM settings WHERE revision=?", (revision,)).fetchone()
        cache[revision] = json.loads(row["value"]) if row else {"apps": {}}
    return cache[revision]


def apply_routing(conn, value, cache):
    config = load_routing(conn, value["run"]["configuration_revision"], cache)
    instant = datetime.fromisoformat(value["received_at"])
    for issue in value["issues"]:
        issue["route"] = route_for(issue, config["apps"], instant, config.get("routing_clusters"),
                                   config.get("routing_mode"), config.get("sdm_defaults"))
    return value


def validate_result_sources(result):
    try:
        trusted_link(result.source_link, SOURCE_HOSTS)
        for issue in result.issues:
            trusted_link(issue.guidance.link, KNOWLEDGE_HOSTS)
    except ValueError:
        raise HTTPException(422, "A supplied source reference is unapproved") from None


def project(result, config):
    value = result.model_dump(mode="json")
    for assessment in value["issues"]:
        category = assessment["request_type"]
        matched = assessment["same_issue_correspondence"]
        tickets = assessment["tickets"]
        marker = assessment["correspondence_subject_ticket"]
        configured_cc = config["servicenow_cc"]
        if matched and (not configured_cc or configured_cc.lower() != (assessment["correspondence_cc"] or "").lower()
                        or not marker or not re.fullmatch(r"(?:INC|TASK)[0-9]{3,16}", marker)
                        or not tickets or any(t["verification"] != "email_only" or t["state"] or t["assignment"] for t in tickets)
                        or not any(t["reference"] == marker for t in tickets)
                        or assessment["disposition"] != "Existing"):
            raise HTTPException(422, "Existing correspondence requires approved thread markers and email-only ticket evidence")
        assessment["primary_application"] = canonical_application(assessment["primary_application"], config["apps"])
        assessment["route"] = route_for(assessment, config["apps"], result.received_at, config.get("routing_clusters"),
                                        config.get("routing_mode"), config.get("sdm_defaults"))
        application = config["apps"].get(assessment["primary_application"]) or {}
        assessment["folder"] = application.get("folder") if matched and len(assessment["application_candidates"]) <= 1 else None
        assessment["folder_status"] = ("Verified mapping" if assessment["folder"] else "Folder recommendation needs confirmation") if matched else "Not applicable"
        assessment["record_type"] = None
        if assessment["disposition"] == "New" and not matched:
            assessment["record_type"] = (
                "Incident" if category == "Incident" else "Catalog Request" if category in
                {"Access Request", "Service Request", "Question"} else None
            )
        reasons = [assessment["human_review_reason"]] if assessment["human_review_reason"] else []
        if assessment["disposition"] == "Uncertain":
            reasons.append("Confirm the association before merging this work.")
        if not matched and not assessment["route"]["recommended_dl"]:
            reasons.append(assessment["route"]["basis"] + "." if config.get("routing_mode") == "application"
                           else "Confirm the application or support DL.")
        if not assessment["priority"] and not matched:
            reasons.append("Priority needs review.")
        if assessment["record_type"] == "Catalog Request" and not assessment["catalog_item"]:
            reasons.append("Approved catalog item needs confirmation.")
        assessment["human_review_reason"] = " ".join(dict.fromkeys(reasons)) or None
        assessment["closure_ready"] = assessment["closure_candidate"] and not any(
            item["blocking"] and item["status"] != "Resolved" for item in assessment["dependencies"])
        group = assessment["work_key"] if assessment["disposition"] != "Uncertain" else None
        group_basis = [assessment["primary_application"], group] if group and assessment["primary_application"] else [result.message_id, assessment["id"]]
        assessment["work_id"] = "WI-" + hashlib.sha256(dump(group_basis).encode()).hexdigest()[:12].upper()
    return value


def accept(result):
    validate_result_sources(result)
    digest = hashlib.sha256(dump(result.model_dump(mode="json")).encode()).hexdigest()
    with db() as conn:
        receipt = conn.execute("SELECT digest FROM result_receipts WHERE message_id=? AND revision=?",
                               (result.message_id, result.revision)).fetchone()
        if receipt:
            if receipt["digest"] == "expired":
                raise HTTPException(410, "Result version expired")
            if receipt["digest"] != digest:
                raise HTTPException(409, "Result revision already contains a different payload")
            return {"state": "duplicate", "revision": result.revision}
        config = conn.execute("SELECT value FROM settings WHERE revision=?", (result.run.configuration_revision,)).fetchone()
        if not config:
            raise HTTPException(409, "Configuration version is unknown")
        value = project(result, json.loads(config["value"]))
        raw = dump(value)
        if SECRET_PATTERN.search(raw):
            raise HTTPException(422, "Result contains credential-like content")
        saved = now()
        inserted = conn.execute("INSERT INTO results VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
                     (result.message_id, result.revision, result.received_at.isoformat(), saved, raw)).rowcount
        if not inserted:
            receipt = conn.execute("SELECT digest FROM result_receipts WHERE message_id=? AND revision=?",
                                   (result.message_id, result.revision)).fetchone()
            if receipt:
                if receipt["digest"] == "expired":
                    raise HTTPException(410, "Result version expired")
                if receipt["digest"] != digest:
                    raise HTTPException(409, "Result revision already contains a different payload")
                return {"state": "duplicate", "revision": result.revision}
            prior = conn.execute("SELECT payload FROM results WHERE message_id=? AND revision=?",
                                 (result.message_id, result.revision)).fetchone()
            existing = json.loads(prior["payload"])
            for issue in existing["issues"]:
                issue.setdefault("decision_note", None)
                issue.setdefault("correlation_reason", None)
                issue.setdefault("routing_cluster", None)
                issue.setdefault("routing_cluster_reason", None)
                if "recommended_dl" in issue.get("route", {}):
                    issue["route"].setdefault("cluster", None)
                    issue["route"].setdefault("l2_escalation", None)
                    if issue["route"].get("basis") == "Application weekend rule":
                        issue["route"]["basis"] = "Weekend coverage rule"
            # Before routing DLs were introduced, the stored projection contained the
            # same inputs but a smaller route and an earlier fallback review message.
            if any("recommended_dl" not in issue.get("route", {}) for issue in existing["issues"]):
                comparison = json.loads(raw)
                for payload in (existing, comparison):
                    for issue in payload["issues"]:
                        issue.pop("route", None)
                        reason = issue["human_review_reason"] or ""
                        for suffix in ("Confirm the application or support route.", "Confirm the application or support DL."):
                            reason = reason.replace(suffix, "").strip()
                        issue["human_review_reason"] = " ".join(reason.split()) or None
                identical = dump(existing) == dump(comparison)
            else:
                identical = dump(existing) == raw
            if not identical:
                raise HTTPException(409, "Result revision already contains a different payload")
            return {"state": "duplicate"}
        conn.execute("INSERT INTO result_receipts VALUES (?,?,?)", (result.message_id, result.revision, digest))
        promoted = conn.execute("""INSERT INTO current_results VALUES (?,?)
            ON CONFLICT(message_id) DO UPDATE SET revision=excluded.revision
            WHERE current_results.revision < excluded.revision""", (result.message_id, result.revision)).rowcount
        conn.execute("""INSERT INTO runs VALUES (?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET
                     state=excluded.state, updated_at=excluded.updated_at, summary=excluded.summary""",
                     (result.run.id, "Available", saved, dump(value["run"])))
        audit(conn, "glean", "result_saved" if promoted else "older_result_received", result.message_id)
    return {"state": "available" if promoted else "older_revision", "revision": result.revision}


@app.get("/api/v1/glean/configuration", dependencies=[Depends(integration)])
def glean_configuration():
    with db() as conn:
        config = settings(conn)
    published = workbook_config(config["value"])
    return {"schema_version": "1", "configuration_revision": config["revision"],
            "mailbox": "app.services@umusic.com",
            "applications": {name: {"aliases": app.get("aliases", []), **(
                {"coverage": app.get("coverage")} if published.get("routing_mode") == "application" else {})}
                for name, app in published["apps"].items()},
            "routing_mode": published.get("routing_mode", "scheduled"),
            "routing_clusters": {key: {"timezone": cluster["timezone"]} for key, cluster in published["routing_clusters"].items()}
                if published.get("routing_mode") != "application" and config["value"].get("routing_clusters") is not None else {},
            "verified_servicenow_cc": published["servicenow_cc"]}


@app.get("/api/v1/glean/schema", dependencies=[Depends(integration)])
def glean_schema():
    return {"result": Result.model_json_schema(), "failure": ReportFailure.model_json_schema()}


@app.post("/api/v1/glean/results", dependencies=[Depends(integration)])
def accept_result(result: Result):
    return accept(result)


@app.post("/api/v1/glean/failures", dependencies=[Depends(integration)])
def report_failure(failure: ReportFailure):
    with db() as conn:
        saved = now()
        # Preserve successful run metadata, and key failure notifications separately per message.
        failure_key = "failure:" + hashlib.sha256(dump([failure.run_id, failure.message_id]).encode()).hexdigest()
        conn.execute("""INSERT INTO runs VALUES (?,?,?,?) ON CONFLICT(run_id) DO NOTHING""",
                     (failure_key, "Refresh failed", saved, dump(failure.model_dump())))
        audit(conn, "glean", "run_failure", failure.run_id)
    return {"state": "recorded"}


def full_access(principal):
    return bool({"admin", "operations"}.intersection(principal["roles"]))


def allowed_issue(issue, principal):
    return full_access(principal) or ("domain" in principal["roles"] and
                                      issue["primary_application"] in principal["applications"])


def current(conn, only_work=None, principal=None):
    rows = conn.execute("""SELECT r.* FROM current_results c JOIN results r
        ON r.message_id=c.message_id AND r.revision=c.revision ORDER BY r.received_at DESC, r.message_id""")
    routing_cache = {}
    overrides = {(entry["message_id"], entry["issue_id"]): entry
                 for entry in conn.execute("SELECT * FROM work_overrides")}
    for row in rows:
        value = apply_routing(conn, json.loads(row["payload"]), routing_cache)
        for issue in value["issues"]:
            override = overrides.get((value["message_id"], issue["id"]))
            if override and override["application"] == (issue["primary_application"] or ""):
                issue["work_id"] = override["work_id"]
                issue["correlation_reason"] = "Reviewer decision: " + override["reason"]
        items = [i for i in value["issues"] if allowed_issue(i, principal) and
                 (only_work is None or i["work_id"] == only_work)]
        if not items and (only_work or not full_access(principal) or value["content_status"] != "withheld"):
            continue
        if not full_access(principal) and not all(allowed_issue(i, principal) for i in value["issues"]):
            value.update(subject=None, sender_label=None, source_link=None, attachment_count=None)
        yield {**value, "issues": items, "saved_at": row["saved_at"]}


@app.get("/api/v1/session")
def session(principal=Depends(viewer)):
    return {"user": principal, "demo": DEMO,
            "insight_export": "admin" in principal["roles"] and bool(os.getenv("RECORDS_EXPORT_APPROVAL_ID"))}


@app.get("/api/v1/work")
def work(query: str = "", limit: int = 50, offset: int = 0, priority: str = "",
         disposition: str = "", application: str = "", review: bool = False, principal=Depends(viewer)):
    require_roles(principal, "admin", "operations", "domain")
    groups = {}
    messages = 0
    withheld = 0
    with db() as conn:
        for message in current(conn, principal=principal):
            messages += 1
            withheld += message["content_status"] == "withheld"
            for issue in message["issues"]:
                work_id = issue["work_id"]
                row = groups.setdefault(work_id, {**issue, "message_count": 0, "received_at": message["received_at"],
                                                     "saved_at": message["saved_at"]})
                row.setdefault("source_message_id", message["message_id"])
                row.setdefault("result_revision", message["revision"])
                row.setdefault("_messages", set()).add(message["message_id"])
                row["urgent"] = row["urgent"] or issue["urgent"]
    ordered = sorted(groups.values(), key=lambda i: (
        not i["urgent"], {"P1": 0, "P2": 1}.get(i["priority"], 2), not i["human_review_reason"],
        i["disposition"] != "New", i["work_id"]))
    reviews_available = True
    reviewed = set()
    try:
        with db("feedback") as conn:
            reviewed = {(row["message_id"], row["result_revision"], row["issue_id"])
                        for row in conn.execute("SELECT DISTINCT message_id,result_revision,issue_id FROM feedback")}
    except Exception:
        reviews_available = False
    for item in ordered:
        key = (item.pop("source_message_id"), item["result_revision"], item["id"])
        item["validation_status"] = ("Unavailable" if not reviews_available else
            "Reviewed fields" if key in reviewed else "Awaiting review")
        item["message_count"] = len(item.pop("_messages"))
    counts = {"messages": messages, "work_items": len(groups), "needs_review": sum(bool(i["human_review_reason"]) for i in ordered),
              "urgent": sum(i["urgent"] for i in ordered), "withheld": withheld}
    term = query.lower().strip()[:200]
    filtered = [i for i in ordered if
                (not priority or i["priority"] == priority) and
                (not disposition or i["disposition"] == disposition) and
                (not application or i["primary_application"] == application) and
                (not review or i["human_review_reason"]) and
                (not term or term in " ".join((i["title"], i["primary_application"] or "", i["work_id"],
                                              " ".join(t["reference"] for t in i["tickets"]))).lower())]
    start, size = max(0, offset), max(1, min(limit, 100))
    return {"items": filtered[start:start+size], "counts": counts, "total": len(filtered), "offset": start,
            "applications": sorted({item["primary_application"] for item in ordered if item["primary_application"]})}


@app.get("/api/v1/intake")
def intake(query: str = "", offset: int = 0, principal=Depends(viewer)):
    require_roles(principal, "admin", "operations", "domain")
    term = query.lower().strip()[:200]
    with db() as conn:
        messages = list(current(conn, principal=principal))
        audit(conn, principal["sub"], "intake_read", "mailbox")
    items = []
    for message in messages:
        links = [{key: issue[key] for key in ("work_id", "title", "request_type", "primary_application",
                                               "disposition", "intake_signal")} for issue in message["issues"]]
        if term and term not in " ".join([message["subject"] or "", message["sender_label"] or ""] +
                                         [link["title"] for link in links]).lower():
            continue
        items.append({**{key: message[key] for key in ("subject", "sender_label", "received_at", "saved_at",
                      "source_link", "revision", "content_status")}, "work_items": links})
    start = max(0, offset)
    return {"items": items[start:start+50], "total": len(items), "count": len(messages),
            "withheld": sum(message["content_status"] == "withheld" for message in messages)}


@app.get("/api/v1/dashboard")
def dashboard(principal=Depends(viewer)):
    require_roles(principal, "admin", "operations", "leadership")
    aggregate_viewer = {**principal, "roles": ["operations"]} if "leadership" in principal["roles"] else principal
    topics = ("request_type", "primary_application", "priority", "disposition", "intake_signal")
    with db() as conn:
        messages = list(current(conn, principal=aggregate_viewer))
        run_counts = dict((row["state"], row["count"]) for row in
                          conn.execute("SELECT state, COUNT(*) AS count FROM runs GROUP BY state"))
    groups = {}
    for message in messages:
        for issue in message["issues"]:
            head = groups.setdefault(issue["work_id"], dict(issue))
            head["urgent"] = head["urgent"] or issue["urgent"]
    issues = list(groups.values())
    return {"emails": len(messages), "work_items": len(issues), "withheld": sum(m["content_status"] == "withheld" for m in messages),
            "urgent": sum(i["urgent"] for i in issues), "needs_review": sum(bool(i["human_review_reason"]) for i in issues),
            "blocking": sum(any(d["blocking"] and d["status"] != "Resolved" for d in i["dependencies"]) for i in issues),
            "closure_ready": sum(i["closure_ready"] for i in issues),
            "breakdowns": {topic: dict(Counter(i[topic] or "Unknown" for i in issues)) for topic in topics},
            "runs": run_counts}


@app.get("/api/v1/work/{work_id}")
def detail(work_id: str, principal=Depends(viewer)):
    require_roles(principal, "admin", "operations", "domain")
    with db() as conn:
        messages = list(current(conn, only_work=work_id, principal=principal))
        if not messages:
            raise HTTPException(404, "Work Item unavailable")
        audit(conn, principal["sub"], "work_read", work_id)
        message_ids = {m["message_id"] for m in messages}
        failures = []
        if full_access(principal):
            for row in conn.execute("SELECT updated_at,summary FROM runs WHERE state=? ORDER BY updated_at DESC LIMIT 100",
                                    ("Refresh failed",)):
                failure = json.loads(row["summary"])
                if any(m["message_id"] == failure.get("message_id") and row["updated_at"] > m["saved_at"] for m in messages):
                    failures.append(failure["reason"])
        authorized = {}
        for message_id in message_ids:
            authorized[message_id] = { (row["revision"], issue["id"])
                for row in conn.execute("SELECT revision,payload FROM results WHERE message_id=?", (message_id,))
                for issue in json.loads(row["payload"])["issues"]
                if allowed_issue(issue, principal)}
    reviews = []
    available = True
    try:
        with db("feedback") as conn:
            for message in messages:
                ids = {i["id"] for i in message["issues"]}
                reviews.extend(dict(row) for row in conn.execute(
                    "SELECT * FROM feedback WHERE message_id=? ORDER BY created_at DESC", (message["message_id"],))
                    if row["issue_id"] in ids and (row["result_revision"], row["issue_id"]) in authorized[message["message_id"]])
    except Exception:
        available = False
    return {"messages": messages, "feedback": reviews, "feedback_available": available, "refresh_failures": failures}


@app.post("/api/v1/work/association")
def change_association(value: WorkAssociation, request: Request, principal=Depends(viewer)):
    require_roles(principal, "admin", "operations", "domain")
    browser_write(request, principal)
    if SECRET_PATTERN.search(value.reason):
        raise HTTPException(422, "Remove credentials from the reason")
    with db() as conn:
        conn.execute("UPDATE current_results SET revision=revision WHERE message_id=?", (value.message_id,))
        groups = list(current(conn, principal=principal))
        message = next((m for m in groups if m["message_id"] == value.message_id), None)
        issue = next((i for i in message["issues"] if i["id"] == value.issue_id), None) if message else None
        if not issue:
            raise HTTPException(404, "Issue unavailable")
        if message["revision"] != value.result_revision or issue["work_id"] != value.current_work_id:
            raise HTTPException(409, "Work Item changed. Reload before saving.")
        key = (value.message_id, value.issue_id)
        if value.action == "reset":
            conn.execute("DELETE FROM work_overrides WHERE message_id=? AND issue_id=?", key)
            raw = conn.execute("SELECT payload FROM results WHERE message_id=? AND revision=?",
                               (value.message_id, value.result_revision)).fetchone()
            target = next(i["work_id"] for i in json.loads(raw["payload"])["issues"] if i["id"] == value.issue_id)
        else:
            target = value.target_work_id
            if value.action == "link":
                matches = [i for m in groups if m["message_id"] != value.message_id
                           for i in m["issues"] if i["work_id"] == target]
                if not issue["primary_application"] or not matches or any(
                        i["primary_application"] != issue["primary_application"] for i in matches):
                    raise HTTPException(422, "Choose an accessible Work Item for the same application on another email")
            else:
                target = "WI-" + uuid4().hex[:12].upper()
            conn.execute("""INSERT INTO work_overrides VALUES (?,?,?,?,?,?,?,?)
                         ON CONFLICT(message_id,issue_id) DO UPDATE SET work_id=excluded.work_id,
                         application=excluded.application,reason=excluded.reason,actor=excluded.actor,
                         changed_at=excluded.changed_at""",
                         (*key, value.current_work_id, target, issue["primary_application"] or "",
                          value.reason, principal["sub"], now()))
        audit(conn, principal["sub"], "work_" + value.action, value.message_id)
    return {"work_id": target}


@app.post("/api/v1/feedback")
def feedback(review: Review, request: Request, principal=Depends(viewer)):
    require_roles(principal, "admin", "operations", "domain")
    browser_write(request, principal)
    if SECRET_PATTERN.search(dump(review.model_dump())):
        raise HTTPException(422, "Remove credentials from the correction or notes")
    with db() as conn:
        if not DEMO or DEMO_POSTGRES:
            conn.execute("SELECT pg_advisory_xact_lock_shared(?)", (52413062,))
        conn.execute("UPDATE current_results SET revision=revision WHERE message_id=?", (review.message_id,))
        current_entry = conn.execute("""SELECT r.payload FROM current_results c JOIN results r
                                      ON r.message_id=c.message_id AND r.revision=c.revision WHERE c.message_id=?""",
                                     (review.message_id,)).fetchone()
        if not current_entry or not any(i["id"] == review.issue_id and allowed_issue(i, principal)
                                        for i in json.loads(current_entry["payload"])["issues"]):
            raise HTTPException(404, "Reviewed insight unavailable")
        entry = conn.execute("SELECT payload FROM results WHERE message_id=? AND revision=?",
                             (review.message_id, review.revision)).fetchone()
        reviewed_result = apply_routing(conn, json.loads(entry["payload"]), {}) if entry else None
        found = next((i for i in reviewed_result["issues"] if i["id"] == review.issue_id and
                      allowed_issue(i, principal)), None) if reviewed_result else None
        if not found:
            raise HTTPException(404, "Reviewed result version unavailable")
        actor = principal["sub"]
        role = next(r for r in ("admin", "operations", "domain") if r in principal["roles"])
        values = (review.id, review.message_id, review.revision, review.issue_id, review.field, review.verdict,
                  dump(found[review.field]), review.corrected_value, review.notes, actor, role, now())
        with db("feedback") as conn:
            count = conn.execute("""INSERT INTO feedback(id,message_id,result_revision,issue_id,field,verdict,
                                 original_value,corrected_value,notes,actor,role,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                                 ON CONFLICT DO NOTHING""", values).rowcount
            if not count:
                old = conn.execute("SELECT * FROM feedback WHERE id=?", (review.id,)).fetchone()
                keys = ("id", "message_id", "result_revision", "issue_id", "field", "verdict",
                        "original_value", "corrected_value", "notes", "actor", "role")
                if tuple(old[key] for key in keys) != values[:-1]:
                    raise HTTPException(409, "Review ID already used")
    return {"state": "saved", "id": review.id}


@app.get("/api/v1/settings")
def get_settings(principal=Depends(viewer)):
    require_roles(principal, "admin")
    with db() as conn:
        saved = settings(conn)
    editable = workbook_config(saved["value"])
    return {**saved, "template_layout": template_layout(saved["value"]),
            "editable_config": {**{key: editable[key] for key in ("apps", "routing_clusters", "servicenow_cc")},
                                "routing_mode": saved["value"].get("routing_mode", "scheduled"),
                                "routing_context": saved["value"].get("routing_context", {}),
                                "sdm_defaults": saved["value"].get("sdm_defaults", {})}}


@app.get("/api/v1/settings/workbook/template")
def configuration_template(prefill: bool = False, layout: Literal["applications", "legacy"] | None = None,
                           principal=Depends(viewer)):
    require_roles(principal, "admin")
    with db() as conn:
        config = settings(conn)["value"]
    filename = "Mail-Buddy-Current-Configuration.xlsx" if prefill else "Mail-Buddy-Configuration.xlsx"
    use_applications = layout == "applications" or (layout is None and config.get("routing_mode") == "application")
    contents = (export_application_configuration(config, prefill) if use_applications else
                export_configuration(ROOT / "templates/mail-buddy-configuration.xlsx", config, prefill))
    return Response(contents, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.put("/api/v1/settings/workbook/layout")
def set_template_layout(value: TemplateSetup, request: Request, principal=Depends(viewer)):
    require_roles(principal, "admin")
    browser_write(request, principal)
    try:
        headers = normalize_template_headers(value.headers)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    with db() as conn:
        current_settings = settings(conn)
        if current_settings["revision"] != value.expected_revision:
            raise HTTPException(409, "Settings changed. Reload and try again.")
        config = {**current_settings["value"], "template_headers": headers, "template_layout_version": LAYOUT_VERSION}
        if SECRET_PATTERN.search(dump(headers)):
            raise HTTPException(422, "Remove credentials from template headings.")
        revision = save_settings_revision(conn, value.expected_revision, config, principal["sub"], "template_layout_saved")
    return {"revision": revision}


@app.post("/api/v1/settings/workbook/preview")
async def configuration_preview(request: Request, expected_revision: int, principal=Depends(viewer)):
    require_roles(principal, "admin")
    browser_write(request, principal)
    if request.headers.get("content-type") != XLSX:
        raise HTTPException(415, "Upload an .xlsx configuration workbook.")
    raw = bytearray()
    async for part in request.stream():
        raw.extend(part)
        if len(raw) > MAX_UPLOAD:
            raise HTTPException(413, "Upload an Excel workbook of 2 MB or less.")

    def review_workbook():
        with db() as conn:
            current_settings = settings(conn)
        if current_settings["revision"] != expected_revision:
            raise HTTPException(409, "Settings changed. Reopen Configuration before uploading.")
        try:
            result = preview_configuration(raw, current_settings)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except Exception:
            raise HTTPException(422, "Could not read this workbook. Use a fresh copy of the Excel template.") from None
        if SECRET_PATTERN.search(dump(result["configuration"])):
            raise HTTPException(422, "Remove credentials from the workbook.")
        return result

    return await asyncio.to_thread(review_workbook)


def save_settings_revision(conn, current_revision, value, actor, event):
    revision = current_revision + 1
    if not conn.execute("INSERT INTO settings VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
                        (revision, dump(value), actor, now())).rowcount:
        raise HTTPException(409, "Settings changed. Reload and try again.")
    audit(conn, actor, event, str(revision))
    return revision


@app.put("/api/v1/settings")
def set_settings(value: Settings, request: Request, principal=Depends(viewer)):
    require_roles(principal, "admin")
    browser_write(request, principal)
    new_value = value.model_dump(exclude={"expected_revision"})
    if value.routing_clusters is not None:
        for name, cfg in new_value["apps"].items():
            new_value["apps"][name] = {key: cfg[key] for key in APP_FIELDS}
        for name, cfg in new_value["routing_clusters"].items():
            new_value["routing_clusters"][name] = {key: cfg[key] for key in (*CLUSTER_FIELDS, "windows")}
    if SECRET_PATTERN.search(dump(new_value)):
        raise HTTPException(422, "Remove credentials from settings")
    with db() as conn:
        current_settings = settings(conn)
        if current_settings["revision"] != value.expected_revision:
            raise HTTPException(409, "Settings changed. Reload and try again")
        for key in ("routing_mode", "routing_context", "sdm_defaults"):
            if key not in value.model_fields_set and key in current_settings["value"]:
                new_value[key] = current_settings["value"][key]
        for key in ("template_headers", "template_layout_version"):
            if key in current_settings["value"]:
                new_value[key] = current_settings["value"][key]
        revision = save_settings_revision(conn, value.expected_revision, new_value, principal["sub"], "settings_saved")
    return {"revision": revision}


@app.get("/api/v1/runs")
def runs(principal=Depends(viewer)):
    require_roles(principal, "admin", "operations", "audit")
    with db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM runs ORDER BY updated_at DESC LIMIT 100")]


@app.get("/api/v1/quality")
def quality(principal=Depends(viewer)):
    require_roles(principal, "admin", "operations", "leadership")
    with db("feedback") as conn:
        return [dict(r) for r in conn.execute(
            "SELECT field, verdict, COUNT(*) AS count FROM feedback GROUP BY field, verdict ORDER BY field, verdict")]


@app.get("/api/v1/feedback/register")
def feedback_register(principal=Depends(viewer)):
    require_roles(principal, "admin", "operations")
    with db() as conn:
        visible = {m["message_id"] for m in current(conn, principal=principal) if m["content_status"] == "permitted"}
    with db("feedback") as conn:
        entries = [dict(row) for row in conn.execute("SELECT * FROM feedback ORDER BY created_at DESC,id DESC LIMIT 100")
                   if row["message_id"] in visible]
        trend = [{"day": row["day"], "verdict": row["verdict"], "count": row["count"]} for row in conn.execute(
            """SELECT SUBSTR(created_at,1,10) AS day, verdict, COUNT(*) AS count FROM feedback
               GROUP BY SUBSTR(created_at,1,10), verdict ORDER BY day DESC, verdict LIMIT 120""")]
    return {"entries": entries, "trend": trend}


@app.get("/api/v1/audit")
def audit_log(principal=Depends(viewer)):
    require_roles(principal, "admin", "audit")
    with db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM audit ORDER BY at_time DESC LIMIT 100")]


@app.get("/api/v1/audit/export")
def export_audit(limit: int = 1000, principal=Depends(viewer)):
    require_roles(principal, "admin", "audit")
    with db() as conn:
        rows = [dict(row) for row in conn.execute("SELECT * FROM audit ORDER BY at_time DESC,event_id DESC LIMIT ?",
                                                  (min(max(limit, 1), 10000),))]
        audit(conn, principal["sub"], "audit_export", str(len(rows)))
    return JSONResponse({"exported_at": now(), "items": rows},
                        headers={"Content-Disposition": 'attachment; filename="mail-buddy-audit.json"'})


@app.get("/api/v1/admin/insights/export")
def export_insights(limit: int = 1000, principal=Depends(viewer)):
    require_roles(principal, "admin")
    approval = os.getenv("RECORDS_EXPORT_APPROVAL_ID")
    if not approval:
        raise HTTPException(409, "Insight export requires approved records policy")
    with db() as conn:
        from itertools import islice
        messages = list(islice(current(conn, principal=principal), max(1, min(limit, 10000))))
        visible = {(m["message_id"], m["revision"], i["id"]) for m in messages for i in m["issues"]}
        result = []
        for message in messages:
            result.append({"message_id": message["message_id"], "revision": message["revision"],
                           "received_at": message["received_at"], "content_status": message["content_status"],
                           "issues": [{key: issue[key] for key in ("id", "work_id", "request_type", "disposition",
                                       "priority", "primary_application", "record_type")} for issue in message["issues"]]})
        audit(conn, principal["sub"], "insights_export", approval)
    with db("feedback") as conn:
        reviews = [dict(row) for row in conn.execute("""SELECT message_id,result_revision,issue_id,field,verdict,created_at
                   FROM feedback ORDER BY created_at DESC,id DESC LIMIT 10000""")
                   if (row["message_id"], row["result_revision"], row["issue_id"]) in visible]
    return JSONResponse({"exported_at": now(), "insights": result, "field_verdicts": reviews},
                        headers={"Content-Disposition": 'attachment; filename="mail-buddy-insights.json"'})


@app.get("/api/v1/admin/retention")
def retention_preview(principal=Depends(viewer)):
    require_roles(principal, "admin")
    from maintenance import sweep
    try:
        return sweep()
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


def event_cursor(principal):
    with db() as conn:
        association = conn.execute("SELECT MAX(at_time) AS latest FROM audit "
            "WHERE kind IN ('work_split','work_link','work_reset')").fetchone()["latest"]
        if full_access(principal):
            latest = conn.execute("""SELECT MAX(r.saved_at) AS latest, COUNT(*) AS total
                FROM current_results c JOIN results r ON r.message_id=c.message_id AND r.revision=c.revision""").fetchone()
            run = conn.execute("SELECT MAX(updated_at) AS latest FROM runs").fetchone()["latest"]
            state = [latest["latest"], latest["total"], run, association]
        else:
            state = [(m["message_id"], m["revision"], [i["work_id"] for i in m["issues"]])
                     for m in current(conn, principal=principal)]
    return hashlib.sha256(dump(state).encode()).hexdigest()


@app.get("/api/v1/events")
async def events(request: Request, principal=Depends(viewer)):
    require_roles(principal, "admin", "operations", "domain")

    async def updates():
        previous = None
        for _ in range(60):
            if await request.is_disconnected():
                break
            try:
                live = await asyncio.to_thread(viewer, request)
            except HTTPException:
                break
            state = await asyncio.to_thread(event_cursor, live)
            if previous != state:
                yield f"event: refresh\ndata: {state}\n\n"
                previous = state
            else:
                yield ": heartbeat\n\n"
            await asyncio.sleep(2)

    return StreamingResponse(updates(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})


@app.get("/api/v1/ready")
def ready():
    try:
        readiness()
    except Exception:
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ready", "stores": "postgresql" if DEMO_POSTGRES or not DEMO else "sqlite"}


@app.get("/api/v1/health")
def health():
    return {"status": "ok", "mode": "demo" if DEMO else "enterprise"}


@app.get("/")
def home():
    return FileResponse(ROOT / "static/index.html")


app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
