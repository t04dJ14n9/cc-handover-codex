# Plan: refusal hand-off from Claude Code to Codex

Status: v0.2.0, 2026-12-07: a Claude Code plugin depending on the Codex plugin; adds usage limits.
Scope: Codex only (cursor-agent later).

## Goal

When a Claude Code turn ends in a hard safeguard refusal, tell the user and let them hand the
task to Codex with one command. A person decides every hand-off: with auto-stage on, the import
happens by itself, but no Codex turn runs until the user types `codex resume`. Nothing predicts
refusals before Claude sees the prompt.

Success criteria:

1. A turn ending with `stop_reason == "refusal"` shows a message naming `/cc-handover-codex:handoff`.
2. No other turn shows the message, and an old refusal never re-alerts on a later turn.
3. `/cc-handover-codex:handoff` creates a resumable Codex thread carrying the Claude history up to the refusal.
4. The Claude session itself is left untouched (no compaction).
5. The hook never blocks or alters a Claude turn; any error in it exits 0 silently.

## Evidence so far

- Claude Code transcripts record the stop reason: across `~/.claude/projects/**.jsonl`, 39 assistant
  entries have `"stop_reason":"refusal"`. This proves refusals are recorded, not when they are
  written relative to the `Stop` hook.
- The Codex plugin (`openai-codex/codex` 1.0.6) has `/codex:transfer`: it calls app-server
  `externalAgentConfig/import` on a Claude JSONL, waits for completion, then re-hashes the whole
  source file (`lib/codex.mjs:658`) to find the new thread in `external_agent_session_imports.json`.
  The source must be under `~/.claude/projects/` (`resolveClaudeSessionPath`).
- Stop hooks get JSON on stdin (`session_id`, `transcript_path`, `cwd`, `stop_hook_active`, and per
  the docs the final assistant text) and may print `{"systemMessage": "..."}`. Hooks have no TTY.

## Packaging

A Claude Code plugin named `cc-handover-codex`, source at
`~/ghq/github.com/t04dJ14n9/cc-handover-codex` (local git repo, not pushed unless asked).

```text
cc-handover-codex/
  .claude-plugin/
    plugin.json          # name, version 0.1.0, dependencies on codex
    marketplace.json     # local marketplace "cc-handover-codex" listing this plugin
  hooks/hooks.json       # Stop -> python3 -I ${CLAUDE_PLUGIN_ROOT}/scripts/refusal_detect.py
  commands/handoff.md    # /cc-handover-codex:handoff
  scripts/refusal_detect.py
  scripts/handoff.py
  tests/                 # fixtures and test runner (stdlib unittest)
  PLAN.md                # this file, moved here
```

`plugin.json`:

```json
{
  "name": "cc-handover-codex",
  "version": "0.1.0",
  "description": "Detect Claude safeguard refusals and hand the session to Codex on request.",
  "dependencies": [{ "name": "codex", "version": "^1.0" }]
}
```

- **Cross-marketplace dependency.** `codex` lives in the `openai-codex` marketplace, so the local
  `marketplace.json` sets `"allowCrossMarketplaceDependenciesOn": ["openai-codex"]`. (Codex is already
  installed and enabled at user scope here, so it resolves either way.)
- **Version range `^1.0`.** The snapshot step relies on 1.0.x re-hashing the source after import; a
  2.x Codex plugin must be re-checked before widening the range.
- **Finding the Codex plugin at run time.** `${CLAUDE_PLUGIN_ROOT}` covers only this plugin, so
  `handoff.py` reads `~/.claude/plugins/installed_plugins.json`, entry `codex@openai-codex`: the
  `project` entry whose `projectPath` contains the session cwd if any, else the `user` entry; it
  uses that `installPath`. If none is found it prints how to install Codex and exits.
- **Development:** `claude --plugin-dir ~/ghq/github.com/t04dJ14n9/cc-handover-codex`.
  **Install:** `claude plugin marketplace add <repo path>`, then
  `claude plugin install cc-handover-codex@cc-handover-codex` (user scope).
- **State** stays outside the plugin (plugin dirs are replaced on update):
  `~/.claude/handoff/state/`, `~/.claude/handoff/results/`; snapshots in
  `~/.claude/projects/_handoff/`.

