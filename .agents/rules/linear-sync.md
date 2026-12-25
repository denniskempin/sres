---
trigger: model_decision
description: "Apply whenever working on a Linear issue (SRES-N), creating/updating an implementation plan or walkthrough for an issue, or wrapping up issue work."
---

# Linear Issue Sync Rules

When working on an `SRES-N` Linear issue, follow `.agents/skills/linear/SKILL.md` and uphold these invariants:

1. **Tag the conversation early**: Run `.agents/skills/linear/scripts/tag_conversation.sh SRES-N "<short title>"` when starting work so the session is searchable via `Ctrl+K` / `Cmd+K`.
2. **Surface the issue in the Side Panel**: Create or refresh `<artifactDir>/SRES-N.md` (`UserFacing: true`) with the issue summary, acceptance criteria, and `https://linear.app/sres/issue/SRES-N`. If the user wants the live Linear UI beside the chat, open `https://linear.app/sres/issue/SRES-N` in the built-in Side Panel browser tab via the `browser` subagent.
3. **Sync plans as Linear documents**: When an implementation plan is drafted or approved, create or update the issue's Linear sub-document (`CreateDocument` / `UpdateDocument` with `parent: {"type": "Issue", "id": "SRES-N"}`) rather than overwriting the issue description.
4. **Sync completed changes & verification**: Before finishing issue work, post a new top-level Linear comment (`PostComment`) summarizing commits/files changed, `./check-all.sh` or test verification (in a collapsible `+++ Verification` block), and any remaining follow-ups.
5. **Include the Antigravity session footer**: Every Linear comment or plan document created by the agent must include the conversation ID (`$ANTIGRAVITY_CONVERSATION_ID`), the `Ctrl+K` search key (`SRES-N`), and `agy --conversation=<id>`.
6. **Commit and status discipline**: Include `(SRES-N)` in commit messages. Move status to `In Progress` when starting and `In Review` once pushed/PR opened; never mark `Done` before the PR is merged.
