# Fin Case Bridge: Technical Guide

How a customer chatting with Intercom Fin can ask for any data change on an existing Salesforce Case in their own words, ask about any detail of a case, and be told when a request has finished. Every change is made by a MeshMesh agent; case details are read by Fin straight from Salesforce. This guide describes the system as it is built and tested today.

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

A customer on the Salesforce Experience site types something like *"Set the product of case 1044 to GC3040 and mark SLA violation as Yes"*. A Fin Procedure collects the case number and the request, calls the **Case Bridge**, and the bridge starts a **MeshMesh agent** that makes the change in the Salesforce org. The customer is **not blocked while it runs**: Fin answers other questions about cases straight from Salesforce, and when the job finishes the bridge posts the result into the same conversation as Fin: *"Your request on case 00001044 has been completed. Case 00001044 has been updated: Product from (empty) to 'GC3040', SLA Violation from (empty) to 'Yes'."*

**What a customer can do**

| Need | How it is served |
|---|---|
| Any data change on one Case: any standard or custom field, a comment, close or reopen | A MeshMesh agent makes the change (`POST /case/direct` or `/case/recipe` on the bridge) |
| Ask about any detail of a case (status, priority, owner, dates, contact, account, any custom field, latest public updates) | Fin's **Case info** connector reads Salesforce directly (no bridge) |
| Ask how their request is going | Fin's **Case request status** connector, answered by the bridge from its job record, no request ID needed |
| Learn that a request has finished | The bridge posts into the Fin conversation when the job ends |

**Two ways, one engine.** Both change endpoints run a MeshMesh agent on the connected org. They differ only in what the agent is given:

| Way | The agent gets |
|---|---|
| **Direct** | a plain prompt, no recipe |
| **Recipe** | the same task, with the case-management **recipe** (a stored runbook) attached |

**Deliberately minimal.** There is no policy file, duplicate check, ownership check or approval step on changes: whatever the customer asks for on a Case is what the agent is asked to do, limited to that one Case. On the read side, Salesforce returns a case only when the customer's email matches the case contact (section 11). The bridge is about 600 lines of Python using only the standard library.

This is a separate project from the Fin to MeshMesh *configuration* bridge (`fin-meshmesh-poc`). The two share nothing in code and can run side by side.

---

## 2. Architecture

```mermaid
flowchart LR
  C["Customer"] -->|"chat"| S["Experience site<br/>Messenger with signed JWT"]
  S --> F["Intercom Fin<br/>Case Assistant procedure<br/>4 data connectors"]
  F -->|"POST /case/direct, /case/recipe, /case/status<br/>Bearer token"| B
  F -->|"Case info: GET query API<br/>Salesforce OAuth token"| SF
  subgraph BR["Case Bridge (Python, port 8788)"]
    B["bridge.py<br/>HTTP server"] --> J["case_job thread<br/>meshmesh.py"]
    B --> R[("jobs.json<br/>job registry")]
    J --> R
    J --> N["intercom.py<br/>completion message"]
    J --> L[("events.log")]
  end
  J -->|"MCP over HTTPS<br/>OAuth with PKCE"| M["MeshMesh agent"]
  M -->|"its own connection"| SF[("Salesforce org")]
  N -->|"REST reply as Fin"| F
  J -.->|"optional webhook<br/>if callback_url is sent"| F
```

| Hop | Mechanism | Authentication |
|---|---|---|
| Customer to site | Intercom Messenger on the Case page | Signed JWT with the user's identity (section 11) |
| Fin to bridge | Intercom **Data connectors**, HTTP POST with JSON | `Authorization: Bearer <FIN_BEARER_TOKEN>` |
| Fin to Salesforce (case details) | Intercom **Data connector**, HTTP GET to the REST query API | The Intercom OAuth token "Salesforce - Production - 00DgL00000ZnN5mUAF" (scope `api refresh_token`), refreshed by Intercom |
| Bridge to MeshMesh | MeshMesh MCP server `https://gateway.meshmesh.io/mcp` (JSON-RPC over HTTPS) | OAuth 2.0 with PKCE, one-time browser consent, tokens refresh automatically |
| MeshMesh to Salesforce | A MeshMesh **connection** to the org, made once by an admin | Salesforce OAuth, the connecting user's permissions |
| Bridge to Fin (completion message) | Intercom REST API, `POST /conversations/{id}/reply` | Intercom access token, posted as the workspace's Fin admin |
| Bridge to Fin (optional webhook) | Fin Procedure **Wait for webhook** URL in `callback_url` | The URL itself is the secret |

