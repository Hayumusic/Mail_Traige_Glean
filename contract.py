from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

Text = Annotated[str, Field(min_length=1, max_length=600)]
Key = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_.:/=+@-]+$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Evidence(Strict):
    field: Key
    kind: Literal["explicit", "inferred", "unknown"]
    reason: Text
    confidence: float | None = Field(None, ge=0, le=1)


class Ticket(Strict):
    reference: Annotated[str, Field(pattern=r"^[A-Z]{2,10}[0-9]{3,16}$")]
    verification: Literal["email_only", "verified", "uncertain"]
    source: Text
    state: Text | None = None
    assignment: Text | None = None


class Guidance(Strict):
    status: Literal["found", "no_verified_guidance", "unavailable", "not_applicable"] = "not_applicable"
    title: Text | None = None
    link: Text | None = None
    next_step: Text | None = None

    @model_validator(mode="after")
    def complete(self):
        if self.status == "found" and not all((self.title, self.link, self.next_step)):
            raise ValueError("Guidance requires title, link and next step")
        if self.status != "found" and any((self.title, self.link, self.next_step)):
            raise ValueError("Guidance details require a found status")
        return self


class Dependency(Strict):
    reference: Text
    status: Literal["Open", "In progress", "Resolved", "Unknown"]
    blocking: bool = False


class Issue(Strict):
    id: Key
    title: Text
    summary: Text
    request_type: Literal["Incident", "Access Request", "Service Request", "Question", "Unknown", "Other"]
    intake_signal: Literal["Email", "Monitoring alert", "Ticket update", "Other"] = "Email"
    disposition: Literal["New", "Existing", "Uncertain"]
    primary_application: Text | None = None
    routing_cluster: Text | None = None
    routing_cluster_reason: Text | None = None
    dependent_applications: list[Text] = Field(default_factory=list, max_length=10)
    application_candidates: list[Text] = Field(default_factory=list, max_length=10)
    work_key: Key | None = None
    correlation_reason: Text | None = None
    decision_note: Text | None = None
    priority: Literal["P1", "P2", "P3", "P4"] | None = None
    affected_users: int | None = Field(None, ge=0)
    impact: Text | None = None
    missing_facts: list[Text] = Field(default_factory=list, max_length=12)
    confidence: float | None = Field(None, ge=0, le=1)
    evidence: list[Evidence] = Field(default_factory=list, max_length=20)
    tickets: list[Ticket] = Field(default_factory=list, max_length=10)
    same_issue_correspondence: bool = False
    correspondence_cc: Text | None = None
    correspondence_subject_ticket: Key | None = None
    catalog_item: Text | None = None
    approval_notes: Text | None = None
    lifecycle: Literal["Open", "Investigating", "Waiting for user", "Waiting for dependency", "Resolution reported", "Unknown"] = "Unknown"
    closure_candidate: bool = False
    dependencies: list[Dependency] = Field(default_factory=list, max_length=12)
    human_review_reason: Text | None = None
    urgent: bool = False
    recommendation: Text
    next_step: Text
    guidance: Guidance = Field(default_factory=Guidance)
    communication: list[Text] = Field(default_factory=list, max_length=8)
    clarification_questions: list[Text] = Field(default_factory=list, max_length=8)


class Coverage(Strict):
    scope: Text
    from_time: AwareDatetime | None = None
    to_time: AwareDatetime | None = None
    reviewed: int = Field(ge=0)
    more: Literal["yes", "no", "unknown"]


class Run(Strict):
    id: Key
    trigger: Literal["new_email", "ad_hoc", "backlog"]
    agent_version: Key
    configuration_revision: int = Field(ge=1)
    coverage: Coverage | None = None


class Result(Strict):
    schema_version: Literal["1"]
    mailbox: Literal["app.services@umusic.com"]
    message_id: Key
    conversation_id: Key
    revision: int = Field(ge=1, le=2147483647)
    generated_at: AwareDatetime
    received_at: AwareDatetime
    content_status: Literal["permitted", "withheld"]
    subject: Text | None = None
    sender_label: Text | None = None
    source_link: Text | None = None
    attachment_count: int | None = Field(None, ge=0)
    issues: list[Issue] = Field(default_factory=list, max_length=10)
    run: Run

    @model_validator(mode="after")
    def check_content(self):
        if self.content_status == "withheld":
            if self.issues or any(x is not None for x in
                                  (self.subject, self.sender_label, self.source_link, self.attachment_count)):
                raise ValueError("Withheld messages cannot include source content")
        elif not self.issues or not self.subject:
            raise ValueError("Permitted results require subject and at least one issue")
        if len({issue.id for issue in self.issues}) != len(self.issues):
            raise ValueError("Issue IDs must be unique")
        return self


DLAddress = Annotated[str, Field(pattern=r"^[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+$", max_length=254)]


