"""Offline checks for the job registry and the read-only case lookup. No network, no Salesforce."""
import json, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config, jobs, salesforce  # noqa: E402

TMP = Path(tempfile.mkdtemp())
jobs.FILE = TMP / "jobs.json"

FIELDS = {
    "CaseNumber": {"label": "Case Number", "type": "string", "custom": False},
    "Subject": {"label": "Subject", "type": "string", "custom": False},
    "Status": {"label": "Status", "type": "picklist", "custom": False},
    "Priority": {"label": "Priority", "type": "picklist", "custom": False},
    "ContactEmail": {"label": "Contact Email", "type": "email", "custom": False},
    "LastModifiedDate": {"label": "Last Modified Date", "type": "datetime", "custom": False},
    "Region__c": {"label": "Region", "type": "string", "custom": True},
}


class FakeSf:
    """Stands in for salesforce._soql and records every query so the tests can check nothing but SELECTs are sent."""
    def __init__(self, contact_email="jane@test.com"):
        self.queries, self.contact_email = [], contact_email

    def __call__(self, q):
        self.queries.append(q)
        if "FROM Case WHERE CaseNumber" in q:
            return [{"Id": "500X", "ContactEmail": self.contact_email, "Contact": {"Email": None}, "SuppliedEmail": None}] if "00001044" in q else []
        if "FROM Case WHERE Id" in q:
            return [{"CaseNumber": "00001044", "Subject": "Printer", "Status": "Working", "Priority": "High", "ContactEmail": None, "LastModifiedDate": "2026-11-26T10:00:00.000+0000",
                     "Region__c": "EMEA", "Owner": {"Name": "Sam Agent"}, "Contact": {"Name": "Jane"}, "Account": None}]
        if "FROM CaseComment" in q:
            return [{"CommentBody": "We are on it", "CreatedDate": "2026-11-26T09:00:00.000+0000", "CreatedBy": {"Name": "Sam Agent"}}]
        return []


class Base(unittest.TestCase):
    def setUp(self):
        self.sf = FakeSf()
        salesforce._soql = self.sf
        salesforce._fields = lambda: FIELDS
        config.CASE_INFO_REQUIRE_EMAIL_MATCH = True
        jobs._jobs.clear()


class JobsTest(Base):
    def test_lifecycle_and_restart(self):
        jobs.start("case_a", "direct", {"action": "update", "case_number": "00001044", "requestor_email": "Jane@Test.com"})
        self.assertEqual(jobs.get("case_a")["status"], "running")
        jobs.finish("case_a", "succeeded", "Done.")
        self.assertEqual(jobs.get("case_a")["status"], "succeeded")
        jobs.start("case_b", "recipe", {"action": "comment", "case_number": "1044"})
        jobs.load()  # simulate a restart: the running job is closed as failed, the finished one is kept
        self.assertEqual(jobs.get("case_a")["status"], "succeeded")
        self.assertEqual(jobs.get("case_b")["status"], "failed")
        self.assertIn("restarted", jobs.get("case_b")["message"])

    def test_latest_for_case_matches_padded_numbers_and_requester(self):
        jobs.start("case_a", "direct", {"case_number": "00001044", "requestor_email": "jane@test.com"})
        self.assertEqual(jobs.latest_for_case("1044", "jane@test.com")["request_id"], "case_a")
        self.assertIsNone(jobs.latest_for_case("1044", "someone@else.com"))
        self.assertIsNone(jobs.latest_for_case("9999"))


