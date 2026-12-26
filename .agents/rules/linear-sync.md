---
trigger: model_decision
description: "Apply whenever working on a Linear issue (SRES-N), creating/updating an implementation plan or walkthrough for an issue, or wrapping up issue work."
---

# Linear Issue Sync Rules

When working on an `SRES-N` Linear issue, follow `.agents/skills/linear/SKILL.md` and uphold these invariants:

1. **Tag the conversation early**: Run `.agents/skills/linear/scripts/tag_conversation.sh SRES-N "<short title>"` when starting work so the session is searchable via `Ctrl+K` / `Cmd+K`.
2. **Link the issue without duplicate artifacts**: Include `SRES-N` in plans and Explorer artifacts (`render_plan_html.py --issue SRES-N` links `https://linear.app/sres/issue/SRES-N` automatically). Only create a standalone `<artifactDir>/SRES-N.md` or open the issue in the Side Panel browser tab when inspecting an issue without a plan or when the user asks.
3. **Do not auto-sync plan docs to Linear**: Keep implementation plans in `<artifactDir>/` (`implementation_plan.md` / `plan_explorer.html`). Only attach a Linear sub-document (`CreateDocument` / `UpdateDocument`) when the user explicitly asks, and never overwrite the issue `description`.
4. **Sync completed changes & verification**: Before finishing issue work, post a new top-level Linear comment (`PostComment`) summarizing commits/files changed, `./check-all.sh` or test verification (in a collapsible `+++ Verification` block), and any remaining follow-ups. Never post HTML review artifacts to Linear.
5. **Include the Antigravity session footer**: Every Linear comment (or user-requested plan document) posted by the agent must include the conversation ID (`$ANTIGRAVITY_CONVERSATION_ID`), the `Ctrl+K` search key (`SRES-N`), and `agy --conversation=<id>`.
6. **Commit and status discipline**: Include `(SRES-N)` in commit messages. Move status to `In Progress` when starting code and `In Review` once pushed/PR opened; never mark `Done` before the PR is merged.
