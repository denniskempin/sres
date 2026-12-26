---
name: write-plan
description: "Write scannable 2-layer (L0 + L1) implementation plans and post-implementation semantic reviews with the dual-mode HTML Explorer (source peeks in plan mode, difftastic AST diffs in review mode). Use when drafting/revising an implementation plan or presenting a completed change walkthrough. Do not use for end-to-end Linear issue execution (fix-linear-issue), independent owner code review (code-review), AGENTS.md authorship (write-agents-docs), Linear lookups/status changes (linear), conversation retros (agent-retro), or periodic housekeeping (health-audit)."
---

# Write Plan & Semantic Review

Scope: human-facing implementation plans (`implementation_plan.md`) and post-implementation semantic review walkthroughs, backed by `scripts/render_plan_html.py`. Composed by [../fix-linear-issue/SKILL.md](../fix-linear-issue/SKILL.md) for end-to-end issue work. Not in scope: independent readonly PR review (`code-review`), `AGENTS.md` / `//!` docs (`write-agents-docs`), Linear MCP lookups (`linear`), retros (`agent-retro`), or housekeeping (`health-audit`).

## 1. Tiered Sizing

| Tier | Trigger | Output |
|---|---|---|
| **S** | 1–2 files, no design forks, low risk | Inline ≤15-line summary in chat. No `implementation_plan.md`, no HTML. |
| **M / L** | 3+ files, cross-layer change, or ≥1 real decision fork | `implementation_plan.md` (L0 + L1) **plus** HTML Explorer (`--mode plan` before coding; `--mode review` after coding). |

Route all raw exploration dumps (grep logs, existing-code narration, call traces) to `<artifactDir>/scratch/notes.md` — never into the plan.

## 2. 3-Way Ambiguity Routing

| Ambiguity Type | Criterion | Action |
|---|---|---|
| **Goal / product** | Desired outcome is unclear and guessing wrong invalidates >50% of research | Ask upfront (`ask_question`, max 1–2 questions) before planning. |
| **Coupled structural forks** | 2+ choices interact and flipping one rewrites >50% of steps | Draft **L0 + L1 overview only**; gate before expanding detail or coding. |
| **Bounded technical choice** | API shape, data structure, edge-case policy, or test harness (<30% delta) | Commit to **one** `Option A (Recommended)` in L1, and present 1–2 concrete alternatives (`Option B`, optional `Option C`) with Pros, Cons, and Flip impact in L0 `### Decisions`. Never write parallel branches in L1. |

## 3. Canonical L0 + L1 Markdown Schema

`scripts/render_plan_html.py` parses this exact structure. Keep it tight: no mechanical L2 prose, no pre-written code dumps (unless a public signature/layout *is* the decision under review), and no narrating how existing code works.

````markdown
# <Plan Title>

> [!NOTE]
> **Changed since v1**
> - <Bullet 1: omit this callout on v1>

## L0 · Review Header

- **Goal**: <1 sentence: outcome>
- **Non-Goals**: <explicit exclusions>
- **Blast Radius**: <file count, layers, new deps/assets>
- **Verification**: <exact commands to run>

### Decisions

#### D1: <Short Decision Title> `[Hard to Reverse]`
- **Context**: <1 sentence: constraint or problem forcing this choice>
- **Affects**: Step 1, Step 3
- **Option A (`Recommended`)**: **<Approach title>** — <1-sentence summary>
  - **Pros**: <concise upside>; <second upside>
  - **Cons**: <concise trade-off>
- **Option B**: **<Alternative 1 title>** — <1-sentence summary>
  - **Pros**: <concise upside>
  - **Cons**: <concise trade-off>
  - **Flip impact**: <concrete delta to steps/files if chosen instead>
- **Option C**: **<Alternative 2 title>** — <optional 3rd option>
  - **Pros**: <concise upside>
  - **Cons**: <concise trade-off>
  - **Flip impact**: <concrete delta to steps/files if chosen instead>

## L1 · Semantic Steps

