---
name: fix-linear-issue
description: "End-to-end workflow for fixing an SRES-N Linear issue: fetch context, draft and independently review a plan, pause for approval, sync outline to Linear, implement and test, run independent code review, apply fixes, and generate a guided review with review-walkthrough. Use when the user invokes /fix-linear-issue or asks to fix or implement a Linear issue end-to-end. Do not use for one-off Linear queries/updates (linear) or standalone PR reviews (code-review)."
---

# Fix Linear Issue (`SRES-N`)

End-to-end workflow for taking an `SRES-N` Linear issue from context gathering through an independently reviewed implementation and an interactive guided review. Composes `.agents/skills/linear/SKILL.md`, `.agents/skills/code-review/SKILL.md`, and `~/.gemini/config/skills/review-walkthrough/SKILL.md` without restating their details.

## When

Use when the user invokes `/fix-linear-issue SRES-N` or asks to work through / fix a Linear issue end-to-end.

Do not use for one-off Linear lookups/comments (`linear`), standalone PR/diff reviews (`code-review`), `AGENTS.md` authoring (`write-agents-docs`), conversation retros (`agent-retro`), or repo housekeeping (`health-audit`).

## Workflow Steps

Track progress with `update_steps` once the issue is fetched, updating step statuses as you transition between phases.

### 1. Fetch Linear Context & Initialize Session

Follow [../linear/SKILL.md](../linear/SKILL.md) § 1 ("Starting Work on `SRES-N`"):
1. Normalize `SRE-N` → `SRES-N`.
2. Call `RetrieveEntities` for `SRES-N` and `ListDocuments` (`parent: {"type": "Issue", "id": "SRES-N"}`) to gather description, comments (oldest-first), relations, `gitBranchName`, and any existing plan doc.
3. Run `.agents/skills/linear/scripts/tag_conversation.sh SRES-N "<short issue title>"`.
4. Create `<artifactDir>/SRES-N.md` (`UserFacing: true`, `RequestFeedback: false`) to surface the issue in the Side Panel.
5. Ensure a work branch from `origin/main` (prefer `gitBranchName` unless already on an issue branch).

### 2. Draft Implementation Plan

1. Inspect affected code, root `AGENTS.md`, the nearest subdirectory `AGENTS.md` for each touched area, and relevant `docs/index.md` references for hardware behavior.
2. Write `<artifactDir>/implementation_plan.md` (`UserFacing: true`, `RequestFeedback: false` while under review) containing:
   - Goal and acceptance criteria (mapped to `SRES-N`)
   - Affected modules and files
   - Key design choices, invariants, and trade-offs
   - Verification strategy (targeted tests + `./check-all.sh`)

### 3. Independent Plan Review

Launch **one fresh readonly subagent** to critique the plan independently. Do not self-review the plan in parallel.
- Type: `research` (readonly)
- Role: `SRES plan review`
- Model: `inherit` (unless the user named a model)
- Prompt (fill bracketed fields):

```
Review the implementation plan for SRES-<N> independently before any code is written.

Plan file: <absolute path to implementation_plan.md>
Issue summary: <absolute path to SRES-N.md>
Repository root: <absolute repo path>

Read the plan, the issue summary, root `AGENTS.md`, the nearest subdirectory `AGENTS.md` for every module touched by the plan, and `.agents/skills/code-review/references/review-guide.md`. Inspect the referenced source files to verify every assumption.

You are readonly. Do not edit files or run commands that modify state.

Check for:
- Missing or misread acceptance criteria from SRES-<N>
- Violations of SRES layer boundaries, error-handling/unimplemented-hardware policy, or review-guide invariants
- Incorrect assumptions about existing types, call chains, timing, or hardware behavior
- Edge cases, regressions, or missing tests in the verification strategy
- Over-engineering or unnecessary scope creep

Return exactly this structure:

## Verdict
approve | request-changes

## Blockers
- [area] finding. Why it is a blocker. Concrete change to the plan.

## Recommendations
- [area] non-blocking improvement or simplification.

## Verification Gaps
- missing test case or check (or "None").
```

### 4. Apply Plan Review Recommendations & Approval Gate

