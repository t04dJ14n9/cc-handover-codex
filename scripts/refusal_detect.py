"""Stop hook: record a safeguard refusal so /cc-handover-codex:handoff can pass it to Codex.

Never blocks the turn: every error exits 0 without output.
"""

import contextlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HOME = Path(os.environ.get("REFUSAL_HANDOFF_HOME", Path.home() / ".claude/handoff"))
TAIL_BYTES = 4 << 20
ALERT = (
    "Claude declined this turn. Type /cc-handover-codex:handoff to continue it in Codex."
)
STAGING = "Claude declined this turn. Staging it in Codex; type /cc-handover-codex:handoff for the resume command."


def last_assistant(path: str) -> tuple[dict | None, int]:
    """Return the last assistant entry and the transcript size, or None if the tail is unreadable."""
    with open(path, "rb") as f:
        size = f.seek(0, 2)
        f.seek(max(0, size - TAIL_BYTES))
        data = f.read()
    lines = data.split(b"\n")
    if size > TAIL_BYTES:
        lines = lines[1:]  # the first line may start mid-record
    seen_last = False
    for raw in reversed(lines):
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            if not seen_last:
                # last record still being written: unknown, never fall back
                return None, size
            continue
        seen_last = True
        if entry.get("type") == "assistant":
            return entry, size
    return None, size


def debug_log(inp: dict) -> None:
    """Step 0 probe: log what the hook sees, metadata only."""
    log = os.environ.get("REFUSAL_HANDOFF_DEBUG")
    if not log:
        return
    entry, _ = last_assistant(inp["transcript_path"])
    m = (entry or {}).get("message", {})
    tail = [
        (entry or {}).get("uuid"),
        m.get("stop_reason"),
        (entry or {}).get("timestamp"),
    ]
    record = {
        "at": time.time(),
        "event": inp.get("hook_event_name"),
        "error": inp.get("error"),
        "stdin_keys": sorted(inp),
        "tail": tail,
    }
    with open(log, "a") as f:
        f.write(json.dumps(record) + "\n")


def record(inp: dict, key: str, size: int, kind: str, in_transcript: bool) -> bool:
    """Write the pending state once per key; False if it was already recorded."""
    session_dir = HOME / "state" / inp["session_id"]
    session_dir.mkdir(parents=True, exist_ok=True)
    if any(session_dir.glob(f"{key}.*")):
        return False  # already recorded (pending, claimed or done)
    state = {
        "session_id": inp["session_id"],
        "transcript_path": inp["transcript_path"],
        "cwd": inp.get("cwd") or os.getcwd(),
        "kind": kind,
        "refusal_key": key,
        "key_in_transcript": in_transcript,
        "transcript_bytes": size,
        "detected_at": time.time(),
    }
    tmp = session_dir / f".{key}.tmp"
    tmp.write_text(json.dumps(state))
    tmp.rename(session_dir / f"{key}.json")
    return True


def stage(session_id: str) -> None:
    handoff = Path(__file__).with_name("handoff.py")
    subprocess.Popen(  # detached: the import must not hold up the turn
        [sys.executable, "-I", str(handoff), session_id, "--quiet"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def on_stop(inp: dict) -> None:
    entry, size = last_assistant(inp["transcript_path"])
    if not entry or entry["message"].get("stop_reason") != "refusal":
        return
    key = entry["message"].get("id") or entry["uuid"]
    if not record(inp, key, size, "refusal", True):
        return
    if (HOME / "autostage").exists():
        stage(inp["session_id"])
        print(json.dumps({"systemMessage": STAGING}))
    else:
        print(json.dumps({"systemMessage": ALERT}))


def on_stop_failure(inp: dict) -> None:
    """API error ended the turn. Output is ignored here, so stage right away."""
    error = inp.get("error")
    entry, size = last_assistant(inp["transcript_path"])
    if error == "rate_limit":
        kind = "limit"
    elif error == "invalid_request" and (
        (entry and entry["message"].get("stop_reason") == "refusal")
        or "safeguards" in str(inp.get("last_assistant_message", ""))
    ):
        kind = "refusal"
    else:
        return
    if entry and entry.get("isApiErrorMessage"):
        key, in_transcript = entry["uuid"], True
    else:  # error entry not written yet: cut at the current size
        key, in_transcript = f"{error}-{int(time.time())}", False
    if record(inp, key, size, kind, in_transcript):
        stage(inp["session_id"])


def on_prompt(inp: dict) -> None:
    """Announce hand-offs staged since the last prompt (StopFailure cannot show messages)."""
    lines = []
    for done in (HOME / "state" / inp["session_id"]).glob("*.done"):
        state = json.loads(done.read_text())
        if state.get("announced"):
            continue
        reason = "hit a usage limit" if state.get("kind") == "limit" else "was declined"
        lines.append(
            f"The last turn {reason}; Codex thread ready: codex resume {state['thread_id']}"
        )
        state["announced"] = True
        done.write_text(json.dumps(state))
    if lines:
        print(json.dumps({"systemMessage": "\n".join(lines)}))


def main() -> None:
    inp = json.load(sys.stdin)
    debug_log(inp)
    event = inp.get("hook_event_name", "Stop")
    if event == "StopFailure":
        on_stop_failure(inp)
    elif event == "UserPromptSubmit":
        on_prompt(inp)
    else:
        on_stop(inp)


if __name__ == "__main__":
    with contextlib.suppress(Exception):  # a hook must never break the turn
        main()
    sys.exit(0)