class Window(Strict):
    zone: Text
    start: int = Field(ge=0, lt=24)
    end: int = Field(gt=0, le=24)
    team: Text
    dl: DLAddress | None = None

    @model_validator(mode="after")
    def valid(self):
        if self.start >= self.end:
            raise ValueError("Support window must end after it starts")
        try:
            ZoneInfo(self.zone)
        except (KeyError, ValueError) as exc:
            raise ValueError("Invalid time zone") from exc
        return self


SupportShift = Literal["APAC", "UK", "US"]


class ShiftContacts(Strict):
    names: list[Text] = Field(default_factory=list, max_length=40)
    emails: list[DLAddress] = Field(default_factory=list, max_length=40)


class Application(Strict):
    team: Text | None = None
    aliases: list[Text] = Field(default_factory=list, max_length=30)
    l2_escalation: DLAddress | None = None
    app_dl: DLAddress | None = None
    weekday_dl: DLAddress | None = None
    weekend_dl: DLAddress | None = None
    on_call_dl: DLAddress | None = None
    folder: Text | None = None
    timezone: Text = "UTC"
    on_call: Text | None = None
    weekend: Text | None = None
    windows: list[Window] = Field(default_factory=list, max_length=24)
    coverage: Literal["Onshore", "Offshore"] | None = None
    shift_smes: dict[SupportShift, ShiftContacts] = Field(default_factory=dict)
    shift_sdms: dict[SupportShift, ShiftContacts] = Field(default_factory=dict)
    routing_dls: list[DLAddress] = Field(default_factory=list, max_length=30)
    access_request_dls: list[DLAddress] = Field(default_factory=list, max_length=30)

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (KeyError, ValueError) as exc:
            raise ValueError("Invalid time zone") from exc
        return value


class RoutingCluster(Application):
    """Shared support coverage, independent of the application catalogue."""
    timezone: Text
    team: Text


class Settings(Strict):
    expected_revision: int = Field(ge=1)
    apps: dict[Text, Application] = Field(max_length=500)
    routing_clusters: dict[Text, RoutingCluster] | None = Field(None, max_length=500)
    servicenow_cc: Annotated[str, Field(pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$", max_length=254)] | None = None
    routing_mode: Literal["application", "scheduled"] = "scheduled"
    sdm_defaults: dict[SupportShift, ShiftContacts] = Field(default_factory=dict)
    routing_context: dict[Literal["Shift Timings", "All Email Lookups", "Context"], list[
        Annotated[list[Annotated[str, Field(max_length=1500)]], Field(max_length=12)]
    ]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def unique_names(self):
        names = {}
        if any(len(rows) > 501 for rows in self.routing_context.values()):
            raise ValueError("Routing reference sheets support up to 501 rows each")
        for name, app in self.apps.items():
            if app.coverage == "Offshore" and ("APAC" in app.shift_smes or "APAC" in app.shift_sdms):
                raise ValueError(f"Use the UK or US shift fields for offshore application {name}")
            for label in (name, *app.aliases):
                key = label.casefold()
                if key in names and names[key] != name:
                    raise ValueError(f"Application name or alias is shared by {names[key]} and {name}")
                names[key] = name
        clusters = self.routing_clusters or {}
        if len({name.casefold() for name in clusters}) != len(clusters):
            raise ValueError("Cluster names must be unique")
        return self


class TemplateSetup(Strict):
    expected_revision: int = Field(ge=1)
    headers: dict[Text, list[Annotated[str, Field(max_length=60)]]] = Field(max_length=4)


class Review(Strict):
    id: Key
    message_id: Key
    revision: int = Field(ge=1)
    issue_id: Key
    field: Literal["request_type", "disposition", "priority", "primary_application", "dependent_applications",
                   "tickets", "impact", "route", "folder", "record_type", "recommendation", "next_step"]
    verdict: Literal["Correct", "Partially Correct", "Incorrect", "Not Enough Evidence"]
    corrected_value: Text | None = None
    notes: Annotated[str, Field(max_length=2000)] = ""


def trusted_link(value, hosts):
    if not value:
        return
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or parsed.hostname not in hosts or parsed.username or
            parsed.password or parsed.port not in (None, 443)):
        raise ValueError("Link host is not approved")


class ReportFailure(Strict):
    run_id: Key
    message_id: Key | None = None
    reason: Literal["delivery_failed", "access_denied", "analysis_failed", "source_unavailable"]


class WorkAssociation(Strict):
    message_id: Key
    issue_id: Key
    result_revision: int = Field(ge=1)
    current_work_id: Key
    action: Literal["split", "link", "reset"]
    target_work_id: Key | None = None
    reason: Annotated[str, Field(min_length=3, max_length=300)]

    @model_validator(mode="after")
    def valid_target(self):
        if (self.action == "link") != (self.target_work_id is not None):
            raise ValueError("Supply a target Work Item only for the link action")
        if self.target_work_id == self.current_work_id:
            raise ValueError("Choose a different Work Item")
        return self
