from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from operations.docs import evidence as docs_evidence, load_viewer_tool
from operations.docs import generate as docs_generate

PNG_A = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de0000000c"
    "49444154789c63606060000000040001f61738550000000049454e44ae426082",
)
PNG_B = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de0000000c"
    "49444154789c63f8ffff3f0005fe02fe0def46b80000000049454e44ae426082",
)
COMMIT = "0801ff5b7cf6a1b2c3d4e5f60718293a4b5c6d7e"


def write_record(root, *, journey="match-a-line", viewport="desktop", png=PNG_A, page_type="how-to"):
    directory = Path(root) / "tour_match" / viewport
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "01-open.png").write_bytes(png)
    record = {
        "schema": docs_generate.RECORD_SCHEMA,
        "journey": journey,
        "tour": "tour_match",
        "type": page_type,
        "title": "Match a line",
        "description": "Match a bank line.",
        "persona": "accountant",
        "lang": "en",
        "viewport": viewport,
        "viewport_size": "1366x768",
        "source_test": "odoo.addons.usl_accounting.tests.test_journeys.TestJourneys.test_match",
        "source_test_file": {"path": "custom-addons/usl_accounting/tests/test_journeys.py", "line": 12},
        "source_tour_file": {
            "path": "custom-addons/usl_accounting/static/tests/tours/match.js",
            "line": 3,
            "steps": {"open": 5, "not_documented": 8},
        },
        "login": "acc",
        "started": "2026-09-08T10:00:00Z",
        "finished": "2026-09-08T10:00:30Z",
        "status": "success",
        "git_commit": COMMIT,
        "chromium": "Chrome/152",
        "module_versions": {"usl_docs": "saas~19.3.1.0.0"},
        "steps": [
            {"index": 1, "id": "open", "text": "Open **Journals**. Then wait.", "assertion": "Journals open",
             "screenshot": {"file": "01-open.png", "sha256": hashlib.sha256(png).hexdigest(), "bytes": len(png)}},
            {"index": 2, "id": "pick", "text": "Pick a line.", "assertion": "", "screenshot": None},
        ],
    }
    (directory / "journey.json").write_text(json.dumps(record), encoding="utf-8")
    return record


class DocsGenerateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.records = Path(self.tmp.name) / "records"
        self.docs = Path(self.tmp.name) / "users"
        self.docs.mkdir()

    def test_a_record_renders_a_deterministic_page_and_its_images(self):
        write_record(self.records)
        written = docs_generate.render_all(self.records, self.docs)
        self.assertEqual(
            sorted(path.relative_to(self.docs).as_posix() for path in written),
            ["how-to/match-a-line.md", "how-to/match-a-line/01-open.png", "how-to/match-a-line/journey.json"],
        )
        sidecar = json.loads((self.docs / "how-to" / "match-a-line" / "journey.json").read_text(encoding="utf-8"))
        self.assertEqual(sidecar["schema"], "usl-docs-journey-sidecar/v1")
        self.assertEqual(sidecar["steps"][0]["screenshot"], "01-open.png")
        self.assertEqual(sidecar["steps"][0]["sha256"], hashlib.sha256(PNG_A).hexdigest())
        self.assertNotIn("started", sidecar)
        self.assertEqual(sidecar["source_test_file"], {"path": "custom-addons/usl_accounting/tests/test_journeys.py"})
        self.assertEqual(sidecar["source_tour_file"], {"path": "custom-addons/usl_accounting/static/tests/tours/match.js"})
        page = (self.docs / "how-to" / "match-a-line.md").read_text(encoding="utf-8")
        self.assertTrue(page.startswith("---\ntitle: Match a line\ntype: how-to\n"))
        self.assertIn("journey: match-a-line\n", page)
        self.assertIn("source:\n  - custom-addons/usl_accounting/tests/test_journeys.py\n", page)
        self.assertIn(f"screenshot_01-open_png: {hashlib.sha256(PNG_A).hexdigest()}\n", page)
        self.assertIn("generated: true\n", page)
        self.assertIn("1. Open **Journals**. Then wait.\n\n   ![Open Journals](match-a-line/01-open.png)\n\n2. Pick a line.\n", page)
        self.assertEqual(docs_generate.render_all(self.records, self.docs), [], "a second render changes nothing")
        self.assertEqual(docs_generate.check_all(self.records, self.docs), [])

    def test_the_screen_and_app_of_a_journey_follow_the_persona(self):
        record = write_record(self.records)
        record["url_path"] = "/odoo/accounting"
        record["app"] = "Accounting"
        record["models"] = ["account.move", "account.bank.statement.line"]
        (self.records / "tour_match" / "desktop" / "journey.json").write_text(json.dumps(record), encoding="utf-8")
        docs_generate.render_all(self.records, self.docs)
        page = (self.docs / "how-to" / "match-a-line.md").read_text(encoding="utf-8")
        self.assertIn(
            "persona: accountant\napp: Accounting\nmodels:\n  - account.move\n  - account.bank.statement.line\n"
            "screen: /odoo/accounting\njourney: match-a-line\n",
            page,
        )
        self.assertEqual(docs_generate.check_all(self.records, self.docs), [])
        record["models"] = []
        record["app"] = ""
        (self.records / "tour_match" / "desktop" / "journey.json").write_text(json.dumps(record), encoding="utf-8")
        docs_generate.render_all(self.records, self.docs)
        page = (self.docs / "how-to" / "match-a-line.md").read_text(encoding="utf-8")
        self.assertIn("persona: accountant\nscreen: /odoo/accounting\njourney: match-a-line\n", page, "empty keys are omitted")

    def test_named_tutorials_coexist_with_the_accounting_landing_page(self):
        landing = self.docs / "TUTORIAL.md"
        self.docs.mkdir(exist_ok=True)
        landing.write_text("Accounting tour", encoding="utf-8")
        for on_disk, slug, lang in (
            ("first", "your-first-batch", "en"),
            ("premier", "votre-premier-lot", "fr"),
        ):
            records = self.records / on_disk
            data = write_record(records, journey=slug, page_type="tutorial")
            data.update(named_tutorial=True, lang=lang)
            if lang == "fr":
                data["translation_of"] = "tutorial/your-first-batch.md"
            (records / "tour_match/desktop/journey.json").write_text(json.dumps(data), encoding="utf-8")
            docs_generate.render_all(records, self.docs)
            self.assertIn(f"]({slug}/01-open.png)", (self.docs / "tutorial" / f"{slug}.md").read_text())
        self.assertEqual(landing.read_text(), "Accounting tour")
        self.assertIn("translation_of: tutorial/your-first-batch.md", (self.docs / "tutorial/votre-premier-lot.md").read_text())

    def test_a_tutorial_renders_at_the_root(self):
        write_record(self.records, journey="tour", page_type="tutorial")
        docs_generate.render_all(self.records, self.docs)
        page = (self.docs / "TUTORIAL.md").read_text(encoding="utf-8")
        self.assertIn("![Open Journals](tutorial/tour/01-open.png)", page)
        self.assertTrue((self.docs / "tutorial" / "tour" / "01-open.png").exists())

    def test_translation_keeps_the_original_page_and_its_evidence(self):
        for page_type, original_path, translated_path in (
            ("how-to", "how-to/match-a-line.md", "how-to/rapprocher-une-ligne.md"),
            ("tutorial", "TUTORIAL.md", "tutorial/rapprocher-une-ligne.md"),
        ):
            with self.subTest(page_type=page_type):
                records = self.records / page_type
                write_record(records, page_type=page_type)
                variant = write_record(records / "fr", journey="rapprocher-une-ligne", page_type=page_type)
                variant.update(lang="fr", translation_of=original_path, title="Rapprocher une ligne")
                (records / "fr/tour_match/desktop/journey.json").write_text(json.dumps(variant), encoding="utf-8")
                docs_generate.render_all(records, self.docs)
                self.assertIn("lang: en", (self.docs / original_path).read_text())
                translated = (self.docs / translated_path).read_text()
                self.assertIn(f"translation_of: {original_path}", translated)
                self.assertIn("lang: fr", translated)
                self.assertIn("](rapprocher-une-ligne/01-open.png)", translated)
                self.assertEqual(docs_generate.check_all(records, self.docs), [])

    def test_the_check_reports_a_stale_page_and_a_changed_screen(self):
        write_record(self.records)
        self.assertEqual(
            [problem for _path, problem in docs_generate.check_all(self.records, self.docs)],
            ["missing; run `make docs`"] * 3,
        )
        docs_generate.render_all(self.records, self.docs)
        write_record(self.records, png=PNG_B)
        findings = docs_generate.check_all(self.records, self.docs)
        self.assertEqual(len(findings), 3, findings)
        self.assertIn("differs from what the journey produces", findings[0][1])
        self.assertIn("the screen changed materially", findings[1][1])
        self.assertTrue(findings[2][0].endswith("journey.json"), "the sidecar carries the new digest too")

    def test_legacy_sidecar_ignores_only_source_line_movement(self):
        record = write_record(self.records)
        record["source_test_file"] = {
            "path": "custom-addons/usl_accounting/tests/test_journeys.py", "line": 12,
        }
        record["source_tour_file"] = {
            "path": "custom-addons/usl_accounting/static/tests/tours/match.js",
            "line": 3, "steps": {"open": 5},
        }
        record_path = self.records / "tour_match/desktop/journey.json"
        record_path.write_text(json.dumps(record), encoding="utf-8")
        docs_generate.render_all(self.records, self.docs)
        sidecar_path = self.docs / "how-to/match-a-line/journey.json"
        sidecar = json.loads(sidecar_path.read_bytes())
        for key in ("source_test_file", "source_tour_file"):
            sidecar[key] = dict(record[key])
        legacy = json.dumps(sidecar, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        sidecar_path.write_text(legacy, encoding="utf-8")

        record["source_test_file"]["line"] = 52
        record["source_tour_file"].update(line=9, steps={"open": 16})
        record_path.write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual(docs_generate.check_all(self.records, self.docs), [])
        self.assertEqual(docs_generate.render_all(self.records, self.docs), [])
        self.assertEqual(sidecar_path.read_text(encoding="utf-8"), legacy)

        for field, value in (
            ("source_test_file", {"path": "different.py", "line": 52}),
            ("source_test_file", "malformed"),
            ("source_test_file", {**record["source_test_file"], "line": True}),
            ("source_test_file", {**record["source_test_file"], "unknown": "value"}),
            ("source_tour_file", {**record["source_tour_file"], "steps": {"open": "16"}}),
            ("source_test", "a.different.test"),
            ("tour", "different_tour"),
            ("steps", [{**sidecar["steps"][0], "assertion": "A different condition"}]),
        ):
            with self.subTest(field=field, value=value):
                invalid = docs_generate._sidecar_json({**sidecar, field: value})
                sidecar_path.write_text(invalid, encoding="utf-8")
                self.assertEqual(
                    [path for path, _ in docs_generate.check_all(self.records, self.docs)],
                    [str(sidecar_path)],
                )

    def test_source_lines_stay_with_the_selected_tour_and_omit_ambiguity(self):
        locations = load_viewer_tool("source_locations")
        source = """// Some other code.
registry.category("web_tour.tours").add("target", {
    steps: () => [
        {id: "first"},
        {id: "duplicate"},
        {id: "duplicate"},
    ],
});
registry.category("web_tour.tours").add("other", {
    steps: () => [
        {id: "separate"},
    ],
});
"""
        for added_lines in (0, 1, 3, 15):
            with self.subTest(added_lines=added_lines):
                shifted = "\n" * added_lines + source
                self.assertEqual(locations.locate_tour(shifted, "target"), (2 + added_lines, {"first": 4 + added_lines}))
                self.assertEqual(locations.locate_tour(shifted, "other"), (9 + added_lines, {"separate": 11 + added_lines}))
        repeated = source + '\ntours.add("target", {steps: () => []});'
        self.assertEqual(locations.locate_tour(repeated, "target"), (None, {}))
        commented = '/*\ntours.add("target", {steps: () => []});\n*/\n' + source
        self.assertEqual(locations.locate_tour(commented, "target"), (5, {"first": 7}))
        self.assertFalse(locations.valid_path("custom-addons/test/../other/tests/file.py", "test"))

    def test_shared_steps_never_link_to_an_unrelated_step_after_the_tour(self):
        locations = load_viewer_tool("source_locations")
        source = """const sharedStep = {id: "open"};
tours.add("target", {
    steps: () => [
        sharedStep,
    ],
});
const unrelated = {id: "open"};
"""
        self.assertEqual(locations.locate_tour(source, "target"), (2, {}))
        ambiguous = source.replace("    ],", '    ],\n    steps: () => [{id: "open"}],')
        self.assertEqual(locations.locate_tour(ambiguous, "target"), (2, {}))
        factory_argument = source.replace(
            "        sharedStep,",
            '        sharedStep,\n        makeStep({\n            id: "open",\n            trigger: ".close",\n        }),',
        )
        self.assertEqual(locations.locate_tour(factory_argument, "target"), (2, {}))

    def test_identical_bytes_never_count_as_different(self):
        self.assertFalse(docs_generate.materially_different(PNG_A, PNG_A))

    def test_a_journey_recorded_twice_is_refused(self):
        write_record(self.records)
        other = Path(self.tmp.name) / "records" / "tour_other" / "desktop"
        other.mkdir(parents=True)
        (other / "journey.json").write_text(
            (self.records / "tour_match" / "desktop" / "journey.json").read_text(encoding="utf-8"), encoding="utf-8",
        )
        with self.assertRaises(docs_generate.DocsGenerateError):
            docs_generate.load_records(self.records)


class DocsEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.records = Path(self.tmp.name) / "records"
        self.docs = Path(self.tmp.name) / "users"
        write_record(self.records)
        docs_generate.render_all(self.records, self.docs)

    def _build(self):
        return docs_evidence.build(
            self.records,
            repository="unstaticlabs/odoo",
            qualified_commit=COMMIT,
            workflow_run_id=42,
            run_url="https://github.com/unstaticlabs/odoo/actions/runs/42",
            committed_docs=self.docs,
        )

    def test_evidence_lists_every_journey_and_matches_committed_screens(self):
        payload = self._build()
        docs_evidence.validate(payload, qualified_commit=COMMIT, workflow_run_id=42)
        entry = payload["journeys"]["match-a-line"]
        self.assertEqual(entry["page"], "how-to/match-a-line.md")
        self.assertEqual(entry["viewports"], ["desktop"])
        self.assertEqual(entry["screenshots"][0]["match"], "exact")
        self.assertEqual(payload["mode"], "qualification")
        self.assertEqual(payload["chromium"], "Chrome/152")

    def test_a_tampered_body_or_wrong_run_is_refused(self):
        payload = self._build()
        with self.assertRaises(docs_evidence.DocsEvidenceError):
            docs_evidence.validate({**payload, "tested_at": "2020-01-01T00:00:00Z"})
        with self.assertRaises(docs_evidence.DocsEvidenceError):
            docs_evidence.validate(payload, workflow_run_id=43)
        with self.assertRaises(docs_evidence.DocsEvidenceError):
            docs_evidence.validate(payload, qualified_commit="f" * 40)

    def test_the_tree_binds_a_production_release_and_adoption_keeps_the_digest_valid(self):
        payload = docs_evidence.build(
            self.records,
            repository="unstaticlabs/odoo",
            qualified_commit=COMMIT,
            workflow_run_id=42,
            run_url="https://github.com/unstaticlabs/odoo/actions/runs/42",
            committed_docs=self.docs,
            qualified_tree="a" * 40,
        )
        docs_evidence.validate(payload, qualified_tree="a" * 40)
        with self.assertRaises(docs_evidence.DocsEvidenceError):
            docs_evidence.validate(payload, qualified_tree="b" * 40)
        adopted = docs_evidence.stamp_release(payload, "c" * 40)
        docs_evidence.validate(adopted, qualified_tree="a" * 40)
        self.assertEqual(adopted["release_commit"], "c" * 40)
        self.assertNotEqual(adopted["sha256"], payload["sha256"])
        with self.assertRaises(docs_evidence.DocsEvidenceError):
            docs_evidence.validate({**adopted, "release_commit": "d" * 40})
        # The release checks its own evidence by its commit, an adopted one by its stamp.
        docs_evidence.validate_release(payload, COMMIT)
        docs_evidence.validate_release(adopted, "c" * 40)
        for evidence, commit in ((payload, "c" * 40), (adopted, COMMIT)):
            with self.assertRaisesRegex(docs_evidence.DocsEvidenceError, "different commit"):
                docs_evidence.validate_release(evidence, commit)

    def test_a_recovery_release_proves_nothing_and_says_so(self):
        payload = docs_evidence.recovery(repository="unstaticlabs/odoo", commit=COMMIT)
        docs_evidence.validate(payload)
        self.assertEqual(payload["mode"], "recovery")
        self.assertEqual(payload["journeys"], {})
        self.assertIsNone(payload["workflow_run_id"])

    def test_round_trip_through_a_file(self):
        path = docs_evidence.dump(self._build(), Path(self.tmp.name) / "e" / "docs-evidence.json")
        self.assertEqual(docs_evidence.load(path)["qualified_commit"], COMMIT)


if __name__ == "__main__":
    unittest.main()
