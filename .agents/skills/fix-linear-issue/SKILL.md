---
name: fix-linear-issue
description: "End-to-end 4-phase workflow for fixing an SRES-N Linear issue: intake and flash codebase scout, L0+L1 plan and approval gate (write-plan), implementation with tests and pro code-review, and parallel difftastic semantic review plus Linear completion summary. Use when the user invokes /fix-linear-issue or asks to fix or implement a Linear issue end-to-end. Do not use for one-off Linear queries/updates (linear), standalone plan/review authoring (write-plan), or standalone PR reviews (code-review)."
---

# Fix Linear Issue (`SRES-N`)

Lean 4-phase workflow for taking an `SRES-N` Linear issue from intake to a reviewed commit and `difftastic` semantic review. Composes [../linear/SKILL.md](../linear/SKILL.md), [../write-plan/SKILL.md](../write-plan/SKILL.md), and [../code-review/SKILL.md](../code-review/SKILL.md) — follow their mechanics rather than restating them.

## When

Use when the user invokes `/fix-linear-issue SRES-N` or asks to fix / implement a Linear issue end-to-end.
Do not use for one-off Linear lookups/comments (`linear`), standalone plan/review authoring (`write-plan`), standalone PR/diff reviews (`code-review`), `AGENTS.md` authoring (`write-agents-docs`), retros (`agent-retro`), or housekeeping (`health-audit`).

## Subagent & Tier Routing

| Role | Subagent | `Model` | When |
|---|---|---|---|
| **Codebase & docs scout** | `research` (readonly) | `"flash"` | Phase 1 (**Tier M/L** or unfamiliar area): keeps raw file/`docs/index.md` reads out of parent context |
| **Owner code review** | `code-reviewer` (readonly) | `"pro"` | Phase 3 (**all tiers**): single independent pre-commit gate against `review-guide.md` |

- **Tier S** (1–2 files, no design fork, clear AC): skip the `flash` scout if 1–2 direct reads suffice, and skip `plan_explorer.html` in Phase 2 (a ≤20-line L0+L1 `implementation_plan.md` with `RequestFeedback: true` is enough).
- **Tier M/L** (3+ files, cross-layer/hardware subtlety, or ≥1 decision fork): run the `flash` scout and render `plan_explorer.html` (`--mode plan`) in Phase 2.

## Phases

> **Plan Mode interop**: If invoked while Antigravity Plan Mode is active (`write_file` disabled), immediately call `exit_plan_mode` (*"Execute `/fix-linear-issue SRES-N` Phases 1–2 and stop at the Phase 2 approval gate."*) rather than researching or drafting inside `exit_plan_mode`. Track the 4 phases with `update_steps`.

### 1. Intake & Scout ([../linear/SKILL.md](../linear/SKILL.md) § 1)
1. **Parallel fetch**: Normalize `SRE-N` → `SRES-N` and call `RetrieveEntities` (verified 1-call payload in `linear/SKILL.md`) **in parallel with** `git status --short && git fetch origin main` (record `$base`: local `main` if cut from unpushed `main`, else `origin/main`).
2. **Scope gate**: If `SRES-N` has multiple open `subIssues` (epic) or unresolved `blockedBy` issues, run `tag_conversation.sh` and **stop** to confirm scope.
3. **Parallel setup & scout**: Run `.agents/skills/linear/scripts/tag_conversation.sh SRES-N "<short title>"` and ensure a work branch from `origin/main` (`gitBranchName` unless already on an issue branch). For **Tier M/L**, launch one `research` subagent (`Model: "flash"`, `Role: "SRES codebase scout"`) in the **same turn** to read affected modules, their nearest directory `AGENTS.md`s, and `docs/index.md`, returning compact `#Lstart-Lend` anchors, invariants, and target tests (<120 lines). Do not load `review-guide.md` in the parent.

### 2. Plan & Approve ([../write-plan/SKILL.md](../write-plan/SKILL.md))
1. Write `<artifactDir>/implementation_plan.md` (`UserFacing: true`, `RequestFeedback: true`) in `L0 + L1` format with `SRES-N` in the title (or L0 `- **Issue**: SRES-N`), structured `#### DN` decisions for real forks, and `#Lstart-Lend` target ranges (no mechanical L2 prose).
2. **Tier M/L**: Register and render `<artifactDir>/plan_explorer.html` (`render_plan_html.py --mode plan --issue SRES-N`).
3. **STOP and wait for user approval** before editing repo code. (If the user requests changes or flips a decision, revise with a `Changed since vN` callout and re-render.)

### 3. Implement, Verify & Code-Review
1. On approval, set Linear status to `In Progress` (`UpdateIssue` with UUID) **in parallel with** your first edits. Do not post a plan sub-document to Linear unless asked.
2. Implement per root/directory `AGENTS.md` (and [../write-agents-docs/SKILL.md](../write-agents-docs/SKILL.md) if architecture, entry points, or test strategy changed). Run targeted `cargo nextest` during iteration, then one full `cargo fmt --all && ./check-all.sh` pass (`nix develop -c ...` when `cc` is not on `PATH`).
3. Run [../code-review/SKILL.md](../code-review/SKILL.md) (`Model: "pro"`, pre-captured `<artifactDir>/scratch/review.patch` against `$base`). Fix all blockers and 1-line nits in touched files, re-verify, and re-run `code-reviewer` **only** if fixes required non-trivial (>20-line or structural) changes.
4. Stage explicit files, create an unsigned commit (`git commit --no-gpg-sign`) with `(SRES-N)` (prefix `[step-N]` when making multiple commits), and verify `git status` is clean.

### 4. Wrap Up in Parallel ([../write-plan/SKILL.md](../write-plan/SKILL.md) § 4 & [../linear/SKILL.md](../linear/SKILL.md) § 3)
1. Add `- **Deviation**:` to `implementation_plan.md` on any step that diverged, then run **in parallel**:
   - Register and render `<artifactDir>/implementation_review.html` (`render_plan_html.py --mode review --base "$base" --head HEAD --issue SRES-N --verify-status pass --verify-cmd "./check-all.sh"`), confirming 0 unexpected `Scope Drift` / `Untouched` items.
   - Post a top-level Linear `PostComment` (L1-aligned summary, collapsible `+++ Verification`, **Session Footer**; never set `Done` before PR merge; never post HTML to Linear).

## Hard Rules

- **Respect the single human gate & single review gate**: never edit repo code before Phase 2 approval, and always run `code-reviewer` (`Model: "pro"`) in a fresh readonly subagent before committing in Phase 3.
- **Keep the worktree clean**: store all plan/scratch/HTML artifacts in `<artifactDir>/` outside the repo, stage explicit files, and commit with `--no-gpg-sign` and `(SRES-N)` before Phase 4.
- **Obey [../../rules/linear-sync.md](../../rules/linear-sync.md)**: tag the conversation, include `(SRES-N)` in commits, post the Session Footer on Linear comments, and never post HTML review files to Linear.
