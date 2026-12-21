from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from operations.qualification_plan import affected_modules, all_modules, changed_paths, touches_web_suite


def inventory() -> dict:
    modules = {
        "foundation": {
            "version": "1.0",
            "dependencies": [],
            "source_sha256": "a" * 64,
            "stored_model_sha256": "b" * 64,
        },
        "dependent": {
            "version": "1.0",
            "dependencies": ["foundation"],
            "source_sha256": "c" * 64,
            "stored_model_sha256": "d" * 64,
        },
        "unrelated": {
            "version": "1.0",
            "dependencies": [],
            "source_sha256": "e" * 64,
            "stored_model_sha256": "f" * 64,
        },
    }
    canonical = json.dumps(modules, sort_keys=True, separators=(",", ":"))
    return {
        "schema": "usl-module-inventory/v1",
        "modules": modules,
        "sha256": hashlib.sha256(canonical.encode()).hexdigest(),
    }


class QualificationPlanTests(unittest.TestCase):
    def test_all_modules_selects_every_owned_suite(self):
        self.assertEqual(
            all_modules(inventory()),
            ["dependent", "foundation", "unrelated"],
        )

    def test_changed_module_includes_reverse_dependencies(self):
        self.assertEqual(
            affected_modules(["custom-addons/foundation/models/item.py"], inventory()),
            ["dependent", "foundation"],
        )

    def test_changed_dependent_does_not_select_dependency(self):
        self.assertEqual(
            affected_modules(["custom-addons/dependent/views/item.xml"], inventory()),
            ["dependent"],
        )

    def test_foundation_change_selects_every_module(self):
        self.assertEqual(
            affected_modules(["odoo/orm/models.py"], inventory()),
            ["dependent", "foundation", "unrelated"],
        )

    def test_non_runtime_change_selects_no_module(self):
        self.assertEqual(affected_modules(["docs/operations/readme.md"], inventory()), [])


class WebSuiteSelectionTests(unittest.TestCase):
    def test_core_web_changes_select_the_suite(self):
        self.assertTrue(touches_web_suite(["addons/web/static/src/core/foo.js"]))
        self.assertTrue(touches_web_suite(["README.md", "addons/web/__manifest__.py"]))

    def test_other_paths_do_not(self):
        self.assertFalse(touches_web_suite([]))
        self.assertFalse(touches_web_suite(["addons/web_tour/static/src/a.js"]))
        self.assertFalse(touches_web_suite(["addons/mail/static/src/a.js"]))
        self.assertFalse(touches_web_suite(["custom-addons/web/models/a.py", "docs/addons/web/x.md"]))


class ChangedPathsTests(unittest.TestCase):
    def test_a_file_moved_out_of_addons_web_still_selects_the_suite(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)

            def git(*arguments):
                subprocess.run(
                    ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments],
                    cwd=repo, check=True, capture_output=True,
                )

            git("init", "-q")
            (repo / "addons/web/static/src").mkdir(parents=True)
            (repo / "addons/mail/static/src").mkdir(parents=True)
            content = "".join(f"line {number}\n" for number in range(40))
            (repo / "addons/web/static/src/widget.js").write_text(content)
            git("add", "-A")
            git("commit", "-q", "-m", "base")
            base = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
            ).stdout.strip()
            git("mv", "addons/web/static/src/widget.js", "addons/mail/static/src/widget.js")
            git("commit", "-q", "-m", "move")
            paths = changed_paths(base, "HEAD", repo)
            self.assertIn("addons/web/static/src/widget.js", paths)
            self.assertIn("addons/mail/static/src/widget.js", paths)
            self.assertTrue(touches_web_suite(paths))


class MergeCommitSelectionTests(unittest.TestCase):
    """The tested commit is a merge; its first parent is the current staging tip."""

    def merge(self, head_changes_web: bool) -> list[str]:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)

            def git(*arguments):
                return subprocess.run(
                    ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments],
                    cwd=repo, check=True, capture_output=True, text=True,
                ).stdout.strip()

            def write(path, text):
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                (repo / path).write_text(text)

            git("init", "-q", "-b", "staging")
            write("addons/web/static/src/a.js", "one\n")
            write("docs/note.md", "one\n")
            git("add", "-A")
            git("commit", "-q", "-m", "base")
            git("checkout", "-q", "-b", "pr")
            write("docs/note.md", "pull request\n")
            if head_changes_web:
                write("addons/web/static/src/b.js", "new\n")
            git("add", "-A")
            git("commit", "-q", "-m", "head")
            git("checkout", "-q", "staging")
            write("addons/web/static/src/a.js", "staging moved\n")
            git("add", "-A")
            git("commit", "-q", "-m", "staging advances with an addons/web change")
            git("merge", "-q", "--no-ff", "-m", "merge", "pr")
            return changed_paths("HEAD^1", "HEAD", repo)

    def test_staging_moving_does_not_select_the_suite(self):
        paths = self.merge(head_changes_web=False)
        self.assertEqual(paths, ["docs/note.md"])
        self.assertFalse(touches_web_suite(paths))

    def test_a_pull_request_changing_addons_web_selects_it(self):
        self.assertTrue(touches_web_suite(self.merge(head_changes_web=True)))


if __name__ == "__main__":
    unittest.main()
