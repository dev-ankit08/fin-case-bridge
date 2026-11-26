"""Read-only Salesforce lookups for one Case (SOQL over the REST API). Standard library only. It never writes.

Sign-in (any one of):
  SF_AUTH_URL                       the Salesforce CLI's sfdxAuthUrl (force://client:secret:refreshToken@my-domain.my.salesforce.com)
  SF_ACCESS_TOKEN + SF_INSTANCE_URL a ready access token (for local testing only; it expires)
The customer's email must match the Case's contact (ContactEmail, Contact.Email or SuppliedEmail) before anything is returned."""
import json, re, threading, time, urllib.error, urllib.parse, urllib.request

import config, jobs

API = "v60.0"
_lock = threading.Lock()
_tok = {"access_token": "", "instance_url": "", "at": 0.0}
_meta = {"at": 0.0, "fields": {}}

# Shown when the customer does not ask for particular fields. Fields missing from this org are skipped.
DEFAULT_FIELDS = ["CaseNumber", "Subject", "Status", "Priority", "Origin", "Type", "Reason", "Description", "IsClosed",
                  "CreatedDate", "LastModifiedDate", "ClosedDate", "SuppliedEmail", "SuppliedName"]
RELATED_DEFAULT = {"Owner.Name": "Owner", "Contact.Name": "Contact", "Account.Name": "Account"}
# Plain words a customer might use, mapped to what to select.
ALIASES = {
    "owner": "Owner.Name", "assignedto": "Owner.Name", "assignee": "Owner.Name", "assigned": "Owner.Name", "agent": "Owner.Name",
    "contact": "Contact.Name", "contactname": "Contact.Name", "account": "Account.Name", "company": "Account.Name",
    "createdby": "CreatedBy.Name", "lastmodifiedby": "LastModifiedBy.Name", "modifiedby": "LastModifiedBy.Name",
    "email": "ContactEmail", "phone": "ContactPhone", "opened": "CreatedDate", "created": "CreatedDate",
    "lastupdated": "LastModifiedDate", "updated": "LastModifiedDate", "closed": "ClosedDate", "queue": "Owner.Name",
    "lastmodified": "LastModifiedDate", "lastchanged": "LastModifiedDate", "lastchange": "LastModifiedDate",
}
ALIAS_LABELS = {"Owner.Name": "Owner", "Contact.Name": "Contact", "Account.Name": "Account", "CreatedBy.Name": "Created By",
                "LastModifiedBy.Name": "Last Modified By", "ContactEmail": "Contact Email", "ContactPhone": "Contact Phone",
                "CreatedDate": "Created Date", "LastModifiedDate": "Last Modified Date", "ClosedDate": "Closed Date"}
SKIP_TYPES = {"base64", "address", "location", "anyType", "complexvalue"}


class SfError(Exception):
    pass


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


# ---------------------------------------------------------------- sign-in
def _parse_auth_url(url):
    u = url.strip()
    if not u.startswith("force://"):
        raise SfError("SF_AUTH_URL must start with force://")
    creds, _, host = u[len("force://"):].rpartition("@")
    host = host.split("?")[0].strip("/")
    parts = creds.split(":", 2)
    if len(parts) != 3 or not host:
        raise SfError("SF_AUTH_URL is not in the expected force://client:secret:refreshToken@host form")
    return parts[0], parts[1], parts[2], host


