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
SF_ORG = os.environ.get("SF_TARGET_ORG", "devhub")
MCP_URL = os.environ.get("MESHMESH_MCP_URL", "https://gateway.meshmesh.io/mcp")
CONNECTION_ID = os.environ.get("MESHMESH_CONNECTION_ID", "")
POLL_SECONDS = float(os.environ.get("POLL_SECONDS", "6"))
MAX_RUN_MINUTES = float(os.environ.get("MAX_RUN_MINUTES", "10"))


def log(kind, **fields):
    """Append one event to data/events.log. Never pass tokens or secrets."""
    row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "type": kind, **fields}
    with open(DATA / "events.log", "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(json.dumps(row, ensure_ascii=False)[:300], flush=True)
