from __future__ import annotations

import argparse
import io
import json
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from operations.runtime import load_target
from operations.stack import _gate, _safe_error_summary, health_command


ROOT = Path(__file__).resolve().parents[2]
TARGETS = ROOT / "operations/targets"


class HealthRunner:
    def __init__(
        self, target, *, proxy_mode: bool = True, websocket_refusals: int = 0, paperless_status: int = 200,
    ) -> None:
        self.target = target
        self.proxy_mode = proxy_mode
        self.websocket_refusals = websocket_refusals
        self.paperless_status = paperless_status
        self.commands: list[list[str]] = []

    def run(self, command: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        if "python" in command and "-c" in command:
            compile(command[command.index("-c") + 1], "health-probe", "exec")
        if command[0] == "curl":
            if "--include" in command:
                if self.websocket_refusals:
                    self.websocket_refusals -= 1
                    return subprocess.CompletedProcess(command, 28, "", "curl: (28) Operation timed out")
                return subprocess.CompletedProcess(
                    command,
                    28,
                    "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n",
                    "curl: timeout after upgrade",
                )
            if "--fail" in command:
                return subprocess.CompletedProcess(
                    command,
                    0,
                    json.dumps(
                        {
                            "schema": "usl-odoo-mcp-readiness/v1",
                            "status": "ready",
                            "server_version": "1.0.0",
                            "targets": 1,
                            "oauth": {"status": "ready", "schema_version": 1},
                        }
                    ),
                    "",
                )
            if command[-1] == self.target.value["admission_endpoints"]["paperless"].rstrip("/") + "/api/":
                # curl writes 000 and fails when nothing answers.
                return subprocess.CompletedProcess(
                    command, 0 if self.paperless_status else 7, f"{self.paperless_status:03}", "",
                )
            return subprocess.CompletedProcess(command, 0, "200", "")
        joined = " ".join(command)
        if "configparser" in joined:
            value = {
                "proxy_mode": self.proxy_mode,
                "list_db": False,
                "dbfilter": "^odoo_production$",
                "workers": 4,
                "server_wide_modules": "web,queue_job",
                "queue_channels": "root:4,root.receipt_fetch:2",
            }
            return subprocess.CompletedProcess(command, 0, json.dumps(value), "")
        if "client_certificate_required" in joined:
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps({"healthy": True, "client_certificate_required": True}),
                "",
            )
        if "direct_egress_blocked" in joined:
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps(
                    {
                        "business_names_blocked": True,
                        "direct_egress_blocked": True,
                        "private_proxy_blocked": True,
                    }
                ),
                "",
            )
        if "USL health" in joined:
            value = {
                "digest": self.target.value["ollama"]["manifest_sha256"],
                "dimension": 1024,
            }
            return subprocess.CompletedProcess(command, 0, json.dumps(value), "")
        if "usl-sign-readiness/v1" in joined:
            value = {
                "schema": "usl-sign-readiness/v1",
                "status": "ready",
                "step_ca": {"status": "ok", "trust_sha256": "a" * 64},
                "dss": {
                    "status": "ok",
                    "engine_version": "6.4",
                    "trust_sha256": "b" * 64,
                },
            }
            return subprocess.CompletedProcess(command, 0, json.dumps(value), "")
        raise AssertionError(command)


class TargetWithRunner:
    def __init__(self, target, runner) -> None:
        self.path = target.path
        self.value = target.value
        self._runner = runner

    @property
    def name(self):
        return self.value["name"]

    def runner(self):
        return self._runner


