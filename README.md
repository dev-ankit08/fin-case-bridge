# Fin Case Bridge

A small Python bridge (standard library only) that lets Intercom Fin act on Salesforce Cases through MeshMesh. No validation, policy or duplicate checks by design.

Both ways run a MeshMesh agent on the connected Salesforce org. The only difference is whether the case-management recipe is attached.

| Endpoint | The MeshMesh agent gets | Typical time |
|---|---|---|
| `POST /case/direct` | a plain prompt, no recipe | about 40 seconds |
| `POST /case/recipe` | the same task with the case-management recipe attached | about 1 minute |

Both answer `202 {accepted, request_id, message}` straight away and later post the result to the Wait-for-webhook URL in `callback_url`: `{request_id, status (succeeded|failed), message, action, case_number}`. Both need `Authorization: Bearer <FIN_BEARER_TOKEN>`.

Actions: `comment`, `close`, `update`. The result message states the old and new value, for example `Case 00001044 status has been updated from 'Working' to 'New'.`

Full details: [docs/Fin-Case-Bridge-Technical-Guide.md](docs/Fin-Case-Bridge-Technical-Guide.md)

## Setup

1. Python 3.10+.
2. Copy `.env.example` to `.env` and fill it in (`FIN_BEARER_TOKEN`, `MESHMESH_CONNECTION_ID`, optionally `PORT`).
3. `python bridge.py`
4. Open `http://localhost:8788/oauth/start` once and click Allow (MeshMesh sign-in).
5. `python setup_recipe.py` creates the recipe in MeshMesh from `recipe.md` (run it again after editing the recipe). Only the recipe way needs it.
6. Expose the bridge to Fin (for example `cloudflared tunnel --url http://localhost:8788`) and point the two Fin data connectors at it.

## Request fields

`action` (comment | close | update), `case_number`, `comment`, `is_public`, `status`, `priority`, `subject`, `description`, `fields` (JSON for other Case fields), `callback_url`.

## Files

- `bridge.py`: the HTTP server and the two endpoints
- `meshmesh.py`: MeshMesh MCP client with OAuth and PKCE, the two prompts, and the agent run
- `recipe.md` and `setup_recipe.py`: the case-management recipe and the script that publishes it
- `config.py`: settings and the event log (`data/events.log`, not committed)
