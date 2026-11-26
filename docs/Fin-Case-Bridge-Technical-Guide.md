# Fin Case Bridge: Technical Guide

How a customer chatting with Intercom Fin can comment on, update or close an existing Salesforce Case, ask about any detail of a case, and be told when a request has finished, with every change made by a MeshMesh agent. This guide describes the system as it is built and tested today.

## Contents
1. [What it is](#1-what-it-is)
2. [Architecture](#2-architecture)
3. [Hosting on AWS](#3-hosting-on-aws)
4. [How a request flows](#4-how-a-request-flows)
5. [The two ways: direct and recipe](#5-the-two-ways-direct-and-recipe)
6. [Not blocking the customer: status, case details and the completion message](#6-not-blocking-the-customer-status-case-details-and-the-completion-message)
7. [How the bridge talks to MeshMesh](#7-how-the-bridge-talks-to-meshmesh)
8. [The prompt, the recipe and the result sentences](#8-the-prompt-the-recipe-and-the-result-sentences)
9. [API reference](#9-api-reference)
10. [Fin configuration](#10-fin-configuration)
11. [Identity and security](#11-identity-and-security)
12. [Repository map](#12-repository-map)
13. [Configuration reference](#13-configuration-reference)
14. [Setup and deployment](#14-setup-and-deployment)
15. [Testing](#15-testing)
16. [Operations and troubleshooting](#16-operations-and-troubleshooting)
17. [Limits and what is not verified](#17-limits-and-what-is-not-verified)

---

## 1. What it is

A customer on the Salesforce Experience site types something like *"Change the status of case 1044 to New"*. A Fin Procedure collects the case number and the action, calls the **Case Bridge**, and the bridge starts a **MeshMesh agent** that makes the change in the Salesforce org. The customer is **not blocked while it runs**: Fin answers other questions about the case, and when the job finishes the bridge posts the result into the same conversation by itself: *"Your request to update case 00001044 has been completed. Case 00001044 status has been updated from 'Working' to 'New'."*

**What a customer can do**

| Need | How it is served |
|---|---|
| Add a comment, update fields, or close a case | A MeshMesh agent makes the change (`POST /case/direct` or `/case/recipe`) |
| Ask about any detail of a case (status, priority, owner, dates, contact, account, any custom field, latest updates, history) | A fast read-only Salesforce lookup (`POST /case/info`) |
| Ask how their request is going | The same endpoint, answered from a small job record, no request ID needed |
| Learn that a request has finished | The bridge posts into the Fin conversation when the job ends |

**Actions:** `comment` (add a Case comment), `close` (optionally with a closing comment) and `update` (status, priority, subject, description, origin, reason, type, or any other Case field).

**Two ways, one engine.** Both ways run a MeshMesh agent on the connected org. They differ only in what the agent is given:

| Way | The agent gets |
|---|---|
| **Direct** | a plain prompt, no recipe |
| **Recipe** | the same task, with the case-management **recipe** (a stored runbook) attached |

**Deliberately minimal.** There is no policy file, duplicate check or approval step. Whatever Fin sends is what the agent is asked to do. The one safety rule on the read side: case details are returned only when the customer's email matches the case contact (section 11). The bridge is about 1,000 lines of Python using only the standard library.

This is a separate project from the Fin to MeshMesh *configuration* bridge (`fin-meshmesh-poc`). The two share nothing in code and can run side by side.

---

## 2. Architecture

```mermaid
flowchart LR
  C["Customer"] -->|"chat"| S["Experience site<br/>Messenger with signed JWT"]
  S --> F["Intercom Fin<br/>Case Assistant procedure<br/>3 data connectors"]
  F -->|"POST /case/direct, /case/recipe, /case/info<br/>Bearer token"| B
  subgraph BR["Case Bridge (Python, port 8788)"]
    B["bridge.py<br/>HTTP server"] --> J["case_job thread<br/>meshmesh.py"]
    B --> R[("jobs.json<br/>job registry")]
    B --> SF1["salesforce.py<br/>read-only lookups"]
    J --> R
    J --> N["intercom.py<br/>completion message"]
    J --> L[("events.log")]
  end
  J -->|"MCP over HTTPS<br/>OAuth with PKCE"| M["MeshMesh agent"]
  M -->|"its own connection"| SF[("Salesforce org")]
  SF1 -->|"SOQL, read only"| SF
  N -->|"REST reply as Fin"| F
  J -.->|"optional webhook<br/>if callback_url is sent"| F
```

| Hop | Mechanism | Authentication |
|---|---|---|
| Customer to site | Intercom Messenger on the Case page | Signed JWT with the user's identity (section 11) |
| Fin to bridge | Intercom **Data connector**, HTTP POST with JSON | `Authorization: Bearer <FIN_BEARER_TOKEN>` |
| Bridge to MeshMesh | MeshMesh MCP server `https://gateway.meshmesh.io/mcp` (JSON-RPC over HTTPS) | OAuth 2.0 with PKCE, one-time browser consent, tokens refresh automatically |
| MeshMesh to Salesforce | A MeshMesh **connection** to the org, made once by an admin | Salesforce OAuth, the connecting user's permissions |
| Bridge to Salesforce (reads) | REST API, SOQL `SELECT` only | The Salesforce CLI login URL (`SF_AUTH_URL`) exchanged for access tokens |
| Bridge to Fin (completion message) | Intercom REST API, `POST /conversations/{id}/reply` | Intercom access token, posted as the workspace's Fin admin |
| Bridge to Fin (optional webhook) | Fin Procedure **Wait for webhook** URL in `callback_url` | The URL itself is the secret |

The write path is MeshMesh only: the bridge itself never changes Salesforce. Its own Salesforce access (`salesforce.py`) issues `SELECT` queries and nothing else (a test asserts this).

---

## 3. Hosting on AWS

```mermaid
flowchart LR
  FIN["Intercom Fin<br/>data connectors"] -->|"HTTPS"| CF["CloudFront<br/>fixed https address"]
  CF -->|"HTTP 8788<br/>CloudFront IPs only"| EC2
  subgraph AWS["AWS account, one region"]
    subgraph EC2["EC2 instance (Amazon Linux 2023)"]
      SVC["systemd service<br/>fin-case-bridge<br/>restarts on failure"]
      DATA[("/opt/fin-case-bridge/data<br/>OAuth tokens, recipe id,<br/>jobs.json, events.log")]
      SVC --- DATA
    end
    SM["Secrets Manager<br/>fin-case-bridge/env"] -.->|"read at deploy"| EC2
    S3["S3 bucket<br/>code package"] -.->|"read at deploy"| EC2
    SSM["Systems Manager<br/>run commands, no SSH"] -.-> EC2
  end
  SVC -->|"HTTPS"| MM["MeshMesh MCP"]
  SVC -->|"HTTPS"| SFDC["Salesforce REST"]
  SVC -->|"HTTPS"| IC["Intercom API"]
```

| Piece | Choice and why |
|---|---|
| Compute | One small EC2 instance. The bridge keeps its sign-in tokens, job record and log in a local `data/` folder and runs jobs in threads, so it needs a single instance with a disk that survives restarts. |
| Address | A CloudFront distribution gives a fixed HTTPS address with a managed certificate and no domain. The origin is the instance's public DNS name on port 8788, plain HTTP, and the response timeout is 60 seconds. The caching policy is "caching disabled" and all headers (including `Authorization`) are forwarded. |
| Network | The instance's security group allows port 8788 only from the CloudFront origin-facing prefix list. The bearer token is still required. An Elastic IP keeps the origin address stable. |
| Process | A `systemd` unit runs `python3.11 bridge.py` as an unprivileged user with `Restart=always`. |
| Secrets | `fin-case-bridge/env` in Secrets Manager holds `FIN_BEARER_TOKEN`, `MESHMESH_CONNECTION_ID`, `PORT`, `SF_AUTH_URL`, `INTERCOM_ACCESS_TOKEN`, `INTERCOM_ADMIN_ID`. `scripts/deploy-aws.sh` rewrites `.env` from it on every deploy. Non-secret settings live in the repo's `deploy.env`. |
| Access | Management is through AWS Systems Manager (no SSH, no open management port). The instance role can read the code bucket and that one secret. |
| Sign-in | The MeshMesh sign-in is localhost-only. It is done once: sign in on a workstation (the OAuth redirect is `http://localhost:8788/...`), then move `meshmesh-oauth.json` to the server's `data/` folder. Refresh tokens are single use, so never keep two copies in use. |

Typical cost is in the low tens of dollars a month (the instance, its fixed IP and its disk).

---

## 4. How a request flows

```mermaid
sequenceDiagram
  participant C as Customer
  participant F as Fin Procedure
  participant B as Case Bridge
  participant M as MeshMesh
  participant S as Salesforce
  C->>F: "Add a comment to case 1044: ..."
  F->>B: POST /case/direct {action, case_number, comment, conversation_id}
  B->>B: save job (state running)
  B-->>F: 202 {accepted, request_id}
  F->>C: "Your request ID is case_ab12cd34. You can ask about the case or the request any time."
  B->>M: start_agent (plain prompt, or recipe attached), mode build
  loop every 6 seconds
    B->>M: get_agent_status
  end
  M->>S: look up the Case, change it, verify
  M-->>B: "... RESULT: SUCCEEDED - A private comment has been added ..."
  B->>B: save job (state succeeded) and log case_done
  B->>F: POST /conversations/{id}/reply as Fin
  F->>C: "Your request to add a comment to case 00001044 has been completed. ..."
```

1. **Fin collects** the case number and the action (and its details), then calls the connector for the chosen way. The connector body includes the Intercom `conversation_id`.
2. **The bridge answers `202` at once** with a request ID, records the job as `running`, and runs it in a background thread.
3. **The bridge starts a MeshMesh agent** in build mode on the configured connection, with the recipe attached for the recipe way.
4. **It polls** `get_agent_status` every 6 seconds. The job ends when the agent is no longer executing and its last message contains a `RESULT:` line, when the agent reports an error, or after 10 minutes.
5. **It records the result** and posts the completion message into the conversation (section 6). If the request also carried a `callback_url`, the result is posted there too.

Typical times in testing: about 40 seconds for the direct way and about a minute for the recipe way.

**Job states** (`data/jobs.json`):

```mermaid
stateDiagram-v2
  [*] --> running: POST /case/direct or /case/recipe
  running --> succeeded: RESULT SUCCEEDED
  running --> failed: RESULT FAILED, agent error, or 10 minutes
  running --> failed: bridge restarted
  succeeded --> [*]
  failed --> [*]
```

A job that was `running` when the bridge stopped can never finish, so on start-up it is closed as `failed` with a "please send it again" message. The file keeps the 500 newest jobs.

---

## 5. The two ways: direct and recipe

| | Direct (`POST /case/direct`) | Recipe (`POST /case/recipe`) |
|---|---|---|
| Prompt | `DIRECT_PROMPT` in `meshmesh.py`: the task, the rules, the write method and the result sentence forms, all inline | `RECIPE_PROMPT`: "Follow the attached recipe 'Manage a Salesforce Case'" plus the task |
| Recipe attached | No | Yes, via `referenceIds` (the ID saved in `data/recipe.json`) |
| Where the rules live | In the prompt, in code | In `recipe.md`, stored in MeshMesh |
| Change the behaviour by | Editing `DIRECT_PROMPT` and redeploying | Editing `recipe.md` and running `setup_recipe.py` |
| Answer to Fin | `202`, result later | `202`, result later |
| Result format | Same sentences | Same sentences |

The two ways exist so they can be compared on identical requests. In the Procedure the customer picks the recipe way by saying so ("use the recipe"); otherwise the direct way is used.

---

## 6. Not blocking the customer: status, case details and the completion message

**The problem.** A job takes 40 to 60 seconds. If the Fin Procedure sat at a *Wait for webhook* step for that time, the conversation was effectively parked: Intercom's documentation does not say what the customer can do during that wait, and a community answer quoting Intercom support says the composer is disabled. Fin has no "run in the background" mode.

**The design.** The Procedure starts the job, replies with the request ID, and then uses **Wait for reply** (the customer can write at any time) instead of waiting for the webhook. Everything after that is pull-based and fast, plus one push when the job ends:

```mermaid
flowchart TD
  A["Fin starts the job<br/>POST /case/direct"] --> B["Fin: request ID message"]
  B --> W["Wait for reply<br/>conversation stays open"]
  W -->|"customer asks about the case"| I["Case info connector<br/>POST /case/info with fields"]
  W -->|"customer asks how the request is going"| I
  W -->|"customer asks for a new change"| A
  I --> R["Fin shows the answer"]
  R --> W
  J["Job finishes in the bridge"] --> P["Bridge posts the result<br/>into the conversation as Fin"]
```

### 6.1 One lookup connector: `POST /case/info`

| The customer asks | What Fin sends | What comes back |
|---|---|---|
| "What is the priority of case 1045?" | `case_number`, `fields: "priority"` | `fields: {Priority: Medium}` |
| "Who is it assigned to?" | `fields: "who is it assigned to"` | `fields: {Owner: ...}` |
| "Any updates on it?" | `include: "comments"` | the latest public comments |
| "What changed?" | `include: "history"` | field history |
| "Tell me about case 1045" | no `fields` | a default view of every non-empty field plus owner, contact, account, custom fields and the latest public comments |
| "What happened to my request?" | nothing but `conversation_id` | the latest request from this conversation: `status`, `message`, `started_at`, `finished_at` |

The lookup in `salesforce.py`:
- reads the Case field list once an hour (`describe`), so **any field the credential can read** is available, including custom fields, with no code change;
- understands API names, labels and plain words ("owner", "assigned", "last modified", "company" map to the right field), including a phrase such as "who is it assigned to";
- reports names it cannot match in `unknown_fields` instead of guessing;
- returns **only public** case comments;
- is `SELECT` only and reduces the case number to digits, so a customer cannot inject query text.

### 6.2 Finding a request without an ID

Each job stores the conversation it came from. `case_info` with no case number and no field question returns the latest job for that conversation, so the customer never has to quote a request ID. A request ID, when given, wins; a request is never reported to a different requester's email.

### 6.3 The completion message (`intercom.py`)

When a job ends the bridge posts into the conversation:

> Your request to add a comment to case 00001044 has been completed. A private comment has been added to case 00001044.
> (Request ID: case_ab12cd34)

or "…could not be completed. *reason*". Details:
- It uses the Intercom reply API, as a customer-visible `comment`, from the workspace's own **Fin admin** (`INTERCOM_SENDER_ADMIN_ID`). Posting as a human teammate would show that person's name and an "X joined the conversation" notice; posting as the Fin admin shows as Fin and records as a plain comment with no assignment.
- If the conversation was closed, Intercom reopens it and may email the customer.
- It is skipped (and logged) when the token or the conversation ID is missing. It never raises, so a failure to notify cannot break a job.
- The log line is `intercom_notify` with `sent (200)`, `failed (<status>)` or `skipped: ...`.

### 6.4 Procedure behaviour to know

- Fin's own habits can add lines the bridge did not write, such as an opening "Let me look into that for you." and a closing "Anything else I can help you with?". These come from Fin, not from the Procedure steps. The Procedure forbids them in its instructions and in its procedure-level guidance, but a model can still add them. Because the completion message arrives about a minute later, a closing question from Fin can appear **before** it.
- The "keep answering until done" behaviour is written as one Wait for reply step followed by one instruction (a Procedure cannot branch inside a branch). A new change request in the same chat is treated as a new request and always uses the direct connector.

---

## 7. How the bridge talks to MeshMesh

`meshmesh.py` is a small MCP client written with the standard library.

**Sign-in (once).** Open `http://localhost:8788/oauth/start` and click Allow. The bridge:
1. fetches `https://gateway.meshmesh.io/.well-known/oauth-protected-resource` to find the authorization server, then that server's metadata;
2. registers itself as a public client (dynamic client registration, `token_endpoint_auth_method: none`) with redirect `http://localhost:8788/oauth/callback`;
3. sends you to the authorize URL with a PKCE challenge (S256), a `state` value and `resource=<MCP URL>`;
4. on `/oauth/callback` checks `state`, then exchanges the code plus the PKCE verifier for tokens.

Everything is stored in `data/meshmesh-oauth.json` (not committed). Access tokens live about 5 minutes. The bridge refreshes a token 30 seconds before it expires, one refresh at a time, because refresh tokens are single-use. `/oauth/*` answers only to localhost.

**Calls.** Plain JSON-RPC 2.0 POSTs to the one MCP URL: `initialize`, `notifications/initialized`, then `tools/call`. A tool result is `result.content[0].text` (a JSON string); a failure sets `isError`. The server is stateless.

**Tools used:**

| Tool | Used for |
|---|---|
| `start_agent` | Start the agent: `name`, `prompt`, `mode: "build"`, `connectionIds`, and `referenceIds` for the recipe way |
| `get_agent_status` | Poll: `status`, `isExecuting`, `waitingFor`, `recentMessages` |
| `continue_agent` | If the agent waits for a confirmation, reply "Approved. Proceed and finish the task." (at most 3 times) |
| `reference_create` / `reference_write_files` | Run by `setup_recipe.py` to create or update the recipe |
| `list_connections` | Not used at run time; handy to find `MESHMESH_CONNECTION_ID` and to check which MeshMesh account a sign-in belongs to |

**Completion rule.** Not executing, and the last assistant message matches `RESULT: SUCCEEDED - ...` or `RESULT: FAILED - ...`. The text after the dash becomes the job's message.

---

## 8. The prompt, the recipe and the result sentences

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

These sentences are produced by the agent following instructions, not by code, so exact wording can vary slightly. The completion message wraps them: "Your request to *add a comment to / update / close* case *N* has been completed. *sentence*".

**The recipe** (`recipe.md`) follows MeshMesh's recipe layout (Overview, Prerequisites, Steps, Rules). Its steps are: read the task, find the org alias with `sf org list --json`, look up the Case, do the task with the REST form, verify, report. `setup_recipe.py` creates it once (`reference_create`, kind `recipe`) and updates it afterwards (`reference_write_files`).

---

## 9. API reference

All `POST` endpoints need `Authorization: Bearer <FIN_BEARER_TOKEN>` and a JSON body. Anything else answers `401 {"ok": false, "message": "unauthorised"}`.

| Endpoint | Purpose | Answer |
|---|---|---|
| `GET /health` | Liveness and readiness | `{ok, meshmesh_authorised, recipe_ready, case_info_ready, notify_ready}` |
| `GET /oauth/start`, `/oauth/callback` | MeshMesh sign-in | Localhost only (`403` otherwise) |
| `POST /case/direct` | Start a change, plain prompt | `202 {accepted, request_id, message}` |
| `POST /case/recipe` | Start a change, recipe attached | `202 {accepted, request_id, message}` |
| `POST /case/info` | Read case details, or report on a request | See below |
| `POST /case/status` | Report on a request (same logic `case_info` falls back to) | `{ok, request_id, status, action, case_number, message, started_at, finished_at}` |

**Fields of `/case/direct` and `/case/recipe`:** `action` (`comment`, `close`, `update`), `case_number`, `comment`, `is_public`, `status`, `priority`, `subject`, `description`, `fields` (JSON for other Case fields), `conversation_id` (for the completion message and request lookup), `requestor_email` (optional, ties the job to a requester), `callback_url` (optional webhook).

**Fields of `/case/info`:** `case_number`, `fields` (comma list or array of what the customer wants, in their own words), `include` (any of `comments`, `history`, `emails`), `request_id`, `conversation_id`, `requestor_email`.

**`/case/info` answer when it is a case lookup**
```json
{"ok": true, "case_number": "00001045",
 "fields": {"Priority": "Medium", "Owner": "Ankit Verma"},
 "comments": [], "history": [], "emails": [],
 "unknown_fields": ["bogus"],
 "recent_request": {"request_id": "case_ab12cd34", "status": "succeeded", "action": "comment", "message": "...", "started_at": "..."},
 "summary": "Priority: Medium\nOwner: Ankit Verma"}
```
When it is a request lookup the answer is the `/case/status` shape. A refusal is `{"ok": false, "message": "I could not find case 00001045 under your email address."}` (the same wording as an unknown case, so case numbers cannot be probed).

**Optional webhook** (only if `callback_url` was sent), flat string fields:
```json
{"request_id": "case_ab12cd34", "status": "succeeded", "message": "Case 00001044 status has been updated from 'Working' to 'New'.", "action": "update", "case_number": "1044"}
```

---

## 10. Fin configuration

### 10.1 Data connectors
All three are HTTP POST connectors using the saved token credential **MeshMesh PoC Bridge** (the same bearer value as the bridge's `FIN_BEARER_TOKEN`), header `Content-Type: application/json`, pointing at the CloudFront address.

| Connector | URL | Notes |
|---|---|---|
| `Case action - direct (Case Bridge PoC)` | `POST https://<address>/case/direct` | plain MeshMesh prompt |
| `Case action - recipe (Case Bridge PoC)` | `POST https://<address>/case/recipe` | recipe attached |
| `Case info (Case Bridge PoC)` | `POST https://<address>/case/info` | read-only details and request status |

**Action connectors.** Inputs (text): `action` (required), `case_number` (required), `comment`, `is_public`, `status`, `priority`, `subject`, `description` (optional), and `callback_url` (**optional**; the Procedure no longer waits for a webhook, so it is not sent). Body:
```json
{"action":"{{action}}","case_number":"{{case_number}}","comment":"{{comment}}","is_public":"{{is_public}}","status":"{{status}}","priority":"{{priority}}","subject":"{{subject}}","description":"{{description}}","callback_url":"{{callback_url}}","conversation_id":"{{conversation.id}}"}
```
A required input that the Procedure does not supply stops Fin from calling the connector at all: when `callback_url` was still required, Fin reported a technical problem and the bridge log showed no request. Keep it optional.

**Case info connector.** Inputs: `case_number`, `fields`, `include`, `request_id` (all optional) and the customer's email (from their email attribute, never asked). Body:
```json
{"case_number":"{{case_number}}","fields":"{{fields}}","include":"{{include}}","request_id":"{{request_id}}","requestor_email":"{{email}}","conversation_id":"{{conversation.id}}"}
```
Its Fin prompt tells Fin to call it straight away for any case or request question, to leave `request_id` and `case_number` empty when the customer gave none, and never to ask the customer for a request ID.

To publish a connector change Intercom needs a passing live test: for the action connectors use `case_number = 99999999` (an agent reports the case is not found and changes nothing) or a private comment on a throwaway case.

### 10.2 Procedure `Case Assistant (Case Bridge PoC)`
Channel **Web**; audience **Fin PoC tester**. Trigger: the customer wants to add a comment to, update or close an existing support case and refers to it by case number. The steps:

1. **No message at this point.** If the customer has not given a request, one short question: "Which case and what would you like to do?"
2. **Collect only what is needed:** the case number, the action and its details. At most one short question; no confirmation. Comments are internal unless the customer asks for a visible one.
3. **Choose the connector:** the recipe connector if the customer says to use the recipe; otherwise the direct connector.
4. **Call it** with the collected inputs. Send **one** message: the request ID from the response, and that they can ask about the case or the request any time.
5. **Wait for reply** (7 days).
6. **Handle each reply** by calling **Case info** with the request ID from step 4 and the case number: report the result message if the request is finished, say it is still running if not, and answer whatever else was asked using `fields` and `include`. Show only values returned, never invent any. If the case is not found under the customer's email, say so. A new change request is treated as a new request (back to step 3).

The Procedure's own **Guidance & reasoning** section forbids closing questions ("Is there anything else I can help you with") and opening filler ("Let me look into that for you"); see section 6.4 for why they can still appear.

Edit the Procedure through Fin's assistant pane, review the diff, apply it, then publish to Fin Main with a version note.

### 10.3 Welcome workflow (optional)
The default Messenger greeting belongs to one shared workflow, `Fin Messenger`. To give case chats their own greeting without touching it, a second workflow `Case Management Welcome (Case Bridge PoC)` was added:

- Trigger: a new conversation in the Fin Messenger, channel Web, audience Leads and Users, **page rule: current page URL contains `topic=cases`**.
- Welcome message: "Hi there! I'm Fin, your AI Agent for case management. I can add a comment to a case, update its status, priority or subject, or close it. Just tell me the case number and what you'd like to do."
- Then **Let Fin handle**.
- It must be **above** the original workflow in the list: Intercom shows only the first matching workflow.

To see it, open the site with `?topic=cases` in the URL after logging in.

---

## 11. Identity and security

```mermaid
flowchart TD
  Q["POST /case/info<br/>case_number + requestor_email"] --> T{"Bearer token valid?"}
  T -->|"no"| X1["401 unauthorised"]
  T -->|"yes"| L["Look up the case: contact emails only<br/>ContactEmail, Contact.Email, SuppliedEmail"]
  L --> E{"Case found and<br/>email matches?"}
  E -->|"no"| X2["'I could not find case N under your email'<br/>same text as unknown case, no data"]
  E -->|"yes"| D["Read the requested fields, public comments,<br/>history or emails, SELECT only"]
  D --> OK["Return the answer"]
```

**What Intercom and Fin know.** On a page where the `intercomMessenger` component is present, a logged-in user's Messenger boots with a signed JWT (valid 8 hours) carrying `user_id`, `email`, `name` and `created_at`. Intercom treats the email as verified, and the connector's `{{email}}` carries it to the bridge.

**What protects the bridge**
- POSTs need the correct bearer token (compared in constant time).
- Secrets are in AWS Secrets Manager and in `.env` on the server, never in code or git; `data/` and `.env` are ignored.
- `/oauth/*` is localhost only.
- The server's port is reachable only from CloudFront.
- Case details need an email match with the case contact. Set `CASE_INFO_REQUIRE_EMAIL_MATCH=false` to switch it off (not recommended). Case comments returned are public ones only. Lookups only run `SELECT`.
- A refusal for a wrong email looks identical to "case not found".

**What does not protect it (by design).**
- **Writes have no ownership check.** Anyone who can reach the Procedure can ask the agent to change any Case by number, and any Status text is accepted. The agent is told to touch one Case; that is an instruction, not a block.
- Case numbers with no contact email (for example a case created without a contact) can never be read through `/case/info`, because nothing can match.
- The completion message is posted into the conversation the request came from; the bridge does not check that the conversation belongs to the requester beyond the ID Fin supplied.

If this goes beyond a PoC, add an ownership check to the write path (the requester's email must match the Case's contact) and a Salesforce login restricted to read-only access on the fields you are willing to expose.

---

## 12. Repository map

| File | What it does |
|---|---|
| `bridge.py` | HTTP server (IPv4 and IPv6): `/health`, `/oauth/*`, `POST /case/direct`, `/case/recipe`, `/case/info`, `/case/status`. Bearer check, background job per request, completion message, optional webhook. |
| `meshmesh.py` | MeshMesh OAuth with PKCE, the MCP calls, `DIRECT_PROMPT` and `RECIPE_PROMPT`, and `run_agent` (start, poll, parse the `RESULT:` line). |
| `jobs.py` | The job registry: `jobs.json` with state, requester, conversation, message and timestamps; lookups by request ID, case number and conversation. |
| `salesforce.py` | Read-only Salesforce client: sign-in from `SF_AUTH_URL`, field metadata, plain-word field matching, the email check, comments, history, emails. |
| `intercom.py` | The completion message wording and the Intercom reply call. |
| `recipe.md` | The case-management recipe published to MeshMesh. |
| `setup_recipe.py` | Creates or updates the recipe in MeshMesh from `recipe.md`. |
| `config.py` | Reads `.env`; the JSON-lines event log. |
| `deploy.env` | Non-secret settings added to the server's `.env` at deploy time (the sender admin ID). |
| `scripts/deploy-aws.sh` | Packages the code, uploads it to S3, and refreshes the server through Systems Manager. |
| `scripts/add-sf-auth-secret.sh` | Copies your Salesforce CLI login into the AWS secret (you run it yourself). |
| `scripts/add-intercom-secret.sh` | Copies the Intercom token and admin ID into the AWS secret (you run it yourself). |
| `tests/test_status_and_info.py` | Offline tests (no network, no Salesforce). |
| `.env.example` | Settings template. |
| `docs/` | This guide. |

Written at run time and not committed: `.env`, `data/meshmesh-oauth.json`, `data/recipe.json` (the recipe ID), `data/jobs.json`, `data/events.log`.

**Event log** (`data/events.log`, one JSON object per line): `case_request`, `agent_started`, `agent_status` (the agent's progress messages), `case_done` (way, status, message), `intercom_notify` (`sent (200)`, `failed (...)` or `skipped: ...`), `case_info` and `case_info_failed`, `case_status`, and `webhook` or `webhook_failed` when a `callback_url` was sent.

---

## 13. Configuration reference

`.env` (on the server it is generated from Secrets Manager and `deploy.env`):

| Variable | Default | Meaning |
|---|---|---|
| `FIN_BEARER_TOKEN` | none (required) | The bearer token Fin's connectors send. The bridge refuses to start without it. |
| `MESHMESH_CONNECTION_ID` | none (required) | The MeshMesh connection of the Salesforce org (the `id` from `list_connections`). It must belong to the MeshMesh account the bridge is signed in with. |
| `PORT` | `8788` | Listening port. Changing it changes the OAuth redirect URL, so register again. |
| `MESHMESH_MCP_URL` | `https://gateway.meshmesh.io/mcp` | The MCP endpoint. |
| `POLL_SECONDS` | `6` | Status poll interval. |
| `MAX_RUN_MINUTES` | `10` | Longest a job may run. |
| `SF_AUTH_URL` | none | The Salesforce CLI's `sfdxAuthUrl` (`force://...`) for read-only lookups. Without it `/case/info` answers that Salesforce is not configured. |
| `SF_ACCESS_TOKEN`, `SF_INSTANCE_URL` | none | A ready access token instead of `SF_AUTH_URL` (testing only; it expires). |
| `CASE_INFO_REQUIRE_EMAIL_MATCH` | `true` | Require the requester's email to match the case contact. |
| `INTERCOM_ACCESS_TOKEN` | none | Intercom API token for the completion message. |
| `INTERCOM_ADMIN_ID` | none | An admin the token may act as. |
| `INTERCOM_SENDER_ADMIN_ID` | the admin ID above | The admin the message is posted as. Use the workspace's "Fin" admin. |
| `INTERCOM_REPLY_TYPE` | `comment` | `comment` is customer-visible, `note` is internal only. |
| `INTERCOM_API_BASE` | `https://api.intercom.io` | API base URL. |

`/health` reports `case_info_ready` (Salesforce lookups configured) and `notify_ready` (completion messages configured).

---

## 14. Setup and deployment

**Prerequisites:** Python 3.10 or newer (3.11 on the server); a MeshMesh workspace with the Salesforce org connected (MeshMesh Studio); an Intercom workspace with Fin, Procedures and Data connectors; an AWS account (for hosting) or `cloudflared` (for a local test).

### 14.1 Run locally
1. Copy `.env.example` to `.env`; set `FIN_BEARER_TOKEN` and `MESHMESH_CONNECTION_ID`.
2. `python bridge.py`. `GET /health` answers `{"ok": true, "meshmesh_authorised": false, ...}`.
3. Open `http://localhost:8788/oauth/start` and click Allow, signed in to the MeshMesh account that owns the connection. `meshmesh_authorised` becomes `true`.
4. `python setup_recipe.py` (recipe way only).
5. For Fin to reach it, expose it (`cloudflared tunnel --no-autoupdate --protocol http2 --url http://localhost:8788`) and put the address in the connectors. A quick tunnel address changes on every restart.

On macOS with a Python.org install, run with `SSL_CERT_FILE=/etc/ssl/cert.pem` if you see certificate errors.

### 14.2 Host on AWS
One-time setup (an admin with the right AWS role does these; names are examples):
1. **Secret.** Create `fin-case-bridge/env` in Secrets Manager with `FIN_BEARER_TOKEN`, `MESHMESH_CONNECTION_ID`, `PORT`.
2. **Bucket.** A private S3 bucket for the code package.
3. **Role.** An EC2 role with the Systems Manager managed policy plus read access to that bucket and that secret.
4. **Instance.** Amazon Linux 2023, `t3.micro`, the role attached, an encrypted disk, IMDSv2 required, and a security group allowing port 8788 only from the CloudFront prefix list (`com.amazonaws.global.cloudfront.origin-facing`). Bootstrap it with a user-data script that installs Python 3.11, fetches the package, writes `.env` from the secret and enables the `systemd` unit.
5. **Fixed IP and address.** Attach an Elastic IP; create a CloudFront distribution whose origin is the instance's public DNS name on HTTP 8788 (origin timeout 60 seconds, HTTPS only for viewers, caching disabled, all headers forwarded).
6. **MeshMesh sign-in.** Run the local steps 2 to 3 above on a workstation, then copy `data/meshmesh-oauth.json` to `/opt/fin-case-bridge/data/` on the server (through a short-lived private S3 object; delete it afterwards and delete the local copy) and run `python setup_recipe.py` on the server.
7. **Optional features.** Run `scripts/add-sf-auth-secret.sh <org alias>` for case lookups and `scripts/add-intercom-secret.sh` for completion messages (each in a normal terminal, because they handle tokens).

**Every deployment:**
```bash
export DEPLOY_BUCKET=<your bucket> INSTANCE_ID=<your instance id> AWS_PROFILE=<profile> AWS_REGION=<region>
scripts/deploy-aws.sh
```
The script packages the working tree (without `data/`, `.env`, `tests/`), uploads it, and through Systems Manager unpacks it on the instance, rewrites `.env` from Secrets Manager plus `deploy.env`, restarts the service and prints `/health`.

---

## 15. Testing

**Offline** (no network, no Salesforce): `python3 -m unittest discover -s tests`. The 16 tests cover the job registry and restart behaviour, request lookup by ID, case number and conversation, plain-word and label field matching, the email check (a wrong or missing email returns no data), injection attempts, the `SELECT`-only guarantee, public-comments-only, the `sfdxAuthUrl` parser, the completion message wording and the exact call made to Intercom.

**On its own, without Fin** (a real request; use a throwaway case):
```bash
H='Authorization: Bearer <token>'; C='Content-Type: application/json'; U=https://<address>
curl -s -X POST $U/case/direct -H "$H" -H "$C" -d '{"action":"comment","case_number":"1044","comment":"test (internal note)","is_public":false,"conversation_id":"0"}'
# 202 with a request_id; about a minute later:
curl -s -X POST $U/case/info -H "$H" -H "$C" -d '{"request_id":"<id>"}'
curl -s -X POST $U/case/info -H "$H" -H "$C" -d '{"case_number":"1045","requestor_email":"<contact email>","fields":"owner, priority"}'
```

**In the Messenger** (new chat on the page with `?topic=cases`, logged in as the test user):

| Step | Expect |
|---|---|
| `Add a comment to case 00001044: testing the completion message.` | One message with a request ID |
| `What is the priority of case 1045?` (right away) | The priority, while the first request is still running |
| `Who is it assigned to?` / `Any updates?` | The owner / the latest public updates |
| `What is the status of my request?` | The result message, or "still running", with no request ID asked |
| wait about a minute, type nothing | "Your request to add a comment to case 00001044 has been completed. …" as Fin, with no "joined the conversation" line |
| `Add a comment to case 00001044: second request.` | A new request ID |

Check the result in Salesforce and in `data/events.log` (`case_request`, `agent_status`, `case_done`, `intercom_notify`, `case_info`).

---

## 16. Operations and troubleshooting

On the server, read the log through Systems Manager: `grep case_ /opt/fin-case-bridge/data/events.log | tail`, and `journalctl -u fin-case-bridge`.

| Symptom | Likely cause | Fix |
|---|---|---|
| Fin says it could not start the request and the bridge log shows no `case_request` | A required connector input the Procedure does not supply (for example `callback_url`), or the connector points at a wrong or old address | Make the input optional or supply it; check the connector URL and token; run the connector's live test |
| Connector test returns 401 | Token missing, wrong or no `Bearer ` prefix | Re-check the saved credential |
| `/health` shows `meshmesh_authorised: false` | No MeshMesh sign-in yet, or the tokens were lost | Redo the sign-in (14.2 step 6) |
| Job fails with "Connection not found or you do not have access" | `MESHMESH_CONNECTION_ID` belongs to a different MeshMesh account than the one signed in | Sign in with the account that owns the connection; check with `list_connections` |
| Job fails with "Sandbox not available - please try again" | MeshMesh is busy (seen when two requests start at the same moment) | Send the request again; the bridge does not retry |
| Result `The recipe is not created yet` | `data/recipe.json` is missing | Run `python setup_recipe.py` (recipe way only) |
| Agent reports "org isn't attached" and the change fails | The agent used `sf data update record`, which the sandbox blocks | The prompt and recipe say to use `sf api request rest`; keep that |
| `/case/info` says "Salesforce is not configured" | `SF_AUTH_URL` missing | Run `scripts/add-sf-auth-secret.sh`, then redeploy |
| `/case/info` says "SF_AUTH_URL must start with force://" | The secret holds a masked value (the Salesforce CLI prints `[REDACTED]` for the auth URL unless `SF_TEMP_SHOW_SECRETS=true`; the script sets it) | Re-run the script in the macOS Terminal; it refuses placeholder values |
| `/case/info` says "I could not find case N under your email address" | The signed-in email does not match the case contact, or the case has no contact email | Use a case whose contact is that email, or fix the contact |
| `notify_ready: false`, no completion message | Intercom token or admin ID missing | Run `scripts/add-intercom-secret.sh`, then redeploy |
| `intercom_notify` logs `failed (401)` or `failed (404)` | Token lacks access, or the conversation ID is wrong or deleted | Check the token's scopes and the `conversation_id` field in the connector body |
| The completion message shows a person's name and "X joined the conversation" | It was sent as a human admin | Set `INTERCOM_SENDER_ADMIN_ID` to the workspace's Fin admin and redeploy |
| Fin adds "Let me look into that for you." or "Anything else I can help you with?" | Fin's own default lines (section 6.4) | Procedure guidance forbids them; if they persist, a workspace Guidance rule or the Fin Agent API are the next steps |
| Result takes much longer than a minute | MeshMesh is busy, or the agent is retrying a failing command | Watch `agent_status` lines; a job stops after 10 minutes |
| A request shows `failed` with "The bridge restarted" | The service restarted while it ran | Send it again; deploy between requests |
| Case greeting does not appear | The URL does not contain `topic=cases`, or the case workflow is not first in the list | Open the page with `?topic=cases` after login; check the order in Deploy, Fin Messenger |

---

## 17. Limits and what is not verified

- **Single instance.** Jobs run in threads; `jobs.json` is a flat file. A restart closes running jobs as failed, and there is no retry or queue. Use a database and a worker queue before running more than one instance.
- **No retry.** If MeshMesh is busy or the connection is not ready, the job fails with the error text.
- **Result is pushed once.** If the completion message cannot be posted, it is only logged; the customer can still ask for the status. The optional webhook has no fallback either.
- **Write ownership.** See section 11: any caller of the Procedure can change any Case by number.
- **Fin's own wording.** Opening and closing lines such as "Let me look into that for you." and "Anything else I can help you with?" come from Fin, and the instruction and guidance written to suppress them are not guaranteed to work. Because the completion message arrives about a minute later, a closing line can appear before it. The bot name on the message is Fin only because it is posted as the workspace's Fin admin.
- **Lookups depend on one login.** Reading cases uses one Salesforce login; what it can read bounds what customers can ask for. `FinConversationId` and similar Fin fields on the Case are readable too.
- **Agent-written wording.** Result sentences follow the prompt and recipe but are not generated by code.
- **Not verified:** a Wait for reply loop that keeps answering indefinitely (it was observed across several consecutive questions, not for 7 days); the greeting workflow on every page that drops the `topic=cases` parameter; behaviour with many simultaneous requests.
- **Tested:** both ways for comment, update and close against a throwaway Case (`00001044`) in a Developer Edition org; case lookups, request status by conversation and the completion message through the Fin Messenger on AWS; the 16 offline tests.