def _post_form(url, form):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode(), headers={"User-Agent": "fin-case-bridge/0.2"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise SfError(f"Salesforce sign-in failed ({e.code})")


def _token(force=False):
    with _lock:
        if config.SF_ACCESS_TOKEN and config.SF_INSTANCE_URL:
            return config.SF_ACCESS_TOKEN, config.SF_INSTANCE_URL.rstrip("/")
        if not force and _tok["access_token"] and time.time() - _tok["at"] < 25 * 60:
            return _tok["access_token"], _tok["instance_url"]
        if not config.SF_AUTH_URL:
            raise SfError("Salesforce is not configured for case lookups (SF_AUTH_URL missing).")
        client, secret, refresh, host = _parse_auth_url(config.SF_AUTH_URL)
        form = {"grant_type": "refresh_token", "client_id": client, "refresh_token": refresh}
        if secret:
            form["client_secret"] = secret
        d = _post_form(f"https://{host}/services/oauth2/token", form)
        _tok.update(access_token=d["access_token"], instance_url=d.get("instance_url") or f"https://{host}", at=time.time())
        return _tok["access_token"], _tok["instance_url"]


def is_configured():
    return bool((config.SF_ACCESS_TOKEN and config.SF_INSTANCE_URL) or config.SF_AUTH_URL)


def _get(path, params=None, _retry=True):
    tok, inst = _token()
    url = f"{inst}/services/data/{API}/{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + tok, "Accept": "application/json", "User-Agent": "fin-case-bridge/0.2"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        if e.code == 401 and _retry and not config.SF_ACCESS_TOKEN:
            _token(force=True)
            return _get(path, params, _retry=False)
        raise SfError(f"Salesforce answered {e.code} for {path.split('?')[0]}")


def _soql(q):
    return _get("query", {"q": q}).get("records", [])


# ---------------------------------------------------------------- field metadata
def _fields():
    """api name -> {label, type, custom} for the Case fields this login can read (cached for an hour)."""
    with _lock:
        fresh = _meta["fields"] and time.time() - _meta["at"] < 3600
    if fresh:
        return _meta["fields"]
    d = _get("sobjects/Case/describe")
    out = {f["name"]: {"label": f.get("label", f["name"]), "type": f.get("type", ""), "custom": bool(f.get("custom"))}
           for f in d.get("fields", []) if f.get("type") not in SKIP_TYPES}
    with _lock:
        _meta.update(fields=out, at=time.time())
    return out


def _resolve(request, fields):
    """One requested name -> (soql expression, label) or None. Understands API names, labels and plain words."""
    n = _norm(request)
    if not n:
        return None
    if n in ALIASES:
        expr = ALIASES[n]
        if "." in expr or expr in fields:
            return expr, ALIAS_LABELS.get(expr, expr)
        return None
    for w in re.findall(r"[a-z]+", str(request).lower()):  # "who is it assigned to" -> assigned -> Owner
        if w in ALIASES and w not in ("closed", "created", "updated", "email", "phone"):
            return _resolve(w, fields)
    by_name = {_norm(k): k for k in fields}
    by_label = {_norm(v["label"]): k for k, v in fields.items()}
    for table in (by_name, by_label):
        if n in table:
            return table[n], fields[table[n]]["label"]
    for table in (by_label, by_name):  # a loose match: "last modified" finds "Last Modified Date"
        hits = [k for key, k in table.items() if n in key]
        if len(set(hits)) == 1:
            return hits[0], fields[hits[0]]["label"]
    return None


def _cell(rec, expr):
    cur = rec
    for part in expr.split("."):
        cur = cur.get(part) if isinstance(cur, dict) else None
        if cur is None:
            return None
    return cur


def _case_number(raw):
    digits = re.sub(r"\D", "", str(raw or ""))
    if not digits or len(digits) > 12:
        raise SfError("Please give the case number (digits only).")
    return digits.zfill(8)


def _split_list(v):
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in re.split(r"[,;\n]+", str(v or "")) if x.strip()]


