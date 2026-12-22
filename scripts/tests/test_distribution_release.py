from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from operations.component_build import COMPONENTS, resolve


ROOT = Path(__file__).resolve().parents[2]


class DistributionReleaseWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workflow = (ROOT / ".github/workflows/product-image.yml").read_text(
            encoding="utf-8",
        )

    def test_all_external_actions_are_pinned(self) -> None:
        for workflow in (ROOT / ".github/workflows").glob("*.yml"):
            for line in workflow.read_text(encoding="utf-8").splitlines():
                if re.match(r"\s*uses:\s*", line):
                    target = line.split("uses:", 1)[1].strip()
                    if target.startswith("./"):
                        self.assertRegex(target, r"^\./\.github/workflows/.+\.yml$")
                    else:
                        self.assertRegex(
                            line,
                            r"uses:\s+[^@\s]+@[0-9a-f]{40}(?:\s+#.*)?$",
                            str(workflow),
                        )

    def test_release_components_are_content_addressed(self) -> None:
        components = resolve()["components"]
        self.assertEqual(set(components), set(COMPONENTS))
        for component in components.values():
            self.assertEqual(
                component["tag"],
                f"content-{component['input_sha256']}",
            )

    def test_workflow_builds_components_in_parallel_with_registry_cache(self) -> None:
        self.assertIn("matrix: ${{ fromJSON(needs.resolve.outputs.matrix) }}", self.workflow)
        self.assertIn("type=registry,ref=${{ matrix.image }}:buildcache", self.workflow)
        self.assertIn("mode=max", self.workflow)
        self.assertIn("type=gha,scope=${{ matrix.name }}", self.workflow)
        self.assertNotIn("cache-to: type=gha", self.workflow)

    def test_workflow_exports_layers_with_the_commit_timestamp(self) -> None:
        self.assertIn(
            "outputs: type=image,push=true,rewrite-timestamp=true",
            self.workflow,
        )
        self.assertIn(
            "SOURCE_DATE_EPOCH=${{ matrix.source_date_epoch }}",
            self.workflow,
        )
        self.assertIn("all(type == \"number\")", self.workflow)
        self.assertNotIn("push: true", self.workflow)

    def test_existing_content_image_skips_build(self) -> None:
        self.assertIn(
            "        id: build\n        if: steps.existing.outputs.exists != 'true'",
            self.workflow,
        )
        self.assertIn("docker buildx imagetools inspect", self.workflow)

    def test_reused_image_is_attested_when_its_bundle_is_missing(self) -> None:
        self.assertIn("name: Check reused image attestation", self.workflow)
        self.assertIn("--bundle-from-oci", self.workflow)
        self.assertIn(
            "if: steps.existing.outputs.exists != 'true'"
            " || steps.attested.outputs.present != 'true'",
            self.workflow,
        )

    def test_receipt_images_are_qualified_before_attestation(self) -> None:
        self.assertIn("Qualify isolated receipt component", self.workflow)
        self.assertIn("-m unittest -v /app/test_app.py", self.workflow)
        self.assertIn("chromium_sandbox=True", self.workflow)
        self.assertIn("page.expect_download()", self.workflow)
        self.assertIn(
            "seccomp=$GITHUB_WORKSPACE/services/usl-receipt-fetcher/seccomp_profile.json",
            self.workflow,
        )

    def test_release_binds_external_services_and_ollama(self) -> None:
        self.assertIn("scripts/odoo-mcp verify", self.workflow)
        self.assertIn("deploy/document-renderer/release.json", self.workflow)
        self.assertIn("OLLAMA_MANIFEST_SHA256", self.workflow)
        self.assertIn("scripts/release-manifest create", self.workflow)
        self.assertIn("--release-notes usl-release-notes.json", self.workflow)
        notes = json.loads(
            (ROOT / "operations/release-notes.json").read_text(encoding="utf-8")
        )
        self.assertEqual(notes["schema"], "usl-release-notes/v1")
        self.assertTrue(notes["changes"])

    def test_release_notes_come_from_merged_pull_requests(self) -> None:
        notes_step = self.workflow.index("name: Build release notes from merged pull requests")
        manifest_step = self.workflow.index("name: Create release manifest from published components")
        self.assertLess(notes_step, manifest_step)
        step = self.workflow[notes_step:manifest_step]
        self.assertIn("GH_TOKEN: ${{ github.token }}", step)
        self.assertIn("RELEASE_BEFORE_SHA: ${{ github.event.before }}", step)
        self.assertIn("scripts/release-notes", step)
        self.assertIn('--before "$RELEASE_BEFORE_SHA"', step)
        self.assertIn('--sha "$GITHUB_SHA"', step)
        self.assertIn("--fallback operations/release-notes.json", step)
        self.assertIn("--output usl-release-notes.json", step)
        release_job = self.workflow[self.workflow.index("  release:\n"):notes_step]
        self.assertIn("pull-requests: read", release_job)
        caller = (ROOT / ".github/workflows/qualification.yml").read_text(encoding="utf-8")
        publish = caller[caller.index("  publish:\n"):]
        self.assertIn("pull-requests: read", publish)

    def test_the_changelog_can_read_the_production_deployment_ledger(self) -> None:
        """A production changelog starts from the last release users saw.

        Without ``deployments: read`` in *both* places the ledger read 403s
        and the changelog silently falls back to the pushed range, which is
        the failure this grant exists to prevent. A called workflow's token
        cannot exceed its caller's, so one grant is not enough.
        """
        notes_step = self.workflow.index("name: Build release notes from merged pull requests")
        manifest_step = self.workflow.index("name: Create release manifest from published components")
        step = self.workflow[notes_step:manifest_step]
        self.assertIn('--ref "$GITHUB_REF"', step)
        release_job = self.workflow[self.workflow.index("  release:\n"):notes_step]
        self.assertIn("deployments: read", release_job)
        caller = (ROOT / ".github/workflows/qualification.yml").read_text(encoding="utf-8")
        publish = caller[caller.index("  publish:\n"):caller.index("    uses: ./.github/workflows/product-image.yml")]
        self.assertIn("deployments: read", publish)

    def test_release_notes_are_summarized_for_users_on_production_only(self) -> None:
        notes_step = self.workflow.index("name: Build release notes from merged pull requests")
        manifest_step = self.workflow.index("name: Create release manifest from published components")
        step = self.workflow[notes_step:manifest_step]
        self.assertIn("GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}", step)
        self.assertIn("summarize=(--summarize)", step)
        # Only a production release is announced, so only it is summarized.
        self.assertIn('[ "$GITHUB_REF" = \'refs/heads/19-usl\' ]', step)
        self.assertIn('[ -n "$GEMINI_API_KEY" ]', step)
        # The key must never reach a command line, where ``ps`` and ``set -x``
        # would expose it.
        self.assertNotIn("--gemini-api-key", self.workflow)
        # ``secrets: inherit`` already carries the secret into this reusable
        # workflow. A declared ``secrets:`` input would break recovery
        # dispatches until the secret exists.
        self.assertNotIn("secrets:\n", self.workflow[:self.workflow.index("jobs:")])
        caller = (ROOT / ".github/workflows/qualification.yml").read_text(encoding="utf-8")
        self.assertIn("secrets: inherit", caller)

    def test_the_release_job_installs_no_python_dependencies(self) -> None:
        """Release tooling runs on the runner's bare ``python3``."""
        # ``release`` is the last job, so its text runs to the end of the file.
        release_job = self.workflow[self.workflow.index("  release:\n"):]
        self.assertNotIn("pip install", release_job)
        self.assertNotIn("setup-python", release_job)
        self.assertIn("timeout-minutes:", release_job)

    def test_release_attests_the_exact_verified_renderer_digest(self) -> None:
        self.assertIn(
            "name: Attest verified renderer as distribution integrator",
            self.workflow,
        )
        self.assertIn(
            "ghcr.io/unstaticlabs/usl-document-renderer@sha256:*",
            self.workflow,
        )
        self.assertIn(
            "subject-name: ${{ steps.renderer.outputs.subject_name }}",
            self.workflow,
        )
        self.assertIn(
            "subject-digest: ${{ steps.renderer.outputs.subject_digest }}",
            self.workflow,
        )
        renderer_attestation = self.workflow.split(
            "- name: Attest verified renderer as distribution integrator",
            1,
        )[1].split("- name: Install ORAS", 1)[0]
        self.assertIn("create-storage-record: true", renderer_attestation)
        self.assertNotIn("push-to-registry", renderer_attestation)

    def test_release_is_only_published_from_permanent_release_branches(self) -> None:
        qualification = (ROOT / ".github/workflows/qualification.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_call:", self.workflow)
        self.assertNotIn("\n  push:", self.workflow)
        self.assertIn("uses: ./.github/workflows/product-image.yml", qualification)
        self.assertIn("if: github.event_name == 'push'", qualification)
        self.assertIn("usl-odoo-release", self.workflow)
        self.assertIn("actions/attest@", self.workflow)

    def test_release_requires_exact_successful_qualification_or_recovery_tag(self) -> None:
        self.assertIn('test "$SOURCE_COMMIT" = "$GITHUB_SHA"', self.workflow)
        self.assertIn("QUALIFICATION_EVIDENCE_SHA256", self.workflow)
        self.assertNotIn("for attempt in", self.workflow)
        self.assertNotIn("  admission:", self.workflow)
        self.assertIn("workflow_dispatch:refs/tags/recovery-*", self.workflow)
        self.assertIn('test "$RECOVERY_REF" = "${GITHUB_REF#refs/tags/}"', self.workflow)

    def test_stable_required_gate_includes_clean_database_qualification(self) -> None:
        qualification = (ROOT / ".github/workflows/qualification.yml").read_text(
            encoding="utf-8",
        )
        self.assertIn("pull_request:", qualification)
        self.assertIn("merge_group:", qualification)
        self.assertIn("push:", qualification)
        self.assertIn("branches: [19-usl, 19-usl-staging]", qualification)
        self.assertIn("name: USL qualification", qualification)
        self.assertIn("scripts/ci-product-database", qualification)
        self.assertIn("scripts/qualification-test-plan --all", qualification)
        self.assertIn("USL_USE_PREBUILT_TEST_IMAGE=1", qualification)
        self.assertIn("type=gha,scope=usl-odoo-test", qualification)
        self.assertGreaterEqual(qualification.count("scripts/sync-oca-addons"), 2)
        database_job = qualification.split("  database:\n", 1)[1].split("\n  result:\n", 1)[0]
        self.assertIn("github.event_name == 'push'", database_job)
        self.assertIn("github.event.pull_request.base.ref == '19-usl'", database_job)
        self.assertNotIn("merge_group", database_job)

    def test_production_promotion_reuses_only_exact_pr_tree_evidence(self) -> None:
        qualification = (ROOT / ".github/workflows/qualification.yml").read_text(
            encoding="utf-8",
        )
        self.assertIn(
            "HEAD_REPOSITORY: ${{ github.event.pull_request.head.repo.full_name }}",
            qualification,
        )
        self.assertIn("EXPECTED_REPOSITORY: ${{ github.repository }}", qualification)
        self.assertIn("&& 'USL production promotion' || 'USL production promotion not applicable'", qualification)
        self.assertIn("&& 'USL source policy' || 'USL source policy not applicable'", qualification)
        self.assertNotIn("production-promotion-evidence:", qualification)
        self.assertNotIn("gh attestation verify", qualification)
        self.assertIn("production-qualification-$PR_NUMBER-$PR_HEAD_SHA", qualification)
        self.assertEqual(qualification.count("python3 scripts/merge-group-pull-request"), 1)
        self.assertIn("needs.source-policy.outputs.pr_head_sha", qualification)
        self.assertIn('merge_tree="$(git rev-parse "$GITHUB_SHA^{tree}")"', qualification)
        self.assertIn("scripts/qualification-evidence verify-merge-group", qualification)

    def test_compatibility_consolidates_all_host_side_checks(self) -> None:
        qualification = (ROOT / ".github/workflows/qualification.yml").read_text(encoding="utf-8")
        for obsolete in ("  changes:\n", "  static:\n", "  accounting:\n", "  security:\n", "  ui:\n"):
            self.assertNotIn(obsolete, qualification)
        compatibility = qualification.split("  compatibility:\n", 1)[1].split("\n  database:\n", 1)[0]
        self.assertIn("python3 -m unittest discover", compatibility)
        self.assertIn("make product-migration-source-boundary", compatibility)
        self.assertIn("make action-risk-inventory", compatibility)
        self.assertIn("scripts/check-github-governance", compatibility)
        self.assertIn("ElementTree", compatibility)

    def test_affected_frontend_suites_run_on_desktop_and_mobile(self) -> None:
        database_gate = (ROOT / "scripts/ci-product-database").read_text(
            encoding="utf-8",
        )
        self.assertIn("static/tests", database_gate)
        self.assertIn("*.test.js", database_gate)
        self.assertIn("WebSuite.test_unit_desktop", database_gate)
        self.assertIn("MobileWebSuite.test_unit_mobile", database_gate)
        self.assertIn('--update="web,$frontend_module_list"', database_gate)

    def test_frontend_gate_rejects_empty_or_partial_execution(self) -> None:
        script = (ROOT / "scripts/ci-product-database").read_text()
        block = script.split("  IFS=',' read -r -a affected_modules", 1)[1]
        block = "IFS=',' read -r -a affected_modules" + block.split(
            "\nfi\n\nUSL_PRODUCT_BOUNDARY", 1,
        )[0]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for module in ("alpha", "beta"):
                tests = root / "custom-addons" / module / "static/tests"
                tests.mkdir(parents=True)
                (tests / "sample.test.js").write_text("// fixture\n")
            stub = root / "compose.sh"
            stub.write_text(
                'printf "%s\\n" "$*" >> "$CALLS"\n'
                'for ((i=0; i<SUCCESSES; i++)); do '
                'echo "[HOOT] Test suite succeeded"; done\n'
            )
            for count in (0, 1, 2):
                with self.subTest(successful_viewports=count):
                    calls = root / f"calls-{count}"
                    result = subprocess.run(
                        ["bash", "-c", 'set -euo pipefail\ncompose=(bash "$STUB")\n'
                         'test_modules=alpha,beta\ndatabase=test\n' + block],
                        env={**os.environ, "ROOT": str(root), "STUB": str(stub),
                             "CALLS": str(calls), "SUCCESSES": str(count), "TMPDIR": str(root)},
                        capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode == 0, count == 2, result.stdout + result.stderr)
                    commands = calls.read_text().splitlines()
                    self.assertEqual(len(commands), 1)
                    self.assertIn("--update=web,alpha,beta", commands[0])

    def test_web_suites_run_only_on_staging_pull_requests_touching_addons_web(self) -> None:
        workflow = (ROOT / ".github/workflows/qualification.yml").read_text(encoding="utf-8")
        selection = workflow.split("  web-suite-selection:\n", 1)[1].split("\n  web-suites:\n", 1)[0]
        self.assertIn("github.event_name == 'pull_request'", selection)
        self.assertIn("github.event.pull_request.base.ref == '19-usl-staging'", selection)
        self.assertIn("scripts/qualification-test-plan --web-suites", selection)
        suites = workflow.split("  web-suites:\n", 1)[1].split("\n  database:\n", 1)[0]
        self.assertIn("needs.web-suite-selection.outputs.web == 'true'", suites)
        self.assertIn("USL_WEB_SUITES_ONLY=1", suites)
        self.assertIn("USL_USE_PREBUILT_TEST_IMAGE=1", suites)
        self.assertIn("scripts/ci-product-database", suites)
        self.assertNotIn("merge_group", suites)
        result = workflow.split("\n  result:\n", 1)[1].split("\n  production-promotion:\n", 1)[0]
        self.assertIn("needs: [source-policy, compatibility, web-suite-selection, web-suites, database]", result)
        self.assertIn('test "$WEB_SUITES" = success', result)

    def test_failing_web_suite_planner_fails_the_selection(self) -> None:
        workflow = (ROOT / ".github/workflows/qualification.yml").read_text(encoding="utf-8")
        selection = workflow.split("  web-suite-selection:\n", 1)[1].split("\n  web-suites:\n", 1)[0]
        run = selection.split("        run: |\n", 1)[1]
        script = "\n".join(line[10:] for line in run.splitlines())
        self.assertNotIn('printf \'web=%s\\n" "$(', script)
        self.assertNotIn("pull_request.base.sha", selection)
        self.assertNotIn("BASE_SHA", selection)
        self.assertIn("fetch-depth: 2", selection)
        self.assertIn('--base "$(git rev-parse HEAD^1)" --head HEAD', script)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "bin").mkdir()
            (root / "bin/git").write_text("#!/bin/sh\necho abc123\n")
            (root / "scripts").mkdir()
            planner = root / "scripts/qualification-test-plan"
            (root / "bin/git").chmod(0o755)
            for planner_body, expected_ok, expected_output in (
                ("echo true", True, "web=true\n"),
                ("echo false", True, "web=false\n"),
                ("exit 3", False, ""),
                ("echo true; exit 3", False, ""),
                ("echo maybe", False, ""),
                (":", False, ""),
            ):
                with self.subTest(planner=planner_body):
                    planner.write_text(f"#!/bin/sh\n{planner_body}\n")
                    planner.chmod(0o755)
                    output = root / "output"
                    output.write_text("")
                    result = subprocess.run(
                        ["bash", "-e", "-o", "pipefail", "-c", script],
                        cwd=root,
                        env={**os.environ, "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
                             "GITHUB_OUTPUT": str(output)},
                        capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode == 0, expected_ok, result.stderr)
                    self.assertEqual(output.read_text(), expected_output)

    def test_result_rejects_an_unexpected_web_selection(self) -> None:
        workflow = (ROOT / ".github/workflows/qualification.yml").read_text(encoding="utf-8")
        result = workflow.split("\n  result:\n", 1)[1].split("\n  production-promotion:\n", 1)[0]
        self.assertIn('true) test "$WEB_SUITES" = success', result)
        self.assertIn('false) test "$WEB_SUITES" = skipped', result)
        self.assertIn("*) echo \"Web suite selection published", result)

    def test_web_suite_gate_requires_both_viewports(self) -> None:
        script = (ROOT / "scripts/ci-product-database").read_text()
        block = script.split('if [[ "${USL_WEB_SUITES_ONLY:-0}" == "1" ]]; then\n', 1)[1]
        block = block.split("\n  exit 0\nfi\n", 1)[0]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stub = root / "compose.sh"
            stub.write_text(
                'printf "%s\\n" "$*" >> "$CALLS"\n'
                'for ((i=0; i<SUCCESSES; i++)); do '
                'echo "[HOOT] Test suite succeeded"; done\n'
            )
            for count in (0, 1, 2):
                with self.subTest(successful_viewports=count):
                    calls = root / f"calls-{count}"
                    result = subprocess.run(
                        ["bash", "-c", 'set -euo pipefail\ncompose=(bash "$STUB")\ndatabase=test\n' + block],
                        env={**os.environ, "STUB": str(stub), "CALLS": str(calls),
                             "SUCCESSES": str(count), "TMPDIR": str(root)},
                        capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode == 0, count == 2, result.stdout + result.stderr)
                    commands = calls.read_text().splitlines()
                    self.assertEqual(len(commands), 1)
                    self.assertIn("--update=web", commands[0])
                    self.assertIn("/web:WebSuite.test_unit_desktop[-@", commands[0])
                    self.assertIn(",/web:MobileWebSuite.test_unit_mobile[-@", commands[0])
                    # 18 desktop and 6 mobile exclusions: the 24 font-width tests, nothing else.
                    self.assertEqual(commands[0].count("-@"), 24)

    def test_mcp_checkout_uses_the_exact_release_commit(self) -> None:
        self.assertIn(
            "ref: ${{ needs.resolve.outputs.mcp_commit }}",
            self.workflow,
        )
        self.assertNotIn("mcp_ref", self.workflow)
        release = json.loads(
            (ROOT / "deploy/odoo-mcp/release.json").read_text(encoding="utf-8")
        )
        self.assertEqual(release["ref"], release["commit"])

    def test_renderer_revision_is_consistent_across_release_inputs(self) -> None:
        release = json.loads(
            (ROOT / "deploy/document-renderer/release.json").read_text(
                encoding="utf-8",
            )
        )
        expected = release["commit"]
        gitlink = subprocess.check_output(
            ["git", "ls-files", "--stage", "services/usl-document-renderer"],
            cwd=ROOT,
            text=True,
        ).split()[1]
        self.assertEqual(gitlink, expected)

        pin_check = (ROOT / "scripts/check-document-renderer-submodule").read_text(
            encoding="utf-8",
        )
        self.assertIn(f'EXPECTED="{expected}"', pin_check)

        compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
        self.assertIn(f"USL_TEMPLATE_REVISION: {expected}", compose)
        self.assertIn(f"usl-document-renderer:{expected[:12]}", compose)

        data = ET.parse(
            ROOT
            / "custom-addons/usl_document_templates/data/document_template_data.xml"
        )
        revision = data.find(
            ".//record[@id='renderer_expected_revision']/field[@name='value']"
        )
        self.assertIsNotNone(revision)
        self.assertEqual(revision.text, expected)

    def test_production_compose_never_builds_from_checkout(self) -> None:
        overlay = (ROOT / "compose.production.yaml").read_text(encoding="utf-8")
        self.assertIn("build: !reset null", overlay)
        self.assertNotIn("./custom-addons", overlay)

    def test_real_production_compose_exposes_only_the_release_upgrade_runner(self) -> None:
        environment = {
            **os.environ,
            "ODOO_UPGRADE_MODULES": "usl_home",
            "USL_RECEIPT_FETCHER_IMAGE": "ghcr.io/unstaticlabs/usl-receipt-fetcher@sha256:" + "a" * 64,
            "USL_RECEIPT_EGRESS_IMAGE": "ghcr.io/unstaticlabs/usl-receipt-egress@sha256:" + "b" * 64,
            "ODOO_HTTP_PORT": "18069",
            "ODOO_GEVENT_PORT": "18072",
            "PAPERLESS_HTTP_PORT": "18010",
            "ODOO_MCP_HTTP_PORT": "18000",
            "PAPERLESS_IMAGE": "ghcr.io/unstaticlabs/paperless@sha256:" + "a" * 64,
            "PAPERLESS_AI_LLM_EMBEDDING_ENDPOINT": "http://ollama:11434",
            "PAPERLESS_AI_LLM_EMBEDDING_MODEL": "bge-m3:latest",
            "PAPERLESS_AI_LLM_EMBEDDING_BATCH_SIZE": "32",
            "USL_OLLAMA_MANIFEST_SHA256": "7" * 64,
            "USL_OLLAMA_EMBEDDING_DIMENSION": "1024",
            "USL_EXTERNAL_OLLAMA_NETWORK": "ollama",
        }
        rendered = json.loads(subprocess.run(
            [
                "docker", "compose", "--env-file", ".env.example",
                "-f", "compose.yaml", "-f", "compose.production.yaml",
                "--profile", "init", "--profile", "release",
                "config", "--format", "json",
            ],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=True,
        ).stdout)
        self.assertNotIn("init-db", rendered["services"])
        upgrade = rendered["services"]["odoo-upgrade"]
        self.assertEqual(upgrade["environment"]["ODOO_MAX_CRON_THREADS"], "0")
        self.assertEqual(upgrade["environment"]["USL_EINVOICE_LIVE_ENABLED"], "0")
        self.assertIn('--update="$${ODOO_UPGRADE_MODULES}"', upgrade["command"][0])
        self.assertFalse(any("custom-addons" in item["source"] for item in upgrade["volumes"]))

    def test_release_image_can_load_installed_oca_tests(self) -> None:
        requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertRegex(requirements, r"(?m)^responses==0\.26\.3\b")

    def test_external_ingress_alias_is_explicit(self) -> None:
        overlay = (ROOT / "compose.odoo-ingress.yaml").read_text(encoding="utf-8")
        self.assertIn(
            "${ODOO_INGRESS_ALIAS:?A unique Odoo ingress alias is required}",
            overlay,
        )
        self.assertIn(
            "${USL_EXTERNAL_INGRESS_NETWORK:?Existing ingress network is required}",
            overlay,
        )


