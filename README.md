# Fin Case Bridge

A small Python bridge (standard library only) that lets Intercom Fin act on Salesforce Cases through MeshMesh, answer questions about a case, and tell the customer in the chat when a request has finished. Hosted on AWS (one EC2 instance behind CloudFront). No validation, policy or duplicate checks on writes, by design.

| Endpoint | Purpose |
|---|---|
| `POST /case/direct` | start a change; the MeshMesh agent gets a plain prompt, no recipe (about 40 seconds) |
| `POST /case/recipe` | start a change; the agent gets the case-management recipe attached (about 1 minute) |
| `POST /case/info` | read-only: any field, latest public updates, history or emails of a case, or how a request is going |
| `POST /case/status` | how a request is going, by request ID, case number or conversation |
| `GET /health` | readiness: `meshmesh_authorised`, `recipe_ready`, `case_info_ready`, `notify_ready` |

All `POST` endpoints need `Authorization: Bearer <FIN_BEARER_TOKEN>`. The two change endpoints answer `202 {accepted, request_id, message}` straight away; when the job ends the bridge posts the result into the Fin conversation (and, if a `callback_url` was sent, to that webhook too). The customer is never blocked while it runs.

Actions: `comment`, `close`, `update`. The result message states the old and new value, for example `Case 00001044 status has been updated from 'Working' to 'New'.`

Case details are returned only when the customer's email matches the case contact.

Full details, diagrams, API reference and deployment steps: [docs/Fin-Case-Bridge-Technical-Guide.md](docs/Fin-Case-Bridge-Technical-Guide.md)

## Quick start (local)

1. Python 3.10+.
2. Copy `.env.example` to `.env` and fill it in (`FIN_BEARER_TOKEN`, `MESHMESH_CONNECTION_ID`; optional: `SF_AUTH_URL` for case lookups, `INTERCOM_ACCESS_TOKEN` and `INTERCOM_ADMIN_ID` for completion messages).
3. `python bridge.py`
4. Open `http://localhost:8788/oauth/start` once and click Allow (MeshMesh sign-in, using the account that owns the connection).
5. `python setup_recipe.py` creates the recipe in MeshMesh from `recipe.md` (only the recipe way needs it).
6. Expose the bridge to Fin (for example `cloudflared tunnel --url http://localhost:8788`) and point the Fin data connectors at it. For a fixed address, host it as described in section 14 of the guide.

Tests (offline): `python3 -m unittest discover -s tests`

## Request fields

- Change endpoints: `action` (comment | close | update), `case_number`, `comment`, `is_public`, `status`, `priority`, `subject`, `description`, `fields` (JSON for other Case fields), `conversation_id`, `requestor_email`, `callback_url` (optional).
- `/case/info`: `case_number`, `fields` (what the customer wants, in their own words), `include` (comments, history, emails), `request_id`, `conversation_id`, `requestor_email`.

## Files

- `bridge.py`: the HTTP server and the endpoints
- `meshmesh.py`: MeshMesh MCP client with OAuth and PKCE, the two prompts, and the agent run
- `jobs.py`: the persisted job record behind request status
- `salesforce.py`: read-only Salesforce lookups with the email check
- `intercom.py`: the completion message posted into the Fin conversation
- `recipe.md` and `setup_recipe.py`: the case-management recipe and the script that publishes it
- `config.py`: settings and the event log (`data/events.log`, not committed)
- `deploy.env`, `scripts/`: non-secret deploy settings and the AWS deploy and secret helper scripts
- `tests/`: offline tests
