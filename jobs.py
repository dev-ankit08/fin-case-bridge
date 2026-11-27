"""A tiny persisted record of Case jobs, so Fin can ask later how a request went (POST /case/status).
Standard library only. One bridge instance, so a JSON file guarded by a lock is enough."""
import json, threading, time

import config

FILE = config.DATA / "jobs.json"
MAX_JOBS = 500  # keep the file small: the oldest finished jobs are dropped first
_lock = threading.Lock()
_jobs = {}


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _save():
    FILE.write_text(json.dumps(_jobs, ensure_ascii=False, indent=1), encoding="utf-8")


def _trim():
    if len(_jobs) <= MAX_JOBS:
        return
    finished = sorted((k for k, v in _jobs.items() if v["status"] != "running"), key=lambda k: _jobs[k]["started_at"])
    for k in finished[: len(_jobs) - MAX_JOBS]:
        _jobs.pop(k, None)


def load():
    """Read the file at start-up. A job that was running when the bridge stopped can never finish, so it is closed as failed."""
    with _lock:
        _jobs.clear()
        if FILE.exists():
            try:
                _jobs.update(json.loads(FILE.read_text(encoding="utf-8")))
            except ValueError:
                pass
        changed = False
        for j in _jobs.values():
            if j["status"] == "running":
                j.update(status="failed", message="The bridge restarted while this request was running. Please send it again.", finished_at=_now())
                changed = True
        if changed:
            _save()


def start(request_id, way, body):
    with _lock:
        _jobs[request_id] = {
            "request_id": request_id, "status": "running", "way": way,
            "action": str(body.get("action", "")), "case_number": str(body.get("case_number", "")),
            "requestor_email": str(body.get("requestor_email", "")).strip().lower(),
            "conversation_id": str(body.get("conversation_id", "")).strip(),
            "request": str(body.get("request", "")).strip()[:300],
            "message": "", "started_at": _now(), "finished_at": "",
        }
        _trim()
        _save()


def finish(request_id, status, message):
    with _lock:
        j = _jobs.get(request_id)
        if j is None:
            return
        j.update(status=status, message=str(message), finished_at=_now())
        _save()


def get(request_id):
    with _lock:
        j = _jobs.get(request_id)
        return dict(j) if j else None


def latest_for_case(case_number, requestor_email=""):
    """The most recent job for a case number (and, when given, for this requester), or None."""
    cn = "".join(c for c in str(case_number) if c.isdigit()).lstrip("0")
    em = str(requestor_email or "").strip().lower()
    with _lock:
        rows = [j for j in _jobs.values()
                if "".join(c for c in j["case_number"] if c.isdigit()).lstrip("0") == cn and (not em or not j["requestor_email"] or j["requestor_email"] == em)]
        rows.sort(key=lambda j: j["started_at"])
        return dict(rows[-1]) if rows else None


def latest_for_conversation(conversation_id):
    """The most recent job started from this Fin conversation, or None."""
    cid = str(conversation_id or "").strip()
    if not cid:
        return None
    with _lock:
        rows = [j for j in _jobs.values() if j.get("conversation_id") == cid]
        rows.sort(key=lambda j: j["started_at"])
        return dict(rows[-1]) if rows else None
