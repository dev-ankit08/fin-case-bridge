# Fin Case Bridge

A small Python bridge (standard library only) that lets Intercom Fin carry out any data change a customer asks for on one Salesforce Case through MeshMesh, and tells the customer in the chat when the request has finished. Hosted on AWS (one EC2 instance behind CloudFront). No validation, policy or duplicate checks on changes, by design. Case details are read by Fin straight from Salesforce (its own data connector), not through this bridge.

| Endpoint | Purpose |
|---|---|
| `POST /case/direct` | start a change; the MeshMesh agent gets a plain prompt, no recipe (about 40 seconds) |
| `POST /case/recipe` | start a change; the agent gets the case-management recipe attached (about 1 minute) |
| `POST /case/status` | how a request is going, by request ID, conversation or case number |
| `GET /health` | readiness: `meshmesh_authorised`, `recipe_ready`, `notify_ready` |

All `POST` endpoints need `Authorization: Bearer <FIN_BEARER_TOKEN>`. The two change endpoints answer `202 {accepted, request_id, message}` straight away; when the job ends the bridge posts the result into the Fin conversation as Fin (and, if a `callback_url` was sent, to that webhook too). The customer is never blocked while it runs.

A request is the customer's own words in `request`, for example "set the product to GC5060 and mark SLA violation as Yes": any standard or custom field, a comment, close or reopen, on that one Case only. The result states old and new values by field label, for example `Case 00001044 has been updated: Product from (empty) to 'GC5060', SLA Violation from (empty) to 'Yes'.`

Full details, diagrams, API reference and deployment steps: [docs/Fin-Case-Bridge-Technical-Guide.md](docs/Fin-Case-Bridge-Technical-Guide.md)

## Quick start (local)

1. Python 3.10+.
2. Copy `.env.example` to `.env` and fill it in (`FIN_BEARER_TOKEN`, `MESHMESH_CONNECTION_ID`; optional: `INTERCOM_ACCESS_TOKEN` and `INTERCOM_ADMIN_ID` for completion messages).
3. `python bridge.py`
4. Open `http://localhost:8788/oauth/start` once and click Allow (MeshMesh sign-in, using the account that owns the connection).
5. `python setup_recipe.py` creates the recipe in MeshMesh from `recipe.md` (only the recipe way needs it).
6. Expose the bridge to Fin (for example `cloudflared tunnel --url http://localhost:8788`) and point the Fin data connectors at it. For a fixed address, host it as described in section 14 of the guide.

Tests (offline): `python3 -m unittest discover -s tests`

## Request fields

- Change endpoints: `case_number`, `request` (the customer's own words), `conversation_id`, optional `requestor_email`, `callback_url`, and the older-form fields `action` (comment | close | update), `comment`, `is_public`, `status`, `priority`, `subject`, `description`, `fields`.
- `/case/status`: `request_id`, `conversation_id`, `case_number`, `requestor_email`.

## Files

- `bridge.py`: the HTTP server and the endpoints
- `meshmesh.py`: MeshMesh MCP client with OAuth and PKCE, the two prompts, and the agent run
- `jobs.py`: the persisted job record behind request status
- `intercom.py`: the completion message posted into the Fin conversation
- `recipe.md` and `setup_recipe.py`: the case-management recipe and the script that publishes it
- `config.py`: settings and the event log (`data/events.log`, not committed)
- `deploy.env`, `scripts/`: non-secret deploy settings, the AWS deploy script and the Intercom secret helper
- `tests/`: offline tests
