"""Settings from .env plus a tiny JSON-lines event log."""
import json, os, time
from pathlib import Path

ROOT = Path(__file__).parent
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)

for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines() if (ROOT / ".env").exists() else []:
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())

PORT = int(os.environ.get("PORT", "8788"))
TOKEN = os.environ.get("FIN_BEARER_TOKEN", "")
MCP_URL = os.environ.get("MESHMESH_MCP_URL", "https://gateway.meshmesh.io/mcp")
CONNECTION_ID = os.environ.get("MESHMESH_CONNECTION_ID", "")
POLL_SECONDS = float(os.environ.get("POLL_SECONDS", "6"))
MAX_RUN_MINUTES = float(os.environ.get("MAX_RUN_MINUTES", "10"))
# Read-only Case lookups (POST /case/info). Either SF_AUTH_URL (the CLI's sfdxAuthUrl) or SF_ACCESS_TOKEN + SF_INSTANCE_URL (testing only).
SF_AUTH_URL = os.environ.get("SF_AUTH_URL", "")
SF_ACCESS_TOKEN = os.environ.get("SF_ACCESS_TOKEN", "")
SF_INSTANCE_URL = os.environ.get("SF_INSTANCE_URL", "")
# Tell the customer in the Fin conversation when a request finishes (needs a token and a bot/admin id).
INTERCOM_TOKEN = os.environ.get("INTERCOM_ACCESS_TOKEN", "")
INTERCOM_ADMIN_ID = os.environ.get("INTERCOM_ADMIN_ID", "")
# The id the message is posted as. Use the workspace's own "Fin" admin so it reads as Fin and no "<name> joined the conversation" notice appears.
INTERCOM_SENDER_ID = os.environ.get("INTERCOM_SENDER_ADMIN_ID", "") or INTERCOM_ADMIN_ID
INTERCOM_API_BASE = os.environ.get("INTERCOM_API_BASE", "https://api.intercom.io")
INTERCOM_REPLY_TYPE = "note" if os.environ.get("INTERCOM_REPLY_TYPE", "comment") == "note" else "comment"
CASE_INFO_REQUIRE_EMAIL_MATCH = os.environ.get("CASE_INFO_REQUIRE_EMAIL_MATCH", "true").lower() != "false"


def log(kind, **fields):
    """Append one event to data/events.log. Never pass tokens or secrets."""
    row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "type": kind, **fields}
    with open(DATA / "events.log", "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(json.dumps(row, ensure_ascii=False)[:300], flush=True)
