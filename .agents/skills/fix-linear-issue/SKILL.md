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

> **Plan Mode interop**: `/fix-linear-issue` already runs its own planning, independent review, and `RequestFeedback` approval gate. If invoked while Antigravity Plan Mode is active (`write_file` is disabled even for artifacts), do **not** research the codebase or author the plan inside `exit_plan_mode`. Immediately call `exit_plan_mode` with a 2-sentence handoff: *"Execute `/fix-linear-issue SRES-N` Steps 1–4 and stop at the Step 4 approval gate. Do not post to Linear or edit repo code before user approval."*

Track progress with `update_steps` once the issue is fetched, updating step statuses as you transition between phases.

### 1. Fetch Linear Context & Initialize Session

Follow [../linear/SKILL.md](../linear/SKILL.md) § 1 ("Starting Work on `SRES-N`"):
1. Normalize `SRE-N` → `SRES-N`.
2. Call `RetrieveEntities` once using the verified `selectByType.Issue` payload in `linear/SKILL.md` (includes `description`, `comments`, `relations`, `parentIssue`, `subIssues`, `documents`, `gitBranchName`, `attachments`, `pullRequests`). Skip `ListDocuments` unless `documents` is non-empty and you need full doc content.
3. Run `.agents/skills/linear/scripts/tag_conversation.sh SRES-N "<short issue title>"` directly (no need to read the script first; `SessionStart` only sets tags, this sets the display title).
4. Create `<artifactDir>/SRES-N.md` (`UserFacing: true`, `RequestFeedback: false`) to surface the issue in the Side Panel.
5. **Epic / blocked-issue gate**: If `SRES-N` has multiple open `subIssues` (umbrella/epic) or unresolved `blockedBy` relations, stop after steps 3–4 and ask the user to confirm scope (e.g. which sub-issue to fix) before Step 2.
6. Ensure a work branch from `origin/main` (prefer `gitBranchName` unless already on a dedicated issue branch/worktree, in which case stay on it). Check whether `HEAD` predates recent local `main` / `origin/main` commits and warn if stale. Record the branch's base (`main` if branched from unpushed local `main`, else `origin/main`) for Steps 8 and 10.

### 2. Draft Implementation Plan

1. Inspect affected code, root `AGENTS.md`, the nearest subdirectory `AGENTS.md` for each touched area, and relevant `docs/index.md` references for hardware behavior.
   - Keep parent context lean: do **not** load `.agents/skills/code-review/references/review-guide.md` in the parent (reserved for Step 3/8 subagents), and defer loading `.agents/skills/write-agents-docs/SKILL.md` until Step 6 (only if updating docs).
   - Fetch related issues only when `SRES-N` has a concrete ambiguity, selecting only `{ identifier, title, status, description }` (omit `comments` unless needed).
2. Write `<artifactDir>/implementation_plan.md` (`UserFacing: true`, `RequestFeedback: false` while under review) containing:
   - Goal and acceptance criteria (mapped to `SRES-N`)
   - Affected modules and files
   - Key design choices, invariants, and trade-offs
   - Alternatives / open questions (flag any major format, dependency, or scope choice upfront before approval)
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
Touched subdirectory AGENTS.md files: <comma-separated paths, or "None">

Read the plan, the issue summary, root `AGENTS.md`, the listed subdirectory `AGENTS.md` files (plus any others touched by the plan), and `.agents/skills/code-review/references/review-guide.md`. Inspect the referenced source files to verify every assumption. Batch parallel `read_file` and targeted `rg` calls to finish in minimal turns; avoid broad untruncated `rg` across the repo.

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

Run targeted tests during iteration (`cargo nextest run ...`; remember `tests/{rom,ppu,apu}_tests/` compile into `--test integration`). Then run `cargo fmt --all && ./check-all.sh` once (inside a single `nix develop -c bash -c 'cargo fmt --all && ./check-all.sh'` when `cc` is not on `PATH`; see root `AGENTS.md`) so formatting, clippy, deny, vet, tests, and WASM checks all pass. Do not run redundant crate tests immediately before `./check-all.sh`; if background output is truncated, inspect the task log instead of re-running.

