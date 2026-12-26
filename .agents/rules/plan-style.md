---
trigger: model_decision
description: "Apply when drafting or revising an implementation plan, or preparing a post-implementation walkthrough or semantic review of changes."
---

# Plan & Review Style Rules

When drafting/revising an implementation plan or post-implementation review:

1. **Follow `.agents/skills/write-plan/SKILL.md`** for sizing (Tier S vs M/L), the 2-layer (`L0 + L1`) Markdown schema, and HTML rendering.
2. **Keep exploration out of the plan**: Write codebase research notes to `<artifactDir>/scratch/notes.md`, never as narration inside the plan.
3. **No mechanical L2 prose**: Express intent, decisions, risks, and target anchors only; inspect mechanics via `--mode plan` source peeks and `--mode review` `difftastic` diffs.
4. **3-way ambiguity routing**: Ask upfront (`ask_question`) only for product/goal ambiguity; pause at L0+L1 only for coupled structural forks (>50% step rewrite); commit to one `[Recommended]` default + flip cost in L0 for bounded choices.
5. **Tag commits `[step-N]`** when practical during execution so `--mode review` binds diffs directly to plan steps.
6. **Render the dual-mode HTML Explorer** for Tier M/L tasks: `--mode plan` before coding, and `--mode review` (with any `- **Deviation**:` notes added) after coding.