The bridge itself never talks to Salesforce: it has no Salesforce credentials. Changes go through the MeshMesh agent; reads go from Fin to Salesforce directly.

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
  SVC -->|"HTTPS"| IC["Intercom API"]
```

| Piece | Choice and why |
|---|---|
| Compute | One small EC2 instance. The bridge keeps its sign-in tokens, job record and log in a local `data/` folder and runs jobs in threads, so it needs a single instance with a disk that survives restarts. |
| Address | A CloudFront distribution gives a fixed HTTPS address with a managed certificate and no domain. The origin is the instance's public DNS name on port 8788, plain HTTP, response timeout 60 seconds, caching disabled, all headers (including `Authorization`) forwarded. |
| Network | The security group allows port 8788 only from the CloudFront origin-facing prefix list. The bearer token is still required. An Elastic IP keeps the origin address stable across stops and starts. |
| Process | A `systemd` unit runs `python3.11 bridge.py` as an unprivileged user with `Restart=always`. |
| Secrets | `fin-case-bridge/env` in Secrets Manager holds `FIN_BEARER_TOKEN`, `MESHMESH_CONNECTION_ID`, `PORT`, `INTERCOM_ACCESS_TOKEN`, `INTERCOM_ADMIN_ID`. `scripts/deploy-aws.sh` rewrites `.env` from it on every deploy. Non-secret settings live in the repo's `deploy.env`. |
| Access | Management is through AWS Systems Manager (no SSH, no open management port). The instance role can read the code bucket and that one secret. |
| Sign-in | The MeshMesh sign-in is localhost-only. It is done once: sign in on a workstation (the OAuth redirect is `http://localhost:8788/...`), then move `meshmesh-oauth.json` to the server's `data/` folder. Refresh tokens are single use, so never keep two copies in use. |
| Automatic stops | The account's **Cloud Custodian** policy can stop the instance (seen once overnight: "User initiated shutdown" by CloudCustodian). The bridge is down until the instance is started again. Ask the AWS account owners for an exemption for this instance. |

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
  C->>F: "Set the product of case 1044 to GC3040"
  F->>B: POST /case/direct {case_number, request, conversation_id}
  B->>B: save job (state running)
  B-->>F: 202 {accepted, request_id}
  F->>C: "Your request ID is case_ab12cd34. You can ask about the case or the request any time."
  B->>M: start_agent (plain prompt, or recipe attached), mode build
  loop every 6 seconds
    B->>M: get_agent_status
  end
  M->>S: read the field list, look up the Case, change it, verify
  M-->>B: "... RESULT: SUCCEEDED - Case 00001044 has been updated: Product from ..."
  B->>B: save job (state succeeded) and log case_done
  B->>F: POST /conversations/{id}/reply as Fin
  F->>C: "Your request on case 00001044 has been completed. ..."
```

1. **Fin collects** the case number and what the customer wants, in their own words, then calls the connector for the chosen way with `request` set to those words. The body also carries the Intercom `conversation_id`.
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

A job that was `running` when the bridge stopped can never finish, so on start-up it is closed as `failed` with a "please send it again" message. The file keeps the 500 newest jobs. Each job stores the request ID, way, action, case number, requester email, conversation ID, the first 300 characters of the request, the result message and timestamps.

---

## 5. The two ways: direct and recipe

| | Direct (`POST /case/direct`) | Recipe (`POST /case/recipe`) |
|---|---|---|
| Prompt | `DIRECT_PROMPT` in `meshmesh.py`: the task, the rules, the write method and the result sentence forms, all inline | `RECIPE_PROMPT`: "Follow the attached recipe 'Manage a Salesforce Case'" plus the task |
| Recipe attached | No | Yes, via `referenceIds` (the ID saved in `data/recipe.json`) |
| Where the rules live | In the prompt, in code | In `recipe.md`, stored in MeshMesh |
| Change the behaviour by | Editing `DIRECT_PROMPT` and redeploying | Editing `recipe.md`, redeploying, and running `setup_recipe.py` on the server (updates the stored recipe in place) |
| Answer to Fin | `202`, result later | `202`, result later |
| Result format | Same sentences | Same sentences |

The two ways exist so they can be compared on identical requests. In the Procedure the customer picks the recipe way by saying so ("use the recipe"); otherwise the direct way is used. A later change in the same chat always uses the direct way.

---

## 6. Not blocking the customer: status, case details and the completion message

**The problem.** A job takes 40 to 60 seconds. If the Fin Procedure sat at a *Wait for webhook* step for that time, the conversation was effectively parked: Intercom's documentation does not say what the customer can do during that wait, and a community answer quoting Intercom support says the composer is disabled. Fin has no "run in the background" mode.

**The design.** The Procedure starts the job, replies with the request ID, and then uses **Wait for reply** (the customer can write at any time) instead of waiting for the webhook. Everything after that is pull-based and fast, plus one push when the job ends:

```mermaid
flowchart TD
  A["Fin starts the job<br/>POST /case/direct with request"] --> B["Fin: request ID message"]
  B --> W["Wait for reply<br/>conversation stays open"]
  W -->|"customer asks about a case"| I["Case info connector<br/>GET Salesforce query API"]
  W -->|"customer asks how the request is going"| T["Case request status connector<br/>POST /case/status"]
  W -->|"customer asks for another change"| A
  I --> R["Fin shows the answer"]
  T --> R
  R --> W
  J["Job finishes in the bridge"] --> P["Bridge posts the result<br/>into the conversation as Fin"]