class HealthContractTests(unittest.TestCase):
    def run_health(self, *, paperless_health: str = "healthy", **runner_options) -> tuple[int, dict, HealthRunner]:
        target = load_target("production", TARGETS)
        runner = HealthRunner(target, **runner_options)
        wrapped = TargetWithRunner(target, runner)
        containers = []
        project = target.project
        for service in target.value["services"].values():
            networks = f"{project}_default"
            if service == target.value["services"]["receipt_fetcher"]:
                networks = f"{project}_receipt-proxy"
            elif service == target.value["services"]["receipt_egress"]:
                networks = f"{project}_receipt-proxy,{project}_receipt-public"
            containers.append(
                {
                    "Service": service,
                    "State": "running",
                    "Health": paperless_health if service == target.value["services"]["paperless"] else "healthy",
                    "Networks": networks,
                }
            )
        status = {
            "containers": containers,
            "compose": {
                "project": target.project,
                "working_directory": "/release",
                "environment_file": "/runtime/target.env",
                "compose_files": ["/release/compose.yaml"],
                "profiles": target.value["compose"]["profiles"],
            },
        }
        output = io.StringIO()
        self.stderr = io.StringIO()
        with (
            patch("operations.stack.load_target", return_value=wrapped),
            patch("operations.stack.inspect_runtime", return_value=status),
            patch("operations.stack._release", return_value=({"components": {"receipt-fetcher": {}, "receipt-egress": {}}}, "", "")),
            patch(
                "operations.stack._runtime_admission_evidence",
                return_value={"mcp": {"status": "ready"}, "sign": {"status": "ready"}},
            ),
            patch("operations.stack.time.sleep"),
            redirect_stdout(output),
            redirect_stderr(self.stderr),
        ):
            result = health_command(
                argparse.Namespace(target="production", targets=TARGETS, json=True),
            )
        return result, json.loads(output.getvalue()), runner

    def test_rejected_gate_retains_operator_codes_without_private_output(self) -> None:
        target = load_target("staging", TARGETS)
        for value, expected in [
            ({"schema": "usl-runtime-health/v1", "failures": ["odoo:websocket", "private:record"]},
             "usl-runtime-health/v1 failed: odoo:websocket, unclassified"),
            ({"schema": "usl-runtime-smoke/v1", "failures": ["accounting:unbalanced"]},
             "usl-runtime-smoke/v1 failed: accounting:unbalanced"),
            ({"schema": "usl-runtime-health/v1", "failures": ["odoo-staging:unhealthy", {"debug": "private details"}]},
             "usl-runtime-health/v1 failed: odoo-staging:unhealthy, unclassified"),
            ({"schema": "private header", "failures": ["private details"]},
             "runtime gate failed: unclassified"),
        ]:
            with self.subTest(expected=expected):
                def reject(_arguments):
                    print(json.dumps(value))
                    return 2

                with self.assertRaises(RuntimeError) as raised:
                    _gate(reject, target, TARGETS)
                self.assertEqual(_safe_error_summary(raised.exception), {"error_summary": expected})
                self.assertNotIn("private", str(raised.exception))

    def test_health_proves_proxy_config_https_and_websocket(self) -> None:
        result, report, runner = self.run_health()
        self.assertEqual(result, 0)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertTrue(report["odoo_config"]["proxy_mode"])
        self.assertEqual(report["websocket"]["status_code"], 101)
        self.assertTrue(report["receipt_mtls"]["client_certificate_required"])
        self.assertTrue(report["receipt_containment"]["direct_egress_blocked"])
        curl_commands = [command for command in runner.commands if command[0] == "curl"]
        self.assertTrue(
            any("http://127.0.0.1:18069/web/health?db_server_status=1" in command for command in curl_commands),
        )
        self.assertTrue(
            any("http://127.0.0.1:18010/api/" in command for command in curl_commands),
        )
        self.assertTrue(
            any("http://127.0.0.1:18000/readyz" in command for command in curl_commands),
        )
        websocket = next(command for command in curl_commands if "--include" in command)
        self.assertIn("http://127.0.0.1:18072/websocket", websocket)
        self.assertIn("Origin: https://odoo.unstaticlabs.com", websocket)
        self.assertEqual(report["configured_endpoints"]["odoo"], "https://odoo.unstaticlabs.com")
        self.assertEqual(
            report["endpoints"]["odoo"]["url"],
            "http://127.0.0.1:18069/web/health?db_server_status=1",
        )

    def test_a_websocket_slow_to_start_passes_once_it_answers(self) -> None:
        # Production, 2026-11-26: the websocket worker of a stack started seconds earlier
        # missed one three-second request on a busy host, and the release rolled back.
        result, report, runner = self.run_health(websocket_refusals=2)
        self.assertEqual(result, 0)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["websocket"]["status_code"], 101)
        self.assertEqual(sum("--include" in command for command in runner.commands), 3)

    def test_a_websocket_that_never_answers_still_fails_the_health(self) -> None:
        result, report, runner = self.run_health(websocket_refusals=1000)
        self.assertEqual(result, 2)
        self.assertIn("odoo:websocket", report["failures"])
        self.assertEqual(sum("--include" in command for command in runner.commands), 6)

    def test_a_broken_archive_service_refuses_the_release(self) -> None:
        # Smoke does not refuse on failed documents, so health must see this itself.
        for options, code in (
            ({"paperless_status": 0}, "paperless:http"),
            ({"paperless_status": 502}, "paperless:http"),
            ({"paperless_health": "unhealthy"}, "paperless-webserver:unhealthy"),
        ):
            with self.subTest(options=options):
                result, report, _runner = self.run_health(**options)
                self.assertEqual((result, report["failures"]), (2, [code]))

    def test_health_rejects_false_proxy_mode(self) -> None:
        result, report, _runner = self.run_health(proxy_mode=False)
        self.assertEqual(result, 2)
        self.assertIn("odoo:config-mismatch", report["failures"])
        self.assertEqual(
            self.stderr.getvalue().strip().splitlines()[-1],
            "usl-stack: usl-runtime-health/v1 failed: odoo:config-mismatch",
        )


if __name__ == "__main__":
    unittest.main()
