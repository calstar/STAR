# STARProject MCP server

STARProject exposes everything a person can do in the web app as [MCP](https://modelcontextprotocol.io)
tools, so an agent (Claude Code, Claude Desktop, anything that speaks MCP) can read and change
tasks, projects, subteams, users, blockers, activity, settings, admins, the program board and
finance **as you**, with your permissions and the same audit trail the UI leaves.

- **Endpoint:** `https://project.starberkeley.org/api/mcp` (dev: `http://localhost:3000/api/mcp`)
- **Transport:** Streamable HTTP, stateless, JSON responses. `POST` carries JSON-RPC; `GET`/`DELETE`
  are accepted and answered per the spec (no sessions, so nothing to resume or delete).
- **Auth:** `Authorization: Bearer sp_…` — a personal access token with the `starproject` scope.
  No cookie. Clients that cannot send a header (claude.ai connectors) get the same kind of token
  through OAuth; see [claude.ai connectors (OAuth)](#claudeai-connectors-oauth).

STARProject issues the tokens for **both** of STAR's MCP servers: this one, and the design-tools
server on the apps box (`https://mcp.starberkeley.org/mcp`, `design-mcp/README.md`). A token's
**scopes** say which it opens -- `starproject`, `design`, or both -- and are fixed when it is minted.
A token minted before scopes existed opens this server only, as it always did.

## Getting a token

In the app: **Settings → API tokens**, tick what the token is for (STAR Project, Design tools),
then **New token**. The token is shown once; copy it. Revoke it from the same list whenever you
like (a revoked token gets `401` immediately here, and within a minute on the design server,
which caches each answer for that long).

Locally, without a browser:

```bash
export DATABASE_URL="postgresql://starproject:starproject@localhost:5432/starproject?schema=public"
node scripts/mcp-token.mjs you@berkeley.edu "laptop"                     # prints sp_…, starproject scope
node scripts/mcp-token.mjs you@berkeley.edu "laptop" starproject,design  # both servers
```

Tokens are stored hashed (SHA-256); the row keeps a short prefix, a name, its scopes, created /
last-used / revoked timestamps. Deleting a user deletes their tokens. Minting is only possible from the
browser session, never through MCP, so a leaked token cannot create a successor for itself;
revoking (`revoke_api_token`) is available either way.

**Lifecycle.** A token never expires on its own; it ends when you revoke it. `lastUsedAt` is
refreshed as the token is used (at most once a minute, to spare the database), so a token you
don't recognise in the list can be judged by when it was last used. To rotate: mint the new one (`create_api_token` or Settings → API
tokens), move your clients over, then `revoke_api_token` the old one -- revocation is immediate,
and revoking the token a session is using ends that session on its next request. There is no
"re-show" of a token; a lost token is a revoke-and-mint.

## Connecting a client

**Claude Code**

```bash
claude mcp add --transport http starproject https://project.starberkeley.org/api/mcp \
  --header "Authorization: Bearer sp_…"
```

**Claude Desktop** (and any client that only speaks stdio) — via `mcp-remote`, in
`claude_desktop_config.json` (macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`,
Windows: `%APPDATA%\Claude\claude_desktop_config.json`); restart Claude Desktop after saving:

```json
{
  "mcpServers": {
    "starproject": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://project.starberkeley.org/api/mcp",
               "--header", "Authorization: Bearer sp_…"]
    }
  }
}
```

**Smoke test from a shell** (a real MCP client, in the repo):

```bash
node scripts/mcp-smoke.mjs https://project.starberkeley.org/api/mcp "$TOKEN" list
node scripts/mcp-smoke.mjs https://project.starberkeley.org/api/mcp "$TOKEN" call whoami
node scripts/mcp-smoke.mjs https://project.starberkeley.org/api/mcp "$TOKEN" call create_task \
  '{"projectId":"…","title":"Order fittings","priority":"high"}'
node scripts/mcp-smoke.mjs https://project.starberkeley.org/api/mcp "$TOKEN" resources
node scripts/mcp-smoke.mjs https://project.starberkeley.org/api/mcp "$TOKEN" read starproject://tasks/12
```

**Raw JSON-RPC with curl** -- the transport is stateless, so a single `POST` is a complete
exchange; no `initialize` handshake is needed. The `Accept` header must offer both media types
or the server refuses the request with `406`:

```bash
curl -s https://project.starberkeley.org/api/mcp \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

Swap the body for `{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"whoami","arguments":{}}}`
to call a tool, or `{"jsonrpc":"2.0","id":1,"method":"resources/read","params":{"uri":"starproject://me"}}`
to read a resource.