```

### 6.1 Case details straight from Salesforce

The **Case info** connector calls Salesforce's REST query API directly, with one query that returns the whole case for the signed-in customer:

```sql
SELECT FIELDS(ALL), Owner.Name, Contact.Name, Account.Name,
  (SELECT CommentBody, CreatedDate, CreatedBy.Name FROM CaseComments
   WHERE IsPublished = true ORDER BY CreatedDate DESC LIMIT 3)
FROM Case
WHERE (ContactEmail = '{{email}}' OR Contact.Email = '{{email}}' OR SuppliedEmail = '{{email}}')
  AND (CaseNumber = '{{case_number}}')
LIMIT 1
```

- `FIELDS(ALL)` returns every standard and custom field, so new custom fields need no change. In this org that is 48 values, including `Product__c`, `SLAViolation__c`, `PotentialLiability__c`, `EngineeringReqNumber__c` and the four `finai__` fields. `FIELDS(ALL)` requires a `LIMIT` of at most 200; `LIMIT 1` satisfies it.
- Only **public** case comments are returned, newest three.
- The email clause sits outside the case-number parentheses, so text typed into the case number cannot widen the result beyond the customer's own cases. A wrong email returns 0 records.
- The case number must be the 8-digit, zero-padded form (`1045` becomes `00001045`); Fin pads it, as its connector prompt says.
- Fin receives API names for custom fields (for example `Product__c`) and its prompt tells it to say them in plain words.

### 6.2 Request status without an ID

Each job stores the conversation it came from. The **Case request status** connector sends the `conversation_id`; `POST /case/status` returns the latest job for that conversation, so the customer never has to quote a request ID. A request ID, when given, wins; a request is never reported to a different requester's email.

### 6.3 The completion message (`intercom.py`)

When a job ends the bridge posts into the conversation:

> Your request on case 00001044 has been completed. Case 00001044 has been updated: Product from (empty) to 'GC3040', SLA Violation from (empty) to 'Yes'.
> (Request ID: case_ab12cd34)

or "…could not be completed. *reason*". A request sent in the older form (`action` = comment, close or update) reads "Your request to add a comment to / close / update case …". Details:
- It uses the Intercom reply API, as a customer-visible `comment`, from the workspace's own **Fin admin** (`INTERCOM_SENDER_ADMIN_ID`). Posting as a human teammate would show that person's name and an "X joined the conversation" notice; posting as the Fin admin shows as Fin and records as a plain comment with no assignment.
- If the conversation was closed, Intercom reopens it and may email the customer.
- It is skipped (and logged) when the token or the conversation ID is missing. It never raises, so a failure to notify cannot break a job.
- The log line is `intercom_notify` with `sent (200)`, `failed (<status>)` or `skipped: ...`.

### 6.4 Procedure behaviour to know

- Fin's own habits can add lines the bridge did not write, such as an opening "Let me look into that for you." and a closing "Anything else I can help you with?". These come from Fin, not from the Procedure steps. The Procedure forbids them in its instructions and in its procedure-level guidance, but a model can still add them. Because the completion message arrives about a minute later, a closing question from Fin can appear **before** it.
- The "keep answering until done" behaviour is written as one Wait for reply step followed by one instruction (a Procedure cannot branch inside a branch). A new change request in the same chat is treated as a new request.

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
- The task has `case_number` and usually `request`, the customer's own words. The older form, `action` (comment, close, update) with `comment`, `is_public`, `status`, `priority`, `subject`, `description` or `fields`, still works.
- To understand a request, read the Case field list (labels, API names, types, picklist values) with `sf sobject describe -s Case --json` and map the customer's words to fields by label or API name, standard or custom (for example "product" is `Product__c`).
- Do what the request asks on that Case only: update any standard or custom field, add a comment (private unless the customer asks for a visible one), close or reopen it.
- A picklist value must be one of the active values; otherwise change nothing and fail, listing the valid values. A field that does not exist, or an unclear request, also fails with nothing changed. A request that only asks for information is answered and nothing is changed.
- Find the Case by `CaseNumber`, digits zero-padded to 8. Never delete anything, never create or change any other record (a comment on this Case is the only new record allowed), never change metadata or settings.
- **Write with `sf api request rest`** (POST for a comment, PATCH for a Case change, body from a file). `sf data update record` is blocked in MeshMesh's sandbox with an "org isn't attached" error, so both the prompt and the recipe say not to use it.
- Note the current values first and verify afterwards.

**The result sentence** states the old and the new value, using field **labels**, with the case number as 8 digits:

| Situation | Sentence |
|---|---|
| one field | `Case 00001044 status has been updated from 'Working' to 'New'.` |
| several fields, including custom ones | `Case 00001044 has been updated: Product from (empty) to 'GC5060', SLA Violation from (empty) to 'Yes'.` |
| already the requested value | `Case 00001044 already has status 'New'; nothing was changed.` |
| close | `Case 00001044 has been closed: status updated from 'Working' to 'Closed'.` plus ` A private closing comment was added.` |
| comment | `A private comment has been added to case 00001044.` (or `public`) |
| invalid picklist value | `RESULT: FAILED`, for example "'GC9999' is not a valid Product value for Case 00001044 (valid values: GC1020, GC1040, …), so nothing was changed." |
| case not found | `RESULT: FAILED` with the reason |

These sentences are produced by the agent following instructions, not by code, so exact wording can vary slightly.

**The recipe** (`recipe.md`) follows MeshMesh's recipe layout (Overview, Prerequisites, Steps, Rules). Its steps are: read the task, find the org alias with `sf org list --json`, look up the Case, work out what to change from the field list, do the task with the REST form, verify, report. `setup_recipe.py` creates it once (`reference_create`, kind `recipe`) and updates it afterwards (`reference_write_files`).

---

## 9. API reference

All `POST` endpoints need `Authorization: Bearer <FIN_BEARER_TOKEN>` and a JSON body. Anything else answers `401 {"ok": false, "message": "unauthorised"}`.

| Endpoint | Purpose | Answer |
|---|---|---|
| `GET /health` | Liveness and readiness | `{ok, meshmesh_authorised, recipe_ready, notify_ready}` |
| `GET /oauth/start`, `/oauth/callback` | MeshMesh sign-in | Localhost only (`403` otherwise) |
| `POST /case/direct` | Start a change, plain prompt | `202 {accepted, request_id, message}` |
| `POST /case/recipe` | Start a change, recipe attached | `202 {accepted, request_id, message}` |
| `POST /case/status` | Report on a request | `{ok, request_id, status, action, case_number, request, message, started_at, finished_at}`, or `{ok: false, status: "unknown", message: "I could not find that request."}` |

**Fields of `/case/direct` and `/case/recipe`:** `case_number`, `request` (the customer's own words), `conversation_id` (for the completion message and request lookup), and optionally `requestor_email` (ties the job to a requester), `callback_url` (webhook), and the older-form fields `action`, `comment`, `is_public`, `status`, `priority`, `subject`, `description`, `fields`.

**Fields of `/case/status`:** `request_id`, `conversation_id`, `case_number`, `requestor_email`. Lookup order: the request ID if given; otherwise the latest request from the conversation; otherwise the latest request for the case number.

**Optional webhook** (only if `callback_url` was sent), flat string fields:
```json
{"request_id": "case_ab12cd34", "status": "succeeded", "message": "Case 00001044 status has been updated from 'Working' to 'New'.", "action": "update", "case_number": "1044"}
```

---

## 10. Fin configuration

### 10.1 Data connectors

| Connector | Call | Authentication | Purpose |
|---|---|---|---|
| `Case action - direct (Case Bridge PoC)` | `POST https://<address>/case/direct` | MeshMesh PoC Bridge (bearer) | any data change on one Case, plain prompt |
| `Case action - recipe (Case Bridge PoC)` | `POST https://<address>/case/recipe` | MeshMesh PoC Bridge (bearer) | the same, with the recipe; only when the customer asks for it |
| `Case request status (Case Bridge PoC)` | `POST https://<address>/case/status` | MeshMesh PoC Bridge (bearer) | how the latest request in the conversation is going |
| `Case info (Case Bridge PoC)` | `GET https://<my-domain>.my.salesforce.com/services/data/v68.0/query?q=<query in 6.1>` | Salesforce - Production - 00DgL00000ZnN5mUAF (OAuth) | any detail of a case, read-only |

