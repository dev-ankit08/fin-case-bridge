"""Fin -> Case bridge. Both ways act on a Salesforce Case through a MeshMesh agent and answer Fin with 202; the result is
posted later to the Wait-for-webhook URL Fin supplied in callback_url:
  POST /case/direct  the agent gets a plain prompt (no recipe attached).
  POST /case/recipe  the agent gets the same task with the case-management recipe attached.
Auth: Authorization: Bearer <FIN_BEARER_TOKEN>. No validation or policy by design."""
import hmac, json, socket, threading, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
import urllib.request

import config, intercom, jobs, meshmesh, salesforce


def post_webhook(url, payload):
    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json", "User-Agent": "fin-case-bridge/0.1"}, method="POST")
        with urllib.request.urlopen(req, timeout=30) as r:
            config.log("webhook", status=r.status, request_id=payload.get("request_id"))
    except Exception as e:
        config.log("webhook_failed", request_id=payload.get("request_id"), error=str(e)[:200])


def case_job(body, rid, use_recipe):
    try:
        result = meshmesh.run_agent(body, rid, use_recipe)
    except Exception as e:
        result = {"status": "failed", "message": str(e)[:400]}
    jobs.finish(rid, result["status"], result["message"])
    config.log("case_done", request_id=rid, way="recipe" if use_recipe else "direct", **result)
    job = jobs.get(rid)
    if job:  # say it in the chat without being asked
        config.log("intercom_notify", request_id=rid, result=intercom.notify(job))
    if body.get("callback_url"):
        post_webhook(body["callback_url"], {"request_id": rid, "status": result["status"], "message": result["message"],
                                            "action": str(body.get("action", "")), "case_number": str(body.get("case_number", ""))})


class DualStack(ThreadingHTTPServer):
    """Listen on IPv6 and IPv4: browsers on Windows resolve 'localhost' to ::1 first."""
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, obj, ctype="application/json", extra=None):
        data = obj.encode() if isinstance(obj, str) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def authed(self):
        return bool(config.TOKEN) and hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + config.TOKEN)

    def local(self):
        return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/health":
            return self.send(200, {"ok": True, "meshmesh_authorised": meshmesh.is_authorised(),
                                   "recipe_ready": (config.DATA / "recipe.json").exists(),
                                   "case_info_ready": salesforce.is_configured(), "notify_ready": intercom.enabled()})
        if u.path in ("/oauth/start", "/oauth/callback") and not self.local():
            return self.send(403, {"error": "local only"})
        if u.path == "/oauth/start":
            return self.send(302, "", "text/plain", {"Location": meshmesh.begin_auth()})
        if u.path == "/oauth/callback":
            q = parse_qs(u.query)
            try:
                meshmesh.finish_auth(q.get("code", [""])[0], q.get("state", [""])[0])
                return self.send(200, "<h3>Signed in to MeshMesh. You can close this tab.</h3>", "text/html")
            except Exception as e:
                return self.send(400, f"<h3>Sign-in failed: {e}</h3>", "text/html")
        self.send(404, {"error": "not found"})

    def do_POST(self):
        if not self.authed():
            return self.send(401, {"ok": False, "message": "unauthorised"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self.send(400, {"ok": False, "message": "body must be JSON"})
        path = urlparse(self.path).path
        if path in ("/case/direct", "/case/recipe"):
            use_recipe = path.endswith("recipe")
            rid = "case_" + uuid.uuid4().hex[:8]
            config.log("case_request", request_id=rid, way="recipe" if use_recipe else "direct", action=body.get("action"), case_number=body.get("case_number"))
            jobs.start(rid, "recipe" if use_recipe else "direct", body)
            threading.Thread(target=case_job, args=(body, rid, use_recipe), daemon=True).start()
            return self.send(202, {"accepted": True, "request_id": rid, "message": "Working on it. The result will follow."})
        if path == "/case/status":
            return self.send(200, case_status(body))
        if path == "/case/info":
            return self.send(200, case_info(body))
        self.send(404, {"error": "not found"})


def case_status(body):
    """How a request is going. Looked up by request_id, or by case_number (the latest request for that case)."""
    rid = str(body.get("request_id") or "").strip()
    email = str(body.get("requestor_email") or "").strip().lower()
    if rid:
        j = jobs.get(rid)
    elif body.get("case_number") and not body.get("conversation_id"):
        j = jobs.latest_for_case(body.get("case_number"), email)
    else:  # "what happened to my request?": the latest request started from this conversation
        j = jobs.latest_for_conversation(body.get("conversation_id")) or (jobs.latest_for_case(body.get("case_number"), email) if body.get("case_number") else None)
    if j is None or (email and j["requestor_email"] and j["requestor_email"] != email):
        return {"ok": False, "status": "unknown", "message": "I could not find that request."}
    config.log("case_status", request_id=j["request_id"], status=j["status"])
    return {"ok": True, "request_id": j["request_id"], "status": j["status"], "action": j["action"], "case_number": j["case_number"],
            "message": j["message"] or "Still working on it.", "started_at": j["started_at"], "finished_at": j["finished_at"]}


def case_info(body):
    """Read-only details about one Case (any field the customer asks for). Never writes to Salesforce."""
    rid = str(body.get("request_id") or "").strip()
    asks_fields = bool(str(body.get("fields") or "").strip() or str(body.get("include") or "").strip())
    no_case = not str(body.get("case_number") or "").strip()
    if (rid or no_case) and not asks_fields:  # no request ID needed: fall back to this conversation's latest request
        s = case_status(body)  # a request ID and no field question: report how that request is going, whatever the case's contact email is
        if s.get("ok"):
            return s
    config.log("case_info", case_number=body.get("case_number"), fields=str(body.get("fields", ""))[:120], include=str(body.get("include", ""))[:60])
    try:
        return salesforce.case_info(body)
    except salesforce.SfError as e:
        config.log("case_info_failed", error=str(e)[:200])
        return {"ok": False, "message": str(e)}
    except Exception as e:  # never leak internals to the customer
        config.log("case_info_failed", error=str(e)[:200])
        return {"ok": False, "message": "I could not read that case right now. Please try again in a moment."}


if __name__ == "__main__":
    if not config.TOKEN:
        raise SystemExit("Set FIN_BEARER_TOKEN in .env first.")
    jobs.load()
    print(f"Case bridge on http://localhost:{config.PORT}", flush=True)
    DualStack(("::", config.PORT), Handler).serve_forever()