class CoordinatedServiceImageDefaultsTests(unittest.TestCase):
    def test_runtime_examples_and_release_assembly_use_the_compose_images(self) -> None:
        compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
        defaults = dict(re.findall(
            r"\$\{(OLLAMA_IMAGE|POCKET_ID_IMAGE|PAPERLESS_GOTENBERG_IMAGE):-([^}]+)\}",
            compose,
        ))
        self.assertEqual(
            set(defaults),
            {"OLLAMA_IMAGE", "POCKET_ID_IMAGE", "PAPERLESS_GOTENBERG_IMAGE"},
        )
        for image in defaults.values():
            self.assertRegex(image, r"@sha256:[0-9a-f]{64}$")
        paths = (
            ".env.example",
            "compose.pocket-id.yaml",
            "deploy/preprod.env.example",
            "deploy/production.external-pocket-id.env.example",
            "deploy/documents/preprod.env.example",
            "deploy/documents/qa.env",
            ".github/workflows/product-image.yml",
        )
        for relative in paths:
            text = (ROOT / relative).read_text(encoding="utf-8")
            for key, expected in defaults.items():
                assignments = re.findall(rf"(?m)^\s*{key}[=:]\s*([^\s#]+)", text)
                images = re.findall(rf"\$\{{{key}:-([^}}]+)\}}", text)
                images.extend(
                    image for image in assignments if not image.startswith("${")
                )
                for image in images:
                    with self.subTest(path=relative, service=key):
                        self.assertEqual(image.split("@")[-1], expected.split("@")[-1])

    def test_environment_example_selects_the_images_compose_builds(self) -> None:
        # .env overrides compose.yaml. Any other name here makes Compose pull or
        # reuse an image that lacks this checkout's changes.
        compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
        example = (ROOT / ".env.example").read_text(encoding="utf-8")
        for key in ("PAPERLESS_IMAGE", "USL_DOCUMENT_RENDERER_IMAGE"):
            with self.subTest(key=key):
                defaults = set(re.findall(rf"image: \$\{{{key}:-([^}}]+)\}}", compose))
                self.assertEqual(len(defaults), 1)
                self.assertEqual(
                    re.findall(rf"(?m)^{key}=(\S+)", example),
                    list(defaults),
                )

    def test_new_pocket_id_bootstrap_matches_the_runtime_image(self) -> None:
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest import mock
        from scripts import pocket_id_dev

        compose = (ROOT / "compose.pocket-id.yaml").read_text(encoding="utf-8")
        expected = re.search(r"\$\{POCKET_ID_IMAGE:-([^}]+)\}", compose).group(1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "qa.env"
            with mock.patch.dict(os.environ, {}, clear=True), redirect_stdout(StringIO()):
                pocket_id_dev._write_new_env(path)
            image = re.search(r"(?m)^POCKET_ID_IMAGE=(.+)$", path.read_text()).group(1)
        self.assertEqual(image, expected)


if __name__ == "__main__":
    unittest.main()
