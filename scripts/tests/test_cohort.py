from __future__ import annotations

import argparse
import contextlib
import hashlib
import inspect
import io
import json
import os
import re
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from operations import cohort
from operations import stack as stack_module
from operations.runtime import RuntimeError as OperationsError
from operations.runtime import compose_command, load_target
from operations.stack import (
    BACKUP_ONLINE_PAUSE_SERVICE_ROLES,
    BACKUP_WRITER_SERVICE_ROLES,
    _compose_services,
    VOLUME_LOGICAL_NAMES,
    build_parser,
    backup_command,
    _cohort_command,
    _create_generation_resources,
    _apply_generation_cron_policy,
    _active_generation_identity,
    _adopt_staging_gateway,
    _abort_to_previous_generation,
    _backup_run_receipt,
    _backup_quiescence_receipt,
    _activate_generation,
    _candidate_compose_identity,
    _cleanup_captures,
    _cleanup_inventory,
    _cleanup_workspaces,
    _delete_cleanup_resources,
    _generation_overlay,
    _gateway_semantic_hash,
    _gateway_service_hash,
    _independent_mcp_image,
    _mcp_runtime_authority,
    _candidate_mcp_authority,
    _operations_image,
    _validate_candidate_mcp_support,
    _with_mcp_runtime_authority,
    _with_stable_gateway_config,
    _wait_legacy_staging_origin,
    _forward_only_receipt,
    _ensure_image,
    _materialize_command,
    _materialization_cleanup,
    _maintenance_receipt,
    _prepare_generation_volume_ownership,
    _prepare_secret_contract,
    _prepare_release_candidate,
    _recover_interrupted_backup_lock,
    _prepare_receipt,
    _release_attempt,
    _release_attempt_claim,
    _unfinished_release_attempts,
    _release_boundary_receipt,
    _release_runtime_evidence,
    _legacy_staging_baseline,
    _runtime_baseline_sha256,
    _runtime_boundary_gates,
    _runtime_cas_sha256,
    _require_same_attempt_boundary,
    _required_maintenance_endpoints,
    _require_same_preparation,
    _previous_generation_record,
    _previous_generation_identity,
    STAGING_REVIEW_IDENTITY_PROGRAM,
    _ensure_staging_review_identity,
    _record_staging_review_identity,
    _reconcile_staging_pocketid,
    _reconnect_staging_paperless,
    _release_images,
    _remove_materialization_workspace,
    _resource_overlay,
    _restore_legacy_ingress,
    _require_restore_capacity,
    _measure_candidate_bytes,
    _notify_release,
    _rollback_after_failure,
    _rollback_active_candidate,
    _start_rollback_identity,
    _run_candidate_upgrade,
    _restore_unlocked,
    _declared_single_disk_on_root,
    _host_storage_layout,
    _storage_status,
    _staging_abort_neutralization,
    _staging_checkpoint_receipt,
    _staging_reset_intent_receipt,
    _staging_reset_deferred_receipt,
    _validate_backup_quiescence_receipt,
    ODOO_SESSION_IDENTIFIER_BYTES,
    ODOO_SESSION_STORE_DIRECTORY,
    SESSION_STORE_ANONYMOUS_GRACE_SECONDS,
    SESSION_STORE_PRUNE_PROGRAM,
    SESSION_STORE_SURVEY_PROGRAM,
    _preserve_session_store,
    _preserve_staging_environment_state,
    _verify_session_store_activation,
    _write_source_backup_environment,
    _write_adopt_generation,
    _validate_materialized_release,
    _validate_forward_only_receipt,
    _validate_release_boundary_receipt,
    _validate_runtime_release_images,
    _probe_staging_gateway_maintenance,
    _validated_cleanup_captures,
    _retain_recovery_proof_captures,
    _validated_cleanup_resources,
    _validated_cleanup_containers,
    _validated_cleanup_network,
    _validated_cleanup_volume,
    _validate_recovery_selection,
    _validate_staging_auth_compose,
    _validate_gateway_container,
    cleanup_command,
    generation_volume_names,
    runtime_command,
    generation_volume_path,
    release_command,
    runtime_lock,
    with_writers_paused,
)


ROOT = Path(__file__).resolve().parents[2]
TARGETS = ROOT / "operations/targets"
HOST_TARGETS = ROOT / "operations/targets-host"


def manifest(durable: dict, cache: dict) -> dict:
    return {
        "schema": cohort.SCHEMA,
        "run_id": "20260901t120000z-a1b2c3d4",
        "created_at": "2026-09-01T12:00:00Z",
        "target": "production",
        "release": {
            "commit": "a" * 40,
            "manifest_sha256": "b" * 64,
            "path": "durable/release.json",
        },
        "ollama": {"model": "bge-m3:latest", "manifest_sha256": "c" * 64, "dimension": 1024},
        "databases": {
            "odoo": {"name": "odoo_production", "bytes": 1, "sha256": "d" * 64},
            "paperless": {"name": "paperless", "bytes": 1, "sha256": "e" * 64},
        },
        "controls": {
            "odoo": {"ledger_delta": 0},
            "paperless": {"documents": 1},
        },
        "durable": durable,
        "cache": cache,
        "resources": {
            "odoo_filestore": {
                "class": "durable",
                "path": "durable/odoo-filestore",
                "identity": durable,
            },
            "sign_secrets": {
                "class": "durable",
                "path": "durable/sign-secrets",
                "identity": durable,
            },
            "mcp_secrets": {
                "class": "durable",
                "path": "durable/mcp-secrets",
                "identity": durable,
            },
            "renderer_secrets": {
                "class": "durable",
                "path": "durable/renderer-secrets",
                "identity": durable,
            },
            "paperless_personal_ai_keys": {
                "class": "durable",
                "path": "durable/paperless-secrets",
                "identity": durable,
            },
        },
        "cache_snapshot_id": None,
    }


def backup_receipt(*, target: str = "staging", run_id: str = "attempt-20260904-staging") -> dict:
    identity = {"files": 1, "bytes": 1, "sha256": "d" * 64}
    capture = manifest(identity, identity)
    capture.update({"target": target, "run_id": run_id})
    capture["release"]["identity"] = "a" * 64
    snapshot = "b" * 64
    cache_snapshot = "c" * 64
    state = {
        "schema": cohort.STATE_SCHEMA,
        "cohort_schema": cohort.SCHEMA,
        "run_id": run_id,
        "target": target,
        "durable_snapshot_id": snapshot,
        "cache_snapshot_id": cache_snapshot,
        "status": "uploaded",
    }
    qualification = {**state, "status": "qualified", "qualified_from_snapshot_id": snapshot, "durable_snapshot_id": "f" * 64}
    quiescence = {
        "schema": "usl-backup-quiescence/v2",
        "target": target,
        "run_id": run_id,
        "baseline_runtime_sha256": "e" * 64,
        # Derived from the target, not hard-coded: production names its Odoo
        # service `odoo` and staging names it `odoo-staging`.
        "writer_services": [
            load_target(target, TARGETS).value["services"][role]
            for role in BACKUP_WRITER_SERVICE_ROLES
        ],
        "prepared_at": "2026-09-03T23:59:59Z",
        "stopped_at": "2026-09-04T00:00:00Z",
        "status": "quiesced",
    }
    quiescence["sha256"] = __import__("hashlib").sha256(json.dumps(
        quiescence, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    value = {
        "schema": "usl-backup-run/v2",
        "run_id": run_id,
        "capture": capture,
        "upload": state,
        "qualification": qualification,
        "performance": {
            "capture_pause_seconds": 1.0,
            "writer_freeze_seconds": None,
            "writer_freeze_sla_seconds": 120,
            "writer_freeze_sla_passed": None,
            "upload_seconds": 1.0,
            "verification_seconds": 1.0,
            "total_seconds": 3.0,
        },
        "runtime_images": {"odoo": "image@sha256:" + "f" * 64},
        "writers_quiesced": True,
        "writer_interval_complete": False,
        "writers_stopped_at": quiescence["stopped_at"],
        "writers_resumed_at": None,
        "quiescence": quiescence,
        "status": "qualified",
    }
    value["sha256"] = __import__("hashlib").sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    return value


def staging_runtime_evidence(
    *,
    attempt: str = "attempt-20260904-staging",
    release: str = "a" * 64,
    snapshot: str = "b" * 64,
    generation: str = "grelease-staging1",
    operation_kind: str = "staging-upgrade",
) -> dict:
    auth = {
        "schema": "usl-staging-auth-compose/v1",
        "paperless_mode": "internal-only",
        "canonical_environment": True,
        "odoo_sso_enabled": True,
        "paperless_internal_url": True,
        "paperless_loopback_only": True,
        "paperless_external_route_absent": True,
        "paperless_oidc_disabled": True,
        "status": "passed",
    }
    pocket = {
        "schema": "usl-pocket-id-runtime-admission/v1",
        "paperless_mode": "internal-only",
        "application_completed": True,
        "provider_enabled": True,
        "governed_provider": True,
        "client_id_matches": True,
        "database_secret_absent": True,
        "issuer_matches": True,
        "base_url_matches": True,
        "required_group_matches": True,
        "scopes_match": True,
        "endpoints_match_issuer": True,
        "odoo_authorization_accepted": True,
        "odoo_client_secret_accepted": True,
        "status": "passed",
    }
    preservation = None
    if operation_kind == "staging-reset-from-production":
        identity = {"files": 2, "bytes": 144, "sha256": "c" * 64}
        preservation = {
            "schema": "usl-staging-environment-state/v1",
            "mcp_oauth": {"source": identity, "destination": dict(identity)},
            "status": "preserved",
        }
    value = {
        "schema": "usl-release-runtime-evidence/v1",
        "target": "staging",
        "attempt": attempt,
        "release": release,
        "snapshot": snapshot,
        "generation": generation,
        "operation_kind": operation_kind,
        "auth_compose_admission": auth,
        "pocket_id_admission": pocket,
        "environment_state_preservation": preservation,
        "status": "validated",
    }
    value["sha256"] = __import__("hashlib").sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    return value


class CohortContractTests(unittest.TestCase):
    def test_database_client_preserves_the_literal_password(self):
        from operations.cohort import database_environment

        for prefix in ("ODOO", "PAPERLESS"):
            with self.subTest(prefix=prefix), mock.patch.dict(os.environ, {
                f"{prefix}_DB_HOST": "fixture-db", f"{prefix}_DB_PORT": "5432",
                f"{prefix}_DB_NAME": "fixture", f"{prefix}_DB_USER": "fixture",
                f"{prefix}_DB_PASSWORD": "  fixture $value # literal  ",
            }):
                command, environment = database_environment(prefix)
                self.assertEqual(environment["PGPASSWORD"], "  fixture $value # literal  ")
                self.assertNotIn(environment["PGPASSWORD"], command)

    def test_production_reconcile_requires_stopped_writer_receipt(self):
        arguments = build_parser().parse_args([
            "--targets", str(ROOT / "operations/targets-host"),
            "--target", "production", "release", "reconcile",
            "--backup-receipt", "/receipt.json", "--snapshot", "a" * 64,
        ])
        with mock.patch("operations.stack._read_path", return_value="{}"), \
             mock.patch("operations.stack._backup_run_receipt", side_effect=ValueError("receipt reached")) as validate:
            with self.assertRaisesRegex(ValueError, "receipt reached"):
                release_command(arguments)
        self.assertTrue(validate.call_args.kwargs["require_quiesced"])
        self.assertIn("odoo", validate.call_args.kwargs["expected_writer_services"])
        self.assertEqual(validate.call_args.kwargs["target"], "production")

    def setUp(self) -> None:
        # Most contract fixtures exercise lifecycle behavior without a mounted
        # GitOps checkout. Tests of the authority reader call the imported
        # function directly; lifecycle authority wiring is covered explicitly.
        self.mcp_authority = mock.patch(
            "operations.stack._mcp_runtime_authority", return_value=None,
        )
        self.mcp_authority.start()
        # Lifecycle fixtures isolate Compose discovery; its service selection has
        # separate tests using real command output below.
        selection = mock.patch("operations.stack._compose_services",
            side_effect=lambda target, identity, runner=None: _compose_services(target, identity))
        selection.start()
        self.addCleanup(selection.stop)

    def tearDown(self) -> None:
        self.mcp_authority.stop()

    def test_legacy_staging_baseline_uses_only_v2_safe_probes(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        legacy = target.value["compose"]["adoption"]["legacy_anchor_service"]
        services = set(target.value["services"].values())
        services.remove(target.value["compose"]["anchor_service"])
        services.add(legacy)
        runtime = {
            "generation": "glegacy",
            "compose": {"anchor_service": legacy},
            "containers": [
                {"Service": service, "State": "running", "Health": "healthy"}
                for service in services
            ],
        }

        class Runner:
            def run(self, command, *, check=True, input_text=None):
                if command[0] == "curl":
                    return subprocess.CompletedProcess(command, 0, "200", "")
                raise AssertionError(command)

        controls = {
            "database": target.value["databases"]["odoo"]["name"],
            "companies": 1,
            "users": 2,
            "moves": 3,
            "attachments": 4,
            "ledger_delta": 0,
        }
        with (
            mock.patch("operations.stack._psql", return_value=json.dumps(controls)),
            mock.patch("operations.stack._runtime_cas_sha256", return_value="a" * 64),
        ):
            value = _legacy_staging_baseline(
                target,
                Runner(),
                runtime,
                {"schema": "usl-release/v2", "source": {"commit": "b" * 40}},
            )
        self.assertEqual(value["status"], "passed")
        self.assertEqual(value["release_schema"], "usl-release/v2")
        self.assertEqual(
            value["endpoints"]["mcp"]["url"],
            "http://127.0.0.1:19000/healthz",
        )

    def test_legacy_staging_baseline_rejects_v3(self) -> None:
        target = load_target("staging", TARGETS)
        with self.assertRaisesRegex(RuntimeError, "active staging v2"):
            _legacy_staging_baseline(
                target,
                mock.Mock(),
                {},
                {"schema": "usl-release/v3"},
            )

    def test_runtime_boundary_uses_exact_legacy_gate_for_v2(self) -> None:
        target = mock.Mock()
        runner = mock.Mock()
        runtime = {"generation": "glegacy"}
        baseline = {"schema": "usl-legacy-staging-baseline/v1", "status": "passed"}
        with (
            mock.patch("operations.stack._release", return_value=(
                {"schema": "usl-release/v2"}, "a" * 64, "{}",
            )),
            mock.patch(
                "operations.stack._legacy_staging_baseline", return_value=baseline,
            ) as legacy,
            mock.patch("operations.stack._gate") as strict,
        ):
            health, smoke = _runtime_boundary_gates(target, runner, TARGETS, runtime)
        self.assertIs(health, baseline)
        self.assertIs(smoke, baseline)
        legacy.assert_called_once_with(
            target, runner, runtime, {"schema": "usl-release/v2"},
        )
        strict.assert_not_called()

    def test_runtime_boundary_keeps_full_candidate_gates_for_v3(self) -> None:
        target = mock.Mock()
        runner = mock.Mock()
        runtime = {"generation": "gcandidate"}
        with (
            mock.patch("operations.stack._release", return_value=(
                {"schema": "usl-release/v3"}, "a" * 64, "{}",
            )),
            mock.patch("operations.stack._legacy_staging_baseline") as legacy,
            mock.patch(
                "operations.stack._gate",
                side_effect=[
                    {"schema": "health", "status": "passed"},
                    {"schema": "smoke", "status": "passed"},
                ],
            ) as strict,
        ):
            health, smoke = _runtime_boundary_gates(target, runner, TARGETS, runtime)
        self.assertEqual(health["schema"], "health")
        self.assertEqual(smoke["schema"], "smoke")
        self.assertEqual(strict.call_count, 2)
        legacy.assert_not_called()

    def test_select_latest_recovery_snapshot_requires_production_scope(self) -> None:
        with self.assertRaisesRegex(cohort.CohortError, "production durable cohort"):
            cohort.select_latest_recovery_snapshot([{
                "id": "a" * 64,
                "time": "2026-09-04T01:00:00Z",
                "tags": [
                    "usl-cohort", "durable", "target-staging", "recovery-eligible",
                ],
            }])

    def test_select_latest_recovery_snapshot_rejects_malformed_time(self) -> None:
        with self.assertRaisesRegex(cohort.CohortError, "invalid timestamp"):
            cohort.select_latest_recovery_snapshot([{
                "id": "a" * 64,
                "time": "later",
                "tags": [
                    "usl-cohort", "durable", "target-production", "recovery-eligible",
                ],
            }])

    def test_select_latest_recovery_snapshot_rejects_tied_time(self) -> None:
        snapshots = [
            {
                "id": character * 64,
                "time": "2026-09-04T01:00:00Z",
                "tags": [
                    "usl-cohort", "durable", "target-production", "recovery-eligible",
                ],
            }
            for character in ("a", "b")
        ]
        with self.assertRaisesRegex(cohort.CohortError, "ambiguous timestamp"):
            cohort.select_latest_recovery_snapshot(snapshots)

    def test_select_latest_recovery_snapshot_uses_latest_instant(self) -> None:
        snapshots = [
            {
                "id": "a" * 64,
                "time": "2026-09-04T00:59:59Z",
                "tags": [
                    "usl-cohort", "durable", "target-production", "recovery-eligible",
                ],
            },
            {
                "id": "b" * 64,
                "time": "2026-09-04T03:00:00+02:00",
                "tags": [
                    "usl-cohort", "durable", "target-production", "recovery-eligible",
                ],
            },
        ]
        self.assertEqual(cohort.select_latest_recovery_snapshot(snapshots), "b" * 64)

    def test_recovery_selection_binds_exact_verified_cohort(self) -> None:
        snapshot = "a" * 64
        verified = {
            "status": "verified",
            "durable_snapshot_id": snapshot,
            "target": "production",
            "cohort_schema": cohort.SCHEMA,
        }
        _validate_recovery_selection(snapshot, verified)
        for key, value in (
            ("durable_snapshot_id", "b" * 64),
            ("target", "staging"),
            ("cohort_schema", cohort.LEGACY_SCHEMA),
            ("status", "qualified"),
        ):
            changed = {**verified, key: value}
            with self.subTest(key=key), self.assertRaisesRegex(
                RuntimeError, "verification differs",
            ):
                _validate_recovery_selection(snapshot, changed)

    def test_release_prepare_requires_complete_owner_protected_secrets(self) -> None:
        target = load_target("production", TARGETS)
        path = target.value["secrets"]["env_file"]
        secret_text = "\n".join(
            f"{key}=qualified-{index}"
            for index, key in enumerate(target.value["secrets"]["allowed_keys"], 1)
        ) + "\n"

        class SecretRunner:
            def __init__(self, mode="600", text=secret_text):
                self.mode = mode
                self.text = text

            def run(self, command, *, check=True, input_text=None):
                if command[0] == "readlink":
                    return subprocess.CompletedProcess(command, 0, path + "\n", "")
                if command[0] == "stat":
                    return subprocess.CompletedProcess(command, 0, f"regular file|{self.mode}\n", "")
                if command[0] == "cat":
                    return subprocess.CompletedProcess(command, 0, self.text, "")
                raise AssertionError(command)

        self.assertEqual(_prepare_secret_contract(target, SecretRunner()), path)
        with self.assertRaisesRegex(RuntimeError, "permissions"):
            _prepare_secret_contract(target, SecretRunner(mode="640"))
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            _prepare_secret_contract(
                target,
                SecretRunner(text=secret_text.splitlines()[0] + "\n"),
            )

    def test_release_attempt_is_distinct_from_release_identity(self) -> None:
        self.assertEqual(_release_attempt("attempt-20260904-0001", "a" * 64), "attempt-20260904-0001")
        with self.assertRaisesRegex(RuntimeError, "distinct"):
            _release_attempt("a" * 64, "a" * 64)
        with self.assertRaisesRegex(RuntimeError, "missing or invalid"):
            _release_attempt("bad", "a" * 64)

    def test_release_attempt_claim_binds_the_complete_operation(self) -> None:
        target = load_target("production", TARGETS)
        operation = {
            "target": "production",
            "attempt": "attempt-20260904-a1b2c3d4",
            "source": "production",
            "candidate_release": "a" * 64,
            "snapshot": "b" * 64,
            "generation": "grelease-a1b2c3d4",
            "gitops_commit": None,
            "upgrade_plan_sha256": "c" * 64,
            "prepare_receipt_sha256": "d" * 64,
            "maintenance_receipt_sha256": "e" * 64,
            "operation_kind": "production-upgrade",
            "source_receipt_sha256": "f" * 64,
            "baseline_runtime_sha256": "1" * 64,
        }
        claim = {
            "schema": "usl-release-attempt/v3",
            **operation,
            "baseline_generation": "gprevious-a1b2c3d4",
            "operation_bundle_sha256": __import__("hashlib").sha256(
                json.dumps(operation, sort_keys=True, separators=(",", ":")).encode(),
            ).hexdigest(),
            "claimed_at": "2026-09-04T12:00:00Z",
            "status": "claimed",
        }
        claim["sha256"] = __import__("hashlib").sha256(
            json.dumps(claim, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest()

        self.assertEqual(
            _release_attempt_claim(
                claim,
                target=target,
                attempt=operation["attempt"],
                release=operation["candidate_release"],
            ),
            claim,
        )
        changed = dict(claim)
        changed["snapshot"] = "f" * 64
        with self.assertRaisesRegex(RuntimeError, "identity differs"):
            _release_attempt_claim(
                changed,
                target=target,
                attempt=operation["attempt"],
                release=operation["candidate_release"],
            )
        for field, replacement in (
            ("operation_kind", "staging-upgrade"),
            ("source_receipt_sha256", "2" * 64),
            ("baseline_runtime_sha256", "3" * 64),
        ):
            changed = json.loads(json.dumps(claim))
            changed[field] = replacement
            changed["sha256"] = __import__("hashlib").sha256(json.dumps(
                {key: item for key, item in changed.items() if key != "sha256"},
                sort_keys=True,
                separators=(",", ":"),
            ).encode()).hexdigest()
            with self.assertRaisesRegex(RuntimeError, "differs"):
                _release_attempt_claim(
                    changed,
                    target=target,
                    attempt=operation["attempt"],
                    release=operation["candidate_release"],
                )

    def _production_claim(self, **overrides):
        operation = {
            "target": "production",
            "attempt": "attempt-20260910-a1b2c3d4",
            "source": "production",
            "candidate_release": "a" * 64,
            "snapshot": "b" * 64,
            "generation": "grelease-a1b2c3d4",
            "gitops_commit": "9" * 40,
            "upgrade_plan_sha256": "c" * 64,
            "prepare_receipt_sha256": "d" * 64,
            "maintenance_receipt_sha256": "e" * 64,
            "operation_kind": "production-upgrade",
            "source_receipt_sha256": "f" * 64,
            "baseline_runtime_sha256": "1" * 64,
        }
        operation.update(overrides)
        claim = {
            "schema": "usl-release-attempt/v3",
            **operation,
            "baseline_generation": "gprevious-a1b2c3d4",
            "operation_bundle_sha256": hashlib.sha256(
                json.dumps(operation, sort_keys=True, separators=(",", ":")).encode(),
            ).hexdigest(),
            "claimed_at": "2026-09-10T02:00:00Z",
            "status": "claimed",
        }
        claim["sha256"] = hashlib.sha256(
            json.dumps(claim, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest()
        return claim

    def test_release_attempt_claim_accepts_the_recorded_gitops_commit(self) -> None:
        """The SSH view of a target records no canonical checkout of its own.

        Every claim the launcher writes carries the exact GitOps commit from
        its prepare receipt. Refusing that rejected, from this view, every
        claim this system produces, which wedged production retention and sat
        on the release-abort recovery path.
        """
        target = load_target("production", TARGETS)
        self.assertIsNone(target.value["compose"].get("canonical"))
        claim = self._production_claim()

        self.assertEqual(
            _release_attempt_claim(
                claim,
                target=target,
                attempt=claim["attempt"],
                release=claim["candidate_release"],
            ),
            claim,
        )

    def test_release_attempt_claim_reads_the_same_in_every_target_view(self) -> None:
        """A claim is immutable, so its identity cannot depend on who reads it.

        One target has two definitions. ``operations/targets-host`` declares
        ``compose.canonical`` and the launcher writes the claim there;
        ``operations/targets`` is the SSH view an operator reads it back
        through, and declares none. The recorded commit has to satisfy both, or
        the side that writes a claim is not the side that can act on it.
        """
        views = {
            "ssh": load_target("production", TARGETS),
            "host": load_target("production", HOST_TARGETS),
        }
        self.assertIsNone(views["ssh"].value["compose"].get("canonical"))
        self.assertIsNotNone(views["host"].value["compose"].get("canonical"))
        claim = self._production_claim()

        for view, target in views.items():
            with self.subTest(view=view):
                self.assertEqual(
                    _release_attempt_claim(
                        claim,
                        target=target,
                        attempt=claim["attempt"],
                        release=claim["candidate_release"],
                    ),
                    claim,
                )

    def test_release_attempt_claim_still_refuses_a_malformed_gitops_commit(self) -> None:
        target = load_target("production", TARGETS)
        for commit in ("not-a-commit", "9" * 39, "9" * 41, "Z" * 40):
            claim = self._production_claim(gitops_commit=commit)
            with self.subTest(commit=commit):
                with self.assertRaisesRegex(RuntimeError, "identity differs"):
                    _release_attempt_claim(
                        claim,
                        target=target,
                        attempt=claim["attempt"],
                        release=claim["candidate_release"],
                    )

    def test_unfinished_attempts_ignore_archived_and_side_car_run_states(self) -> None:
        """Only release-<identity>.json can still resume.

        The launcher archives a failed attempt beside its run state as
        release-<identity>.failed-<digest>.json. Treating that immutable
        evidence as live unfinished work is what dragged a release that had
        already succeeded back into the retention check.
        """
        target = load_target("production", TARGETS)
        live = "a" * 64
        archived = "b" * 64
        names = {
            f"release-{live}.json": {"status": "running", "attempt": "attempt-20260910-live0001"},
            f"release-{archived}.json": {"status": "admitted", "attempt": "attempt-20260910-done0001"},
            f"release-{archived}.failed-7a0ca97693f96152.json": {
                "status": "failed", "attempt": "attempt-20260910-done0001",
            },
            f"release-{archived}.manual-read-only-retry1.json": {
                "status": "failed", "attempt": "attempt-20260910-manual01",
            },
        }

        class Runner:
            def run(self, command, *, check=True, input_text=None):
                if command[0] == "find":
                    listing = "".join(f"{name}\tf\n" for name in names)
                    return subprocess.CompletedProcess(command, 0, listing, "")
                if command[0] == "cat":
                    return subprocess.CompletedProcess(
                        command, 0, json.dumps(names[command[1].rsplit("/", 1)[-1]]), "",
                    )
                raise AssertionError(command)

        self.assertEqual(
            _unfinished_release_attempts(target, Runner()),
            {"attempt-20260910-live0001"},
        )

    def test_release_boundary_rejects_a_different_operation_bundle(self) -> None:
        claim = {
            "operation_bundle_sha256": "a" * 64,
            "generation": "grelease-a1b2c3d4",
            "snapshot": "b" * 64,
        }
        boundary = dict(claim)
        _require_same_attempt_boundary(
            claim,
            boundary,
            generation=claim["generation"],
            snapshot=claim["snapshot"],
        )
        boundary["operation_bundle_sha256"] = "c" * 64
        with self.assertRaisesRegex(RuntimeError, "operation bundle differs"):
            _require_same_attempt_boundary(
                claim,
                boundary,
                generation=claim["generation"],
                snapshot=claim["snapshot"],
            )

    def test_forward_only_receipt_is_attempt_bound_and_tamper_evident(self) -> None:
        target = load_target("production", TARGETS)
        receipt = _forward_only_receipt(
            target=target,
            attempt="attempt-20260904-a1b2c3d4",
            release="a" * 64,
            snapshot="b" * 64,
            generation="grelease-a1b2c3d4",
            operation_bundle_sha256="c" * 64,
        )
        self.assertEqual(
            _validate_forward_only_receipt(
                receipt,
                target=target,
                attempt="attempt-20260904-a1b2c3d4",
                release="a" * 64,
                snapshot="b" * 64,
                generation="grelease-a1b2c3d4",
                operation_bundle_sha256="c" * 64,
            ),
            receipt,
        )
        changed = dict(receipt)
        changed["operation_bundle_sha256"] = "d" * 64
        with self.assertRaisesRegex(RuntimeError, "identity differs"):
            _validate_forward_only_receipt(
                changed,
                target=target,
                attempt="attempt-20260904-a1b2c3d4",
                release="a" * 64,
                snapshot="b" * 64,
                generation="grelease-a1b2c3d4",
                operation_bundle_sha256="c" * 64,
            )

    def test_quarantine_receipt_binds_attempt_release_and_generation(self) -> None:
        target = load_target("production", TARGETS)
        receipt = _release_boundary_receipt(
            schema="usl-release-quarantine/v2",
            status="quarantined",
            target=target,
            attempt="attempt-20260904-a1b2c3d4",
            release="a" * 64,
            snapshot="b" * 64,
            generation="grelease-a1b2c3d4",
            health={"status": "passed"},
            smoke={"status": "passed"},
            control_validation={"status": "passed"},
            operation_bundle_sha256="c" * 64,
        )

        validated = _validate_release_boundary_receipt(
            receipt,
            schema="usl-release-quarantine/v2",
            status="quarantined",
            target=target,
            attempt="attempt-20260904-a1b2c3d4",
            release="a" * 64,
        )

        self.assertEqual(validated["generation"], "grelease-a1b2c3d4")
        self.assertEqual(validated["status"], "quarantined")

    def test_quarantine_receipt_rejects_attempt_replay(self) -> None:
        target = load_target("production", TARGETS)
        receipt = _release_boundary_receipt(
            schema="usl-release-quarantine/v2",
            status="quarantined",
            target=target,
            attempt="attempt-20260904-a1b2c3d4",
            release="a" * 64,
            snapshot="b" * 64,
            generation="grelease-a1b2c3d4",
            health={"status": "passed"},
            smoke={"status": "passed"},
            control_validation={"status": "passed"},
            operation_bundle_sha256="c" * 64,
        )

        with self.assertRaisesRegex(RuntimeError, "identity differs"):
            _validate_release_boundary_receipt(
                receipt,
                schema="usl-release-quarantine/v1",
                status="quarantined",
                target=target,
                attempt="attempt-20260904-deadbeef",
                release="a" * 64,
            )

    def test_legacy_v1_boundary_remains_readable_without_v2_runtime_evidence(self) -> None:
        target = load_target("production", TARGETS)
        receipt = {
            "schema": "usl-release-admission/v1",
            "target": "production",
            "attempt": "attempt-20260904-legacy01",
            "release": "a" * 64,
            "snapshot": "b" * 64,
            "generation": "glegacy-boundary",
            "operation_bundle_sha256": "c" * 64,
            "health_sha256": "d" * 64,
            "smoke_sha256": "e" * 64,
            "control_validation_sha256": "f" * 64,
            "admitted_at": "2026-09-04T12:00:00Z",
            "status": "admitted",
        }
        receipt["sha256"] = __import__("hashlib").sha256(json.dumps(
            receipt, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        self.assertEqual(
            _validate_release_boundary_receipt(
                receipt,
                schema="usl-release-admission/v2",
                status="admitted",
                target=target,
                attempt=receipt["attempt"],
                release=receipt["release"],
            ),
            receipt,
        )

    def test_staging_v2_boundary_requires_runtime_evidence(self) -> None:
        target = load_target("staging", TARGETS)
        receipt = _release_boundary_receipt(
            schema="usl-release-admission/v2",
            status="admitted",
            target=target,
            attempt="attempt-20260904-staging2",
            release="a" * 64,
            snapshot="b" * 64,
            generation="gstaging-boundary",
            health={"status": "passed"},
            smoke={"status": "passed"},
            control_validation={"status": "passed"},
            operation_bundle_sha256="c" * 64,
        )
        with self.assertRaisesRegex(RuntimeError, "identity differs"):
            _validate_release_boundary_receipt(
                receipt,
                schema="usl-release-admission/v2",
                status="admitted",
                target=target,
                attempt=receipt["attempt"],
                release=receipt["release"],
            )

    def test_staging_runtime_evidence_is_exact_and_tamper_evident(self) -> None:
        target = load_target("staging", TARGETS)
        evidence = staging_runtime_evidence(operation_kind="staging-reset-from-production")
        self.assertEqual(
            _release_runtime_evidence(
                evidence,
                target=target,
                attempt=evidence["attempt"],
                release=evidence["release"],
                snapshot=evidence["snapshot"],
                generation=evidence["generation"],
                operation_kind=evidence["operation_kind"],
            ),
            evidence,
        )
        changed = json.loads(json.dumps(evidence))
        changed["auth_compose_admission"]["odoo_sso_enabled"] = False
        changed["sha256"] = __import__("hashlib").sha256(json.dumps(
            {key: item for key, item in changed.items() if key != "sha256"},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()).hexdigest()
        with self.assertRaisesRegex(RuntimeError, "authentication evidence differs"):
            _release_runtime_evidence(
                changed,
                target=target,
                attempt=evidence["attempt"],
                release=evidence["release"],
                snapshot=evidence["snapshot"],
                generation=evidence["generation"],
                operation_kind=evidence["operation_kind"],
            )

    def test_staging_reconcile_retry_returns_bound_authentication_evidence(self) -> None:
        configured = load_target("staging", TARGETS)
        target = mock.Mock(value=configured.value, project=configured.project, protected=False)
        target.name = "staging"
        runner = mock.Mock()
        target.runner.return_value = runner
        attempt = "attempt-20260904-staging"
        release_id = "a" * 64
        snapshot = "b" * 64
        generation = "grelease-staging1"
        checkpoint = {
            "snapshot": snapshot,
            "baseline_generation": "gbase",
            "baseline_runtime_sha256": "c" * 64,
            "sha256": "d" * 64,
        }
        prepare = {
            "gitops_commit": None,
            "upgrade_plan_sha256": "f" * 64,
            "sha256": "1" * 64,
            "prepared_at": "2026-09-04T00:00:00Z",
        }
        maintenance = {
            "sha256": "2" * 64,
            "observed_at": "2026-09-04T00:01:00Z",
        }
        operation = {
            "target": "staging",
            "attempt": attempt,
            "source": "staging",
            "candidate_release": release_id,
            "snapshot": snapshot,
            "generation": generation,
            "gitops_commit": prepare["gitops_commit"],
            "upgrade_plan_sha256": prepare["upgrade_plan_sha256"],
            "prepare_receipt_sha256": prepare["sha256"],
            "maintenance_receipt_sha256": maintenance["sha256"],
            "operation_kind": "staging-upgrade",
            "source_receipt_sha256": checkpoint["sha256"],
            "baseline_runtime_sha256": "c" * 64,
        }
        bundle = __import__("hashlib").sha256(json.dumps(
            operation, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        claim = {
            "schema": "usl-release-attempt/v3",
            **operation,
            "baseline_generation": "gbase",
            "operation_bundle_sha256": bundle,
            "claimed_at": "2026-09-04T00:01:01Z",
            "status": "claimed",
        }
        claim["sha256"] = __import__("hashlib").sha256(json.dumps(
            claim, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        evidence = staging_runtime_evidence(
            attempt=attempt,
            release=release_id,
            snapshot=snapshot,
            generation=generation,
        )
        admission = _release_boundary_receipt(
            schema="usl-release-admission/v2",
            status="admitted",
            target=target,
            attempt=attempt,
            release=release_id,
            snapshot=snapshot,
            generation=generation,
            health={"status": "passed"},
            smoke={"status": "passed"},
            control_validation={"status": "passed"},
            operation_bundle_sha256=bundle,
            runtime_evidence_sha256=evidence["sha256"],
        )
        attempt_path = f"{configured.value['state_directory']}/attempts/{attempt}/claim.json"
        admission_path = (
            f"{configured.value['state_directory']}/generations/{generation}/admission.json"
        )

        def run(command, *, check=True, input_text=None):
            if command[:1] == ["mkdir"]:
                return subprocess.CompletedProcess(command, 1, "", "exists")
            if command[:2] == ["cat", attempt_path]:
                return subprocess.CompletedProcess(command, 0, json.dumps(claim), "")
            if command[:2] == ["cat", admission_path]:
                return subprocess.CompletedProcess(command, 0, json.dumps(admission), "")
            return subprocess.CompletedProcess(command, 0, "", "")

        runner.run.side_effect = run
        baseline = {"generation": "gbase", "compose": {}}
        active = {"generation": generation, "compose": {}}
        arguments = argparse.Namespace(
            action="reconcile-staging", target="staging", targets=TARGETS,
            source=None, checkpoint_receipt=Path("/checkpoint.json"),
            candidate_release=Path("/release.json"), attempt_id=attempt,
            prepare_receipt=Path("/prepare.json"),
            maintenance_receipt=Path("/maintenance.json"),
            upgrade_plan=Path("/plan.json"), generation=generation,
            snapshot=None, replace=True, confirm="staging", json=True,
        )
        output = __import__("io").StringIO()
        with (
            contextlib.redirect_stdout(output),
            mock.patch("operations.stack.load_target", return_value=target),
            mock.patch("operations.stack.validate_release", return_value={"identity": release_id}),
            mock.patch("operations.stack._staging_checkpoint_receipt", return_value=checkpoint),
            mock.patch("operations.stack.inspect_runtime", side_effect=[baseline, baseline, active]),
            mock.patch("operations.stack._runtime_cas_sha256", return_value="c" * 64),
            mock.patch("operations.stack._prepare_receipt", return_value=prepare),
            mock.patch("operations.stack._maintenance_receipt", return_value=maintenance),
            mock.patch(
                "operations.stack._validated_release_upgrade_plan",
                return_value={"sha256": prepare["upgrade_plan_sha256"]},
            ),
            mock.patch(
                "operations.stack._read_path",
                side_effect=lambda _target, _runner, path: (
                    json.dumps(evidence)
                    if str(path).endswith("runtime-evidence.json") else "{}"
                ),
            ),
        ):
            self.assertEqual(release_command(arguments), 0)
        replay = json.loads(output.getvalue())
        self.assertEqual(replay["auth_compose_admission"], evidence["auth_compose_admission"])
        self.assertEqual(replay["pocket_id_admission"], evidence["pocket_id_admission"])
        self.assertEqual(replay["runtime_evidence"]["sha256"], evidence["sha256"])

        tampered = json.loads(json.dumps(evidence))
        tampered["pocket_id_admission"]["provider_enabled"] = False
        with (
            mock.patch("operations.stack.load_target", return_value=target),
            mock.patch("operations.stack.validate_release", return_value={"identity": release_id}),
            mock.patch("operations.stack._staging_checkpoint_receipt", return_value=checkpoint),
            mock.patch("operations.stack.inspect_runtime", side_effect=[baseline, baseline, active]),
            mock.patch("operations.stack._runtime_cas_sha256", return_value="c" * 64),
            mock.patch("operations.stack._prepare_receipt", return_value=prepare),
            mock.patch("operations.stack._maintenance_receipt", return_value=maintenance),
            mock.patch(
                "operations.stack._validated_release_upgrade_plan",
                return_value={"sha256": prepare["upgrade_plan_sha256"]},
            ),
            mock.patch(
                "operations.stack._read_path",
                side_effect=lambda _target, _runner, path: (
                    json.dumps(tampered)
                    if str(path).endswith("runtime-evidence.json") else "{}"
                ),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "authentication evidence differs"):
                release_command(arguments)

    def test_release_activate_requires_explicit_boundary_receipts(self) -> None:
        arguments = build_parser().parse_args([
            "--target", "production", "release", "activate",
            "--snapshot", "b" * 64,
            "--candidate-release", "/release.json",
            "--attempt-id", "attempt-20260904-a1b2c3d4",
            "--maintenance-receipt", "/maintenance.json",
            "--quarantine-receipt", "/quarantine.json",
        ])

        self.assertEqual(arguments.action, "activate")
        self.assertEqual(arguments.quarantine_receipt, Path("/quarantine.json"))
    def test_maintenance_receipt_binds_attempt_and_public_503(self) -> None:
        body = {
            "schema": "usl-maintenance-admission/v1",
            "target": "production",
            "attempt": "attempt-20260904-0001",
            "observed_at": "2026-09-04T12:00:00Z",
            "endpoints": {
                "https://odoo.unstaticlabs.com": {
                    "status_code": 503,
                    "body_sha256": "b" * 64,
                },
            },
            "status": "closed",
        }
        body["sha256"] = __import__("hashlib").sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest()
        self.assertEqual(
            _maintenance_receipt(
                body, target="production", attempt="attempt-20260904-0001",
            ),
            body,
        )
        changed = dict(body)
        changed["attempt"] = "attempt-other"
        with self.assertRaisesRegex(RuntimeError, "identity"):
            _maintenance_receipt(
                changed, target="production", attempt="attempt-20260904-0001",
            )

    def test_production_maintenance_covers_every_public_writer(self) -> None:
        target = load_target("production", TARGETS)
        required = _required_maintenance_endpoints(target)
        self.assertEqual(required, {
            "https://odoo.unstaticlabs.com/web/health",
            "https://odoo.unstaticlabs.com/websocket",
            "https://papers.unstaticlabs.com/api/schema/",
            "https://odoo-mcp.unstaticlabs.com/readyz",
        })
        body = {
            "schema": "usl-maintenance-admission/v1",
            "target": "production",
            "attempt": "attempt-20260904-0001",
            "observed_at": "2026-09-04T12:00:00Z",
            "endpoints": {
                endpoint: {"status_code": 503, "body_sha256": "b" * 64}
                for endpoint in required - {"https://odoo-mcp.unstaticlabs.com/readyz"}
            },
            "status": "closed",
        }
        body["sha256"] = __import__("hashlib").sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest()
        with self.assertRaisesRegex(RuntimeError, "endpoint coverage differs"):
            _maintenance_receipt(
                body,
                target="production",
                attempt="attempt-20260904-0001",
                required_endpoints=required,
            )

    def test_prepare_receipt_is_bound_to_attempt_release_and_render(self) -> None:
        body = {
            "schema": "usl-release-prepare/v1",
            "target": "production",
            "release": "a" * 64,
            "attempt": "attempt-20260904-0001",
            "prepared_at": "2026-09-04T11:59:00Z",
            "gitops_commit": None,
            "upgrade_plan_sha256": "f" * 64,
            "compose_sha256": "c" * 64,
            "services": ["odoo"],
            "images": ["ghcr.io/unstaticlabs/odoo@sha256:" + "d" * 64],
            "capacity": {},
            "runtime_changed": False,
            "status": "prepared",
        }
        body["sha256"] = __import__("hashlib").sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest()
        self.assertEqual(_prepare_receipt(
            body,
            target="production",
            attempt="attempt-20260904-0001",
            release="a" * 64,
        ), body)
        changed = dict(body)
        changed["compose_sha256"] = "e" * 64
        with self.assertRaisesRegex(RuntimeError, "digest"):
            _prepare_receipt(
                changed,
                target="production",
                attempt="attempt-20260904-0001",
                release="a" * 64,
            )

    def test_reconcile_rejects_compose_drift_after_preparation(self) -> None:
        prepared = {
            "target": "production",
            "release": "a" * 64,
            "gitops_commit": "e" * 40,
            "upgrade_plan_sha256": "f" * 64,
            "compose_sha256": "b" * 64,
            "services": ["odoo"],
            "images": ["image@sha256:" + "c" * 64],
            "runtime_changed": False,
            "status": "prepared",
        }
        _require_same_preparation(prepared, dict(prepared))
        changed = dict(prepared)
        changed["compose_sha256"] = "d" * 64
        with self.assertRaisesRegex(RuntimeError, "compose_sha256"):
            _require_same_preparation(changed, prepared)
        changed = dict(prepared)
        changed["gitops_commit"] = "f" * 40
        with self.assertRaisesRegex(RuntimeError, "gitops_commit"):
            _require_same_preparation(changed, prepared)
        changed = dict(prepared)
        changed["upgrade_plan_sha256"] = "a" * 64
        with self.assertRaisesRegex(RuntimeError, "upgrade_plan_sha256"):
            _require_same_preparation(changed, prepared)

    def test_release_prepare_renders_candidate_without_touching_runtime(self) -> None:
        target = load_target("production", TARGETS)
        independent_mcp = "ghcr.io/unstaticlabs/odoo-mcp@sha256:" + "d" * 64
        release = {
            "identity": "f" * 64,
            "components": {
                name: {"digest_reference": f"ghcr.io/unstaticlabs/{name}@sha256:" + "a" * 64}
                for name in ("distribution", "backup-tool", "paperless", "sign-dss", "receipt-fetcher", "receipt-egress")
            },
            "mcp": {"image": "ghcr.io/unstaticlabs/mcp@sha256:" + "b" * 64},
            "renderer": {"image": "ghcr.io/unstaticlabs/renderer@sha256:" + "c" * 64},
        }
        current = {
            "compose": {
                "project": target.project,
                "working_directory": "/release",
                "environment_file": "/release/production.env",
                "compose_files": ["/release/compose.yaml"],
                "profiles": [],
                "anchor_service": "odoo",
            },
            "volumes": {
                role: {"name": f"volume-{role}", "tier": definition["tier"]}
                for role, definition in target.value["volumes"].items()
            },
        }

        class PrepareRunner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                if command[-1] == "capabilities":
                    return subprocess.CompletedProcess(command, 0, '{"prepared_odoo_database":true}', "")
                if command[:2] == ["mktemp", "-d"]:
                    return subprocess.CompletedProcess(command, 0, "/tmp/usl-release-prepare.abc123\n", "")
                if command[-2:] == ["config", "--services"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        "odoo\nodoo-upgrade\npaperless-webserver\nodoo-mcp\n",
                        "",
                    )
                if command[-3:] == ["config", "--format", "json"]:
                    services = {
                        "odoo": {"image": release["components"]["distribution"]["digest_reference"]},
                        "odoo-upgrade": {"image": release["components"]["distribution"]["digest_reference"]},
                        "paperless-webserver": {"image": release["components"]["paperless"]["digest_reference"]},
                        "odoo-mcp": {"image": independent_mcp},
                    }
                    return subprocess.CompletedProcess(command, 0, json.dumps({"services": services}), "")
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = PrepareRunner()
        capacity = {"schema": "usl-storage-capacity/v2", "filesystems": {}, "warning": False}
        with (
            mock.patch("operations.stack._prepare_secret_contract"),
            mock.patch("operations.stack._require_restore_capacity", return_value=capacity),
            mock.patch("operations.stack._ensure_image"),
            mock.patch("operations.stack._measure_candidate_bytes", return_value={}),
            mock.patch("operations.stack._write_remote"),
            mock.patch("operations.stack._resource_overlay", return_value=None),
            mock.patch("operations.stack._generation_overlay", return_value="{}"),
        ):
            result = _prepare_release_candidate(target, runner, release, current)
        self.assertEqual(result["status"], "prepared")
        self.assertFalse(result["runtime_changed"])
        self.assertNotIn(release["mcp"]["image"], result["images"])
        flattened = [item for command in runner.commands for item in command]
        self.assertNotIn("stop", flattened)
        self.assertNotIn("up", flattened)

    def test_storage_status_rejects_running_service_on_legacy_volume(self) -> None:
        target = mock.Mock(
            name="production",
            value={
                "environment": "local",
                "services": {"odoo_db": "db"},
                "storage": {
                    "tiers": {
                        "bulk": {"path": "/srv/storage"},
                        "database": {"path": "/srv/db"},
                    },
                },
                "volumes": {
                    "odoo_postgres": {"tier": "database"},
                },
            },
        )
        target.name = "production"
        expected = "/srv/db/usl-odoo/production/generations/g20260903-a/odoo_postgres"

        class StatusRunner:
            def run(self, command, *, check=True):
                if command[0] == "findmnt":
                    source = "/dev/volume" if command[2] == "/srv/storage" else "/dev/root"
                    return subprocess.CompletedProcess(
                        command, 0, f"{source} ext4 uuid {command[2]}\n", "",
                    )
                if command[:3] == ["docker", "volume", "inspect"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        json.dumps(
                            {
                                "Options": {"device": expected, "o": "bind", "type": "none"},
                                "Mountpoint": "/srv/storage/docker/volumes/active/_data",
                            },
                        ),
                        "",
                    )
                if command[:2] == ["docker", "inspect"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        json.dumps(
                            [
                                {
                                    "Type": "volume",
                                    "Name": "usl-odoo-production-main-postgres",
                                },
                            ],
                        ),
                        "",
                    )
                if command[:2] == ["docker", "info"]:
                    return subprocess.CompletedProcess(command, 0, "/var/lib/docker\n", "")
                raise AssertionError(command)

        result = _storage_status(
            target,
            StatusRunner(),
            {
                "generation": "g20260903-a",
                "containers": [{"Service": "db", "Name": "db-1", "State": "running"}],
                "volumes": {
                    "odoo_postgres": {"name": "active", "tier": "database"},
                },
            },
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["volumes"]["odoo_postgres"]["runtime_status"], "wrong-runtime-volume")
        self.assertIn("running service does not mount the active volume: db/odoo_postgres", result["failures"])

    def _single_disk_status(self, contract, *, mountpoint="/", mounts=None):
        target = mock.Mock(
            value={
                "environment": "production",
                "services": {"odoo_db": "db"},
                "storage": {
                    "tiers": {
                        "bulk": {"path": "/srv/storage"},
                        "database": {"path": "/srv/db"},
                    },
                },
            },
        )
        target.name = "production"

        class SingleDiskRunner:
            def run(self, command, *, check=True):
                if command[0] == "findmnt":
                    source, target = (mounts or {}).get(command[2], ("/dev/sda1", mountpoint))
                    return subprocess.CompletedProcess(
                        command, 0, f"{source} ext4 uuid {target}\n", "",
                    )
                if command == ["cat", "/etc/usl-storage.json"]:
                    if contract is None:
                        return subprocess.CompletedProcess(command, 1, "", "No such file")
                    return subprocess.CompletedProcess(command, 0, json.dumps(contract), "")
                if command[:2] == ["docker", "info"]:
                    return subprocess.CompletedProcess(command, 0, "/srv/storage/docker\n", "")
                if command == ["containerd", "config", "dump"]:
                    return subprocess.CompletedProcess(
                        command, 0, "root = '/srv/storage/containerd'\n", "",
                    )
                raise AssertionError(command)

        return _storage_status(
            target,
            SingleDiskRunner(),
            {"generation": "g20261201-a", "containers": [], "volumes": {}},
        )

    def test_storage_status_accepts_a_declared_single_disk_host(self) -> None:
        result = self._single_disk_status({"schema": "usl-host-storage/v1", "layout": "single-disk"})
        self.assertEqual(result["failures"], [])
        self.assertEqual(result["status"], "passed")

    def test_storage_status_rejects_one_filesystem_without_a_declaration(self) -> None:
        for contract in (
            None,
            {"schema": "usl-host-storage/v1"},
            {"schema": "usl-host-storage/v1", "layout": "split"},
        ):
            with self.subTest(contract=contract):
                result = self._single_disk_status(contract)
                self.assertIn(
                    "bulk and database tiers resolve to the same filesystem", result["failures"],
                )

    def test_storage_status_rejects_a_single_disk_host_with_a_stray_mount(self) -> None:
        result = self._single_disk_status(
            {"schema": "usl-host-storage/v1", "layout": "single-disk"}, mountpoint="/srv",
        )
        self.assertIn("bulk and database tiers resolve to the same filesystem", result["failures"])

    def test_storage_status_accepts_a_single_disk_host_seen_from_the_release_container(self) -> None:
        result = self._single_disk_status(
            {"schema": "usl-host-storage/v1", "layout": "single-disk"},
            mounts={
                "/srv/storage": ("/dev/sda1[/srv/storage]", "/srv/storage"),
                "/srv/db": ("/dev/sda1[/srv/db]", "/srv/db"),
            },
        )
        self.assertEqual(result["failures"], [])
        self.assertEqual(result["status"], "passed")

    def test_storage_status_sees_one_filesystem_through_container_binds(self) -> None:
        # A split host whose volume did not mount: in the release container
        # both tiers are binds from the root disk, with different SOURCE text.
        binds = {
            "/srv/storage": ("/dev/sda1[/srv/storage]", "/srv/storage"),
            "/srv/db": ("/dev/sda1[/srv/db]", "/srv/db"),
        }
        for contract in (None, {"schema": "usl-host-storage/v1", "layout": "split"}):
            with self.subTest(contract=contract):
                result = self._single_disk_status(contract, mounts=binds)
                self.assertIn(
                    "bulk and database tiers resolve to the same filesystem", result["failures"],
                )

    def test_storage_status_rejects_a_single_disk_bind_from_a_stray_filesystem(self) -> None:
        result = self._single_disk_status(
            {"schema": "usl-host-storage/v1", "layout": "single-disk"},
            mounts={
                "/srv/storage": ("/dev/sdb[/storage]", "/srv/storage"),
                "/srv/db": ("/dev/sdb[/db]", "/srv/db"),
            },
        )
        self.assertIn("bulk and database tiers resolve to the same filesystem", result["failures"])

    def test_host_storage_layout_refuses_an_unknown_layout(self) -> None:
        class Runner:
            def __init__(self, stdout):
                self.stdout = stdout

            def run(self, command, *, check=True):
                return subprocess.CompletedProcess(command, 0, self.stdout, "")

        schema = "usl-host-storage/v1"
        for layout in ("hybrid", ["single-disk"], {"single-disk": True}):
            with self.subTest(layout=layout):
                with self.assertRaisesRegex(RuntimeError, "host storage layout is invalid"):
                    _host_storage_layout(Runner(json.dumps({"schema": schema, "layout": layout})))
        with self.assertRaisesRegex(RuntimeError, "host storage contract is not JSON"):
            _host_storage_layout(Runner("{"))
        for contract in (
            {"layout": "single-disk"},
            {"schema": "usl-host-storage/v2", "layout": "single-disk"},
            ["single-disk"],
        ):
            with self.subTest(contract=contract):
                with self.assertRaisesRegex(RuntimeError, "host storage contract schema"):
                    _host_storage_layout(Runner(json.dumps(contract)))
        self.assertEqual(
            _host_storage_layout(Runner(json.dumps({"schema": schema, "layout": "single-disk"}))),
            "single-disk",
        )
        self.assertEqual(_host_storage_layout(Runner(json.dumps({"schema": schema}))), "split")

    def test_cleanup_accepts_one_filesystem_only_on_a_declared_root_disk(self) -> None:
        target = mock.Mock(value={"storage": {"tiers": {
            "bulk": {"path": "/srv/storage"},
            "database": {"path": "/srv/db"},
        }}})

        class Runner:
            def __init__(self, mounts, contract):
                self.mounts = mounts
                self.contract = contract

            def run(self, command, *, check=True):
                if command[0] == "findmnt":
                    # Answer like findmnt: only the columns that --output names.
                    line = self.mounts.get(command[2])
                    if line is None:
                        return subprocess.CompletedProcess(command, 1, "", "")
                    columns = dict(zip(("SOURCE", "TARGET"), line.split()))
                    if len(columns) < 2:
                        return subprocess.CompletedProcess(command, 0, f"{line}\n", "")
                    output = command[command.index("--output") + 1].split(",")
                    stdout = " ".join(columns[column] for column in output)
                    return subprocess.CompletedProcess(command, 0, f"{stdout}\n", "")
                if command == ["cat", "/etc/usl-storage.json"]:
                    if self.contract is None:
                        return subprocess.CompletedProcess(command, 1, "", "No such file")
                    return subprocess.CompletedProcess(command, 0, json.dumps(self.contract), "")
                raise AssertionError(command)

        single_disk = {"schema": "usl-host-storage/v1", "layout": "single-disk"}
        split = {"schema": "usl-host-storage/v1", "layout": "split"}
        host_view = {"/srv/storage": "/dev/sda1 /", "/srv/db": "/dev/sda1 /"}
        bind_view = {
            "/srv/storage": "/dev/sda1[/srv/storage] /srv/storage",
            "/srv/db": "/dev/sda1[/srv/db] /srv/db",
        }
        for name, mounts in (("host view", host_view), ("bind view", bind_view)):
            with self.subTest(name):
                self.assertTrue(_declared_single_disk_on_root(target, Runner(mounts, single_disk)))
                self.assertFalse(_declared_single_disk_on_root(target, Runner(mounts, None)))
                self.assertFalse(_declared_single_disk_on_root(target, Runner(mounts, split)))
        refused = {
            "mount at /srv": {"/srv/storage": "/dev/sdb /srv", "/srv/db": "/dev/sdb /srv"},
            "different devices": {
                "/srv/storage": "/dev/sda1[/srv/storage] /srv/storage",
                "/srv/db": "/dev/sdb[/srv/db] /srv/db",
            },
            "different devices on /": {"/srv/storage": "/dev/sda1 /", "/srv/db": "/dev/sdb /"},
            "bind of a /srv filesystem": {
                "/srv/storage": "/dev/sdb[/storage] /srv/storage",
                "/srv/db": "/dev/sdb[/db] /srv/db",
            },
            "bind of another path": {
                "/srv/storage": "/dev/sda1[/srv/storage-old] /srv/storage",
                "/srv/db": "/dev/sda1[/srv/db] /srv/db",
            },
            "filesystem at the tier path": {
                "/srv/storage": "/dev/sdb /srv/storage",
                "/srv/db": "/dev/sda1[/srv/db] /srv/db",
            },
            "source without a device": {
                "/srv/storage": "[/srv/storage] /srv/storage",
                "/srv/db": "[/srv/db] /srv/db",
            },
            "tier not found": {"/srv/storage": "/dev/sda1 /"},
            "malformed output": {"/srv/storage": "/", "/srv/db": "/"},
        }
        for name, mounts in refused.items():
            with self.subTest(name):
                self.assertFalse(_declared_single_disk_on_root(target, Runner(mounts, single_disk)))

    def test_adoption_reads_the_recorded_active_release_manifest(self) -> None:
        target = mock.Mock(value={
            "state_directory": "/var/lib/usl-odoo/runtime/staging",
            "compose": {"resource_overlay": None},
            "ingress": {},
            "services": {"odoo": "odoo-staging"},
        })
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess(
            [], 0, json.dumps({"schema": "usl-release/v3"}), "",
        )
        with mock.patch("operations.stack._write_remote"), mock.patch(
            "operations.stack._runtime_images", return_value={}
        ), mock.patch("operations.stack._generation_overlay", return_value="{}"):
            _write_adopt_generation(
                target,
                runner,
                {"compose_files": ["/compose.yaml"]},
                "gstorage-active",
                {},
                "generation-network",
                "a" * 64,
                "/var/lib/usl-odoo/runtime/staging/generations/glegacy/usl-release.json",
            )
        self.assertIn(
            mock.call([
                "cat",
                "/var/lib/usl-odoo/runtime/staging/generations/glegacy/usl-release.json",
            ]),
            runner.run.call_args_list,
        )

    def test_active_generation_identity_uses_recorded_overlays_after_adoption(self) -> None:
        target = mock.Mock(value={
            "state_directory": "/var/lib/usl-odoo/runtime/production",
            "compose": {"resource_overlay": "compose.resources.production.json"},
        })
        generation = "gstorage-active"
        root = f"/var/lib/usl-odoo/runtime/production/generations/{generation}"
        current = {
            "compose": {
                "compose_files": [
                    "/gitops/compose.yaml",
                    "/var/lib/usl-odoo/runtime/production/generations/glegacy/compose.generation.json",
                ],
            },
            "active_state": {
                "generation": generation,
                "release_manifest": f"{root}/usl-release.json",
            },
        }
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, "", "")
        identity = _active_generation_identity(target, runner, current)
        self.assertEqual(
            identity["compose_files"],
            [
                "/gitops/compose.yaml",
                f"{root}/compose.resources.json",
                f"{root}/compose.generation.json",
            ],
        )
        self.assertEqual(runner.run.call_count, 3)

    def test_release_notification_is_bound_to_active_release_and_persistent_channel(self) -> None:
        release_id = "a" * 64
        target = mock.Mock(value={
            "environment": "production",
            "compose": {"default_network": "production-network"},
            "databases": {"odoo": {"service": "db", "name": "odoo", "user": "odoo"}},
            "secrets": {"env_file": "/secrets.env"},
        })
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess(
            [], 0,
            'USL_RELEASE_NOTIFICATION_RESULT={"channel": "usl_home.channel_distribution_updates", "message_id": 42, "release": "' + release_id + '", "status": "posted"}\n',
            "",
        )
        runtime = {
            "active_state": None,
            "volumes": {"odoo_filestore": {"name": "odoo-data"}},
        }
        release = {
            "identity": release_id,
            "build": {"workflow_url": "https://github.com/unstaticlabs/odoo/actions/runs/1"},
            "components": {"distribution": {"digest_reference": "odoo@sha256:" + "b" * 64}},
            "release_notes": {
                "schema": "usl-release-notes/v1",
                "title": "Safer releases",
                "summary": "The release is active.",
                "changes": ["Improved recovery."],
                "action_required": None,
            },
        }
        with mock.patch("operations.stack.inspect_runtime", return_value=runtime), mock.patch(
            "operations.stack._release", return_value=(release, "c" * 64, "{}")
        ):
            result = _notify_release(target, runner, release_id)
        self.assertEqual(result["message_id"], 42)
        program = runner.run.call_args.kwargs["input_text"]
        self.assertIn("usl_home.channel_distribution_updates", program)
        self.assertIn("base.partner_root", program)
        self.assertIn("message_post", program)
        self.assertNotIn("_bus_send", program)
        self.assertIn("https://github.com/unstaticlabs/odoo/actions/runs/1", program)
        release["build"] = {"operator_run_id": "manual-test", "evidence_sha256": "d" * 64}
        with mock.patch("operations.stack.inspect_runtime", return_value=runtime), mock.patch(
            "operations.stack._release", return_value=(release, "c" * 64, "{}")
        ):
            _notify_release(target, runner, release_id)
        operator_program = runner.run.call_args.kwargs["input_text"]
        self.assertIn("usl_release_notification_evidence_url=None", operator_program)
        self.assertNotIn("https://github.com", operator_program)
        self.assertIn("if evidence_url:", operator_program)
        compile(operator_program, "notification", "exec")

    def test_recovery_mcp_keeps_public_identity_and_uses_isolated_transport(self):
        from operations.stack import _recovery_proof_environment
        target = load_target("production", TARGETS)
        services = {name: {"environment": {}} for name in target.value["services"].values()}
        services[target.value["services"]["paperless"]]["environment"]["PAPERLESS_DBPASS"] = "fixture"
        services[target.value["services"]["odoo"]]["environment"]["ODOO_DB_PASSWORD"] = "fixture"
        with mock.patch("operations.stack._write_remote") as write:
            paths, evidence = _recovery_proof_environment(target, mock.Mock(),
                "/proof/daily-test", {"services": services}, "a" * 64, "b" * 64)
        content = next(c.args[3] for c in write.call_args_list if c.args[2] == paths["mcp"])
        values = dict(line.split("=", 1) for line in content.splitlines())
        self.assertEqual(values["ODOO_PUBLIC_ORIGIN"], target.value["endpoints"]["odoo"])
        self.assertEqual(values["ODOO_INTERNAL_ORIGIN"], "http://odoo:8069")
        self.assertEqual(values["MCP_ALLOW_LOCAL_HTTP_ODOO"], "false")
        for key in ("MCP_PUBLIC_ORIGIN", "MCP_ALLOWED_ORIGINS", "MCP_OAUTH_TRUSTED_ORIGINS"):
            self.assertEqual(values[key], target.value["endpoints"]["mcp"])
        self.assertNotIn("ODOO_API_KEY", values)
        self.assertEqual(evidence["status"], "passed")

    def test_recovery_accepts_relative_filestore_names_but_rejects_traversal(self):
        from operations.stack import _recovery_proof_durable_state, _recovery_proof_names
        target = load_target("production", TARGETS)
        names = _recovery_proof_names(target, "daily-fixture")
        for sample, expected in (("ab/" + "a" * 40, "durable sample is missing"),
                ("../outside", "sample path is unsafe"), ("attachment name.pdf", "durable sample is missing")):
            runner = mock.Mock()
            runner.run.return_value = subprocess.CompletedProcess([], 1, "", "")
            with self.subTest(sample=sample), mock.patch("operations.stack._recovery_proof_query",
                    side_effect=[{"sample": sample}, {}]):
                with self.assertRaisesRegex(RuntimeError, expected):
                    _recovery_proof_durable_state(target, runner, names,
                        {"components": {"paperless": {"digest_reference": "fixture"}}}, {}, "/proof", {})

    def test_recovery_file_probe_checks_containment_and_content(self):
        from operations.stack import RECOVERY_FILE_SAMPLE_SCRIPT
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "filestore"
            root.mkdir()
            stored = root / "ordinary attachment.pdf"
            stored.write_bytes(b"preserved content")
            outside = Path(directory) / "outside"
            outside.write_bytes(b"outside content")
            escaped = root / "link"
            escaped.symlink_to(outside)
            def probe(path):
                return subprocess.run([__import__("sys").executable, "-c",
                    RECOVERY_FILE_SAMPLE_SCRIPT, str(path), str(root)], capture_output=True, text=True)
            valid = probe(stored)
            self.assertEqual(valid.returncode, 0)
            self.assertEqual(valid.stdout.strip(), "1:" + hashlib.sha256(b"preserved content").hexdigest())
            for path in (outside, escaped, root / "missing"):
                with self.subTest(path=path):
                    self.assertNotEqual(probe(path).returncode, 0)

    def test_recovery_exited_service_fails_without_readiness_retries(self):
        from operations.stack import (_recovery_proof_runtime_health_once,
            _recovery_proof_runtime_health, _recovery_proof_names, RecoveryProofServiceExited)
        target = load_target("production", TARGETS)
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, "exited\n", "")
        names = _recovery_proof_names(target, "daily-fixture")
        with self.assertRaisesRegex(RecoveryProofServiceExited, "stopped: exited"):
            _recovery_proof_runtime_health_once(target, runner, names, {})
        self.assertEqual(runner.run.call_count, 1)
        with mock.patch("operations.stack._require_recovery_proof_deadline"), mock.patch(
            "operations.stack._recovery_proof_runtime_health_once",
            side_effect=RecoveryProofServiceExited("stopped"),
        ) as health, mock.patch("operations.stack.time.sleep") as sleep:
            with self.assertRaises(RecoveryProofServiceExited):
                _recovery_proof_runtime_health(target, runner, names, {}, started=0, deadline_at="fixture")
        self.assertEqual(health.call_count, 1)
        sleep.assert_not_called()

    def test_recovery_sign_uses_restored_credentials_and_generated_configuration(self):
        from operations.stack import _start_recovery_proof_runtime, _recovery_proof_names
        target = load_target("production", TARGETS)
        names = _recovery_proof_names(target, "daily-fixture")
        images = {name: "ghcr.io/unstaticlabs/odoo-mcp@sha256:" + "a" * 64 for name in target.value["services"].values()}
        release = {"components": {key: {"digest_reference": "fixture@sha256:" + "a" * 64}
            for key in ("distribution", "paperless", "sign-dss")}, "renderer": {"image": "fixture"}}
        env = {key: "/generated/" + key for key in
            ("odoo", "dss", "paperless", "mcp", "personal-ai", "better-auth", "credential-encryption-key")}
        with mock.patch("operations.stack._run_recovery_proof_container", return_value="fixture") as start:
            _start_recovery_proof_runtime(target, mock.Mock(), "daily-fixture", "/proof",
                names, release, images, env)
        sign = next(call for call in start.call_args_list if call.args[3] == "sign")
        self.assertTrue(sign.kwargs["env_file"][0].endswith("/sign-secrets/dss.env"))
        self.assertEqual(sign.kwargs["env_file"][1], env["dss"])

    def test_recovery_quarantine_uses_its_disposable_environment_only(self):
        from operations.stack import _run_production_boundary_script
        target = load_target("production", TARGETS)
        target.value["compose"]["canonical"] = {"environment_file": "/production-runtime.env"}
        runner = mock.Mock()
        fingerprint = "a" * 64
        runner.run.return_value = subprocess.CompletedProcess([], 0,
            'USL_PRODUCTION_QUARANTINE=' + json.dumps({"status": "passed", "candidate_fingerprint": fingerprint}), '')
        release = {"components": {"distribution": {"digest_reference": "odoo@sha256:" + "b" * 64}}}
        for isolated in (None, "/proof/database.env"):
            _run_production_boundary_script(target, runner, release, "isolated-network",
                {"odoo_filestore": "disposable-filestore"}, "production_quarantine.py",
                fingerprint, "USL_PRODUCTION_QUARANTINE=", environment_file=isolated)
            command = runner.run.call_args.args[0]
            files = [command[i+1] for i, v in enumerate(command) if v == "--env-file"]
            expected = [isolated] if isolated else [target.value["compose"]["canonical"]["environment_file"], target.value["secrets"]["env_file"]]
            self.assertEqual(files, expected)
            self.assertIn("isolated-network", command)
            self.assertIn("disposable-filestore:/var/lib/odoo", command)

    def test_release_notification_rejects_untrusted_identity(self) -> None:
        target = mock.Mock(value={"environment": "production"})
        with self.assertRaisesRegex(RuntimeError, "identity"):
            _notify_release(target, mock.Mock(), "../release")

    def test_retention_keeps_latest_daily_weekly_monthly_and_yearly_points(self) -> None:
        now = datetime(2026, 9, 3, 12, tzinfo=UTC)
        snapshots = [
            {
                "id": f"{index:064x}",
                "time": (now - timedelta(days=index)).isoformat(),
                "tags": ["usl-cohort", "durable", "recovery-eligible", "target-production"],
            }
            for index in range(500)
        ]
        retained = cohort.select_retained_snapshots(snapshots)
        self.assertIn(f"{0:064x}", retained)
        self.assertIn(f"{13:064x}", retained)
        self.assertNotIn(f"{499:064x}", retained)
        self.assertGreaterEqual(len(retained), 14)

    def test_retention_keeps_cache_for_every_retained_durable_run(self) -> None:
        now = datetime(2026, 9, 3, 12, tzinfo=UTC)
        release = "release-" + "a" * 64

        def item(index, classification, age):
            return {
                "id": f"{index:064x}",
                "time": (now - timedelta(days=age)).isoformat(),
                "tags": [
                    "usl-cohort", classification, "target-production",
                    "recovery-eligible" if classification == "durable" else release,
                    "run-proof-daily-" + f"{index:016x}",
                ],
            }

        durable = [item(1, "durable", 0), item(2, "durable", 1000)]
        cache = [item(11, "cache", 0), item(12, "cache", 1000)]
        cache[0]["tags"][-1] = durable[0]["tags"][-1]
        cache[1]["tags"][-1] = durable[1]["tags"][-1]
        environments = [durable, cache]
        with mock.patch.object(cohort, "restic_environment", return_value={}), mock.patch.object(
            cohort, "_inventory", side_effect=environments
        ):
            from scripts.tests.test_usable_recovery_anchor import anchor
            plan = cohort.plan_retention(now, protected_anchor=anchor(
                proof_id="daily-" + f"{1:016x}", run_id="proof-daily-" + f"{1:016x}",
                durable_snapshot_id=durable[0]["id"], cache_snapshot_id=cache[0]["id"]))
        self.assertIn(durable[0]["id"], plan["retain_durable"])
        self.assertIn(cache[0]["id"], plan["retain_cache"])
        self.assertNotIn(cache[0]["id"], plan["delete_cache"])

    def test_retention_refuses_orphaned_retained_durable_snapshot(self) -> None:
        now = datetime(2026, 9, 3, 12, tzinfo=UTC)
        durable = [{
            "id": "a" * 64,
            "time": now.isoformat(),
            "tags": [
                "usl-cohort", "durable", "target-production", "recovery-eligible",
                "run-proof-daily-" + "a" * 16,
            ],
        }]
        with mock.patch.object(cohort, "restic_environment", return_value={}), mock.patch.object(
            cohort, "_inventory", side_effect=[durable, []]
        ), self.assertRaisesRegex(cohort.CohortError, "cache snapshot is missing"):
            from scripts.tests.test_usable_recovery_anchor import anchor
            cohort.plan_retention(now, protected_anchor=anchor())

    def test_staging_retention_expires_both_repositories_after_24_hours(self) -> None:
        now = datetime(2026, 9, 5, 12, tzinfo=UTC)
        def snapshot(number, kind, age, target="staging"):
            return {"id": f"{number:064x}", "time": (now - age).isoformat(),
                    "tags": ["usl-cohort", kind, f"target-{target}"]}
        durable = [snapshot(1, "durable", timedelta(hours=23)),
                   snapshot(2, "durable", timedelta(hours=24)),
                   snapshot(3, "durable", timedelta(days=3), "production")]
        cache = [snapshot(4, "cache", timedelta(hours=23)),
                 snapshot(5, "cache", timedelta(days=2)),
                 snapshot(6, "cache", timedelta(days=3), "production")]
        with mock.patch.dict(cohort.os.environ, {"USL_TARGET": "staging"}), mock.patch.object(
            cohort, "restic_environment", return_value={},
        ), mock.patch.object(cohort, "_inventory", side_effect=[durable, cache]):
            plan = cohort.plan_retention(now)
        self.assertEqual(plan["policy"], {"maximum_age_hours": 24})
        self.assertEqual(plan["retain_durable"], [f"{1:064x}"])
        self.assertEqual(plan["delete_durable"], [f"{2:064x}"])
        self.assertEqual(plan["retain_cache"], [f"{4:064x}"])
        self.assertEqual(plan["delete_cache"], [f"{5:064x}"])

    def test_staging_retention_rejects_ambiguous_targets(self) -> None:
        snapshot = {"id": "a" * 64, "time": datetime.now(UTC).isoformat(),
                    "tags": ["usl-cohort", "durable", "target-staging", "target-production"]}
        with self.assertRaisesRegex(cohort.CohortError, "ambiguous target"):
            cohort._staging_retention([snapshot], [], datetime.now(UTC))

    def test_staging_prune_acquires_the_operation_lock(self) -> None:
        target = load_target("staging", TARGETS)
        runner = mock.Mock()
        arguments = build_parser().parse_args(["--target", "staging", "backup", "prune", "--json"])
        release = {"components": {"backup-tool": {"digest_reference": "backup-image"}}}
        with mock.patch.object(type(target), "runner", return_value=runner), mock.patch("operations.stack.load_target", return_value=target), mock.patch(
            "operations.stack.inspect_runtime", return_value={"volumes": {}},
        ), mock.patch("operations.stack._release", return_value=(release, "sha", "raw")), mock.patch(
            "operations.stack._secret_file",
        ), mock.patch("operations.stack.runtime_lock") as lock, mock.patch(
            "operations.stack._run_cohort", return_value={"status": "applied"},
        ) as run, mock.patch(
            "operations.stack._cleanup_captures",
            return_value={
                "protected_captures": ["intent-" + "a" * 48],
                "delete_captures": ["intent-" + "b" * 48],
            },
        ), mock.patch(
            "operations.stack._validated_cleanup_captures",
            return_value=[target.value["state_directory"] + "/intent-" + "b" * 48],
        ), mock.patch("builtins.print") as printed:
            self.assertEqual(backup_command(arguments), 0)
        lock.assert_called_once()
        self.assertEqual(lock.call_args.args[2], "retention")
        run.assert_called_once_with(target, runner, "backup-image", "retention-apply", [], volumes={})
        runner.run.assert_called_once_with(
            ["rm", "-rf", "--", target.value["state_directory"] + "/intent-" + "b" * 48],
        )
        result = json.loads(printed.call_args.args[0])
        self.assertEqual(result["status"], "applied")
        self.assertEqual(result["delete_captures"], ["intent-" + "b" * 48])
        self.assertEqual(result["protected_captures"], ["intent-" + "a" * 48])

    def test_previous_generation_identity_rejects_paths_not_derived_from_state(self) -> None:
        target = mock.Mock(value={
            "state_directory": "/var/lib/usl-odoo/runtime/production",
            "compose": {"resource_overlay": None},
            "volumes": {"odoo_postgres": {}},
        })
        active = {
            "generation": "gcandidate",
            "volumes": {"odoo_postgres": "candidate-db"},
            "network": "candidate-network",
            "release_manifest": "/var/lib/usl-odoo/runtime/production/generations/gcandidate/usl-release.json",
            "snapshot": "a" * 64,
            "previous": {
                "generation": "gprevious",
                "volumes": {"odoo_postgres": "previous-db"},
                "network": "previous-network",
                "release_manifest": "/tmp/untrusted.json",
                "snapshot": "b" * 64,
            },
        }
        current = {
            "compose": {
                "compose_files": [
                    "/gitops/compose.yaml",
                    "/var/lib/usl-odoo/runtime/production/generations/gcandidate/compose.generation.json",
                ],
            },
            "active_state": active,
        }
        with self.assertRaisesRegex(RuntimeError, "manifest path"):
            _previous_generation_identity(target, mock.Mock(), current)

    def test_staging_abort_refuses_legacy_v2_without_exact_compose_identity(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        generation = "g20260903-storage-a"
        root = f"{target.value['state_directory']}/generations/{generation}"
        current = {
            "compose": {
                "project": target.project,
                "working_directory": "/gitops/staging",
                "environment_file": "/runtime/staging.env",
                "profiles": [],
                "anchor_service": "odoo-staging",
                "compose_files": ["/gitops/staging/compose.yaml"],
            },
            "active_state": {
                "generation": "g20260904-v3",
                "previous": {
                    "generation": generation,
                    "volumes": {
                        role: f"legacy-{role}"
                        for role in target.value["volumes"]
                    },
                    "network": "legacy-network",
                    "release_manifest": f"{root}/usl-release.json",
                    "snapshot": "b" * 64,
                },
            },
        }

        class LegacyReleaseRunner:
            release = {"schema": "usl-release/v2"}

            def run(self, command, *, check=True):
                if command[:2] == ["test", "-f"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[:1] == ["cat"]:
                    return subprocess.CompletedProcess(
                        command, 0, json.dumps(self.release), "",
                    )
                raise AssertionError(command)

        with self.assertRaisesRegex(RuntimeError, "lacks its exact Compose identity"):
            _previous_generation_identity(target, LegacyReleaseRunner(), current)

        malformed = LegacyReleaseRunner()
        malformed.release = {"schema": "usl-release/v3"}
        with self.assertRaisesRegex(RuntimeError, "rollback release manifest is invalid"):
            _previous_generation_identity(target, malformed, current)

    def test_staging_abort_admits_only_the_recorded_legacy_v2_compose_identity(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        generation = "g20260903-storage-a"
        state_root = target.value["state_directory"]
        working = f"{state_root}/validation-8973f9ee903"
        release_path = f"{state_root}/generations/{generation}/usl-release.json"
        legacy = {
            "project": target.project,
            "working_directory": working,
            "environment_file": target.value["compose"]["adoption"]["candidate"]["environment_file"],
            "profiles": target.value["compose"]["profiles"],
            "anchor_service": "odoo",
            "compose_files": [
                f"{working}/compose.yaml",
                f"{working}/compose.resources.json",
                f"{working}/usl-staging-proxy-generation.json",
                f"{state_root}/generations/{generation}/compose.resources.json",
                f"{state_root}/generations/{generation}/compose.generation.json",
            ],
        }
        current = {
            "compose": {
                "project": target.project,
                "working_directory": "/gitops/staging",
                "environment_file": "/runtime/staging.env",
                "profiles": target.value["compose"]["profiles"],
                "anchor_service": "odoo-staging",
                "compose_files": ["/gitops/staging/compose.yaml"],
            },
            "active_state": {
                "generation": "gcandidate",
                "previous": {
                    "generation": generation,
                    "volumes": {role: f"legacy-{role}" for role in target.value["volumes"]},
                    "network": "legacy-network",
                    "release_manifest": release_path,
                    "snapshot": "b" * 64,
                    "compose": legacy,
                },
            },
        }

        class LegacyRunner:
            def run(self, command, *, check=True):
                if command[:2] in (["test", "-f"], ["test", "-d"]):
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[:2] == ["readlink", "-f"]:
                    return subprocess.CompletedProcess(command, 0, command[-1] + "\n", "")
                if command[:1] == ["cat"]:
                    return subprocess.CompletedProcess(command, 0, '{"schema":"usl-release/v2"}', "")
                if command[-2:] == ["config", "--services"]:
                    services = set(target.value["services"].values())
                    services.remove("odoo-staging")
                    services.add("odoo")
                    return subprocess.CompletedProcess(command, 0, "\n".join(sorted(services)) + "\n", "")
                raise AssertionError(command)

        with mock.patch("operations.stack.validate_release", return_value={"schema": "usl-release/v2"}):
            identity, state = _previous_generation_identity(target, LegacyRunner(), current)
        self.assertEqual(identity, legacy)
        self.assertEqual(json.loads(state)["generation"], generation)

        poisoned = json.loads(json.dumps(current))
        poisoned["active_state"]["previous"]["compose"]["compose_files"][0] = "/tmp/compose.yaml"
        with self.assertRaisesRegex(RuntimeError, "outside the validation perimeter"):
            _previous_generation_identity(target, LegacyRunner(), poisoned)

    def test_first_v3_state_records_exact_legacy_compose_identity_for_late_rollback(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        legacy = {
            "container_id": "runtime-only",
            "project": target.project,
            "working_directory": target.value["state_directory"] + "/validation-8973f9ee903",
            "environment_file": target.value["compose"]["adoption"]["candidate"]["environment_file"],
            "profiles": target.value["compose"]["profiles"],
            "anchor_service": "odoo",
            "compose_files": [target.value["state_directory"] + "/validation-8973f9ee903/compose.yaml"],
        }
        current = {
            "generation": "g20260903-storage-a",
            "compose": legacy,
            "active_state": {
                "network": "legacy-network",
                "release_manifest": target.value["state_directory"] + "/generations/g20260903-storage-a/usl-release.json",
                "snapshot": "a" * 64,
            },
            "volumes": {
                role: {"name": f"legacy-{role}"}
                for role in target.value["volumes"]
            },
        }
        previous = _previous_generation_record(target, current)
        self.assertEqual(previous["compose"]["anchor_service"], "odoo")
        self.assertNotIn("container_id", previous["compose"])
        self.assertEqual(previous["compose"]["compose_files"], legacy["compose_files"])

    def test_post_activation_abort_removes_canonical_anchor_before_legacy_v2_restart(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        current_identity = {
            "project": target.project,
            "working_directory": "/gitops/staging",
            "environment_file": "/runtime/staging.env",
            "profiles": [],
            "anchor_service": "odoo-staging",
            "compose_files": ["/gitops/staging/compose.yaml"],
        }
        legacy_identity = {
            **current_identity,
            "anchor_service": "odoo",
            "compose_files": ["/runtime/legacy-v2.json"],
        }
        current = {
            "compose": current_identity,
            "active_state": {"generation": "gv3"},
        }

        class Runner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                if command[:2] == ["test", "-f"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[:2] == ["docker", "ps"]:
                    return subprocess.CompletedProcess(command, 0, "canonical-id\n", "")
                if command[:3] == ["docker", "inspect", "canonical-id"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        json.dumps({
                            "com.docker.compose.project": target.project,
                            "com.docker.compose.service": "odoo-staging",
                        }),
                        "",
                    )
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = Runner()
        with mock.patch("operations.stack.inspect_runtime", return_value=current), mock.patch(
            "operations.stack._previous_generation_identity",
            return_value=(legacy_identity, '{"generation":"legacy"}'),
        ), mock.patch(
            "operations.stack._start_rollback_identity",
        ) as starter, mock.patch(
            "operations.stack._runtime_boundary_gates",
            return_value=({"status": "passed"}, {"status": "passed"}),
        ) as gates:
            result = _abort_to_previous_generation(target, runner, TARGETS)
        remove = ["docker", "rm", "--force", "canonical-id"]
        self.assertIn(remove, runner.commands)
        # The shared starter keeps the recovered legacy Odoo behind the stable gateway.
        starter.assert_called_once_with(target, runner, legacy_identity)
        gates.assert_called_once()
        self.assertEqual(result["status"], "rolled-back")

    def test_release_abort_restores_adopted_runtime_and_proves_it(self) -> None:
        target = mock.Mock()
        target.name = "production"
        target.value = {
                "state_directory": "/var/lib/usl-odoo/runtime/production",
                "compose": {"resource_overlay": None, "anchor_service": "odoo"},
                "volumes": {"odoo_postgres": {}},
                "services": {"odoo": "odoo", "odoo_db": "db"},
            }
        candidate_file = "/var/lib/usl-odoo/runtime/production/generations/gcandidate/compose.generation.json"
        current = {
            "compose": {
                "project": "usl-odoo-production-main",
                "working_directory": "/gitops",
                "environment_file": "/run/prod.env",
                "profiles": [],
                "compose_files": ["/gitops/compose.yaml", candidate_file],
            },
            "active_state": {
                "generation": "gcandidate",
                "volumes": {"odoo_postgres": "candidate-db"},
                "network": "candidate-network",
                "release_manifest": "/var/lib/usl-odoo/runtime/production/generations/gcandidate/usl-release.json",
                "snapshot": "a" * 64,
                "previous": {
                    "generation": "adopted",
                    "volumes": {"odoo_postgres": "legacy-db"},
                    "network": None,
                    "release_manifest": None,
                    "snapshot": None,
                },
            },
        }

        class Runner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                if command[:2] == ["test", "-f"] and command[-1].endswith(
                    ("/activation-started.json", "/admission.json"),
                ):
                    return subprocess.CompletedProcess(command, 1, "", "")
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = Runner()
        with mock.patch("operations.stack.inspect_runtime", return_value=current), mock.patch(
            "operations.stack._runtime_boundary_gates",
            return_value=({"status": "passed"}, {"status": "passed"}),
        ):
            result = _abort_to_previous_generation(target, runner, TARGETS)
        self.assertEqual(result["status"], "rolled-back")
        up = next(command for command in runner.commands if "up" in command)
        self.assertNotIn(candidate_file, up)
        self.assertIn("--no-deps", up)
        self.assertNotIn("gateway", up[up.index("up") + 1:])
        self.assertIn(
            ["rm", "-f", "/var/lib/usl-odoo/runtime/production/active.json"],
            runner.commands,
        )

    def test_release_abort_rejects_an_admitted_generation(self) -> None:
        target = mock.Mock()
        target.name = "production"
        target.value = {"state_directory": "/var/lib/usl-odoo/runtime/production"}
        current = {"generation": "gcandidate"}

        class Runner:
            def run(self, command, *, check=True, input_text=None):
                return subprocess.CompletedProcess(command, 0, "", "")

        with (
            mock.patch("operations.stack.inspect_runtime", return_value=current),
            self.assertRaisesRegex(RuntimeError, "forward-only boundary"),
        ):
            _abort_to_previous_generation(target, Runner(), TARGETS)

    def test_release_abort_recognizes_an_already_restored_admitted_baseline(self) -> None:
        target = mock.Mock()
        target.name = "production"
        target.value = {
            "state_directory": "/var/lib/usl-odoo/runtime/production",
            "compose": {"canonical": None},
        }
        attempt = "attempt-20260904-a1b2c3d4"
        baseline = "gprevious-a1b2c3d4"
        operation = {
            "target": "production",
            "attempt": attempt,
            "source": "production",
            "candidate_release": "a" * 64,
            "snapshot": "b" * 64,
            "generation": "gcandidate-a1b2c3d4",
            "gitops_commit": None,
            "upgrade_plan_sha256": "c" * 64,
            "prepare_receipt_sha256": "d" * 64,
            "maintenance_receipt_sha256": "e" * 64,
        }
        claim = {
            "schema": "usl-release-attempt/v2",
            **operation,
            "baseline_generation": baseline,
            "operation_bundle_sha256": __import__("hashlib").sha256(
                json.dumps(operation, sort_keys=True, separators=(",", ":")).encode(),
            ).hexdigest(),
            "claimed_at": "2026-09-04T12:00:00Z",
            "status": "claimed",
        }
        claim["sha256"] = __import__("hashlib").sha256(
            json.dumps(claim, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest()
        marker = {
            "schema": "usl-maintenance-marker/v1",
            "target": "production",
            "attempt": attempt,
            "enabled_at": "2026-09-04T11:59:00Z",
        }
        marker["sha256"] = __import__("hashlib").sha256(
            json.dumps(marker, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest()

        class Runner:
            def run(self, command, *, check=True, input_text=None):
                if command[:2] == ["test", "-f"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[0] == "cat":
                    value = marker if command[-1].endswith("/maintenance") else claim
                    return subprocess.CompletedProcess(command, 0, json.dumps(value), "")
                if command[:2] == ["docker", "compose"]:
                    assert "--no-recreate" in command and "--force-recreate" not in command
                    return subprocess.CompletedProcess(command, 0, "", "")
                raise AssertionError(command)

        with (
            mock.patch("operations.stack._compose_services", return_value=["odoo"]),
            mock.patch("operations.stack.compose_command", side_effect=lambda identity, args: ["docker", "compose", *args]),
            mock.patch(
                "operations.stack.inspect_runtime",
                return_value={"generation": baseline, "compose": {}},
            ),
            mock.patch(
                "operations.stack._runtime_boundary_gates",
                return_value=({"status": "passed"}, {"status": "passed"}),
            ),
        ):
            result = _abort_to_previous_generation(
                target,
                Runner(),
                TARGETS,
                attempt=attempt,
            )
        self.assertEqual(result["status"], "already-rolled-back")
        self.assertEqual(result["generation"], baseline)

    def test_staging_abort_rolls_back_admitted_neutralized_attempt(self) -> None:
        target = load_target("staging", TARGETS)
        attempt = "attempt-20260904-staging1"
        generation = "gcandidate-staging1"
        snapshot = "b" * 64
        release = "a" * 64
        operation = {
            "target": "staging",
            "attempt": attempt,
            "source": "production",
            "candidate_release": release,
            "snapshot": snapshot,
            "generation": generation,
            "gitops_commit": None,
            "upgrade_plan_sha256": "c" * 64,
            "prepare_receipt_sha256": "d" * 64,
            "maintenance_receipt_sha256": "e" * 64,
        }
        claim = {
            "schema": "usl-release-attempt/v2",
            **operation,
            "baseline_generation": "gprevious-staging1",
            "operation_bundle_sha256": __import__("hashlib").sha256(
                json.dumps(operation, sort_keys=True, separators=(",", ":")).encode(),
            ).hexdigest(),
            "claimed_at": "2026-09-04T12:00:00Z",
            "status": "claimed",
        }
        claim["sha256"] = __import__("hashlib").sha256(
            json.dumps(claim, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest()
        marker = {
            "schema": "usl-maintenance-marker/v1",
            "target": "staging",
            "attempt": attempt,
            "enabled_at": "2026-09-04T11:59:00Z",
        }
        marker["sha256"] = __import__("hashlib").sha256(
            json.dumps(marker, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest()
        admission = _release_boundary_receipt(
            schema="usl-release-admission/v2",
            status="admitted",
            target=target,
            attempt=attempt,
            release=release,
            snapshot=snapshot,
            generation=generation,
            health={"status": "passed"},
            smoke={"status": "passed"},
            control_validation={"status": "passed"},
            operation_bundle_sha256=claim["operation_bundle_sha256"],
            runtime_evidence_sha256="9" * 64,
        )
        current = {
            "generation": generation,
            "compose": {
                "project": target.project,
                "working_directory": "/gitops/staging",
                "environment_file": "/gitops/staging.env",
                "profiles": [],
                "anchor_service": target.value["services"]["odoo"],
                "compose_files": ["/gitops/compose.yaml"],
            },
            "active_state": {
                "snapshot": snapshot,
                "release_manifest": (
                    f"{target.value['state_directory']}/generations/{generation}/usl-release.json"
                ),
            },
        }

        class Runner:
            def run(self, command, *, check=True, input_text=None):
                path = command[-1]
                if command[:2] == ["test", "-f"]:
                    return subprocess.CompletedProcess(command, 1, "", "")
                if command[0] == "cat" and path.endswith("/maintenance"):
                    return subprocess.CompletedProcess(command, 0, json.dumps(marker), "")
                if command[0] == "cat" and path.endswith("/claim.json"):
                    return subprocess.CompletedProcess(command, 0, json.dumps(claim), "")
                if command[0] == "cat" and path.endswith("/admission.json"):
                    return subprocess.CompletedProcess(command, 0, json.dumps(admission), "")
                return subprocess.CompletedProcess(command, 0, "", "")

        neutralization = {"schema": "usl-staging-neutralization/v1", "status": "passed"}
        with (
            mock.patch("operations.stack.inspect_runtime", return_value=current),
            mock.patch(
                "operations.stack._staging_abort_neutralization",
                return_value=neutralization,
            ) as prove_neutralization,
            mock.patch(
                "operations.stack._previous_generation_identity",
                return_value=({
                    "project": target.project,
                    "working_directory": "/gitops/staging",
                    "environment_file": "/gitops/staging.env",
                    "profiles": [],
                    "anchor_service": target.value["services"]["odoo"],
                    "compose_files": ["/gitops/previous.yaml"],
                }, json.dumps({"generation": "gprevious-staging1"})),
            ),
            mock.patch(
                "operations.stack._runtime_boundary_gates",
                return_value=({"status": "passed"}, {"status": "passed"}),
            ),
        ):
            result = _abort_to_previous_generation(
                target, Runner(), TARGETS, attempt=attempt,
            )
        self.assertEqual(result["status"], "rolled-back")
        self.assertEqual(result["neutralization"], neutralization)
        prove_neutralization.assert_called_once_with(target, mock.ANY, current)

        invalid_marker = dict(marker, target="production")
        class InvalidMarkerRunner(Runner):
            def run(self, command, *, check=True, input_text=None):
                if command[0] == "cat" and command[-1].endswith("/maintenance"):
                    return subprocess.CompletedProcess(command, 0, json.dumps(invalid_marker), "")
                return super().run(command, check=check, input_text=input_text)
        with self.assertRaisesRegex(RuntimeError, "maintenance marker is invalid"):
            _abort_to_previous_generation(
                target, InvalidMarkerRunner(), TARGETS, attempt=attempt,
            )

    def test_staging_abort_neutralization_checks_database_and_compose(self) -> None:
        target = load_target("staging", TARGETS)
        current = {"compose": {
            "project": target.project,
            "working_directory": "/gitops/staging",
            "environment_file": "/gitops/staging.env",
            "profiles": [],
            "anchor_service": target.value["services"]["odoo"],
            "compose_files": ["/gitops/staging.yaml"],
        }}
        rendered = {"services": {
            target.value["services"]["odoo"]: {"environment": {
                "USL_DEPLOYMENT_ENV": "staging",
                "USL_EINVOICE_LIVE_ENABLED": "0",
                "USL_EREPORTING_LIVE_ENABLED": "0",
            }},
            target.value["services"]["paperless"]: {"environment": {
                "PAPERLESS_EMAIL_TASK_CRON": "disable",
                "PAPERLESS_EMPTY_TRASH_TASK_CRON": "disable",
                "PAPERLESS_SHARE_LINK_BUNDLE_CLEANUP_CRON": "disable",
                "PAPERLESS_WORKFLOW_SCHEDULED_TASK_CRON": "disable",
            }},
        }}
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess(
            [], 0, json.dumps(rendered), "",
        )
        database = json.dumps({
            "database_neutralized": True,
            "active_crons": 0,
            "active_fetchmail": 0,
            "pending_mail": 0,
        })
        with mock.patch("operations.stack._psql", return_value=database):
            result = _staging_abort_neutralization(target, runner, current)
        self.assertEqual(result["status"], "passed")

        rendered["services"][target.value["services"]["odoo"]]["environment"][
            "USL_EINVOICE_LIVE_ENABLED"
        ] = "1"
        runner.run.return_value = subprocess.CompletedProcess(
            [], 0, json.dumps(rendered), "",
        )
        with (
            mock.patch("operations.stack._psql", return_value=database),
            self.assertRaisesRegex(RuntimeError, "einvoice_disabled"),
        ):
            _staging_abort_neutralization(target, runner, current)

    def test_release_abort_marks_controller_terminal_only_after_rollback(self) -> None:
        target = mock.Mock()
        target.name = "staging"
        target.value = {"state_directory": "/var/lib/usl-odoo/runtime/staging"}
        runner = mock.Mock()
        target.runner.return_value = runner
        runner.run.return_value = subprocess.CompletedProcess([], 0, "controller-state", "")
        arguments = argparse.Namespace(
            target="staging",
            targets=TARGETS,
            action="abort",
            attempt_id="attempt-20260904-staging2",
            json=True,
        )
        aborted = {"schema": "usl-release-run/v1", "status": "aborted"}
        with (
            mock.patch("operations.stack.load_target", return_value=target),
            mock.patch("operations.stack.parse_release_state", return_value={}),
            mock.patch("operations.stack.abort_release_state", return_value=aborted),
            mock.patch("operations.stack.runtime_lock", return_value=mock.MagicMock()),
            mock.patch(
                "operations.stack._abort_to_previous_generation",
                side_effect=RuntimeError("rollback failed"),
            ),
            mock.patch("operations.stack._write_remote") as write_remote,
            self.assertRaisesRegex(RuntimeError, "rollback failed"),
        ):
            release_command(arguments)
        write_remote.assert_not_called()

    def test_candidate_cron_policy_is_applied_through_noninteractive_odoo_shell(self) -> None:
        policy_path = "/synthetic/nonexistent-production.cron-policy.json"
        policy_raw = json.dumps({
                "schema": "usl-production-cron-policy-v1",
                "gates": ["always"],
                "crons": {
                    "base.autovacuum_job": {
                        "gate": "always",
                        "reason": "maintenance",
                    },
                },
            })
        target = mock.Mock(value={
                "cron_policy": {
                    "mode": "managed",
                    "path": policy_path,
                    "gates": {"always": True},
                },
                "databases": {
                    "odoo": {
                        "service": "candidate-db",
                        "user": "odoo",
                        "name": "candidate",
                    },
                },
                "secrets": {"env_file": "/run/secrets/operations.env"},
        })

        class Runner:
            command = None
            input_text = None

            def run(self, command, *, check=True, input_text=None):
                if command == ["cat", policy_path]:
                    return subprocess.CompletedProcess(
                        command, 0, policy_raw, "",
                    )
                self.command = command
                self.input_text = input_text
                return subprocess.CompletedProcess(
                    command,
                    0,
                    'USL_CRON_POLICY_RESULT={"schema":"usl-cron-policy-application/v1","status":"applied"}\n',
                    "",
                )

        runner = Runner()
        result = _apply_generation_cron_policy(
            target,
            runner,
            {"components": {"distribution": {"digest_reference": "odoo@sha256:" + "a" * 64}}},
            "candidate-network",
            {"odoo_filestore": "candidate-filestore"},
        )
        self.assertEqual(result["status"], "applied")
        self.assertIn("--interactive", runner.command)
        self.assertIn("odoo", runner.command)
        self.assertIn("base.autovacuum_job", runner.input_text)

    def test_staging_upgrade_uses_approved_pocket_id_runtime_without_regulatory_access(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        candidate = {
            "environment_file": target.value["compose"]["adoption"]["candidate"]["environment_file"],
        }
        release = {
            "identity": "a" * 64,
            "components": {
                "distribution": {
                    "digest_reference": "ghcr.io/unstaticlabs/usl-odoo@sha256:" + "b" * 64,
                },
            },
        }
        plan = {
            "schema": "usl-module-upgrade-plan/v1",
            "active_release": "c" * 64,
            "candidate_release": release["identity"],
            "upgrade_modules": ["usl_feedback", "usl_pocketid"],
            "installed_modules": ["usl_pocketid"],
            "changed_modules": ["usl_pocketid"],
            "reasons": {"usl_pocketid": ["source_sha256"]},
        }
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch("operations.stack.validate_upgrade_plan", return_value=plan):
            _run_candidate_upgrade(
                target,
                runner,
                release,
                "candidate-network",
                {"odoo_filestore": "candidate-filestore"},
                plan,
                candidate,
            )
        command = runner.run.call_args.args[0]
        self.assertIn(candidate["environment_file"], command)
        self.assertIn("--init=usl_feedback", command)
        self.assertIn("--update=usl_feedback,usl_pocketid", command)
        self.assertIn("USL_EINVOICE_LIVE_ENABLED=0", command)
        self.assertIn("USL_EREPORTING_LIVE_ENABLED=0", command)
        self.assertIn("USL_POCKET_ID_ENABLED=1", command)
        self.assertIn("USL_POCKET_ID_REQUIRED_GROUP=odoo_staging", command)
        shell = command[command.index("-c") + 1]
        self.assertIn("${POCKET_ID_CLIENT_SECRET:?}", shell)
        self.assertIn('exec /usr/local/bin/odoo-entrypoint "$@"', shell)
        self.assertNotIn("client-secret-value", " ".join(command))

    def test_staging_pocket_id_reconcile_returns_redacted_runtime_evidence(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        candidate = {
            "environment_file": target.value["compose"]["adoption"]["candidate"]["environment_file"],
        }
        release = {
            "components": {
                "distribution": {
                    "digest_reference": "ghcr.io/unstaticlabs/usl-odoo@sha256:" + "b" * 64,
                },
            },
        }
        checks = {
            "application_completed": True,
            "provider_enabled": True,
            "governed_provider": True,
            "client_id_matches": True,
            "database_secret_absent": True,
            "issuer_matches": True,
            "base_url_matches": True,
            "required_group_matches": True,
            "scopes_match": True,
            "endpoints_match_issuer": True,
            "odoo_authorization_accepted": True,
            "odoo_client_secret_accepted": True,
            "paperless_authorization_accepted": True,
            "paperless_client_secret_accepted": True,
        }
        evidence = {
            "schema": "usl-pocket-id-runtime-admission/v1",
            "status": "passed",
            "paperless_mode": "oidc",
            **checks,
        }
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess(
            [],
            0,
            "USL_POCKET_ID_RUNTIME_ADMISSION=" + json.dumps(evidence) + "\n",
            "",
        )
        result = _reconcile_staging_pocketid(
            target,
            runner,
            release,
            "candidate-network",
            {"odoo_filestore": "candidate-filestore"},
            candidate,
        )
        self.assertEqual(result, evidence)
        self.assertNotIn("client_id", result)
        self.assertNotIn("client_secret", result)
        command = runner.run.call_args.args[0]
        self.assertLess(command.index("USL_POCKET_ID_ENABLED=1"), command.index("--entrypoint"))
        self.assertNotIn("client-secret-value", " ".join(command))
        program = runner.run.call_args.kwargs["input_text"]
        self.assertIn("synthetic_client_probe", program)
        self.assertLess(program.index("env.cr.commit()"), program.index('print("USL_POCKET_ID_RUNTIME_ADMISSION='))
        self.assertGreater(program.index("env.cr.commit()"), program.index("if not all(checks.values()):"))
        compile(program, "<staging-oidc-admission>", "exec")

        internal_checks = {
            key: value for key, value in checks.items()
            if not key.startswith("paperless_")
        }
        internal_evidence = {
            "schema": "usl-pocket-id-runtime-admission/v1",
            "status": "passed",
            "paperless_mode": "internal-only",
            **internal_checks,
        }
        runner.run.return_value = subprocess.CompletedProcess(
            [], 0,
            "USL_POCKET_ID_RUNTIME_ADMISSION=" + json.dumps(internal_evidence) + "\n",
            "",
        )
        result = _reconcile_staging_pocketid(
            target,
            runner,
            release,
            "candidate-network",
            {"odoo_filestore": "candidate-filestore"},
            candidate,
        )
        self.assertEqual(result, internal_evidence)

    def _staging_paperless_fixture(self):
        target = load_target("staging", HOST_TARGETS)
        candidate = {
            "working_directory": "/gitops/staging",
            "compose_files": ["/gitops/staging/compose.yaml"],
            "environment_file": target.value["compose"]["adoption"]["candidate"]["environment_file"],
            "profiles": [],
            "project": target.project,
            "anchor_service": target.value["services"]["odoo"],
        }
        release = {
            "components": {
                "distribution": {
                    "digest_reference": "ghcr.io/unstaticlabs/usl-odoo@sha256:" + "b" * 64,
                },
            },
        }
        rendered = {"services": {
            target.value["services"]["odoo"]: {"environment": {
                "PAPERLESS_INTERNAL_URL": "http://paperless-staging-app:8000",
            }},
            target.value["services"]["paperless"]: {
                "environment": {
                    "PAPERLESS_ALLOWED_HOSTS": (
                        "localhost,127.0.0.1,paperless-webserver,paperless-staging-app"
                    ),
                },
                "networks": {"default": {"aliases": ["paperless-staging-app"]}},
            },
        }}
        return target, candidate, release, rendered

    def _staging_paperless_runner(self, rendered, *, rotation=None, evidence=None):
        state = {}

        def run(command, **kwargs):
            if "config" in command:
                return subprocess.CompletedProcess(command, 0, json.dumps(rendered), "")
            if "psql" in command:
                state["sql"] = kwargs["input_text"]
                token = state["sql"].split("SELECT '", 1)[1].split("'", 1)[0]
                state["token"] = token
                value = rotation or {"service_users": 1, "rotated_user_id": 2}
                return subprocess.CompletedProcess(command, 0, json.dumps(value) + "\n", "")
            state["program"] = kwargs["input_text"]
            value = evidence(state) if evidence else {
                "schema": "usl-staging-paperless-connection/v1",
                "status": "connected",
                "internal_url": "http://paperless-staging-app:8000",
                "public_url": "http://127.0.0.1:19010",
                "service_user_id": 2,
                "token_sha256": hashlib.sha256(state["token"].encode()).hexdigest(),
                "configured": True,
                "url_matches": True,
                "public_url_matches": True,
                "token_matches": True,
                "service_user_matches": True,
            }
            return subprocess.CompletedProcess(
                command, 0, "USL_STAGING_PAPERLESS_CONNECTION=" + json.dumps(value) + "\n", "",
            )

        runner = mock.Mock()
        runner.run.side_effect = run
        return runner, state

    def test_staging_paperless_reconnect_rotates_token_and_keeps_it_off_argv(self) -> None:
        target, candidate, release, rendered = self._staging_paperless_fixture()
        runner, state = self._staging_paperless_runner(rendered)
        result = _reconnect_staging_paperless(
            target, runner, release, "candidate-network",
            {"odoo_filestore": "candidate-filestore"}, candidate, "candidate-paperless-db",
        )
        self.assertEqual(result["status"], "connected")
        self.assertEqual(result["internal_url"], "http://paperless-staging-app:8000")
        self.assertEqual(result["service_user_id"], 2)
        self.assertRegex(state["token"], r"^[0-9a-f]{40}$")
        self.assertNotIn(state["token"], json.dumps(result))
        for call in runner.run.call_args_list:
            self.assertNotIn(state["token"], " ".join(call.args[0]))
        psql = runner.run.call_args_list[1].args[0]
        self.assertIn("candidate-paperless-db", psql)
        self.assertIn("paperless_staging", psql)
        self.assertIn("username = 'odoo-integration'", state["sql"])
        self.assertIn("ON CONFLICT (user_id) DO UPDATE", state["sql"])
        program = state["program"]
        self.assertIn(state["token"], program)
        self.assertIn('env.registry.clear_cache("stable")', program)
        self.assertLess(program.index("if not all(checks.values()):"), program.index("env.cr.commit()"))
        compile(program, "<staging-paperless-connection>", "exec")

    def test_staging_paperless_reconnect_is_staging_only(self) -> None:
        target = load_target("production", HOST_TARGETS)
        runner = mock.Mock()
        result = _reconnect_staging_paperless(
            target, runner, {}, "network", {}, {}, "paperless-db",
        )
        self.assertEqual(result["status"], "not-applicable")
        runner.run.assert_not_called()

    def test_staging_paperless_reconnect_rejects_unsafe_url_and_bad_rotation(self) -> None:
        target, candidate, release, rendered = self._staging_paperless_fixture()
        odoo_service = target.value["services"]["odoo"]
        for url in (
            "http://paperless-webserver.example:8000",
            "https://paperless-staging-app:8000",
            "http://user:pw@paperless-staging-app:8000",
            "http://paperless-staging-app:8000/api",
            "",
        ):
            broken = json.loads(json.dumps(rendered))
            broken["services"][odoo_service]["environment"]["PAPERLESS_INTERNAL_URL"] = url
            runner, _state = self._staging_paperless_runner(broken)
            with self.assertRaisesRegex(RuntimeError, "internal URL"):
                _reconnect_staging_paperless(
                    target, runner, release, "n", {"odoo_filestore": "f"}, candidate, "db",
                )
        not_allowed = json.loads(json.dumps(rendered))
        not_allowed["services"][target.value["services"]["paperless"]]["environment"][
            "PAPERLESS_ALLOWED_HOSTS"
        ] = "localhost,127.0.0.1"
        runner, _state = self._staging_paperless_runner(not_allowed)
        with self.assertRaisesRegex(RuntimeError, "internal URL"):
            _reconnect_staging_paperless(
                target, runner, release, "n", {"odoo_filestore": "f"}, candidate, "db",
            )
        runner, _state = self._staging_paperless_runner(
            rendered, rotation={"service_users": 0, "rotated_user_id": None},
        )
        with self.assertRaisesRegex(RuntimeError, "token rotation failed"):
            _reconnect_staging_paperless(
                target, runner, release, "n", {"odoo_filestore": "f"}, candidate, "db",
            )

    def test_staging_paperless_reconnect_rejects_mismatched_evidence(self) -> None:
        target, candidate, release, rendered = self._staging_paperless_fixture()

        def evidence(state):
            return {
                "schema": "usl-staging-paperless-connection/v1",
                "status": "connected",
                "internal_url": "http://paperless-staging-app:8000",
                "public_url": "http://127.0.0.1:19010",
                "service_user_id": 2,
                "token_sha256": "0" * 64,
                "configured": True,
                "url_matches": True,
                "public_url_matches": True,
                "token_matches": True,
                "service_user_matches": True,
            }

        runner, _state = self._staging_paperless_runner(rendered, evidence=evidence)
        with self.assertRaisesRegex(RuntimeError, "evidence differs"):
            _reconnect_staging_paperless(
                target, runner, release, "n", {"odoo_filestore": "f"}, candidate, "db",
            )

    def _staging_review_identity_runner(self, stdout, *, containers="odoo-container\n"):
        state = {}

        def run(command, **kwargs):
            if "ps" in command:
                return subprocess.CompletedProcess(command, 0, containers, "")
            state["command"] = command
            state["program"] = kwargs["input_text"]
            if isinstance(stdout, Exception):
                raise stdout
            return subprocess.CompletedProcess(command, 0, stdout, "")

        runner = mock.Mock()
        runner.run.side_effect = run
        return runner, state

    def _staging_review_identity_evidence(self, **changes):
        return {
            "schema": "usl-staging-review-identity/v1",
            "status": "ensured",
            "profile": "accountant_reviewer",
            "created": True,
            "user_id": 42,
            "active": True,
            "pocketid_access": True,
            "identity_linked": True,
            "not_system_administrator": True,
            **changes,
        }

    def test_staging_review_identity_is_ensured_in_the_admitted_generation(self) -> None:
        target, candidate, _release, _rendered = self._staging_paperless_fixture()
        for created in (True, False):
            evidence = self._staging_review_identity_evidence(created=created)
            runner, state = self._staging_review_identity_runner(
                "noise\nUSL_STAGING_REVIEW_IDENTITY=" + json.dumps(evidence) + "\n",
            )
            result = _ensure_staging_review_identity(target, runner, candidate)
            self.assertEqual(result, evidence)
        command = state["command"]
        self.assertEqual(command[:4], ["docker", "exec", "--interactive", "odoo-container"])
        self.assertIn("--database=odoo_staging", command)
        program = state["program"]
        for name in (
            "USL_STAGING_RECETTE_LOGIN", "USL_STAGING_RECETTE_EMAIL",
            "USL_STAGING_RECETTE_SUBJECT",
        ):
            self.assertIn(f'"{name}"', program)
            self.assertNotIn(name, " ".join(command))
        self.assertIn("_usl_pocketid_apply_user_configuration", program)
        self.assertIn('"profile": "accountant_reviewer"', program)
        self.assertIn("strict=False", program)
        self.assertNotIn("administrator\"", program.replace("not_system_administrator", ""))
        self.assertLess(program.index("if not all(checks.values()):"), program.index("env.cr.commit()"))
        compile(program, "<staging-review-identity>", "exec")

    def test_staging_review_identity_runs_after_the_release_controls(self) -> None:
        # The controls count users, groups and identities against the restored
        # snapshot: a user written before they are compared refuses the release.
        source = inspect.getsource(stack_module._restore_unlocked)
        step = source.index("_record_staging_review_identity(")
        self.assertIn("_ensure_staging_review_identity(", source[step:])
        self.assertLess(source.index("validate_restore("), step)
        self.assertLess(source.index("upgrade_preservation.verify("), step)
        self.assertLess(source.index('"usl-release-admission/v2"'), step)
        self.assertLess(step, source.index('"schema": "usl-restore-run/v1"'))

    def test_staging_review_identity_event_never_fails_the_admitted_release(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        runner = mock.Mock()
        _record_staging_review_identity(
            target, runner, "grelease-1",
            {"schema": "usl-staging-review-identity/v1", "status": "not-applicable"},
        )
        runner.run.assert_not_called()
        with contextlib.redirect_stdout(io.StringIO()):
            _record_staging_review_identity(
                target, runner, "grelease-1", self._staging_review_identity_evidence(),
            )
        event = json.loads(runner.run.call_args.kwargs["input_text"])
        self.assertEqual(
            (event["phase"], event["status"], event["created"], event["user_id"]),
            ("review-identity", "ensured", True, 42),
        )
        self.assertNotIn("profile", event)
        runner.run.side_effect = OperationsError("host unreachable")
        _record_staging_review_identity(
            target, runner, "grelease-1",
            {"schema": "usl-staging-review-identity/v1", "status": "failed", "detail": "ValueError"},
        )

    def test_staging_review_identity_is_staging_only(self) -> None:
        for name in ("production", "local"):
            runner = mock.Mock()
            result = _ensure_staging_review_identity(
                load_target(name, HOST_TARGETS if name == "production" else TARGETS),
                runner,
                {},
            )
            self.assertEqual(result["status"], "not-applicable")
            runner.run.assert_not_called()

    def test_staging_review_identity_skips_without_its_variables(self) -> None:
        target, candidate, _release, _rendered = self._staging_paperless_fixture()
        skipped = {"schema": "usl-staging-review-identity/v1", "status": "skipped"}
        runner, _state = self._staging_review_identity_runner(
            "USL_STAGING_REVIEW_IDENTITY=" + json.dumps(skipped) + "\n",
        )
        self.assertEqual(_ensure_staging_review_identity(target, runner, candidate), skipped)

    def test_staging_review_identity_program_skips_and_ensures(self) -> None:
        def execute(environment, *, created):
            calls = []
            user = mock.Mock(id=42, ids=[42], active=True, usl_pocketid_access=True)
            user.__len__ = lambda self: 1
            user.has_group.return_value = False
            identity = mock.Mock()
            identity.__len__ = lambda self: 1
            users = mock.Mock()
            users.with_context.return_value = users

            def apply(configurations, **kwargs):
                calls.append((configurations, kwargs))
                return {"users": [{"created": created}]}

            users._usl_pocketid_apply_user_configuration.side_effect = apply
            users.sudo.return_value.search.return_value = user
            identities = mock.Mock()
            identities.sudo.return_value.search.return_value = identity
            env = mock.MagicMock()
            env.__getitem__.side_effect = {
                "res.users": users, "usl.oidc.identity": identities,
            }.__getitem__
            output = io.StringIO()
            with mock.patch.dict(os.environ, environment, clear=True), contextlib.redirect_stdout(output):
                exec(STAGING_REVIEW_IDENTITY_PROGRAM, {"env": env})  # noqa: S102
            line = output.getvalue().strip().splitlines()[-1]
            return json.loads(line.removeprefix("USL_STAGING_REVIEW_IDENTITY=")), calls, env

        complete = {
            "USL_STAGING_RECETTE_LOGIN": "review@example.test",
            "USL_STAGING_RECETTE_EMAIL": "review@example.test",
            "USL_STAGING_RECETTE_SUBJECT": "subject-1",
        }
        for missing in complete:
            partial = {key: value for key, value in complete.items() if key != missing}
            evidence, calls, env = execute(partial, created=True)
            self.assertEqual(
                evidence, {"schema": "usl-staging-review-identity/v1", "status": "skipped"},
            )
            self.assertEqual(calls, [])
            env.cr.commit.assert_not_called()
        for created in (True, False):
            evidence, calls, env = execute(complete, created=created)
            self.assertEqual(evidence, self._staging_review_identity_evidence(created=created))
            (configurations, kwargs), = calls
            self.assertEqual(configurations, [{
                "login": "review@example.test",
                "name": "Recette staging",
                "email": "review@example.test",
                "subject": "subject-1",
                "profile": "accountant_reviewer",
                "companies": "all",
                "create_if_missing": True,
            }])
            self.assertIs(kwargs["strict"], False)
            env.cr.commit.assert_called_once_with()

    def test_staging_review_identity_failure_is_evidence_not_an_error(self) -> None:
        target, candidate, _release, _rendered = self._staging_paperless_fixture()
        ensured = self._staging_review_identity_evidence()
        cases = {
            "no evidence": "odoo shell said nothing\n",
            "invalid json": "USL_STAGING_REVIEW_IDENTITY={\n",
            "command failed": RuntimeError("docker exec failed"),
            "system administrator": "USL_STAGING_REVIEW_IDENTITY=" + json.dumps(
                {**ensured, "not_system_administrator": False},
            ) + "\n",
            "other profile": "USL_STAGING_REVIEW_IDENTITY=" + json.dumps(
                {**ensured, "profile": "administrator"},
            ) + "\n",
            "extra key": "USL_STAGING_REVIEW_IDENTITY=" + json.dumps(
                {**ensured, "password": "x"},
            ) + "\n",
            "bad user": "USL_STAGING_REVIEW_IDENTITY=" + json.dumps(
                {**ensured, "user_id": 0},
            ) + "\n",
        }
        for label, stdout in cases.items():
            with self.subTest(label):
                runner, _state = self._staging_review_identity_runner(stdout)
                result = _ensure_staging_review_identity(target, runner, candidate)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(set(result), {"schema", "status", "detail"})
                self.assertNotIn("docker exec failed", json.dumps(result))
        for containers in ("", "one\ntwo\n"):
            runner, state = self._staging_review_identity_runner("", containers=containers)
            result = _ensure_staging_review_identity(target, runner, candidate)
            self.assertEqual(result["status"], "failed")
            self.assertNotIn("program", state)

    def test_staging_pocket_id_reconcile_rejects_unapproved_environment_and_failed_check(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        release = {
            "components": {
                "distribution": {
                    "digest_reference": "ghcr.io/unstaticlabs/usl-odoo@sha256:" + "b" * 64,
                },
            },
        }
        runner = mock.Mock()
        with self.assertRaisesRegex(RuntimeError, "approved runtime file"):
            _reconcile_staging_pocketid(
                target,
                runner,
                release,
                "candidate-network",
                {"odoo_filestore": "candidate-filestore"},
                {"environment_file": "/tmp/untrusted.env"},
            )

        evidence = {
            "schema": "usl-pocket-id-runtime-admission/v1",
            "status": "passed",
            "paperless_mode": "oidc",
            "application_completed": True,
            "provider_enabled": False,
            "governed_provider": True,
            "client_id_matches": True,
            "database_secret_absent": True,
            "issuer_matches": True,
            "base_url_matches": True,
            "required_group_matches": True,
            "scopes_match": True,
            "endpoints_match_issuer": True,
            "odoo_authorization_accepted": True,
            "odoo_client_secret_accepted": True,
            "paperless_authorization_accepted": True,
            "paperless_client_secret_accepted": True,
        }
        runner.run.return_value = subprocess.CompletedProcess(
            [], 0, "USL_POCKET_ID_RUNTIME_ADMISSION=" + json.dumps(evidence) + "\n", "",
        )
        with self.assertRaisesRegex(RuntimeError, "evidence differs"):
            _reconcile_staging_pocketid(
                target,
                runner,
                release,
                "candidate-network",
                {"odoo_filestore": "candidate-filestore"},
                {
                    "environment_file": target.value["compose"]["adoption"]["candidate"]["environment_file"],
                },
            )

    def test_staging_auth_compose_requires_isolated_clients_when_paperless_is_public(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        candidate = {
            "working_directory": "/gitops/staging",
            "compose_files": ["/gitops/staging/compose.yaml"],
            "environment_file": target.value["compose"]["adoption"]["candidate"][
                "environment_file"
            ],
            "profiles": [],
            "project": target.project,
            "anchor_service": target.value["services"]["odoo"],
        }
        issuer = "https://auth.unstaticlabs.com"
        odoo_environment = {
            "USL_DEPLOYMENT_ENV": "staging",
            "USL_POCKET_ID_ENABLED": "1",
            "USL_POCKET_ID_ISSUER": issuer,
            "USL_POCKET_ID_ODOO_BASE_URL": target.value["endpoints"]["odoo"],
            "USL_POCKET_ID_CLIENT_ID": "odoo-client",
            "USL_POCKET_ID_CLIENT_SECRET": "odoo-secret",
        }
        paperless_url = "https://documents-staging.unstaticlabs.com"
        paperless_environment = {
            "USL_DEPLOYMENT_ENV": "staging",
            "PAPERLESS_APPS": (
                "allauth.socialaccount.providers.openid_connect,paperless_personal_ai"
            ),
            "PAPERLESS_DISABLE_REGULAR_LOGIN": "true",
            "PAPERLESS_REDIRECT_LOGIN_TO_SSO": "true",
            "PAPERLESS_URL": paperless_url,
            "PAPERLESS_SOCIALACCOUNT_PROVIDERS": json.dumps({
                "openid_connect": {"APPS": [{
                    "provider_id": "pocket-id",
                    "client_id": "paperless-client",
                    "secret": "paperless-secret",
                    "settings": {
                        "server_url": issuer,
                        "token_auth_method": "client_secret_basic",
                    },
                }]},
            }),
        }
        preflight_environment = {
            "USL_DEPLOYMENT_ENV": "staging",
            "PAPERLESS_OIDC_ENABLED": "1",
            "PAPERLESS_DISABLE_REGULAR_LOGIN": "true",
            "PAPERLESS_PUBLIC_URL": paperless_url,
            "PAPERLESS_PUBLIC_BASE_URL": paperless_url,
        }
        rendered = {"services": {
            target.value["services"]["odoo"]: {"environment": odoo_environment},
            "odoo-upgrade": {"environment": odoo_environment},
            target.value["services"]["paperless"]: {
                "environment": paperless_environment,
            },
            "paperless-preflight": {"environment": preflight_environment},
        }}
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess(
            [], 0, json.dumps(rendered), "",
        )
        result = _validate_staging_auth_compose(target, runner, candidate)
        self.assertEqual(result["status"], "passed")
        self.assertNotIn("odoo-secret", json.dumps(result))
        self.assertNotIn("paperless-secret", json.dumps(result))

        rendered["services"]["paperless-preflight"]["environment"][
            "PAPERLESS_OIDC_ENABLED"
        ] = "0"
        runner.run.return_value = subprocess.CompletedProcess(
            [], 0, json.dumps(rendered), "",
        )
        with self.assertRaisesRegex(RuntimeError, "paperless_sso_enabled"):
            _validate_staging_auth_compose(target, runner, candidate)

    def test_staging_auth_compose_accepts_only_private_paperless_without_oidc(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        candidate = {
            "working_directory": "/gitops/staging",
            "compose_files": ["/gitops/staging/compose.yaml"],
            "environment_file": target.value["compose"]["adoption"]["candidate"][
                "environment_file"
            ],
            "profiles": [],
            "project": target.project,
            "anchor_service": target.value["services"]["odoo"],
        }
        issuer = "https://auth.unstaticlabs.com"
        odoo_environment = {
            "USL_DEPLOYMENT_ENV": "staging",
            "USL_POCKET_ID_ENABLED": "1",
            "USL_POCKET_ID_ISSUER": issuer,
            "USL_POCKET_ID_ODOO_BASE_URL": target.value["endpoints"]["odoo"],
            "USL_POCKET_ID_CLIENT_ID": "odoo-client",
            "USL_POCKET_ID_CLIENT_SECRET": "odoo-secret",
        }
        paperless_url = target.value["endpoints"]["paperless"]
        rendered = {
            "networks": {"private": {"name": "usl-staging-private"}},
            "services": {
                target.value["services"]["odoo"]: {"environment": odoo_environment},
                "odoo-upgrade": {"environment": odoo_environment},
                target.value["services"]["paperless"]: {
                    "environment": {
                        "USL_DEPLOYMENT_ENV": "staging",
                        "PAPERLESS_URL": paperless_url,
                        "PAPERLESS_APPS": "paperless_personal_ai",
                    },
                    "networks": ["private"],
                    "ports": [{
                        "host_ip": "127.0.0.1",
                        "published": "19010",
                        "target": 8000,
                    }],
                },
                "paperless-preflight": {"environment": {
                    "USL_DEPLOYMENT_ENV": "staging",
                    "PAPERLESS_OIDC_ENABLED": "0",
                    "PAPERLESS_DISABLE_REGULAR_LOGIN": "false",
                    "PAPERLESS_PUBLIC_URL": paperless_url,
                    "PAPERLESS_PUBLIC_BASE_URL": "",
                }},
            },
        }
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess(
            [], 0, json.dumps(rendered), "",
        )
        result = _validate_staging_auth_compose(target, runner, candidate)
        self.assertEqual(result["paperless_mode"], "internal-only")
        self.assertEqual(result["status"], "passed")

        rendered["services"][target.value["services"]["paperless"]]["ports"][0][
            "host_ip"
        ] = "0.0.0.0"
        runner.run.return_value = subprocess.CompletedProcess(
            [], 0, json.dumps(rendered), "",
        )
        with self.assertRaisesRegex(RuntimeError, "paperless_loopback_only"):
            _validate_staging_auth_compose(target, runner, candidate)

        rendered["services"][target.value["services"]["paperless"]]["ports"][0][
            "host_ip"
        ] = "127.0.0.1"
        rendered["services"][target.value["services"]["paperless"]]["networks"] = [
            "cloudflare"
        ]
        rendered["networks"]["cloudflare"] = {"name": "cloudflare"}
        runner.run.return_value = subprocess.CompletedProcess(
            [], 0, json.dumps(rendered), "",
        )
        with self.assertRaisesRegex(RuntimeError, "paperless_loopback_only"):
            _validate_staging_auth_compose(target, runner, candidate)

    def test_staging_auth_compose_rejects_public_gateway_paperless_route(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        candidate = {
            "working_directory": "/gitops/staging",
            "compose_files": ["/gitops/staging/compose.yaml"],
            "environment_file": target.value["compose"]["adoption"]["candidate"]["environment_file"],
            "profiles": [],
            "project": target.project,
            "anchor_service": target.value["services"]["odoo"],
        }
        odoo_environment = {
            "USL_DEPLOYMENT_ENV": "staging",
            "USL_POCKET_ID_ENABLED": "1",
            "USL_POCKET_ID_ISSUER": "https://auth.unstaticlabs.com",
            "USL_POCKET_ID_ODOO_BASE_URL": target.value["endpoints"]["odoo"],
            "USL_POCKET_ID_CLIENT_ID": "odoo-client",
            "USL_POCKET_ID_CLIENT_SECRET": "odoo-secret",
        }
        paperless_url = target.value["endpoints"]["paperless"]
        rendered = {
            "networks": {
                "private": {"name": "usl-staging-private"},
                "external-ingress": {"name": "cloudflare"},
            },
            "services": {
                target.value["services"]["odoo"]: {"environment": odoo_environment},
                "odoo-upgrade": {"environment": odoo_environment},
                target.value["services"]["paperless"]: {
                    "environment": {
                        "USL_DEPLOYMENT_ENV": "staging",
                        "PAPERLESS_URL": paperless_url,
                        "PAPERLESS_APPS": "paperless_personal_ai",
                    },
                    "networks": ["private"],
                    "ports": [{"host_ip": "127.0.0.1", "published": "19010", "target": 8000}],
                },
                "paperless-preflight": {"environment": {
                    "USL_DEPLOYMENT_ENV": "staging",
                    "PAPERLESS_OIDC_ENABLED": "0",
                    "PAPERLESS_PUBLIC_URL": paperless_url,
                    "PAPERLESS_PUBLIC_BASE_URL": "",
                }},
                "gateway": {
                    "image": "nginx@sha256:" + "a" * 64,
                    "networks": {"external-ingress": {"aliases": ["odoo-staging"]}},
                    "volumes": [{
                        "type": "bind", "source": "./gateway.conf",
                        "target": "/etc/nginx/gateway.conf",
                    }],
                },
            },
        }
        runner = mock.Mock()
        runner.run.side_effect = [
            subprocess.CompletedProcess([], 0, json.dumps(rendered), ""),
            subprocess.CompletedProcess(
                [], 0, "location /papers { proxy_pass http://paperless-webserver:8000; }", "",
            ),
        ]
        with self.assertRaisesRegex(RuntimeError, "paperless_external_route_absent"):
            _validate_staging_auth_compose(target, runner, candidate)

    def _sign_secrets(self, root: Path) -> Path:
        for relative in cohort.SIGN_SECRET_FILES:
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            value = '{"key":"value"}' if relative.endswith(("ca.json", "provisioner.jwk")) else "material"
            path.write_text(value, encoding="utf-8")
        database = root / "step-ca/db"
        database.mkdir(parents=True, exist_ok=True)
        (database / "MANIFEST").write_text("state", encoding="utf-8")
        for directory in [root, *(path for path in root.rglob("*") if path.is_dir())]:
            directory.chmod(0o700)
        for relative in cohort.PRIVATE_SIGN_SECRET_FILES:
            (root / relative).chmod(0o600)
        return root

    def test_repository_initialization_refuses_authentication_or_network_failure(self) -> None:
        probe = subprocess.CompletedProcess(
            ["restic", "cat", "config"],
            1,
            "",
            "access denied",
        )
        with (
            mock.patch.object(cohort.subprocess, "run", return_value=probe),
            mock.patch.object(cohort, "run") as initialize,
            self.assertRaisesRegex(cohort.CohortError, "refusing to initialize"),
        ):
            cohort.ensure_repository({})
        initialize.assert_not_called()

    def test_repository_initialization_only_handles_missing_repository(self) -> None:
        probe = subprocess.CompletedProcess(["restic", "cat", "config"], 10, "", "missing")
        with (
            mock.patch.object(cohort.subprocess, "run", return_value=probe),
            mock.patch.object(cohort, "run") as initialize,
        ):
            cohort.ensure_repository({})
        initialize.assert_called_once_with(["restic", "init"], environment={}, capture=True)

    def test_restore_refuses_a_release_that_differs_from_the_cohort(self) -> None:
        release = {"schema": "usl-release/v2", "source": {"commit": "a" * 40}}
        materialized = {
            "release": {"commit": "a" * 40, "manifest_sha256": "b" * 64},
        }
        _validate_materialized_release(materialized, release, "b" * 64)
        materialized["release"]["manifest_sha256"] = "c" * 64
        with self.assertRaisesRegex(RuntimeError, "differs from the cohort"):
            _validate_materialized_release(materialized, release, "b" * 64)

    def test_v3_candidate_may_differ_from_verified_snapshot_release(self) -> None:
        release = {"schema": "usl-release/v3", "source": {"commit": "b" * 40}}
        materialized = {
            "release": {"commit": "a" * 40, "manifest_sha256": "c" * 64},
        }
        _validate_materialized_release(materialized, release, "d" * 64)

    def test_production_restore_requires_complete_sign_secrets(self) -> None:
        release = {"source": {"commit": "a" * 40}}
        materialized = {
            "release": {"commit": "a" * 40, "manifest_sha256": "b" * 64},
            "sign_secrets_restored": False,
        }
        with self.assertRaisesRegex(RuntimeError, "lacks complete Sign"):
            _validate_materialized_release(
                materialized,
                release,
                "b" * 64,
                require_sign_secrets=True,
            )

    def test_tree_identity_detects_content_change(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "folder").mkdir()
            file = root / "folder/document.pdf"
            file.write_bytes(b"one")
            before = cohort.tree_identity(root)
            file.write_bytes(b"two")
            after = cohort.tree_identity(root)
            self.assertEqual(before["files"], after["files"])
            self.assertNotEqual(before["sha256"], after["sha256"])

    def test_manifest_requires_exact_ollama_and_database_identity(self) -> None:
        empty = {"files": 0, "bytes": 0, "sha256": cohort.tree_identity(Path("/missing"))["sha256"]}
        value = manifest(empty, empty)
        self.assertEqual(cohort.validate_manifest(value)["schema"], cohort.SCHEMA)
        value["ollama"]["dimension"] = 768
        with self.assertRaisesRegex(cohort.CohortError, "1024"):
            cohort.validate_manifest(value)

    def test_complete_sign_secret_validation_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = self._sign_secrets(Path(temporary) / "sign")
            self.assertGreater(cohort.validate_sign_secrets(root)["files"], 1)
            (root / "odoo/provisioner.jwk").unlink()
            with self.assertRaisesRegex(cohort.CohortError, "provisioner.jwk"):
                cohort.validate_sign_secrets(root)

    def test_recovery_secret_validators_check_required_material(self) -> None:
        for validator, names in (
            (cohort.validate_mcp_secrets, cohort.MCP_SECRET_FILES),
            (cohort.validate_renderer_secrets, cohort.RENDERER_SECRET_FILES),
        ):
            with self.subTest(validator=validator.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for name in names:
                    path = root / name
                    path.write_text("x" * 64)
                    path.chmod(0o600)
                validator(root)
                (root / names[-1]).unlink()
                with self.assertRaises(cohort.CohortError):
                    validator(root)

    def test_renderer_readable_bind_keys_require_private_parent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in cohort.RENDERER_SECRET_FILES:
                path = root / name
                path.write_text("fixture")
                path.chmod(0o444)
            root.chmod(0o700)
            cohort.validate_renderer_secrets(root)
            root.chmod(0o755)
            with self.assertRaises(cohort.CohortError):
                cohort.validate_renderer_secrets(root)

    def test_sign_parent_may_be_traversable_while_private_material_stays_private(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = self._sign_secrets(Path(temporary) / "sign")
            root.chmod(0o755)
            self.assertGreater(cohort.validate_sign_secrets(root)["files"], 1)
            root.chmod(0o777)
            with self.assertRaisesRegex(cohort.CohortError, "unsafe permissions"):
                cohort.validate_sign_secrets(root)

    def test_complete_sign_secret_validation_rejects_unsafe_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = self._sign_secrets(Path(temporary) / "sign")
            (root / "offline-root/root_ca_key").chmod(0o640)
            with self.assertRaisesRegex(cohort.CohortError, "unsafe permissions"):
                cohort.validate_sign_secrets(root)

    def test_complete_sign_secret_validation_rejects_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = self._sign_secrets(Path(temporary) / "sign")
            (root / "unsafe-link").symlink_to(root / "odoo/client.key")
            with self.assertRaisesRegex(cohort.CohortError, "symlink"):
                cohort.validate_sign_secrets(root)

    def test_legacy_manifest_can_be_verified_but_not_newly_qualified_for_production(self) -> None:
        empty = cohort.tree_identity(Path("/missing"))
        value = manifest(empty, empty)
        value["schema"] = cohort.LEGACY_SCHEMA
        value["resources"].pop("sign_secrets")
        self.assertEqual(cohort.validate_manifest(value)["schema"], cohort.LEGACY_SCHEMA)
        with (
            mock.patch.object(
                cohort,
                "verify",
                return_value={
                    "schema": cohort.STATE_SCHEMA,
                    "cohort_schema": cohort.LEGACY_SCHEMA,
                    "run_id": "legacy-run",
                    "target": "production",
                    "durable_snapshot_id": "1" * 64,
                    "cache_snapshot_id": "2" * 64,
                    "status": "verified",
                },
            ),
            self.assertRaisesRegex(cohort.CohortError, "legacy production snapshot"),
        ):
            cohort.qualify(argparse.Namespace(root="/cohort", durable_snapshot="1" * 64))

    def test_two_verifications_of_one_snapshot_at_once_both_pass(self) -> None:
        identity = {"files": 1, "bytes": 1, "sha256": "d" * 64}
        value = manifest(identity, identity)
        value["schema"] = cohort.LEGACY_SCHEMA
        value["cache_snapshot_id"] = "c" * 64
        both_restored = threading.Barrier(2, timeout=10)
        work_directories = []

        def restore(snapshot, destination, _environment):
            if destination.exists():
                raise cohort.CohortError(f"restore destination already exists: {destination}")
            destination.mkdir(parents=True)
            if destination.name == "durable-snapshot":
                work_directories.append(destination.parent)
                cohort_root = destination / "cohort"
                (cohort_root / "durable/databases").mkdir(parents=True)
                (cohort_root / "manifest.json").write_text(json.dumps(value))
                for name in ("odoo", "paperless"):
                    (cohort_root / f"durable/databases/{name}.dump").write_bytes(b"x")
                # Both runs hold their restored snapshot before either goes on.
                both_restored.wait()
            else:
                (destination / "payload/cache").mkdir(parents=True)
            return snapshot

        def read_dump(command, **_options):
            if not Path(command[-1]).is_file():
                raise cohort.CohortError(f"command failed ({' '.join(command)})")

        with tempfile.TemporaryDirectory() as directory:
            arguments = argparse.Namespace(root=directory, durable_snapshot="b" * 64)
            with (
                mock.patch.object(cohort, "restic_environment", return_value={}),
                mock.patch.object(cohort, "restore_snapshot", side_effect=restore),
                mock.patch.object(cohort, "verify_embedded_release"),
                mock.patch.object(cohort, "tree_identity", return_value=identity),
                mock.patch.object(
                    cohort, "sha256_file",
                    side_effect=lambda path: value["databases"][path.stem]["sha256"],
                ),
                mock.patch.object(cohort, "run", side_effect=read_dump),
                ThreadPoolExecutor(max_workers=2) as executor,
            ):
                runs = [executor.submit(cohort.verify, arguments) for _ in range(2)]
                results = [run.result(timeout=30) for run in runs]
            self.assertEqual([result["status"] for result in results], ["verified", "verified"])
            self.assertEqual(len(set(work_directories)), 2)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_push_uploads_cache_first_and_excludes_it_from_durable_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            run_id = "20260901t120000z-a1b2c3d4"
            run_root = root / run_id
            (run_root / "durable").mkdir(parents=True)
            (run_root / "cache").mkdir()
            (run_root / "durable/item").write_text("durable", encoding="utf-8")
            (run_root / "cache/item").write_text("cache", encoding="utf-8")
            value = manifest(
                cohort.tree_identity(run_root / "durable"),
                cohort.tree_identity(run_root / "cache"),
            )
            (run_root / "manifest.json").write_text(json.dumps(value), encoding="utf-8")
            snapshots = iter(("1" * 64, "2" * 64))
            calls = []

            def fake_backup(paths, environment, tags):
                calls.append(([path.name for path in paths], tags))
                return next(snapshots)

            arguments = argparse.Namespace(root=str(root), run_id=run_id)
            with (
                mock.patch.object(cohort, "restic_environment", return_value={}),
                mock.patch.object(cohort, "restic_backup", side_effect=fake_backup),
            ):
                result = cohort.push(arguments)
            self.assertEqual(calls[0][0], ["cache"])
            self.assertEqual(calls[1][0], ["durable", "manifest.json"])
            self.assertIn("pending-verification", calls[1][1])
            self.assertNotIn("recovery-eligible", calls[1][1])
            self.assertEqual(result["cache_snapshot_id"], "1" * 64)
            self.assertEqual(result["durable_snapshot_id"], "2" * 64)

    def test_push_resumes_without_duplicate_upload_after_state_is_written(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            run_id = "20260901t120000z-a1b2c3d4"
            run_root = root / run_id
            run_root.mkdir()
            state = {
                "schema": cohort.STATE_SCHEMA,
                "run_id": run_id,
                "target": "production",
                "durable_snapshot_id": "1" * 64,
                "cache_snapshot_id": "2" * 64,
                "status": "uploaded",
            }
            (run_root / "state.json").write_text(json.dumps(state), encoding="utf-8")
            with mock.patch.object(cohort, "restic_backup") as backup:
                self.assertEqual(
                    cohort.push(argparse.Namespace(root=str(root), run_id=run_id)),
                    state,
                )
            backup.assert_not_called()

    def test_qualification_tags_snapshots_only_after_verification(self) -> None:
        arguments = argparse.Namespace(root="/cohort", durable_snapshot="1" * 64)
        calls = []
        with (
            mock.patch.object(
                cohort,
                "verify",
                return_value={
                    "schema": cohort.STATE_SCHEMA,
                    "cohort_schema": cohort.SCHEMA,
                    "run_id": "run-id",
                    "target": "production",
                    "durable_snapshot_id": "1" * 64,
                    "cache_snapshot_id": "2" * 64,
                    "status": "verified",
                },
            ) as verify,
            mock.patch.object(cohort, "restic_environment", side_effect=({"repo": "d"}, {"repo": "c"})),
            mock.patch.object(
                cohort,
                "retry_restic",
                side_effect=lambda command, environment: calls.append((command, environment)),
            ),
            mock.patch.object(
                cohort,
                "resolve_tagged_snapshot",
                return_value="3" * 64,
            ) as resolve,
        ):
            result = cohort.qualify(arguments)
        verify.assert_called_once_with(arguments)
        self.assertEqual(result["status"], "qualified")
        self.assertEqual(len(calls), 1)
        self.assertTrue(all("recovery-eligible" in command for command, _environment in calls))
        resolve.assert_called_once()
        self.assertEqual(result["durable_snapshot_id"], "3" * 64)
        self.assertEqual(result["cache_snapshot_id"], "2" * 64)

    def test_qualified_snapshot_resolution_requires_one_exact_tag_match(self) -> None:
        required = {"usl-cohort", "durable", "recovery-eligible", "run-example"}
        inventory = [
            {"id": "1" * 64, "tags": sorted(required)},
            {"id": "2" * 64, "tags": ["usl-cohort", "durable"]},
        ]
        completed = subprocess.CompletedProcess(
            ["restic", "snapshots"],
            0,
            json.dumps(inventory),
            "",
        )
        with mock.patch.object(cohort, "retry_restic", return_value=completed):
            self.assertEqual(cohort.resolve_tagged_snapshot({}, required), "1" * 64)

    def test_snapshot_reference_follows_one_rewritten_tag_identity(self) -> None:
        original = "1" * 64
        current = "2" * 64
        inventory = [{"id": current, "original": original, "tags": ["recovery-eligible"]}]
        completed = subprocess.CompletedProcess(
            ["restic", "snapshots"],
            0,
            json.dumps(inventory),
            "",
        )
        with mock.patch.object(cohort, "retry_restic", return_value=completed):
            self.assertEqual(cohort.resolve_snapshot_reference({}, original), current)

    def test_staging_restore_isolates_production_mcp_oauth_state(self) -> None:
        self.assertFalse(cohort.should_restore_resource("mcp_oauth", "staging", "production"))
        self.assertFalse(cohort.should_restore_resource("mcp_oauth", "local", "production"))
        self.assertTrue(cohort.should_restore_resource("mcp_oauth", "production", "production"))
        self.assertTrue(cohort.should_restore_resource("mcp_oauth", "staging", "staging"))
        self.assertFalse(cohort.should_restore_resource("sign_secrets", "staging", "production"))
        self.assertFalse(cohort.should_restore_resource("sign_secrets", "local", "production"))
        self.assertTrue(cohort.should_restore_resource("sign_secrets", "production", "production"))
        self.assertTrue(cohort.should_restore_resource("sign_secrets", "staging", "staging"))
        self.assertTrue(cohort.should_restore_resource("paperless_originals", "staging"))

    def test_legacy_v2_materialization_uses_manifest_digest_as_release_identity(self) -> None:
        identity = {"files": 1, "bytes": 1, "sha256": "d" * 64}
        value = manifest(identity, identity)
        value["schema"] = cohort.LEGACY_SCHEMA
        value["target"] = "staging"
        value["cache_snapshot_id"] = "c" * 64
        value["release"].pop("identity", None)
        value["resources"].pop("mcp_secrets")
        value["resources"].pop("renderer_secrets")
        value["resources"].pop("paperless_personal_ai_keys")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def restore(snapshot, destination, _environment):
                destination.mkdir(parents=True)
                if "durable-snapshot" in destination.name:
                    cohort_root = destination / "cohort"
                    (cohort_root / "durable/databases").mkdir(parents=True)
                    (cohort_root / "manifest.json").write_text(json.dumps(value))
                    for name in ("odoo", "paperless"):
                        (cohort_root / f"durable/databases/{name}.dump").write_bytes(b"x")
                else:
                    (destination / "payload/cache").mkdir(parents=True)
                return snapshot

            arguments = argparse.Namespace(
                root=root,
                durable_snapshot="b" * 64,
            )
            environment = {
                "RESTIC_REPOSITORY": "s3:test/durable",
                "RESTIC_PASSWORD": "durable-password-long-enough",
                "USL_BACKUP_CACHE_REPOSITORY": "s3:test/cache",
                "USL_BACKUP_CACHE_PASSWORD": "cache-password-long-enough",
                "USL_TARGET": "staging",
                "USL_TARGET_ENVIRONMENT": "staging",
                "ODOO_DB_NAME": "odoo_staging",
            }
            embedded = {"schema": "usl-release/v2", "source": {"commit": "a" * 40}}
            with (
                mock.patch.dict("os.environ", environment, clear=False),
                mock.patch("operations.cohort.restore_snapshot", side_effect=restore),
                mock.patch("operations.cohort.verify_embedded_release", return_value=embedded),
                mock.patch("operations.cohort.tree_identity", return_value=identity),
                mock.patch("operations.cohort._copy_contents"),
                mock.patch("operations.cohort._empty_directory"),
                mock.patch("operations.cohort._reset_database"),
                mock.patch("operations.cohort.sha256_file", side_effect=lambda path: value["databases"][path.stem]["sha256"]),
            ):
                result = cohort.materialize(arguments)
        self.assertEqual(result["cohort_schema"], cohort.LEGACY_SCHEMA)
        self.assertEqual(result["release"]["identity"], "b" * 64)
        self.assertEqual(result["release"]["commit"], "a" * 40)

    def test_host_production_backup_includes_individually_mounted_keys(self) -> None:
        target = load_target("production", TARGETS.parent / "targets-host")
        command = _cohort_command(target, "backup-image", "capture", [])
        mounts = [command[i + 1] for i, value in enumerate(command[:-1]) if value == "--volume"]
        self.assertIn("/opt/usl-odoo/secrets/odoo-mcp-better-auth.secret:/source/mcp-secrets/better-auth.secret:ro", mounts)
        self.assertIn("/opt/usl-odoo/secrets/odoo-mcp-credential-encryption-key.secret:/source/mcp-secrets/credential-encryption-key.secret:ro", mounts)
        self.assertIn("/opt/usl-odoo/secrets/document-renderer:/source/renderer-secrets:ro", mounts)
        self.assertIn("/opt/usl-odoo/secrets/paperless-personal-ai-keys.json:/source/paperless-personal-ai-keys.json:ro", mounts)
        self.assertNotIn("/opt/usl-odoo/secrets:/source/mcp-secrets:ro", mounts)

    def test_cohort_keeps_the_restic_cache_in_a_named_volume(self) -> None:
        target = load_target("production", TARGETS)
        command = _cohort_command(target, "backup-image", "capture", [])
        mounts = [command[i + 1] for i, value in enumerate(command[:-1]) if value == "--volume"]
        self.assertIn("usl-odoo-restic-cache-production:/cache", mounts)

    def test_container_mounts_every_durable_and_cache_source_read_only(self) -> None:
        target = load_target("production", TARGETS)
        command = _cohort_command(target, "backup@sha256:" + "a" * 64, "capture", [])
        joined = " ".join(command)
        for role in (
            "odoo_filestore",
            "paperless_media",
            "paperless_data",
            "paperless_trash",
            "paperless_consume",
            "mcp_oauth",
        ):
            self.assertIn(target.value["volumes"][role]["name"], joined)
        self.assertIn(target.value["paths"]["sign_secrets"]["path"] + ":/source/sign-secrets:ro", joined)
        self.assertGreaterEqual(joined.count(":ro"), 7)

    def test_backup_pause_perimeter_includes_step_ca(self) -> None:
        target = load_target("production", TARGETS)
        services = [target.value["services"][role] for role in BACKUP_WRITER_SERVICE_ROLES]
        self.assertIn("usl-sign-step-ca", services)
        self.assertIn("usl-sign-dss", services)

    def test_writer_start_is_attempted_after_capture_failure(self) -> None:
        identity = {
            "project": "safe-project",
            "working_directory": "/release",
            "environment_file": "/runtime.env",
            "compose_files": ["/release/compose.yaml"],
        }

        class RecordingRunner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = RecordingRunner()
        with self.assertRaisesRegex(RuntimeError, "injected"):
            with_writers_paused(
                runner,
                identity,
                ["odoo", "paperless"],
                lambda: (_ for _ in ()).throw(RuntimeError("injected")),
            )
        self.assertIn("stop", runner.commands[0])
        self.assertIn("30", runner.commands[0])
        self.assertIn("up", runner.commands[-1])
        self.assertIn("--no-recreate", runner.commands[-1])
        self.assertIn("--no-deps", runner.commands[-1])

    def test_successful_release_capture_can_leave_writers_quiesced(self) -> None:
        identity = {
            "project": "safe-project",
            "working_directory": "/release",
            "environment_file": "/runtime.env",
            "compose_files": ["/release/compose.yaml"],
        }

        class RecordingRunner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = RecordingRunner()
        result = with_writers_paused(
            runner,
            identity,
            ["odoo", "paperless"],
            lambda: {"status": "captured"},
            resume_after_success=False,
        )
        self.assertEqual(result["status"], "captured")
        self.assertIn("stop", runner.commands[0])
        self.assertEqual(len(runner.commands), 1)

    def test_checkpoint_persists_pre_stop_intent_before_stop_failure(self) -> None:
        configured = load_target("staging", TARGETS)
        runner = mock.Mock()

        def fail_stop(command, *, check=True, input_text=None):
            if "stop" in command:
                raise RuntimeError("injected stop failure")
            return subprocess.CompletedProcess(command, 0, "", "")

        runner.run.side_effect = fail_stop
        target = mock.Mock(value=configured.value, runner=mock.Mock(return_value=runner))
        target.name = "staging"
        runtime = {
            "compose": {
                "project": "usl-odoo-staging-main",
                "working_directory": "/release",
                "environment_file": "/runtime.env",
                "compose_files": ["/release/compose.yaml"],
            },
            "volumes": {},
        }
        release = {
            "identity": "a" * 64,
            "source": {"commit": "b" * 40},
            "components": {"backup-tool": {"digest_reference": "backup@sha256:" + "c" * 64}},
        }
        writes = []

        def record_write(_target, _runner, path, content, mode="0600"):
            writes.append((path, json.loads(content)))

        arguments = argparse.Namespace(
            target="staging", targets=TARGETS, action="create", release=None,
            resume=None, run_id="attempt-20260904-stop", leave_quiesced=True,
            snapshot=None, json=True,
        )
        with (
            mock.patch("operations.stack.load_target", return_value=target),
            mock.patch("operations.stack.inspect_runtime", return_value=runtime),
            mock.patch("operations.stack._release", return_value=(release, "d" * 64, "{}")),
            mock.patch("operations.stack._secret_file"),
            mock.patch("operations.stack._ensure_image"),
            mock.patch("operations.stack._validate_runtime_release_images", return_value={"odoo": "image@sha256:" + "e" * 64}),
            mock.patch("operations.stack.runtime_lock", return_value=contextlib.nullcontext()),
            mock.patch("operations.stack._record_event"),
            mock.patch("operations.stack._runtime_cas_sha256", return_value="f" * 64),
            mock.patch("operations.stack.compose_identity", return_value=runtime["compose"]),
            mock.patch("operations.stack._write_remote", side_effect=record_write),
            self.assertRaisesRegex(RuntimeError, "injected stop"),
        ):
            backup_command(arguments)
        self.assertEqual(len(writes), 1)
        self.assertTrue(writes[0][0].endswith("/prepared.json"))
        self.assertEqual(writes[0][1]["status"], "prepared")

    def test_checkpoint_persists_quiesced_state_before_capture_and_resumes_on_failure(self) -> None:
        configured = load_target("staging", TARGETS)
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, "", "")
        target = mock.Mock(value=configured.value, runner=mock.Mock(return_value=runner))
        target.name = "staging"
        runtime = {
            "compose": {
                "project": "usl-odoo-staging-main",
                "working_directory": "/release",
                "environment_file": "/runtime.env",
                "compose_files": ["/release/compose.yaml"],
            },
            "volumes": {},
        }
        release = {
            "identity": "a" * 64,
            "source": {"commit": "b" * 40},
            "components": {"backup-tool": {"digest_reference": "backup@sha256:" + "c" * 64}},
        }
        events = []

        def record_write(_target, _runner, path, content, mode="0600"):
            events.append(("write", path, json.loads(content)["status"]))

        def fail_capture(*_args, **_kwargs):
            events.append(("capture",))
            raise RuntimeError("injected capture failure")

        arguments = argparse.Namespace(
            target="staging", targets=TARGETS, action="create", release=None,
            resume=None, run_id="attempt-20260904-capture", leave_quiesced=True,
            snapshot=None, json=True,
        )
        with (
            mock.patch("operations.stack.load_target", return_value=target),
            mock.patch("operations.stack.inspect_runtime", return_value=runtime),
            mock.patch("operations.stack._release", return_value=(release, "d" * 64, "{}")),
            mock.patch("operations.stack._secret_file"),
            mock.patch("operations.stack._ensure_image"),
            mock.patch("operations.stack._validate_runtime_release_images", return_value={"odoo": "image@sha256:" + "e" * 64}),
            mock.patch("operations.stack.runtime_lock", return_value=contextlib.nullcontext()),
            mock.patch("operations.stack._record_event"),
            mock.patch("operations.stack._runtime_cas_sha256", return_value="f" * 64),
            mock.patch("operations.stack.compose_identity", return_value=runtime["compose"]),
            mock.patch("operations.stack._write_remote", side_effect=record_write),
            mock.patch("operations.stack._run_cohort", side_effect=fail_capture),
            self.assertRaisesRegex(RuntimeError, "injected capture"),
        ):
            backup_command(arguments)
        self.assertEqual(
            events,
            [
                ("write", "/var/lib/usl-odoo/runtime/staging/backup-runs/attempt-20260904-capture/prepared.json", "prepared"),
                ("write", "/var/lib/usl-odoo/runtime/staging/backup-runs/attempt-20260904-capture/quiesced.json", "quiesced"),
                ("capture",),
            ],
        )
        commands = [call.args[0] for call in runner.run.call_args_list]
        self.assertTrue(any("stop" in command for command in commands))
        resume = next(command for command in commands if "up" in command)
        self.assertIn("--no-recreate", resume)
        self.assertIn("--no-deps", resume)

    def _backup_runner_and_target(self, name: str):
        configured = load_target(name, TARGETS)
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, "", "")
        target = mock.Mock(value=configured.value, runner=mock.Mock(return_value=runner))
        target.name = name
        target.project = configured.project
        return runner, target

    def test_production_online_backup_restart_skips_stale_one_shot_dependencies(self) -> None:
        # The captured Compose identity may point at a stale checkout whose
        # one-shot services (odoo-upgrade, odoo-mcp-oauth-init) already exited.
        # The restart must start only the services it stopped: with an online
        # capture, only Sign and its certificate authority.
        runner, target = self._backup_runner_and_target("production")
        writer_services = [target.value["services"][role] for role in BACKUP_ONLINE_PAUSE_SERVICE_ROLES]
        identity = {
            "project": "usl-odoo-production-main",
            "working_directory": "/etc/komodo/stacks/usl-odoo-production-main",
            "environment_file": "/etc/komodo/stacks/usl-odoo-production-main/.env",
            "compose_files": ["/etc/komodo/stacks/usl-odoo-production-main/compose.yaml"],
        }
        runtime = {"compose": identity, "volumes": {}}
        release = {
            "identity": "a" * 64,
            "source": {"commit": "b" * 40},
            "components": {"backup-tool": {"digest_reference": "backup@sha256:" + "c" * 64}},
        }
        release_raw = json.dumps(release) + " " * (2 * 1024 * 1024)
        cohort_results = {
            "capture": {"status": "captured", "completeness": {"odoo_files": 1, "paperless_originals": 1}},
            "push": {"durable_snapshot_id": "d" * 64},
            "qualify": {"status": "verified"},
        }

        phases = []

        def run_cohort(_target, _runner, _image, action, *_args, **_kwargs):
            if action == "capture":
                phase = _args[0][_args[0].index("--phase") + 1]
                phases.append(phase)
                # Only the first phase reads the release manifest, from stdin.
                self.assertEqual(_kwargs["input_text"], release_raw if phase == "begin" else None)
                environment = _args[1]
                self.assertIn("USL_RELEASE_MANIFEST_STDIN=1", environment)
                self.assertFalse(any(value.startswith("USL_RELEASE_MANIFEST_JSON=") for value in environment))
            return cohort_results[action]

        arguments = argparse.Namespace(
            target="production", targets=TARGETS, action="create", release=None,
            resume=None, run_id="attempt-20260906-no-deps", leave_quiesced=False,
            snapshot=None, json=True,
        )
        with (
            mock.patch("operations.stack.load_target", return_value=target),
            mock.patch("operations.stack.inspect_runtime", return_value=runtime),
            mock.patch("operations.stack._release", return_value=(release, "d" * 64, release_raw)),
            mock.patch("operations.stack._secret_file"),
            mock.patch("operations.stack._ensure_image"),
            mock.patch("operations.stack._validate_runtime_release_images", return_value={"odoo": "image@sha256:" + "e" * 64}),
            mock.patch("operations.stack.runtime_lock", return_value=contextlib.nullcontext()),
            mock.patch("operations.stack._record_event"),
            mock.patch("operations.stack._runtime_cas_sha256", return_value="f" * 64),
            mock.patch("operations.stack.compose_identity", return_value=identity),
            mock.patch("operations.stack._mcp_runtime_authority", return_value=None),
            mock.patch("operations.stack._write_remote"),
            mock.patch("operations.stack._run_cohort", side_effect=run_cohort),
            mock.patch("builtins.print"),
        ):
            self.assertEqual(backup_command(arguments), 0)
        self.assertEqual(phases, ["begin", "sign", "finish"])
        commands = [call.args[0] for call in runner.run.call_args_list]
        stops = [command for command in commands if "stop" in command]
        ups = [command for command in commands if "up" in command]
        self.assertEqual(len(stops), 1)
        self.assertEqual(len(ups), 1)
        self.assertEqual(stops[0][-len(writer_services):], writer_services)
        self.assertEqual(
            ups[0],
            compose_command(
                identity,
                ["up", "--detach", "--wait", "--no-recreate", "--no-deps", *writer_services],
            ),
        )
        for one_shot in ("odoo-upgrade", "odoo-mcp-oauth-init"):
            self.assertFalse(any(one_shot in command for command in commands))

    def test_production_backup_upload_failure_resumes_writers_without_dependencies(self) -> None:
        runner, target = self._backup_runner_and_target("production")
        writer_services = [target.value["services"][role] for role in BACKUP_WRITER_SERVICE_ROLES]
        identity = {
            "project": "usl-odoo-production-main",
            "working_directory": "/etc/komodo/stacks/usl-odoo-production-main",
            "environment_file": "/etc/komodo/stacks/usl-odoo-production-main/.env",
            "compose_files": ["/etc/komodo/stacks/usl-odoo-production-main/compose.yaml"],
        }
        runtime = {"compose": identity, "volumes": {}}
        release = {
            "identity": "a" * 64,
            "source": {"commit": "b" * 40},
            "components": {"backup-tool": {"digest_reference": "backup@sha256:" + "c" * 64}},
        }

        def run_cohort(_target, _runner, _image, action, *_args, **_kwargs):
            if action == "capture":
                return {"status": "captured"}
            raise RuntimeError("injected upload failure")

        arguments = argparse.Namespace(
            target="production", targets=TARGETS, action="create", release=None,
            resume=None, run_id="attempt-20260906-upload", leave_quiesced=True,
            snapshot=None, json=True,
        )
        with (
            mock.patch("operations.stack.load_target", return_value=target),
            mock.patch("operations.stack.inspect_runtime", return_value=runtime),
            mock.patch("operations.stack._release", return_value=(release, "d" * 64, "{}")),
            mock.patch("operations.stack._secret_file"),
            mock.patch("operations.stack._ensure_image"),
            mock.patch("operations.stack._validate_runtime_release_images", return_value={"odoo": "image@sha256:" + "e" * 64}),
            mock.patch("operations.stack.runtime_lock", return_value=contextlib.nullcontext()),
            mock.patch("operations.stack._record_event"),
            mock.patch("operations.stack._runtime_cas_sha256", return_value="f" * 64),
            mock.patch("operations.stack.compose_identity", return_value=identity),
            mock.patch("operations.stack._mcp_runtime_authority", return_value=None),
            mock.patch("operations.stack._write_remote"),
            mock.patch("operations.stack._run_cohort", side_effect=run_cohort),
            self.assertRaisesRegex(RuntimeError, "injected upload"),
        ):
            backup_command(arguments)
        commands = [call.args[0] for call in runner.run.call_args_list]
        ups = [command for command in commands if "up" in command]
        self.assertEqual(len(ups), 1)
        self.assertEqual(
            ups[0],
            compose_command(
                identity,
                ["up", "--detach", "--wait", "--no-recreate", "--no-deps", *writer_services],
            ),
        )

    def test_backup_image_is_pulled_only_when_missing(self) -> None:
        image = "backup@sha256:" + "a" * 64

        class RecordingRunner:
            def __init__(self, present: bool):
                self.present = present
                self.commands = []

            def run(self, command, *, check=True):
                self.commands.append(command)
                status = 0 if self.present or command[:2] != ["docker", "image"] else 1
                return subprocess.CompletedProcess(command, status, "", "")

        present = RecordingRunner(True)
        _ensure_image(present, image)
        self.assertEqual(len(present.commands), 1)
        missing = RecordingRunner(False)
        _ensure_image(missing, image)
        self.assertEqual(missing.commands[-1], ["docker", "pull", image])

    def test_restore_prepulls_every_release_image_once(self) -> None:
        references = [
            f"ghcr.io/unstaticlabs/image-{index}@sha256:{str(index) * 64}"
            for index in range(1, 9)
        ]
        release = {
            "components": {
                "backup-tool": {"digest_reference": references[0]},
                "distribution": {"digest_reference": references[1]},
                "paperless": {"digest_reference": references[2]},
                "sign-dss": {"digest_reference": references[3]},
                "receipt-fetcher": {"digest_reference": references[4]},
                "receipt-egress": {"digest_reference": references[5]},
            },
            "mcp": {"image": references[6]},
            "renderer": {"image": references[7]},
        }
        self.assertEqual(_release_images(release), sorted(references[:6] + references[7:]))

    def test_odoo_release_does_not_pin_or_downgrade_independent_mcp(self) -> None:
        target = load_target("staging", TARGETS)
        old_mcp = "ghcr.io/unstaticlabs/odoo-mcp@sha256:" + "a" * 64
        current_mcp = "ghcr.io/unstaticlabs/odoo-mcp@sha256:" + "b" * 64
        release_image = "ghcr.io/unstaticlabs/example@sha256:" + "c" * 64
        release = {
            "components": {
                name: {"digest_reference": release_image}
                for name in ("distribution", "backup-tool", "paperless", "sign-dss", "receipt-fetcher", "receipt-egress")
            },
            "mcp": {"image": old_mcp},
            "renderer": {"image": release_image},
        }
        names = generation_volume_names(target, "g20260904-independent-mcp")
        overlay = json.loads(_generation_overlay(
            names,
            release,
            {"odoo", "odoo-mcp", "odoo-mcp-oauth-init"},
            target.value["ingress"],
        ))
        self.assertNotIn("odoo-mcp", overlay["services"])
        self.assertNotIn("odoo-mcp-oauth-init", overlay["services"])
        self.assertNotIn(old_mcp, _release_images(release))
        self.assertEqual(
            _independent_mcp_image(
                target,
                {target.value["services"]["mcp"]: current_mcp},
            ),
            current_mcp,
        )

    def test_captured_runtime_images_are_immutable_snapshot_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            durable = Path(directory)
            images = {"mcp": "ghcr.io/unstaticlabs/odoo-mcp@sha256:" + "a" * 64}
            with mock.patch.dict(os.environ, {"USL_RUNTIME_IMAGES_JSON": json.dumps(images)}):
                cohort._capture_runtime_images(durable)
            self.assertEqual(json.loads((durable / "runtime-images.json").read_text()), images)
            with mock.patch.dict(os.environ, {"USL_RUNTIME_IMAGES_JSON": '{"mcp":"image:latest"}'}):
                with self.assertRaisesRegex(cohort.CohortError, "immutable"):
                    cohort._capture_runtime_images(durable)

    def test_operations_tooling_is_independent_of_captured_release(self):
        old = "ghcr.io/unstaticlabs/usl-odoo-backup@sha256:" + "a" * 64
        new = "ghcr.io/unstaticlabs/usl-odoo-backup@sha256:" + "b" * 64
        release = {"components": {"backup-tool": {"digest_reference": old}}}
        with mock.patch.dict(os.environ, {"USL_OPERATIONS_IMAGE": new}):
            self.assertEqual(_operations_image(release), new)
            self.assertEqual(release["components"]["backup-tool"]["digest_reference"], old)
        with mock.patch.dict(os.environ, {"USL_OPERATIONS_IMAGE": "mutable:latest"}):
            with self.assertRaisesRegex(RuntimeError, "immutable"):
                _operations_image(release)

    def test_recovery_requires_a_capable_operations_image_without_database_access(self):
        old = "ghcr.io/unstaticlabs/usl-odoo-backup@sha256:" + "a" * 64
        qualified = "ghcr.io/unstaticlabs/usl-odoo-backup@sha256:" + "b" * 64
        release = {"components": {"backup-tool": {"digest_reference": old}}}
        runner = mock.Mock()
        for rc, output in ((2, ""), (0, "{}"), (0, "unknown"), (0, '{"prepared_odoo_database":1}')):
            runner.run.return_value = subprocess.CompletedProcess([], rc, output, "")
            with self.subTest(rc=rc, output=output), mock.patch.dict(os.environ, {}, clear=True):
                with self.assertRaisesRegex(OperationsError, "USL_OPERATIONS_IMAGE"):
                    stack_module._require_prepared_database_tool(runner, _operations_image(release))
                args = runner.run.call_args.args[0]
                self.assertEqual(args[-2:], [old, "capabilities"])
                self.assertEqual(args[args.index("--network") + 1], "none")
                self.assertNotIn("--volume", args)
                self.assertNotIn("--env-file", args)
        runner.run.return_value = subprocess.CompletedProcess([], 0, '{"prepared_odoo_database":true}', "")
        with mock.patch.dict(os.environ, {"USL_OPERATIONS_IMAGE": qualified}):
            stack_module._require_prepared_database_tool(runner, _operations_image(release))
        self.assertEqual(runner.run.call_args.args[0][-2:], [qualified, "capabilities"])

    def test_mcp_runtime_authority_is_bound_to_pinned_gitops_ledger(self) -> None:
        target = load_target("staging", TARGETS)
        image = "ghcr.io/unstaticlabs/odoo-mcp@sha256:" + "b" * 64
        selected = {
            "schema": "usl-odoo-mcp-environment-release/v1",
            "environment": "staging",
            "commit": "a" * 40,
            "compatibility_sha256": "c" * 64,
            "image": image,
            "oauth_vault_schema": 1,
            "release_manifest": (
                "ghcr.io/unstaticlabs/usl-odoo-mcp-release@sha256:" + "d" * 64
            ),
        }
        manifest = {
            "schema": "usl-odoo-mcp-oci-release/v2",
            "source": {
                "repository": "https://github.com/unstaticlabs/odoo-mcp.git",
                "ref": "refs/heads/main",
                "commit": selected["commit"],
            },
            "image": {"digest_reference": image},
            "compatibility": {
                "sha256": selected["compatibility_sha256"],
                "oauth_vault": {"schema_version": 1},
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / ".usl-gitops-commit").write_text("e" * 40 + "\n", encoding="ascii")
            releases = root / "komodo/releases"
            releases.mkdir(parents=True)
            # Odoo and MCP advance independently: the Odoo ledger deliberately
            # contains no MCP authority.
            (releases / "usl-odoo-staging.json").write_text(
                json.dumps({"schema": "usl-odoo-environment-release/v1", "environment": "staging"}),
                encoding="utf-8",
            )
            (releases / "usl-odoo-staging-mcp.json").write_text(
                json.dumps(selected), encoding="utf-8",
            )
            manifest_path = releases / "usl-odoo-staging-mcp-manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            environment = {
                "USL_RELEASE_GITOPS_ROOT": str(root),
                "USL_RELEASE_GITOPS_COMMIT": "e" * 40,
            }
            with mock.patch.dict("operations.stack.os.environ", environment, clear=False):
                authority = _mcp_runtime_authority(target)
                self.assertEqual(authority["image"], image)
                self.assertEqual(authority["gitops_commit"], "e" * 40)
                # Capturing this exact MCP remains possible without an Odoo
                # candidate contract, while candidate admission still rejects it.
                with mock.patch("operations.stack._mcp_runtime_authority", side_effect=_mcp_runtime_authority):
                    with self.assertRaisesRegex(RuntimeError, "incompatible with Odoo"):
                        _candidate_mcp_authority(target, {"schema": "usl-release/v2"})
                manifest["source"]["commit"] = "f" * 40
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                with self.assertRaisesRegex(RuntimeError, "manifest and ledger differ"):
                    _mcp_runtime_authority(target)

    def test_mcp_runtime_authority_rejects_uncommissioned_ledger(self) -> None:
        target = load_target("production", TARGETS)
        selected = {
            "schema": "usl-odoo-mcp-environment-release/v1",
            "environment": "production",
            "commit": "a" * 40,
            "compatibility_sha256": None,
            "image": "ghcr.io/unstaticlabs/odoo-mcp@sha256:" + "b" * 64,
            "oauth_vault_schema": 1,
            "release_manifest": None,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / ".usl-gitops-commit").write_text("e" * 40 + "\n", encoding="ascii")
            releases = root / "komodo/releases"
            releases.mkdir(parents=True)
            (releases / "usl-odoo-production-mcp.json").write_text(
                json.dumps(selected), encoding="utf-8",
            )
            environment = {
                "USL_RELEASE_GITOPS_ROOT": str(root),
                "USL_RELEASE_GITOPS_COMMIT": "e" * 40,
            }
            with mock.patch.dict("operations.stack.os.environ", environment, clear=False):
                with self.assertRaisesRegex(
                    RuntimeError, "uncommissioned GitOps MCP cannot be runtime authority",
                ):
                    _mcp_runtime_authority(target)

    def test_mcp_authority_override_is_last_after_historical_generation(self) -> None:
        target = load_target("staging", TARGETS)
        image = "ghcr.io/unstaticlabs/odoo-mcp@sha256:" + "b" * 64
        authority = {"image": image, "sha256": "c" * 64, "commit": "e" * 40}

        class Runner:
            def __init__(self):
                self.writes = {}

            def run(self, command, *, check=True, input_text=None):
                if command[:2] == ["install", "-d"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[:2] == ["python3", "-c"]:
                    self.writes[command[-2]] = input_text
                    return subprocess.CompletedProcess(command, 0, "", "")
                if "config" in command and "--services" in command:
                    return subprocess.CompletedProcess(
                        command, 0, "odoo\nodoo-mcp\nodoo-mcp-oauth-init\n", "",
                    )
                if "config" in command and "--format" in command:
                    return subprocess.CompletedProcess(command, 0, json.dumps({"services": {
                        "odoo": {"image": "odoo"},
                        "odoo-mcp": {"image": image},
                        "odoo-mcp-oauth-init": {"image": image},
                    }}), "")
                raise AssertionError(command)

        historical = "/state/generations/gold/compose.generation.json"
        identity = {
            "project": "staging", "working_directory": "/release",
            "environment_file": "/runtime.env", "profiles": [],
            "anchor_service": "odoo", "compose_files": ["/release/compose.yaml", historical],
        }
        runner = Runner()
        result = _with_mcp_runtime_authority(target, runner, identity, authority)
        self.assertEqual(result["compose_files"][-2], historical)
        self.assertIn("/authorities/mcp-" + "c" * 64, result["compose_files"][-1])
        value = json.loads(runner.writes[result["compose_files"][-1]])
        self.assertEqual(value["services"]["odoo-mcp"]["image"], image)
        self.assertEqual(value["services"]["odoo-mcp"]["environment"]["MCP_BUILD_ID"], "e" * 40)
        self.assertEqual(value["services"]["odoo-mcp"]["labels"]["org.opencontainers.image.revision"], "e" * 40)
        self.assertEqual(value["services"]["odoo-mcp-oauth-init"]["image"], image)

    def test_rollback_reapplies_mcp_authority_after_historical_overlay(self) -> None:
        target = load_target("production", TARGETS)
        identity = {
            "project": target.project, "working_directory": "/release",
            "environment_file": "/runtime.env", "profiles": [],
            "anchor_service": target.value["compose"]["anchor_service"],
            "compose_files": ["/release/compose.yaml", "/old/compose.generation.json"],
        }
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, "", "")

        def apply_authority(_target, _runner, value, _authority):
            return {**value, "compose_files": [*value["compose_files"], "/authority.json"]}

        with (
            mock.patch("operations.stack._mcp_runtime_authority", return_value={"image": "x"}),
            mock.patch(
                "operations.stack._with_mcp_runtime_authority", side_effect=apply_authority,
            ),
        ):
            _start_rollback_identity(target, runner, identity)
        command = runner.run.call_args.args[0]
        self.assertLess(command.index("/old/compose.generation.json"), command.index("/authority.json"))

    def test_backup_refuses_runtime_images_outside_selected_release(self) -> None:
        target = load_target("staging", TARGETS)
        reference = "ghcr.io/unstaticlabs/example@sha256:" + "a" * 64
        release = {
            "components": {
                "distribution": {"digest_reference": reference},
                "paperless": {"digest_reference": reference},
                "sign-dss": {"digest_reference": reference},
                "receipt-fetcher": {"digest_reference": reference},
                "receipt-egress": {"digest_reference": reference},
            },
            "mcp": {"image": reference},
            "renderer": {"image": reference},
        }
        runtime = {
            "containers": [
                {"Service": target.value["services"][key], "ID": key, "State": "running"}
                for key in (
                    "odoo", "paperless", "sign", "receipt_fetcher", "receipt_egress", "mcp", "renderer"
                )
            ],
        }

        class ImageRunner:
            def run(self, command, *, check=True):
                output = (
                    "sha256:expected\n"
                    if command[:3] == ["docker", "image", "inspect"]
                    else "sha256:actual\n"
                )
                return subprocess.CompletedProcess(command, 0, output, "")

        with self.assertRaisesRegex(RuntimeError, "running distribution image differs"):
            _validate_runtime_release_images(target, ImageRunner(), runtime, release)

    def test_backup_recovers_a_pruned_named_reference_before_comparing_images(self) -> None:
        target = load_target("staging", TARGETS)
        reference = "ghcr.io/unstaticlabs/example@sha256:" + "a" * 64
        release = {
            "components": {
                "distribution": {"digest_reference": reference},
                "paperless": {"digest_reference": reference},
                "sign-dss": {"digest_reference": reference},
                "receipt-fetcher": {"digest_reference": reference},
                "receipt-egress": {"digest_reference": reference},
            },
            "mcp": {"image": reference},
            "renderer": {"image": reference},
        }
        runtime = {
            "containers": [
                {"Service": target.value["services"][key], "ID": key, "State": "running"}
                for key in (
                    "odoo", "paperless", "sign", "receipt_fetcher", "receipt_egress", "mcp", "renderer"
                )
            ],
        }

        class PrunedReferenceRunner:
            def __init__(self):
                self.pulled = False

            def run(self, command, *, check=True):
                if command[:2] == ["docker", "inspect"]:
                    return subprocess.CompletedProcess(command, 0, "sha256:local-image\n", "")
                if command[-1] == "{{.Id}}":
                    status = 0 if self.pulled else 1
                    return subprocess.CompletedProcess(
                        command,
                        status,
                        "sha256:local-image\n" if self.pulled else "",
                        "" if self.pulled else "No such image",
                    )
                self.pulled = True
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = PrunedReferenceRunner()
        verified = _validate_runtime_release_images(
            target,
            runner,
            runtime,
            release,
        )
        self.assertEqual(set(verified.values()), {reference})
        self.assertTrue(runner.pulled)

    def test_restore_capacity_fails_closed_below_two_gibibytes(self) -> None:
        target = load_target("staging", TARGETS)

        class CapacityRunner:
            def run(self, command, *, check=True):
                return subprocess.CompletedProcess(command, 0, "Filesystem Avail\n/dev/root 1073741824\n", "")

        with self.assertRaisesRegex(RuntimeError, "below the 2 GiB safety floor"):
            _require_restore_capacity(target, CapacityRunner(), "preflight")

    def test_restore_capacity_uses_measured_candidate_and_reserve(self) -> None:
        target = load_target("staging", TARGETS)

        class CapacityRunner:
            def __init__(self, available):
                self.available = available

            def run(self, command, *, check=True):
                return subprocess.CompletedProcess(
                    command, 0, f"Filesystem Avail\n/dev/root {self.available}\n", "",
                )

        gib = 1024**3
        with self.assertRaisesRegex(RuntimeError, "3.0 GiB deficit"):
            _require_restore_capacity(
                target,
                CapacityRunner(7 * gib),
                "preflight",
                candidate_bytes={"bulk": 4 * gib},
            )
        admitted = _require_restore_capacity(
            target,
            CapacityRunner(10 * gib),
            "preflight",
            candidate_bytes={"bulk": 4 * gib},
        )
        self.assertEqual(admitted["filesystems"]["/dev/root"]["required_bytes"], 10 * gib)

    def test_restore_capacity_groups_tiers_on_their_actual_filesystems(self) -> None:
        target = load_target("staging", TARGETS)
        gib = 1024**3

        class SplitRunner:
            def run(self, command, *, check=True):
                path = command[-1]
                source = "/dev/volume" if path == "/srv/storage" else "/dev/root"
                available = 30 * gib if source == "/dev/volume" else 10 * gib
                return subprocess.CompletedProcess(
                    command, 0, f"Filesystem Avail\n{source} {available}\n", "",
                )

        result = _require_restore_capacity(
            target,
            SplitRunner(),
            "preflight",
            candidate_bytes={"bulk": 3 * gib, "database": 2 * gib, "local": 1 * gib},
        )
        self.assertEqual(result["filesystems"]["/dev/volume"]["required_bytes"], 9 * gib)
        self.assertEqual(result["filesystems"]["/dev/root"]["candidate_bytes"], 3 * gib)
        self.assertEqual(result["filesystems"]["/dev/root"]["reserve_bytes"], 2 * gib)

    def test_candidate_measurement_counts_unique_volumes_and_required_paths(self) -> None:
        target = load_target("staging", TARGETS)
        runtime = {
            "volumes": {
                "one": {"name": "volume-a", "tier": "bulk"},
                "duplicate": {"name": "volume-a", "tier": "bulk"},
                "two": {"name": "volume-b", "tier": "database"},
            },
        }

        class MeasurementRunner:
            def run(self, command, *, check=True):
                if command[:2] == ["docker", "run"]:
                    return subprocess.CompletedProcess(command, 0, "1024\t/source\n", "")
                return subprocess.CompletedProcess(command, 0, "512\t/path\n", "")

        # Two unique volumes plus both durable Sign paths. A missing optional
        # path is ignored by the real runner; this fixture reports both.
        self.assertEqual(
            _measure_candidate_bytes(target, MeasurementRunner(), "tool@sha256:" + "a" * 64, runtime),
            {"bulk": 1024, "database": 1024, "local": 1024},
        )

    def test_materialization_workspace_cleanup_is_exactly_scoped(self) -> None:
        target = load_target("staging", TARGETS)

        class RecordingRunner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True):
                self.commands.append(command)
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = RecordingRunner()
        _remove_materialization_workspace(target, runner, "g20260901-a1b2c3d4")
        self.assertEqual(
            runner.commands,
            [[
                "rm",
                "-rf",
                "--",
                target.value["state_directory"] + "/generations/g20260901-a1b2c3d4/work",
            ]],
        )

    def test_materialization_failure_removes_exact_workspace_and_database_containers(self) -> None:
        target = load_target("staging", TARGETS)

        class RecordingRunner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True):
                self.commands.append(command)
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = RecordingRunner()
        generation = "g20260901-a1b2c3d4"
        volumes = generation_volume_names(target, generation)
        network = f"{target.project}-{generation}-recovery"
        with self.assertRaisesRegex(RuntimeError, "materialization failed"):
            with _materialization_cleanup(target, runner, generation, network, volumes) as containers:
                containers.append("candidate-postgres")
                raise RuntimeError("materialization failed")
        self.assertEqual(
            runner.commands[:2],
            [
                ["docker", "rm", "--force", "candidate-postgres"],
                [
                    "rm", "-rf", "--",
                    target.value["state_directory"] + f"/generations/{generation}/work",
                ],
            ],
        )
        # The generation's network/volumes were never adopted, so a failure here
        # must discard them too (see test_materialization_failure_discards_the_
        # generation_network_and_volumes for the exact-order regression).
        self.assertIn(["docker", "network", "rm", network], runner.commands)

    def test_source_secret_workspace_is_removed_on_each_database_start_failure(self) -> None:
        target = load_target("staging", TARGETS)
        generation = "g20260904-secrets"
        workspace = f"{target.value['state_directory']}/generations/{generation}/work"
        volumes = generation_volume_names(target, generation)
        network = f"{target.project}-{generation}-recovery"
        for completed_containers, failure in (
            ([], "first database failed"),
            (["temporary-odoo-db"], "second database failed"),
        ):
            runner = mock.Mock()
            runner.run.return_value = subprocess.CompletedProcess([], 0, "", "")
            with self.assertRaisesRegex(RuntimeError, failure):
                with _materialization_cleanup(target, runner, generation, network, volumes) as containers:
                    containers.extend(completed_containers)
                    raise RuntimeError(failure)
            commands = [call.args[0] for call in runner.run.call_args_list]
            self.assertIn(["rm", "-rf", "--", workspace], commands)
            for container in completed_containers:
                self.assertIn(["docker", "rm", "--force", container], commands)

    def test_cleanup_accepts_modern_bind_and_safe_legacy_named_database_volumes(self) -> None:
        target = load_target("staging", TARGETS)
        generation = "g20260904-a1b2c3d4"
        names = generation_volume_names(target, generation)

        class InspectRunner:
            def __init__(self, volume):
                self.volume = volume
                self.commands = []

            def run(self, command, *, check=True):
                self.commands.append(command)
                if command[:3] == ["docker", "volume", "inspect"]:
                    return subprocess.CompletedProcess(command, 0, json.dumps(self.volume), "")
                if command[0] == "find":
                    return subprocess.CompletedProcess(command, 0, "d\n", "")
                raise AssertionError(command)

        labels = {
            "com.unstaticlabs.runtime.project": target.project,
            "com.unstaticlabs.runtime.target": target.name,
            "com.unstaticlabs.runtime.generation": generation,
            "com.unstaticlabs.runtime.role": "odoo_postgres",
            "com.unstaticlabs.runtime.storage-tier": "database",
        }
        database_path = generation_volume_path(target, generation, "odoo_postgres")
        modern = {
            "Name": names["odoo_postgres"],
            "Driver": "local",
            "Labels": labels,
            "Options": {"device": database_path, "o": "bind", "type": "none"},
            "Mountpoint": "/var/lib/docker/volumes/ignored-for-bind/_data",
        }
        self.assertEqual(
            _validated_cleanup_volume(
                target, InspectRunner(modern), modern["Name"], "/var/lib/docker",
            )["database_path"],
            database_path,
        )

        for options in (None, {}):
            legacy = {
                **modern,
                "Labels": {
                    key: value for key, value in labels.items()
                    if not key.endswith("storage-tier")
                },
                "Options": options,
                "Mountpoint": f"/var/lib/docker/volumes/{modern['Name']}/_data",
            }
            legacy_runner = InspectRunner(legacy)
            self.assertIsNone(
                _validated_cleanup_volume(
                    target, legacy_runner, legacy["Name"], "/var/lib/docker",
                )["database_path"],
            )
            self.assertFalse(any(command[0] == "find" for command in legacy_runner.commands))

    def test_cleanup_rejects_foreign_mismatched_and_unsafe_named_volumes(self) -> None:
        target = load_target("staging", TARGETS)
        generation = "g20260904-a1b2c3d4"
        name = generation_volume_names(target, generation)["odoo_postgres"]
        base = {
            "Name": name,
            "Driver": "local",
            "Labels": {
                "com.unstaticlabs.runtime.project": target.project,
                "com.unstaticlabs.runtime.target": target.name,
                "com.unstaticlabs.runtime.generation": generation,
                "com.unstaticlabs.runtime.role": "odoo_postgres",
            },
            "Options": {},
            "Mountpoint": f"/var/lib/docker/volumes/{name}/_data",
        }

        class InspectRunner:
            def __init__(self, volume):
                self.volume = volume

            def run(self, command, *, check=True):
                return subprocess.CompletedProcess(command, 0, json.dumps(self.volume), "")

        mutations = (
            {"Name": "foreign"},
            {"Driver": "nfs"},
            {"Labels": {**base["Labels"], "com.unstaticlabs.runtime.project": "foreign"}},
            {"Labels": {**base["Labels"], "com.unstaticlabs.runtime.target": "production"}},
            {"Labels": {**base["Labels"], "com.unstaticlabs.runtime.generation": "invalid"}},
            {"Labels": {**base["Labels"], "com.unstaticlabs.runtime.role": "foreign"}},
            {"Labels": {**base["Labels"], "com.unstaticlabs.runtime.storage-tier": "bulk"}},
            {"Options": {"device": "/foreign", "o": "bind", "type": "none"}},
            {"Mountpoint": "/foreign"},
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                volume = {**base, **mutation}
                with self.assertRaises(RuntimeError):
                    _validated_cleanup_volume(
                        target, InspectRunner(volume), name, "/var/lib/docker",
                    )

    def test_cleanup_deletes_only_modern_bind_paths(self) -> None:
        class RecordingRunner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True):
                self.commands.append(command)
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = RecordingRunner()
        _delete_cleanup_resources(
            runner,
            [],
            [
                {
                    "name": "legacy-named",
                    "generation": "gstale",
                    "database_path": None,
                },
                {
                    "name": "modern-bind",
                    "generation": "gstale",
                    "database_path": "/srv/db/exact",
                },
            ],
            [],
            [],
        )
        self.assertEqual(
            runner.commands,
            [
                ["docker", "volume", "rm", "legacy-named"],
                ["docker", "volume", "rm", "modern-bind"],
                ["find", "/srv/db/exact", "-xdev", "-mindepth", "1", "-delete"],
                ["rmdir", "--", "/srv/db/exact"],
            ],
        )

    def test_cleanup_removes_stopped_owned_candidate_before_its_volume(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        generation = "g20260904t1033-591f7326"
        volume = generation_volume_names(target, generation)["odoo_filestore"]
        identifier = "c" * 64
        overlay = (
            f"{target.value['state_directory']}/generations/{generation}/"
            "compose.generation.json"
        )
        container = {
            "Id": identifier,
            "State": {"Status": "exited"},
            "Config": {"Labels": {
                "com.docker.compose.project": target.project,
                "com.docker.compose.service": "odoo-upgrade",
                "com.docker.compose.project.config_files": (
                    "/gitops/staging/compose.yaml," + overlay
                ),
            }},
            "Mounts": [{"Type": "volume", "Name": volume}],
        }

        class Runner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True):
                self.commands.append(command)
                if command[:3] == ["docker", "ps", "-a"]:
                    return subprocess.CompletedProcess(command, 0, identifier + "\n", "")
                if command[:2] == ["docker", "inspect"]:
                    return subprocess.CompletedProcess(command, 0, json.dumps(container), "")
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = Runner()
        volumes = [{
            "name": volume,
            "generation": generation,
            "database_path": None,
        }]
        containers = _validated_cleanup_containers(
            target, runner, volumes, [], set(), set(),
        )
        self.assertEqual(containers, [identifier])
        _delete_cleanup_resources(runner, containers, volumes, [], [])
        remove = [
            command for command in runner.commands
            if command[:2] == ["docker", "rm"]
            or command[:3] == ["docker", "volume", "rm"]
        ]
        self.assertEqual(remove, [
            ["docker", "rm", "--force", identifier],
            ["docker", "volume", "rm", volume],
        ])

        container["Config"]["Labels"]["com.docker.compose.project"] = "foreign"
        with self.assertRaisesRegex(RuntimeError, "container ownership differs"):
            _validated_cleanup_containers(
                target, Runner(), volumes, [], set(), set(),
            )

        container["Config"]["Labels"]["com.docker.compose.project"] = target.project
        container["Config"]["Labels"]["com.docker.compose.service"] = "gateway"
        with self.assertRaisesRegex(RuntimeError, "cleanup refuses the stable gateway"):
            _validated_cleanup_containers(
                target, Runner(), volumes, [], set(), set(),
            )

    def test_cleanup_rejects_bind_options_for_non_database_volumes(self) -> None:
        target = load_target("staging", TARGETS)
        generation = "g20260904-a1b2c3d4"
        name = generation_volume_names(target, generation)["odoo_filestore"]
        volume = {
            "Name": name,
            "Driver": "local",
            "Labels": {
                "com.unstaticlabs.runtime.project": target.project,
                "com.unstaticlabs.runtime.target": target.name,
                "com.unstaticlabs.runtime.generation": generation,
                "com.unstaticlabs.runtime.role": "odoo_filestore",
                "com.unstaticlabs.runtime.storage-tier": "bulk",
            },
            "Options": {"device": "/foreign", "o": "bind", "type": "none"},
            "Mountpoint": f"/var/lib/docker/volumes/{name}/_data",
        }

        class InspectRunner:
            def run(self, command, *, check=True):
                return subprocess.CompletedProcess(command, 0, json.dumps(volume), "")

        with self.assertRaisesRegex(RuntimeError, "managed volume differs"):
            _validated_cleanup_volume(target, InspectRunner(), name, "/var/lib/docker")

    def test_cleanup_rejects_malformed_network_labels(self) -> None:
        target = load_target("staging", TARGETS)

        class InspectRunner:
            def run(self, command, *, check=True):
                return subprocess.CompletedProcess(
                    command, 0, json.dumps({"Name": "candidate", "Labels": None}), "",
                )

        with self.assertRaisesRegex(RuntimeError, "network inspection is invalid"):
            _validated_cleanup_network(target, InspectRunner(), "candidate")

    def test_cleanup_inventory_protects_active_and_rollback_resources(self) -> None:
        target = load_target("staging", TARGETS)
        active = "active-volume"
        previous = "previous-volume"

        class InventoryRunner:
            def run(self, command, *, check=True):
                if command[0] == "cat":
                    state = {
                        "network": "active-network",
                        "previous": {
                            "generation": "g20260903-rollback",
                            "volumes": {"odoo_postgres": previous},
                            "network": "rollback-network",
                        },
                    }
                    return subprocess.CompletedProcess(command, 0, json.dumps(state), "")
                if command[:3] == ["docker", "volume", "ls"]:
                    return subprocess.CompletedProcess(
                        command, 0, f"{active}\n{previous}\nstale-volume\n", "",
                    )
                if command[:3] == ["docker", "network", "ls"]:
                    return subprocess.CompletedProcess(
                        command, 0,
                        "active-network\nrollback-network\nstale-network\n", "",
                    )
                raise AssertionError(command)

        current = {
            "generation": "g20260904-active",
            "volumes": {"odoo_postgres": {"name": active}},
        }
        captures = {"protected_captures": ["intent-" + "a" * 48], "delete_captures": []}
        with mock.patch(
            "operations.stack._cleanup_workspaces", return_value=["stale-work"],
        ), mock.patch(
            "operations.stack._cleanup_captures", return_value=captures,
        ) as capture_inventory:
            inventory = _cleanup_inventory(target, InventoryRunner(), current)
        self.assertEqual(inventory["delete_volumes"], ["stale-volume"])
        self.assertEqual(inventory["protected_captures"], ["intent-" + "a" * 48])
        self.assertEqual(inventory["delete_captures"], [])
        # Capture retention no longer depends on generations: a qualified
        # capture duplicates its snapshots, and rollback uses the volumes.
        self.assertEqual(len(capture_inventory.call_args.args), 2)
        self.assertEqual(inventory["delete_networks"], ["stale-network"])
        self.assertEqual(inventory["delete_workspaces"], ["stale-work"])
        self.assertEqual(
            inventory["protected_generations"],
            ["g20260903-rollback", "g20260904-active"],
        )

    def _previous_generation_inventory(self, environment, *, admitted, unfinished, maintenance=False):
        target = load_target(environment, TARGETS)
        state_root = target.value["state_directory"]
        active_generation = "g20260904-active"
        admission = f"{state_root}/generations/{active_generation}/admission.json"

        class InventoryRunner:
            def run(self, command, *, check=True):
                if command[0] == "cat":
                    state = {
                        "generation": active_generation,
                        "network": "active-network",
                        "previous": {
                            "generation": "g20260903-rollback",
                            "volumes": {"odoo_postgres": "previous-volume"},
                            "network": "rollback-network",
                        },
                    }
                    return subprocess.CompletedProcess(command, 0, json.dumps(state), "")
                if command == ["test", "-f", admission]:
                    return subprocess.CompletedProcess(command, 0 if admitted else 1, "", "")
                if command[:3] == ["test", "!", "-e"] and command[3].endswith(
                    f"/gateway/{target.name}/maintenance",
                ):
                    return subprocess.CompletedProcess(command, 1 if maintenance else 0, "", "")
                if command[:3] == ["docker", "volume", "ls"]:
                    return subprocess.CompletedProcess(
                        command, 0, "active-volume\nprevious-volume\n", "",
                    )
                if command[:3] == ["docker", "network", "ls"]:
                    return subprocess.CompletedProcess(
                        command, 0, "active-network\nrollback-network\n", "",
                    )
                raise AssertionError(command)

        current = {
            "generation": active_generation,
            "volumes": {"odoo_postgres": {"name": "active-volume"}},
        }
        with mock.patch(
            "operations.stack._cleanup_workspaces", return_value=[],
        ) as workspaces, mock.patch(
            "operations.stack._cleanup_captures",
            return_value={"protected_captures": [], "delete_captures": []},
        ), mock.patch(
            "operations.stack._unfinished_release_attempts",
            return_value={"intent-" + "b" * 48} if unfinished else set(),
        ):
            inventory = _cleanup_inventory(target, InventoryRunner(), current)
        return inventory, workspaces.call_args.args[2]

    def test_cleanup_deletes_staging_previous_generation_after_admission(self) -> None:
        inventory, workspace_protection = self._previous_generation_inventory(
            "staging", admitted=True, unfinished=False,
        )
        self.assertEqual(inventory["delete_volumes"], ["previous-volume"])
        self.assertEqual(inventory["delete_networks"], ["rollback-network"])
        self.assertEqual(inventory["protected_generations"], ["g20260904-active"])
        self.assertEqual(workspace_protection, {"g20260904-active"})

    def test_cleanup_keeps_staging_previous_generation_until_release_is_settled(self) -> None:
        # Admitted but still in maintenance is the post-admission ingress
        # failure: a staging abort can still return to the previous generation.
        for admitted, unfinished, maintenance in (
            (False, False, False), (True, True, False), (True, False, True),
        ):
            with self.subTest(admitted=admitted, unfinished=unfinished, maintenance=maintenance):
                inventory, workspace_protection = self._previous_generation_inventory(
                    "staging", admitted=admitted, unfinished=unfinished, maintenance=maintenance,
                )
                self.assertEqual(inventory["delete_volumes"], [])
                self.assertEqual(inventory["delete_networks"], [])
                self.assertIn("g20260903-rollback", workspace_protection)

    def test_cleanup_always_keeps_production_previous_generation(self) -> None:
        inventory, workspace_protection = self._previous_generation_inventory(
            "production", admitted=True, unfinished=False,
        )
        self.assertEqual(inventory["delete_volumes"], [])
        self.assertEqual(inventory["delete_networks"], [])
        self.assertEqual(
            inventory["protected_generations"], ["g20260903-rollback", "g20260904-active"],
        )
        self.assertIn("g20260903-rollback", workspace_protection)

    def test_cleanup_preserves_generation_still_used_by_running_sidecar(self) -> None:
        from operations.stack import generation_volume_names
        target = load_target("staging", TARGETS)
        generation = "g20260905-sidecar"
        volume = generation_volume_names(target, generation)["odoo_postgres"]
        network = f"{target.project}-{generation}-recovery"
        labels = {"com.docker.compose.project.config_files":
                  f"{target.value['state_directory']}/generations/{generation}/compose.generation.json"}

        class Runner:
            def run(self, command, **kwargs):
                if command[0] == "cat":
                    return subprocess.CompletedProcess(command, 1, "", "")
                if command[:2] == ["docker", "inspect"]:
                    return subprocess.CompletedProcess(command, 0, json.dumps(labels), "")
                if command[:3] == ["docker", "volume", "ls"]:
                    return subprocess.CompletedProcess(command, 0, volume + "\nstale\n", "")
                if command[:3] == ["docker", "network", "ls"]:
                    return subprocess.CompletedProcess(command, 0, network + "\nstale-network\n", "")
                raise AssertionError(command)

        current = {"generation": "g20260903-baseline", "volumes": {},
                   "containers": [{"ID": "sidecar", "State": "running"}]}
        with mock.patch(
            "operations.stack._cleanup_workspaces", return_value=[],
        ) as workspaces, mock.patch(
            "operations.stack._cleanup_captures",
            return_value={"protected_captures": [], "delete_captures": []},
        ):
            inventory = _cleanup_inventory(target, Runner(), current)
        self.assertEqual(inventory["delete_volumes"], ["stale"])
        self.assertEqual(inventory["delete_networks"], ["stale-network"])
        self.assertIn(generation, workspaces.call_args.args[2])

    def test_historical_archive_retirement_distinguishes_gateway_only_from_data_generations(self) -> None:
        target = load_target("staging", TARGETS)
        active, previous, legacy = "g20261112-active", "g20261111-previous", "g20260903-gateway"
        prefix = target.value["state_directory"] + "/generations/"
        for service, state, generation, expected in (
            ("gateway", "running", legacy, {active, previous}),
            (target.value["services"]["mcp"], "running", legacy, {active, previous, legacy}),
            (target.value["services"]["odoo"], "exited", legacy, {active, previous, legacy}),
            ("unknown-running-service", "running", legacy, {active, previous, legacy}),
            ("gateway", "running", active, {active, previous}),
        ):
            class Runner:
                def run(self, command, **kwargs):
                    if command[0] == "cat":
                        value = {"generation": active, "previous": {"generation": previous}}
                    elif command[:2] == ["test", "-f"] and command[2].endswith("/admission.json"):
                        # Not admitted: staging still keeps its rollback generation.
                        return subprocess.CompletedProcess(command, 1, "", "")
                    elif command[:2] == ["docker", "inspect"]:
                        value = {"com.docker.compose.project.config_files": prefix + generation + "/compose.generation.json"}
                    else:
                        return subprocess.CompletedProcess(command, 0, "", "")
                    return subprocess.CompletedProcess(command, 0, json.dumps(value), "")
            current = {"generation": active, "volumes": {}, "containers": [{"ID": "retained", "State": state, "Service": service}]}
            with self.subTest(service=service, state=state, generation=generation), \
                    mock.patch("operations.stack._cleanup_workspaces", return_value=[]), \
                    mock.patch("operations.stack._cleanup_captures", return_value={}):
                inventory = _cleanup_inventory(target, Runner(), current)
                self.assertEqual(set(inventory["historical_capture_protected_generations"]), expected)
                # Gateway provenance/config remains protected by ordinary cleanup.
                self.assertIn(generation, inventory["protected_generations"])

    def test_recovery_evidence_may_use_its_own_storage_subdirectory(self) -> None:
        from operations.stack import _recovery_proof_root
        target = load_target("production", TARGETS.parent / "targets-host")
        root = Path("/var/lib/usl-odoo/recovery-proofs")
        self.assertEqual(_recovery_proof_root(target, root, "proof-20260905-test"),
                         str(root / "proof-20260905-test"))
        for forbidden in ("/var/lib/usl-odoo", "/var/lib", target.value["state_directory"],
                          target.value["paths"]["sign_secrets"]["path"]):
            with self.subTest(path=forbidden), self.assertRaises(RuntimeError):
                _recovery_proof_root(target, Path(forbidden), "proof-20260905-test")

    def test_workspace_cleanup_preserves_foreign_physical_bindings(self) -> None:
        from operations.stack import _validated_cleanup_resources
        target = load_target("staging", TARGETS)
        workspace = target.value["state_directory"] + "/generations/g20260903-stale/work"
        inventory = {"delete_volumes": [], "delete_networks": [], "protected_volumes": [],
                     "protected_networks": [], "delete_workspaces": [workspace]}
        for bound in (True, False):
            class Runner:
                def run(self, command, **kwargs):
                    if command[:2] == ["docker", "info"]: value = "/var/lib/docker"
                    elif command[0] == "find": value = "d\n"
                    elif command[0] == "readlink": value = "\n".join(command[3:]) + "\n"
                    elif command[0] == "findmnt": value = json.dumps({"filesystems": [{"target": "/", "fsroot": "/", "maj:min": "8:1", "fstype": "ext4"}]})
                    elif command[:3] == ["docker", "ps", "--all"]: value = "a" * 12
                    elif command[:2] == ["docker", "inspect"]: value = json.dumps([{"Source": workspace if bound else "/unrelated"}])
                    else: value = ""
                    return subprocess.CompletedProcess(command, 0, value, "")
            with self.subTest(bound=bound):
                if bound:
                    with self.assertRaisesRegex(OperationsError, "bound by"):
                        _validated_cleanup_resources(target, Runner(), inventory)
                else:
                    self.assertEqual(_validated_cleanup_resources(target, Runner(), inventory), ([], [], []))

    def test_cleanup_workspace_inventory_rejects_symlinks_and_keeps_runs(self) -> None:
        target = load_target("staging", TARGETS)

        class WorkspaceRunner:
            def __init__(self, generation_kind="d"):
                self.generation_kind = generation_kind

            def run(self, command, *, check=True):
                if command[:2] == ["test", "-L"]:
                    return subprocess.CompletedProcess(command, 1, "", "")
                if command[2:6] == ["-mindepth", "0", "-maxdepth", "0"]:
                    return subprocess.CompletedProcess(command, 0, "d\n", "")
                if command[2:6] == ["-mindepth", "1", "-maxdepth", "1"]:
                    return subprocess.CompletedProcess(
                        command, 0,
                        f"g20260904-active\td\ng20260903-stale\t{self.generation_kind}\n", "",
                    )
                if command[2:6] == ["-mindepth", "2", "-maxdepth", "2"]:
                    return subprocess.CompletedProcess(
                        command, 0,
                        "g20260904-active/work\td\ng20260903-stale/work\td\n", "",
                    )
                raise AssertionError(command)

        workspaces = _cleanup_workspaces(
            target, WorkspaceRunner(), {"g20260904-active"},
        )
        self.assertEqual(
            workspaces,
            [target.value["state_directory"] + "/generations/g20260903-stale/work"],
        )
        with self.assertRaises(RuntimeError):
            _cleanup_workspaces(target, WorkspaceRunner("l"), set())

    def _capture_state_root(self, target, entries: dict, files: dict):
        """Build a fake host runner over one state directory tree.

        ``entries`` maps ``relative path -> find %y kind``; ``files`` maps
        ``relative path -> text``.  Deleted paths are recorded in ``removed``.
        """
        import fnmatch

        root = target.value["state_directory"]

        class CaptureRunner:
            def __init__(self):
                self.removed = []

            def run(self, command, *, check=True, **_kwargs):
                if command[0] == "readlink":
                    return subprocess.CompletedProcess(command, 0, "\n".join(command[3:]) + "\n", "")
                if command[0] == "findmnt":
                    return subprocess.CompletedProcess(command, 0, json.dumps({"filesystems": [{"target": "/", "fsroot": "/", "maj:min": "8:1", "fstype": "ext4"}]}), "")
                if command[:3] == ["docker", "ps", "--all"] or command[:3] == ["docker", "volume", "ls"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[:2] == ["test", "-L"]:
                    return subprocess.CompletedProcess(command, 1, "", "")
                if command[:3] == ["test", "!", "-e"]:
                    relative = command[3].removeprefix(root + "/")
                    exists = command[3] == root or relative in entries
                    return subprocess.CompletedProcess(command, 1 if exists else 0, "", "")
                if command[0] == "cat":
                    relative = command[1].removeprefix(root + "/")
                    if relative in files:
                        return subprocess.CompletedProcess(command, 0, files[relative], "")
                    return subprocess.CompletedProcess(command, 1, "", "not found")
                if command[0] == "find":
                    base = command[1]
                    relative_base = base.removeprefix(root + "/")
                    if command[2:6] == ["-mindepth", "0", "-maxdepth", "0"]:
                        kind = entries.get(relative_base)
                        if kind is None:
                            return subprocess.CompletedProcess(command, 1, "", "missing")
                        return subprocess.CompletedProcess(command, 0, kind + "\n", "")
                    if command[2:6] == ["-mindepth", "1", "-maxdepth", "1"]:
                        if base != root and relative_base not in entries:
                            return subprocess.CompletedProcess(command, 1, "", "missing")
                        prefix = "" if base == root else relative_base + "/"
                        pattern = command[7] if command[6] == "-name" else "*"
                        lines = [
                            f"{item.removeprefix(prefix)}\t{kind}"
                            for item, kind in sorted(entries.items())
                            if item.startswith(prefix)
                            and "/" not in item.removeprefix(prefix)
                            and fnmatch.fnmatch(item.removeprefix(prefix), pattern)
                        ]
                        return subprocess.CompletedProcess(command, 0, "".join(f"{line}\n" for line in lines), "")
                if command[:3] == ["rm", "-rf", "--"]:
                    self.removed.append(command[3])
                    return subprocess.CompletedProcess(command, 0, "", "")
                raise AssertionError(command)

        return CaptureRunner()

    def _capture_files(self, target, run_id: str, *, created_at: str, status: str = "qualified") -> dict:
        identity = {"files": 1, "bytes": 1, "sha256": "f" * 64}
        value = manifest(identity, identity)
        value.update({"run_id": run_id, "target": target.name, "created_at": created_at})
        state = {
            "schema": cohort.STATE_SCHEMA,
            "cohort_schema": cohort.SCHEMA,
            "run_id": run_id,
            "target": target.name,
            "durable_snapshot_id": "1" * 64,
            "cache_snapshot_id": "2" * 64,
            "qualified_from_snapshot_id": "3" * 64,
            "status": status,
        }
        return {
            f"{run_id}/manifest.json": json.dumps(value),
            f"{run_id}/state.json": json.dumps(state),
        }

    def _attempt_claim(self, attempt: str, generation: str) -> str:
        operation = {
            "target": "production",
            "attempt": attempt,
            "source": "production",
            "candidate_release": "a" * 64,
            "snapshot": "b" * 64,
            "generation": generation,
            "gitops_commit": None,
            "upgrade_plan_sha256": "c" * 64,
            "prepare_receipt_sha256": "d" * 64,
            "maintenance_receipt_sha256": "e" * 64,
            "operation_kind": "production-upgrade",
            "source_receipt_sha256": "f" * 64,
            "baseline_runtime_sha256": "1" * 64,
        }
        claim = {
            "schema": "usl-release-attempt/v3",
            **operation,
            "baseline_generation": "gbaseline",
            "operation_bundle_sha256": hashlib.sha256(
                json.dumps(operation, sort_keys=True, separators=(",", ":")).encode(),
            ).hexdigest(),
            "claimed_at": "2026-09-04T12:00:00Z",
            "status": "claimed",
        }
        claim["sha256"] = hashlib.sha256(
            json.dumps(claim, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest()
        return json.dumps(claim)

    def test_production_deletes_qualified_release_captures_but_keeps_unfinished_attempts(self) -> None:
        target = load_target("production", TARGETS)
        active, previous, old, orphan, running, pending = (
            "intent-" + digit * 48 for digit in "123456"
        )
        entries = {
            "generations": "d", "attempts": "d", "backup-runs": "d", "runs": "d",
            "active.json": "f", "operation.lock": "d",
            "proof-daily-0123456789abcdef": "d",
            f".release-pre-{active}.partial": "d",
            f"attempts/{active}/claim.json": "f",
            f"attempts/{previous}/claim.json": "f",
            f"attempts/{old}/claim.json": "f",
            f"attempts/{running}/claim.json": "f",
            "runs/release-" + "a" * 64 + ".json": "f",
            "runs/release-" + "b" * 64 + ".json": "f",
            f"runs/release-pre-{active}.jsonl": "f",
        }
        files = {
            f"attempts/{active}/claim.json": self._attempt_claim(active, "gactive"),
            f"attempts/{previous}/claim.json": self._attempt_claim(previous, "gprevious"),
            f"attempts/{old}/claim.json": self._attempt_claim(old, "gold"),
            f"attempts/{running}/claim.json": self._attempt_claim(running, "gnext"),
            "runs/release-" + "a" * 64 + ".json": json.dumps(
                {"attempt": running, "status": "running"},
            ),
            "runs/release-" + "b" * 64 + ".json": json.dumps(
                {"attempt": old, "status": "admitted"},
            ),
        }
        captures = {
            f"release-pre-{active}": "2026-09-05T01:00:00Z",
            f"release-candidate-{active}": "2026-09-05T01:10:00Z",
            f"release-admitted-{active}": "2026-09-05T01:20:00Z",
            f"release-admitted-{previous}": "2026-09-04T01:20:00Z",
            f"release-pre-{old}": "2026-09-03T01:00:00Z",
            f"release-admitted-{old}": "2026-09-03T01:20:00Z",
            f"release-pre-{orphan}": "2026-09-02T01:00:00Z",
            f"release-pre-{running}": "2026-09-06T01:00:00Z",
        }
        for run_id, created_at in captures.items():
            entries[run_id] = "d"
            files.update(self._capture_files(target, run_id, created_at=created_at))
        entries[f"release-pre-{pending}"] = "d"
        files.update(self._capture_files(
            target, f"release-pre-{pending}", created_at="2026-09-01T01:00:00Z", status="uploaded",
        ))
        runner = self._capture_state_root(target, entries, files)

        result = _cleanup_captures(target, runner)

        # Qualified captures of the active and previous generations go too:
        # restore and rollback read the snapshots and generation volumes.
        self.assertEqual(
            result["delete_captures"],
            sorted([
                f"release-pre-{active}", f"release-candidate-{active}",
                f"release-admitted-{active}", f"release-admitted-{previous}",
                f"release-admitted-{old}", f"release-pre-{old}", f"release-pre-{orphan}",
            ]),
        )
        # A running attempt and an unqualified capture may still resume.
        # The proof capture has no qualified state either.
        self.assertEqual(
            result["protected_captures"],
            sorted([
                f"release-pre-{running}", f"release-pre-{pending}",
                "proof-daily-0123456789abcdef",
            ]),
        )
        paths = _validated_cleanup_captures(target, runner, result)
        self.assertEqual(
            paths,
            [f"{target.value['state_directory']}/{run_id}" for run_id in result["delete_captures"]],
        )
        _delete_cleanup_resources(runner, [], [], [], [], paths)
        self.assertEqual(runner.removed, paths)

    def _prune(self, target, runner, keep: str):
        from operations.stack import _prune_superseded_captures
        return _prune_superseded_captures(target, runner, keep)

    def test_a_successful_production_backup_deletes_every_older_capture(self) -> None:
        target = load_target("production", TARGETS)
        attempt, running = ("intent-" + digit * 48 for digit in "12")
        newest, anchor, older, failed, newer = (
            "proof-daily-" + digit * 16 for digit in "abcde"
        )
        entries = {"generations": "d", "backup-runs": "d", "runs": "d", "operation.lock": "d",
                   "runs/release-" + "a" * 64 + ".json": "f"}
        files = {"runs/release-" + "a" * 64 + ".json": json.dumps({"attempt": running, "status": "running"})}
        captures = {
            newest: "2026-09-05T04:00:00Z",
            anchor: "2026-09-04T04:00:00Z",   # the last passed proof: its snapshots, not this copy, anchor it
            older: "2026-09-03T04:00:00Z",
            newer: "2026-09-06T04:00:00Z",    # never older than the capture that just succeeded
            f"release-pre-{attempt}": "2026-09-02T04:00:00Z",
            f"release-pre-{running}": "2026-09-01T04:00:00Z",
        }
        for run_id, created_at in captures.items():
            entries[run_id] = "d"
            files.update(self._capture_files(target, run_id, created_at=created_at))
        entries[failed] = "d"
        files.update(self._capture_files(target, failed, created_at="2026-09-02T04:00:00Z", status="uploaded"))
        runner = self._capture_state_root(target, entries, files)
        root = target.value["state_directory"]
        with mock.patch("operations.stack._usable_recovery_anchor", return_value={"run_id": anchor}):
            result = self._prune(target, runner, newest)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(
            sorted(runner.removed),
            sorted(f"{root}/{name}" for name in (anchor, older, failed, f"release-pre-{attempt}")),
        )
        # Kept: the new capture, a newer one, an unfinished release attempt, and
        # everything that is not a capture. The older failed capture goes.
        self.assertIn(f"{root}/{failed}", runner.removed)
        for kept in (newest, newer, f"release-pre-{running}", "backup-runs", "generations"):
            self.assertNotIn(f"{root}/{kept}", runner.removed)

    def test_a_successful_staging_backup_deletes_every_older_capture(self) -> None:
        target = load_target("staging", TARGETS)
        newest, older, oldest, unqualified = ("intent-" + digit * 48 for digit in "abcd")
        entries = {"generations": "d", "runs": "d", "backup-runs": "d"}
        files = {}
        for run_id, created_at in {
            newest: "2026-09-05T04:00:00Z", older: "2026-09-04T04:00:00Z", oldest: "2026-09-03T04:00:00Z",
        }.items():
            entries[run_id] = "d"
            files.update(self._capture_files(target, run_id, created_at=created_at))
        entries[unqualified] = "d"
        files.update(self._capture_files(target, unqualified, created_at="2026-09-01T04:00:00Z", status="uploaded"))
        runner = self._capture_state_root(target, entries, files)
        self._prune(target, runner, newest)
        root = target.value["state_directory"]
        self.assertEqual(
            sorted(runner.removed), sorted([f"{root}/{older}", f"{root}/{oldest}", f"{root}/{unqualified}"]),
        )

    def test_nothing_is_deleted_when_the_new_capture_did_not_qualify(self) -> None:
        target = load_target("staging", TARGETS)
        failed, older = ("intent-" + digit * 48 for digit in "ab")
        entries = {"generations": "d", "runs": "d", "backup-runs": "d", failed: "d", older: "d"}
        files = self._capture_files(target, older, created_at="2026-09-04T04:00:00Z")
        files.update(self._capture_files(target, failed, created_at="2026-09-05T04:00:00Z", status="uploaded"))
        runner = self._capture_state_root(target, entries, files)
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            result = self._prune(target, runner, failed)
        self.assertEqual((result["status"], runner.removed), ("skipped", []))
        self.assertIn("not qualified", errors.getvalue())

    def test_an_unfinished_release_attempts_failed_capture_is_kept(self) -> None:
        target = load_target("staging", TARGETS)
        newest, resumable, finished = ("intent-" + digit * 48 for digit in "abc")
        run_state = "runs/release-" + "a" * 64 + ".json"
        entries = {"generations": "d", "runs": "d", "backup-runs": "d", run_state: "f",
                   newest: "d", resumable: "d", finished: "d"}
        files = {run_state: json.dumps({"attempt": resumable, "status": "running"})}
        files.update(self._capture_files(target, newest, created_at="2026-09-05T04:00:00Z"))
        for run_id in (resumable, finished):
            files.update(self._capture_files(target, run_id, created_at="2026-09-04T04:00:00Z", status="uploaded"))
        runner = self._capture_state_root(target, entries, files)
        self._prune(target, runner, newest)
        self.assertEqual(runner.removed, [f"{target.value['state_directory']}/{finished}"])

    def test_pruning_refuses_names_outside_the_managed_captures(self) -> None:
        from operations.stack import _validated_cleanup_captures
        target = load_target("staging", TARGETS)
        runner = self._capture_state_root(target, {"generations": "d"}, {})
        for name in ("../escape", "generations", "backup-runs", "/etc"):
            with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, "identity is invalid"):
                _validated_cleanup_captures(target, runner, {"delete_captures": [name]}, keep_anchor_capture=False)
        self.assertEqual(runner.removed, [])

    def test_cleanup_apply_still_refuses_an_unqualified_capture(self) -> None:
        from operations.stack import _validated_cleanup_captures
        target = load_target("staging", TARGETS)
        failed = "intent-" + "a" * 48
        runner = self._capture_state_root(
            target, {failed: "d"}, self._capture_files(target, failed, created_at="2026-09-04T04:00:00Z", status="uploaded"),
        )
        with self.assertRaisesRegex(RuntimeError, "not qualified"):
            _validated_cleanup_captures(target, runner, {"delete_captures": [failed]})

    def test_the_default_deletion_path_still_protects_the_anchor_capture(self) -> None:
        from operations.stack import _validated_cleanup_captures
        target = load_target("production", TARGETS)
        anchor = "proof-daily-" + "a" * 16
        entries = {anchor: "d"}
        runner = self._capture_state_root(target, entries, self._capture_files(target, anchor, created_at="2026-09-04T04:00:00Z"))
        with mock.patch("operations.stack._usable_recovery_anchor", return_value={"run_id": anchor}):
            with self.assertRaisesRegex(RuntimeError, "last full usable recovery anchor"):
                _validated_cleanup_captures(target, runner, {"delete_captures": [anchor]})

    def test_capture_retention_keeps_newest_staging_captures(self) -> None:
        target = load_target("staging", TARGETS)
        first, second, third, unqualified, resumable = (
            "intent-" + digit * 48 for digit in "abcde"
        )
        entries = {
            "generations": "d", "runs": "d", "backup-runs": "d",
            "runs/release-" + "a" * 64 + ".json": "f",
        }
        files = {
            "runs/release-" + "a" * 64 + ".json": json.dumps(
                {"attempt": resumable, "status": "failed"},
            ),
        }
        for run_id, created_at in (
            (first, "2026-09-01T01:00:00Z"),
            (second, "2026-09-02T01:00:00Z"),
            (third, "2026-09-03T01:00:00Z"),
            (resumable, "2026-08-30T01:00:00Z"),
        ):
            entries[run_id] = "d"
            files.update(self._capture_files(target, run_id, created_at=created_at))
        entries[unqualified] = "d"
        files[f"{unqualified}/manifest.json"] = "{}"
        runner = self._capture_state_root(target, entries, files)

        result = _cleanup_captures(target, runner)

        self.assertEqual(result["delete_captures"], sorted([first, second]))
        self.assertEqual(
            result["protected_captures"], sorted([third, unqualified, resumable]),
        )

    def _proof_state_root(self, target):
        """Four qualified daily proofs, one still uploading, one unmanaged name."""
        proofs = {
            f"proof-daily-{digit * 16}": f"2026-09-0{day}T03:40:00Z"
            for day, digit in enumerate("abcd", start=1)
        }
        entries = {"generations": "d", "attempts": "d", "backup-runs": "d", "proof-daily-0123": "d"}
        files = {}
        for run_id, created_at in proofs.items():
            entries[run_id] = "d"
            files.update(self._capture_files(target, run_id, created_at=created_at))
        uploading = "proof-daily-" + "e" * 16
        entries[uploading] = "d"
        files.update(self._capture_files(
            target, uploading, created_at="2026-08-30T03:40:00Z", status="uploaded",
        ))
        return self._capture_state_root(target, entries, files), sorted(proofs), uploading

    def test_capture_retention_keeps_the_newest_and_the_anchor_proof_capture(self) -> None:
        target = load_target("production", TARGETS)
        runner, proofs, uploading = self._proof_state_root(target)

        with mock.patch("operations.stack._usable_recovery_anchor", return_value={"run_id": proofs[1]}):
            result = _cleanup_captures(target, runner)

        deleted = [proofs[0], proofs[2]]
        self.assertEqual(result["delete_captures"], deleted)
        self.assertEqual(result["protected_captures"], sorted([proofs[1], proofs[3], uploading]))
        with mock.patch("operations.stack._usable_recovery_anchor", return_value={"run_id": proofs[1]}):
            paths = _validated_cleanup_captures(target, runner, result)
        self.assertEqual(
            paths, [f"{target.value['state_directory']}/{run_id}" for run_id in deleted],
        )

    def test_missing_anchor_holds_every_proof_capture_and_never_raises(self) -> None:
        from operations.stack import RecoveryAnchorUnavailable
        target = load_target("production", TARGETS)
        runner, proofs, uploading = self._proof_state_root(target)
        missing = RecoveryAnchorUnavailable("no anchor yet")
        with mock.patch("operations.stack._usable_recovery_anchor", side_effect=missing):
            result = _cleanup_captures(target, runner)
        self.assertEqual(result["delete_captures"], [])
        self.assertEqual(result["protected_captures"], sorted([*proofs, uploading]))

    def test_staging_capture_retention_ignores_proof_names(self) -> None:
        target = load_target("staging", TARGETS)
        runner, _proofs, _uploading = self._proof_state_root(target)
        self.assertEqual(
            _cleanup_captures(target, runner),
            {"protected_captures": [], "delete_captures": []},
        )

    def test_passed_proof_deletes_old_proof_captures_and_never_raises(self) -> None:
        target = load_target("production", TARGETS)
        runner, proofs, _uploading = self._proof_state_root(target)
        with mock.patch.object(type(target), "runner", return_value=runner), \
                mock.patch("operations.stack.runtime_lock", return_value=contextlib.nullcontext()), \
                mock.patch("operations.stack._usable_recovery_anchor", return_value={"run_id": proofs[-1]}):
            result = _retain_recovery_proof_captures(target)
        self.assertEqual(result, {"status": "applied", "deleted_captures": proofs[:3]})
        self.assertEqual(
            runner.removed, [f"{target.value['state_directory']}/{run_id}" for run_id in proofs[:3]],
        )

        runner, _proofs, _uploading = self._proof_state_root(target)
        busy = RuntimeError("another operation already owns production")
        with mock.patch.object(type(target), "runner", return_value=runner), \
                mock.patch("operations.stack.runtime_lock", side_effect=busy), \
                contextlib.redirect_stderr(io.StringIO()):
            result = _retain_recovery_proof_captures(target)
        self.assertEqual(result, {"status": "skipped", "deleted_captures": []})
        self.assertEqual(runner.removed, [])

    def test_capture_retention_ignores_unmanaged_entries_and_rejects_symlinks(self) -> None:
        target = load_target("production", TARGETS)
        attempt = "intent-" + "a" * 48
        entries = {"generations": "d", "attempts": "d", "intent-" + "b" * 48: "d", "release-pre-x": "d"}
        files = {}
        runner = self._capture_state_root(target, entries, files)
        self.assertEqual(
            _cleanup_captures(target, runner),
            {"protected_captures": [], "delete_captures": []},
        )
        entries[f"release-pre-{attempt}"] = "l"
        with self.assertRaisesRegex(RuntimeError, "not a directory"):
            _cleanup_captures(target, runner)
        entries[f"release-pre-{attempt}"] = "d"
        entries["runs"] = "d"
        entries["runs/release-" + "c" * 64 + ".json"] = "f"
        files["runs/release-" + "c" * 64 + ".json"] = "not json"
        files.update(self._capture_files(target, f"release-pre-{attempt}", created_at="2026-09-01T00:00:00Z"))
        with self.assertRaisesRegex(RuntimeError, "release run state is invalid"):
            _cleanup_captures(target, runner)

    def test_cleanup_can_inventory_admitted_sleeping_target_without_an_anchor(self) -> None:
        from operations.stack import _inspect_runtime_or_admitted
        target = load_target("staging", TARGETS)
        active = {"generation": "gactive", "volumes": {"odoo_postgres": "owned-database"}}
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, "", "")
        missing = OperationsError(f"expected one {target.project}/{target.value['compose']['anchor_service']} container, found 0")
        definitions = {"odoo_postgres": {"name": "owned-database", "class": "transient", "tier": "database"}}
        owned = {"Name": "owned-database", "Labels": {
            "com.unstaticlabs.runtime.project": target.project,
            "com.unstaticlabs.runtime.target": target.name,
            "com.unstaticlabs.runtime.generation": "gactive",
            "com.unstaticlabs.runtime.role": "odoo_postgres",
        }}
        with mock.patch("operations.stack.inspect_runtime", side_effect=missing), \
                mock.patch("operations.stack.read_active_state", return_value=active), \
                mock.patch("operations.stack.read_active_release", return_value={"schema": "usl-release/v3"}), \
                mock.patch("operations.stack.effective_volumes", return_value=(definitions, "gactive")), \
                mock.patch("operations.stack._volume_inspect", return_value=owned), \
                mock.patch("operations.stack._observed_admission_receipt", return_value={"status": "verified"}):
            result = _inspect_runtime_or_admitted(target, runner)
            self.assertEqual(result["volumes"], definitions)
            self.assertEqual(result["generation"], "gactive")
            self.assertEqual(result["containers"], [])
            recorded = {"project": target.project, "working_directory": "/retained/admitted-context"}
            with mock.patch("operations.stack._generation_base_compose_identity", return_value=recorded) as provenance:
                started = _inspect_runtime_or_admitted(target, runner, for_start=True)
            self.assertEqual(started["compose"], recorded)
            provenance.assert_called_once_with(target, runner, active, {}, {"schema": "usl-release/v3"})
            with mock.patch("operations.stack._generation_base_compose_identity", side_effect=OperationsError("retained provenance invalid")):
                with self.assertRaisesRegex(OperationsError, "retained provenance invalid"):
                    _inspect_runtime_or_admitted(target, runner, for_start=True)
            owned["Labels"]["com.unstaticlabs.runtime.project"] = "foreign"
            with self.assertRaisesRegex(OperationsError, "ownership"):
                _inspect_runtime_or_admitted(target, runner)
        with mock.patch("operations.stack.inspect_runtime", side_effect=OperationsError("corrupt admitted identity")):
            with self.assertRaisesRegex(OperationsError, "corrupt admitted identity"):
                _inspect_runtime_or_admitted(target, runner)

    def test_warm_retained_inventory_keeps_the_existing_fast_path(self) -> None:
        from operations.stack import _inspect_runtime_or_admitted
        target = load_target("staging", TARGETS)
        current = {"compose": {"working_directory": "/already-observed"}, "active_state": {}}
        with mock.patch("operations.stack.inspect_runtime", return_value=current), \
                mock.patch("operations.stack._generation_base_compose_identity") as provenance:
            self.assertIs(_inspect_runtime_or_admitted(target, mock.Mock(), for_start=True), current)
        provenance.assert_not_called()

    def test_cleanup_missing_anchor_never_bypasses_production_or_missing_admission(self) -> None:
        from operations.stack import _inspect_runtime_or_admitted
        for name in ("production", "staging"):
            target = load_target(name, TARGETS)
            missing = OperationsError(f"expected one {target.project}/{target.value['compose']['anchor_service']} container, found 0")
            with mock.patch("operations.stack.inspect_runtime", side_effect=missing), \
                    mock.patch("operations.stack.read_active_state", return_value=None):
                with self.subTest(target=name), self.assertRaises(OperationsError):
                    _inspect_runtime_or_admitted(target, mock.Mock())

    def test_legacy_capture_retirement_requires_exact_qualified_replacement(self) -> None:
        from operations.stack import _legacy_capture_retirement
        target = load_target("production", TARGETS)
        old, replacement = "manual-old-capture", "proof-daily-" + "a" * 16
        entries = {old: "d", replacement: "d"}
        files = self._capture_files(target, old, created_at="2026-09-01T00:00:00Z")
        files.update(self._capture_files(target, replacement, created_at="2026-11-12T00:00:00Z"))
        runner = self._capture_state_root(target, entries, files)
        result = _legacy_capture_retirement(target, runner, old, replacement, set())
        self.assertEqual(result["capture"], old)
        self.assertEqual(result["replacement"], replacement)
        self.assertEqual(result["capture_identity"]["durable_snapshot_id"], "1" * 64)
        self.assertEqual(runner.removed, [])
        with self.assertRaisesRegex(RuntimeError, "protected release"):
            _legacy_capture_retirement(target, runner, old, replacement, {"a" * 40})
        for invalid in ("../generations", "generations", replacement):
            with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                _legacy_capture_retirement(target, runner, invalid, replacement, set())
        files.update(self._capture_files(target, replacement, created_at="2026-11-12T00:00:00Z", status="uploaded"))
        with self.assertRaisesRegex(RuntimeError, "replacement.*qualified"):
            _legacy_capture_retirement(target, runner, old, replacement, set())
        files.update(self._capture_files(target, replacement, created_at="2026-08-12T00:00:00Z"))
        with self.assertRaisesRegex(RuntimeError, "newer"):
            _legacy_capture_retirement(target, runner, old, replacement, set())
        entries[old] = "l"
        with self.assertRaisesRegex(RuntimeError, "directory"):
            _legacy_capture_retirement(target, runner, old, replacement, set())

    @unittest.skipUnless(__import__("sys").platform == "linux", "runtime cleanup uses GNU find on the Linux host")
    def test_legacy_retirement_real_files_preserves_backup_and_recovery_anchor(self) -> None:
        import shutil
        from operations.runtime import CommandRunner, Target
        from operations.stack import _retire_legacy_capture
        configured = load_target("production", TARGETS)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            value = {**configured.value, "state_directory": str(root)}
            target = Target(configured.path, value)
            runner = CommandRunner(filesystem_scope="namespace")
            old, replacement = "manual-synthetic-legacy", "proof-daily-" + "a" * 16
            for name, date in ((old, "2026-09-01T00:00:00Z"), (replacement, "2026-11-12T00:00:00Z")):
                for relative, content in self._capture_files(target, name, created_at=date).items():
                    path = root / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(content)
                (root / name / "payload").write_bytes(b"synthetic recovery data" * 10000)
            archive = Path(temporary) / "offsite-fixture"
            shutil.copytree(root / replacement, archive)
            def restore_and_check(destination):
                shutil.copytree(archive, destination / "capture")
                self.assertEqual((destination / "capture/payload").read_bytes(), b"synthetic recovery data" * 10000)
            restore_and_check(Path(temporary) / "restore-before")
            arguments = argparse.Namespace(action="retire-apply", capture=old, replacement=replacement,
                                           owner="synthetic QA", reason="replaced recovery workspace", confirm=target.name)
            def retire():
                with mock.patch("operations.stack.runtime_lock", return_value=contextlib.nullcontext()), \
                        mock.patch("operations.stack.inspect_runtime", return_value={}), \
                        mock.patch("operations.stack._cleanup_inventory", return_value={"protected_generations": []}), \
                        mock.patch("operations.stack._assert_capture_not_bound"):
                    return _retire_legacy_capture(arguments, target, runner)
            before = sum(path.stat().st_size for path in (root / old).rglob("*") if path.is_file())
            self.assertGreater(before, 200000)
            # A durable receipt write failure must leave the only payload intact.
            with mock.patch("operations.stack._write_recovery_proof_evidence", side_effect=OperationsError("disk full")):
                with self.assertRaisesRegex(OperationsError, "disk full"):
                    retire()
            self.assertTrue((root / old / "payload").is_file())
            result = retire()
            self.assertEqual(result["status"], "retired")
            self.assertGreater(result["payload_allocated_bytes"], 200000)
            self.assertEqual(result["payload_remaining_bytes"], 0)
            self.assertFalse((root / old).exists())
            self.assertTrue((root / replacement / "payload").is_file())
            receipt = json.loads((root / "retired-captures" / (old + ".json")).read_text())
            self.assertEqual(receipt["status"], "retired")
            self.assertEqual(receipt["capture_identity"]["durable_snapshot_id"], "1" * 64)
            restore_and_check(Path(temporary) / "restore-after")

    @unittest.skipUnless(__import__("sys").platform == "linux", "runtime cleanup uses GNU find on the Linux host")
    def test_historical_archive_relocation_preserves_bytes_without_modern_keys(self) -> None:
        import shutil
        from operations import historical_capture as historical
        from operations.runtime import CommandRunner, Target
        from operations.stack import _digested_document, _qualified_capture, _retire_legacy_capture
        configured = load_target("production", TARGETS)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            target = Target(configured.path, {**configured.value, "state_directory": str(root)})
            name = "manual-synthetic-historical"
            for relative, raw in self._capture_files(target, name, created_at="2026-09-01T00:00:00Z").items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(raw)
            manifest_path = root / name / "manifest.json"
            value = json.loads(manifest_path.read_text())
            for role in ("mcp_secrets", "renderer_secrets", "paperless_personal_ai_keys"):
                value["resources"].pop(role, None)
            manifest_path.write_text(json.dumps(value))
            payload = b"synthetic historical bytes" * 10000
            (root / name / "payload").write_bytes(payload)
            self.assertIsNone(_qualified_capture(target, CommandRunner(filesystem_scope="namespace"), name))
            tree = cohort.tree_identity(root / name)
            backup_path = Path(temporary) / "offsite-fixture"
            shutil.copytree(root / name, backup_path)
            shutil.copytree(backup_path, Path(temporary) / "readback/capture")
            restored = cohort.tree_identity(Path(temporary) / "readback/capture")
            self.assertEqual(tree, restored)
            archive = _digested_document({
                "schema": historical.SCHEMA, "target": target.name, "capture": name,
                "repository": target.value["backup"]["durable_repository"],
                "snapshot_id": "3" * 64, "tag": historical.TAG, "archive_path": "/historical-capture",
                "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
                "source_tree": tree, "restored_tree": restored, "status": "verified",
                "source_metadata_sha256": historical.metadata_identity(root / name),
                "restored_metadata_sha256": historical.metadata_identity(root / name),
                "verified_at": "2026-11-12T21:00:00Z",
            })
            receipt = root / "historical-archives" / (name + ".json")
            receipt.parent.mkdir()
            receipt.write_text(json.dumps(archive))
            arguments = argparse.Namespace(action="retire-apply", capture=name, replacement=None,
                                           historical_archive_receipt=receipt, owner="synthetic QA",
                                           reason="exact historical relocation", confirm=target.name, targets=TARGETS)
            class FixtureRunner(CommandRunner):
                def run(self, command, **kwargs):
                    if command[:2] == ["docker", "run"]:
                        # Actual file hashing uses the same native hash inside
                        # the production tool; no nested Docker is needed here.
                        return subprocess.CompletedProcess(command, 0, json.dumps({
                            "tree": cohort.tree_identity(root / name),
                            "metadata_sha256": historical.metadata_identity(root / name),
                        }), "")
                    return super().run(command, **kwargs)
            release = {"components": {"backup-tool": {"digest_reference": "synthetic-tool"}}}
            with mock.patch("operations.stack.runtime_lock", return_value=contextlib.nullcontext()), \
                    mock.patch("operations.stack._inspect_runtime_or_admitted", return_value={}), \
                    mock.patch("operations.stack._cleanup_inventory", return_value={"protected_generations": []}), \
                    mock.patch("operations.stack._assert_capture_not_bound"), \
                    mock.patch("operations.stack._release", return_value=(release, "", "")), \
                    mock.patch("operations.stack._assert_historical_archive_remote"):
                original_stat = (root / name / "payload").stat()
                (root / name / "payload").write_bytes(b"changed")
                with self.assertRaisesRegex(historical.HistoricalCaptureError, "exact payload"):
                    _retire_legacy_capture(arguments, target, FixtureRunner(filesystem_scope="namespace"))
                self.assertTrue((root / name).exists())
                (root / name / "payload").write_bytes(payload)
                os.utime(root / name / "payload", ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
                with mock.patch("operations.stack._assert_historical_archive_remote", side_effect=OperationsError("archive unavailable")):
                    with self.assertRaisesRegex(OperationsError, "archive unavailable"):
                        _retire_legacy_capture(arguments, target, FixtureRunner(filesystem_scope="namespace"))
                self.assertTrue((root / name / "payload").exists())
                result = _retire_legacy_capture(arguments, target, FixtureRunner(filesystem_scope="namespace"))
            self.assertFalse(result["modern_recovery_certified"])
            self.assertFalse((root / name).exists())
            self.assertTrue(receipt.exists())
            shutil.copytree(backup_path, Path(temporary) / "restore-after/capture")
            self.assertEqual(cohort.tree_identity(Path(temporary) / "restore-after/capture"), tree)

    def test_legacy_retirement_rejects_mount_targets_and_sources(self) -> None:
        from operations.stack import _assert_capture_unmounted
        path = "/runtime/manual-example"
        canonical_patch = mock.patch("operations.stack._canonical_filesystem_paths", side_effect=lambda runner, paths: paths)
        canonical_patch.start(); self.addCleanup(canonical_patch.stop)
        base = {"target": "/", "fsroot": "/", "fstype": "ext4", "maj:min": "8:1"}
        for mounted in (path, path + "/durable/database"):
            for field in ("target", "fsroot"):
                runner = mock.Mock()
                mount = {"target": "/elsewhere/readback", "fsroot": "/unrelated", "fstype": "ext4", "maj:min": "8:1", field: mounted}
                runner.run.return_value.stdout = json.dumps({"filesystems": [{**base, "children": [mount]}]})
                with self.subTest(mounted=mounted, field=field), self.assertRaisesRegex(OperationsError, "mounted filesystem"):
                    _assert_capture_unmounted(runner, path)
        runner.run.return_value.stdout = json.dumps({"filesystems": [base,
            {"target": "/elsewhere", "fsroot": "/runtime/manual-example-other", "fstype": "ext4", "maj:min": "8:1"},
            {"target": "/broad-management", "fsroot": "/runtime", "fstype": "ext4", "maj:min": "8:1"},
            {"target": "/other-device", "fsroot": path, "fstype": "ext4", "maj:min": "8:2"}]})
        _assert_capture_unmounted(runner, path)
        # Docker namespace mounts use opaque roots, not filesystem paths.
        runner.run.return_value.stdout = json.dumps({"filesystems": [base,
            {"target": "/run/docker/netns/synthetic", "fsroot": "net:[4026532860]", "maj:min": "0:4", "fstype": "nsfs"}]})
        _assert_capture_unmounted(runner, path)
        for filesystem in ("ext4", "unknown"):
            runner.run.return_value.stdout = json.dumps({"filesystems": [base,
                {"target": "/qa", "fsroot": "opaque-malformed", "maj:min": "8:2", "fstype": filesystem}]})
            with self.subTest(filesystem=filesystem), self.assertRaisesRegex(OperationsError, "inventory is invalid"):
                _assert_capture_unmounted(runner, path)
        runner.run.return_value.stdout = json.dumps({"filesystems": [base,
            {"target": path + "/namespace", "fsroot": "net:[4026532860]", "maj:min": "0:4", "fstype": "nsfs"}]})
        with self.assertRaisesRegex(OperationsError, "mounted filesystem"):
            _assert_capture_unmounted(runner, path)
        # A separate storage mount changes the filesystem-relative capture root.
        path = "/srv/storage/runtime/example"
        runner.run.return_value.stdout = json.dumps({"filesystems": [base,
            {"target": "/srv/storage", "fsroot": "/", "fstype": "ext4", "maj:min": "8:2"},
            {"target": "/qa", "fsroot": "/runtime/example/durable", "fstype": "ext4", "maj:min": "8:2"}]})
        with self.assertRaisesRegex(OperationsError, "mounted filesystem"):
            _assert_capture_unmounted(runner, path)
        runner.run.return_value.stdout = "{}"
        with self.assertRaisesRegex(OperationsError, "inventory is invalid"):
            _assert_capture_unmounted(runner, path)

    def test_legacy_retirement_preserves_explicit_container_bind_sources(self) -> None:
        from operations.stack import _assert_capture_not_bound
        path = "/runtime/manual-example"
        canonical_patch = mock.patch("operations.stack._canonical_filesystem_paths", side_effect=lambda runner, paths: paths)
        canonical_patch.start(); self.addCleanup(canonical_patch.stop)
        for source in (path, path + "/durable"):
            runner = mock.Mock()
            runner.run.side_effect = [
                subprocess.CompletedProcess([], 0, "a" * 12, ""),
                subprocess.CompletedProcess([], 0, json.dumps([{"Source": source}]), ""),
            ]
            with self.subTest(source=source), self.assertRaisesRegex(OperationsError, "bound by"):
                _assert_capture_not_bound(runner, path)
        runner.run.side_effect = [
            subprocess.CompletedProcess([], 0, "a" * 12, ""),
            subprocess.CompletedProcess([], 0, json.dumps([{"Source": "/"}]), ""),
            subprocess.CompletedProcess([], 0, "", ""),
        ]
        _assert_capture_not_bound(runner, path)

    def test_legacy_retirement_preserves_named_volume_devices_even_without_a_container(self) -> None:
        from operations.stack import _assert_capture_not_bound
        path = "/runtime/manual-example"
        canonical_patch = mock.patch("operations.stack._canonical_filesystem_paths", side_effect=lambda runner, paths: paths)
        canonical_patch.start(); self.addCleanup(canonical_patch.stop)
        for source in (path, path + "/durable"):
            runner = mock.Mock()
            runner.run.side_effect = [
                subprocess.CompletedProcess([], 0, "", ""),
                subprocess.CompletedProcess([], 0, "retained-volume\n", ""),
                subprocess.CompletedProcess([], 0, json.dumps({"Name": "retained-volume", "Mountpoint": "/docker/volumes/retained/_data", "Options": {"type": "none", "o": "bind,ro", "device": source}}), ""),
            ]
            with self.subTest(source=source), self.assertRaisesRegex(OperationsError, "named volume"):
                _assert_capture_not_bound(runner, path)
        runner.run.side_effect = [
            subprocess.CompletedProcess([], 0, "", ""),
            subprocess.CompletedProcess([], 0, "other-volume\n", ""),
            subprocess.CompletedProcess([], 0, json.dumps({"Name": "other-volume", "Options": {"device": path + "-other"}}), ""),
        ]
        _assert_capture_not_bound(runner, path)

    def test_remote_named_volume_exports_are_not_local_capture_references(self) -> None:
        from operations.stack import _assert_capture_not_bound
        path = "/runtime/manual-example"
        for filesystem in ("nfs", "nfs4", "cifs", "smb", "smb3"):
            runner = mock.Mock()
            runner.run.side_effect = [
                subprocess.CompletedProcess([], 0, "", ""),
                subprocess.CompletedProcess([], 0, "remote-volume\n", ""),
                subprocess.CompletedProcess([], 0, json.dumps({"Options": {"type": filesystem, "device": path, "o": "addr=192.0.2.1"}}), ""),
            ]
            with self.subTest(filesystem=filesystem), mock.patch("operations.stack._canonical_filesystem_paths", side_effect=lambda runner, paths: paths):
                _assert_capture_not_bound(runner, path)

    def test_remote_filesystem_type_does_not_hide_explicit_bind_devices(self) -> None:
        from operations.stack import _assert_capture_not_bound
        path = "/runtime/manual-example"
        for filesystem, option in (("nfs", "bind"), ("cifs", "rbind")):
            runner = mock.Mock()
            runner.run.side_effect = [
                subprocess.CompletedProcess([], 0, "", ""),
                subprocess.CompletedProcess([], 0, "local-bind-volume\n", ""),
                subprocess.CompletedProcess([], 0, json.dumps({"Options": {"type": filesystem, "device": path, "o": option}}), ""),
            ]
            with self.subTest(filesystem=filesystem, option=option), mock.patch("operations.stack._canonical_filesystem_paths", side_effect=lambda runner, paths: paths):
                with self.assertRaisesRegex(OperationsError, "named volume"):
                    _assert_capture_not_bound(runner, path)

    @unittest.skipUnless(__import__("sys").platform == "linux", "native capture guards use GNU readlink")
    def test_capture_reference_aliases_resolve_host_symlinks_and_dotdot(self) -> None:
        from operations.stack import _assert_capture_not_bound
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); capture = root / "capture"; capture.mkdir()
            (capture / "durable").mkdir(); (root / "alias").symlink_to(capture, target_is_directory=True)
            for device in (str(root / "alias/durable"), str(root / "unrelated/../capture/durable")):
                class Runner:
                    def run(self, command, **kwargs):
                        if command[0] == "readlink":
                            return subprocess.run(command, text=True, capture_output=True, check=True)
                        if command[:3] == ["docker", "volume", "inspect"]:
                            return subprocess.CompletedProcess(command, 0, json.dumps({"Options": {"device": device}}), "")
                        return subprocess.CompletedProcess(command, 0, "retained\n" if command[:3] == ["docker", "volume", "ls"] else "", "")
                with self.subTest(device=device), self.assertRaisesRegex(OperationsError, "source alias"):
                    _assert_capture_not_bound(Runner(), str(capture))

    def test_validated_cleanup_captures_rechecks_paths_before_deletion(self) -> None:
        target = load_target("production", TARGETS)
        attempt = "intent-" + "a" * 48
        run_id = f"release-admitted-{attempt}"
        entries = {run_id: "d"}
        files = self._capture_files(target, run_id, created_at="2026-09-01T00:00:00Z")
        runner = self._capture_state_root(target, entries, files)
        with mock.patch("operations.stack._assert_capture_unmounted"), mock.patch("operations.stack._assert_capture_not_bound"):
            self.assertEqual(
                _validated_cleanup_captures(target, runner, {"delete_captures": [run_id]}),
                [f"{target.value['state_directory']}/{run_id}"],
            )
        for guard in ("_assert_capture_unmounted", "_assert_capture_not_bound"):
            with self.subTest(guard=guard), \
                    mock.patch("operations.stack._assert_capture_unmounted"), \
                    mock.patch("operations.stack._assert_capture_not_bound"), \
                    mock.patch("operations.stack." + guard, side_effect=OperationsError("physical data reference")):
                with self.assertRaisesRegex(OperationsError, "physical data reference"):
                    _validated_cleanup_captures(target, runner, {"delete_captures": [run_id]})
        for invalid in ("../attempts", "generations", "release-admitted-intent-x", "proof-daily-0123"):
            with self.subTest(run_id=invalid), self.assertRaisesRegex(RuntimeError, "identity is invalid"):
                _validated_cleanup_captures(target, runner, {"delete_captures": [invalid]})
        entries[run_id] = "l"
        with self.assertRaisesRegex(RuntimeError, "became invalid"):
            _validated_cleanup_captures(target, runner, {"delete_captures": [run_id]})
        entries[run_id] = "d"
        files.update(self._capture_files(target, run_id, created_at="2026-09-01T00:00:00Z", status="uploaded"))
        with self.assertRaisesRegex(RuntimeError, "not qualified"):
            _validated_cleanup_captures(target, runner, {"delete_captures": [run_id]})
        self.assertEqual(runner.removed, [])

    def test_cleanup_apply_recomputes_after_lock_and_prevalidates_everything(self) -> None:
        configured_target = load_target("staging", TARGETS)
        generation = "g20260903-stale"
        names = generation_volume_names(configured_target, generation)
        candidates = [names["odoo_postgres"], names["paperless_postgres"]]
        labels = {
            "com.unstaticlabs.runtime.project": configured_target.project,
            "com.unstaticlabs.runtime.target": configured_target.name,
            "com.unstaticlabs.runtime.generation": generation,
        }
        volumes = {
            candidates[0]: {
                "Name": candidates[0], "Driver": "local", "Options": None,
                "Mountpoint": f"/var/lib/docker/volumes/{candidates[0]}/_data",
                "Labels": {**labels, "com.unstaticlabs.runtime.role": "odoo_postgres"},
            },
            candidates[1]: {
                "Name": candidates[1], "Driver": "local", "Options": None,
                "Mountpoint": f"/var/lib/docker/volumes/{candidates[1]}/_data",
                "Labels": {
                    **labels, "com.unstaticlabs.runtime.target": "production",
                    "com.unstaticlabs.runtime.role": "paperless_postgres",
                },
            },
        }

        class CleanupRunner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True):
                self.commands.append(command)
                if command[:2] == ["docker", "info"]:
                    return subprocess.CompletedProcess(command, 0, "/var/lib/docker\n", "")
                if command[:3] == ["docker", "volume", "inspect"]:
                    return subprocess.CompletedProcess(
                        command, 0, json.dumps(volumes[command[3]]), "",
                    )
                raise AssertionError(command)

        runner = CleanupRunner()
        target = mock.Mock(
            name=configured_target.name,
            project=configured_target.project,
            value=configured_target.value,
        )
        target.name = configured_target.name
        target.project = configured_target.project
        target.value = configured_target.value
        target.runner.return_value = runner
        locked = {"value": False}

        class Lock:
            def __enter__(self):
                locked["value"] = True

            def __exit__(self, *_args):
                locked["value"] = False

        current = {"generation": "g20260904-active", "volumes": {}}

        def inspect_after_lock(_target, _runner):
            self.assertTrue(locked["value"])
            return current

        def inventory_after_lock(_target, _runner, value):
            self.assertTrue(locked["value"])
            self.assertIs(value, current)
            return {
                "protected_volumes": [], "protected_networks": [],
                "protected_generations": ["g20260904-active"],
                "delete_volumes": candidates,
                "delete_networks": [], "delete_workspaces": [],
            }

        with (
            mock.patch("operations.stack.load_target", return_value=target),
            mock.patch("operations.stack.runtime_lock", return_value=Lock()),
            mock.patch("operations.stack.inspect_runtime", side_effect=inspect_after_lock),
            mock.patch("operations.stack._cleanup_inventory", side_effect=inventory_after_lock),
            self.assertRaisesRegex(RuntimeError, "candidate identity differs"),
        ):
            cleanup_command(argparse.Namespace(
                target="staging", targets=TARGETS, action="apply", confirm="staging",
                runtime_only=True, json=True,
            ))
        self.assertEqual(
            [command[3] for command in runner.commands if command[:3] == ["docker", "volume", "inspect"]],
            candidates,
        )
        self.assertFalse(any(
            command[:3] in (["docker", "volume", "rm"], ["docker", "network", "rm"])
            or command[:3] == ["rm", "-rf", "--"]
            for command in runner.commands
        ))

    def test_fresh_odoo_volume_is_prepared_for_the_runtime_user(self) -> None:
        image = "ghcr.io/unstaticlabs/usl-odoo@sha256:" + "a" * 64
        release = {"components": {"distribution": {"digest_reference": image}}}

        class RecordingRunner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True):
                self.commands.append(command)
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = RecordingRunner()
        _prepare_generation_volume_ownership(
            runner,
            release,
            {"odoo_filestore": "fresh-odoo-data"},
        )
        command = runner.commands[0]
        self.assertIn("0:0", command)
        self.assertIn("fresh-odoo-data:/var/lib/odoo", command)
        self.assertIn(image, command)
        self.assertEqual(command[-3:], ["1000:1000", "/var/lib/odoo", "/var/lib/odoo/filestore"])

    def test_rollback_failure_preserves_the_activation_error(self) -> None:
        target = mock.Mock(value={
            "compose": {"anchor_service": "odoo"},
            "services": {"odoo": "odoo", "odoo_db": "db"},
        })
        identity = {
            "project": "safe-project",
            "working_directory": "/release",
            "environment_file": "/runtime.env",
            "compose_files": ["/release/compose.yaml"],
        }

        class FailedRunner:
            def run(self, command, *, check=True):
                if check:
                    raise RuntimeError("disk full")
                return subprocess.CompletedProcess(command, 1, "", "disk full")

        with self.assertRaisesRegex(RuntimeError, "activation failed \\(original failure\\).*disk full"):
            _rollback_after_failure(target, FailedRunner(), identity, RuntimeError("original failure"))

    def test_rollback_reactivates_the_previous_generation_overlay(self) -> None:
        target = mock.Mock(value={
            "compose": {"anchor_service": "odoo"},
            "services": {"odoo": "odoo", "odoo_db": "db"},
        })
        identity = {
            "project": "safe-project",
            "working_directory": "/release",
            "environment_file": "/runtime.env",
            "compose_files": [
                "/release/compose.yaml",
                "/runtime/generations/g-previous/compose.generation.json",
            ],
        }

        class RecordingRunner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True):
                self.commands.append(command)
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = RecordingRunner()
        _rollback_after_failure(target, runner, identity, RuntimeError("new generation failed"))
        command = runner.commands[0]
        self.assertIn(
            "/runtime/generations/g-previous/compose.generation.json",
            command,
        )
        self.assertIn("--no-deps", command)
        self.assertEqual(command[-2:], ["db", "odoo"])
        self.assertNotIn("gateway", command[command.index("up") + 1:])
        self.assertIn("--force-recreate", command)

    def test_abort_rewrites_previous_overlay_with_gitops_identity(self) -> None:
        digest = "sha256:" + "a" * 64
        reference = "ghcr.io/unstaticlabs/example@" + digest
        release = {
            "components": {
                name: {"digest_reference": reference}
                for name in ("distribution", "paperless", "sign-dss", "receipt-fetcher", "receipt-egress")
            },
            "mcp": {"image": reference}, "renderer": {"image": reference},
            "source": {"commit": "c" * 40},
        }
        target = mock.Mock(
            name="staging",
            value={
                "state_directory": "/var/lib/runtime", "environment": "staging",
                "compose": {"adoption": None, "anchor_service": "odoo-staging"},
                "services": {"odoo": "odoo-staging"},
                "ingress": {"proxy_mode": True, "list_db": False, "dbfilter": "^odoo_staging$"},
            },
        )
        identity = {"project": "safe", "working_directory": "/release", "environment_file": "/env", "compose_files": ["/release/compose.yaml"]}
        previous = {"generation": "gprevious", "volumes": {"odoo_postgres": "db"}, "release_manifest": "/var/lib/runtime/generations/gprevious/usl-release.json"}
        raw = json.dumps(release, indent=2) + "\n"
        writes = []
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch("operations.stack.inspect_runtime", return_value={"compose": identity}), mock.patch(
            "operations.stack._previous_generation_identity", return_value=(identity, json.dumps(previous)),
        ), mock.patch("operations.stack._read_path", return_value=raw), mock.patch(
            "operations.stack.validate_release", return_value=release,
        ), mock.patch("operations.stack._write_remote", side_effect=lambda *_args: writes.append(_args)), mock.patch(
            "operations.stack._runtime_boundary_gates", return_value=({"status": "passed"}, {"status": "passed"}),
        ):
            _abort_to_previous_generation(target, runner, TARGETS, "b" * 40)
        overlay = json.loads(writes[0][3])
        environment = overlay["services"]["odoo-staging"]["environment"]
        self.assertEqual(environment["USL_GITOPS_COMMIT"], "b" * 40)
        self.assertEqual(environment["USL_RELEASE_MANIFEST_SHA256"], hashlib.sha256(
            json.dumps(release, separators=(",", ":"), sort_keys=True).encode(),
        ).hexdigest())
        with mock.patch("operations.stack.inspect_runtime", return_value={"compose": identity}), mock.patch(
            "operations.stack._previous_generation_identity", return_value=(identity, json.dumps(previous)),
        ):
            with self.assertRaisesRegex(RuntimeError, "abort GitOps commit is invalid"):
                _abort_to_previous_generation(target, runner, TARGETS, "invalid")
    def test_pre_boundary_failure_restores_active_state_and_previous_runtime(self) -> None:
        target = mock.Mock(value={
            "compose": {"adoption": None, "anchor_service": "odoo"},
            "services": {"odoo": "odoo", "odoo_db": "db"},
        })
        current_identity = {
            "project": "staging",
            "working_directory": "/release",
            "environment_file": "/runtime.env",
            "compose_files": ["/release/compose.yaml", "/runtime/previous.json"],
        }
        generation_identity = {
            **current_identity,
            "compose_files": ["/release/compose.yaml", "/runtime/candidate.json"],
        }
        current = {
            "active_state": {
                "generation": "gprevious",
                "snapshot": "a" * 64,
                "network": "previous-network",
            },
        }
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, "", "")
        active_path = "/runtime/active.json"
        with (
            mock.patch("operations.stack._write_remote") as write_remote,
            mock.patch("operations.stack._cleanup_adoption_candidate_anchor"),
        ):
            _rollback_active_candidate(
                target,
                runner,
                current=current,
                current_identity=current_identity,
                generation_identity=generation_identity,
                active_path=active_path,
                error=RuntimeError("boundary receipt write failed"),
            )
        write_remote.assert_called_once()
        self.assertEqual(write_remote.call_args.args[2], active_path)
        self.assertEqual(json.loads(write_remote.call_args.args[3]), current["active_state"])
        commands = [call.args[0] for call in runner.run.call_args_list]
        candidate_stop = next(command for command in commands if "stop" in command)
        previous_up = next(command for command in commands if "up" in command)
        self.assertIn("/runtime/candidate.json", candidate_stop)
        self.assertNotIn("gateway", candidate_stop[candidate_stop.index("stop") + 1:])
        self.assertIn("/runtime/previous.json", previous_up)
        self.assertIn("--no-deps", previous_up)
        self.assertNotIn("gateway", previous_up[previous_up.index("up") + 1:])
        self.assertIn("--force-recreate", previous_up)

    def test_pre_boundary_failure_removes_uncommitted_active_state_for_adopted_baseline(self) -> None:
        target = mock.Mock(value={
            "compose": {"adoption": None, "anchor_service": "odoo"},
            "services": {"odoo": "odoo", "odoo_db": "db"},
        })
        identity = {
            "project": "staging",
            "working_directory": "/release",
            "environment_file": "/runtime.env",
            "compose_files": ["/release/compose.yaml"],
        }
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch("operations.stack._cleanup_adoption_candidate_anchor"):
            _rollback_active_candidate(
                target,
                runner,
                current={"active_state": None},
                current_identity=identity,
                generation_identity={**identity, "compose_files": [*identity["compose_files"], "/candidate.json"]},
                active_path="/runtime/active.json",
                error=RuntimeError("active state write failed"),
            )
        commands = [call.args[0] for call in runner.run.call_args_list]
        self.assertIn(["rm", "-f", "/runtime/active.json"], commands)
        self.assertTrue(any("up" in command for command in commands))

    def test_runtime_lock_is_released_after_failure(self) -> None:
        target = load_target("local", TARGETS)

        class RecordingRunner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = RecordingRunner()
        with self.assertRaisesRegex(RuntimeError, "injected"):
            with runtime_lock(target, runner, "backup", "run-id"):
                raise RuntimeError("injected")
        self.assertIn(["rmdir", target.value["state_directory"] + "/operation.lock"], runner.commands)

    def test_production_restore_requires_exact_confirmation_before_runtime_access(self) -> None:
        arguments = argparse.Namespace(
            source="production",
            target="production",
            targets=TARGETS,
            replace=False,
            confirm=None,
        )
        with self.assertRaisesRegex(RuntimeError, "protected restore"):
            _restore_unlocked(arguments)

    def test_activation_rejects_a_malformed_supplied_gitops_commit(self) -> None:
        target = mock.Mock(protected=False, value={"transport": "ssh"})
        target.runner.return_value = mock.Mock()
        arguments = argparse.Namespace(
            source="staging", target="staging", targets=TARGETS, replace=False, confirm=None,
            target_release=None, release=None, gitops_commit="not-a-commit",
        )
        with mock.patch("operations.stack.load_target", return_value=target), mock.patch(
            "operations.stack._secret_file",
        ), mock.patch("operations.stack._release", return_value=({}, "a" * 64, "{}")):
            with self.assertRaisesRegex(RuntimeError, "GitOps commit is invalid"):
                _restore_unlocked(arguments)

    def test_generation_uses_unique_exact_volume_names(self) -> None:
        target = load_target("staging", TARGETS)
        names = generation_volume_names(target, "g20260901-a1b2c3d4")
        self.assertEqual(set(names), set(target.value["volumes"]))
        self.assertEqual(len(set(names.values())), len(names))
        self.assertTrue(all("g20260901-a1b2c3d4" in name for name in names.values()))
        overlay = json.loads(_generation_overlay(names))
        self.assertEqual(set(overlay["volumes"]), set(VOLUME_LOGICAL_NAMES.values()))
        self.assertTrue(all(value["external"] for value in overlay["volumes"].values()))

    def test_generation_database_volumes_bind_to_exact_nvme_paths(self) -> None:
        target = load_target("staging", TARGETS)

        class RecordingRunner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True):
                self.commands.append(command)
                status = 1 if command[:3] in (["docker", "volume", "inspect"], ["docker", "network", "inspect"]) else 0
                return subprocess.CompletedProcess(command, status, "", "")

        runner = RecordingRunner()
        generation = "g20260903-storage"
        _create_generation_resources(target, runner, generation)
        path = generation_volume_path(target, generation, "odoo_postgres")
        creates = [command for command in runner.commands if command[:3] == ["docker", "volume", "create"]]
        database = next(command for command in creates if command[-1].endswith("odoo-postgres"))
        filestore = next(command for command in creates if command[-1].endswith("odoo-filestore"))
        self.assertIn(f"device={path}", database)
        self.assertIn("com.unstaticlabs.runtime.storage-tier=database", " ".join(database))
        self.assertNotIn("type=none", filestore)

    def test_materialization_failure_discards_the_generation_network_and_volumes(self) -> None:
        # Regression for the 2026-09-16 production outage: a failure inside
        # _materialization_cleanup's block (e.g. the materialize step itself)
        # left the generation's network and volumes created but never adopted
        # and never torn down, leaking a `<project>-<generation>-recovery`
        # network on every occurrence until the host's address pool was
        # exhausted.
        target = load_target("staging", TARGETS)

        class RecordingRunner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True):
                self.commands.append(command)
                status = 1 if command[:3] in (["docker", "volume", "inspect"], ["docker", "network", "inspect"]) else 0
                return subprocess.CompletedProcess(command, status, "", "")

        runner = RecordingRunner()
        generation = "g20260916-leak"
        volumes, network = _create_generation_resources(target, runner, generation)
        with self.assertRaisesRegex(RuntimeError, "materialize failed"):
            with _materialization_cleanup(target, runner, generation, network, volumes) as database_containers:
                database_containers.append("some-db-container")
                raise RuntimeError("materialize failed")
        commands = runner.commands
        self.assertIn(["docker", "network", "rm", network], commands)
        for name in volumes.values():
            self.assertIn(["docker", "volume", "rm", name], commands)
        self.assertIn(["docker", "rm", "--force", "some-db-container"], commands)
        network_rm_index = commands.index(["docker", "network", "rm", network])
        container_rm_index = commands.index(["docker", "rm", "--force", "some-db-container"])
        self.assertLess(container_rm_index, network_rm_index)

    def test_materialization_success_keeps_the_generation_network_and_volumes(self) -> None:
        target = load_target("staging", TARGETS)

        class RecordingRunner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True):
                self.commands.append(command)
                status = 1 if command[:3] in (["docker", "volume", "inspect"], ["docker", "network", "inspect"]) else 0
                return subprocess.CompletedProcess(command, status, "", "")

        runner = RecordingRunner()
        generation = "g20260916-ok"
        volumes, network = _create_generation_resources(target, runner, generation)
        with _materialization_cleanup(target, runner, generation, network, volumes) as database_containers:
            database_containers.append("some-db-container")
        commands = runner.commands
        self.assertNotIn(["docker", "network", "rm", network], commands)
        for name in volumes.values():
            self.assertNotIn(["docker", "volume", "rm", name], commands)
        self.assertIn(["docker", "rm", "--force", "some-db-container"], commands)

    def test_generation_database_path_rejects_traversal(self) -> None:
        target = load_target("staging", TARGETS)
        with self.assertRaisesRegex(RuntimeError, "generation name is invalid"):
            generation_volume_path(target, "g../../root", "odoo_postgres")

    def test_active_candidate_and_rollback_database_paths_are_distinct(self) -> None:
        target = load_target("production", TARGETS)
        paths = {
            generation_volume_path(target, generation, "odoo_postgres")
            for generation in ("gactive", "gcandidate", "grollback")
        }
        self.assertEqual(len(paths), 3)
        self.assertTrue(all(path.startswith("/srv/db/usl-odoo/production/generations/") for path in paths))

    def test_generation_pins_only_odoo_cohort_runtime_images(self) -> None:
        digest = "sha256:" + "a" * 64
        reference = "ghcr.io/unstaticlabs/example@" + digest
        release = {
            "components": {
                "distribution": {"digest_reference": reference},
                "paperless": {"digest_reference": reference},
                "sign-dss": {"digest_reference": reference},
                "receipt-fetcher": {"digest_reference": reference},
                "receipt-egress": {"digest_reference": reference},
            },
            "mcp": {"image": reference},
            "renderer": {"image": reference},
        }
        target = load_target("staging", TARGETS)
        names = generation_volume_names(target, "g20260901-a1b2c3d4")
        services = {
            "odoo",
            "paperless-webserver",
            "usl-sign-dss",
            "usl-receipt-fetcher",
            "usl-receipt-egress",
            "odoo-mcp",
            "usl-document-renderer",
        }
        overlay = json.loads(
            _generation_overlay(names, release, services, target.value["ingress"]),
        )
        self.assertEqual(set(overlay["services"]), services - {"odoo-mcp"})
        self.assertTrue(all(item["image"] == reference for item in overlay["services"].values()))
        self.assertEqual(
            overlay["services"]["odoo"]["environment"],
            {
                "ODOO_PROXY_MODE": "True",
                "ODOO_LIST_DB": "False",
                "ODOO_DB_FILTER": "^odoo_staging$",
            },
        )
        mapped = json.loads(
            _generation_overlay(
                names,
                release,
                {"odoo-staging"},
                target.value["ingress"],
                service_names={"odoo": "odoo-staging"},
                deployment_identity={
                    "USL_DEPLOYMENT_ENV": "staging",
                    "USL_RELEASE_COMMIT": "a" * 40,
                    "USL_GITOPS_COMMIT": "b" * 40,
                    "USL_DEPLOYMENT_GENERATION": "g20260901-a1b2c3d4",
                    "USL_RELEASE_MANIFEST_SHA256": "c" * 64,
                },
            ),
        )
        self.assertEqual(set(mapped["services"]), {"odoo-staging"})
        self.assertEqual(mapped["services"]["odoo-staging"]["environment"]["USL_GITOPS_COMMIT"], "b" * 40)
        unknown = json.loads(
            _generation_overlay(
                names, release, {"odoo-staging"}, target.value["ingress"],
                service_names={"odoo": "odoo-staging"},
                deployment_identity={"USL_GITOPS_COMMIT": "Unknown"},
            ),
        )
        self.assertEqual(unknown["services"]["odoo-staging"]["environment"]["USL_GITOPS_COMMIT"], "Unknown")
        # The user guide's evidence rides with the release into the odoo
        # service, compact, so the viewer can stamp its pages.
        evidence = {"schema": "usl-docs-evidence/v1", "journeys": {"x": {"status": "success"}}}
        with_docs = json.loads(
            _generation_overlay(
                names, {**release, "qualification": {"evidence": {}, "docs_evidence": evidence}},
                {"odoo-staging"}, target.value["ingress"], service_names={"odoo": "odoo-staging"},
            ),
        )
        self.assertEqual(
            json.loads(with_docs["services"]["odoo-staging"]["environment"]["USL_DOCS_EVIDENCE_JSON"]),
            evidence,
        )
        self.assertNotIn("USL_DOCS_EVIDENCE_JSON", unknown["services"]["odoo-staging"]["environment"])

    def test_production_candidate_overlay_quarantines_external_workers(self) -> None:
        target = load_target("production", TARGETS)
        digest = "ghcr.io/unstaticlabs/usl-odoo@sha256:" + "a" * 64
        release = {
            "components": {
                "distribution": {"digest_reference": digest},
                "paperless": {"digest_reference": digest},
                "sign-dss": {"digest_reference": digest},
                "receipt-fetcher": {"digest_reference": digest},
                "receipt-egress": {"digest_reference": digest},
            },
            "mcp": {"image": digest},
            "renderer": {"image": digest},
        }
        services = {"odoo", "odoo-upgrade", "paperless-webserver"}
        overlay = json.loads(_generation_overlay(
            generation_volume_names(target, "gquarantine"),
            release,
            services,
            target.value["ingress"],
            service_names=target.value["services"],
            quarantine=True,
        ))
        odoo = overlay["services"]["odoo"]
        self.assertEqual(odoo["environment"]["ODOO_MAX_CRON_THREADS"], "0")
        self.assertEqual(odoo["environment"]["ODOO_SMTP_PORT"], "1")
        self.assertEqual(odoo["environment"]["USL_EINVOICE_LIVE_ENABLED"], "0")
        self.assertEqual(odoo["labels"]["com.unstaticlabs.runtime.side-effects"], "quarantined")
        paperless = overlay["services"]["paperless-webserver"]
        self.assertTrue(all(
            value == "disable"
            for name, value in paperless["environment"].items()
            if name.endswith("_CRON")
        ))

    def test_production_sign_mounts_follow_the_release_upgrade_service(self) -> None:
        target = load_target("production", TARGETS)
        overlay = json.loads(_generation_overlay(
            generation_volume_names(target, "gsign"),
            sign_secret_root="/run/generation/sign-secrets",
            service_names=target.value["services"],
        ))
        self.assertIn("odoo-upgrade", overlay["services"])
        self.assertNotIn("init-db", overlay["services"])

    def test_host_staging_overlays_use_the_canonical_odoo_service(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        resources = json.loads(_resource_overlay(target))
        self.assertIn("odoo-staging", resources["services"])
        self.assertNotIn("odoo", resources["services"])

        digest = "ghcr.io/unstaticlabs/usl-odoo@sha256:" + "a" * 64
        release = {
            "components": {
                "distribution": {"digest_reference": digest},
                "paperless": {"digest_reference": digest},
                "sign-dss": {"digest_reference": digest},
                "receipt-fetcher": {"digest_reference": digest},
                "receipt-egress": {"digest_reference": digest},
            },
            "mcp": {"image": digest},
            "renderer": {"image": digest},
        }
        overlay = json.loads(
            _generation_overlay(
                generation_volume_names(target, "g20260904-canonical"),
                release,
                {"odoo", "odoo-staging"},
                target.value["ingress"],
                service_names=target.value["services"],
            ),
        )
        self.assertIn("odoo-staging", overlay["services"])
        self.assertNotIn("odoo", overlay["services"])
        self.assertEqual(
            overlay["services"]["odoo-staging"]["environment"]["ODOO_DB_FILTER"],
            "^odoo_staging$",
        )

    def test_production_resource_overlay_service_is_unchanged(self) -> None:
        target = load_target("production", HOST_TARGETS)
        resources = json.loads(_resource_overlay(target))
        self.assertIn("odoo", resources["services"])
        self.assertNotIn("odoo-staging", resources["services"])

    def test_first_staging_activation_stops_and_rolls_back_the_legacy_identity(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        legacy = {
            "project": target.project,
            "working_directory": "/gitops/staging",
            "environment_file": "/runtime/staging.env",
            "profiles": [],
            "anchor_service": "odoo",
            "compose_files": ["/gitops/staging/compose.yaml", "/runtime/v2.json"],
        }
        candidate = {
            **legacy,
            "anchor_service": "odoo-staging",
            "compose_files": ["/gitops/staging/compose.yaml", "/runtime/v3.json"],
        }

        class FailingCandidateRunner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True):
                self.commands.append(command)
                if "/runtime/v3.json" in command:
                    raise RuntimeError("candidate failed")
                if command[:2] == ["docker", "ps"]:
                    return subprocess.CompletedProcess(command, 0, "candidate-id\n", "")
                if command[:3] == ["docker", "inspect", "candidate-id"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        json.dumps({
                            "com.docker.compose.project": target.project,
                            "com.docker.compose.service": "odoo-staging",
                        }),
                        "",
                    )
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = FailingCandidateRunner()
        with mock.patch("operations.stack._start_rollback_identity") as starter, self.assertRaisesRegex(
            RuntimeError, "candidate failed",
        ):
            with mock.patch("operations.stack._validate_stable_gateway_generation"):
                _activate_generation(target, runner, legacy, candidate, candidate)

        stop = runner.commands[0]
        failed_up = runner.commands[1]
        self.assertEqual(stop[stop.index("stop"):stop.index("stop") + 4], ["stop", "--timeout", "60", "db"])
        self.assertIn("odoo", stop)
        self.assertNotIn("odoo-staging", stop)
        self.assertIn("/runtime/v3.json", failed_up)
        self.assertIn("--no-deps", failed_up)
        self.assertNotIn("gateway", failed_up[failed_up.index("up") + 1:])
        starter.assert_called_once_with(target, runner, legacy)
        self.assertIn(["docker", "rm", "--force", "candidate-id"], runner.commands)

    def test_first_staging_candidate_uses_only_the_allowlisted_gitops_identity(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        legacy = {
            "project": target.project,
            "working_directory": "/var/lib/usl-odoo/runtime/staging/validation-v2",
            "environment_file": "/var/lib/usl-odoo/runtime/staging/validation-v2/site.env",
            "profiles": [],
            "anchor_service": "odoo",
            "compose_files": [
                "/var/lib/usl-odoo/runtime/staging/validation-v2/compose.yaml",
            ],
        }

        class CandidateRunner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True):
                self.commands.append(command)
                if command[-2:] == ["config", "--services"]:
                    services = "".join(
                        f"{service}\n"
                        for service in sorted(set(target.value["services"].values()))
                    )
                    return subprocess.CompletedProcess(command, 0, services, "")
                raise AssertionError(command)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            commit = "c" * 40
            (root / ".usl-gitops-commit").write_text(commit + "\n")
            contract = target.value["compose"]["canonical"]
            working = root / contract["working_directory"]
            working.mkdir(parents=True)
            for name in contract["compose_files"]:
                (working / name).write_text("services: {}\n")
            environment = root / "staging.env"
            environment.write_text("SAFE=value\n")
            contract["environment_file"] = str(environment)
            runner = CandidateRunner()
            with mock.patch.dict("os.environ", {
                "USL_RELEASE_GITOPS_ROOT": str(root),
                "USL_RELEASE_GITOPS_COMMIT": commit,
            }), mock.patch(
                "operations.stack._with_stable_gateway_config",
                side_effect=lambda _target, _runner, identity: identity,
            ):
                candidate = _candidate_compose_identity(target, runner, legacy)

            self.assertEqual(candidate["working_directory"], str(working))
            self.assertEqual(
                candidate["compose_files"],
                [str(working / name) for name in contract["compose_files"]],
            )
            self.assertEqual(candidate["gitops_commit"], commit)
            self.assertNotIn(legacy["compose_files"][0], candidate["compose_files"])

            (root / ".usl-gitops-commit").write_text("d" * 40 + "\n")
            with (
                mock.patch.dict(
                    "os.environ",
                    {
                        "USL_RELEASE_GITOPS_ROOT": str(root),
                        "USL_RELEASE_GITOPS_COMMIT": commit,
                    },
                ),
                self.assertRaisesRegex(RuntimeError, "commit marker differs"),
            ):
                _candidate_compose_identity(target, runner, legacy)

    def test_second_staging_activation_uses_only_the_canonical_service(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        current = {
            "project": target.project,
            "working_directory": "/gitops/staging",
            "environment_file": "/runtime/staging.env",
            "profiles": [],
            "anchor_service": "odoo-staging",
            "compose_files": ["/gitops/staging/compose.yaml", "/runtime/v3-active.json"],
        }
        candidate = {**current, "compose_files": ["/gitops/staging/compose.yaml", "/runtime/v3-next.json"]}
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, "", "")

        with mock.patch("operations.stack._validate_stable_gateway_generation"):
            _activate_generation(target, runner, current, current, candidate)

        stop = runner.run.call_args_list[0].args[0]
        self.assertIn("odoo-staging", stop)
        self.assertNotIn("odoo", stop)
        candidate_up = runner.run.call_args_list[1].args[0]
        self.assertIn("/runtime/v3-next.json", candidate_up)
        self.assertIn("--no-deps", candidate_up)
        self.assertNotIn("gateway", candidate_up[candidate_up.index("up") + 1:])

    def test_production_activation_never_reconciles_gateway(self) -> None:
        target = load_target("production", TARGETS)
        current = {
            "project": target.project, "working_directory": "/gitops/production",
            "environment_file": "/runtime/production.env", "profiles": [],
            "anchor_service": target.value["compose"]["anchor_service"],
            "compose_files": ["/gitops/production/compose.yaml", "/runtime/active.json"],
        }
        candidate = {**current, "compose_files": ["/gitops/production/compose.yaml"]}
        generation = {**candidate, "compose_files": [*candidate["compose_files"], "/runtime/next.json"]}
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, "", "")

        with mock.patch("operations.stack._mcp_runtime_authority", return_value=None):
            _activate_generation(target, runner, current, candidate, generation)

        for call in runner.run.call_args_list:
            command = call.args[0]
            if "stop" in command or "up" in command:
                action = "stop" if "stop" in command else "up"
                self.assertNotIn("gateway", command[command.index(action) + 1:])
        candidate_up = runner.run.call_args_list[1].args[0]
        self.assertIn("--no-deps", candidate_up)

    def test_staging_gateway_drift_fails_before_cohort_mutation(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        identity = {
            "project": target.project, "working_directory": "/gitops/staging",
            "environment_file": "/runtime/staging.env", "profiles": [],
            "anchor_service": target.value["compose"]["anchor_service"],
            "compose_files": ["/gitops/staging/compose.yaml"],
        }
        generation = {**identity, "compose_files": [*identity["compose_files"], "/runtime/next.json"]}
        runner = mock.Mock()
        with mock.patch("operations.stack._mcp_runtime_authority", return_value=None), mock.patch(
            "operations.stack._validate_stable_gateway_generation",
            side_effect=RuntimeError("gateway drift"),
        ), self.assertRaisesRegex(RuntimeError, "gateway drift"):
            _activate_generation(target, runner, identity, identity, generation)
        runner.run.assert_not_called()

    def test_runtime_start_reconciles_only_the_active_cohort(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        identity = {
            "project": target.project, "working_directory": "/gitops/staging",
            "environment_file": "/runtime/staging.env", "profiles": [],
            "anchor_service": target.value["compose"]["anchor_service"],
            "compose_files": ["/gitops/staging/compose.yaml", "/runtime/active.json"],
        }
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, "", "")
        arguments = argparse.Namespace(
            target="staging", targets=HOST_TARGETS, action="start", json=True,
        )
        with mock.patch.object(type(target), "runner", return_value=runner), mock.patch(
            "operations.stack.load_target", return_value=target,
        ), mock.patch(
            "operations.stack.inspect_runtime",
            side_effect=[{"compose": identity, "active_state": None}, {"compose": identity}],
        ), mock.patch(
            "operations.stack._active_generation_identity", return_value=identity,
        ):
            runtime_command(arguments)

        command = runner.run.call_args.args[0]
        self.assertIn("--no-deps", command)
        self.assertNotIn("gateway", command[command.index("up") + 1:])

    def test_runtime_stop_stops_only_the_active_cohort(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        identity = {
            "project": target.project, "working_directory": "/gitops/staging",
            "environment_file": "/runtime/staging.env", "profiles": [],
            "anchor_service": target.value["compose"]["anchor_service"],
            "compose_files": ["/gitops/staging/compose.yaml", "/runtime/active.json"],
        }
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, "", "")
        arguments = argparse.Namespace(
            target="staging", targets=HOST_TARGETS, action="stop", json=True,
        )
        with mock.patch.object(type(target), "runner", return_value=runner), mock.patch(
            "operations.stack.load_target", return_value=target,
        ), mock.patch(
            "operations.stack.inspect_runtime",
            side_effect=[{"compose": identity}, {"compose": identity}],
        ):
            runtime_command(arguments)

        command = runner.run.call_args.args[0]
        self.assertNotIn("gateway", command[command.index("stop") + 1:])
        self.assertEqual(
            set(command[command.index("stop") + 1:]),
            set(target.value["services"].values()),
        )

    def test_gateway_semantics_ignore_snapshot_path_but_bind_config_content(self) -> None:
        target = load_target("staging", HOST_TARGETS)

        class Runner:
            def run(self, command, *, check=True, input_text=None):
                if command[:2] == ["sha256sum", "--"]:
                    return subprocess.CompletedProcess(command, 0, "c" * 64 + "  " + command[-1], "")
                source = "/snap/next/gateway.conf" if "/runtime/next.json" in command else "/snap/current/gateway.conf"
                gateway = {
                    "image": "nginx@sha256:" + "d" * 64,
                    "command": ["nginx", "-g", "daemon off;"],
                    "healthcheck": {"test": ["CMD", "nginx", "-t"]},
                    "networks": {"cloudflare": {"aliases": ["odoo-staging"]}},
                    "pids_limit": 64,
                    "security_opt": ["no-new-privileges:true"],
                    "volumes": [
                        {"type": "bind", "source": source, "target": "/etc/nginx/usl-gateway.conf", "read_only": True},
                        {"type": "bind", "source": "/var/lib/usl-odoo/gateway/staging", "target": "/run/usl-gateway", "read_only": True},
                    ],
                }
                mutations = {
                    "/runtime/image.json": ("image", "nginx@sha256:" + "e" * 64),
                    "/runtime/command.json": ("command", ["nginx", "-T"]),
                    "/runtime/health.json": ("healthcheck", {"test": ["NONE"]}),
                    "/runtime/network.json": ("networks", {"other": {}}),
                    "/runtime/resource.json": ("pids_limit", 65),
                    "/runtime/security.json": ("security_opt", []),
                }
                for path, (field, value) in mutations.items():
                    if path in command:
                        gateway[field] = value
                rendered = {"services": {"gateway": gateway}}
                return subprocess.CompletedProcess(command, 0, json.dumps(rendered), "")

        base = {
            "project": target.project, "working_directory": "/gitops/staging",
            "environment_file": "/runtime/staging.env", "profiles": [],
            "compose_files": ["/gitops/staging/compose.yaml"],
        }
        generation = {**base, "compose_files": [*base["compose_files"], "/runtime/next.json"]}
        runner = Runner()
        baseline = _gateway_semantic_hash(target, runner, base)
        self.assertEqual(baseline, _gateway_semantic_hash(target, runner, generation))
        for name in ("image", "command", "health", "network", "resource", "security"):
            drift = {**base, "compose_files": [*base["compose_files"], f"/runtime/{name}.json"]}
            with self.subTest(name=name):
                self.assertNotEqual(baseline, _gateway_semantic_hash(target, runner, drift))

    def test_candidate_gateway_config_uses_a_persistent_content_address(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        content = "events {}\nhttp {}\n"
        digest = hashlib.sha256(content.encode()).hexdigest()
        identity = {
            "project": target.project, "working_directory": "/gitops/staging",
            "environment_file": "/runtime/staging.env", "profiles": [],
            "compose_files": ["/gitops/staging/compose.yaml"],
        }
        config_path = f"/var/lib/usl-odoo/gateway/staging/configs/{digest}/gateway.conf"
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, content, "")
        gateway = {"image": "nginx@sha256:" + "a" * 64, "volumes": []}
        with mock.patch(
            "operations.stack._gateway_semantic_contract",
            side_effect=[
                ("b" * 64, digest, "/snapshot/gateway.conf", gateway),
                ("b" * 64, digest, config_path, gateway),
            ],
        ), mock.patch("operations.stack._write_remote") as write_remote:
            stable = _with_stable_gateway_config(target, runner, identity)

        self.assertEqual(
            stable["compose_files"][-1],
            f"/var/lib/usl-odoo/gateway/staging/configs/{digest}/compose.gateway.json",
        )
        writes = [call.args for call in write_remote.call_args_list]
        self.assertEqual(writes[0][2:5], (config_path, content, "0444"))
        overlay = json.loads(writes[1][3])
        self.assertEqual(overlay["services"]["gateway"]["volumes"][0]["source"], config_path)

    def test_gateway_validation_accepts_historical_paths_only_for_equal_semantics(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        raw_hash = "a" * 64
        labels = {
            "com.docker.compose.project": target.project,
            "com.docker.compose.service": "gateway",
            "com.docker.compose.project.working_dir": (
                "/var/lib/usl-odoo/gitops-runs/" + "1" * 40
                + ".previous/komodo/stacks/prod-odoo-nbg1-2/usl-odoo-staging"
            ),
            "com.docker.compose.project.environment_file": "/runtime/staging.env",
            "com.docker.compose.project.config_files": (
                "/var/lib/usl-odoo/gitops-runs/" + "1" * 40
                + ".previous/komodo/stacks/prod-odoo-nbg1-2/usl-odoo-staging/compose.yaml,"
                "/var/lib/usl-odoo/runtime/staging/generations/gprevious/compose.generation.json"
            ),
            "com.docker.compose.config-hash": raw_hash,
        }

        class Runner:
            generation_image = "nginx@sha256:" + "d" * 64
            runtime_config_digest = "c" * 64
            runtime_health_test = ["CMD", "nginx", "-t"]
            runtime_memory = 100_663_296
            cgroup_version = "2"

            def run(self, command, *, check=True, input_text=None):
                if command[:3] == ["docker", "exec", "gateway-id"]:
                    return subprocess.CompletedProcess(
                        command, 0, self.runtime_config_digest + "  runtime-config\n", "",
                    )
                if command[:3] == ["docker", "inspect", "gateway-id"]:
                    value = {
                        "Config": {
                            "Labels": labels,
                            "Image": self.generation_image,
                            "Cmd": ["nginx", "-g", "daemon off;"],
                            "Healthcheck": {
                                "Test": self.runtime_health_test,
                                "Interval": 10_000_000_000,
                                "Timeout": 3_000_000_000,
                                "Retries": 6,
                            },
                        },
                        "State": {"Running": True, "Health": {"Status": "healthy"}},
                        "HostConfig": {
                            "ReadonlyRootfs": True,
                            "RestartPolicy": {"Name": "unless-stopped"},
                            "NanoCpus": 250_000_000,
                            "CpuShares": 256,
                            "Memory": self.runtime_memory,
                            "MemoryReservation": 16_777_216,
                            "MemorySwap": 134_217_728,
                            # Docker accepts this Compose option on cgroup v2,
                            # then discards it and reports null at runtime.
                            "MemorySwappiness": None,
                            "OomScoreAdj": -100,
                            "PidsLimit": 64,
                        },
                        "Mounts": [
                            {
                                "Type": "bind", "Source": "/snap/previous/gateway.conf",
                                "Destination": "/etc/nginx/usl-gateway.conf", "RW": False,
                            },
                            {
                                "Type": "bind", "Source": "/var/lib/usl-odoo/gateway/staging",
                                "Destination": "/run/usl-gateway", "RW": False,
                            },
                        ],
                    }
                    return subprocess.CompletedProcess(command, 0, json.dumps(value), "")
                if command[:2] == ["test", "-f"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command == ["docker", "info", "--format", "{{.CgroupVersion}}"]:
                    return subprocess.CompletedProcess(
                        command, 0, self.cgroup_version + "\n", "",
                    )
                if command[:3] == ["readlink", "-f", "--"]:
                    return subprocess.CompletedProcess(command, 0, command[-1] + "\n", "")
                if "--hash" in command:
                    return subprocess.CompletedProcess(command, 0, "gateway " + raw_hash + "\n", "")
                if "--format" in command:
                    source = "/snap/previous/gateway.conf"
                    if any("/generations/gnext/" in item for item in command):
                        source = "/snap/next/gateway.conf"
                    elif not any("/generations/gprevious/" in item for item in command):
                        source = "/snap/current/gateway.conf"
                    image = self.generation_image
                    if any("/generations/gdrift/" in item for item in command):
                        image = "nginx@sha256:" + "e" * 64
                    rendered = {"services": {"gateway": {
                        "image": image,
                        "command": ["nginx", "-g", "daemon off;"],
                        "healthcheck": {
                            "test": ["CMD", "nginx", "-t"],
                            "interval": "10s", "timeout": "3s", "retries": 6,
                        },
                        "cpus": 0.25,
                        "cpu_shares": 256,
                        "mem_limit": "100663296",
                        "mem_reservation": "16777216",
                        "memswap_limit": "134217728",
                        "mem_swappiness": "10",
                        "oom_score_adj": -100,
                        "pids_limit": 64,
                        "networks": {"cloudflare": {"aliases": ["odoo-staging"]}},
                        "volumes": [{
                            "type": "bind", "source": source,
                            "target": "/etc/nginx/usl-gateway.conf", "read_only": True,
                        }],
                    }}}
                    return subprocess.CompletedProcess(command, 0, json.dumps(rendered), "")
                if command[:2] == ["sha256sum", "--"]:
                    return subprocess.CompletedProcess(command, 0, "c" * 64 + "  " + command[-1], "")
                raise AssertionError(command)

        canonical = {
            "project": target.project,
            "working_directory": (
                "/var/lib/usl-odoo/gitops-runs/" + "2" * 40
                + ".current/komodo/stacks/prod-odoo-nbg1-2/usl-odoo-staging"
            ),
            "environment_file": "/runtime/staging.env", "profiles": [],
            "compose_files": [
                "/var/lib/usl-odoo/gitops-runs/" + "2" * 40
                + ".current/komodo/stacks/prod-odoo-nbg1-2/usl-odoo-staging/compose.yaml",
            ],
        }
        generation = {
            **canonical,
            "compose_files": [
                *canonical["compose_files"],
                "/var/lib/usl-odoo/runtime/staging/generations/gnext/compose.generation.json",
            ],
        }
        networks = {
            target.value["external_networks"]["ingress"]: {"Aliases": ["odoo-staging"]},
            target.value["compose"]["default_network"]: {"Aliases": ["gateway"]},
        }
        runner = Runner()
        with mock.patch("operations.stack._container_networks", return_value=networks):
            _validate_gateway_container(target, runner, "gateway-id", canonical, generation)
            recorded_files = labels["com.docker.compose.project.config_files"]
            labels["com.docker.compose.project.config_files"] = (
                "/var/lib/usl-odoo/gitops-runs/" + "1" * 40
                + ".previous/komodo/stacks/prod-odoo-nbg1-2/usl-odoo-staging/compose.yaml,"
                "/tmp/foreign.json"
            )
            with self.assertRaisesRegex(RuntimeError, "running gateway Compose identity is invalid"):
                _validate_gateway_container(target, runner, "gateway-id", canonical, generation)
            labels["com.docker.compose.project.config_files"] = recorded_files
            labels["com.docker.compose.config-hash"] = "invalid"
            with self.assertRaisesRegex(RuntimeError, "running gateway Compose hash is invalid"):
                _validate_gateway_container(target, runner, "gateway-id", canonical, generation)
            labels["com.docker.compose.config-hash"] = raw_hash
            runner.runtime_config_digest = "d" * 64
            with self.assertRaisesRegex(RuntimeError, "running gateway configuration content differs"):
                _validate_gateway_container(target, runner, "gateway-id", canonical, generation)
            runner.runtime_config_digest = "c" * 64
            runner.runtime_health_test = ["NONE"]
            with self.assertRaisesRegex(RuntimeError, "running gateway semantic configuration differs"):
                _validate_gateway_container(target, runner, "gateway-id", canonical, generation)
            runner.runtime_health_test = ["CMD", "nginx", "-t"]
            runner.runtime_memory += 1
            with self.assertRaisesRegex(RuntimeError, "running gateway semantic configuration differs"):
                _validate_gateway_container(target, runner, "gateway-id", canonical, generation)
            runner.runtime_memory -= 1
            runner.cgroup_version = "1"
            with self.assertRaisesRegex(RuntimeError, "running gateway semantic configuration differs"):
                _validate_gateway_container(target, runner, "gateway-id", canonical, generation)
            runner.cgroup_version = "2"
            drift = {
                **generation,
                "compose_files": [
                    canonical["compose_files"][0],
                    "/var/lib/usl-odoo/runtime/staging/generations/gdrift/compose.generation.json",
                ],
            }
            with self.assertRaisesRegex(RuntimeError, "generation gateway semantic configuration differs"):
                _validate_gateway_container(target, runner, "gateway-id", canonical, drift)

    def test_gateway_hash_evidence_and_running_label_fail_closed(self) -> None:
        identity = {
            "project": "staging", "working_directory": "/gitops/staging",
            "environment_file": "/runtime/staging.env", "profiles": [],
            "compose_files": ["/gitops/staging/compose.yaml"],
        }
        for output in ("", "gateway not-a-hash\n", "gateway " + "a" * 64 + "\ngateway " + "a" * 64):
            runner = mock.Mock()
            runner.run.return_value = subprocess.CompletedProcess([], 0, output, "")
            with self.subTest(output=output), self.assertRaisesRegex(RuntimeError, "hash evidence is invalid"):
                _gateway_service_hash(runner, identity)

    def test_first_v3_gateway_adoption_rolls_back_when_gateway_start_fails(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        legacy = {
            "container_id": "legacy-id",
            "project": target.project,
            "working_directory": "/runtime/legacy",
            "environment_file": "/runtime/staging.env",
            "profiles": target.value["compose"]["profiles"],
            "anchor_service": "odoo",
            "compose_files": ["/runtime/legacy/compose.yaml"],
        }
        candidate = {**legacy, "anchor_service": "odoo-staging"}

        class Runner:
            detached = False
            commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                if command[:2] == ["test", "-f"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[:3] == ["docker", "network", "disconnect"]:
                    self.detached = True
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[:3] == ["docker", "network", "connect"]:
                    self.detached = False
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[:2] == ["docker", "start"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if "up" in command and command[-1] == "gateway":
                    raise RuntimeError("gateway start failed")
                raise AssertionError(command)

        runner = Runner()
        networks = lambda _runner, container: {
            target.value["compose"]["default_network"]: {"Aliases": ["odoo-staging-app"]},
            **({target.value["external_networks"]["ingress"]: {"Aliases": [
                f"{target.project}-odoo-1", "odoo", "odoo-staging",
            ]}} if not runner.detached else {}),
        }
        owners = lambda _runner, _network, _alias: [] if runner.detached else ["legacy-id"]
        with mock.patch("operations.stack.inspect_runtime", return_value={"compose": legacy, "generation": "glegacy"}), mock.patch(
            "operations.stack._candidate_compose_identity", return_value=candidate,
        ), mock.patch(
            "operations.stack._validated_legacy_compose_identity",
        ), mock.patch(
            "operations.stack._container_identifier", return_value="legacy-id",
        ), mock.patch("operations.stack._container_networks", side_effect=networks), mock.patch(
            "operations.stack._network_alias_owners", side_effect=owners,
        ), mock.patch(
            "operations.stack._wait_legacy_staging_origin",
            return_value={"status": "running", "running": True, "health": "healthy"},
        ), mock.patch("operations.stack._gateway_container", return_value=None), self.assertRaisesRegex(
            RuntimeError, "gateway start failed",
        ):
            _adopt_staging_gateway(target, runner)
        self.assertFalse(runner.detached)

    def test_first_v3_gateway_adoption_is_retryable_after_alias_transfer(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        ingress = target.value["external_networks"]["ingress"]
        default = target.value["compose"]["default_network"]
        legacy = {
            "container_id": "legacy-id", "project": target.project,
            "working_directory": "/runtime/legacy",
            "environment_file": "/runtime/staging.env",
            "profiles": target.value["compose"]["profiles"],
            "anchor_service": "odoo", "compose_files": ["/runtime/legacy.yaml"],
        }
        candidate = {**legacy, "anchor_service": "odoo-staging"}

        class Runner:
            detached = True
            gateway = False
            commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                if command[:2] == ["test", "-f"] or command[:3] == ["docker", "exec", "gateway-id"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if "up" in command and command[-1] == "gateway":
                    self.gateway = True
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[:2] == ["docker", "restart"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                raise AssertionError(command)

        runner = Runner()
        def networks(_runner, container):
            if container == "legacy-id":
                return {default: {"Aliases": ["odoo-staging-app"]}}
            return {ingress: {"Aliases": ["odoo-staging"]}, default: {"Aliases": ["gateway"]}}

        def owners(_runner, _network, _alias):
            return ["gateway-id"] if runner.gateway else []

        with mock.patch("operations.stack.inspect_runtime", return_value={"compose": legacy, "generation": "glegacy"}), mock.patch(
            "operations.stack._candidate_compose_identity", return_value=candidate,
        ), mock.patch(
            "operations.stack._validated_legacy_compose_identity",
        ), mock.patch(
            "operations.stack._container_identifier", return_value="legacy-id",
        ), mock.patch("operations.stack._container_networks", side_effect=networks), mock.patch(
            "operations.stack._network_alias_owners", side_effect=owners,
        ), mock.patch("operations.stack._gateway_container", side_effect=lambda *_: "gateway-id" if runner.gateway else None), mock.patch(
            "operations.stack._validate_gateway_container",
        ), mock.patch(
            "operations.stack._wait_legacy_staging_origin",
            return_value={"status": "running", "running": True, "health": "healthy"},
        ), mock.patch(
            "operations.stack._probe_staging_gateway_maintenance",
            return_value={"schema": "usl-staging-gateway-maintenance/v1", "status": "passed", "http_status": 503, "websocket_status": 503},
        ):
            first = _adopt_staging_gateway(target, runner)
            second = _adopt_staging_gateway(target, runner)
        self.assertEqual(
            set(first),
            {"schema", "status", "adoption", "http_status", "websocket_status"},
        )
        self.assertEqual(first["adoption"], "already-adopted")
        self.assertEqual(second["adoption"], "already-adopted")
        self.assertEqual(
            sum(command[:2] == ["docker", "restart"] for command in runner.commands),
            1,
        )

    def test_first_v3_gateway_adoption_restarts_only_detached_legacy_origin(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        ingress = target.value["external_networks"]["ingress"]
        default = target.value["compose"]["default_network"]
        legacy = {
            "container_id": "legacy-id", "project": target.project,
            "working_directory": "/runtime/legacy",
            "environment_file": "/runtime/staging.env",
            "profiles": target.value["compose"]["profiles"],
            "anchor_service": "odoo", "compose_files": ["/runtime/legacy.yaml"],
        }
        candidate = {**legacy, "anchor_service": "odoo-staging"}

        class Runner:
            detached = False
            gateway = False
            commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                if command[:2] == ["test", "-f"] or command[:3] == ["docker", "exec", "gateway-id"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[:3] == ["docker", "network", "disconnect"]:
                    self.detached = True
                    return subprocess.CompletedProcess(command, 0, "", "")
                if "up" in command and command[-1] == "gateway":
                    self.gateway = True
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[:2] == ["docker", "restart"]:
                    self.assert_detached_at_restart = self.detached
                    return subprocess.CompletedProcess(command, 0, "", "")
                raise AssertionError(command)

        runner = Runner()

        def networks(_runner, container):
            if container == "legacy-id":
                return {
                    default: {"Aliases": ["odoo-staging-app"]},
                    **({ingress: {"Aliases": [
                        f"{target.project}-odoo-1", "odoo", "odoo-staging",
                    ]}} if not runner.detached else {}),
                }
            return {ingress: {"Aliases": ["odoo-staging"]}, default: {"Aliases": ["gateway"]}}

        with mock.patch("operations.stack.inspect_runtime", return_value={"compose": legacy, "generation": "glegacy"}), mock.patch(
            "operations.stack._candidate_compose_identity", return_value=candidate,
        ), mock.patch(
            "operations.stack._validated_legacy_compose_identity",
        ), mock.patch(
            "operations.stack._container_identifier", return_value="legacy-id",
        ), mock.patch("operations.stack._container_networks", side_effect=networks), mock.patch(
            "operations.stack._network_alias_owners", side_effect=lambda *_: ["gateway-id"] if runner.gateway else ["legacy-id"],
        ), mock.patch(
            "operations.stack._gateway_container", side_effect=lambda *_: "gateway-id" if runner.gateway else None,
        ), mock.patch(
            "operations.stack._validate_gateway_container",
        ), mock.patch(
            "operations.stack._wait_legacy_staging_origin",
            return_value={"status": "running", "running": True, "health": "healthy"},
        ), mock.patch(
            "operations.stack._probe_staging_gateway_maintenance",
            return_value={"schema": "usl-staging-gateway-maintenance/v1", "status": "passed", "http_status": 503, "websocket_status": 503},
        ):
            result = _adopt_staging_gateway(target, runner)

        self.assertEqual(result["adoption"], "adopted")
        self.assertTrue(runner.assert_detached_at_restart)
        restart = next(command for command in runner.commands if command[:2] == ["docker", "restart"])
        self.assertEqual(restart, ["docker", "restart", "--time", "30", "legacy-id"])

    def test_legacy_origin_waits_past_restart_until_healthy(self) -> None:
        states = [
            {"Status": "running", "Running": True, "Health": {"Status": "starting"}},
            {"Status": "running", "Running": True, "Health": {"Status": "healthy"}},
        ]

        class Runner:
            def run(self, command, *, check=True, input_text=None):
                return subprocess.CompletedProcess(command, 0, json.dumps(states.pop(0)), "")

        with mock.patch("operations.stack.time.sleep") as sleep:
            result = _wait_legacy_staging_origin(Runner(), "legacy-id")
        self.assertEqual(result["health"], "healthy")
        sleep.assert_called_once_with(2.0)

    def test_legacy_origin_health_wait_is_bounded_and_rejects_terminal_state(self) -> None:
        class Runner:
            state = {"Status": "running", "Running": True, "Health": {"Status": "starting"}}

            def run(self, command, *, check=True, input_text=None):
                return subprocess.CompletedProcess(command, 0, json.dumps(self.state), "")

        runner = Runner()
        with (
            mock.patch("operations.stack.time.monotonic", side_effect=[0.0, 121.0]),
            mock.patch("operations.stack.time.sleep"),
            self.assertRaisesRegex(RuntimeError, "did not become healthy within 120 seconds"),
        ):
            _wait_legacy_staging_origin(runner, "legacy-id")
        runner.state = {"Status": "exited", "Running": False, "Health": {"Status": "unhealthy"}}
        with self.assertRaisesRegex(RuntimeError, "entered a terminal state"):
            _wait_legacy_staging_origin(runner, "legacy-id")

    def test_failed_legacy_health_keeps_admitted_maintenance_gateway(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        candidate = {
            "project": target.project, "working_directory": "/gitops/staging",
            "environment_file": "/runtime/staging.env", "profiles": [],
            "anchor_service": "odoo-staging", "compose_files": ["/gitops/compose.yaml"],
        }

        class Runner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                if command[:2] == ["docker", "start"]:
                    return subprocess.CompletedProcess(command, 0, "legacy-id\n", "")
                raise AssertionError(command)

        runner = Runner()
        with (
            mock.patch("operations.stack._gateway_container", return_value="gateway-id"),
            mock.patch(
                "operations.stack._wait_legacy_staging_origin",
                side_effect=RuntimeError("health timeout"),
            ),
            mock.patch("operations.stack._validate_gateway_container") as validate_gateway,
            mock.patch("operations.stack._network_alias_owners", return_value=["gateway-id"]),
            mock.patch(
                "operations.stack._probe_staging_gateway_maintenance",
                return_value={"status": "passed"},
            ) as maintenance,
            self.assertRaisesRegex(RuntimeError, "maintenance gateway remains active"),
        ):
            _restore_legacy_ingress(target, runner, candidate, "legacy-id", ["odoo-staging"])
        validate_gateway.assert_called_once_with(target, runner, "gateway-id", candidate)
        maintenance.assert_called_once_with(target, runner)
        self.assertFalse(any("rm" in command and "gateway" in command for command in runner.commands))

    def test_first_v3_gateway_adoption_stops_on_alias_transfer_failure(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        ingress = target.value["external_networks"]["ingress"]
        default = target.value["compose"]["default_network"]
        legacy = {
            "container_id": "legacy-id", "project": target.project,
            "working_directory": "/runtime/legacy", "environment_file": "/runtime/staging.env",
            "profiles": target.value["compose"]["profiles"], "anchor_service": "odoo",
            "compose_files": ["/runtime/legacy.yaml"],
        }

        class Runner:
            commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                if command[:2] == ["test", "-f"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[:3] == ["docker", "network", "disconnect"]:
                    raise RuntimeError("alias transfer failed")
                raise AssertionError(command)

        runner = Runner()
        with mock.patch("operations.stack.inspect_runtime", return_value={"compose": legacy, "generation": "glegacy"}), mock.patch(
            "operations.stack._candidate_compose_identity", return_value={**legacy, "anchor_service": "odoo-staging"},
        ), mock.patch(
            "operations.stack._validated_legacy_compose_identity",
        ), mock.patch(
            "operations.stack._container_identifier", return_value="legacy-id",
        ), mock.patch("operations.stack._container_networks", return_value={
            default: {"Aliases": ["odoo-staging-app"]},
            ingress: {"Aliases": [f"{target.project}-odoo-1", "odoo", "odoo-staging"]},
        }), mock.patch(
            "operations.stack._network_alias_owners", return_value=["legacy-id"],
        ), self.assertRaisesRegex(RuntimeError, "alias transfer failed"):
            _adopt_staging_gateway(target, runner)
        self.assertFalse(any("gateway" == command[-1] for command in runner.commands))

    def test_gateway_maintenance_probe_requires_http_and_websocket_503(self) -> None:
        target = load_target("staging", HOST_TARGETS)

        class Runner:
            responses = [
                subprocess.CompletedProcess([], 0, "HTTP/1.1 503 Service Unavailable\nretry-after: 60\n", ""),
                subprocess.CompletedProcess([], 0, 'HTTP/1.1 503 Service Unavailable\n\n{"error":"maintenance"}\n', ""),
            ]

            commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                return self.responses.pop(0)

        runner = Runner()
        evidence = _probe_staging_gateway_maintenance(target, runner)
        self.assertEqual(
            set(evidence),
            {"schema", "status", "http_status", "websocket_status"},
        )
        self.assertEqual(evidence["status"], "passed")
        self.assertEqual(evidence["http_status"], 503)
        self.assertEqual(evidence["websocket_status"], 503)
        self.assertIn(
            "Origin: https://odoo-staging.unstaticlabs.com",
            runner.commands[1],
        )

    def test_gateway_maintenance_probe_waits_for_public_alias_propagation(self) -> None:
        target = load_target("staging", HOST_TARGETS)

        class Runner:
            responses = [
                subprocess.CompletedProcess([], 0, "HTTP/1.1 200 OK\n\n", ""),
                subprocess.CompletedProcess([], 0, "HTTP/1.1 400 Bad Request\n\n", ""),
                subprocess.CompletedProcess([], 0, "HTTP/1.1 503 Service Unavailable\nRetry-After: 60\n", ""),
                subprocess.CompletedProcess([], 0, 'HTTP/1.1 503 Service Unavailable\n\n{"error":"maintenance"}\n', ""),
            ]

            def run(self, command, *, check=True, input_text=None):
                return self.responses.pop(0)

        with mock.patch("operations.stack.time.sleep") as sleep:
            evidence = _probe_staging_gateway_maintenance(target, Runner())
        self.assertEqual(evidence["status"], "passed")
        sleep.assert_called_once_with(2)

    def test_legacy_rollback_starts_behind_the_stable_gateway(self) -> None:
        target = load_target("staging", HOST_TARGETS)
        legacy = {
            "project": target.project, "working_directory": "/runtime/legacy",
            "environment_file": "/runtime/staging.env", "profiles": [],
            "anchor_service": "odoo", "compose_files": ["/runtime/legacy.yaml"],
        }

        class Runner:
            commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                if command[:2] == ["docker", "ps"]:
                    return subprocess.CompletedProcess(command, 0, "legacy-id\n", "")
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = Runner()
        with mock.patch("operations.stack._gateway_container", return_value="gateway-id"), mock.patch(
            "operations.stack._candidate_compose_identity", return_value={**legacy, "anchor_service": "odoo-staging"},
        ), mock.patch(
            "operations.stack._validate_gateway_container",
        ), mock.patch(
            "operations.stack._network_alias_owners", return_value=["gateway-id"],
        ), mock.patch(
            "operations.stack._container_networks", return_value={
                target.value["compose"]["default_network"]: {"Aliases": ["odoo-staging-app"]},
                target.value["external_networks"]["ingress"]: {"Aliases": ["odoo-staging"]},
            },
        ), mock.patch("operations.stack._wait_compose_services"):
            _start_rollback_identity(target, runner, legacy)
        create = next(command for command in runner.commands if "up" in command and "--no-start" in command)
        start = next(command for command in runner.commands if "start" in command)
        self.assertIn("--force-recreate", create)
        self.assertIn("--no-deps", create)
        detach = ["docker", "network", "disconnect", "cloudflare", "legacy-id"]
        self.assertIn(detach, runner.commands)
        self.assertLess(runner.commands.index(create), runner.commands.index(detach))
        self.assertLess(runner.commands.index(detach), runner.commands.index(start))
        self.assertNotIn("gateway", create[create.index("up") + 1:])
        self.assertIn("odoo", start)
        self.assertTrue(all("--no-start" in command for command in runner.commands if "up" in command))
        import shutil
        if shutil.which("docker"):
            help_text = subprocess.check_output(["docker", "compose", "up", "--help"], text=True)
            for option in ("--no-start", "--no-deps", "--force-recreate"):
                self.assertIn(option, help_text)

    def test_production_generation_activates_restored_sign_secrets(self) -> None:
        target = load_target("production", TARGETS)
        names = generation_volume_names(target, "g20260902-a1b2c3d4")
        root = "/var/lib/usl-odoo/runtime/production/generations/g20260902-a1b2c3d4/sign-secrets"
        overlay = json.loads(
            _generation_overlay(
                names,
                sign_secret_root=root,
                service_names=target.value["services"],
            ),
        )
        services = overlay["services"]
        self.assertIn(root + "/step-ca:/home/step", services["usl-sign-step-ca"]["volumes"])
        self.assertIn(root + "/dss:/run/usl-sign-dss:ro", services["usl-sign-dss"]["volumes"])
        self.assertIn(root + "/odoo:/run/usl-sign:ro", services["odoo"]["volumes"])
        self.assertTrue(services["usl-sign-step-ca"]["env_file"][0]["required"])
        self.assertTrue(services["usl-sign-dss"]["env_file"][0]["required"])
        self.assertTrue(services["odoo"]["env_file"][0]["required"])

    def test_materialization_uses_source_repositories_and_fresh_target_volumes(self) -> None:
        source = load_target("production", TARGETS)
        target = load_target("staging", TARGETS)
        names = generation_volume_names(target, "g20260901-a1b2c3d4")
        command = _materialize_command(
            source,
            target,
            "backup@sha256:" + "a" * 64,
            "b" * 64,
            "g20260901-a1b2c3d4",
            "recovery-network",
            names,
            "/run/usl/source-backup.env",
        )
        joined = " ".join(command)
        self.assertIn(source.value["backup"]["durable_repository"], joined)
        self.assertIn(source.value["backup"]["cache_repository"], joined)
        self.assertIn(names["odoo_filestore"] + ":/target/odoo-data", joined)
        self.assertIn("/sign-secrets:/target/sign-secrets", joined)
        self.assertIn("USL_RESTORE_GENERATION_CONFIRMED=g20260901-a1b2c3d4", joined)
        self.assertIn("USL_TARGET_ENVIRONMENT=staging", joined)
        self.assertIn("--env-file /run/usl/source-backup.env", joined)

    def test_staging_backup_and_restore_share_persistent_local_repositories(self) -> None:
        staging = load_target("staging", TARGETS)
        production = load_target("production", TARGETS)
        names = generation_volume_names(staging, "g20260901-a1b2c3d4")
        backup = _cohort_command(staging, "backup-image", "push", [])
        restore = _materialize_command(
            staging, staging, "backup-image", "b" * 64,
            "g20260901-a1b2c3d4", "recovery-network", names, "/run/source.env",
        )
        production_restore = _materialize_command(
            production, staging, "backup-image", "b" * 64,
            "g20260901-a1b2c3d4", "recovery-network", names, "/run/source.env",
        )
        for repository in staging.value["backup"].values():
            for command in (backup, restore):
                self.assertIn(f"{repository}:{repository}", command)
                self.assertLess(command.index(f"{repository}:{repository}"), command.index("backup-image"))
            self.assertNotIn(f"{repository}:{repository}", production_restore)
        self.assertIn("--durable-snapshot", restore)
        self.assertIn("b" * 64, restore)

    def test_backup_v2_receipt_binds_exact_quiesced_staging_cohort(self) -> None:
        target = load_target("staging", TARGETS)
        value = backup_receipt()
        self.assertEqual(
            _backup_run_receipt(
                value,
                target="staging",
                run_id=value["run_id"],
                require_quiesced=True,
                expected_writer_services=[
                    target.value["services"][role]
                    for role in BACKUP_WRITER_SERVICE_ROLES
                ],
            )["sha256"],
            value["sha256"],
        )
        for mutation, message in (
            (("quiescence", "writer_services"), "quiescence"),
            (("qualification", "qualified_from_snapshot_id"), "cohort identity"),
        ):
            changed = json.loads(json.dumps(value))
            parent = changed
            for key in mutation[:-1]:
                parent = parent[key]
            parent[mutation[-1]] = [] if mutation[-1] == "writer_services" else "9" * 64
            if mutation[0] == "quiescence":
                changed["quiescence"]["sha256"] = __import__("hashlib").sha256(json.dumps(
                    {key: item for key, item in changed["quiescence"].items() if key != "sha256"},
                    sort_keys=True, separators=(",", ":"),
                ).encode()).hexdigest()
            changed["sha256"] = __import__("hashlib").sha256(json.dumps(
                {key: item for key, item in changed.items() if key != "sha256"},
                sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest()
            with self.assertRaisesRegex(RuntimeError, message):
                _backup_run_receipt(
                    changed,
                    target="staging",
                    run_id=value["run_id"],
                    require_quiesced=True,
                    expected_writer_services=[
                        target.value["services"][role]
                        for role in BACKUP_WRITER_SERVICE_ROLES
                    ],
                )

    def test_staging_checkpoint_receipt_rejects_tamper(self) -> None:
        target = load_target("staging", TARGETS)
        value = {
            "schema": "usl-staging-checkpoint/v1",
            "target": "staging",
            "attempt": "attempt-20260904-staging",
            "candidate_release": "a" * 64,
            "snapshot": "b" * 64,
            "cache_snapshot": "c" * 64,
            "baseline_generation": None,
            "baseline_release": "d" * 64,
            "baseline_runtime_sha256": "e" * 64,
            "upgrade_plan_sha256": "f" * 64,
            "prepare_receipt_sha256": "1" * 64,
            "maintenance_receipt_sha256": "2" * 64,
            "resources_sha256": "3" * 64,
            "controls_sha256": "4" * 64,
            "checkpointed_at": "2026-09-04T00:01:00Z",
            "status": "checkpointed",
        }
        value["sha256"] = __import__("hashlib").sha256(json.dumps(
            value, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        self.assertEqual(
            _staging_checkpoint_receipt(
                value, target=target, attempt=value["attempt"], release="a" * 64,
            )["snapshot"],
            "b" * 64,
        )
        changed = dict(value, baseline_runtime_sha256="9" * 64)
        with self.assertRaisesRegex(RuntimeError, "digest differs"):
            _staging_checkpoint_receipt(
                changed, target=target, attempt=value["attempt"], release="a" * 64,
            )

    def test_staging_reset_drift_returns_typed_no_touch_receipt(self) -> None:
        target = load_target("staging", TARGETS)
        intent = {
            "sha256": "a" * 64,
            "staging_baseline_generation": "gbase",
            "staging_baseline_release": "b" * 64,
            "staging_baseline_runtime_sha256": "c" * 64,
        }
        receipt = _staging_reset_deferred_receipt(
            target=target,
            admission={
                "attempt": "attempt-20260904-production",
                "release": "d" * 64,
            },
            intent=intent,
            observed={"generation": "gnewer"},
            observed_release="e" * 64,
            observed_runtime_sha256="f" * 64,
        )
        self.assertEqual(receipt["schema"], "usl-staging-reset-deferred/v1")
        self.assertEqual(receipt["status"], "deferred")
        self.assertEqual(receipt["reason"], "staging-advanced")
        self.assertEqual(receipt["baseline"]["runtime_sha256"], "c" * 64)
        self.assertEqual(receipt["observed"]["runtime_sha256"], "f" * 64)
        self.assertEqual(receipt["sha256"], __import__("hashlib").sha256(json.dumps(
            {key: value for key, value in receipt.items() if key != "sha256"},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()).hexdigest())

    def test_runtime_baseline_cas_binds_volumes_and_compose(self) -> None:
        runtime = {
            "generation": "gbase",
            "active_state": {"generation": "gbase", "network": "network-a"},
            "volumes": {"odoo_postgres": {"name": "db-a", "path": "/data/a"}},
            "compose": {"project": "staging", "compose_files": ["compose.yaml"]},
        }
        original = _runtime_baseline_sha256(runtime)
        changed = json.loads(json.dumps(runtime))
        changed["volumes"]["odoo_postgres"]["name"] = "db-b"
        self.assertNotEqual(original, _runtime_baseline_sha256(changed))
        changed = json.loads(json.dumps(runtime))
        changed["compose"]["compose_files"].append("different.json")
        self.assertNotEqual(original, _runtime_baseline_sha256(changed))

    def test_source_backup_secrets_use_stdin_and_never_argv(self) -> None:
        secret_values = {
            "AWS_ACCESS_KEY_ID": "access-secret",
            "AWS_SECRET_ACCESS_KEY": "private-secret",
            "RESTIC_PASSWORD": "durable-secret",
            "USL_BACKUP_CACHE_PASSWORD": "cache-secret",
        }
        raw = "".join(f"{key}={value}\n" for key, value in secret_values.items())
        source = mock.Mock(value={
            "secrets": {"env_file": "/prod/operations.env", "allowed_keys": list(secret_values)},
        })
        source_runner = mock.Mock()
        source_runner.run.return_value = subprocess.CompletedProcess([], 0, raw, "")
        target_runner = mock.Mock()
        target_runner.run.return_value = subprocess.CompletedProcess([], 0, "", "")
        _write_source_backup_environment(
            source, source_runner, mock.Mock(), target_runner, "/run/source.env",
        )
        command = target_runner.run.call_args.args[0]
        input_text = target_runner.run.call_args.kwargs["input_text"]
        self.assertFalse(any(value in " ".join(command) for value in secret_values.values()))
        self.assertTrue(all(value in input_text for value in secret_values.values()))

    def test_ordinary_staging_never_accepts_production_source(self) -> None:
        arguments = argparse.Namespace(
            target="staging", targets=TARGETS, action="reconcile-staging",
            source="production", checkpoint_receipt=None, candidate_release=None,
        )
        with self.assertRaisesRegex(RuntimeError, "must preserve staging data"):
            release_command(arguments)
        arguments.action = "reconcile"
        arguments.source = None
        with self.assertRaisesRegex(RuntimeError, "reconcile-staging"):
            release_command(arguments)

    def test_staging_reset_intent_response_loss_replays_exact_existing_receipt(self) -> None:
        configured = load_target("staging", TARGETS)
        runner = mock.Mock()
        target = mock.Mock(value=configured.value, runner=mock.Mock(return_value=runner))
        target.name = "staging"
        production_release = {"identity": "a" * 64}
        production_prepare = {
            "gitops_commit": "b" * 40,
            "sha256": "c" * 64,
            "upgrade_plan_sha256": "d" * 64,
        }
        existing = {
            "schema": "usl-staging-reset-intent/v1",
            "staging_target": "staging",
            "staging_baseline_generation": "gbase",
            "staging_baseline_release": "e" * 64,
            "staging_baseline_runtime_sha256": "f" * 64,
            "production_attempt": "attempt-20260904-prod",
            "production_release": "a" * 64,
            "gitops_commit": "b" * 40,
            "production_prepare_receipt_sha256": "c" * 64,
            "production_upgrade_plan_sha256": "d" * 64,
            "created_at": "2026-09-04T00:00:00Z",
            "status": "planned",
        }
        existing["sha256"] = __import__("hashlib").sha256(json.dumps(
            existing, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()

        def run(command, *, check=True, input_text=None):
            if command[:1] == ["cat"]:
                return subprocess.CompletedProcess(command, 0, json.dumps(existing), "")
            return subprocess.CompletedProcess(command, 0, "", "")

        runner.run.side_effect = run
        arguments = argparse.Namespace(
            action="staging-reset-intent", target="staging", targets=TARGETS,
            candidate_release=Path("/release.json"),
            prepare_receipt=Path("/prepare.json"),
            attempt_id="attempt-20260904-prod", output=Path("/intent.json"), json=True,
        )
        with (
            mock.patch("operations.stack.load_target", return_value=target),
            mock.patch("operations.stack._read_path", return_value="{}"),
            mock.patch("operations.stack.validate_release", return_value=production_release),
            mock.patch("operations.stack._prepare_receipt", return_value=production_prepare),
            mock.patch(
                "operations.stack.inspect_runtime",
                return_value={"generation": "gbase", "compose": {}},
            ),
            mock.patch(
                "operations.stack._release",
                return_value=({"identity": "e" * 64}, "1" * 64, "{}"),
            ),
            mock.patch("operations.stack._runtime_cas_sha256", return_value="f" * 64),
            mock.patch("operations.stack._write_remote") as write_remote,
        ):
            self.assertEqual(release_command(arguments), 0)
        write_remote.assert_not_called()

        mismatched = json.loads(json.dumps(existing))
        mismatched["staging_baseline_release"] = "9" * 64
        mismatched["sha256"] = __import__("hashlib").sha256(json.dumps(
            {key: item for key, item in mismatched.items() if key != "sha256"},
            sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        runner.run.side_effect = lambda command, **kwargs: subprocess.CompletedProcess(
            command, 0, json.dumps(mismatched) if command[:1] == ["cat"] else "", "",
        )
        with (
            mock.patch("operations.stack.load_target", return_value=target),
            mock.patch("operations.stack._read_path", return_value="{}"),
            mock.patch("operations.stack.validate_release", return_value=production_release),
            mock.patch("operations.stack._prepare_receipt", return_value=production_prepare),
            mock.patch("operations.stack.inspect_runtime", return_value={"generation": "gbase", "compose": {}}),
            mock.patch("operations.stack._release", return_value=({"identity": "e" * 64}, "1" * 64, "{}")),
            mock.patch("operations.stack._runtime_cas_sha256", return_value="f" * 64),
            self.assertRaisesRegex(RuntimeError, "existing staging reset intent differs"),
        ):
            release_command(arguments)

    def test_prepared_quiescence_receipt_can_recover_the_exact_writer_set(self) -> None:
        target = load_target("staging", TARGETS)
        services = [
            target.value["services"][role]
            for role in BACKUP_WRITER_SERVICE_ROLES
        ]
        receipt = _backup_quiescence_receipt(
            target="staging",
            run_id="attempt-20260904-crash",
            baseline="a" * 64,
            services=services,
            status="prepared",
            prepared_at="2026-09-04T00:00:00Z",
            stopped_at=None,
        )
        self.assertEqual(
            _validate_backup_quiescence_receipt(
                receipt,
                target="staging",
                run_id="attempt-20260904-crash",
                services=services,
            )["status"],
            "prepared",
        )
        changed = json.loads(json.dumps(receipt))
        changed["writer_services"] = list(reversed(services))
        changed["sha256"] = __import__("hashlib").sha256(json.dumps(
            {key: item for key, item in changed.items() if key != "sha256"},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()).hexdigest()
        with self.assertRaisesRegex(RuntimeError, "identity differs"):
            _validate_backup_quiescence_receipt(
                changed,
                target="staging",
                run_id="attempt-20260904-crash",
                services=services,
            )
        reversed_time = _backup_quiescence_receipt(
            target="staging",
            run_id="attempt-20260904-crash",
            baseline="a" * 64,
            services=services,
            status="quiesced",
            prepared_at="2026-09-04T00:00:01Z",
            stopped_at="2026-09-04T00:00:00Z",
        )
        with self.assertRaisesRegex(RuntimeError, "phase order"):
            _validate_backup_quiescence_receipt(
                reversed_time,
                target="staging",
                run_id="attempt-20260904-crash",
                services=services,
            )

    def test_resume_staging_accepts_pre_stop_receipt_after_runner_crash(self) -> None:
        configured = load_target("staging", TARGETS)
        services = [
            configured.value["services"][role]
            for role in BACKUP_WRITER_SERVICE_ROLES
        ]
        receipt = _backup_quiescence_receipt(
            target="staging",
            run_id="attempt-20260904-crash",
            baseline="a" * 64,
            services=services,
            status="prepared",
            prepared_at="2026-09-04T00:00:00Z",
            stopped_at=None,
        )

        class Runner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                if command[:1] == ["cat"] and command[-1].endswith("/operation.lock/owner.json"):
                    return subprocess.CompletedProcess(command, 1, "", "")
                if command[:2] == ["test", "-d"] and command[-1].endswith("/operation.lock"):
                    return subprocess.CompletedProcess(command, 1, "", "")
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = Runner()
        target = mock.Mock(value=configured.value, runner=mock.Mock(return_value=runner))
        target.name = "staging"
        runtime = {
            "compose": {
                "project": "usl-odoo-staging-main",
                "working_directory": "/release",
                "environment_file": "/runtime.env",
                "compose_files": ["/release/compose.yaml"],
            },
        }
        arguments = argparse.Namespace(
            action="resume-staging",
            target="staging",
            targets=TARGETS,
            attempt_id=receipt["run_id"],
            backup_receipt=None,
            quiescence_receipt=Path("/runtime/prepared.json"),
            json=True,
        )
        with (
            mock.patch("operations.stack.load_target", return_value=target),
            mock.patch("operations.stack._read_path", return_value=json.dumps(receipt)),
            mock.patch("operations.stack.inspect_runtime", return_value=runtime),
            mock.patch("operations.stack._runtime_cas_sha256", return_value="a" * 64),
        ):
            self.assertEqual(release_command(arguments), 0)
        recovery = next(command for command in runner.commands if "up" in command)
        self.assertIn("--no-recreate", recovery)
        self.assertIn("--no-deps", recovery)
        self.assertEqual(recovery[-len(services):], services)

    def test_release_cli_exposes_crash_recovery_quiescence_receipt(self) -> None:
        arguments = build_parser().parse_args([
            "release",
            "resume-staging",
            "--target",
            "staging",
            "--attempt-id",
            "attempt-20260904-crash",
            "--quiescence-receipt",
            "/runtime/prepared.json",
        ])
        self.assertEqual(arguments.action, "resume-staging")
        self.assertEqual(arguments.quiescence_receipt, Path("/runtime/prepared.json"))

    def test_resume_staging_rejects_pre_stop_receipt_after_baseline_change(self) -> None:
        configured = load_target("staging", TARGETS)
        services = [
            configured.value["services"][role]
            for role in BACKUP_WRITER_SERVICE_ROLES
        ]
        receipt = _backup_quiescence_receipt(
            target="staging",
            run_id="attempt-20260904-crash",
            baseline="a" * 64,
            services=services,
            status="prepared",
            prepared_at="2026-09-04T00:00:00Z",
            stopped_at=None,
        )
        runner = mock.Mock()
        def no_existing_lock(command, *, check=True, input_text=None):
            if command[:1] == ["cat"] and command[-1].endswith("/operation.lock/owner.json"):
                return subprocess.CompletedProcess(command, 1, "", "")
            if command[:2] == ["test", "-d"] and command[-1].endswith("/operation.lock"):
                return subprocess.CompletedProcess(command, 1, "", "")
            return subprocess.CompletedProcess(command, 0, "", "")
        runner.run.side_effect = no_existing_lock
        target = mock.Mock(value=configured.value, runner=mock.Mock(return_value=runner))
        target.name = "staging"
        arguments = argparse.Namespace(
            action="resume-staging",
            target="staging",
            targets=TARGETS,
            attempt_id=receipt["run_id"],
            backup_receipt=None,
            quiescence_receipt=Path("/runtime/prepared.json"),
            json=True,
        )
        with (
            mock.patch("operations.stack.load_target", return_value=target),
            mock.patch("operations.stack._read_path", return_value=json.dumps(receipt)),
            mock.patch("operations.stack.inspect_runtime", return_value={"compose": {}}),
            mock.patch("operations.stack._runtime_cas_sha256", return_value="b" * 64),
            self.assertRaisesRegex(RuntimeError, "baseline differs"),
        ):
            release_command(arguments)
        self.assertFalse(any("up" in call.args[0] for call in runner.run.call_args_list))

    def test_crash_recovery_refuses_a_different_operation_lock_owner(self) -> None:
        target = load_target("staging", TARGETS)
        run_id = "attempt-20260904-crash"
        services = [target.value["services"][role] for role in BACKUP_WRITER_SERVICE_ROLES]
        receipt = _backup_quiescence_receipt(
            target="staging", run_id=run_id, baseline="a" * 64,
            services=services, status="prepared",
            prepared_at="2026-09-04T00:00:00Z", stopped_at=None,
        )
        owner = {
            "schema": "usl-operation-lock/v1",
            "target": "staging",
            "operation": "backup",
            "run_id": "attempt-20260904-other",
            "started_at": "2026-09-04T00:00:00Z",
        }
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, json.dumps(owner), "")
        with self.assertRaisesRegex(RuntimeError, "another operation"):
            _recover_interrupted_backup_lock(
                target, runner, run_id=run_id, quiescence=receipt,
            )
        self.assertFalse(any(call.args[0][:1] == ["rm"] for call in runner.run.call_args_list))

    def test_crash_recovery_refuses_an_unproven_matching_lock(self) -> None:
        target = load_target("staging", TARGETS)
        run_id = "attempt-20260904-crash"
        services = [target.value["services"][role] for role in BACKUP_WRITER_SERVICE_ROLES]
        receipt = _backup_quiescence_receipt(
            target="staging", run_id=run_id, baseline="a" * 64,
            services=services, status="prepared",
            prepared_at="2026-09-04T00:00:00Z", stopped_at=None,
        )
        owner = {
            "schema": "usl-operation-lock/v1",
            "target": "staging",
            "operation": "backup",
            "run_id": run_id,
            "started_at": "2026-09-04T00:00:00Z",
        }

        class Runner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                if command[-1].endswith("/operation.lock/owner.json"):
                    return subprocess.CompletedProcess(command, 0, json.dumps(owner), "")
                if command[:1] == ["cat"]:
                    return subprocess.CompletedProcess(command, 1, "", "")
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = Runner()
        with self.assertRaisesRegex(RuntimeError, "unproven"):
            _recover_interrupted_backup_lock(
                target, runner, run_id=run_id, quiescence=receipt,
            )
        self.assertFalse(any(command[:1] == ["rm"] for command in runner.commands))

    def test_crash_recovery_removes_only_exact_proven_backup_lock(self) -> None:
        target = load_target("staging", TARGETS)
        run_id = "attempt-20260904-crash"
        services = [target.value["services"][role] for role in BACKUP_WRITER_SERVICE_ROLES]
        receipt = _backup_quiescence_receipt(
            target="staging", run_id=run_id, baseline="a" * 64,
            services=services, status="prepared",
            prepared_at="2026-09-04T00:00:00Z", stopped_at=None,
        )
        owner = {
            "schema": "usl-operation-lock/v1",
            "target": "staging",
            "operation": "backup",
            "run_id": run_id,
            "started_at": "2026-09-04T00:00:00Z",
        }

        class Runner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                if command[-1].endswith("/operation.lock/owner.json") and command[0] == "cat":
                    return subprocess.CompletedProcess(command, 0, json.dumps(owner), "")
                if command[-1].endswith("/quiesced.json") and command[0] == "cat":
                    return subprocess.CompletedProcess(command, 1, "", "")
                if command[-1].endswith("/prepared.json") and command[0] == "cat":
                    return subprocess.CompletedProcess(command, 0, json.dumps(receipt), "")
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = Runner()
        self.assertTrue(_recover_interrupted_backup_lock(
            target, runner, run_id=run_id, quiescence=receipt,
        ))
        lock = target.value["state_directory"] + "/operation.lock"
        self.assertIn(["rm", "-f", lock + "/owner.json"], runner.commands)
        self.assertIn(["rmdir", lock], runner.commands)

    def test_generation_resource_failure_removes_every_partial_resource(self) -> None:
        target = load_target("staging", TARGETS)
        generation = "g20260904-partial"

        class Runner:
            def __init__(self):
                self.commands = []
                self.creates = 0

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                if command[:3] == ["docker", "volume", "inspect"]:
                    return subprocess.CompletedProcess(command, 1, "", "")
                if command[:3] == ["docker", "volume", "create"]:
                    self.creates += 1
                    if self.creates == 2:
                        raise RuntimeError("injected volume creation failure")
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = Runner()
        with self.assertRaisesRegex(RuntimeError, "injected volume"):
            _create_generation_resources(target, runner, generation)
        created = [
            command[-1]
            for command in runner.commands
            if command[:3] == ["docker", "volume", "create"]
        ]
        removed = [
            command[-1]
            for command in runner.commands
            if command[:3] == ["docker", "volume", "rm"]
        ]
        self.assertEqual(removed, created[:1])

    def test_generation_network_failure_removes_all_new_volumes_and_paths(self) -> None:
        target = load_target("staging", TARGETS)
        generation = "g20260904-network"

        class Runner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                if command[:3] in (
                    ["docker", "volume", "inspect"],
                    ["docker", "network", "inspect"],
                ):
                    return subprocess.CompletedProcess(command, 1, "", "")
                if command[:3] == ["docker", "network", "create"]:
                    raise RuntimeError("injected network creation failure")
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = Runner()
        with self.assertRaisesRegex(RuntimeError, "injected network"):
            _create_generation_resources(target, runner, generation)
        created = {
            command[-1]
            for command in runner.commands
            if command[:3] == ["docker", "volume", "create"]
        }
        removed = {
            command[-1]
            for command in runner.commands
            if command[:3] == ["docker", "volume", "rm"]
        }
        self.assertEqual(removed, created)
        self.assertTrue(any(command[:2] == ["rmdir", "--"] for command in runner.commands))

    def test_runtime_cas_binds_rendered_compose_and_release_manifest(self) -> None:
        target = mock.Mock()
        runtime = {
            "compose": {
                "project": "staging",
                "working_directory": "/release",
                "environment_file": "/runtime.env",
                "compose_files": ["/release/compose.yaml"],
            },
        }
        release = {"identity": "a" * 64}
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess(
            [], 0, json.dumps({"services": {"odoo": {"image": "first"}}}), "",
        )
        with mock.patch(
            "operations.stack._release",
            return_value=(release, "b" * 64, "{}"),
        ), mock.patch("operations.stack._mcp_runtime_authority", return_value=None):
            first = _runtime_cas_sha256(target, runner, runtime)
            runner.run.return_value = subprocess.CompletedProcess(
                [], 0, json.dumps({"services": {"odoo": {"image": "second"}}}), "",
            )
            second = _runtime_cas_sha256(target, runner, runtime)
        self.assertNotEqual(first, second)

    def test_runtime_cas_normalizes_replaced_mcp_authority_file(self) -> None:
        target = mock.Mock()
        runtime = {"compose": {"project": "staging", "working_directory": "/release", "environment_file": "/runtime.env", "compose_files": ["/release/compose.yaml", "/authorities/old.json"]}, "volumes": {"odoo": {"name": "data", "path": "/data"}}}
        normalized = {**runtime["compose"], "compose_files": ["/release/compose.yaml", "/authorities/current.json"]}
        runner = mock.Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, '{"services":{"odoo":{"image":"stable"}}}', '')
        with mock.patch("operations.stack._release", return_value=({"identity":"a"*64}, "b"*64, "{}")), mock.patch("operations.stack._mcp_runtime_authority", return_value=None), mock.patch("operations.stack._with_mcp_runtime_authority", return_value=normalized):
            before = _runtime_cas_sha256(target, runner, runtime)
            after = _runtime_cas_sha256(target, runner, {**runtime, "compose": normalized})
            self.assertEqual(before, after)
            changed = _runtime_cas_sha256(target, runner, {**runtime, "volumes": {"odoo": {"name": "other", "path": "/other"}}})
            self.assertNotEqual(before, changed)

    def test_runtime_cas_rejects_running_mcp_outside_gitops_authority(self) -> None:
        target = load_target("staging", TARGETS)
        image = "ghcr.io/unstaticlabs/odoo-mcp@sha256:" + "a" * 64
        authority = {"image": image, "sha256": "b" * 64}
        runtime = {
            "compose": {
                "project": "staging", "working_directory": "/release",
                "environment_file": "/runtime.env", "profiles": [],
                "anchor_service": "odoo", "compose_files": ["/release/compose.yaml"],
            },
            "containers": [{
                "Service": target.value["services"]["mcp"],
                "ID": "mcp-container", "State": "running",
            }],
        }
        release = {"identity": "c" * 64}
        runner = mock.Mock()

        def run(command, **_kwargs):
            if command[:3] == ["docker", "inspect", "mcp-container"]:
                return subprocess.CompletedProcess(command, 0, image + "\n", "")
            return subprocess.CompletedProcess(
                command, 0, json.dumps({"services": {"odoo-mcp": {"image": image}}}), "",
            )

        runner.run.side_effect = run
        with (
            mock.patch("operations.stack._release", return_value=(release, "d" * 64, "{}")),
            mock.patch("operations.stack._mcp_runtime_authority", return_value=authority) as authority_reader,
            mock.patch(
                "operations.stack._with_mcp_runtime_authority",
                side_effect=lambda _target, _runner, identity, _authority: identity,
            ),
        ):
            running_identity = _runtime_cas_sha256(target, runner, runtime)
            self.assertRegex(running_identity, r"[0-9a-f]{64}")
            runtime["containers"][0]["State"] = "exited"
            self.assertEqual(_runtime_cas_sha256(target, runner, runtime), running_identity)
            authority_reader.assert_called_with(target)
            authority["image"] = "ghcr.io/unstaticlabs/odoo-mcp@sha256:" + "e" * 64
            with self.assertRaisesRegex(RuntimeError, "differs from GitOps authority"):
                _runtime_cas_sha256(target, runner, runtime)

    def test_staging_oauth_copy_resumes_mcp_after_copy_failure(self) -> None:
        target = load_target("staging", TARGETS)
        current = {
            "compose": {
                "project": "staging",
                "working_directory": "/release",
                "environment_file": "/runtime.env",
                "compose_files": ["/release/compose.yaml"],
            },
            "volumes": {"mcp_oauth": {"name": "old-oauth"}},
        }

        class Runner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                if command[:3] == ["docker", "volume", "inspect"]:
                    name = command[3]
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        json.dumps({"Mountpoint": f"/volumes/{name}"}),
                        "",
                    )
                if command and command[0] == "python3":
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        json.dumps({"files": 1, "bytes": 10, "sha256": "a" * 64}),
                        "",
                    )
                if command and command[0] == "rsync" and "-aHAXS" in command:
                    raise RuntimeError("injected OAuth copy failure")
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = Runner()
        with self.assertRaisesRegex(RuntimeError, "injected OAuth"):
            _preserve_staging_environment_state(
                target, runner, current, {"mcp_oauth": "new-oauth"},
            )
        self.assertTrue(any("stop" in command for command in runner.commands))
        resume = next(command for command in runner.commands if "up" in command)
        self.assertIn("--no-recreate", resume)
        self.assertIn("--no-deps", resume)
        self.assertEqual(resume[-1], target.value["services"]["mcp"])

    def test_staging_oauth_copy_binds_identical_source_and_destination_trees(self) -> None:
        target = load_target("staging", TARGETS)
        current = {
            "compose": {
                "project": "staging",
                "working_directory": "/release",
                "environment_file": "/runtime.env",
                "compose_files": ["/release/compose.yaml"],
            },
            "volumes": {"mcp_oauth": {"name": "old-oauth"}},
        }
        identity = {"files": 3, "bytes": 144, "sha256": "a" * 64}

        class Runner:
            def __init__(self):
                self.commands = []

            def run(self, command, *, check=True, input_text=None):
                self.commands.append(command)
                if command[:3] == ["docker", "volume", "inspect"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        json.dumps({"Mountpoint": f"/volumes/{command[3]}"}),
                        "",
                    )
                if command and command[0] == "python3":
                    return subprocess.CompletedProcess(command, 0, json.dumps(identity), "")
                return subprocess.CompletedProcess(command, 0, "", "")

        runner = Runner()
        result = _preserve_staging_environment_state(
            target, runner, current, {"mcp_oauth": "new-oauth"},
        )
        self.assertEqual(result["status"], "preserved")
        # Execute the generated verifier: mocks alone cannot detect invalid Python.
        program = next(command[2] for command in runner.commands if command[0] == "python3")
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "oauth.sqlite").write_bytes(b"vault-fixture")
            verified = subprocess.run(
                ["python3", "-c", program, directory],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(json.loads(verified.stdout)["files"], 1)
            self.assertEqual(json.loads(verified.stdout)["bytes"], 13)
        self.assertEqual(result["mcp_oauth"]["source"], identity)
        self.assertEqual(result["mcp_oauth"]["destination"], identity)
        self.assertFalse(any("production" in " ".join(command) for command in runner.commands))


class SessionStorePreservationTests(unittest.TestCase):
    """A rollout must not sign every person out of Odoo, and must prove it did not.

    Materialization restores only ``filestore/<database>`` into the candidate's
    brand-new data volume, so Odoo's ``sessions`` directory has to be carried
    over explicitly or every signed-in person lands back on Pocket ID.  Copying
    it is not the claim that matters, though: the claim is that the people who
    were signed in before cutover are still signed in after it, and only the
    generation that went live can answer that.
    """

    current = {"volumes": {"odoo_filestore": {"name": "old-odoo-data"}}}
    volumes = {"odoo_filestore": "new-odoo-data"}
    # Two people signed in, plus the throwaway sessions the uptime probe mints.
    carried = ["a" * 64, "b" * 64]

    @staticmethod
    def _survey(identities, **counts) -> dict:
        return {
            "present": True,
            "files": counts.get("files", 40),
            "unreadable": counts.get("unreadable", 0),
            "authenticated": len(identities),
            "anonymous": counts.get("anonymous", 38),
            "anonymous_stale": counts.get("anonymous_stale", 0),
            "identities": list(identities),
        }

    def _runner(self, *, present=True, surveys=None, pruned=6, fail=""):
        """A host that answers the survey, the prune and the copy."""
        answers = list(surveys) if surveys is not None else [
            self._survey(self.carried, anonymous=38, anonymous_stale=36),
            self._survey(self.carried, files=4, anonymous=2),
        ]
        if not present:
            answers = [{**self._survey([]), "present": False}]
        commands: list[list[str]] = []

        class Runner:
            def run(self, command, *, check=True, input_text=None):
                commands.append(command)
                if fail and command[0] == fail:
                    # The failure a real runner raises for a failed command.
                    raise OperationsError(f"injected {fail} failure")
                if command[:3] == ["docker", "volume", "inspect"]:
                    return subprocess.CompletedProcess(
                        command, 0, json.dumps({"Mountpoint": f"/volumes/{command[3]}"}), "",
                    )
                if command[:2] == ["python3", "-c"] and "survey" in command[2]:
                    return subprocess.CompletedProcess(
                        command, 0, json.dumps(answers.pop(0)), "",
                    )
                if command[:2] == ["python3", "-c"] and "removed" in command[2]:
                    return subprocess.CompletedProcess(
                        command, 0, json.dumps({"removed": pruned}), "",
                    )
                return subprocess.CompletedProcess(command, 0, "", "")

        return Runner(), commands

    def test_live_sessions_are_copied_into_the_candidate_generation(self) -> None:
        runner, commands = self._runner()
        result = _preserve_session_store(runner, self.current, self.volumes)
        self.assertEqual(result["status"], "preserved")
        self.assertEqual(result["identities"], self.carried)
        self.assertEqual(result["sessions"]["source"]["authenticated"], 2)
        self.assertEqual(result["sessions"]["destination"]["authenticated"], 2)
        copy = next(command for command in commands if command[0] == "rsync")
        self.assertEqual(copy[-2:], [
            "/volumes/old-odoo-data/sessions/", "/volumes/new-odoo-data/sessions/",
        ])
        self.assertIn("--delete", copy)
        # The candidate directory must belong to Odoo's own runtime identity
        # before Odoo reads it, whichever user materialization left behind.
        created = next(command for command in commands if command[0] == "install")
        self.assertEqual(
            created,
            ["install", "-d", "-m", "0700", "-o", "1000", "-g", "1000", "--",
             "/volumes/new-odoo-data/sessions"],
        )

    def test_the_abandoned_probe_sessions_are_left_behind(self) -> None:
        # Anything that reaches Odoo without signing in gets a session file, and
        # the uptime probe reaches it once a minute forever.  The rollout drops
        # the ones nobody has touched, and only from the candidate.
        runner, commands = self._runner(pruned=36)
        result = _preserve_session_store(runner, self.current, self.volumes)
        self.assertEqual(result["sessions"]["pruned"], 36)
        prune = [
            command for command in commands
            if command[:2] == ["python3", "-c"] and "removed" in command[2]
        ]
        self.assertEqual(len(prune), 1)
        self.assertEqual(prune[0][3], "/volumes/new-odoo-data/sessions")

    def test_the_outgoing_store_is_never_pruned(self) -> None:
        # It is the rollback target: this release must leave it exactly as found.
        runner, commands = self._runner()
        _preserve_session_store(runner, self.current, self.volumes)
        for command in commands:
            if command[:2] == ["python3", "-c"] and "removed" in command[2]:
                self.assertNotIn("old-odoo-data", command[3])

    def test_a_copy_onto_the_live_store_itself_is_refused(self) -> None:
        # ``--delete`` against the outgoing store would destroy the sessions.
        runner, commands = self._runner()
        result = _preserve_session_store(
            runner, self.current, {"odoo_filestore": "old-odoo-data"},
        )
        self.assertEqual(result["status"], "unchanged")
        self.assertFalse(any(command[0] == "rsync" for command in commands))

    def test_missing_source_directory_is_reported_without_copying(self) -> None:
        runner, commands = self._runner(present=False)
        result = _preserve_session_store(runner, self.current, self.volumes)
        self.assertEqual(result["status"], "absent")
        self.assertIsNone(result["sessions"])
        self.assertFalse(any(command[0] == "rsync" for command in commands))

    def test_a_copy_failure_reports_evidence_instead_of_failing_the_release(self) -> None:
        # Session continuity is convenience state, not an integrity control:
        # signing people out is better than refusing a qualified rollout.
        for step in ("docker", "install", "rsync", "python3"):
            with self.subTest(step=step):
                runner, _ = self._runner(fail=step)
                result = _preserve_session_store(runner, self.current, self.volumes)
                self.assertEqual(result["status"], "failed")
                self.assertIn(f"injected {step} failure", result["detail"])
                self.assertIsNone(result["sessions"])

    def test_a_plain_builtin_failure_is_caught_despite_the_shadowed_name(self) -> None:
        # ``operations.runtime`` shadows ``RuntimeError`` with a subclass, so
        # catching that name alone would let an ordinary failure escape.
        class Runner:
            def run(self, command, *, check=True, input_text=None):
                raise RuntimeError("plain failure")

        result = _preserve_session_store(Runner(), self.current, self.volumes)
        self.assertEqual(result["status"], "failed")
        self.assertIn("plain failure", result["detail"])

    def test_a_copy_that_dropped_somebody_is_named_rather_than_claimed_preserved(self) -> None:
        runner, _ = self._runner(surveys=[
            self._survey(self.carried),
            self._survey(self.carried[:1]),
        ])
        result = _preserve_session_store(runner, self.current, self.volumes)
        self.assertEqual(result["status"], "diverged")

    def test_a_rotated_session_id_is_not_mistaken_for_a_lost_session(self) -> None:
        # Odoo rotates a live session's id every few hours and keeps only its
        # leading identifier, so the activated store holds the same identifiers
        # under different file names.  Comparing identifiers is what makes the
        # check survive an ordinary rotation.
        receipt = {"status": "preserved", "identities": list(self.carried)}
        runner, _ = self._runner(surveys=[
            self._survey([*self.carried, "c" * 64], files=6, anonymous=3),
        ])
        result = _verify_session_store_activation(runner, self.volumes, receipt)
        self.assertEqual(result["status"], "preserved")
        self.assertEqual(result["activated"]["signed_out"], 0)
        self.assertEqual(result["activated"]["authenticated"], 3)

    def test_a_person_the_live_generation_lost_is_reported(self) -> None:
        # This is the whole point: a copy into a volume proves nothing, and
        # "I had to sign in again after the upgrade" has to be answerable from
        # the release's own evidence.
        receipt = {"status": "preserved", "identities": list(self.carried)}
        runner, _ = self._runner(surveys=[
            self._survey(self.carried[:1]),
            self._survey(self.carried[:1]),
        ])
        result = _verify_session_store_activation(runner, self.volumes, receipt)
        self.assertEqual(result["status"], "lost")
        self.assertEqual(result["activated"]["signed_out"], 1)

    def test_a_session_caught_mid_rotation_is_not_reported_as_signed_out(self) -> None:
        # The live store is being written to while it is read.  Odoo removes a
        # rotating session's old file before writing the new one, so a single
        # walk can step through the gap; a second walk finds the session again.
        receipt = {"status": "preserved", "identities": list(self.carried)}
        runner, commands = self._runner(surveys=[
            self._survey(self.carried[:1]),
            self._survey(self.carried),
        ])
        result = _verify_session_store_activation(runner, self.volumes, receipt)
        self.assertEqual(result["status"], "preserved")
        self.assertEqual(result["activated"]["signed_out"], 0)
        surveys = [
            command for command in commands
            if command[:2] == ["python3", "-c"] and "survey" in command[2]
        ]
        self.assertEqual(len(surveys), 2)

    def test_the_store_is_read_once_when_everybody_is_accounted_for(self) -> None:
        receipt = {"status": "preserved", "identities": list(self.carried)}
        runner, commands = self._runner(surveys=[self._survey(self.carried)])
        _verify_session_store_activation(runner, self.volumes, receipt)
        surveys = [
            command for command in commands
            if command[:2] == ["python3", "-c"] and "survey" in command[2]
        ]
        self.assertEqual(len(surveys), 1)

    def test_a_diverged_copy_keeps_its_name_after_activation(self) -> None:
        # ``diverged`` already says the copy dropped somebody; overwriting it
        # with ``lost`` would erase where they went.
        receipt = {"status": "diverged", "identities": list(self.carried)}
        runner, _ = self._runner(surveys=[
            self._survey(self.carried[:1]),
            self._survey(self.carried[:1]),
        ])
        result = _verify_session_store_activation(runner, self.volumes, receipt)
        self.assertEqual(result["status"], "diverged")
        self.assertEqual(result["activated"]["signed_out"], 1)

    def test_an_unreadable_live_store_is_unverified_rather_than_preserved(self) -> None:
        receipt = {"status": "preserved", "identities": list(self.carried), "activated": None}
        runner, _ = self._runner(fail="python3")
        result = _verify_session_store_activation(runner, self.volumes, receipt)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("injected python3 failure", result["detail"])
        self.assertIsNone(result["activated"])

    def test_an_unreadable_live_store_does_not_soften_a_diverged_copy(self) -> None:
        # "we did not look" must never overwrite "the copy dropped somebody".
        receipt = {"status": "diverged", "identities": list(self.carried), "activated": None}
        runner, _ = self._runner(fail="python3")
        result = _verify_session_store_activation(runner, self.volumes, receipt)
        self.assertEqual(result["status"], "diverged")
        self.assertIsNone(result["activated"])

    def test_nothing_is_verified_when_nothing_was_carried(self) -> None:
        for status in ("skipped", "unchanged", "absent", "failed"):
            with self.subTest(status=status):
                receipt = {"status": status, "identities": []}
                runner, commands = self._runner()
                result = _verify_session_store_activation(runner, self.volumes, receipt)
                self.assertEqual(result["status"], status)
                self.assertEqual(commands, [])
        self.assertIsNone(_verify_session_store_activation(object(), self.volumes, None))

    def test_the_generated_programs_survey_and_prune_a_real_store(self) -> None:
        # Mocked runners cannot detect a broken inline program, and they cannot
        # detect one that deletes the wrong file either.
        def session_id(seed: str) -> str:
            return (hashlib.sha256(seed.encode()).hexdigest() * 2)[:86]

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / ODOO_SESSION_STORE_DIRECTORY
            now = 1_000_000.0
            written = {}
            for seed, uid, age in (
                ("signed-in", 5, 30.0),
                ("signed-in-idle", 8, 200_000.0),
                ("handshake", None, 10.0),
                ("abandoned-probe", None, 7200.0),
            ):
                sid = session_id(seed)
                path = root / sid[:2] / sid
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({"uid": uid}), encoding="utf-8")
                os.utime(path, (now - age, now - age))
                written[seed] = path
            corrupt = root / "zz" / ("z" * 86)
            corrupt.parent.mkdir(parents=True, exist_ok=True)
            corrupt.write_text("not json", encoding="utf-8")
            os.utime(corrupt, (now - 99_999, now - 99_999))
            # Valid JSON that is not a session object: the prune refuses to
            # delete it, so the survey must not count it as one it will.
            not_an_object = root / "yy" / ("y" * 86)
            not_an_object.parent.mkdir(parents=True, exist_ok=True)
            not_an_object.write_text("[]", encoding="utf-8")
            os.utime(not_an_object, (now - 99_999, now - 99_999))

            cutoff = repr(now - SESSION_STORE_ANONYMOUS_GRACE_SECONDS)

            def survey(path: Path) -> dict:
                completed = subprocess.run(
                    ["python3", "-c", SESSION_STORE_SURVEY_PROGRAM, str(path), cutoff,
                     str(ODOO_SESSION_IDENTIFIER_BYTES)],
                    capture_output=True, text=True, check=True,
                )
                return json.loads(completed.stdout)

            before = survey(root)
            self.assertTrue(before["present"])
            self.assertEqual(before["authenticated"], 2)
            self.assertEqual(before["anonymous"], 2)
            self.assertEqual(before["unreadable"], 2)
            # Exactly the files the prune is about to remove.
            self.assertEqual(before["anonymous_stale"], 1)
            self.assertEqual(before["identities"], sorted({
                hashlib.sha256(
                    written[seed].name[:ODOO_SESSION_IDENTIFIER_BYTES].encode(),
                ).hexdigest()
                for seed in ("signed-in", "signed-in-idle")
            }))

            pruned = subprocess.run(
                ["python3", "-c", SESSION_STORE_PRUNE_PROGRAM, str(root), cutoff],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(json.loads(pruned.stdout), {"removed": 1})
            after = survey(root)
            # Everyone who was signed in is still signed in; only the probe's
            # abandoned session went, and the file it could not read stayed.
            self.assertEqual(after["identities"], before["identities"])
            self.assertTrue(written["signed-in-idle"].exists())
            self.assertTrue(written["handshake"].exists())
            self.assertFalse(written["abandoned-probe"].exists())
            self.assertTrue(corrupt.exists())
            self.assertTrue(not_an_object.exists())
            self.assertEqual(after["anonymous_stale"], 0)

            missing = survey(Path(directory) / "absent")
            self.assertFalse(missing["present"])
            self.assertEqual(missing["files"], 0)

    def test_the_identifier_length_tracks_the_one_odoo_actually_stores(self) -> None:
        # An upstream catch-up that changes this would silently turn every
        # rotation into a reported sign-out, and every release into a false
        # alarm.  Read it from Odoo rather than trusting the copy of it here.
        session = Path(__file__).resolve().parents[2] / "odoo" / "http" / "session.py"
        declared = re.search(
            r"^STORED_SESSION_BYTES = (\d+)$",
            session.read_text(encoding="utf-8"),
            re.MULTILINE,
        )
        self.assertIsNotNone(declared, "Odoo no longer declares STORED_SESSION_BYTES")
        self.assertEqual(int(declared.group(1)), ODOO_SESSION_IDENTIFIER_BYTES)

    def test_sessions_never_enter_the_backup_repository(self) -> None:
        # The capture reads the whole Odoo data volume but copies only the
        # filestore, so session material stays out of restic and out of any
        # cross-environment restore.
        source = Path(cohort.__file__).read_text(encoding="utf-8")
        self.assertIn('Path("/source/odoo-data/filestore") / odoo_database', source)
        self.assertNotIn("/source/odoo-data/sessions", source)
        self.assertNotIn("/target/odoo-data/sessions", source)

    def test_release_evidence_carries_no_session_material(self) -> None:
        # ``res.device.log`` stores a session identifier, but a release receipt
        # is written, replayed and read by more things than Odoo is.  Digests
        # answer the same question and are worth nothing if they leak.
        runner, _ = self._runner()
        result = _preserve_session_store(runner, self.current, self.volumes)
        for identity in result["identities"]:
            self.assertRegex(identity, r"\A[0-9a-f]{64}\Z")
        self.assertIn("hashlib.sha256", SESSION_STORE_SURVEY_PROGRAM)
        self.assertNotIn("path.name[:identifier_bytes])", SESSION_STORE_SURVEY_PROGRAM)


if __name__ == "__main__":
    unittest.main()