# ---------------------------------------------------------------- the lookup
def case_info(params):
    """params: case_number, requestor_email, fields (list or comma text, optional), include (comments, history, emails; optional).
    Returns a dict that is always safe to show to the customer."""
    cn = _case_number(params.get("case_number"))
    email = str(params.get("requestor_email") or "").strip().lower()
    fields = _fields()

    guard = _soql(f"SELECT Id, ContactEmail, Contact.Email, SuppliedEmail FROM Case WHERE CaseNumber = '{cn}' LIMIT 1")
    if not guard:
        return {"ok": False, "case_number": cn, "message": f"I could not find case {cn}."}
    g = guard[0]
    owners = {str(x).strip().lower() for x in (g.get("ContactEmail"), _cell(g, "Contact.Email"), g.get("SuppliedEmail")) if x}
    if config.CASE_INFO_REQUIRE_EMAIL_MATCH and (not email or email not in owners):
        # Same wording as "not found" so this cannot be used to discover which case numbers exist.
        return {"ok": False, "case_number": cn, "message": f"I could not find case {cn} under your email address."}
    cid = g["Id"]

    wanted = _split_list(params.get("fields"))
    selected, labels, unknown = [], {}, []
    if wanted:
        for w in wanted:
            r = _resolve(w, fields)
            if r is None:
                unknown.append(w)
            elif r[0] not in selected:
                selected.append(r[0])
                labels[r[0]] = r[1]
    else:
        for f in DEFAULT_FIELDS:
            if f in fields:
                selected.append(f)
                labels[f] = fields[f]["label"]
        for expr, label in RELATED_DEFAULT.items():
            selected.append(expr)
            labels[expr] = label
        custom = [k for k, v in fields.items() if v["custom"]][:30]
        for k in custom:
            selected.append(k)
            labels[k] = fields[k]["label"]

    result = {"ok": True, "case_number": cn, "fields": {}, "comments": [], "history": [], "emails": []}
    if selected:
        rec = _soql(f"SELECT {', '.join(selected)} FROM Case WHERE Id = '{cid}' LIMIT 1")[0]
        for expr in selected:
            v = _cell(rec, expr)
            if v in (None, "") and not wanted:
                continue  # the default view lists only what has a value
            result["fields"][labels[expr]] = "Not set" if v in (None, "") else v
    if unknown:
        result["unknown_fields"] = unknown

    include = {_norm(x) for x in _split_list(params.get("include"))}
    if not wanted:
        include.add("comments")
    if "comments" in include:
        for r in _soql("SELECT CommentBody, CreatedDate, CreatedBy.Name FROM CaseComment "
                       f"WHERE ParentId = '{cid}' AND IsPublished = true ORDER BY CreatedDate DESC LIMIT 5"):
            result["comments"].append({"when": r["CreatedDate"], "by": _cell(r, "CreatedBy.Name"), "text": (r.get("CommentBody") or "")[:500]})
    if "history" in include:
        try:
            for r in _soql("SELECT Field, OldValue, NewValue, CreatedDate, CreatedBy.Name FROM CaseHistory "
                           f"WHERE CaseId = '{cid}' ORDER BY CreatedDate DESC LIMIT 15"):
                result["history"].append({"when": r["CreatedDate"], "field": r.get("Field"), "from": r.get("OldValue"), "to": r.get("NewValue"), "by": _cell(r, "CreatedBy.Name")})
        except SfError:
            result["history_note"] = "Case history is not available."
    if "emails" in include:
        try:
            for r in _soql("SELECT Subject, FromAddress, ToAddress, MessageDate, TextBody FROM EmailMessage "
                           f"WHERE ParentId = '{cid}' ORDER BY MessageDate DESC LIMIT 5"):
                result["emails"].append({"when": r.get("MessageDate"), "from": r.get("FromAddress"), "to": r.get("ToAddress"),
                                         "subject": r.get("Subject"), "text": (r.get("TextBody") or "")[:300]})
        except SfError:
            result["emails_note"] = "Emails are not available."

    rid = str(params.get("request_id") or "").strip()
    job = jobs.get(rid) if rid else None
    if job and email and job["requestor_email"] and job["requestor_email"] != email:
        job = None  # someone else's request
    if job is None:
        job = jobs.latest_for_case(cn, email)
    if job:
        result["recent_request"] = {"request_id": job["request_id"], "status": job["status"], "action": job["action"],
                                    "message": job["message"], "started_at": job["started_at"]}
    lines = [f"{k}: {v}" for k, v in result["fields"].items()]
    lines += [f"Update ({c['when'][:10]}, {c['by']}): {c['text']}" for c in result["comments"]]
    result["summary"] = "\n".join(lines)[:3500]
    return result
