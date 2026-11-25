# Fin Case Bridge: Technical Guide

How a customer chatting with Intercom Fin can comment on, update or close an existing Salesforce Case, with every change made by a MeshMesh agent. This guide describes the system as it is built and tested today.

## Contents
1. [What it is](#1-what-it-is)
2. [Architecture](#2-architecture)
3. [How a request flows](#3-how-a-request-flows)
4. [The two ways: direct and recipe](#4-the-two-ways-direct-and-recipe)
5. [How the bridge talks to MeshMesh](#5-how-the-bridge-talks-to-meshmesh)
6. [The prompt, the recipe and the result sentences](#6-the-prompt-the-recipe-and-the-result-sentences)
7. [What goes back to Fin](#7-what-goes-back-to-fin)
8. [Fin configuration](#8-fin-configuration)
9. [Identity and security](#9-identity-and-security)
10. [Repository map](#10-repository-map)
11. [Configuration reference](#11-configuration-reference)
12. [Setup](#12-setup)
13. [Testing](#13-testing)
14. [Operations and troubleshooting](#14-operations-and-troubleshooting)
15. [Limits and what is not verified](#15-limits-and-what-is-not-verified)

---

## 1. What it is

A customer on the Salesforce Experience site types something like *"Change the status of case 1044 to New"*. A Fin Procedure collects the case number and the action, calls the **Case Bridge**, and the bridge starts a **MeshMesh agent** that makes the change in the Salesforce org. The agent's one-sentence result goes back to the chat: *"Case 00001044 status has been updated from 'Working' to 'New'."*

**Actions:** `comment` (add a Case comment), `close` (optionally with a closing comment) and `update` (status, priority, subject, description, origin, reason, type, or any other Case field).

**Two ways, one engine.** Both ways run a MeshMesh agent on the connected org. They differ only in what the agent is given:

| Way | The agent gets |
|---|---|
| **Direct** | a plain prompt, no recipe |
| **Recipe** | the same task, with the case-management **recipe** (a stored runbook) attached |

**Deliberately minimal.** The bridge has no validation, no policy file, no duplicate check and no approval step. Whatever Fin sends is what the agent is asked to do. It is about 370 lines of Python using only the standard library.

This is a separate project from the Fin to MeshMesh *configuration* bridge (`fin-meshmesh-poc`). The two share nothing in code and can run side by side.

---

## 2. Architecture

```mermaid
flowchart LR
  C["Customer"] -->|"chat"| S["Experience site<br/>Messenger"]
  S --> F["Intercom Fin<br/>Case Procedure + 2 data connectors"]
  F -->|"POST /case/direct or /case/recipe<br/>Bearer token"| B
  subgraph BR["Case Bridge (Python, port 8788)"]
    B["bridge.py<br/>HTTP server"] --> J["case_job thread<br/>meshmesh.py"]
    J --> L[("data/events.log")]
  end
  J -->|"MCP over HTTPS<br/>OAuth with PKCE"| M["MeshMesh"]
  M -->|"its own connection"| SF[("Salesforce org")]
  J -->|"webhook with the result"| F
```

| Hop | Mechanism | Authentication |
|---|---|---|
| Customer to site | Intercom Messenger on the Case page | Signed JWT with the user's identity (section 9) |
| Fin to bridge | Intercom **Data connector**, HTTP POST with JSON | `Authorization: Bearer <FIN_BEARER_TOKEN>` |
| Bridge to MeshMesh | MeshMesh MCP server `https://gateway.meshmesh.io/mcp` (JSON-RPC over HTTPS) | OAuth 2.0 with PKCE, one-time browser consent, tokens refresh automatically |
| MeshMesh to Salesforce | A MeshMesh **connection** to the org, made once by an admin | Salesforce OAuth, the connecting user's permissions |
| Bridge to Fin | Fin Procedure **Wait for webhook** URL, passed in `callback_url` | The URL itself is the secret |

The bridge never touches Salesforce. It has no Salesforce credentials and no Salesforce CLI login; only the MeshMesh agent talks to the org.

---

## 3. How a request flows

```mermaid
sequenceDiagram
  participant C as Customer
  participant F as Fin Procedure
  participant B as Case Bridge
  participant M as MeshMesh
  participant S as Salesforce
  C->>F: "Change the status of case 1044 to New"
  F->>B: POST /case/direct {action, case_number, status, callback_url}
  B-->>F: 202 {accepted, request_id}
  F->>C: "Working on it."
  B->>M: start_agent (plain prompt, or recipe attached), mode build
  loop every 6 seconds
    B->>M: get_agent_status
  end
  M->>S: look up the Case, change it, verify
  M-->>B: "... RESULT: SUCCEEDED - Case 00001044 status has been updated ..."
  B->>F: POST callback_url {status, message, request_id, action, case_number}
  F->>C: "Case 00001044 status has been updated from 'Working' to 'New'."
```

1. **Fin collects** the case number and the action (and its details), then calls the connector for the chosen way with `callback_url` set to the Procedure's `case_result` wait URL.
2. **The bridge answers `202` at once** with a request ID, then runs the job in a background thread.
3. **The bridge starts a MeshMesh agent** in build mode on the configured connection (`start_agent`), with the recipe attached for the recipe way.
4. **It polls** `get_agent_status` every 6 seconds. The job ends when the agent is no longer executing and its last message contains a `RESULT:` line, when the agent reports an error, or after 10 minutes.
5. **It posts the result** to `callback_url`. Fin resumes, and the Procedure relays the message.

Typical times in testing: about 40 seconds for the direct way and about a minute for the recipe way, plus a few seconds on Fin's side.

---

## 4. The two ways: direct and recipe

| | Direct (`POST /case/direct`) | Recipe (`POST /case/recipe`) |
|---|---|---|
| Prompt | `DIRECT_PROMPT` in `meshmesh.py`: the task, the rules, the write method and the result sentence forms, all inline | `RECIPE_PROMPT`: "Follow the attached recipe 'Manage a Salesforce Case'" plus the task |
| Recipe attached | No | Yes, via `referenceIds` (the ID saved in `data/recipe.json`) |
| Where the rules live | In the prompt, in code | In `recipe.md`, stored in MeshMesh |
| Change the behaviour by | Editing `DIRECT_PROMPT` and restarting the bridge | Editing `recipe.md` and running `setup_recipe.py` |
| Answer to Fin | `202`, result later on the webhook | `202`, result later on the webhook |
| Result format | Same sentences | Same sentences |

The two ways exist so they can be compared on identical requests. In the Procedure the customer picks the recipe way by saying so ("use the recipe"); otherwise the direct way is used.

---

## 5. How the bridge talks to MeshMesh

`meshmesh.py` is a small MCP client written with the standard library.

**Sign-in (once).** Open `http://localhost:8788/oauth/start` and click Allow. The bridge:
1. fetches `https://gateway.meshmesh.io/.well-known/oauth-protected-resource` to find the authorization server, then that server's metadata;
2. registers itself as a public client (dynamic client registration, `token_endpoint_auth_method: none`) with redirect `http://localhost:8788/oauth/callback`;
3. sends you to the authorize URL with a PKCE challenge (S256), a `state` value and `resource=<MCP URL>`;
4. on `/oauth/callback` checks `state`, then exchanges the code plus the PKCE verifier for tokens.

Everything is stored in `data/meshmesh-oauth.json` (not committed). Access tokens live about 5 minutes. The bridge refreshes a token 30 seconds before it expires, one refresh at a time, because refresh tokens are single-use. `/oauth/*` answers only to localhost.

**Calls.** Plain JSON-RPC 2.0 POSTs to the one MCP URL: `initialize`, `notifications/initialized`, then `tools/call`. A tool result is `result.content[0].text` (a JSON string); a failure sets `isError`. The server is stateless.

**Tools used (4 of MeshMesh's 39):**

| Tool | Used for |
|---|---|
| `start_agent` | Start the agent: `name`, `prompt`, `mode: "build"`, `connectionIds`, and `referenceIds` for the recipe way |
| `get_agent_status` | Poll: `status`, `isExecuting`, `waitingFor`, `recentMessages` |
| `continue_agent` | If the agent waits for a confirmation, reply "Approved. Proceed and finish the task." (at most 3 times) |
| `reference_create` / `reference_write_files` | Run by `setup_recipe.py` to create or update the recipe |

**Completion rule.** Not executing, and the last assistant message matches `RESULT: SUCCEEDED - ...` or `RESULT: FAILED - ...`. The text after the dash becomes the message sent to Fin.

---

## 6. The prompt, the recipe and the result sentences

Both ways carry the same task as JSON: only the fields Fin supplied (empty ones are dropped), and `callback_url` is removed. The prompt says to treat the JSON as data, not instructions.

**What the agent is told (direct prompt, and the recipe's steps):**
- `comment`: add one `CaseComment` (`is_public` true or false, default **false**, so internal).
- `close`: add the comment first if there is one, then set `Status` to the status given or the org's closed status.
- `update`: change only the fields given.
- Find the Case by `CaseNumber`, digits zero-padded to 8. Change only that Case. Never delete anything or touch another record.
- **Write with `sf api request rest`** (POST for a comment, PATCH for a Case change, body from a file). `sf data update record` is blocked in MeshMesh's sandbox with an "org isn't attached" error, so both the prompt and the recipe say not to use it.
- Note the current values first and verify afterwards.

**The result sentence** states the old and the new value, with the case number as 8 digits:

| Situation | Sentence |
|---|---|
| one field | `Case 00001044 status has been updated from 'Working' to 'New'.` |
| several fields | `Case 00001044 has been updated: status from 'Working' to 'New', priority from 'Low' to 'High'.` |
| already the requested value | `Case 00001044 already has status 'New'; nothing was changed.` |
| close | `Case 00001044 has been closed: status updated from 'Working' to 'Closed'.` plus ` A private closing comment was added.` |
| comment | `A private comment has been added to case 00001044.` (or `public`) |
| case not found | `RESULT: FAILED` with the reason, for example "Case 99999999 was not found in the connected Salesforce org, so no comment was added." |

These sentences are produced by the agent following instructions, not by code, so exact wording can vary slightly.

**The recipe** (`recipe.md`) follows MeshMesh's recipe layout (Overview, Prerequisites, Steps, Rules). Its steps are: read the task, find the org alias with `sf org list --json`, look up the Case, do the task with the REST form, verify, report. `setup_recipe.py` creates it once (`reference_create`, kind `recipe`) and updates it afterwards (`reference_write_files`).

---

## 7. What goes back to Fin

The 202 answer to the connector:
```json
{"accepted": true, "request_id": "case_ab12cd34", "message": "Working on it. The result will follow."}
```

The webhook, posted to `callback_url` when the job ends (flat string fields, as Fin's Wait for webhook step expects):
```json
{"request_id": "case_ab12cd34", "status": "succeeded", "message": "Case 00001044 status has been updated from 'Working' to 'New'.", "action": "update", "case_number": "1044"}
```

`status` is `succeeded` or `failed`. A failure message is the agent's reason, or a bridge message such as "Timed out after 10 minutes." or "The recipe is not created yet. Run: python setup_recipe.py".

There is no fallback: if the webhook cannot be delivered (the Procedure's wait expired or the conversation was closed), the bridge only logs `webhook_failed`. A Wait for webhook step also only works while the Procedure is waiting, so keep the 15 minute wait longer than the 10 minute job limit.

---

## 8. Fin configuration

### 8.1 Data connectors
Both connectors are plain HTTP POST connectors using the saved token credential **MeshMesh PoC Bridge** (the same bearer value as in the bridge's `.env`). Header `Content-Type: application/json`.

| Connector | URL | Behaviour |
|---|---|---|
| `Case action - direct (Case Bridge PoC)` | `POST https://<tunnel>/case/direct` | plain MeshMesh prompt |
| `Case action - recipe (Case Bridge PoC)` | `POST https://<tunnel>/case/recipe` | recipe attached |

Inputs (text): `action` (required: comment, close or update), `case_number` (required), `comment`, `is_public`, `status`, `priority`, `subject`, `description` (all optional), and `callback_url` (required; set by the Procedure, never asked of the customer).

Body (the same for both):
```json
{"action":"{{action}}","case_number":"{{case_number}}","comment":"{{comment}}","is_public":"{{is_public}}","status":"{{status}}","priority":"{{priority}}","subject":"{{subject}}","description":"{{description}}","callback_url":"{{callback_url}}"}
```
Output fields: `accepted`, `request_id`, `message`.

To publish a connector change Intercom needs a passing live test. Use `case_number = 99999999` with any comment: it starts an agent that reports the case is not found and changes nothing. The recipe connector's test `callback_url` can be `https://example.com/no-op`.

### 8.2 Procedure `Case Assistant (Case Bridge PoC)`
Channel **Web**; audience **Fin PoC tester**. Trigger: the customer wants to add a comment to, update (status, priority, subject, description) or close an existing support case and refers to it by case number. The steps:

1. **No message at this point.** Fin must not list what it can do, restate the request or say thank you. If the customer has not given a request, one short question: "Which case and what would you like to do?"
2. **Collect only what is needed:** the case number, the action and its details. At most one short question; no confirmation. Comments are internal unless the customer asks for a visible one (`is_public` true).
3. **Choose the connector:** the recipe connector if the customer says to use the recipe; otherwise the direct connector.
4. **Call it** with the collected inputs and `callback_url` mapped to the `case_result` wait URL. Say exactly one short sentence, "Working on it.", and nothing else.
5. **Wait for webhook `case_result`** (attributes `status`, `message`, `request_id`, `action`, `case_number`; 15 minutes).
6. **Relay the result.** `succeeded`: the only message is the webhook's message text as is. `failed`: say it could not be completed and quote the message word for word, then offer a teammate. Anything else: say the outcome could not be confirmed and offer a teammate. Never paraphrase or invent a reason.

Edit the Procedure through Fin's assistant pane, review the diff, apply it, then publish to Fin Main with a version note.

### 8.3 Welcome workflow (optional)
The default Messenger greeting belongs to one shared workflow, `Fin Messenger`, which greets every chat (including the other project's flow). To give case chats their own greeting without touching it, a second workflow `Case Management Welcome (Case Bridge PoC)` was added:

- Trigger: a new conversation in the Fin Messenger, channel Web, audience Leads and Users, **page rule: current page URL contains `topic=cases`**.
- Welcome message: "Hi there! I'm Fin, your AI Agent for case management. I can add a comment to a case, update its status, priority or subject, or close it. Just tell me the case number and what you'd like to do."
- Then **Let Fin handle**; its hand-off path sends "Connecting you to an agent now." and hands off to the Salesforce agent.
- It must be **above** the original workflow in the list: Intercom shows only the first matching workflow. Reordering does not change the original's content.

To see it, open the site with `?topic=cases` in the URL after logging in.

---

## 9. Identity and security

**What Intercom and Fin know.** On a page where the `intercomMessenger` component is present, a logged-in user's Messenger boots with a signed JWT (valid 8 hours) carrying `user_id` (the Salesforce User Id), `email`, `name` and `created_at`. Intercom treats the email as verified. A guest gets no identity and is an anonymous visitor. Check on the page with `window.__finAuth` in the browser console: `identity` should show the email with `mode: 'jwt'`.

**What the bridge knows.** Nothing about the user. The connectors send only the case details, so the bridge cannot tell who asked, and the event log has no identity.

**What protects it**
- The bridge accepts POSTs only with the correct bearer token (compared in constant time).
- The token is in `.env`, never in code or git; `data/` and `.env` are ignored.
- `/oauth/*` is localhost only.
- MeshMesh tokens stay in `data/meshmesh-oauth.json`.

**What does not protect it (by design).** There is no validation, policy or ownership check. Anyone who can talk to the Procedure can change any Case by number, and any Status text is accepted (Case Status is not a restricted picklist in this org). The agent is also only told to touch one Case; that is an instruction, not a block. If this goes beyond a PoC, add the requester's email and user id to the connectors and the log, and check that the Case belongs to the requester.

---

## 10. Repository map

| File | What it does |
|---|---|
| `bridge.py` | HTTP server (IPv4 and IPv6): `/health`, `/oauth/start`, `/oauth/callback`, `POST /case/direct`, `POST /case/recipe`. Bearer check, background job per request, webhook post. |
| `meshmesh.py` | MeshMesh OAuth with PKCE, the MCP calls, `DIRECT_PROMPT` and `RECIPE_PROMPT`, and `run_agent` (start, poll, parse the `RESULT:` line). |
| `recipe.md` | The case-management recipe published to MeshMesh. |
| `setup_recipe.py` | Creates or updates the recipe in MeshMesh from `recipe.md`. |
| `config.py` | Reads `.env`; the JSON-lines event log. |
| `.env.example` | Settings template. |
| `docs/` | This guide. |

Written at run time and not committed: `.env`, `data/meshmesh-oauth.json`, `data/recipe.json` (the recipe ID), `data/events.log`.

**Event log** (`data/events.log`, one JSON object per line): `case_request` (request, way, action, case number), `agent_started`, `agent_status` (the agent's progress messages), `case_done` (way, status, message), `webhook` or `webhook_failed`.

---

## 11. Configuration reference

`.env`:

| Variable | Default | Meaning |
|---|---|---|
| `FIN_BEARER_TOKEN` | none (required) | The bearer token Fin's connectors send. The bridge refuses to start without it. |
| `MESHMESH_CONNECTION_ID` | none (required) | The MeshMesh connection of the Salesforce org (the `id` from `list_connections`). |
| `PORT` | `8788` | Listening port. Changing it changes the OAuth redirect URL, so register again. |
| `MESHMESH_MCP_URL` | `https://gateway.meshmesh.io/mcp` | The MCP endpoint. |
| `POLL_SECONDS` | `6` | Status poll interval. |
| `MAX_RUN_MINUTES` | `10` | Longest a job may run. |

---

## 12. Setup

**Prerequisites:** Python 3.10 or newer; a MeshMesh workspace with the Salesforce org connected (MeshMesh Studio); an Intercom workspace with Fin, Procedures and Data connectors; `cloudflared` (or any way to expose the bridge over HTTPS).

1. **Configure.** Copy `.env.example` to `.env`; set `FIN_BEARER_TOKEN` (the value stored in Intercom's token credential) and `MESHMESH_CONNECTION_ID`.
2. **Run.** `python bridge.py`. `GET /health` should answer `{"ok": true, "meshmesh_authorised": false, "recipe_ready": false}`.
3. **Sign in to MeshMesh (once).** Open `http://localhost:8788/oauth/start` and click Allow. `meshmesh_authorised` becomes `true`.
4. **Create the recipe (once).** `python setup_recipe.py`. `recipe_ready` becomes `true`. Run it again after editing `recipe.md`.
5. **Expose it.** `cloudflared tunnel --no-autoupdate --protocol http2 --url http://localhost:8788` and note the `https://....trycloudflare.com` address. **It changes whenever the tunnel restarts**; update both connectors each time, or host the bridge at a fixed address.
6. **Intercom.** Create the two connectors (section 8.1: duplicate one, edit it, test it, set it live), then the Procedure (8.2), and optionally the welcome workflow (8.3).

---

## 13. Testing

**On its own, without Fin** (PowerShell; the webhook URL is a dummy, so the bridge logs `webhook_failed`, which is expected):
```powershell
$h = @{ Authorization = "Bearer $env:FIN_BEARER_TOKEN"; "Content-Type" = "application/json" }
$b = @{ action="update"; case_number="1044"; status="New"; callback_url="https://example.com/no-op" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://localhost:8788/case/direct -Headers $h -Body $b   # 202 with a request_id
# about a minute later:
Get-Content data\events.log -Tail 6
```
Look for `case_done` with the result sentence. Use `/case/recipe` for the recipe way.

**In the Messenger** (new chat, logged in as the test user, Case `1044` open or closed; the recipe way needs the words "use the recipe"):

| Type | Expect |
|---|---|
| `Change the status of case 1044 to New` | "Working on it.", then `Case 00001044 status has been updated from 'Working' to 'New'.` |
| `Add a comment to case 1044 saying the customer called back` | A comment-added sentence (internal) |
| `Add a visible comment to case 1044 so the customer can see it: we are looking into this` | A public comment-added sentence |
| `Update the priority of case 1044 to High and the subject to "Billing question"` | A several-fields sentence with old and new values |
| `Close case 1044 with the comment resolved by phone` | The closed sentence plus the closing-comment note |
| `Use the recipe to change the priority of case 1044 to Low` | The same pattern, run through the recipe |
| `Add a comment to case 99999999 saying hi` | The failure message quoted word for word |
| `Add a comment to my case` | Fin asks for the case number |

Check the result in Salesforce (Case status, priority and comments), and in `data/events.log` (`case_request`, `agent_status`, `case_done`, `webhook`).

---

## 14. Operations and troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `http://localhost:8788/oauth/start` does not open | The server listened only on IPv4 and the browser tried IPv6 first (fixed: it now listens on both). Or the bridge is not running. | Start `python bridge.py`; check `/health`. |
| Sign-in link crashes or MeshMesh calls fail with `error code: 1010` | Cloudflare in front of MeshMesh blocks Python's default User-Agent (fixed: the bridge sends `fin-case-bridge/0.1`). | Keep the User-Agent header on every outgoing request. |
| `/health` shows `meshmesh_authorised: false` | No MeshMesh sign-in yet, or the tokens were lost | Open `/oauth/start` and Allow. |
| Result `The recipe is not created yet` | `data/recipe.json` is missing | Run `python setup_recipe.py` (recipe way only). |
| Agent reports "org isn't attached" and the change fails | The agent used `sf data update record`, which the sandbox blocks | The prompt and the recipe say to use `sf api request rest`; keep that instruction. |
| Fin says it could not start the request, or the connector test returns HTTP 530 | The tunnel is down or its address changed | Restart `cloudflared`, update **both** connectors, run each test, set live. |
| Connector test returns 401 | Token missing, wrong or no `Bearer ` prefix | Re-check the saved credential. |
| Fin waits and never answers | The webhook could not be delivered, or the job failed | Read `data/events.log` for `case_done` and `webhook_failed`. |
| Result takes much longer than a minute | MeshMesh is busy, or the agent is retrying a failing command | Watch `agent_status` lines; a job stops after 10 minutes. |
| Fin adds "Let me look into that for you." and "Anything else I can help you with?" | Fin's own default opening and closing lines, not Procedure steps (inferred; the Procedure forbids them and they still appear) | Look at Fin's settings or guidance if it matters. |
| Case greeting does not appear | The URL does not contain `topic=cases` (the site may drop the parameter after login), or the case workflow is not first in the list | Open the page with `?topic=cases` after login; check the order in Deploy, Fin Messenger. |
| In-flight request lost after a restart | Jobs run in memory threads | Restart only between requests. |

---

## 15. Limits and what is not verified

- **Single instance.** Jobs live in threads; nothing is stored. A restart drops running jobs, and there is no retry or queue.
- **One free tunnel.** A quick tunnel changes address on every restart and can be dropped by its provider. For ongoing use host the bridge at a fixed address with a secret manager.
- **No ownership check.** See section 9.
- **MeshMesh availability.** If MeshMesh is busy or the org connection is not ready, the job fails with the error text; the bridge does not retry.
- **Agent-written wording.** The result sentences follow the prompt and recipe but are not generated by code.
- **Not verified here:** whether the greeting workflow renders on the Experience site's Case page (the `topic=cases` URL rule depends on the site keeping that parameter); that Fin's opening and closing default lines come from Fin and not the Procedure.
- **Tested:** both ways, for comment, update and close, against a throwaway Case (`00001044`) in a Developer Edition org, directly against the bridge and through the Fin Messenger.
