"""Tests on synthetic transcripts only. Run: python3 -I -m unittest discover -s tests"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
FAKE_COMPANION = """
import fs from "node:fs";
const args = process.argv.slice(2);
fs.appendFileSync(process.env.FAKE_LOG, JSON.stringify(args) + "\\n");
if (process.env.FAKE_FAIL) { console.error("boom"); process.exit(1); }
console.log(JSON.stringify({ threadId: "thread-1" }));
"""


def entry(kind, stop=None, mid=None, uuid="u"):
    e = {"type": kind, "uuid": uuid}
    if kind == "assistant":
        e["message"] = {
            "id": mid,
            "stop_reason": stop,
            "content": [{"type": "text", "text": "x"}],
        }
    return json.dumps(e)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.transcript = self.tmp / "s.jsonl"
        self.codex = self.tmp / "codex"
        (self.codex / "scripts").mkdir(parents=True)
        (self.codex / "scripts/codex-companion.mjs").write_text(FAKE_COMPANION)
        self.env = {
            **os.environ,
            "REFUSAL_HANDOFF_HOME": str(self.tmp / "home"),
            "REFUSAL_HANDOFF_PROJECTS": str(self.tmp / "projects"),
            "REFUSAL_HANDOFF_CODEX_ROOT": str(self.codex),
            "FAKE_LOG": str(self.tmp / "calls.log"),
        }

    def write(self, *lines, partial=""):
        self.transcript.write_text("".join(line + "\n" for line in lines) + partial)

    def stop(self, **extra):
        inp = {
            "session_id": "S",
            "transcript_path": str(self.transcript),
            "cwd": str(self.tmp),
            **extra,
        }
        run = subprocess.run(
            [sys.executable, "-I", str(SCRIPTS / "refusal_detect.py")],
            input=json.dumps(inp),
            check=False,
            capture_output=True,
            text=True,
            env=self.env,
        )
        self.assertEqual(run.returncode, 0)
        return run.stdout

    def handoff(self, *args, **env):
        return subprocess.run(
            [sys.executable, "-I", str(SCRIPTS / "handoff.py"), "S", *args],
            check=False,
            capture_output=True,
            text=True,
            env={**self.env, **env},
        )


class Detector(Base):
    def test_refusal_alerts_once(self):
        self.write(
            entry("user"), entry("assistant", "refusal", "m1"), '{"type":"cost-state"}'
        )
        self.assertIn("handoff", self.stop())
        self.assertEqual(self.stop(), "")  # same refusal, later stop: no re-alert

    def test_normal_turns_are_silent(self):
        for stop in ("end_turn", "tool_use", "max_tokens", None):
            self.write(entry("assistant", stop, "m"))
            self.assertEqual(self.stop(), "", stop)

    def test_refusal_then_normal_turn_is_silent(self):
        self.write(
            entry("assistant", "refusal", "m1"),
            entry("user"),
            entry("assistant", "end_turn", "m2"),
        )
        self.assertEqual(self.stop(), "")

    def test_partial_last_line_never_falls_back(self):
        self.write(entry("assistant", "refusal", "m1"), partial='{"type":"assist')
        self.assertEqual(self.stop(), "")

    def test_stop_hook_active_still_alerts(self):
        self.write(entry("assistant", "refusal", "m1"))
        self.assertIn("handoff", self.stop(stop_hook_active=True))

    def test_bad_input_exits_quietly(self):
        run = subprocess.run(
            [sys.executable, "-I", str(SCRIPTS / "refusal_detect.py")],
            input="not json",
            check=False,
            capture_output=True,
            text=True,
            env=self.env,
        )
        self.assertEqual((run.returncode, run.stdout, run.stderr), (0, "", ""))


class Failure(Base):
    def api_error(self, error, stop="stop_sequence"):
        e = json.loads(entry("assistant", stop, "msg_synth", uuid="err-1"))
        e["isApiErrorMessage"], e["error"] = True, error
        return json.dumps(e)

    def wait_done(self):
        for _ in range(50):
            if list((self.tmp / "home/state/S").glob("*.done")):
                return
            time.sleep(0.1)
        self.fail("auto-stage did not finish")

    def test_rate_limit_stages_and_announces(self):
        self.write(entry("user"), self.api_error("rate_limit"))
        self.assertEqual(
            self.stop(hook_event_name="StopFailure", error="rate_limit"), ""
        )
        self.wait_done()
        self.assertEqual((self.tmp / "home/latest").read_text().strip(), "thread-1")
        msg = self.stop(hook_event_name="UserPromptSubmit")
        self.assertIn("usage limit", msg)
        self.assertIn("codex resume thread-1", msg)
        self.assertEqual(
            self.stop(hook_event_name="UserPromptSubmit"), ""
        )  # announced once

    def test_safeguard_api_error_stages(self):
        self.write(entry("user"), self.api_error("invalid_request", "refusal"))
        self.stop(hook_event_name="StopFailure", error="invalid_request")
        self.wait_done()
        self.assertIn("declined", self.stop(hook_event_name="UserPromptSubmit"))

    def test_error_entry_not_written_yet(self):
        self.write(entry("user"))
        self.stop(hook_event_name="StopFailure", error="rate_limit")
        self.wait_done()

    def test_other_errors_ignored(self):
        self.write(entry("user"), self.api_error("invalid_request"))
        self.stop(hook_event_name="StopFailure", error="invalid_request")
        self.stop(hook_event_name="StopFailure", error="server_error")
        self.assertFalse((self.tmp / "home/state").exists())


class Helper(Base):
    def test_transfer_snapshot_and_rerun(self):
        self.write(entry("user"), entry("assistant", "refusal", "m1"))
        self.stop()
        with self.transcript.open(
            "a"
        ) as f:  # the session keeps growing after the refusal
            f.write(entry("user", uuid="later") + "\n")
        run = self.handoff()
        self.assertEqual(run.returncode, 0, run.stdout)
        self.assertIn("codex resume thread-1", run.stdout)
        snap = self.tmp / "projects/_handoff/S-m1.jsonl"
        self.assertNotIn(b"later", snap.read_bytes())
        self.assertTrue(snap.read_bytes().endswith(b"\n"))
        rerun = (
            self.handoff()
        )  # nothing pending: report the finished hand-off, no second import
        self.assertIn("thread-1", rerun.stdout)
        self.assertEqual(len((self.tmp / "calls.log").read_text().splitlines()), 1)

    def test_failure_stays_retryable(self):
        self.write(entry("assistant", "refusal", "m1"))
        self.stop()
        self.assertIn("Hand-off failed", self.handoff(FAKE_FAIL="1").stdout)
        self.assertEqual(self.handoff().returncode, 0)

    def test_nothing_pending(self):
        self.assertIn("No refused turn", self.handoff().stdout)

    def test_autostage(self):
        (self.tmp / "home").mkdir()
        (self.tmp / "home/autostage").touch()
        self.write(entry("assistant", "refusal", "m1"))
        self.assertIn("Staging", self.stop())
        for _ in range(50):
            if list((self.tmp / "home/state/S").glob("*.done")):
                break
            time.sleep(0.1)
        self.assertIn("thread-1", self.handoff().stdout)


if __name__ == "__main__":
    unittest.main()