class InfoTest(Base):
    def test_default_view_and_plain_words(self):
        r = salesforce.case_info({"case_number": "1044", "requestor_email": "JANE@test.com"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["fields"]["Owner"], "Sam Agent")
        self.assertEqual(r["fields"]["Status"], "Working")
        self.assertEqual(r["fields"]["Region"], "EMEA")
        self.assertNotIn("Account", r["fields"])  # empty values are left out of the default view
        self.assertEqual(r["comments"][0]["text"], "We are on it")

    def test_any_field_by_name_label_or_word(self):
        r = salesforce.case_info({"case_number": "00001044", "requestor_email": "jane@test.com", "fields": "who is assigned, priority, last modified date, region, bogus"})
        self.assertEqual(r["fields"]["Owner"], "Sam Agent")  # "who is assigned" is understood from the word "assigned"
        self.assertEqual(r["fields"]["Priority"], "High")
        self.assertEqual(r["fields"]["Last Modified Date"], "2026-11-26T10:00:00.000+0000")
        r3 = salesforce.case_info({"case_number": "00001044", "requestor_email": "jane@test.com", "fields": "last modified"})
        self.assertEqual(r3["fields"]["Last Modified Date"], "2026-11-26T10:00:00.000+0000")
        self.assertEqual(r["fields"]["Region"], "EMEA")
        self.assertEqual(r["unknown_fields"], ["bogus"])
        r2 = salesforce.case_info({"case_number": "00001044", "requestor_email": "jane@test.com", "fields": ["owner", "assigned to"]})
        self.assertEqual(r2["fields"]["Owner"], "Sam Agent")

    def test_wrong_email_and_missing_email_are_refused_without_data(self):
        for em in ("other@test.com", ""):
            r = salesforce.case_info({"case_number": "00001044", "requestor_email": em})
            self.assertFalse(r["ok"])
            self.assertNotIn("fields", r)
        self.assertFalse(any("FROM CaseComment" in q or "WHERE Id =" in q for q in self.sf.queries))

    def test_unknown_case_and_bad_number(self):
        self.assertFalse(salesforce.case_info({"case_number": "00009999", "requestor_email": "jane@test.com"})["ok"])
        with self.assertRaises(salesforce.SfError):
            salesforce.case_info({"case_number": "abc", "requestor_email": "jane@test.com"})

    def test_injection_attempt_is_reduced_to_digits(self):
        salesforce.case_info({"case_number": "00001044' OR Id != '", "requestor_email": "jane@test.com"})
        self.assertTrue(all("OR Id" not in q for q in self.sf.queries))

    def test_only_selects_are_sent(self):
        salesforce.case_info({"case_number": "00001044", "requestor_email": "jane@test.com", "include": "comments, history, emails"})
        self.assertTrue(self.sf.queries and all(q.lstrip().upper().startswith("SELECT") for q in self.sf.queries))

    def test_private_comments_are_never_requested(self):
        salesforce.case_info({"case_number": "00001044", "requestor_email": "jane@test.com"})
        self.assertTrue(any("FROM CaseComment" in q and "IsPublished = true" in q for q in self.sf.queries))


class RequestStatusInInfoTest(Base):
    def test_request_id_returns_that_requests_status_with_the_case(self):
        jobs.start("case_x", "direct", {"action": "update", "case_number": "00001044", "requestor_email": "jane@test.com"})
        jobs.start("case_y", "direct", {"action": "comment", "case_number": "00001044", "requestor_email": "jane@test.com"})
        jobs.finish("case_x", "succeeded", "Done.")
        r = salesforce.case_info({"case_number": "00001044", "requestor_email": "jane@test.com", "request_id": "case_x"})
        self.assertEqual(r["recent_request"]["request_id"], "case_x")
        self.assertEqual(r["recent_request"]["status"], "succeeded")
        other = salesforce.case_info({"case_number": "00001044", "requestor_email": "jane@test.com", "request_id": "case_x", "fields": "status"})
        self.assertEqual(other["recent_request"]["request_id"], "case_x")


class AuthUrlTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(salesforce._parse_auth_url("force://PlatformCLI::tok123@my.my.salesforce.com"), ("PlatformCLI", "", "tok123", "my.my.salesforce.com"))
        with self.assertRaises(salesforce.SfError):
            salesforce._parse_auth_url("https://nope")


if __name__ == "__main__":
    unittest.main()


class BridgeStatusViaInfoTest(Base):
    def test_request_id_with_case_number_still_returns_status_when_case_has_no_contact_email(self):
        import bridge
        jobs.start("case_z", "direct", {"action": "comment", "case_number": "00001044"})
        jobs.finish("case_z", "succeeded", "A private comment has been added to case 00001044.")
        self.sf.contact_email = None
        r = bridge.case_info({"request_id": "case_z", "case_number": "1044", "requestor_email": "anyone@test.com"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["status"], "succeeded")
        # a field question about a case the customer does not own is still refused
        r2 = bridge.case_info({"request_id": "case_z", "case_number": "1044", "requestor_email": "anyone@test.com", "fields": "priority"})
        self.assertFalse(r2["ok"])


class ConversationStatusTest(Base):
    def test_latest_request_in_the_conversation_without_any_id(self):
        import bridge
        jobs.start("case_old", "direct", {"action": "comment", "case_number": "00001044", "conversation_id": "777"})
        jobs.finish("case_old", "succeeded", "Old.")
        jobs.start("case_new", "direct", {"action": "update", "case_number": "00001044", "conversation_id": "777"})
        jobs.start("case_other", "direct", {"action": "comment", "case_number": "00001044", "conversation_id": "888"})
        jobs._jobs["case_new"]["started_at"] = "2999-01-01T00:00:00Z"
        r = bridge.case_info({"conversation_id": "777"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["request_id"], "case_new")
        self.assertEqual(r["status"], "running")
        self.assertFalse(bridge.case_info({"conversation_id": "999"})["ok"])


class IntercomNotifyTest(Base):
    def setUp(self):
        super().setUp()
        import intercom
        self.ic = intercom
        self.sent = []
        class R:  # a fake HTTP response
            status = 200
            def __enter__(s): return s
            def __exit__(s, *a): return False
        def fake_open(req, timeout=0):
            self.sent.append((req.full_url, req.headers, json.loads(req.data.decode())))
            return R()
        self._orig = intercom.urllib.request.urlopen
        intercom.urllib.request.urlopen = fake_open
        config.INTERCOM_TOKEN, config.INTERCOM_ADMIN_ID = "tok", "42"
        config.INTERCOM_SENDER_ID = "42"

    def tearDown(self):
        self.ic.urllib.request.urlopen = self._orig
        config.INTERCOM_TOKEN = config.INTERCOM_ADMIN_ID = ""

    def test_message_wording(self):
        ok = {"request_id": "case_a", "status": "succeeded", "action": "comment", "case_number": "1044", "message": "A private comment has been added to case 00001044."}
        self.assertEqual(self.ic.message_for(ok), "Your request to add a comment to case 00001044 has been completed. A private comment has been added to case 00001044.\n(Request ID: case_a)")
        bad = dict(ok, status="failed", action="close", message="Timed out.")
        self.assertIn("Your request to close case 00001044 could not be completed. Timed out.", self.ic.message_for(bad))

    def test_posts_to_the_conversation_as_a_visible_comment(self):
        job = {"request_id": "case_a", "status": "succeeded", "action": "update", "case_number": "00001044", "message": "Done.", "conversation_id": "215477"}
        self.assertEqual(self.ic.notify(job), "sent (200)")
        url, headers, body = self.sent[0]
        self.assertTrue(url.endswith("/conversations/215477/reply"))
        self.assertEqual(headers["Authorization"], "Bearer tok")
        self.assertEqual((body["message_type"], body["type"], body["admin_id"]), ("comment", "admin", "42"))
        config.INTERCOM_SENDER_ID = "99"  # a separate sender (the Fin admin) wins over the token owner's id
        self.ic.notify(job)
        self.assertEqual(self.sent[-1][2]["admin_id"], "99")
        config.INTERCOM_SENDER_ID = ""
        self.assertIn("has been completed", body["body"])

    def test_skipped_without_token_or_conversation(self):
        job = {"request_id": "x", "status": "succeeded", "action": "comment", "case_number": "1", "message": "", "conversation_id": ""}
        self.assertTrue(self.ic.notify(job).startswith("skipped"))
        config.INTERCOM_TOKEN = ""
        self.assertTrue(self.ic.notify(dict(job, conversation_id="9")).startswith("skipped"))
        self.assertEqual(self.sent, [])
