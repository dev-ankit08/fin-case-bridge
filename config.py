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
# The bridge's public address: sign-in links and the OAuth callback use it (on AWS, the CloudFront address).
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", f"http://localhost:{PORT}").rstrip("/")
# Which of a user's Salesforce connections in MeshMesh to use when they have more than one (connection names, comma separated).
SF_CONNECTION_NAMES = {w.strip().lower() for w in os.environ.get("SF_CONNECTION_NAMES", "").split(",") if w.strip()}
POLL_SECONDS = float(os.environ.get("POLL_SECONDS", "6"))
MAX_RUN_MINUTES = float(os.environ.get("MAX_RUN_MINUTES", "10"))
# Tell the customer in the Fin conversation when a request finishes (needs a token and a bot/admin id).
INTERCOM_TOKEN = os.environ.get("INTERCOM_ACCESS_TOKEN", "")
INTERCOM_ADMIN_ID = os.environ.get("INTERCOM_ADMIN_ID", "")
# The id the message is posted as. Use the workspace's own "Fin" admin so it reads as Fin and no "<name> joined the conversation" notice appears.
INTERCOM_SENDER_ID = os.environ.get("INTERCOM_SENDER_ADMIN_ID", "") or INTERCOM_ADMIN_ID
INTERCOM_API_BASE = os.environ.get("INTERCOM_API_BASE", "https://api.intercom.io")
INTERCOM_REPLY_TYPE = "note" if os.environ.get("INTERCOM_REPLY_TYPE", "comment") == "note" else "comment"


def log(kind, **fields):
    """Append one event to data/events.log. Never pass tokens or secrets."""
    row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "type": kind, **fields}
    with open(DATA / "events.log", "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(json.dumps(row, ensure_ascii=False)[:300], flush=True)