## Step 0 result (2026-12-07)

Probe: `REFUSAL_HANDOFF_DEBUG=<log>` makes the detector log the stdin keys and the last assistant
entry's uuid, stop reason and timestamp. Two `claude -p` runs (2.1.337, print mode): the turn's final
assistant entry was in the transcript ~50 ms before the hook ran, and its timestamp matched the turn.
Stdin keys: `background_tasks, cwd, effort, hook_event_name, last_assistant_message, permission_mode,
prompt_id, session_crons, session_id, stop_hook_active, transcript_path`; no stop reason. Interactive
mode is not yet checked: set the probe in a real session once. Refusal turns in old transcripts are
followed only by bookkeeping entries (`last-prompt`, `cost-state`, `api-request-route`), and one
message can span several assistant entries sharing `message.id`, so state is keyed by `message.id`.

## Verification (2026-12-07)

- 10 unit tests on synthetic transcripts pass (`python3 -I -m unittest discover -s tests`); ruff clean.
- `claude plugin validate .` passes (warnings only: no LICENSE or icon).
- `claude -p "/cc-handover-codex:handoff" --plugin-dir .` runs the helper with `${CLAUDE_PLUGIN_ROOT}`
  and `${CLAUDE_SESSION_ID}` substituted. The helper's messages exit 0, because a non-zero exit
  makes Claude Code report the command as failed.
- End to end with a throwaway print-mode session plus a synthetic refusal entry and a later user
  entry: the Codex thread's messages end at the refusal; the later entry is excluded.
- Recorded refusals (metadata only): 39 entries = 28 distinct refusal messages in 19 transcripts;
  25 ended their turn (the detector alerts), 3 were followed by a normal assistant turn (no alert,
  correct). Not yet checked: interactive-mode timing, and installing with Codex disabled.

## Usage limits and API-error refusals (StopFailure)

Claude Code 2.1.337 has a `StopFailure` hook event: it "fires instead of Stop when an API error
(rate limit, auth failure, etc.) ended the turn", and its output is ignored. So:

- A usage limit (`error: "rate_limit"`, a synthetic assistant entry "You've hit your 5-hour limit")
  never reaches the Stop hook.
- Some safeguard stops are API errors too (`invalid_request`, "safeguards flagged this message",
  `stop_reason: "refusal"`): 13 of the recorded refusal entries look like this.

The `StopFailure` hook (matcher `rate_limit|invalid_request`) records the state and always starts
the import, since it cannot alert and Claude cannot continue. A `UserPromptSubmit` hook announces
staged threads once on the next prompt, and `~/.claude/handoff/latest` holds the newest thread id
for `codex resume $(cat ~/.claude/handoff/latest)` from any terminal. Verified live with a
`model_not_found` error: the hook fires with `error`, and the synthetic error entry is in the
transcript ~40 ms before it runs.

## Components

### 1. Detector: `scripts/refusal_detect.py` (`Stop` hook in `hooks/hooks.json`, timeout 5 s)

1. Read stdin JSON. Do not skip on `stop_hook_active` (another hook may have set it); dedupe instead.
2. Read the transcript tail. Start at a line boundary; if the last line does not parse, treat the
   result as unknown and exit 0 (never fall back to an earlier refusal).
3. Find the last `type == "assistant"` entry. If it is not `stop_reason == "refusal"`, exit 0.
4. Dedupe by that entry's `message.id`: if `~/.claude/handoff/state/<session_id>/<message_id>.json` exists, exit 0.
5. Write it atomically: `{session_id, transcript_path, cwd, refusal_key, transcript_bytes, detected_at}`,
   where `transcript_bytes` is the file size at detection (the cut point for the snapshot).
6. Print `{"systemMessage": "Claude declined this turn. Type /cc-handover-codex:handoff to continue it in Codex."}`.
7. Wrap everything in try/except; on any error exit 0 with no output.

Python stdlib only, `python3 -I`, linted with ruff.

### 2. Helper: `scripts/handoff.py <session_id>`

One deterministic script does the whole hand-off:

1. Pick the newest unclaimed state file for `<session_id>`; claim it by atomic rename to `.claimed`.
   If there is none, print so and exit.
