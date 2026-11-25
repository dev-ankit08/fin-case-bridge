"""Direct Case DML: Salesforce REST API calls made through the Salesforce CLI login (no extra credentials to manage)."""
import json, re, shutil, subprocess, urllib.parse
import config

API = "v68.0"


class Fail(Exception):
    pass


def _call(method, path, body=None):
    """One REST call through the Salesforce CLI (it owns the login and refreshes the token). Returns parsed JSON or {}."""
    args = ["api", "request", "rest", "--include", "-o", config.SF_ORG, f"/services/data/{API}{path}", "--method", method]
    if body is not None:
        args += ["--body", "-"]
    p = subprocess.run([shutil.which("sf") or "sf", *args], capture_output=True, text=True, timeout=90,
                       input=None if body is None else json.dumps(body))
    out = p.stdout.replace("\r\n", "\n")
    body_at = re.search(r"^[\[{]", out, re.M)  # the headers are followed directly by the JSON body (none for a 204)
    head, text = (out[:body_at.start()], out[body_at.start():]) if body_at else (out, "")
    m = re.match(r"HTTP/\S+ (\d+)", head)
    status = int(m.group(1)) if m else 0
    if status == 0:
        raise Fail(f"The Salesforce CLI could not call '{config.SF_ORG}': " + (p.stderr or p.stdout)[:200].strip()
                   + f" (log in with: sf org login web --alias {config.SF_ORG})")
    if status >= 400 or p.returncode:
        try:
            text = "; ".join(x.get("message", "") for x in json.loads(text))
        except Exception:
            pass
        raise Fail(f"Salesforce said: {text[:300]}")
    return json.loads(text) if text.strip() else {}


def _truthy(v):
    return str(v).strip().lower() in ("1", "true", "yes", "y")


def find_case(number, also=()):
    """The Case with this number, with its current values for the extra field API names in `also`."""
    n = re.sub(r"\D", "", str(number or ""))  # digits only, so nothing can be injected into the query
    if not n:
        raise Fail("A case number is required.")
    n = n.zfill(8)
    cols = ["Id", "CaseNumber", "Status", *[f for f in also if re.fullmatch(r"[A-Za-z0-9_]+", f) and f not in ("Id", "CaseNumber", "Status")]]
    rows = _call("GET", "/query?q=" + urllib.parse.quote(f"SELECT {', '.join(cols)} FROM Case WHERE CaseNumber = '{n}'")).get("records", [])
    if not rows:
        raise Fail(f"Case {n} was not found.")
    return rows[0]


def _comment(case_id, text, public):
    _call("POST", "/sobjects/CaseComment", {"ParentId": case_id, "CommentBody": text, "IsPublished": public})


FIELD_NAMES = {"status": "Status", "priority": "Priority", "subject": "Subject", "description": "Description", "origin": "Origin", "reason": "Reason", "type": "Type"}


def _val(v):
    s = "(empty)" if v in (None, "") else str(v)
    return "'" + (s if len(s) <= 60 else s[:57] + "...") + "'"


def _label(api):
    return api.lower() if api in FIELD_NAMES.values() else api


def _changes(case, fields):
    """Only the fields whose value really changes: [(label, old, new)]."""
    return [(_label(f), case.get(f), v) for f, v in fields.items() if str(case.get(f) or "") != str(v)]


def run(p):
    """p: action (comment|close|update), case_number, comment, is_public, status, priority, subject, description, ..., fields (JSON)."""
    action = str(p.get("action", "")).strip().lower()
    if action == "update":
        fields = {api: p[k] for k, api in FIELD_NAMES.items() if p.get(k)}
        extra = p.get("fields")
        if extra:
            fields.update(json.loads(extra) if isinstance(extra, str) else extra)
        if not fields:
            raise Fail("Nothing to update: send status, priority, subject, description or fields.")
        case = find_case(p.get("case_number"), also=fields)
        number = case["CaseNumber"]
        changes = _changes(case, fields)
        if not changes:
            msg = f"Case {number} already has " + ", ".join(f"{_label(f)} {_val(v)}" for f, v in fields.items()) + "; nothing was changed."
        else:
            _call("PATCH", f"/sobjects/Case/{case['Id']}", fields)
            if len(changes) == 1:
                label, old, new = changes[0]
                msg = f"Case {number} {label} has been updated from {_val(old)} to {_val(new)}."
            else:
                msg = f"Case {number} has been updated: " + ", ".join(f"{label} from {_val(old)} to {_val(new)}" for label, old, new in changes) + "."
        return {"ok": True, "action": action, "case_number": number, "message": msg}
    case = find_case(p.get("case_number"))
    number = case["CaseNumber"]
    if action == "comment":
        if not p.get("comment"):
            raise Fail("A comment text is required.")
        public = _truthy(p.get("is_public", "false"))
        _comment(case["Id"], p["comment"], public)
        return {"ok": True, "action": action, "case_number": number,
                "message": f"A {'public' if public else 'private'} comment has been added to case {number}."}
    if action == "close":
        public = _truthy(p.get("is_public", "false"))
        if p.get("comment"):
            _comment(case["Id"], p["comment"], public)
        new, old = p.get("status") or "Closed", case.get("Status")
        _call("PATCH", f"/sobjects/Case/{case['Id']}", {"Status": new})
        msg = f"Case {number} has been closed: status updated from {_val(old)} to {_val(new)}."
        if p.get("comment"):
            msg += f" A {'public' if public else 'private'} closing comment was added."
        return {"ok": True, "action": action, "case_number": number, "message": msg}
    raise Fail("action must be comment, close or update.")
