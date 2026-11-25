"""Fin -> Case bridge. Both ways act on a Salesforce Case through a MeshMesh agent and answer Fin with 202; the result is
posted later to the Wait-for-webhook URL Fin supplied in callback_url:
  POST /case/direct  the agent gets a plain prompt (no recipe attached).
  POST /case/recipe  the agent gets the same task with the case-management recipe attached.
Auth: Authorization: Bearer <FIN_BEARER_TOKEN>. No validation or policy by design."""
import hmac, json, socket, threading, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
import urllib.request

import config, meshmesh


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
    config.log("case_done", request_id=rid, way="recipe" if use_recipe else "direct", **result)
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
                                   "recipe_ready": (config.DATA / "recipe.json").exists()})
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
            threading.Thread(target=case_job, args=(body, rid, use_recipe), daemon=True).start()
            return self.send(202, {"accepted": True, "request_id": rid, "message": "Working on it. The result will follow."})
        self.send(404, {"error": "not found"})


if __name__ == "__main__":
    if not config.TOKEN:
        raise SystemExit("Set FIN_BEARER_TOKEN in .env first.")
    print(f"Case bridge on http://localhost:{config.PORT}", flush=True)
    DualStack(("::", config.PORT), Handler).serve_forever()