**Action connectors.** Inputs (text): `request` (**required**; the customer's request in their own words, including field names and new values), `case_number` (required), and optional `action`, `comment`, `is_public`, `status`, `priority`, `subject`, `description`, `callback_url`. Body:
```json
{"action":"{{action}}","case_number":"{{case_number}}","request":"{{request}}","comment":"{{comment}}","is_public":"{{is_public}}","status":"{{status}}","priority":"{{priority}}","subject":"{{subject}}","description":"{{description}}","callback_url":"{{callback_url}}","conversation_id":"{{conversation.id}}"}
```
A required input that the Procedure does not supply stops Fin from calling the connector at all: when `callback_url` was still required, Fin reported a technical problem and the bridge log showed no request. Keep every input except `request` and `case_number` optional.

**Case request status connector.** Input: optional `request_id` (only if the customer quotes one) and the customer's email from their email attribute. Body:
```json
{"request_id":"{{request_id}}","conversation_id":"{{conversation.id}}","requestor_email":"{{email}}"}
```
Its Fin prompt: call it straight away for "how is my request going" or "what happened to it", never ask for a request ID, report the status and message as returned.

**Case info connector.** Inputs: `case_number` (required, 8 digits) and the customer's email (from their email attribute, never asked). No body. Its Fin prompt: answer any question about a case only from the returned record, never invent values, translate field names into plain words, and say the case was not found under the customer's email when there is no record.

To publish a connector change Intercom needs a passing live test. For the action connectors use a private comment on a throwaway case; for Case info use a case whose contact email is the test email.

### 10.2 Procedure `Case Assistant (Case Bridge PoC)`
Channel **Web**; audience **Fin PoC tester**. Trigger: the customer wants to change data on one existing support case, identified by case number: any standard or custom field, a comment, closing or reopening. The steps:

1. **No message at this point.** If the customer has not given a request, one short question: "Which case and what would you like to do?"
2. **Collect only the case number and what they want, in their own words.** At most one short question if either is missing; no confirmation and no fixed list of options.
3. **Choose the connector:** the recipe connector if the customer says to use the recipe; otherwise the direct connector.
4. **Call it** with `request` set to the customer's words and `case_number`; `action` and the other inputs only when obvious. Send **one** message: the request ID from the response, and that they can ask about the case or the request any time.
5. **Wait for reply** (7 days).
6. **Handle each reply:** "how is my request going" goes to **Case request status**; a question about a case goes to **Case info** with the 8-digit case number; a new change goes back to step 3. Show only values returned and never invent any.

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
  Q["Case info: GET query<br/>case_number + customer email"] --> T{"Salesforce OAuth token valid?"}
  T -->|"no"| X1["Intercom refreshes the token<br/>or the call fails"]
  T -->|"yes"| E{"Case with that number AND<br/>contact email = customer email?"}
  E -->|"no"| X2["0 records<br/>Fin: not found under your email"]
  E -->|"yes"| D["1 record: all fields,<br/>owner, contact, account,<br/>latest public comments"]
```

**What Intercom and Fin know.** On a page where the `intercomMessenger` component is present, a logged-in user's Messenger boots with a signed JWT (valid 8 hours) carrying `user_id`, `email`, `name` and `created_at`. Intercom treats the email as verified, and the connectors' `{{email}}` carries it.

**What protects the bridge**
- POSTs need the correct bearer token (compared in constant time).
- Secrets are in AWS Secrets Manager and in `.env` on the server, never in code or git; `data/` and `.env` are ignored.
- `/oauth/*` is localhost only.
- The server's port is reachable only from CloudFront.
- The bridge holds no Salesforce credentials.

**What protects case details**
- Salesforce returns a case only when its contact email (or supplied email) matches the signed-in customer's verified email. A wrong email returns no record, the same as an unknown case number, so case numbers cannot be probed.
- Only public case comments are returned.
- The query runs with the permissions of the user behind the Intercom Salesforce token, so that user's field access bounds what can be read.

**What does not protect it (by design).**
- **Changes have no ownership check.** Anyone who can reach the Procedure can ask the agent to change any field on any Case by number, including Owner and Fin's own sync fields (`finai__...`). The agent is told to touch one Case and never delete; those are instructions, not blocks.
- Cases with no contact email can be changed but never read through Case info, because nothing can match.
- All returned fields reach Fin, including internal ones such as `IsEscalated` or record IDs. Use the connector's "Hide fields from Fin" setting for any field that should not be shown.

If this goes beyond a PoC, add an ownership check to the change path (the requester's email must match the Case's contact) and use a Salesforce user for Case info that can read only the fields you are willing to expose.

---

## 12. Repository map

| File | What it does |
|---|---|
| `bridge.py` | HTTP server (IPv4 and IPv6): `/health`, `/oauth/*`, `POST /case/direct`, `/case/recipe`, `/case/status`. Bearer check, background job per request, completion message, optional webhook. |
| `meshmesh.py` | MeshMesh OAuth with PKCE, the MCP calls, `DIRECT_PROMPT` and `RECIPE_PROMPT`, and `run_agent` (start, poll, parse the `RESULT:` line). |
| `jobs.py` | The job registry: `jobs.json` with state, requester, conversation, request text, message and timestamps; lookups by request ID, case number and conversation. |
| `intercom.py` | The completion message wording and the Intercom reply call. |
| `recipe.md` | The case-management recipe published to MeshMesh. |
| `setup_recipe.py` | Creates or updates the recipe in MeshMesh from `recipe.md`. |
| `config.py` | Reads `.env`; the JSON-lines event log. |
| `deploy.env` | Non-secret settings added to the server's `.env` at deploy time (the sender admin ID). |
| `scripts/deploy-aws.sh` | Packages the code, uploads it to S3, and refreshes the server through Systems Manager. |
| `scripts/add-intercom-secret.sh` | Copies the Intercom token and admin ID into the AWS secret (you run it yourself). |
| `tests/test_status_and_info.py` | Offline tests (no network). |
| `.env.example` | Settings template. |
| `docs/` | This guide. |

Written at run time and not committed: `.env`, `data/meshmesh-oauth.json`, `data/recipe.json` (the recipe ID), `data/jobs.json`, `data/events.log`.

**Event log** (`data/events.log`, one JSON object per line): `case_request`, `agent_started`, `agent_status` (the agent's progress messages), `case_done` (way, status, message), `intercom_notify` (`sent (200)`, `failed (...)` or `skipped: ...`), `case_status`, and `webhook` or `webhook_failed` when a `callback_url` was sent. Case-detail lookups do not appear here, because they go from Fin to Salesforce directly.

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
| `INTERCOM_ACCESS_TOKEN` | none | Intercom API token for the completion message. |
| `INTERCOM_ADMIN_ID` | none | An admin the token may act as. |
| `INTERCOM_SENDER_ADMIN_ID` | the admin ID above | The admin the message is posted as. Use the workspace's "Fin" admin. |
| `INTERCOM_REPLY_TYPE` | `comment` | `comment` is customer-visible, `note` is internal only. |
| `INTERCOM_API_BASE` | `https://api.intercom.io` | API base URL. |

`/health` reports `notify_ready` (completion messages configured).

---

## 14. Setup and deployment

**Prerequisites:** Python 3.10 or newer (3.11 on the server); a MeshMesh workspace with the Salesforce org connected (MeshMesh Studio); an Intercom workspace with Fin, Procedures and Data connectors, and a Salesforce OAuth authentication token for the org (for Case info); an AWS account (for hosting) or `cloudflared` (for a local test).

### 14.1 Run locally
1. Copy `.env.example` to `.env`; set `FIN_BEARER_TOKEN` and `MESHMESH_CONNECTION_ID`.
2. `python bridge.py`. `GET /health` answers `{"ok": true, "meshmesh_authorised": false, ...}`.
3. Open `http://localhost:8788/oauth/start` and click Allow, signed in to the MeshMesh account that owns the connection. `meshmesh_authorised` becomes `true`.
4. `python setup_recipe.py` (recipe way only).
5. For Fin to reach it, expose it (`cloudflared tunnel --no-autoupdate --protocol http2 --url http://localhost:8788`) and put the address in the bridge connectors. A quick tunnel address changes on every restart.

On macOS with a Python.org install, run with `SSL_CERT_FILE=/etc/ssl/cert.pem` if you see certificate errors.

### 14.2 Host on AWS
One-time setup (an admin with the right AWS role does these; names are examples):
1. **Secret.** Create `fin-case-bridge/env` in Secrets Manager with `FIN_BEARER_TOKEN`, `MESHMESH_CONNECTION_ID`, `PORT`.
2. **Bucket.** A private S3 bucket for the code package.
3. **Role.** An EC2 role with the Systems Manager managed policy plus read access to that bucket and that secret.
4. **Instance.** Amazon Linux 2023, `t3.micro`, the role attached, an encrypted disk, IMDSv2 required, and a security group allowing port 8788 only from the CloudFront prefix list (`com.amazonaws.global.cloudfront.origin-facing`). Bootstrap it with a user-data script that installs Python 3.11, fetches the package, writes `.env` from the secret and enables the `systemd` unit.
5. **Fixed IP and address.** Attach an Elastic IP; create a CloudFront distribution whose origin is the instance's public DNS name on HTTP 8788 (origin timeout 60 seconds, HTTPS only for viewers, caching disabled, all headers forwarded).
6. **MeshMesh sign-in.** Run the local steps 2 to 3 above on a workstation, then copy `data/meshmesh-oauth.json` to `/opt/fin-case-bridge/data/` on the server (through a short-lived private S3 object; delete it afterwards and delete the local copy) and run `python setup_recipe.py` on the server.
7. **Completion messages.** Run `scripts/add-intercom-secret.sh` in a normal terminal (it handles a token).
8. **Exemption.** Ask the AWS account owners to exempt the instance from automatic stop policies (Cloud Custodian).

**Every deployment:**
```bash
export DEPLOY_BUCKET=<your bucket> INSTANCE_ID=<your instance id> AWS_PROFILE=<profile> AWS_REGION=<region>
scripts/deploy-aws.sh
```
The script packages the working tree (without `data/`, `.env`, `tests/`), uploads it, and through Systems Manager unpacks it on the instance, rewrites `.env` from Secrets Manager plus `deploy.env`, restarts the service and prints `/health`. It does not delete files that were removed from the repo; remove those on the server by hand. After changing `recipe.md`, also run `setup_recipe.py` on the server.

---

## 15. Testing

**Offline** (no network): `python3 -m unittest discover -s tests`. The 9 tests cover the job registry and restart behaviour, request lookup by ID, case number and conversation, the request text kept on a job, the generic prompt and the `request` field reaching the agent's task, the completion message wording (generic and older form) and the exact call made to Intercom.

**On its own, without Fin** (a real request; use a throwaway case):
```bash
H='Authorization: Bearer <token>'; C='Content-Type: application/json'; U=https://<address>
curl -s -X POST $U/case/direct -H "$H" -H "$C" -d '{"case_number":"00001044","request":"Set the product to GC5060 and mark SLA violation as Yes","conversation_id":"test-1"}'
# 202 with a request_id; about a minute later:
curl -s -X POST $U/case/status -H "$H" -H "$C" -d '{"conversation_id":"test-1"}'
```

**Results seen on AWS** (throwaway case 00001044, restored afterwards):

| Request | Result |
|---|---|
| "Set the product to GC5060 and mark SLA violation as Yes" | only those two custom fields changed, old and new values reported |
| "Change the product to GC9999" | refused, nothing changed, valid values listed |
| Recipe way: "Set the engineering req number to ENG-42 and the priority to High" | both changed |
| Older form `action=comment` | still works |

**Case info live tests in Fin:** case 00001045 with its contact's email returns 1 record (owner, contact, account, status, priority, all custom fields); the same case with another email returns 0 records.

**In the Messenger** (new chat on the page with `?topic=cases`, logged in as the test user):

| Step | Expect |
|---|---|
| `Set the product of case 00001044 to GC3040 and potential liability to Yes` | One message with a request ID |
| `What is the SLA violation and product of case 1045?` (right away) | The values from Salesforce, while the first request is still running |
| `Who is case 1045 assigned to?` | The owner |
| `What happened to my request?` | The result, or "still running", with no request ID asked |
| wait about a minute | "Your request on case 00001044 has been completed. …" as Fin, with old and new values |
| `Add a private comment to case 00001044: test` | A new request ID |

Check changes in Salesforce and in `data/events.log` (`case_request`, `agent_status`, `case_done`, `intercom_notify`, `case_status`).

---

## 16. Operations and troubleshooting

On the server, read the log through Systems Manager: `grep case_ /opt/fin-case-bridge/data/events.log | tail`, and `journalctl -u fin-case-bridge`.

| Symptom | Likely cause | Fix |
|---|---|---|
| Fin says it could not start the request and the bridge log shows no `case_request` | A required connector input the Procedure does not supply, or the connector points at a wrong address | Keep only `request` and `case_number` required; check the connector URL and token; run its live test |
| The bridge does not answer at all; CloudFront returns errors | The instance was stopped (for example by Cloud Custodian) | Start the instance (`aws ec2 start-instances`); the Elastic IP keeps the address; ask for an exemption |
| Connector test returns 401 | Token missing, wrong or no `Bearer ` prefix | Re-check the saved credential |
| `/health` shows `meshmesh_authorised: false` | No MeshMesh sign-in yet, or the tokens were lost | Redo the sign-in (14.2 step 6) |
| Job fails with "Connection not found or you do not have access" | `MESHMESH_CONNECTION_ID` belongs to a different MeshMesh account than the one signed in | Sign in with the account that owns the connection; check with `list_connections` |
| Job fails with "Sandbox not available - please try again" | MeshMesh is busy (seen when two requests start at the same moment) | Send the request again; the bridge does not retry |
| Job fails listing valid values | The customer asked for a picklist value that does not exist | Expected; the customer picks one of the listed values |
| Result `The recipe is not created yet` | `data/recipe.json` is missing | Run `python setup_recipe.py` (recipe way only) |
| Agent reports "org isn't attached" and the change fails | The agent used `sf data update record`, which the sandbox blocks | The prompt and recipe say to use `sf api request rest`; keep that |
| Case info answers "not found under your email" | The signed-in email does not match the case contact, the case has no contact email, or the case number was not padded to 8 digits | Use a case whose contact is that email; check the connector prompt pads the number |
| Case info call fails with 401 | The Intercom Salesforce token has expired or was revoked | Reauthenticate the token in Intercom (Settings, Authentication tokens) |
| Case info is attached to the wrong org | The connector uses a token for another org | Use the token whose org ID matches the org in the query URL |
| `notify_ready: false`, no completion message | Intercom token or admin ID missing | Run `scripts/add-intercom-secret.sh`, then redeploy |
| `intercom_notify` logs `failed (401)` or `failed (404)` | Token lacks access, or the conversation ID is wrong or deleted | Check the token's scopes and the `conversation_id` field in the connector body |
| The completion message shows a person's name and "X joined the conversation" | It was sent as a human admin | Set `INTERCOM_SENDER_ADMIN_ID` to the workspace's Fin admin and redeploy |
| Fin adds "Let me look into that for you." or "Anything else I can help you with?" | Fin's own default lines (section 6.4) | Procedure guidance forbids them; if they persist, a workspace Guidance rule or the Fin Agent API are the next steps |
| A request shows `failed` with "The bridge restarted" | The service restarted while it ran | Send it again; deploy between requests |
| Case greeting does not appear | The URL does not contain `topic=cases`, or the case workflow is not first in the list | Open the page with `?topic=cases` after login; check the order in Deploy, Fin Messenger |

---

## 17. Limits and what is not verified

- **Single instance.** Jobs run in threads; `jobs.json` is a flat file. A restart closes running jobs as failed, and there is no retry or queue. Use a database and a worker queue before running more than one instance.
- **No retry.** If MeshMesh is busy or the connection is not ready, the job fails with the error text.
- **Automatic stops.** The account's stop policy can take the bridge down until someone starts the instance.
- **Result is pushed once.** If the completion message cannot be posted, it is only logged; the customer can still ask for the status. The optional webhook has no fallback either.
- **Change ownership.** See section 11: any caller of the Procedure can change any field on any Case by number.
- **Agent understanding.** Which fields change depends on the agent mapping the customer's words to fields; it reports old and new values every time, and fails rather than guessing on unknown fields or values.
- **Fin's own wording.** Opening and closing lines such as "Let me look into that for you." and "Anything else I can help you with?" come from Fin, and the instructions written to suppress them are not guaranteed to work. The bot name on the completion message is Fin only because it is posted as the workspace's Fin admin.
- **Case info depends on one Salesforce user** (the one behind the Intercom token); its access bounds what customers can read. All returned fields reach Fin unless hidden in the connector.
- **Not verified:** a Wait for reply loop that keeps answering for 7 days (observed across several consecutive questions); behaviour with many simultaneous requests; the greeting workflow on every page that drops the `topic=cases` parameter.
- **Tested:** generic changes on standard and custom fields, an invalid picklist value, the recipe way, the older request form, request status by conversation, the completion message, and Case info against Salesforce (right and wrong email), on AWS and through the Fin Messenger, against throwaway cases in a Developer Edition org; the 9 offline tests.