Without a token the endpoint answers `401` with `WWW-Authenticate: Bearer realm="starproject-mcp"`;
a live token without the `starproject` scope answers `401` with reason `scope`.

## claude.ai connectors (OAuth)

A claude.ai custom connector takes only a URL, with no header, so STARProject is also an OAuth 2.1
authorization server for **both** MCP servers (`src/lib/oauth.ts`). In claude.ai: **Settings →
Connectors → Add custom connector**, and paste one URL, leaving the OAuth fields blank:

| Connector | URL |
|---|---|
| STAR design tools | `https://mcp.starberkeley.org/mcp` |
| STAR Project | `https://project.starberkeley.org/api/mcp` |

**Connect** opens the STAR login, then a consent page that names the server, the account and where
the access goes. **The STAR login decides whose token it is**, not the account claude.ai is signed in
with: a claude.ai on a personal Gmail connects as whichever @berkeley.edu account signs in here.

The flow, for reference:

1. The server answers the first call with `401` and
   `WWW-Authenticate: Bearer …, resource_metadata="…/.well-known/oauth-protected-resource/…"` (RFC 9728),
   which names `https://project.starberkeley.org` as the authorization server.
2. The client reads `/.well-known/oauth-authorization-server` (RFC 8414) and registers itself at
   `/oauth/register` (RFC 7591). Registration is open, so only allowlisted redirect URIs are
   accepted: claude.ai's and claude.com's `/api/mcp/auth_callback`, and loopback addresses (Claude
   Code, Claude Desktop, `mcp-remote`). `OAUTH_EXTRA_REDIRECT_URIS` (comma-separated, exact) adds more.
3. The browser goes to `/oauth/authorize`, which is cookie-gated like every page. PKCE (S256) is
   required, and the `resource` the client names picks the one scope (`design` or `starproject`).
   Allow issues a one-time code (hashed, 5 minutes).
4. The client trades it at `/oauth/token` for an ordinary `sp_…` token with that one scope, named
   "<client> (connector)". It lists and revokes under Settings → API tokens like any other, does not
   expire on its own, and has no refresh token. Using a code twice revokes the token it got.

Public paths on the EC2 Caddy: the two `.well-known` documents, `/oauth/register` and `/oauth/token`
(`deploy/caddy/tests/check_gate_order.py` lists exactly these). `/oauth/authorize` stays gated.
`DESIGN_MCP_RESOURCE` overrides the design server's URL (default `https://mcp.starberkeley.org/mcp`);
the issuer and this server's resource come from `APP_BASE_URL`.

## Token checks for the design server (`/api/mcp/verify`)

The design-tools MCP holds no tokens. For each token it has not seen in the last minute it asks
this app, over the public internet (the apps box is not on the EC2 compose network):

```
POST /api/mcp/verify          X-Internal-Secret: $DESIGN_MCP_VERIFY_SECRET
{"token": "sp_…", "scope": "design"}
→ 200 {"email", "name", "tokenId"}    401 {"error": "unauthorized", "reason"}    403 bad secret
```

It lives under `/api/mcp` because that prefix already bypasses the cookie gate and has `X-Auth-*`
stripped; the shared secret is what admits the caller, and an unset secret refuses everyone. A
successful check counts as a use of the token (`lastUsedAt`). `reason` is one of `malformed`,
`unknown`, `revoked`, `scope`.

## Running locally

The MCP endpoint is part of the Next app, so `npm run dev` serves it at
`http://localhost:3000/api/mcp` (set `PORT` to move it). It needs `DATABASE_URL`; the
`DEV_AUTH_*` fallbacks are for the browser UI and are never consulted on this path.

```bash
cd starproject
export DATABASE_URL="postgresql://starproject:starproject@localhost:5432/starproject?schema=public"
TOKEN=$(node scripts/mcp-token.mjs you@berkeley.edu "laptop")   # mints straight into the DB
npm run dev &
node scripts/mcp-smoke.mjs http://localhost:3000/api/mcp "$TOKEN" list
node scripts/mcp-smoke.mjs http://localhost:3000/api/mcp "$TOKEN" call whoami
node scripts/mcp-smoke.mjs http://localhost:3000/api/mcp "$TOKEN" resources
node scripts/mcp-smoke.mjs http://localhost:3000/api/mcp "$TOKEN" read starproject://projects
```

- `scripts/mcp-token.mjs <email> [name] [scopes]` upserts the user and mints a token in the same format
  `src/lib/apiTokens.ts` uses (`sp_` + 32 random bytes, stored as SHA-256), printing it once.