### Step 1 (`#step-1`): <Capability> `[Core]`
- Now: <brief baseline> → Change: <new behavior>.
- **Risk**: <optional: failure mode → mitigation>
- **Commit**: <optional in review mode: SHA or `[step-1]`>
- **Deviation**: <optional in review mode: what differed from plan and why>
- **Targets**: [mod.rs](file:///abs/path/to/mod.rs#L10-L35), `path/to/new_file.rs` *(new)*
````

Schema rules:
- Omit `### Decisions` when there are 0 real forks — never invent filler choices. Compact 4-column pipe tables (`# | Decision | Planned Default | Rejected Alternative & Flip Impact`) remain supported for trivial single-fork plans.
- Step tags: `[Core]`, `[Risk]`, `[Test]`, `[Mechanical]` (combinable, e.g., `[Core]` `[Risk]`). Default `Focus` filter expands `[Core]`/`[Risk]` and hides `[Mechanical]` steps (with a "Show All" notice).
- Group steps by **capability/purpose**, never alphabetically by file.
- Every `Targets:` entry should be either a `file:///abs/path#Lstart-Lend` link (preferred for `--mode plan` source peeks) or a repo-relative backtick path; suffix new files with `*(new)*`. For Tier M/L plans, existing-file `Targets:` entries should include `#Lstart-Lend` ranges targeting the relevant struct, function, or block (not line 1) so `--mode plan` source peeks show the real edit site.

## 4. Dual-Mode HTML Explorer Workflow

### Before Coding (`--mode plan`)
1. Write `<artifactDir>/implementation_plan.md` (`UserFacing: true`, `RequestFeedback: true`).
2. Register `<artifactDir>/plan_explorer.html` with `write_to_file` (`UserFacing: true`, `RequestFeedback: false`, brief stub HTML).
3. Render the full explorer on disk:
   ```bash
   python3 .agents/skills/write-plan/scripts/render_plan_html.py \
     --plan <artifactDir>/implementation_plan.md \
     --mode plan \
     --repo "$(git rev-parse --show-toplevel)" \
     --out <artifactDir>/plan_explorer.html
   ```
4. For historical demos, pass `--plan-ref <rev>` (e.g., `<commit>~1`) to read baseline peeks from git instead of the working tree.

### During & After Coding (`--mode review`)
1. Where practical, tag each atomic commit subject with `[step-N]` (e.g., `[step-2]: ...`) so `render_plan_html.py` binds diffs exactly even when multiple steps edit one file. Without tags, the renderer falls back to matching `Targets:` paths against `--base..--head`.
2. Update `<artifactDir>/implementation_plan.md` with `- **Deviation**:` (and optionally `- **Commit**:`) on any step that diverged.
3. Register `<artifactDir>/implementation_review.html` via `write_to_file` (`UserFacing: true`, `RequestFeedback: false`), then render:
   ```bash
   python3 .agents/skills/write-plan/scripts/render_plan_html.py \
     --plan <artifactDir>/implementation_plan.md \
     --mode review \
     --repo "$(git rev-parse --show-toplevel)" \
     --verify-status pass \
     --verify-cmd "./check-all.sh" \
     --out <artifactDir>/implementation_review.html
   ```
4. Review mode upgrades each step card with `+A/-D` stats, click-to-expand `difftastic` AST diffs (`PATH` → `nix develop` resolved store binary cached once per run → unified `git diff` fallback), a `Planned but Untouched` indicator, an `Outside Targets` badge on commit-bound files not listed in a step's `Targets:`, and an automatic `Scope Drift` section covering both modified files unclaimed by any step and untagged/worktree deltas on commit-claimed files.
5. Linear issue linking: the renderer auto-detects `SRES-N` (normalizing `SRE-N`) from L0 metadata, title, branch name, or commit subjects to add a header link (override with `--issue SRES-N`).

### Boundary with `code-review`
`write-plan` `--mode review` is the **human semantic walkthrough** aligned to the approved plan. `.agents/skills/code-review/SKILL.md` remains the **independent readonly owner-review subagent gate** before PR merge.

## 5. Self-Check

- Exploration notes kept in `<artifactDir>/scratch/`, not inside the plan?
- Zero mechanical L2 prose and zero existing-code narration?
- L0 header scannable in ~30 seconds, with flip cost on every real decision?
- Stable `#step-N` anchors, valid tags, and `Targets:` on every L1 step?
- On revisions (v2+), `Changed since v(N-1)` delta at the top?
- On `--mode review`, deviations recorded and `Unplanned / Scope Drift` verified?
