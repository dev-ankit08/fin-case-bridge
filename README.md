# Fin Case Bridge

A small Python bridge (standard library only) that lets Intercom Fin carry out any data change a customer asks for on one Salesforce Case through MeshMesh, and tells the customer in the chat when the request has finished. Every change runs in **the requesting user's own MeshMesh account**: a user who is not signed in gets a sign-in link in the chat, and their request runs by itself once they have signed in. Hosted on AWS (one EC2 instance behind CloudFront). No validation, policy or duplicate checks on changes, by design. Case details are read by Fin straight from Salesforce (its own data connector), not through this bridge.

| Endpoint | Purpose |
|---|---|
| `POST /case/direct` | start a change; the MeshMesh agent gets a plain prompt, no recipe (about 40 seconds) |
| `POST /case/recipe` | start a change; the agent gets the case-management recipe attached (about 1 minute) |
| `POST /case/status` | how a request is going, by request ID, conversation or case number |
| `POST /meshmesh/account` | the requester's own MeshMesh account: `status`, `connect` (a sign-in link) or `logout` (revokes the tokens) |
| `GET /meshmesh/connect`, `/oauth/callback` | the sign-in link and its callback (single use, 15 minutes, same email only) |
| `GET /health` | readiness: `meshmesh_users`, `notify_ready` |

All `POST` endpoints need `Authorization: Bearer <FIN_BEARER_TOKEN>`. The two change endpoints answer `202 {accepted, request_id, message}` straight away (or `login_required` with a `login_url` if the requester is not signed in to MeshMesh); when the job ends the bridge posts the result into the Fin conversation as Fin (and, if a `callback_url` was sent, to that webhook too). The customer is never blocked while it runs.

A request is the customer's own words in `request`, for example "set the product to GC5060 and mark SLA violation as Yes": any standard or custom field, a comment, close or reopen, on that one Case only. The result states old and new values by field label, for example `Case 00001044 has been updated: Product from (empty) to 'GC5060', SLA Violation from (empty) to 'Yes'.`

Full details, diagrams, API reference and deployment steps: [docs/Fin-Case-Bridge-Technical-Guide.md](docs/Fin-Case-Bridge-Technical-Guide.md)

## Quick start (local)

1. Python 3.10+.
2. Copy `.env.example` to `.env` and fill it in (`FIN_BEARER_TOKEN`; optional: `PUBLIC_BASE_URL`, `SF_CONNECTION_NAMES`, and `INTERCOM_ACCESS_TOKEN` with `INTERCOM_ADMIN_ID` for chat messages).
3. `python bridge.py`
4. Send a change request with `requestor_email`: the answer has a `login_url`. Open it and sign in to the MeshMesh account of that email; the request then runs. The recipe is created in each user's account on first use.
5. Expose the bridge to Fin (for example `cloudflared tunnel --url http://localhost:8788`) and point the Fin data connectors at it. For a fixed address, host it as described in section 14 of the guide.

Tests (offline): `python3 -m unittest discover -s tests`

## Request fields

- Change endpoints: `case_number`, `request` (the customer's own words), `requestor_email` (required: whose MeshMesh account), `conversation_id`, optional `callback_url`, and the older-form fields `action` (comment | close | update), `comment`, `is_public`, `status`, `priority`, `subject`, `description`, `fields`.
- `/case/status`: `request_id`, `conversation_id`, `case_number`, `requestor_email`.
- `/meshmesh/account`: `action` (status | connect | logout), `requestor_email`, `conversation_id`.

## Files

- `bridge.py`: the HTTP server and the endpoints
- `meshmesh.py`: MeshMesh MCP client with one OAuth (PKCE) sign-in per user, logout by revoke, the user's connection and recipe, the two prompts, and the agent run
- `jobs.py`: the persisted job record behind request status
- `intercom.py`: the completion and sign-in messages posted into the Fin conversation
- `recipe.md`: the case-management recipe, copied into each user's MeshMesh account on first use
- `config.py`: settings and the event log (`data/events.log`, not committed)
- `deploy.env`, `scripts/`: non-secret deploy settings, the AWS deploy script and the Intercom secret helper
- `tests/`: offline tests