- `scripts/mcp-smoke.mjs <url> <token> list | call <tool> [json] | resources | read <uri>` is a
  real MCP client; its exit code is 1 when a tool call returns `isError`, so it works in
  shell checks.
- Admin-only tools answer `Forbidden: admins only` unless the token's owner is in
  `src/lib/admins.ts` (or added under Workspace setup → Admins); your dev identity usually
  isn't, so expect that refusal locally for the ops tools.
- The unit tests (`npm test`) cover the pure helpers only; nothing in them needs a database or
  a running server.

### Test suites

- `npm test` includes `src/mcp/server.test.ts`: an in-memory MCP client lists the registry and checks
  every tool has a description and behaviour hints, names are unique, reads are read-only,
  destructive tools say so, admin-gated tools say "admin", and no tool can mint a token.
  No database is touched.
- `npm run mcp:e2e` (`scripts/mcp-e2e.mjs`) is the live smoke test: with `MCP_URL` and `MCP_TOKEN`
  set it drives a real client through 401/405, whoami, projects, two `[mcp-e2e]` tasks (create,
  read by number, update, clear, dates), blockers (add, duplicate, cycle, list, remove), the
  `tasks/{number}` resource, move-to-done auto-archive, activity, settings round trip, the program
  board, and admin gating. It deletes its tasks with an admin token; a non-admin token can only
  archive them, and the script prints their ids. Exit code 1 on any failed check.

```bash
MCP_URL=http://localhost:3100/api/mcp MCP_TOKEN=$(node scripts/mcp-token.mjs you@berkeley.edu e2e) npm run mcp:e2e
```

