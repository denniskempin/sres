---
name: code-review
description: "Run an independent SRES code-owner review via a readonly subagent. Use when the user asks to review a PR, diff, or changes; mentions review_guide or code review; or wants a pre-merge review. Do not review inline — launch the subagent and consume its report. Do not use for human semantic walkthroughs aligned to a plan (write-plan), to look up Linear issues (linear), retro a conversation (agent-retro), or for repo-wide crate/CI/skill housekeeping (health-audit)."
---

# SRES code review

The main agent does not review. It launches one readonly subagent, waits for the report, then acts on it. Checks live in [references/review-guide.md](references/review-guide.md); architecture policy lives in root `AGENTS.md`. Do not restate either here.

## When

Use this skill when any of these is true:

- The user asks to review, code-review, or apply the review guide
- The user names a PR, diff, or uncommitted changes to review
- You are about to open or update a PR and want an independent owner review

Do not use this skill for Bugbot or security review (those have their own subagents). Do not use it for human semantic walkthroughs aligned to a plan (`write-plan`). Do not use it to look up Linear issues or post Linear comments (`linear`). Do not use it to author `AGENTS.md` (that is `write-agents-docs`). Do not use it to retro a conversation for `AGENTS.md` or skill gaps (that is `agent-retro`). Do not use it for repo-wide crate, CI, or skill housekeeping (that is `health-audit`).

## Procedure

1. Resolve the diff and write it to `<artifactDir>/scratch/review.patch` **before** launching the subagent so the readonly `code-reviewer` (which has `read_file` only, no shell/git) never blocks on shell access:
   - Default base: PR base if a PR exists; otherwise local `main` when local `main` is ahead of `origin/main` and the branch was cut from it, else `origin/main` (resolve with `git merge-base`).
   - For **branch changes**: write commit list (`git log --oneline "$merge_base"..HEAD`) plus `git diff --no-ext-diff --no-textconv --no-color "$merge_base" HEAD` into `<artifactDir>/scratch/review.patch`.
   - For **uncommitted changes** (only when the user says so or there is no committed work): write `git status --short` plus `git diff --no-ext-diff --no-textconv --no-color HEAD` (and note or append any new untracked source files) into `<artifactDir>/scratch/review.patch`.
   - Record the repo path, base, patch path, and any extra instructions from the user.
2. Launch **exactly one** readonly subagent (wait for it to complete; do not resume — always a fresh subagent). Do not review the diff yourself while it runs.
   - Role/description: `SRES code review`
   - Type: `code-reviewer` if available; otherwise a readonly research/general-purpose subagent
   - Model: `inherit` unless the user or calling skill named a model (e.g. `fix-linear-issue` pins `pro`)
   - Prompt: the template below, filled in. Subagents do not see this conversation; the prompt is the whole brief.
3. Read the report. Reject and re-launch once if the report is missing `## Verdict`, mixes blockers with nits, or lacks file:line citations on findings. Do not re-launch to argue with a finding that matches the guide.
4. Consume the report (next section). Do not paste the review guide into the user-facing reply.

## Subagent prompt

Fill the bracketed fields. Omit `Custom Instructions` unless the user gave review instructions.

```
Read `.agents/skills/code-review/references/review-guide.md` first and apply every check.
Read the root `AGENTS.md` and the nearest directory `AGENTS.md` for every touched path.

Full Repository Path: <absolute repo path>
Diff: <branch changes | uncommitted changes>
Base: <base branch, usually main>
Diff file: <absolute path to scratch/review.patch>
Custom Instructions: <user instructions, or omit this line>

You are a readonly SRES code-owner reviewer. Do not edit files, do not commit, do not create PRs, do not run formatters or tests unless a check requires inspecting a command's existence.

Read `Diff file` first (plus full source files as needed). Batch parallel `read_file` calls to finish in minimal turns. Review only the stated diff. Cite `path:line`. Map every "Reject if" / "Reject:" row in the guide to a blocker. Everything else is a nit. If a directory `AGENTS.md` is stale after an architectural change, or the root Entry Point Call Chain or Testing Strategy disagrees with the diff, that is a blocker.

Return exactly this structure and nothing after it:

## Verdict
approve | request-changes

## Blockers
- `path:line` — [guide section] finding. Why it fails the check. What to change.

## Nits
- same shape

## Checklist
Copy section 11 of the review guide. Mark each item pass / fail / n/a with a one-line reason.

## Scope
Commit range or uncommitted files you actually reviewed.
```

`approve` only when there are zero blockers. Nits never change the verdict.

## Consume the report

| Context | Action |
|---------|--------|
| User asked for a review | Present verdict, every blocker, and nits. Do not auto-fix. |
| You authored the diff (pre-merge gate) | Fix blockers. Leave nits unless they are one-line and in files you already touch. After blocker fixes, re-launch this skill once. |
| Finding contradicts root `AGENTS.md` | Trust `AGENTS.md`. Drop that finding and note the mismatch. |
| Finding matches the guide | Do not argue. Fix or report it. |

Blockers you fix stay in the conversation as evidence; do not hide them from the user.

## Hard rules

- One subagent, not a swarm. The checklist is a single coherent review.
- The subagent is readonly even on fallback subagent types. Never give it edit instructions.
- Do not apply the review-guide checks in the parent context. The point is independent verification.
- Do not load [references/review-guide.md](references/review-guide.md) in the parent unless you must adjudicate a parent-vs-subagent contradiction with `AGENTS.md`.
