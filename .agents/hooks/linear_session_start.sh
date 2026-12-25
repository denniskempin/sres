#!/usr/bin/env bash
# SessionStart hook: detects an SRES-N issue from the current Git branch or
# worktree name, tags the Antigravity conversation best-effort, and injects
# concise Linear context for the agent.
set -euo pipefail

python3 -c '
import json
import os
import re
import subprocess
import sys
import urllib.request

try:
    payload = json.load(sys.stdin)
except Exception:
    print("{}")
    sys.exit(0)

cwd = payload.get("cwd") or (payload.get("workspacePaths") or [""])[0]
conv_id = payload.get("conversationId") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "")

candidates = []
if cwd:
    try:
        branch = subprocess.check_output(
            ["git", "-C", cwd, "symbolic-ref", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        ).strip()
        if branch:
            candidates.append(branch)
    except Exception:
        pass
    candidates.append(os.path.basename(cwd.rstrip("/")))

issue_num = None
matched_source = None
pattern = re.compile(r"(?:^|[^a-z0-9])sres?[-_]?([0-9]+)(?:[^0-9]|$)", re.IGNORECASE)
for text in candidates:
    m = pattern.search(text)
    if m:
        issue_num = m.group(1)
        matched_source = text
        break

if not issue_num:
    print("{}")
    sys.exit(0)

issue_id = f"SRES-{issue_num}"

# Best-effort tag via local ConversationService (never block SessionStart on failure).
ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")
csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
if ls_addr and csrf and conv_id:
    try:
        body = json.dumps(
            {
                "conversationId": conv_id,
                "annotations": {"tags": ["linear", issue_id]},
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"http://{ls_addr}/product.v1.ConversationService/UpdateConversation",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf,
            },
            method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=2):
            pass
    except Exception:
        pass

msg = (
    f"Active Git branch/worktree (`{matched_source}`) matches Linear issue **{issue_id}** "
    f"(https://linear.app/sres/issue/{issue_id}). "
    f"Conversation ID: `{conv_id}`. "
    f"Follow `.agents/skills/linear/SKILL.md` and `.agents/rules/linear-sync.md` when reading, planning, or syncing updates for {issue_id}."
)

print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}))
'
