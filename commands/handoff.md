---
description: Hand the last refused turn of this session to Codex
disable-model-invocation: true
allowed-tools: Bash(python3:*)
---

!`python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/handoff.py" "${CLAUDE_SESSION_ID}"`

Show the output above to the user exactly as returned. Do nothing else.
