# Mail Buddy Phase 1 backend acceptance

## Verified locally

| Check | Result |
|---|---|
| Functional suite | Seven passing checks covering access and closed payload validation, configuration and customized workbook round-tripping, shared UK weekend routing, triage correspondence, grouping correction, historical review linkage, governed retention and export. |
| PostgreSQL pressure | 400 unique results and 80 version-linked reviews over 20 concurrent workers. The run covered 860 API calls, including duplicate, refresh, stale-revision, queue and dashboard calls. Zero unexpected API outcomes or count/version mismatches. |
| PostgreSQL pressure timing | p95: ingest 114.5 ms, feedback 127.7 ms, queue 297.8 ms, dashboard 305.8 ms. The application ran in an in-process test client with real PostgreSQL 17 over verified TLS. These times exclude Glean and target-host traffic. |
| PostgreSQL backup and restore | Both databases dumped and restored into fresh UTF-8 targets. The checked snapshot matched 410 current result pointers, 570 result versions, 80 feedback records, and audited supporting records. Zero orphaned feedback references. |
| Enterprise application profile | Ran the production application mode over local HTTPS with distinct scoped database roles and `sslmode=verify-full`. A local signed OIDC fixture verified PKCE sign-in, rejection of an invalid nonce, domain scoping, protected export, secure cookies and logout. |
| Concurrent duplicate and refresh | Eight simultaneous HTTPS deliveries of one revision produced one accepted result and seven duplicates. An already-open event stream received a changed refresh event. |
| Syntax | Python compilation and JavaScript syntax passed. |

The first PostgreSQL run exposed a SQL_ASCII database encoding mismatch. Startup now rejects databases that are not UTF-8, and the repeat pressure and restore runs passed on UTF-8. The fixture issuer is synthetic. No enterprise credentials or mailbox contents entered this verification.

Evidence: [pressure results](postgres-pressure.json), [restore results](postgres-restore.json), [enterprise fixture results](enterprise-fixture.json).

## Remaining production acceptance

- Map an authorized, redacted Glean payload and prove the new email and ad hoc paths. Confirm stable issue/message IDs, how the adapter assigns revisions, and protection of source links and sensitive content.
- Verify enterprise OIDC, permissions and roles in the actual tenant. Complete host/TLS configuration, Docker image verification on the chosen platform, and monitoring.
- Agree on capacity goals, records retention and export approval, and operational ownership. Run the target-host acceptance and a representative load/soak check before live pilot traffic.
