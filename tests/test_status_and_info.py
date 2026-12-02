"""Offline checks for the job registry, request status and the completion message. No network, no Salesforce."""
import json, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config, jobs  # noqa: E402

TMP = Path(tempfile.mkdtemp())
jobs.FILE = TMP / "jobs.json"

class Base(unittest.TestCase):
    def setUp(self):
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


if __name__ == "__main__":
    unittest.main()


class ConversationStatusTest(Base):
    def test_latest_request_in_the_conversation_without_any_id(self):
        import bridge
        jobs.start("case_old", "direct", {"action": "comment", "case_number": "00001044", "conversation_id": "777"})
        jobs.finish("case_old", "succeeded", "Old.")
        jobs.start("case_new", "direct", {"action": "update", "case_number": "00001044", "conversation_id": "777"})
        jobs.start("case_other", "direct", {"action": "comment", "case_number": "00001044", "conversation_id": "888"})
        jobs._jobs["case_new"]["started_at"] = "2999-01-01T00:00:00Z"
        r = bridge.case_status({"conversation_id": "777"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["request_id"], "case_new")
        self.assertEqual(r["status"], "running")
        self.assertFalse(bridge.case_status({"conversation_id": "999"})["ok"])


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


class GenericRequestTest(Base):
    def test_completion_wording_for_generic_and_legacy_requests(self):
        import intercom
        generic = {"request_id": "case_g", "status": "succeeded", "action": "", "case_number": "1044",
                   "message": "Case 00001044 has been updated: Product from (empty) to 'GC5060'."}
        self.assertEqual(intercom.message_for(generic), "Your request on case 00001044 has been completed. Case 00001044 has been updated: Product from (empty) to 'GC5060'.\n(Request ID: case_g)")
        self.assertIn("Your request on case 00001044 could not be completed.", intercom.message_for(dict(generic, status="failed")))
        legacy = dict(generic, action="close")
        self.assertTrue(intercom.message_for(legacy).startswith("Your request to close case 00001044 has been completed."))

    def test_request_text_is_kept_and_reported(self):
        import bridge
        jobs.start("case_r", "direct", {"case_number": "00001044", "request": "set the product to GC5060" + "x" * 400, "conversation_id": "55"})
        r = bridge.case_status({"conversation_id": "55"})
        self.assertTrue(r["request"].startswith("set the product to GC5060"))
        self.assertEqual(len(r["request"]), 300)

    def test_request_reaches_the_agent_task_and_prompt_is_generic(self):
        import meshmesh
        seen = {}
        def fake_call(email, name, args):
            seen["email"] = email
            if name == "start_agent":
                seen["prompt"] = args["prompt"]
                return {"agentId": "a1"}
            return {"status": "idle", "isExecuting": False, "waitingFor": "",
                    "recentMessages": [{"type": "assistant", "content": "RESULT: SUCCEEDED - done"}]}
        orig, meshmesh.call_tool = meshmesh.call_tool, fake_call
        orig_cid, meshmesh.connection_id = meshmesh.connection_id, lambda e: "conn-" + e
        orig_sleep, meshmesh.time.sleep = meshmesh.time.sleep, lambda s: None
        try:
            out = meshmesh.run_agent({"case_number": "1044", "request": "set SLA violation to Yes", "callback_url": "https://x"}, "case_t", False, "a@x.com")
        finally:
            meshmesh.call_tool, meshmesh.time.sleep, meshmesh.connection_id = orig, orig_sleep, orig_cid
        self.assertEqual(seen["email"], "a@x.com")
        self.assertEqual(out["status"], "succeeded")
        self.assertIn('"request": "set SLA violation to Yes"', seen["prompt"])
        self.assertNotIn("callback_url", seen["prompt"])
        self.assertIn("custom field", seen["prompt"])
        self.assertIn("never delete anything", seen["prompt"])
