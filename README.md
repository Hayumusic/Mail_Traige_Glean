# Mail Buddy Phase 1

Local review build for the Glean read-only iteration. The Build 3.2.1 source and ZIP remain separate.

## Start the demo

Run `./start-demo.sh` from this directory and open http://127.0.0.1:8892/. Installation requires access to the Python package registry on first run. The demo binds to loopback and loads six synthetic Work Items and one withheld message. It uses two SQLite files under `data/` and a synthetic reviewer identity. Do not expose demo mode on a shared host.

Open a Work Item to review the recommendation, support routing, next step, ticket provenance, evidence, and suggested communication. Field feedback is saved with the original analysis and revision. Glean Runs, Feedback Quality, Configuration and Audit are accessible from the sidebar.

## Backend and PostgreSQL deployment

The Dockerfile builds a non-root FastAPI container. On an approved TLS host set the variables in `.env.example` through its secret manager. Create two distinct PostgreSQL databases and run `python -m store` with separately privileged migration connection strings. Give the runtime identity only the database access necessary for its role and use verified database TLS. Start via the Docker image or Uvicorn behind the approved reverse proxy. Configure the proxy to permit the event stream without buffering and authorize the published URL in the enterprise OIDC provider.

The production profile requires enterprise OIDC, separate database locations, HTTPS and an ingestion secret. No Outlook, Graph, ServiceNow or Jira credentials are used. The backend has no external mail or ticket write path. Local PostgreSQL, TLS, restore, and the signed OIDC fixture passed. Enterprise tenant and target-host validation are pending. See [the production runbook](PRODUCTION_RUNBOOK.md).

- `migrations/insights.sql` owns accepted versions, the current version pointer, settings, runs, sessions and operational audit.
- `migrations/feedback.sql` stores reviews with exact message, result and issue identities, the original value, verdict, correction, notes, reviewer identity and role.
- Application code connects to both stores. The Glean integration and browser communicate through the API.

## Glean contract

Phase 1 receives a structured result from an approved Glean result delivery tool. The repository contains no live Glean connection. The development schema in `contract.py` is a proposed adapter contract until a redacted real result is captured and mapped against Set 11A. The local demo publishes OpenAPI at `/api/openapi.json`.

- `GET /api/v1/glean/configuration` and `GET /api/v1/glean/schema`: bearer-authenticated approved scope and result contract.
- `POST /api/v1/glean/results`: bearer-authenticated delivery. Send stable message/conversation IDs, a monotonic revision per message, the configuration revision used, sensitivity disposition, and permitted issue evidence. Supply approved source links only. Retrying the same revision and content is idempotent. A delayed revision cannot replace a newer one.
- `POST /api/v1/glean/failures`: bearer-authenticated run failure notification. Include the message ID if known. Previously accepted analysis is retained.
- `GET /api/v1/events`: authenticated server-sent refresh notifications. The browser refetches permitted data after a notification. Reviews in progress stay associated with the old result rather than silently switching.
- `POST /api/v1/feedback`: browser session and CSRF protected. Save a review with an idempotent submission ID and result revision. There is no feedback delivery to Glean.

See [agent integration handoff](GLEAN_HANDOFF.md) and [sample payload](examples/sap-access.json).

## Verification and remaining work

Run `python -m unittest discover -s tests -v` from the project root. Run `node --check static/app.js` for frontend syntax. The automated flows exercise authorization, strict result validation, ticket branch rules, grouping, duplicate and stale results, failed refresh, and local version-linked feedback.

The [backend acceptance report](verification/ACCEPTANCE.md) records local functional, pressure, TLS, identity fixture, and restore evidence. Before the enterprise pilot, validate the real mailbox trigger and manual runs, capture the existing Glean result, and confirm the field map, authorized sender, revision mechanism, and sensitivity handling. Confirm enterprise OIDC and source access, target host and monitoring, and the approved capacity and records policies. Phase 2 is a separate approval.

## Restored review workspace

Mail Intake lists individual permitted messages. Operations Queue lists Work Items with the operational output and one overall validation flag. Submit reviews in the Operations Queue Work Item drawer. Feedback & AI Quality displays the saved field verdicts, corrections, and notes. The drawer includes a decision note and the associated email timeline. Needs Review, Feedback & AI Quality, and Executive Dashboard are independent views. The synthetic DNS certificate example has two related emails under one Work Item. See [the Glean iteration prompt](GLEAN_ITERATION_PROMPT.md) for the added decision and correlation inputs.


### Application and SME routing

In Configuration, upload the Onshore Application and Offshore Application sheets. Each application can have its assignment group, application DLs and mapped shift SMEs. Each shift can list names and confirmed email addresses. A blank assignment group is allowed. For new analyses using this configuration, Mail Buddy recommends the application DLs as To and confirmed SME addresses as CC. With no applicable DL, the confirmed SME addresses become To. Every mapped shift participates regardless of the email's received time. Named SMEs without email addresses stay visible for human review. A route without a DL or SMEs displays Routing info not mapped. An access-only DL applies to Access Requests.

The reference sheets Shift Timings, All Email Lookups and Context are saved for administrators and can be exported with the current mappings. Mail Buddy does not use them to select recipients. Existing analysis versions retain their historical routing configuration, including scheduled routing in older versions.

Use SDM Defaults to set shared SDM names and confirmed email addresses for each applicable APAC, UK or US support shift. Application-specific SDM columns take precedence for that shift. For a mapped SME shift with no application-specific SDM, Mail Buddy adds the shift default to Recommended CC when there is a confirmed To recipient. The arrival time does not select the SDM.

### Excel configuration uploads

Download a blank template or the current mappings. Complete the application sheets and preview before saving. Enter Delete in the optional Action column to remove an application. Omitted entries are retained. Previously saved aliases, Outlook folders and L2 escalation DLs remain on application updates. Quick Setup continues to edit the legacy template headings. ServiceNow's verified correspondence address can be updated with the legacy template. A blank ServiceNow sheet keeps the saved address.

