---
name: linear
description: "How this project uses Linear: SRES team, SRES-N identifiers, linear_linear MCP tools, issue workflows, Antigravity conversation sync, side-panel issue display, and plan sync. Use when the user mentions Linear, SRES-N, starting work on an issue, posting on an issue, or changing issue status. Do not use to fix an issue end-to-end via /fix-linear-issue (fix-linear-issue), review a diff (code-review), author AGENTS.md (write-agents-docs), retro a conversation (agent-retro), or run housekeeping (health-audit)."
---

# Linear

Project facts and end-to-end Antigravity workflow for Linear. Git, tests, and unimplemented-hardware policy live in root `AGENTS.md`. Do not restate those.

## When

Use when the user mentions Linear, `SRES-N`, starting work on an issue, posting a plan/update/comment on an issue, or changing issue status. (When fixing an issue end-to-end, [../fix-linear-issue/SKILL.md](../fix-linear-issue/SKILL.md) orchestrates and composes this skill.)

Do not use to review a PR (`code-review`), author standalone plans/reviews (`write-plan`), write `AGENTS.md` (`write-agents-docs`), retro a conversation (`agent-retro`), or run housekeeping (`health-audit`).

## Project

| Item | Value |
|------|-------|
| Workspace | [linear.app/sres](https://linear.app/sres) |
| Team | **SRES** |
| Issue id | **`SRES-N`** (example: `SRES-5`) |
| Old prefix | `SRE-N` still resolves; normalize to `SRES-N` and write that |
| Issue URL | `https://linear.app/sres/issue/SRES-N` |

Statuses: `Backlog`, `Todo`, `In Progress`, `In Review`, `Done`, `Canceled`, `Duplicate`.

## Tools (`linear_linear` MCP)

Use the configured `linear_linear` MCP server tools (authenticate in Plugins Manager if prompted). Use the verified payloads below; only call `DescribeEntityTypes` if you need a field not listed. Linear attachments can 404; confirm PRs with `gh` / GitHub REST when needed.

| Tool | Use |
|------|-----|
| `RetrieveEntities` | Fetch issue by `{"type": "Issue", "id": "SRES-N"}` (or Linear URL). Use `selectByType.Issue` for description, comments, relations, branch name, documents, attachments, and UUID. |
| `ListIssues` / `SearchEntities` | Search or browse the SRES team queue. |
| `PostComment` | New top-level comment (`target: {"type": "Issue", "id": "<issue-uuid>"}`). Markdown, literal newlines. Supports collapsible `>>> Title` / `+++ Title` sections and GitHub `[!NOTE]` callouts. |
| `CreateDocument` / `UpdateDocument` / `ListDocuments` | Attach or update an implementation plan document under the issue (`parent: {"type": "Issue", "id": "SRES-N"}`). |
| `UpdateIssue` | Status (`state: {"name": "In Progress"}`), `links` (append-only), `issueRelations`, `labels`. Requires issue UUID. Do **not** overwrite `description` unless the user asked. |
| `PrepareFileUpload` + `CreateAttachmentFromUpload` | Upload visual evidence (e.g., PPU golden `.png` diffs or UI screenshots) to the issue's Resources. |

### Verified Payloads

- **`RetrieveEntities` (full issue in 1 call)**:

```json
{
  "entities": [{"type": "Issue", "id": "SRES-N"}],
  "selectByType": {
    "Issue": {
      "id": true, "identifier": true, "title": true, "url": true,
      "status": true, "priority": true, "labels": true, "gitBranchName": true,
      "description": true, "comments": true, "relations": true,
      "parentIssue": true, "subIssues": true, "documents": true,
      "attachments": true, "pullRequests": true
    }
  }
}
```

  `documents: true` lists attached plan docs, so a separate `ListDocuments` call is unnecessary unless `documents` is non-empty and you need full doc content.
- **`CreateDocument`**: `{"title": "Implementation Plan (SRES-N)", "parent": {"type": "Issue", "id": "SRES-N"}, "content": "..."}`
- **`UpdateDocument`**: `{"document": {"id": "<doc-uuid>"}, "content": [{"type": "replace", "value": "..."}]}`
- **`UpdateIssue`**: `{"issue": {"id": "<issue-uuid>"}, "state": {"name": "In Progress"}}`
- **`PostComment`**: `{"target": {"type": "Issue", "id": "<issue-uuid>"}, "body": "..."}`

## Issue Lifecycle Workflow

### 1. Starting Work on `SRES-N`

1. **Fetch full context**: Call `RetrieveEntities` once for `SRES-N` using the verified `selectByType.Issue` payload above; only fetch a `Document` / call `ListDocuments` if `documents` is non-empty and you need full doc content. Read comments oldest-first when reconstructing history.
2. **Rename & tag this conversation**: Run [scripts/tag_conversation.sh](./scripts/tag_conversation.sh) `SRES-N "<short issue title>"` directly (no need to read the script first) so the conversation is titled `[SRES-N] <short issue title>` and tagged `["linear", "SRES-N"]` for instant `Ctrl+K` / `Cmd+K` lookup in Antigravity. The `SessionStart` hook already sets `tags: ["linear", "SRES-N"]` on matching branches; this script also sets the display title.
3. **Issue link & optional Side Panel view**:
   - When drafting a plan or review, include `SRES-N` so `render_plan_html.py` links `https://linear.app/sres/issue/SRES-N` directly in the Explorer header (do not create a duplicate `<artifactDir>/SRES-N.md`).
   - Only create `<artifactDir>/SRES-N.md` (`UserFacing: true`, `RequestFeedback: false`) when summarizing/triaging an issue standalone without a plan, or open `https://linear.app/sres/issue/SRES-N` via the `browser` subagent when the user asks for the live Linear UI beside the chat.
4. **Branch & status**: Prefer the issue's `gitBranchName` when creating a work branch from `origin/main`. Set issue status to `In Progress` via `UpdateIssue` when starting implementation.

### 2. Syncing Plans to Linear (On Explicit Request Only)

Do not automatically attach plan documents to Linear during normal issue work. When the user explicitly asks to publish a plan to Linear:
- Attach or update `Implementation Plan (SRES-N)` via `CreateDocument` / `UpdateDocument` with `parent: {"type": "Issue", "id": "SRES-N"}`.
- Follow `.agents/skills/write-plan/SKILL.md` L0+L1 format: sync Markdown only (never HTML), convert `<details>` blocks to Linear `+++` collapsible syntax, and include the **Session Footer** below.

### 3. Syncing Progress & Completed Work to Linear

After implementing and verifying changes:
- Post a **new top-level** comment via `PostComment` summarizing what changed aligned with L1 steps (commits/files and any plan deviations), verification results (`./check-all.sh` / tests in a collapsible `+++ Verification` block), and any remaining follow-ups or caveats.
- If visual diffs or screenshots were produced (e.g., PPU `.png` output), upload them with `PrepareFileUpload` + `CreateAttachmentFromUpload` when helpful.
- Append a one-click handoff link via `UpdateIssue.links` when useful:
  - Title: `Continue SRES-N in Antigravity`
  - URL: `antigravity://open?prompt=Continue%20work%20on%20SRES-N`
- Update status to `In Review` once pushed / PR opened. Never set `Done` before the PR is merged.

### Session Footer (Include in Linear Comments & Plan Docs)

Include a compact footer on agent-posted comments and plan documents using `$ANTIGRAVITY_CONVERSATION_ID` (available in the shell environment):

```markdown
---
**Antigravity Session**: `[SRES-N] <title>` · ID `<conversation-id>`
- Find in Antigravity: `Ctrl+K` / `Cmd+K` → `SRES-N`
- CLI resume: `agy --conversation=<conversation-id>`
```

## Comments and Status Rules

- Post a **new top-level** comment. Do not reply to the "This thread is for an agent session" stub.
- Do not edit the issue `description` to store a plan or progress; use `CreateDocument` / `PostComment` instead.
- `issueRelations` and `links` are append-only. Related issues own their own scope unless the user says otherwise.
- Set status only when the user asked, or when it is an obvious match (starting work → `In Progress`; PR opened → `In Review`; user confirmed the PR is merged → `Done`). Do not set `Canceled` or `Duplicate` unless asked.

## Gotchas

- Identifier is `SRES-N`. `SRE-N` is an alias only; always record and write `SRES-N`.
- `UpdateIssue` and `PostComment` expect the issue's **UUID** (`id`), while `RetrieveEntities` and `CreateDocument.parent` accept `SRES-N`.
- `gh` GraphQL `pr view` can 500 when REST works.
- Do not paste secrets or tokens into Linear.

## Pointers

- Root `AGENTS.md` — git from `origin/main`, delete head after merge, `(SRES-N)` commit links
- [../fix-linear-issue/SKILL.md](../fix-linear-issue/SKILL.md) — end-to-end `/fix-linear-issue` workflow
- [../code-review/SKILL.md](../code-review/SKILL.md) — PR/diff review
- [../../rules/linear-sync.md](../../rules/linear-sync.md) — standing Linear sync invariants
- [../../hooks.json](../../hooks.json) — `SessionStart` branch detector for `SRES-N`
