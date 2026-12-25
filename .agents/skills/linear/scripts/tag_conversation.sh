#!/usr/bin/env bash
# Rename and tag the current Antigravity conversation with a Linear issue ID.
# Usage: tag_conversation.sh SRES-48 ["Short issue title"]
set -euo pipefail

if [ "$#" -lt 1 ]; then
  echo "Usage: $0 <SRES-N> [title]" >&2
  exit 1
fi

ISSUE_ID="$(printf '%s' "$1" | tr '[:lower:]' '[:upper:]' | sed -E 's/^SRE-([0-9]+)$/SRES-\1/')"
ISSUE_TITLE="${2:-}"

if [ -z "${ANTIGRAVITY_LS_ADDRESS:-}" ] || [ -z "${ANTIGRAVITY_CONVERSATION_ID:-}" ] || [ -z "${ANTIGRAVITY_CSRF_TOKEN:-}" ]; then
  echo "Antigravity ConversationService env vars not set; skipping rename/tag." >&2
  exit 0
fi

PAYLOAD="$(python3 - "$ANTIGRAVITY_CONVERSATION_ID" "$ISSUE_ID" "$ISSUE_TITLE" <<'PY'
import json, sys
conv_id, issue_id, title = sys.argv[1], sys.argv[2], sys.argv[3].strip()
annotations = {"tags": ["linear", issue_id]}
if title:
    annotations["title"] = f"[{issue_id}] {title}"
print(json.dumps({"conversationId": conv_id, "annotations": annotations}))
PY
)"

curl --noproxy '*' -sSf -X POST \
  "http://${ANTIGRAVITY_LS_ADDRESS}/product.v1.ConversationService/UpdateConversation" \
  -H "Content-Type: application/json" \
  -H "Connect-Protocol-Version: 1" \
  -H "x-antigravity-csrf-token: ${ANTIGRAVITY_CSRF_TOKEN}" \
  -d "$PAYLOAD" >/dev/null

echo "Tagged conversation ${ANTIGRAVITY_CONVERSATION_ID} with ${ISSUE_ID}"