- `npm run mcp:outreach-e2e` (`scripts/mcp-outreach-e2e.mjs`) does the same for the outreach CRM:
  with an admin's `MCP_TOKEN` it calls every outreach tool on an `[mcp-e2e]` org, deal, person, list,
  template and campaign (stage and follow-up rules, merge and Gmail link, ScaleFunder import and its
  idempotency, perks, validation errors), then deletes them and checks nothing is left. With
  `MCP_MEMBER_TOKEN` (a non-admin's) it also checks every read and a write are refused. The
  registry test requires every `*outreach*` / `*sponsor*` tool to be in its admin-only list.

```bash
MCP_URL=http://localhost:3100/api/mcp MCP_TOKEN=$(node scripts/mcp-token.mjs you@berkeley.edu e2e) \
  MCP_MEMBER_TOKEN=$(node scripts/mcp-token.mjs someone@berkeley.edu e2e) npm run mcp:outreach-e2e
```

## How it works

```
client ──Bearer──▶ Caddy (handle /api/mcp*, strips X-Auth-*) ──▶ src/app/api/mcp/route.ts
                                                                   │ authenticateBearer (src/lib/apiTokens.ts)
                                                                   │ runAsIdentity (src/lib/auth.ts)
                                                                   ▼
                                                 McpServer (src/mcp/server.ts) → src/mcp/tools/*.ts
                                                                   │ each tool calls the real server action
                                                                   ▼
                                                 src/lib/actions/* → Prisma, Activity log, emails, revalidate
```

- The server runs **inside the Next app** as a route handler. That is deliberate: the server
  actions use `headers()`, `revalidatePath` and `after()`, which only work in a Next request, and
  calling the real actions is what guarantees parity with the UI (same validation, same Activity
  rows, same assignment emails).
- `getCurrentUser()` checks an `AsyncLocalStorage` identity first; the route sets it from the
  token. Headers a client sends are never consulted on this path (Caddy also strips them).
- Each request builds a fresh `McpServer` and a stateless transport; registration is cheap and
  nothing touches the database until a tool runs.

## Security

- **Tokens are hashed.** Only the SHA-256 of a token is stored (`ApiToken.tokenHash`), with an
  8-character prefix for display. A database read cannot recover a token; neither can the app
  after the one time it shows it.
- **Revocation is immediate.** Every request looks the token up; a revoked (or deleted) token
  gets `401` on its very next call, with no cache to wait out.
- **The token is the only identity on this path.** Caddy routes `/api/mcp*` around the
  `forward_auth` gate and strips any `X-Auth-*` headers the client sent, and `getCurrentUser()`
  checks the token identity before it reads headers at all. A client cannot name someone else by
  adding a header.
- **A token acts as its owner.** Every tool and resource runs as the user who minted it, with
  that user's permissions: the same flat model as the UI (everyone reads and edits everything),
  the same `Activity` rows, the same assignment emails. Treat a token like a password to your
  account.
- **Admins-only tools say so** in their description and refuse with `Forbidden: admins only`
  for anyone else; the gate is `src/lib/admins.ts`, the same one the UI's destructive actions
  use. The ops tools (`run_email_batch`, `run_deadline_scan`, `run_digest`, `list_email_queue`,
  `list_notification_log`) are all admin-gated.
- **Rotate with `create_api_token` / `revoke_api_token`** (or Settings → API tokens). Mint the
  replacement first, then revoke the old one; `list_api_tokens` shows last-used times so a
  stray token is easy to spot.

## Conventions for tool modules

A module is `(server: McpServer) => void` in `src/mcp/tools/<area>.ts`, listed in
`src/mcp/tools/index.ts`. Use `defineTool` from `_shared.ts`:

```ts
defineTool(server, "archive_task", {
  description: "Hide a task from active lists (or bring it back).",
  inputSchema: { taskId: z.string().min(1), archived: z.boolean().default(true) },
  annotations: IDEMPOTENT_WRITE,
}, async ({ taskId, archived }) => {
  await archiveTask(taskId, archived);          // the real server action
  return prisma.task.findUnique({ where: { id: taskId } });
});
```

- **Mutations call the existing server action** in `src/lib/actions/*`. Never re-implement a write.
  `toFormData({...})` builds the `FormData` those actions take; it omits `undefined` keys (the
  actions treat presence as "set this"), sends `null` as `""` (how the UI clears a field) and joins
  arrays with commas (`assigneeIds`).
- **Reads mirror the page they stand in for** (cite it in a comment) and reuse the pure helpers in
  `src/lib/*` (`toRowData`, `groupByStatus`, `toGanttTasks`, `pathOf`, `displayNameOf`,
  `listFinanceRows`, `getFinanceDetail`, `getProgramCards`, …).
- Reuse zod schemas and enums from `src/lib/validation.ts` and `src/lib/finance/schema.ts`.
- Names are `snake_case` verbs on nouns. Descriptions say "admins only" when the action is gated.
  Annotations are one of `READ`, `WRITE`, `IDEMPOTENT_WRITE`, `DESTRUCTIVE`.
- Handlers return plain data; `defineTool` serialises it and turns any thrown error (including
  `ZodError`) into an `isError` result with a readable message.
- Dates go out as ISO strings; task dates go in as `YYYY-MM-DD`.

## Tools

**Admins or PVPs:** every reimbursement tool (from `list_reimbursements` through
`get_worker_status`, drafts included) refuses anyone who is neither an admin nor a PVP
before it runs (`guardedDefine` in `src/mcp/tools/_shared.ts`); the notes below still
apply on top (a reimbursement goes straight to CalLink under its filer's own connected CalLink
account; there is no approval step in STARProject). **Purchase requests** are
open to every member, as the page is (any member lists, reads and makes one, and cancels
their own); `approve_`/`reject_purchase_request` refuse anyone who is not a PVP
(`src/lib/pvp.ts`), admins included. The web pages are unchanged.
The Finance tab's tools (`get_finance_overview`, accounts, planned income) are
admins only, as the tab is; the budget-line tools are open to every member, as
Subteams → Budget is.

| Tool | Does | Notes |
|---|---|---|
| `whoami` | The token's user and admin flag | read |
| `health` | DB round-trip and counts | read |
| `list_api_tokens` | Your tokens with their scopes (never the secret) | read |
| `revoke_api_token` | Revoke one of your tokens | destructive |
| `list_tasks` | The /tasks list with its filters (status, project + subprojects, subteam, assignee, mine, archived, search, due range, overdue, blocked); `{ total, tasks }`, paged. `archived` defaults to active, or all when status includes done. A PCB board's row carries `pcb` (current stage, stages) and is overdue when its current stage is | read |
| `get_task` | One task by `taskId` or `number`: fields, assignees, creator, blockers both ways, project path, activity log, and `pcb` (stages) on a PCB board | read |
| `board` | A project's (with subtree) or subteam's open tasks grouped by status, plus those done in the last 30 days in `done` (most recently completed first), sorted like the Board view | read |
| `gantt` | A project's or subteam's timeline rows (`toGanttTasks`): dated open (not done) tasks with dependencies | read |
| `my_tasks` | The home page's "My tasks": active tasks assigned to you, soonest due first | read |
| `create_task` | New task in a project: title, description, priority, assignees, subteam, dates, points (admins only); returns it with its `#number` | write; logs created + assigned, emails assignees |
| `update_task` | Edit any subset of fields; `null` clears priority / subteam / dates / description / blockedNote / points; `points` is admins only; `assigneeIds` replaces the set. On a PCB board `assigneeIds`, and `dueDate` once a stage is dated, are refused: the stages set them | idempotent; done ⇄ archived follows the UI |
| `set_task_dates` | Start and due together (the Gantt drag); a PCB board with dated stages must keep its due date | idempotent |
| `set_pcb` | Make a task a PCB board: six stages (components, schematic, layout, review, solder, bringup), open, undated, unassigned; optional `altiumUrl` (null clears) | idempotent |
| `update_pcb_stage` | One stage's `dueDate` (null clears), `status` (open / done / skipped) and `assigneeIds` (replaces). Then the task's assignees become everyone on any stage and its due date the last unskipped stage's. Nothing cascades | idempotent; logs each change, emails new assignees |
| `shift_pcb_dates` | Move a whole board: its start and every stage date by `days` (the Gantt bar drag) | idempotent; one History row |
| `remove_pcb` | Stop tracking a task as a PCB board; its stages go, its assignees and due date stay | destructive |
| `move_task` | Kanban move: `status` plus `boardOrder`, or `afterTaskId` / `beforeTaskId` (midpoint of the neighbours on `boardProjectId`'s board -- that project and its subprojects, as the project page shows; default the task's own project); default end of column | idempotent |
| `archive_task` | Hide from active lists, or `archived=false` to restore | idempotent |
| `delete_task` | Permanent; returns `{deleted, number}` | destructive, admins only |
| `list_projects` | The project tree in `/projects` order: depth, path, own and rolled-up task counts | read; `includeArchived` |
| `get_project` | One project with ancestors, subprojects, counts, creator | read |
| `create_project` | New project, optionally under a parent | admins only; write |
| `update_project` | Rename, describe, recolour or move a project (omitted fields kept, `null` clears) | admins only; idempotent |
| `archive_project` | Hide a project and its subprojects from lists and pickers (or restore it) | admins only; idempotent |
| `delete_project` | Delete a project and its tasks | admins only; destructive |
| `get_program_board` | The homepage program board: tracked projects, systems, subteam phases, milestones | read |
| `get_project_program` | One project's phases, subteam phases, milestones, featured flag | read |
| `set_featured` | Track / untrack a top-level project on the homepage | admins only, idempotent |
| `set_phases` | Replace a project's phase list (`[]` = defaults) | admins only, idempotent |
| `set_subteam_phase` | Move a subteam to a phase (adds it to the card) | idempotent |
| `untrack_subteam` | Drop a subteam's row from a card | admins only, destructive |
| `add_milestone` | Add a dated milestone (program-wide or a subteam's) | write |
| `set_milestone_done` | Tick / untick a milestone | idempotent |
| `set_milestone_link` | Set or clear a milestone's http(s) link | idempotent |
| `delete_milestone` | Delete a milestone | destructive |
| `set_card_order` | Re-order the homepage cards (all featured top-level ids) | admins only, idempotent |
| `get_my_settings` | Your Settings page: name, theme, email prefs, digest kinds, followed projects/subteams (+ the followable ones and kind options) | read |
| `set_theme` | `light` or `dark` | idempotent; returns refreshed settings |
| `set_display_name` | Your shown name (≤60 chars; `""` clears to "First L.") | idempotent; returns refreshed settings |
| `set_email_pref` | One of `emailAssignments`, `emailDueSoon`, `emailOverdue` on/off | idempotent; returns refreshed settings |
| `set_digest_kind` | Include/exclude a `DIGEST_KINDS` key from your nightly digest | idempotent; kind validated by zod enum |
| `toggle_digest_project` | Follow/unfollow a project for the digest | toggle; returns `following` + settings |
| `toggle_digest_subteam` | Follow/unfollow a subteam for the digest | toggle; returns `following` + settings |
| `list_admins` | Effective admins, each marked `seed` or added, plus your `isAdmin` | read |
| `add_admin` | Grant admin to an email | admins only |
| `remove_admin` | Revoke admin (seed admins are tombstoned); refuses to remove the last admin | admins only; destructive |
| `run_email_batch` | Flush the assignment-email queue (what the 15-minute cron does) | admins only; no-op without `SES_FROM` |
| `run_deadline_scan` | Email overdue / due-soon assignees, once per (task, user, kind) | admins only; no-op without `SES_FROM` |
| `run_digest` | Send the nightly activity digest to followers | admins only; no-op without `SES_FROM` |
| `list_email_queue` | Unsent `EmailQueueItem`s: recipient, kind, task title, queued at | admins only; read |
| `list_notification_log` | Recent `NotifLog` rows (deadline emails sent), labelled with task and recipient | admins only; read |
| `add_blocker` | Mark a task blocked by another task in its project, optional note | write; rejects self, cross-project, duplicate, cycle |
| `remove_blocker` | Unlink a blocker edge | idempotent; `removed: false` when there was none |
| `list_bom` | A project's bill of materials: own lines plus every subproject's, in sections, with totals and each line's predicted cost and reimbursed state | read |
| `add_bom_items` | Add 1-100 lines to a project's BOM (money as text, "12.34") | write; a line that fails is reported, the rest go in; starting past Planned needs a PVP |
| `update_bom_item` | Change fields of one line, or move it to another project | write; each field logged on its own; leaving or returning to Planned needs a PVP |
| `delete_bom_item` | Remove a line | destructive; past Planned needs a PVP |
| `list_purchase_requests` | Purchase requests, newest first, optionally by status: who asked and when, who decided, each line as requested and as it is now | read |
| `get_purchase_request` | One request by PR number | read |
| `list_budget_lines` | This school year's budget lines by subteam: planned, left after approved requests, waiting on a PVP | read |
| `create_purchase_request` | Ask a PVP to approve buying BOM lines (Planned, not already requested), naming the subteam and its budget line it spends | write; the line must be that subteam's, this school year |
| `approve_purchase_request` | Approve a waiting request, all of it or the lines in `itemIds`; approved lines become Approved, the rest stay Planned | write; PVPs only |
| `reject_purchase_request` | Reject a waiting request with a reason; lines stay Planned | write; PVPs only |
| `cancel_purchase_request` | Withdraw a waiting request | write; its maker or a PVP |
| `bulk_decide_purchase_requests` | The page's Set status on several waiting requests by PR number: `approve` (every line), `reject` (one `reason`), `cancel`. Each goes through the single-request action; returns `{ done, failed }` | destructive; approve/reject PVPs only, cancel its maker or a PVP |
| `list_pvps` | The PVPs (purchase approvers), seed or added | read |
| `add_pvp` / `remove_pvp` | Change the PVP list | PVPs only; the last PVP can't be removed |
| `list_blockers` | By `taskId`: blocked-by and blocking lists; by `projectId`: every edge (the Gantt arrows) | read |
| `list_activity` | The audit log with the `/activity` filters (kind, actor, project) plus task and `since`/`until`, paged | read; each item has a `summary` line |
| `recent_activity` | The last N hours (default 24, max 168), the digest's view, optional project / subteam | read |
| `contribution_stats` | The counts behind `/activity/stats`: per actor, tasks completed / created / moved forward in `window` (`7d`, `30d` default, `all`; Berkeley days), with totals and the histogram buckets | read |
| `leaderboard` | The `/activity/leaderboard` ranking: each member's points (points on tasks completed in `window`, split evenly between non-admin assignees) beside completed / created / moved forward; admins never listed; `sort` (`points` default, `completed`, `created`, `forward`, `total`) and `dir`; `bySubteam: true` returns one ranking per subteam, as the page shows | read |
| `list_subteams` | Every subteam as `/subteams` lists them: id, name, colour, created, total `taskCount` and `activeTaskCount` | read |
| `get_subteam` | One subteam with its active tasks as `/subteams/{id}` shows them (number, status, priority, due, project with colour and path, assignees, blockers), in board order | read |
| `create_subteam` | New subteam: name, optional colour; returns it | admins only; write |
| `update_subteam` | Rename / recolour a subteam (omitted fields kept; a colour can be changed but not cleared, `color: null` is refused with a message) | admins only; idempotent |
| `delete_subteam` | Delete a subteam; its tasks keep existing with no subteam; returns `tasksDetached` | admins only; destructive |
| `list_users` | Everyone who has signed in (the assignee picker's team): id, email, name, displayName, isAdmin, createdAt, openTaskCount | read |
| `get_user` | One user by `userId` or `email` (exactly one): the same summary plus `assignedTaskCount`, `archivedTaskCount`, `tasksByStatus`. Never settings or tokens | read |
| `list_reimbursements` | Every reimbursement (STAR's and CalLink's), filtered by any of: `status`, `mine`, `review`, `search`, `person` (payee or submitter name), `vendor`, `minAmount`/`maxAmount` (dollars), `from`/`to` (Berkeley days), `schoolYear`, `source` (`callink`/`starproject`), `projectId`, `subteamId`; rows carry `projectLabel` and `subteamName`; `sort` newest/oldest/largest/smallest, `limit`; `withItems` adds line items. Returns `{ total, totalCents, rows }` (totals before `limit`) | read |
| `get_reimbursement` | One reimbursement by R-number: fields, items + receipts, timeline, `can`; PII and receipt links redacted unless you are the payee, the filer or an admin | read |
| `get_reimbursement_receipts` | A reimbursement's line items plus the receipt files: PDFs as embedded resources, images as images (`item` for one item; up to 20 MB per call). A CalLink receipt not yet held is downloaded for that call (callink-worker, up to 30 s wait) and kept; nothing is downloaded unless asked for | read; payee, filer and admins only |
| `get_payee_defaults` | What the New reimbursement form pre-fills for you (saved profile, else your newest CalLink request, else account) | read |
| `create_receipt_upload` | One-time upload links (`count`, 15 min) for receipt files: PUT the raw bytes (`curl -T receipt.pdf "<uploadUrl>"`, optional `&name=`) to `/api/mcp/uploads/<id>`, then name the `uploadId` in a receipt | write; only the minter can use an upload; deleted once filed |
| `file_reimbursement` | File a reimbursement like the form: the form's fields plus `receipts`, one per item, each an `uploadId` from `create_receipt_upload` or inline base64 (PDF/PNG/JPEG under 4 MB); goes straight into the CalLink queue, filed under your own connected CalLink account | write; same code path as `POST /api/finance/requests` |
| `draft_reimbursement` | Start a draft (D-number): any of the form's fields so far, plus `receipts` by item index; returns `problems`, what filing still needs | write; private to you |
| `update_reimbursement_draft` | Change a draft: fields given replace (payee merges, `items` replaces the list), `receipts` set by item index, `removeReceipts` | write |
| `list_reimbursement_drafts` / `get_reimbursement_draft` | Your drafts with their fields, receipts and `problems` | read |
| `file_reimbursement_draft` | File a ready draft exactly as `file_reimbursement` does, then delete it | write; refused while it has problems |
| `delete_reimbursement_draft` | Throw a draft away | destructive |
| `send_reimbursement` | Send one never sent (`pending_approval`/`awaiting_send`, from before filing went straight to CalLink): queue it, to be filed under your own CalLink | its filer, admins or PVPs; write |
| `reject_reimbursement` | Reject a pending or awaiting-send reimbursement with a reason (≤1000 chars) | admins or PVPs; destructive (final) |
| `retry_reimbursement` | Put a failed filing back in the CalLink queue, to be filed under your own CalLink | its filer, admins or PVPs; write |
| `cancel_reimbursement` | Cancel before it reaches CalLink: unsent, queued or failed | its filer, admins or PVPs; destructive (final) |
| `bulk_set_reimbursement_status` | The list's Set status on several by R-number: `send`, `retry`, `reject` (`note` required), `cancel`, with the same per-status rules as the single tools. Returns `{ done, failed }` | destructive (reject/cancel are final) |
| `resolve_needs_check` | Record whether a filing the worker could not confirm is on CalLink (`filed`); not filed becomes Filing failed, to retry | admins only; write |
| `get_callink_connection` | Your own CalLink connection: CalNet ID, state, when it runs out, how many of yours are queued for it. Connecting (passphrase + Duo) is only on the Reimbursements page, never over MCP | read |
| `disconnect_callink` | Disconnect your own CalLink; what you queued waits until you connect again | destructive |
| `get_worker_status` | The CalLink worker's last report and every member's CalLink connection (who, CalNet ID, state, expiry) | admins only; read |
| `tag_reimbursement` | Set the project and subteam a reimbursement counts under in the Finance tab's spending breakdown (left out stays, null clears) | write; admins or its filer |
| `get_finance_overview` | The Finance tab for a school year: CalLink SUMMARY and other accounts, hand-kept accounts, spending (paid/pending by month, subteam, project), planned income, every subteam's budget; cents | admins only; read |
| `create_finance_account` / `update_finance_account` | Add an account CalLink doesn't report (balance in dollars, may be negative); change one (left out stays; a CalLink account takes only its note) | admins only; write |
| `delete_finance_account` | Remove a hand-kept account; CalLink's can't be | admins only; destructive |
| `create_planned_income` / `update_planned_income` | Add expected income to a school year (source, dollars, optional `expectedOn`, `received`); change one (left out stays) | admins only; write |
| `set_income_received` | Tick or untick an income entry's received box | admins only; write |
| `delete_planned_income` | Remove an income entry | admins only; destructive |
| `get_subteam_budget` | A subteam's budget for a school year as Subteams → Budget shows it: lines with planned, approved and waiting; `years` to pick from | read |
| `create_budget_line` / `update_budget_line` | Add a line to a subteam's year (name, dollars, optional project); change one (left out stays, empty clears project or note) | write; any member |
| `delete_budget_line` | Remove a line | destructive; refused while a purchase request spends it |
| `get_outreach_dashboard` | The /outreach Today page: deals needing attention by urgency, season pipeline and committed dollars, campaign deadlines, recent touches | admins only; read |
| `list_sponsors` / `get_sponsor` | Sponsor deals (season, stage, needs-attention filters); one deal with its touch history and other seasons | admins only; read |
| `save_sponsor` | Create a deal (org by name or id, created if new) or change its fields; stage changes are noted | admins only; write |
| `save_outreach_org` | Create or edit an org: kind, website, and whether requests go by email or a web form (`formUrl`); links must be http(s) | admins only; write |
| `log_outreach_touch` | Record an email sent, reply, form submitted, call, meeting or note; on a deal it moves the stage and resets the follow-up; `threadUrl` must be http(s) | admins only; write |
| `delete_outreach_touch` / `delete_outreach_contacts` | Remove a mis-logged touch; delete people with their history | admins only; destructive |
| `schedule_sponsor_follow_up` | Remind in N days, or clear | admins only; idempotent |
| `add_sponsor_task` | The sponsor page's + Task: a "Correspondence - <org>" task in the board project you pass (`projectId`, optional `subteamId`), assigned to you; returns the open one there if it exists | admins only; write |
| `list_outreach_contacts` / `get_outreach_contact` | People by segment filter (paged); one person with gifts and history | admins only; read |
| `save_outreach_contact` / `tag_outreach_contacts` | Create or edit a person (phone normalized to +1…, `gradYear`, `bounced` / `doNotContact`); bulk add/remove tags | admins only; write |
| `list_outreach_lists` / `get_outreach_list_emails` / `save_outreach_list` | Saved mailing lists with live counts; the addresses a list or filter selects (with a BCC string) and its phone numbers (`phones`, email or not); save one. Filters include `hasPhone` and `gradYearMin`/`gradYearMax` | admins only |
| `list_outreach_templates` | Email templates with merge fields | admins only; read |
| `save_outreach_template` / `delete_outreach_template` | Write or remove a template | admins only |
| `log_outreach_touches` | Many touches in one transaction (Compose's Mark sent) | admins only; write |
| `delete_sponsor` / `delete_outreach_org` / `delete_outreach_list` | Remove a season's deal (and its touches) / an org with all its deals / a saved list | admins only; destructive |
| `set_outreach_perk_status` | Perk checklist: none / pending / sent | admins only; idempotent |
| `get_outreach_merge` | Render a template for a list, sponsors by stage, a deal or a person: subject, body, missing fields and a Gmail compose link per recipient. Sends nothing | admins only; read |
| `list_outreach_campaigns` / `get_outreach_campaign` / `save_outreach_campaign` / `delete_outreach_campaign` | Campaigns with totals; one with gifts and perk status; create or edit (`url` must be http(s)); delete (with its gifts) | admins only |
| `import_outreach_sheet` | Import TSV/CSV text (contacts, member list, ScaleFunder export, Current Sponsors sheet); `dryRun` (default) previews | admins only; write |

Modules append their tools here as they land.

## Resources

Read-only context a client can pull without calling a tool (`resources/list`,
`resources/templates/list`, `resources/read`). Every body is JSON (`application/json`).

| URI | Body |
|---|---|
| `starproject://projects` | The whole project tree in display order: `id`, `name`, `path` ("LE4 › Engine › Spark igniter"), `depth`, `parentId`, `color`, `archived`. Archived projects are included and flagged. |
| `starproject://tasks/{number}` | One task by its global `#number`: fields, project (with path), subteam, assignees (with `displayName`), and the tasks blocking it. An unknown number is a JSON-RPC error (`No task #N`). |
| `starproject://me` | The token's owner, the same object `whoami` returns. |

They live in `src/mcp/resources.ts`, registered from `createStarProjectServer` after the tool
modules.

## Deployment

Nothing new in `.env`: tokens live in the database. The `ApiToken` table arrives with the image's
startup `prisma migrate deploy`. The Caddy change (`handle /api/mcp*` on `project.*` in
`deploy/ec2/caddy/Caddyfile`) is picked up by Caddy's `--watch`; `deploy/caddy/tests/check_gate_order.py`
lists `/api/mcp` as public by design and still fails if the rest of the site stops gating first.