### 8. Independent Implementation Review

Follow [../code-review/SKILL.md](../code-review/SKILL.md) exactly:
- Pre-capture the diff (against the base recorded in Step 1.6, or `HEAD` for uncommitted changes) into `<artifactDir>/scratch/review.patch` before launching the subagent, and pass `Diff file:` in the prompt (`code-reviewer` has `read_file` only).
- Launch one fresh readonly `code-reviewer` subagent. Do not review inline.

### 9. Apply Implementation Review Recommendations, Commit & Sync Linear

1. Follow [../code-review/SKILL.md](../code-review/SKILL.md) ("Consume the report"): fix all blockers and trivial one-line nits in touched files. Keep resolved blockers visible in the conversation.
2. Re-run `./check-all.sh` (or affected checks + tests) and, if blockers were fixed, re-run `code-review` once to confirm `approve`.
3. Inspect `git status --short` and stage explicit files (avoid blind `git add -A`), then **create an unsigned commit** (`git commit --no-gpg-sign`) by default on the work branch with `(SRES-N)` in the commit message (e.g. `<summary> (SRES-N)`) and verify `git status` is clean. All changes must be committed before Step 10 so `review-walkthrough` captures the complete diff through `HEAD`.
4. Follow [../linear/SKILL.md](../linear/SKILL.md) § 3 ("Syncing Progress & Completed Work to Linear"): post a new top-level `PostComment` with changed commits/files, a collapsible `+++ Verification` block, and the **Session Footer**. Do not set status to `Done` before the PR is merged.

### 10. Generate Guided Review (`review-walkthrough`)

1. Read `~/.gemini/config/skills/review-walkthrough/SKILL.md` explicitly (it sets `disable-model-invocation: true`, so it does not auto-appear in the skill list).
2. Apply these SRES overrides:
   - Use the base branch recorded in Step 1.6 (prefer local `main` when branched from unpushed local `main` rather than stale `origin/main`). If `gh` is unauthenticated, set `pr_meta: null` without blocking.
   - Build `walkthrough.json` programmatically from the captured `.patch` via a short Python script (splitting on `^diff --git `) rather than hand-writing escaped diff strings via `write_file`.
   - Run the renderer directly with `python3 ~/.gemini/config/skills/review-walkthrough/scripts/render_walkthrough.py --input ... --diff ... --repo . --base "$merge_base" --head "$head_sha" --output <artifactDir>/scratch/SRES-N-walkthrough.html` (`uv` is not installed). When `difft` is not on `PATH`, run it inside `nix develop -c python3 ...` so `difftastic` from `flake.nix` is used.
   - When `DISPLAY` and `WAYLAND_DISPLAY` are unset, skip `xdg-open` (headless OrbStack `xdg-open` fails) and report the clickable file link instead.
   - Do **not** post the walkthrough to Linear.
3. Keep all generated walkthrough files (patch, JSON, HTML) outside the repo checkout—e.g. in `<artifactDir>/scratch/SRES-N-walkthrough.html`—so the working tree stays clean.
4. Report the walkthrough path to the user and mark all steps done.

## Hard Rules

- **Exit Plan Mode immediately**: if started in Plan Mode, do not draft the plan inside `exit_plan_mode`—hand off immediately so Steps 1–4 run once and stop at the Step 4 approval gate.
- **Respect the approval gate**: never post the plan to Linear or edit repo code before the user approves the reviewed plan in Step 4.
- **Keep reviews independent**: both the plan review (Step 3) and implementation review (Step 8) run in fresh readonly subagents; do not perform them inline.
- **Keep the checkout clean**: stage explicit files, create an unsigned commit (`git commit --no-gpg-sign`) with `(SRES-N)` before Step 10 (`review-walkthrough`), and store walkthrough scratch/output files outside the git worktree.
- **Follow Linear sync invariants**: obey [../../rules/linear-sync.md](../../rules/linear-sync.md) (conversation tagging, Side Panel artifact, Session Footer, `(SRES-N)` commit links, status discipline). Do not post the walkthrough to Linear.
