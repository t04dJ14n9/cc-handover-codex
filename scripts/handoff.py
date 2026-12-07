"""Import the last refused turn of a Claude session into a Codex thread.

Usage: handoff.py <session_id> [--quiet]
Prints the `codex resume` command. Starts no Codex turn: the user resumes it.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

HOME = Path(os.environ.get("REFUSAL_HANDOFF_HOME", Path.home() / ".claude/handoff"))
PROJECTS = Path(
    os.environ.get("REFUSAL_HANDOFF_PROJECTS", Path.home() / ".claude/projects")
)
PLUGINS = Path.home() / ".claude/plugins/installed_plugins.json"


def codex_root(cwd: str) -> Path | None:
    if os.environ.get("REFUSAL_HANDOFF_CODEX_ROOT"):
        return Path(os.environ["REFUSAL_HANDOFF_CODEX_ROOT"])
    installs = (
        json.loads(PLUGINS.read_text()).get("plugins", {}).get("codex@openai-codex", [])
    )
    project = [
        i
        for i in installs
        if i.get("scope") == "project" and cwd.startswith(i.get("projectPath", "\0"))
    ]
    user = [i for i in installs if i.get("scope") == "user"]
    for i in project + user:
        if Path(i["installPath"]).is_dir():
            return Path(i["installPath"])
    return None


def snapshot(state: dict) -> Path:
    """Copy the transcript up to the refusal, cut at a line end, to a frozen file the plugin accepts."""
    with open(state["transcript_path"], "rb") as f:
        data = f.read(state["transcript_bytes"])
    data = data[: data.rfind(b"\n") + 1]
    if (
        state.get("key_in_transcript", True)
        and state["refusal_key"].encode() not in data
    ):
        raise RuntimeError("the refusal is not in the transcript snapshot")
    out = PROJECTS / "_handoff" / f"{state['session_id']}-{state['refusal_key']}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return out


def transfer(state: dict) -> str:
    root = codex_root(state["cwd"])
    if root is None:
        raise RuntimeError(
            "Codex plugin not found: claude plugin install codex@openai-codex"
        )
    cmd = ["node", str(root / "scripts/codex-companion.mjs"), "transfer"]
    cmd += ["--source", str(snapshot(state)), "--cwd", state["cwd"], "--json"]
    run = subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=600,
    )
    if run.returncode != 0:
        raise RuntimeError(
            run.stderr.strip()
            or run.stdout.strip()
            or f"transfer exited {run.returncode}"
        )
    return json.loads(run.stdout)["threadId"]


def report(state: dict) -> str:
    result = HOME / "results" / f"{state['thread_id']}.md"
    return (
        f"Codex thread: {state['thread_id']}\n"
        f"Resume it:    codex resume {state['thread_id']}\n"
        f"Ask Codex to write its result to {result}, then ask Claude to read that file."
    )


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--quiet"]
    session_id = (args[0] if args else "") or os.environ.get(
        "CLAUDE_CODE_SESSION_ID", ""
    )
    quiet = "--quiet" in sys.argv
    session_dir = HOME / "state" / session_id
    pending = sorted(session_dir.glob("*.json"), key=lambda p: p.stat().st_mtime)
    if not pending:
        done = sorted(session_dir.glob("*.done"), key=lambda p: p.stat().st_mtime)
        if done:
            print(report(json.loads(done[-1].read_text())))
            return 0
        if list(session_dir.glob("*.claimed")):
            print(
                "A hand-off for this session is still importing; run the command again shortly."
            )
            return 0
        print(f"No refused turn recorded for session {session_id or '(unknown)'}.")
        return 0
    claimed = pending[-1].with_suffix(".claimed")
    try:
        pending[-1].rename(claimed)
    except FileNotFoundError:
        print(
            "Another hand-off already took this refusal; run the command again for its result."
        )
        return 0
    state = json.loads(claimed.read_text())
    try:
        state["thread_id"] = transfer(state)
    except Exception as e:  # noqa: BLE001 - leave the refusal retryable on any failure
        claimed.rename(claimed.with_suffix(".json"))
        print(
            f"Hand-off failed, nothing changed; retry with /cc-handover-codex:handoff.\n{e}"
        )
        return 0
    (HOME / "results").mkdir(parents=True, exist_ok=True)
    claimed.write_text(json.dumps(state))
    (HOME / "latest").write_text(state["thread_id"] + "\n")
    claimed.rename(claimed.with_suffix(".done"))
    if not quiet:
        print(report(state))
    return 0


if __name__ == "__main__":
    sys.exit(main())