1. Revise `<artifactDir>/implementation_plan.md` to resolve all blockers and valid recommendations. If a finding contradicts root `AGENTS.md`, trust `AGENTS.md` and note the mismatch.
2. Update `<artifactDir>/implementation_plan.md` with `RequestFeedback: true`.
3. Summarize the independent review's findings and what changed (keep blockers visible as evidence), then **STOP and wait for user approval** before posting to Linear or editing code.

### 5. Post Plan Outline on Linear

Once the user approves the plan:
1. Follow [../linear/SKILL.md](../linear/SKILL.md) § 2 ("Syncing Plans to Linear"): create or update `Implementation Plan (SRES-N)` via `CreateDocument` / `UpdateDocument` (`parent: {"type": "Issue", "id": "SRES-N"}`) with a concise outline (goal, affected modules, key design choices, verification strategy) and the **Session Footer**. Never overwrite the issue `description`.
2. Move issue status to `In Progress` via `UpdateIssue` (using issue UUID) if not already `In Progress`.

### 6. Implement

1. Implement the approved plan following root and subdirectory `AGENTS.md` conventions.
2. If the change alters architecture, entry points, gaps, or test strategy, update the affected `AGENTS.md` / `//!` headers per [../write-agents-docs/SKILL.md](../write-agents-docs/SKILL.md).

### 7. Run Tests

Run targeted tests during iteration (`cargo nextest run ...`), then run `./check-all.sh` so formatting, clippy, deny, vet, tests, and WASM checks all pass.

### 8. Independent Implementation Review

Follow [../code-review/SKILL.md](../code-review/SKILL.md) exactly:
- Launch one fresh readonly `code-reviewer` subagent against the current changes (uncommitted changes if not yet committed, or branch diff against `main` / PR base).
- Do not review inline.

### 9. Apply Implementation Review Recommendations, Commit & Sync Linear

1. Follow [../code-review/SKILL.md](../code-review/SKILL.md) ("Consume the report"): fix all blockers and trivial one-line nits in touched files. Keep resolved blockers visible in the conversation.
2. Re-run `./check-all.sh` (or affected checks + tests) and, if blockers were fixed, re-run `code-review` once to confirm `approve`.
3. **Create an unsigned commit** (`git commit --no-gpg-sign`) on the work branch with `(SRES-N)` in the commit message (e.g. `<summary> (SRES-N)`) and verify `git status` is clean. All changes must be committed before Step 10 so `review-walkthrough` captures the complete diff through `HEAD`.
4. Follow [../linear/SKILL.md](../linear/SKILL.md) § 3 ("Syncing Progress & Completed Work to Linear"): post a new top-level `PostComment` with changed commits/files, a collapsible `+++ Verification` block, and the **Session Footer**. Do not set status to `Done` before the PR is merged.

### 10. Generate Guided Review (`review-walkthrough`)

1. Read `~/.gemini/config/skills/review-walkthrough/SKILL.md` explicitly (it sets `disable-model-invocation: true`, so it does not auto-appear in the skill list).
2. Follow its instructions to capture the committed branch diff, group files into logical review steps, include any remaining review notes/findings, and render the self-contained HTML walkthrough.
3. Keep all generated walkthrough files (patch, JSON, HTML) outside the repo checkout—e.g. in `<artifactDir>/scratch/SRES-N-walkthrough.html`—so the working tree stays clean.
4. Open or report the walkthrough path to the user and mark all steps done.

## Hard Rules

- **Respect the approval gate**: never post the plan to Linear or edit repo code before the user approves the reviewed plan in Step 4.
- **Keep reviews independent**: both the plan review (Step 3) and implementation review (Step 8) run in fresh readonly subagents; do not perform them inline.
- **Keep the checkout clean**: create an unsigned commit (`git commit --no-gpg-sign`) with `(SRES-N)` before Step 10 (`review-walkthrough`), and store walkthrough scratch/output files outside the git worktree.
- **Follow Linear sync invariants**: obey [../../rules/linear-sync.md](../../rules/linear-sync.md) (conversation tagging, Side Panel artifact, Session Footer, `(SRES-N)` commit links, status discipline).
