from copy import deepcopy
from datetime import datetime, timedelta, timezone

from contract import Result
from store import db

SCENARIOS = [
    ("Royalties batch stalled overnight", "Royalties", "Incident", "P1", "New",
     "Confirm the business cutoff and have the on-call lead review the outage.", True),
    ("SAP access for a new starter", "SAP", "Access Request", "P3", "New",
     "Confirm the requested SAP role and the approved access catalog item.", False),
    ("DNS records updated for storefront", "DNS", "Incident", "P4", "Existing",
     "Review the Web Services folder suggestion and retain the existing ticket reference.", False),
    ("Where can I check the domain expiry?", "DNS", "Question", "P4", "New",
     "Review the domain guide and confirm the approved question catalog item.", False),
    ("Monthly Royalties service export", "Royalties", "Service Request", "P3", "New",
     "Confirm the approved export service catalog item.", False),
    ("Monitoring alert: repeated portal timeouts", None, "Incident", None, "Uncertain",
     "Confirm the impacted application and whether this repeats existing work.", False),
]


def sample(index, revision=1):
    title, application, request, priority, disposition, next_step, urgent = SCENARIOS[index]
    received = datetime(2026, 11, 24, 9, 20, tzinfo=timezone.utc) - timedelta(minutes=index * 31)
    issue = {
        "id": "main", "title": title, "summary": title + ". Synthetic scenario for local review.",
        "request_type": request, "disposition": disposition, "primary_application": application,
        "priority": priority, "urgent": urgent, "confidence": .93 if application else .42,
        "impact": "Finance processing blocked across regions." if urgent else None,
        "affected_users": 80 if urgent else None,
        "recommendation": "Escalate for immediate human review" if urgent else
            "Existing-ticket correspondence" if disposition == "Existing" else
            "Recommend Catalog Request" if request != "Incident" else "Investigate possible recurrence",
        "next_step": next_step, "decision_note": next_step + " The decision is advisory and based on the synthetic evidence shown.", "evidence": [{"field": "request_type", "kind": "explicit",
            "reason": "Based on the reported intent in this synthetic example.", "confidence": .9}],
    }
    if index == 0:
        issue.update(dependencies=[{"reference": "Upstream finance batch", "status": "Open", "blocking": True}],
                     lifecycle="Waiting for dependency", intake_signal="Monitoring alert")
    if index == 1:
        issue.update(missing_facts=["Required SAP role"], clarification_questions=["Which SAP role does the starter need?"],
                     communication=["Explain the catalog approval step before access is granted."])
    if index == 2:
        issue.update(same_issue_correspondence=True, correspondence_cc="notifications@example.test",
                     correspondence_subject_ticket="INC0049012", tickets=[{"reference": "INC0049012",
                     "verification": "email_only", "source": "Subject and prior CC evidence"}])
    if index == 3:
        issue["guidance"] = {"status": "found", "title": "Domain management guidance",
                             "link": "https://knowledge.example.test/domain-expiry", "next_step": "Review the expiry checklist."}
    if index == 4:
        issue["catalog_item"] = "Synthetic Royalties export request"
    if index == 5:
        issue.update(intake_signal="Monitoring alert", application_candidates=["DNS", "Royalties"])
    return {
        "schema_version": "1", "mailbox": "app.services@umusic.com", "message_id": f"synthetic-{index+1}",
        "conversation_id": f"synthetic-conversation-{index+1}", "revision": revision,
        "generated_at": (received + timedelta(seconds=revision)).isoformat(), "received_at": received.isoformat(),
        "content_status": "permitted", "subject": title, "sender_label": "Synthetic sender", "attachment_count": 0,
        "issues": [issue], "run": {"id": f"synthetic-run-{index+1}-{revision}", "trigger": "new_email",
                                   "agent_version": "synthetic-v1", "configuration_revision": 1},
    }


def seed(accept):
    with db() as conn:
        already_seeded = conn.execute("SELECT 1 FROM current_results LIMIT 1").fetchone()
        examples = {row["message_id"]: row["revision"] for row in conn.execute(
            "SELECT message_id,revision FROM current_results WHERE message_id IN (?,?)",
            ("synthetic-thread-start", "synthetic-thread-follow-up"))}
    if not already_seeded:
        for index in range(len(SCENARIOS)):
            accept(Result.model_validate(sample(index)))
        withheld = deepcopy(sample(5))
        withheld.update(message_id="synthetic-withheld", conversation_id="synthetic-withheld",
                        content_status="withheld", subject=None, sender_label=None, attachment_count=None, issues=[])
        withheld["run"]["id"] = "synthetic-withheld"
        accept(Result.model_validate(withheld))
    if any(examples.get(f"synthetic-thread-{suffix}", 0) < 2 for suffix in ("start", "follow-up")):
        for suffix, hour in (("start", 7), ("follow-up", 8)):
            if examples.get(f"synthetic-thread-{suffix}", 0) >= 2:
                continue
            payload = sample(2, revision=2)
            received = datetime(2026, 11, 24, hour, 12, tzinfo=timezone.utc)
            payload.update(message_id=f"synthetic-thread-{suffix}", conversation_id="synthetic-dns-thread",
                           received_at=received.isoformat(), generated_at=(received+timedelta(seconds=5)).isoformat())
            payload["run"]["id"] = payload["message_id"]
            issue = payload["issues"][0]
            payload["subject"] = ("INC0049112 · DNS certificate rotation" if suffix=="start"
                                  else "Re: INC0049112 · DNS certificate rotation")
            issue.update(title="DNS certificate rotation correspondence", work_key="dns-inc0049112",
                         correspondence_subject_ticket="INC0049112",
                         summary="Rotation follow-up in the same ticket conversation." if suffix=="follow-up"
                             else "Initial rotation correspondence with approved ServiceNow CC.",
                         decision_note="The subject and verified CC establish existing-ticket correspondence. Suggest Web Services filing for human review.",
                         correlation_reason="Same DNS certificate issue, conversation and INC reference; the initial email carries the approved CC marker.")
            issue["tickets"][0]["reference"] = "INC0049112"
            accept(Result.model_validate(payload))


    with db() as conn:
        weekend_exists = conn.execute("SELECT 1 FROM current_results WHERE message_id=?",
                                      ("synthetic-weekend-routing",)).fetchone()
    if not weekend_exists:
        payload = sample(1)
        instant = datetime(2026, 11, 22, 8, 0, tzinfo=timezone.utc)
        title = "SAP weekend access routing"
        payload.update(message_id="synthetic-weekend-routing", conversation_id="synthetic-weekend-routing",
                       subject=title, received_at=instant.isoformat(), generated_at=instant.isoformat())
        payload["run"]["id"] = payload["message_id"]
        payload["issues"][0].update(title=title, summary="Synthetic Sunday intake to demonstrate weekend routing.")
        accept(Result.model_validate(payload))
