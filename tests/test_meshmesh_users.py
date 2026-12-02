"""Offline checks for per-user MeshMesh sign-in: separate users, sign-in links, email match, logout and the recipe. No network."""
import base64, json, sys, tempfile, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config, jobs, meshmesh  # noqa: E402
import bridge  # noqa: E402

TMP = Path(tempfile.mkdtemp())
meshmesh.USERS_FILE, meshmesh.CLIENT_FILE, jobs.FILE = TMP / "users.json", TMP / "client.json", TMP / "jobs.json"
CLIENT = {"redirect": meshmesh.REDIRECT, "client_id": "c1", "authorization_endpoint": "https://auth/authorize",
          "token_endpoint": "https://auth/token", "revocation_endpoint": "https://auth/revoke"}


def id_token(email):
    part = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).decode().rstrip("=")
    return f"h.{part}.s"


class UsersTest(unittest.TestCase):
    def setUp(self):
        meshmesh.USERS_FILE.write_text("{}")
        meshmesh.CLIENT_FILE.write_text(json.dumps(CLIENT))
        meshmesh._states.clear()
        meshmesh._sessions.clear()
        jobs._jobs.clear()
        self.http = []
        self.token_email = "ann@x.com"
        def fake_http(method, url, data=None, headers=None, form=None):
            self.http.append((url, form))
            if url.endswith("/token"):
                return 200, {}, json.dumps({"access_token": "at", "refresh_token": "rt", "expires_in": 3600, "id_token": id_token(self.token_email)})
            return 200, {}, ""
        self._orig = meshmesh._http, meshmesh.connection_id, bridge.start_job, bridge.intercom.post
        meshmesh._http = fake_http
        meshmesh.connection_id = lambda e: "conn"
        self.started, self.posted = [], []
        bridge.start_job = lambda body, use_recipe: self.started.append((body, use_recipe)) or "case_held"
        bridge.intercom.post = lambda cid, text: self.posted.append((cid, text)) or "sent (200)"

    def tearDown(self):
        meshmesh._http, meshmesh.connection_id, bridge.start_job, bridge.intercom.post = self._orig

    def state_of(self, link):
        return link.split("s=")[1]

    def test_users_are_kept_apart(self):
        meshmesh._save_user("Ann@X.com", tokens={"access_token": "a"})
        self.assertTrue(meshmesh.is_connected("ann@x.com"))
        self.assertFalse(meshmesh.is_connected("bob@x.com"))
        self.assertEqual(meshmesh.users_count(), 1)

    def test_not_connected_gets_a_link_and_the_request_runs_after_sign_in(self):
        r = bridge.login_required("ann@x.com", "777", {"body": {"case_number": "1044", "requestor_email": "ann@x.com"}, "use_recipe": False})
        self.assertEqual(r["status"], "login_required")
        state = self.state_of(r["login_url"])
        self.assertIn("login_hint=ann%40x.com", meshmesh.authorize_url(state))
        code, _ = bridge.oauth_callback({"code": "abc", "state": state})
        self.assertEqual(code, 200)
        self.assertTrue(meshmesh.is_connected("ann@x.com"))
        self.assertNotIn("id_token", meshmesh._user("ann@x.com")["tokens"])
        self.assertEqual(meshmesh._user("ann@x.com")["tokens"]["mm_email"], "ann@x.com")
        self.assertEqual(self.started[0][0]["case_number"], "1044")
        self.assertIn("Request ID: case_held", self.posted[-1][1])
        self.assertEqual(self.posted[-1][0], "777")
        self.assertEqual(bridge.oauth_callback({"code": "abc", "state": state})[0], 400)  # a link works once

    def test_expired_link_is_refused(self):
        state = self.state_of(meshmesh.begin_auth("ann@x.com"))
        meshmesh._states[state]["expires"] = time.time() - 1
        with self.assertRaises(meshmesh.Fail):
            meshmesh.authorize_url(state)

    def test_another_meshmesh_account_is_refused_and_revoked(self):
        self.token_email = "bob@x.com"
        state = self.state_of(meshmesh.begin_auth("ann@x.com", "777"))
        code, text = bridge.oauth_callback({"code": "abc", "state": state})
        self.assertEqual(code, 400)
        self.assertIn("bob@x.com", text)
        self.assertFalse(meshmesh.is_connected("ann@x.com"))
        self.assertTrue(any(u.endswith("/revoke") for u, _ in self.http))
        self.assertEqual(self.started, [])
        self.assertIn("was not connected", self.posted[-1][1])

    def test_connection_is_the_only_ready_salesforce_one_or_the_named_one(self):
        meshmesh.connection_id = self._orig[1]
        conns = {"connections": [{"id": "a", "name": "Org A", "typeSlug": "salesforce-core", "enabled": True, "hasCredentials": True},
                                 {"id": "off", "name": "Old", "typeSlug": "salesforce-core", "enabled": False, "hasCredentials": True},
                                 {"id": "g", "name": "Git", "typeSlug": "github", "enabled": True, "hasCredentials": True}]}
        orig = meshmesh.call_tool
        meshmesh.call_tool = lambda e, name, args: conns
        try:
            meshmesh._save_user("ann@x.com", tokens={"access_token": "at"})
            self.assertEqual(meshmesh.connection_id("ann@x.com"), "a")
            conns["connections"].append({"id": "b", "name": "Org B", "typeSlug": "salesforce-core", "enabled": True, "hasCredentials": True})
            meshmesh._save_user("bob@x.com", tokens={"access_token": "bt"})
            with self.assertRaises(meshmesh.Fail):
                meshmesh.connection_id("bob@x.com")
            config.SF_CONNECTION_NAMES = {"org b"}
            self.assertEqual(meshmesh.connection_id("bob@x.com"), "b")
        finally:
            meshmesh.call_tool, config.SF_CONNECTION_NAMES = orig, set()

    def test_logout_revokes_and_forgets(self):
        meshmesh._save_user("ann@x.com", tokens={"access_token": "at", "refresh_token": "rt"})
        r = bridge.meshmesh_account({"action": "logout"}, "ann@x.com")
        self.assertFalse(r["connected"])
        self.assertFalse(meshmesh.is_connected("ann@x.com"))
        revoked = [f["token"] for u, f in self.http if u.endswith("/revoke")]
        self.assertEqual(revoked, ["rt", "at"])
        self.assertIn("was not connected", bridge.meshmesh_account({"action": "logout"}, "ann@x.com")["message"])

    def test_account_status_and_connect(self):
        self.assertFalse(bridge.meshmesh_account({}, "ann@x.com")["connected"])
        self.assertIn("/meshmesh/connect?s=", bridge.meshmesh_account({"action": "connect"}, "ann@x.com")["login_url"])
        meshmesh._save_user("ann@x.com", tokens={"access_token": "at"})
        self.assertTrue(bridge.meshmesh_account({"action": "connect"}, "ann@x.com")["connected"])

    def test_recipe_is_created_once_and_rewritten_when_it_changes(self):
        calls = []
        orig = meshmesh.call_tool
        meshmesh.call_tool = lambda e, name, args: calls.append(name) or {"id": "ref1"}
        try:
            self.assertEqual(meshmesh.ensure_recipe("ann@x.com"), "ref1")
            meshmesh.ensure_recipe("ann@x.com")
            meshmesh._save_user("ann@x.com", recipe_hash="old")
            meshmesh.ensure_recipe("ann@x.com")
        finally:
            meshmesh.call_tool = orig
        self.assertEqual(calls, ["reference_create", "reference_write_files"])


if __name__ == "__main__":
    unittest.main()
