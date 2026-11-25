import os
from tempfile import TemporaryDirectory
import unittest

os.environ["MAILBUDDY_DEMO"] = "1"
os.environ["GLEAN_INGEST_TOKEN"] = "synthetic-integration"

from fastapi.testclient import TestClient
from app import app, viewer
from seed import sample
from store import db


class Flow(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        os.environ["MAILBUDDY_DATA_DIR"] = self.directory.name
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.directory.cleanup)
        self.addCleanup(self.client.__exit__, None, None, None)
        self.headers = {"Authorization": "Bearer synthetic-integration"}
        self.csrf = {"X-CSRF-Token": "local-demo"}

    def deliver(self, payload):
        return self.client.post("/api/v1/glean/results", json=payload, headers=self.headers)

    def find(self, title):
        return self.client.get("/api/v1/work", params={"query": title}).json()["items"][0]

    def test_permissions_and_closed_contract(self):
        self.assertEqual(self.client.post("/api/v1/glean/results", json=sample(0)).status_code, 401)
        self.assertEqual(self.deliver({**sample(0), "body": "Raw email"}).status_code, 422)
        self.assertEqual(self.deliver({**sample(0), "mailbox": "other@example.test"}).status_code, 422)
        self.assertEqual(self.deliver({**sample(0), "source_link": "https://example.test/email"}).status_code, 422)
        self.assertEqual(self.client.post("/api/v1/actions/1/execute", json={}).status_code, 404)

    def test_versioned_delivery_feedback_and_failure(self):
        item = self.find("SAP access")
        self.assertEqual(item["record_type"], "Catalog Request")
        self.assertEqual(self.deliver(sample(1, 3)).json()["state"], "available")
        self.assertEqual(self.deliver(sample(1, 2)).json()["state"], "older_revision")
        self.assertEqual(self.deliver(sample(1, 3)).json()["state"], "duplicate")
        edit = sample(1, 3)
        edit["issues"][0]["priority"] = "P2"
        self.assertEqual(self.deliver(edit).status_code, 409)
        review = dict(id="review-1", message_id="synthetic-2", revision=1, issue_id="main",
                      field="priority", verdict="Partially Correct", corrected_value="P4", notes="Test note")
        self.assertEqual(self.client.post("/api/v1/feedback", json=review).status_code, 403)
        for _ in range(2):
            self.assertEqual(self.client.post("/api/v1/feedback", json=review, headers=self.csrf).status_code, 200)
        fail = dict(run_id="refresh-fail", message_id="synthetic-2", reason="analysis_failed")
        self.assertEqual(self.client.post("/api/v1/glean/failures", json=fail, headers=self.headers).status_code, 200)
        data = self.client.get("/api/v1/work/" + item["work_id"]).json()
        self.assertEqual(data["messages"][0]["revision"], 3)
        self.assertEqual(data["refresh_failures"], ["analysis_failed"])
        self.assertEqual(len(data["feedback"]), 1)
        self.assertEqual(data["feedback"][0]["result_revision"], 1)
        self.assertEqual(data["feedback"][0]["original_value"], '"P3"')
        with db() as conn:
            self.assertIsNone(conn.execute("SELECT name FROM sqlite_master WHERE name='feedback'").fetchone())

    def test_thread_markers_and_distinct_issues(self):
        dns = self.find("DNS records")
        self.assertEqual(dns["folder"], "Web Services")
        self.assertIsNone(dns["record_type"])
        invalid = sample(2, 2)
        invalid["issues"][0]["correspondence_cc"] = "unapproved@example.test"
        self.assertEqual(self.deliver(invalid).status_code, 422)
        item = sample(2, 3)
        separate = sample(1)["issues"][0]
        item["issues"].append({**separate, "id": "separate", "title": "Distinct SAP request in DNS thread"})
        self.assertEqual(self.deliver(item).status_code, 200)
        self.assertNotEqual(dns["work_id"], self.find("Distinct SAP")["work_id"])
        app.dependency_overrides[viewer] = lambda: {"sub": "dns", "roles": ["domain"], "applications": ["DNS"]}
        try:
            self.assertEqual(self.client.get("/api/v1/work/" + self.find("DNS records")["work_id"]).json()[
                "messages"][0]["subject"], None)
            self.assertEqual(self.client.get("/api/v1/work?query=Distinct").json()["items"], [])
            self.assertEqual(self.client.get("/api/v1/audit").status_code, 403)
        finally:
            app.dependency_overrides.clear()

    def test_glean_contract_and_work_grouping_override(self):
        self.assertEqual(self.client.get("/api/v1/glean/configuration").status_code, 401)
        contract = self.client.get("/api/v1/glean/schema", headers=self.headers).json()
        self.assertIn("routing_cluster", contract["result"]["$defs"]["Issue"]["properties"])
        configuration = self.client.get("/api/v1/glean/configuration", headers=self.headers).json()
        self.assertEqual(configuration["configuration_revision"], 1)
        self.assertNotIn("feedback", configuration)
        self.assertEqual(self.client.get("/api/v1/ready").json()["stores"], "sqlite")
        pair = self.find("DNS certificate rotation")
        original = pair["work_id"]
        self.assertEqual(pair["message_count"], 2)
        mutation = {"message_id": "synthetic-thread-follow-up", "issue_id": "main",
                    "result_revision": 2, "current_work_id": original, "action": "split",
                    "reason": "Treat the follow-up separately in this example"}
        response = self.client.post("/api/v1/work/association", json=mutation, headers=self.csrf)
        self.assertEqual(response.status_code, 200, response.text)
        split = response.json()["work_id"]
        self.assertNotEqual(split, original)
        self.assertEqual(len(self.client.get("/api/v1/work/" + split).json()["messages"]), 1)
        self.assertEqual(self.client.post("/api/v1/work/association", json=mutation,
                                          headers=self.csrf).status_code, 409)
        relink = {**mutation, "current_work_id": split, "action": "link", "target_work_id": original}
        self.assertEqual(self.client.post("/api/v1/work/association", json=relink,
                                          headers=self.csrf).json()["work_id"], original)

    def test_workbook_roundtrip_and_shared_cluster(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from configuration_workbook import XLSX
        settings = self.client.get("/api/v1/settings").json()
        headers = {name: [item["label"] for item in columns] for name, columns in settings["template_layout"].items()}
        headers["Applications"][1] = "Business application"
        response = self.client.put("/api/v1/settings/workbook/layout",
                                   json={"expected_revision":1,"headers":headers},headers=self.csrf)
        self.assertEqual(response.status_code, 200, response.text)
        blank = self.client.get("/api/v1/settings/workbook/template").content
        workbook = load_workbook(BytesIO(blank))
        self.assertEqual(workbook["Applications"]["B1"].value, "Business application")
        for name in ("App A","App B"):
            row = workbook["Applications"].max_row + 1
            for i, val in enumerate(("Upsert",name,"Owner","Alias "+name,None,
                                     "app@example.test","escalate@example.test"),1):
                workbook["Applications"].cell(row,i,val)
        sheet=workbook["Routing Clusters"]
        for i,val in enumerate(("Upsert","UK","Europe/London","UK team","uk-day@example.test",
                                 "uk-weekend@example.test"),1):
            sheet.cell(2,i,val)
        output=BytesIO()
        workbook.save(output)
        preview=self.client.post("/api/v1/settings/workbook/preview?expected_revision=2",content=output.getvalue(),
                                 headers={**self.csrf,"Content-Type":XLSX})
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(self.client.put("/api/v1/settings",json=preview.json()["configuration"],
                                         headers=self.csrf).status_code,200)
        payload=sample(1)
        payload.update(message_id="shared-uk", conversation_id="shared-uk",
                       received_at="2026-11-22T09:30:00Z")
        payload["run"].update(id="shared-uk",configuration_revision=3)
        payload["issues"][0].update(primary_application="Alias App A",routing_cluster="UK",
                                    title="Shared UK weekend scenario")
        self.assertEqual(self.deliver(payload).status_code,200)
        issue=self.find("Shared UK weekend scenario")
        self.assertEqual(issue["primary_application"],"App A")
        self.assertEqual(issue["route"]["recommended_dl"],"uk-weekend@example.test")
        self.assertEqual(issue["route"]["l2_escalation"],"escalate@example.test")
        exported = self.client.get("/api/v1/settings/workbook/template?prefill=true")
        self.assertEqual(exported.status_code, 200)
        roundtrip = self.client.post("/api/v1/settings/workbook/preview?expected_revision=3",
                                     content=exported.content, headers={**self.csrf,"Content-Type":XLSX})
        self.assertEqual(roundtrip.status_code,200,roundtrip.text)
        self.assertTrue(all(item["kind"]=="Unchanged" for item in roundtrip.json()["applications"]))
        self.assertTrue(all(item["kind"]=="Unchanged" for item in roundtrip.json()["clusters"]))

    def test_governed_retention_and_export(self):
        from unittest.mock import patch
        from maintenance import sweep
        for version in (2,3):
            self.assertEqual(self.deliver(sample(1,version)).status_code,200)
        review = dict(id="retain-review", message_id="synthetic-2", revision=2, issue_id="main",
                      field="priority", verdict="Correct", notes="")
        self.assertEqual(self.client.post("/api/v1/feedback",json=review,headers=self.csrf).status_code,200)
        with db() as conn:
            conn.execute("UPDATE results SET saved_at=? WHERE message_id=?",
                         ("2000-01-01T00:00:00+00:00","synthetic-2"))
        with patch.dict(os.environ,{"RETENTION_HISTORICAL_DAYS":"1","RETENTION_APPROVAL_ID":"synthetic-policy"}):
            self.assertEqual(sweep()["counts"]["historical_results"], 1)
            self.assertEqual(sweep(True)["counts"]["historical_results"], 1)
        with db() as conn:
            versions = sorted(row["revision"] for row in conn.execute(
                "SELECT revision FROM results WHERE message_id=?", ("synthetic-2",)))
        self.assertEqual(versions,[2,3])
        self.assertEqual(self.deliver(sample(1)).status_code,410)
        export = self.client.get("/api/v1/audit/export")
        self.assertEqual(export.status_code,200)
        self.assertTrue(any(item["kind"]=="retention_applied" for item in export.json()["items"]))

    def test_insight_export_requires_policy_and_excludes_content(self):
        from unittest.mock import patch
        endpoint = "/api/v1/admin/insights/export"
        with patch.dict(os.environ, {"RECORDS_EXPORT_APPROVAL_ID":""}):
            self.assertEqual(self.client.get(endpoint).status_code,409)
        with patch.dict(os.environ, {"RECORDS_EXPORT_APPROVAL_ID":"synthetic-export-policy"}):
            result = self.client.get(endpoint)
            self.assertEqual(result.status_code,200)
            self.assertIn("insights",result.json())
            self.assertNotIn("source_link",result.text)
            self.assertNotIn("subject",result.text)
            self.assertNotIn("notes",result.text)
            app.dependency_overrides[viewer] = lambda: {"sub":"audit", "roles":["audit"], "applications":[]}
            try:
                self.assertEqual(self.client.get(endpoint).status_code,403)
                self.assertEqual(self.client.get("/api/v1/audit/export").status_code,200)
            finally:
                app.dependency_overrides.clear()


if __name__ == "__main__":
    unittest.main()
