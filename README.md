# Fin Case Bridge

A small Python bridge (standard library only) that lets Intercom Fin act on Salesforce Cases. No validation, policy or duplicate checks by design.

Two ways to do the same actions (`comment`, `close`, `update`):

| Endpoint | How | Speed |
|---|---|---|
| `POST /case/direct` | Calls the Salesforce REST API through the logged-in `sf` CLI and answers Fin straight away | about 5 to 10 seconds |
| `POST /case/recipe` | Starts a MeshMesh agent with the case-management recipe attached, then posts the result to the Wait-for-webhook URL in `callback_url` | about 1 minute |

Both need `Authorization: Bearer <FIN_BEARER_TOKEN>`.

## Setup

1. Python 3.10+ and the Salesforce CLI, logged in: `sf org login web --alias devhub`
2. Copy `.env.example` to `.env` and fill it in (`FIN_BEARER_TOKEN`, `MESHMESH_CONNECTION_ID`, optionally `PORT`, `SF_TARGET_ORG`).
3. `python bridge.py`
4. Recipe way only: open `http://localhost:8788/oauth/start` once and click Allow (MeshMesh sign-in), then run `python setup_recipe.py` to create the recipe in MeshMesh from `recipe.md` (run it again after editing the recipe).
5. Expose the bridge to Fin (for example `cloudflared tunnel --url http://localhost:8788`) and point the Fin data connectors at it.

## Request fields

`action` (comment | close | update), `case_number`, `comment`, `is_public`, `status`, `priority`, `subject`, `description`, `fields` (JSON for other Case fields), and for the recipe way `callback_url`.

The direct way answers `{ok, action, case_number, message}`, for example `Case 00001044 status has been updated from 'Working' to 'New'.`

## Files

- `bridge.py`: the HTTP server and the two endpoints
- `salesforce.py`: direct Case changes
- `meshmesh.py`: MeshMesh MCP client with OAuth and PKCE, and the recipe run
- `recipe.md` and `setup_recipe.py`: the case-management recipe and the script that publishes it
- `config.py`: settings and the event log (`data/events.log`, not committed)
