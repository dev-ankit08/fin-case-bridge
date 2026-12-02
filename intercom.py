"""Tell the customer, inside their Fin conversation, that their request has finished (no need to ask for the status).
Uses the Intercom REST API with a bot/admin token. Off unless INTERCOM_ACCESS_TOKEN and INTERCOM_ADMIN_ID are set.
If the conversation has been closed, Intercom reopens it and may email the customer."""
import html, json, urllib.error, urllib.parse, urllib.request

import config

_PHRASE = {"comment": "add a comment to", "close": "close", "update": "update"}


def enabled():
    return bool(config.INTERCOM_TOKEN and config.INTERCOM_ADMIN_ID)


def message_for(job):
    """Plain text for the customer. `job` is the finished record from jobs.py."""
    digits = "".join(c for c in str(job.get("case_number") or "") if c.isdigit())
    case = digits.zfill(8) if digits else "your case"
    what = _PHRASE.get(job.get("action", ""))
    target = f"to {what} case {case}" if what else f"on case {case}"  # a generic request has no fixed action
    if job.get("status") == "succeeded":
        head = f"Your request {target} has been completed."
    else:
        head = f"Your request {target} could not be completed."
    detail = (job.get("message") or "").strip()
    return f"{head} {detail}".strip() + f"\n(Request ID: {job.get('request_id')})"


def notify(job):
    """Post the result into the conversation. Returns a short status string for the log; never raises."""
    return post(job.get("conversation_id"), message_for(job))


def post(conversation_id, text):
    """Post plain text into the conversation as Fin. Returns a short status string for the log; never raises."""
    cid = str(conversation_id or "").strip()
    if not enabled():
        return "skipped: Intercom not configured"
    if not cid:
        return "skipped: no conversation id"
    body = {"message_type": config.INTERCOM_REPLY_TYPE, "type": "admin", "admin_id": config.INTERCOM_SENDER_ID,
            "body": "<p>" + html.escape(text).replace("\n", "<br>") + "</p>"}
    req = urllib.request.Request(
        f"{config.INTERCOM_API_BASE}/conversations/{urllib.parse.quote(cid, safe='')}/reply", data=json.dumps(body).encode(), method="POST",
        headers={"Authorization": "Bearer " + config.INTERCOM_TOKEN, "Content-Type": "application/json", "Accept": "application/json",
                 "Intercom-Version": "2.13", "User-Agent": "fin-case-bridge/0.3"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return f"sent ({r.status})"
    except urllib.error.HTTPError as e:
        return f"failed ({e.code})"
    except Exception as e:  # network trouble must not break the job
        return f"failed ({type(e).__name__})"