2. **Snapshot:** copy the first `transcript_bytes` bytes of the transcript to
   `~/.claude/projects/_handoff/<session_id>-<refusal_key>.jsonl`. The copy is frozen, so the
   plugin's post-import re-hash matches; it stays under `~/.claude/projects/` as the plugin requires.
3. Run `node <plugin>/scripts/codex-companion.mjs transfer --source <snapshot> --cwd <cwd> --json`
   with arguments as an argv list (Codex plugin path resolved as in Packaging).
4. On success: write the thread id into the state file, rename it to `.done`, print
   `codex resume <thread-id>` and the result path `~/.claude/handoff/results/<thread-id>.md`.
   On failure: rename back to unclaimed, print the error. A rerun of a `.done` state prints the
   recorded thread id instead of importing again.

### 3. Command: `commands/handoff.md` (`/cc-handover-codex:handoff`)

`disable-model-invocation: true`; body runs
`!python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/handoff.py" "${CLAUDE_SESSION_ID}"` and shows the output as is.
The detector's alert names the full command.

### 4. Auto-stage

`touch ~/.claude/handoff/autostage` turns it on. On a refusal the detector then starts `handoff.py
--quiet` detached and says the session is being staged; `/cc-handover-codex:handoff` prints the
`codex resume` command of the finished import (or runs the import if it failed). No Codex turn runs
until the user resumes the thread.

### 5. Return path

- In Codex, ask it to write its result to the printed `results/<thread-id>.md`.
- Back in Claude Code, ask Claude to read that file; it is appended as a new turn.
- If the original session refuses again because the declined request is still in context, start a
  fresh Claude session and give it the result file.

## Context and cache decisions

- **No compaction before hand-off.** `/compact` rewrites the session prefix and drops the warm
  Claude cache; a summary written right after a refusal may also blur the declined part.
- **Caches do not transfer between providers.** The import itself starts no Codex turn; Codex
  processes the history on the first resumed turn, then its own caching applies.
- **Claude cache on return** holds only within its TTL (5 min by default, 1 h if configured).
  Measure, don't assume.
- **Large sessions (deferred).** If imports prove slow, add a deterministic brief (user messages
  verbatim, last assistant text, touched file paths, `git diff --stat`, cwd; no tool outputs)
  passed to `codex exec`. Not built in v1.

## Out of scope for v1

- Soft refusals (Claude answers normally but declines in text): would need a classifier (jev).
- Subagent refusals (`SubagentStop`).
- cursor-agent as a target.
- Auto-run: Codex starting work on the thread unattended. Declined by Claude; auto-stage stops at the import.

## Test plan

0. **Plugin loads:** `claude --plugin-dir ...` shows the command and hook; with Codex disabled,
   install reports the missing dependency and `handoff.py` prints the install hint.
1. **Step 0 timing test** (above): go/no-go.
2. **Detector fixtures:** replay synthetic transcripts prefix by prefix, as each stop would see them:
   refusal, end_turn, tool_use, truncated last line, oversized last record, refusal followed by a
   normal turn (must not re-alert), `stop_hook_active: true` with a real refusal (must alert once).
3. **Real transcripts:** run the detector over the files holding the 39 refusals, reading only
   `type`, `uuid` and `stop_reason`; expect matches exactly at refusal turns.
4. **Latency:** time the hook on the largest transcript, cold start included.
5. **Helper:** two sessions with pending refusals at once; transfer while the live transcript keeps
   growing; rerun after success (returns the same thread id); failure leaves state retryable.
6. **Transfer fidelity:** a synthetic session with sentinel messages, imported and resumed; check
   the sentinels are visible and the history stops at the refusal.
7. **Cache on return:** compare `cache_read_input_tokens` on the return turn with a same-session
   baseline turn, noting the elapsed time.

## Open questions

1. Step 0 outcome: is the final entry written before the `Stop` hook runs?
2. Does `externalAgentConfig/import` cope with very large sessions (tens of MB)?
3. Is `${CLAUDE_PLUGIN_ROOT}` substituted inside a command's `!` line? If not, use a path
   relative to the command file or a small wrapper on PATH.
4. Does Codex need an explicit "continue the last user request" prompt on resume?
