"""The token measurement of the feedback burn, run on a synthetic transcript tree.

`usl_feedback_tokens` on a Product Feedback card is written from what
`.claude/skills/usl-lead-review/tokens.py` prints. The lead review and the merge train
run that file as it is, so these tests run the same file in a subprocess. Its logic
changed three times on 2026-12-21 (pull request #668, card 3860) with nothing to catch
a regression, and a wrong count goes straight into a production field.

Every test writes its own transcripts and ledger to a temporary directory and points the
script at them through USL_TRANSCRIPTS and USL_LEDGER, so no real transcript or ledger
is read. The data is synthetic.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".claude" / "skills" / "usl-lead-review" / "tokens.py"
CONDUCTOR = "11111111-conductor"  # the session a workflow agent finds in CLAUDE_CODE_SESSION_ID
OTHER = "22222222-other-session"


class TranscriptTree:
    """Workflow transcripts and a ledger, laid out as Claude Code and the burn write them."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.root = base / "projects" / "-Users-example-odoo"
        self.ledger = base / "ledger.jsonl"
        self.clock = 1_766_000_000  # each transcript is written one minute after the last

    def agent(self, agent_id: str, label: str, messages, *, phase: str = "Deliver",
              session: str = CONDUCTOR, run: str = "wf_new") -> None:
        """One agent's transcript; `messages` holds (message id, output tokens, lines)."""
        folder = self.root / session / "subagents" / "workflows" / run
        folder.mkdir(parents=True, exist_ok=True)
        meta = {"description": label, "workflowPhase": phase}
        (folder / f"agent-{agent_id}.meta.json").write_text(json.dumps(meta), encoding="utf-8")
        records = [{"type": "user", "uuid": f"{agent_id}-prompt",
                    "message": {"role": "user", "content": "synthetic prompt"}}]
        for message_id, output, lines in messages:
            usage = {"output_tokens": output, "input_tokens": 1,
                     "cache_creation_input_tokens": 10, "cache_read_input_tokens": 100}
            # Claude Code writes each content block of one message on its own line,
            # with its own uuid and the message's id and usage repeated.
            records += [{"type": "assistant", "uuid": f"{agent_id}-{message_id}-{line}",
                         "message": {"id": message_id, "role": "assistant", "usage": usage}}
                        for line in range(lines)]
        transcript = folder / f"agent-{agent_id}.jsonl"
        transcript.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        self.clock += 60
        os.utime(transcript, (self.clock, self.clock))

    def row(self, **fields) -> None:
        with self.ledger.open("a", encoding="utf-8") as ledger:
            ledger.write(json.dumps(fields) + "\n")

    def measure(self, *arguments: str, session: str | None = CONDUCTOR) -> dict:
        """Run the script as the agents do and return the JSON of its last line."""
        environment = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.base),
            "USL_TRANSCRIPTS": str(self.root),
            "USL_LEDGER": str(self.ledger),
        }
        if session is not None:
            environment["CLAUDE_CODE_SESSION_ID"] = session
        result = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), *arguments],
            env=environment, capture_output=True, text=True, check=False,
        )
        if result.returncode:
            raise AssertionError(f"tokens.py exited {result.returncode}: {result.stderr}")
        return json.loads(result.stdout.splitlines()[-1])


class TokenMeasurementTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tree = TranscriptTree(Path(directory.name))

    def test_a_message_written_on_several_lines_counts_once(self) -> None:
        self.tree.agent("a1", "deliver:card-slug", [("msg_1", 100, 3), ("msg_2", 50, 1)])

        measured = self.tree.measure("100", "card-slug")

        self.assertEqual(measured["tokens"], 150, "msg_1 sits on three lines and counts once")
        self.assertEqual(measured["tokens_detail"], {
            "output_tokens": 150, "input_tokens": 2,
            "cache_creation_input_tokens": 20, "cache_read_input_tokens": 200,
        })
        self.assertEqual(measured["tokens_agents"], {"a1": [150, 2, 20, 200]})
        self.assertEqual(
            (measured["tokens_source"], measured["tokens_unit"]), ("measured", "output"))

    def test_a_checkpoint_for_the_card_is_subtracted_and_one_for_another_card_is_not(
            self) -> None:
        self.tree.agent("a1", "deliver:card-slug", [("msg_1", 400, 1)])
        self.tree.agent("a2", "review:card-slug", [("msg_2", 300, 1)])
        self.tree.agent("a3", "fresh-review:card-slug", [("msg_3", 200, 1)])
        # A row names its card in "card", "cards" or "task"; each one is a checkpoint.
        self.tree.row(card=100, tokens_agents={"a1": [150, 1, 10, 100]})
        self.tree.row(cards=[100, 101], tokens_agents={"a2": [100, 1, 10, 100]})
        self.tree.row(task=100, tokens_agents={"a3": [50, 1, 10, 100]})
        # Another card that shares the agents took everything: that is not card 100's.
        self.tree.row(card=200, tokens_agents={
            "a1": [400, 1, 10, 100], "a2": [300, 1, 10, 100], "a3": [200, 1, 10, 100]})

        measured = self.tree.measure("100", "card-slug")

        self.assertEqual(measured["tokens"], (400 - 150) + (300 - 100) + (200 - 50))
        self.assertEqual(measured["tokens_agents"], {
            "a1": [400, 1, 10, 100], "a2": [300, 1, 10, 100], "a3": [200, 1, 10, 100]})

    def test_a_dash_applies_every_ledger_row(self) -> None:
        self.tree.agent("q1", "queue", [("msg_1", 1000, 1)], phase="Merge train")
        self.tree.row(card=100, tokens_agents={"q1": [300, 1, 10, 100]})
        self.tree.row(cards=[200, 201], tokens_agents={"q1": [600, 1, 10, 100]})

        self.assertEqual(self.tree.measure("-", "=queue")["tokens"], 1000 - 600)
        self.assertEqual(self.tree.measure("100", "=queue")["tokens"], 1000 - 300)

    def test_equals_selectors_take_only_the_newest_run_of_the_conductor_session(
            self) -> None:
        # An earlier run of the same conductor landed its batch: queue, land queue, Land.
        self.tree.agent("old-queue", "queue", [("msg_1", 1, 1)],
                        phase="Merge train", run="wf_old")
        self.tree.agent("old-land-queue", "land queue", [("msg_2", 2, 1)],
                        phase="Merge train", run="wf_old")
        self.tree.agent("old-land", "Follow /skills/usl-merge-train/SKILL.md for batch",
                        [("msg_3", 4, 1)], phase="Land", run="wf_old")
        # This run has queued its batch; its Land phase has not started.
        self.tree.agent("first-queue", "queue", [("msg_4", 8, 1)], phase="Merge train")
        self.tree.agent("queue", "queue", [("msg_5", 16, 1)], phase="Merge train")
        self.tree.agent("land-queue", "land queue", [("msg_6", 32, 1)], phase="Merge train")
        # Another conductor session wrote the newest transcripts of all.
        self.tree.agent("foreign-queue", "queue", [("msg_7", 64, 1)],
                        phase="Merge train", session=OTHER, run="wf_foreign")
        self.tree.agent("foreign-land", "Follow /skills/usl-merge-train/SKILL.md for batch",
                        [("msg_8", 128, 1)], phase="Land", session=OTHER, run="wf_foreign")

        measured = self.tree.measure("-", "=queue", "=land queue", "=Land")

        self.assertEqual(set(measured["tokens_agents"]), {"queue", "land-queue"})
        self.assertEqual(measured["tokens"], 16 + 32)

        outside_a_workflow = self.tree.measure("-", "=queue", "=land queue", "=Land",
                                               session=None)
        self.assertEqual(outside_a_workflow["tokens_source"], "unmeasured")

    def test_no_match_prints_null_and_unmeasured(self) -> None:
        self.tree.agent("a1", "deliver:card-slug", [("msg_1", 100, 1)])
        self.tree.agent("a2", "fix:#70", [("msg_2", 100, 1)], phase="Merge train")

        measured = self.tree.measure("100", "other-slug", "#7")

        self.assertIsNone(measured["tokens"])
        self.assertEqual(measured["tokens_source"], "unmeasured")
        self.assertEqual(measured["tokens_agents"], {})
        self.assertEqual(set(measured["tokens_detail"].values()), {0})


if __name__ == "__main__":
    unittest.main()
