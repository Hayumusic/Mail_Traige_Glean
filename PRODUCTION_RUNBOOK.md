# Mail Buddy production runbook

## Deploy

1. Provision two distinct UTF-8 PostgreSQL databases with verified TLS. Give each runtime connection a separate scoped role, and give migrations their own credentials. Keep both database URLs and the CA material server-side. The application requires `sslmode=verify-full` in both production connection strings.
2. Run `python -m store` once with migration credentials. Each database records its migration versions. Set the runtime credentials afterward. Deploy the non-root image using `Dockerfile` behind the approved HTTPS proxy. Leave `MAILBUDDY_DEMO` unset.
3. Configure enterprise OIDC, allowed viewer roles and application scope, Glean's ingestion secret, and authorized source hosts through the host's secret management. Configure the `/auth/callback` URL at the enterprise provider. Keep `/api/v1/events` unbuffered. `/api/v1/health` is liveness and `/api/v1/ready` probes both stores.
4. Set operating limits with the host, including ingress rate limits for authentication and Glean, request size limits, and database pool capacity per worker. Configure error and readiness monitoring. The pressure report does not establish a production capacity limit.
5. Send the approved Glean tool owner [the iteration prompt](GLEAN_ITERATION_PROMPT.md). Verify a redacted email from trigger through the UI, including stable versions, permissions, feedback persistence and refresh. Phase 1 has no external write path.

## Operations

- The Work Item drawer supports split, link, and restore of Glean grouping with a reason. Authorized reviewers can link only to a current Work Item for the same application on a distinct email. The analysis and its feedback remain tied to the original result version.
- Audit administrators and auditors can download a bounded JSON audit export. An export is itself audited. The optional admin insights export requires RECORDS_EXPORT_APPROVAL_ID and includes bounded metadata and field verdicts. It excludes source links, email text, user correction values, and notes.
- `python -m maintenance` previews retention eligibility. After the records owner approves configuration, schedule `python -m maintenance --apply` with an explicitly privileged maintenance database role. Set `RETENTION_APPROVAL_ID` and the policy durations shown in `.env.example`. A zero duration preserves that category. Historical results with surviving feedback and all current results are preserved. Purging current analyses is a separate records decision. Each apply is audited.
- Back up both PostgreSQL stores with encrypted storage and coordinated recovery. For a consistent backup pair, pause deliveries, UI changes and scheduled maintenance during both snapshots, or use an infrastructure procedure that guarantees a consistent recovery point. Rehearse pg_restore into fresh databases, then confirm feedback references an existing restored analysis version.
- Reuse the previous deployment artifact for rollback. Preserve data and consult the migration history before switching database versions.

## Pilot acceptance

Run the functional suite and repeat the synthetic pressure check in a disposable environment. The local PostgreSQL and restore checks use synthetic data. Complete the enterprise OIDC callback and role review, real Glean delivery and source permissions, approved retention periods, approved operational capacity, and target-host/monitoring checks before live App Services pilot data is admitted.
