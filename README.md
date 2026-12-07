# cc-handover-codex

A Claude Code plugin that hands a session over to [Codex](https://github.com/openai/codex) when
Claude stops: on a safeguard refusal (`stop_reason: "refusal"`) or a usage limit.

- **Refusal at the end of a turn:** a Stop hook records it and tells you. Type
  `/cc-handover-codex:handoff` to import the session, cut at the refusal, into a Codex thread, then
  run the printed `codex resume <id>`.
- **Usage limit, or a refusal returned as an API error:** a `StopFailure` hook imports the session
  right away (that hook cannot show messages). Your next prompt shows the thread, and
  `codex resume $(cat ~/.claude/handoff/latest)` works from any terminal.
- **Auto-stage:** `touch ~/.claude/handoff/autostage` makes refusals at the end of a turn import by
  themselves too.

Importing starts no Codex turn: Codex runs only when you resume the thread. The Claude session is
not compacted or changed.

## Install

Requires the Codex plugin (`codex@openai-codex`), declared as a dependency.

```sh
claude plugin marketplace add t04dJ14n9/cc-handover-codex
claude plugin install cc-handover-codex@cc-handover-codex
```

For development: `claude --plugin-dir <path to this repo>`.

## Tests

`python3 -I -m unittest discover -s tests` (synthetic transcripts only). Design notes: `PLAN.md`.
