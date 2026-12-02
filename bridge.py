"""Fin -> Case bridge. Carries out a customer's request on one Salesforce Case through a MeshMesh agent:
  POST /case/direct  the agent gets a plain prompt (no recipe attached).
  POST /case/recipe  the agent gets the same task with the case-management recipe attached.
  POST /case/status  how a request is going, by request ID, case number or conversation.
  POST /meshmesh/account  status, connect (a sign-in link) or logout of the requester's own MeshMesh account.
Each request runs in the requester's own MeshMesh account (by requestor_email). A user who is not signed in gets
login_required with a link; after sign-in (GET /meshmesh/connect -> MeshMesh -> GET /oauth/callback) the held request runs.
Both change endpoints answer 202 at once. When the job ends, the result is posted into the Fin conversation as Fin
(intercom.py), and also to callback_url if one was sent. Case details are read by Fin straight from Salesforce, not here.
Auth: Authorization: Bearer <FIN_BEARER_TOKEN>. No validation or policy by design."""
import hashlib, hmac, html, json, socket, threading, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
import urllib.request

import config, intercom, jobs, meshmesh


def post_webhook(url, payload):
    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json", "User-Agent": "fin-case-bridge/0.1"}, method="POST")
        with urllib.request.urlopen(req, timeout=30) as r:
            config.log("webhook", status=r.status, request_id=payload.get("request_id"))
    except Exception as e:
        config.log("webhook_failed", request_id=payload.get("request_id"), error=str(e)[:200])


def _who(email):
    """A short stable tag for the log instead of the email address."""
    return hashlib.sha256(email.encode()).hexdigest()[:10]


def start_job(body, use_recipe):
    """Record the request and run it in the background in the requester's MeshMesh account. Returns the request ID."""
    rid = "case_" + uuid.uuid4().hex[:8]
    config.log("case_request", request_id=rid, way="recipe" if use_recipe else "direct", action=body.get("action"), case_number=body.get("case_number"))
    jobs.start(rid, "recipe" if use_recipe else "direct", body)
    threading.Thread(target=case_job, args=(body, rid, use_recipe), daemon=True).start()
    return rid


def login_required(email, conversation_id, pending=None):
    return {"accepted": False, "status": "login_required", "connected": False,
            "login_url": meshmesh.begin_auth(email, conversation_id, pending),
            "message": "Your MeshMesh account is not connected yet. Open the link to sign in to MeshMesh"
                       + (" and your request will then run by itself." if pending else ".")}


def case_job(body, rid, use_recipe):
    try:
        result = meshmesh.run_agent(body, rid, use_recipe, body.get("requestor_email"))
    except Exception as e:
        msg = str(e)
        if msg == "MESHMESH_LOGIN_REQUIRED":
            msg = "Your MeshMesh sign-in has expired. Ask me to connect MeshMesh again, then send the request again."
        result = {"status": "failed", "message": msg[:400]}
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

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/health":
            return self.send(200, {"ok": True, "meshmesh_users": meshmesh.users_count(), "notify_ready": intercom.enabled()})
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == "/meshmesh/connect":  # the short link given in the chat: on to the MeshMesh sign-in
            try:
                return self.send(302, "", "text/plain", {"Location": meshmesh.authorize_url(q.get("s", ""))})
            except Exception as e:
                return self.page(400, str(e))
        if u.path == "/oauth/callback":
            code, text = oauth_callback(q)
            return self.page(code, text)
        self.send(404, {"error": "not found"})

    def page(self, code, text):
        self.send(code, f"<!doctype html><meta name=viewport content='width=device-width'><title>MeshMesh</title>"
                        f"<p style='font:16px system-ui;margin:2em'>{html.escape(text)}</p>", "text/html; charset=utf-8")

    def do_POST(self):
        if not self.authed():
            return self.send(401, {"ok": False, "message": "unauthorised"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self.send(400, {"ok": False, "message": "body must be JSON"})
        path = urlparse(self.path).path
        email = meshmesh.key(body.get("requestor_email"))
        if path in ("/case/direct", "/case/recipe"):
            use_recipe = path.endswith("recipe")
            if not email:
                return self.send(400, {"accepted": False, "status": "email_required", "message": "requestor_email is required."})
            body["requestor_email"] = email
            if not meshmesh.is_connected(email):  # hold the request until the user has signed in to their own MeshMesh
                config.log("login_required", user=_who(email), case_number=body.get("case_number"))
                return self.send(200, login_required(email, body.get("conversation_id"), {"body": body, "use_recipe": use_recipe}))
            rid = start_job(body, use_recipe)
            return self.send(202, {"accepted": True, "request_id": rid, "message": "Working on it. The result will follow."})
        if path == "/case/status":
            return self.send(200, case_status(body))
        if path == "/meshmesh/account":
            return self.send(200, meshmesh_account(body, email))
        self.send(404, {"error": "not found"})


def meshmesh_account(body, email):
    """action: status (default) | connect | logout, for the requester's own MeshMesh account."""
    if not email:
        return {"ok": False, "message": "requestor_email is required."}
    action = str(body.get("action") or "status").strip().lower()
    if action == "logout":
        was = meshmesh.logout(email)
        config.log("meshmesh_logout", user=_who(email), was_connected=was)
        return {"ok": True, "connected": False, "message": "Your MeshMesh account has been disconnected and its sign-in revoked."
                if was else "Your MeshMesh account was not connected."}
    if meshmesh.is_connected(email):
        return {"ok": True, "connected": True, "message": "Your MeshMesh account is connected."}
    if action == "connect":
        return {"ok": True, **login_required(email, body.get("conversation_id"))}
    return {"ok": True, "connected": False, "message": "Your MeshMesh account is not connected."}


def oauth_callback(q):
    """Finish a sign-in, tell the conversation, and run the request that was held for it. Returns (HTTP code, page text)."""
    try:
        e = meshmesh.finish_auth(q.get("code", ""), q.get("state", ""), q.get("error", ""))
    except Exception as f:
        e = getattr(f, "entry", None)
        if e:
            config.log("intercom_notify", result=intercom.post(e["conversation_id"], str(f)))
        return 400, str(f)
    config.log("meshmesh_connected", user=_who(e["email"]))
    text = "Your MeshMesh account is connected."
    if e.get("pending"):
        rid = start_job(e["pending"]["body"], e["pending"]["use_recipe"])
        case = "".join(c for c in str(e["pending"]["body"].get("case_number") or "") if c.isdigit()).zfill(8)
        text += f" Your request on case {case} is now running (Request ID: {rid}). The result will follow here."
    config.log("intercom_notify", result=intercom.post(e["conversation_id"], text))
    return 200, "MeshMesh is connected. You can close this tab and go back to the chat."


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
            "request": j.get("request", ""),
            "message": j["message"] or "Still working on it.", "started_at": j["started_at"], "finished_at": j["finished_at"]}


if __name__ == "__main__":
    if not config.TOKEN:
        raise SystemExit("Set FIN_BEARER_TOKEN in .env first.")
    jobs.load()
    print(f"Case bridge on http://localhost:{config.PORT}", flush=True)
    DualStack(("::", config.PORT), Handler).serve_forever()
