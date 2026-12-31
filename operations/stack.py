"""Single operator interface for USL runtime lifecycle and recovery."""

from __future__ import annotations

import argparse
# ``operations.runtime`` deliberately shadows ``RuntimeError`` with its own
# subclass, so a plain builtin failure has to be named through ``builtins``.
import builtins
import copy
import hashlib
import io
import json
import os
import re
import secrets
import sys
import textwrap
import time
from contextlib import ExitStack, contextmanager, redirect_stdout, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from operations import backup_maintenance
from operations import historical_capture
from operations import host_filesystem
from operations import staging_lifecycle as lifecycle
from operations import staging_wake_oidc as wake_oidc
from operations import upgrade_preservation
from operations.cohort import (
    SCHEMA as RECOVERY_COHORT_SCHEMA,
)
from operations.cohort import (
    STATE_SCHEMA as RECOVERY_STATE_SCHEMA,
)
from operations.cohort import (
    CohortError as RecoveryCohortError,
)
from operations.cohort import (
    select_latest_recovery_snapshot,
)
from operations.cohort import (
    validate_manifest as validate_cohort_manifest,
)
from operations.control_manifest import (
    ODOO_CONTROL_SQL,
    PAPERLESS_CONTROL_SQL,
    RELEASE_DEFINITIONS_SQL,
    ControlManifestError,
    release_definitions_digest,
    validate_restore,
    validate_recovery_restore,
    validate_workflow_failures,
    workflow_failure_sql,
)
from operations.cron_policy import (
    INVENTORY_SQL as CRON_INVENTORY_SQL,
)
from operations.cron_policy import (
    CronPolicyError,
    render_odoo_apply_script,
)
from operations.cron_policy import (
    parse as parse_cron_policy,
)
from operations.cron_policy import (
    validate_runtime as validate_cron_runtime,
)
from operations.module_release import (
    ModuleReleaseError,
    derive_legacy_upgrade_plan,
    derive_upgrade_plan,
    validate_upgrade_plan,
)
from operations.oidc_admission import CLIENT_PROBE_SCRIPT
from operations.plan_evidence import (
    PlanEvidenceError,
)
from operations.plan_evidence import (
    sign as sign_upgrade_plan,
)
from operations.plan_evidence import (
    verify as verify_upgrade_plan,
)
from operations.release_controller import (
    ReleaseControllerError,
)
from operations.release_controller import (
    abort as abort_release_state,
)
from operations.release_controller import (
    parse as parse_release_state,
)
from operations.release_manifest import ReleaseManifestError
from operations.release_manifest import validate as validate_release
from operations.release_status import observe as observe_release_status
from operations.runtime import (
    MCP_RETAINED_LEDGER_SCAN,
    RuntimeError,
    Target,
    compose_command,
    compose_identity,
    effective_volumes,
    inspect_runtime,
    load_target,
    read_active_release,
    read_active_state,
    validate_secret_text,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TARGETS = ROOT / "operations/targets"
VOLUME_LOGICAL_NAMES = {
    "odoo_postgres": "postgres-data",
    "odoo_filestore": "odoo-data",
    "paperless_postgres": "paperless-postgres-data",
    "paperless_broker": "paperless-broker-data",
    "paperless_media": "paperless-media",
    "paperless_data": "paperless-data",
    "paperless_trash": "paperless-trash",
    "paperless_consume": "paperless-consume",
    "paperless_export": "paperless-export",
    "mcp_oauth": "odoo-mcp-oauth-data",
    "receipt_control": "receipt-control",
}
VOLUME_RUNTIME_SERVICE_KEYS = {
    "odoo_postgres": "odoo_db",
    "odoo_filestore": "odoo",
    "paperless_postgres": "paperless_db",
    "paperless_broker": "paperless_broker",
    "paperless_media": "paperless",
    "paperless_data": "paperless",
    "paperless_trash": "paperless",
    "paperless_consume": "paperless",
    "paperless_export": "paperless",
    "mcp_oauth": "mcp",
    "receipt_control": "receipt_fetcher",
}
RELEASE_IMAGE_SERVICES = {
    "distribution": ("odoo", "odoo-upgrade"),
    "paperless": (
        "paperless-model-preflight",
        "paperless-webserver",
        "paperless-access-init",
        "paperless-identity-init",
    ),
    "sign-dss": ("usl-sign-dss",),
    "receipt-fetcher": ("usl-receipt-fetcher",),
    "receipt-egress": ("usl-receipt-egress",),
    "renderer": ("usl-document-renderer",),
}
RELEASE_RUNTIME_SERVICES = {
    "distribution": "odoo",
    "paperless": "paperless",
    "sign-dss": "sign",
    "receipt-fetcher": "receipt_fetcher",
    "receipt-egress": "receipt_egress",
    "renderer": "renderer",
}
MINIMUM_FREE_BYTES = 2 * 1024**3
CAPACITY_WARNING_BYTES = 8 * 1024**3
RESTORE_SAFETY_RESERVE_BYTES = 15 * 1024**3
RESOURCE_FIELDS = {
    "cpus",
    "cpu_shares",
    "mem_limit",
    "mem_reservation",
    "memswap_limit",
    "mem_swappiness",
    "oom_score_adj",
    "pids_limit",
}
BACKUP_WRITER_SERVICE_ROLES = ("odoo", "paperless", "mcp", "sign", "sign_ca")
# An online capture pauses only what cannot be copied while it runs: the Step CA
# Badger database, and Sign, which writes to the material that goes with it.
BACKUP_ONLINE_PAUSE_SERVICE_ROLES = ("sign", "sign_ca")
BACKUP_CAPTURE_MODES = ("online", "quiesced")
GENERATION_NAME = re.compile(r"g[a-z0-9][a-z0-9-]{0,30}\Z")
# Odoo runs as this fixed unprivileged identity inside the distribution image.
ODOO_RUNTIME_UID = "1000"
ODOO_RUNTIME_GID = "1000"
# Odoo keeps its HTTP session store beside the filestore, under the Odoo data
# directory.  Materialization restores only ``filestore/<database>``, so this
# directory has to be carried between generations explicitly.
ODOO_SESSION_STORE_DIRECTORY = "sessions"
# A session file is named after its session id.  Odoo rotates that id every few
# hours but keeps the leading bytes, which is also what ``res.device.log``
# stores to identify the device.  Whole session ids therefore differ between two
# points in time for the same signed-in person; the identifier does not, so it
# is the only thing a rollout can compare to prove nobody was signed out.
ODOO_SESSION_IDENTIFIER_BYTES = 42
# Anything that reaches Odoo without signing in is given a session file, and
# the uptime probe reaches it once a minute and never comes back.  Those files
# are landfill within seconds, but Odoo only reaps them after a week, so
# production carries thousands of them.  A rollout keeps only the recent ones,
# which are the in-flight Pocket ID handshakes it must not interrupt.
SESSION_STORE_ANONYMOUS_GRACE_SECONDS = 3600
# Local capture directories that the fixed release launcher creates under the
# state directory.  Production runs are named after their release attempt;
# staging runs are the attempt itself.
CAPTURE_ATTEMPT = re.compile(r"intent-[0-9a-f]{48}\Z")
PRODUCTION_CAPTURE_PREFIXES = ("release-pre-", "release-candidate-", "release-admitted-")
STAGING_CAPTURE_KEEP = 1
# A named Docker volume, so the cache lives on the Docker data root and not on
# the root filesystem. It holds only restic index and metadata copies.
RESTIC_CACHE_VOLUME_PREFIX = "usl-odoo-restic-cache-"
# A daily recovery proof captures production as proof-daily-<16 hex>. The
# proof restores from Restic, never from this directory, so a qualified
# capture is a local duplicate of its remote snapshots. Each one is about
# 2.3 GB on the root filesystem of the Odoo host, which filled it on
# 2026-11-19. ``cleanup apply`` keeps the newest qualified capture and the
# capture of the usable recovery anchor; every other qualified capture goes.
# The newest one stays because a proof qualifies its capture before it
# restores. Every successful backup then deletes all older captures, the
# anchor's included, so no local copy survives the loss of the remote
# repositories.
PROOF_CAPTURE = re.compile(r"proof-daily-[0-9a-f]{16}\Z")
PROOF_CAPTURE_KEEP = 1
UNFINISHED_RELEASE_STATUSES = frozenset({"running", "failed"})
RELEASE_RUN_STATE = re.compile(r"release-[0-9a-f]{64}\.json\Z")
GIT_COMMIT = re.compile(r"[0-9a-f]{40}\Z")
RELEASE_ATTEMPT = re.compile(r"[a-z0-9][a-z0-9._-]{7,63}\Z")
RECOVERY_PROOF_ID = re.compile(r"[a-z0-9][a-z0-9-]{7,23}\Z")
RECOVERY_PROOF_OWNER = "usl-disposable-recovery-proof"
RECOVERY_PROOF_FAILURE_STAGES = (
    "backup-qualified",
    "resources-created",
    "materialized",
    "runtime-started",
    "validated",
    "cleanup",
    "cas-verified",
    "final-write",
)
RECOVERY_PROOF_MAX_SECONDS = 1800
RECOVERY_PROOF_CLEANUP_RESERVE_SECONDS = 120
RECOVERY_PROOF_RUNTIME_ROLES = (
    "odoo", "paperless", "paperless_broker", "paperless_gotenberg",
    "paperless_tika", "mcp", "renderer", "sign", "sign_ca",
)


# The websocket health probe is asked again this many times, this far apart.
WEBSOCKET_PROBE_ATTEMPTS = 6
WEBSOCKET_PROBE_PAUSE_SECONDS = 5


def _report(operation: str, phase: str, status: str, detail: str = "") -> None:
    """Write concise operator progress without contaminating JSON stdout."""
    suffix = f": {detail}" if detail else ""
    print(f"usl-stack [{operation}] {phase}: {status}{suffix}", file=sys.stderr, flush=True)


def _capacity_detail(available: int) -> str:
    gib = available / 1024**3
    if available < MINIMUM_FREE_BYTES:
        return f"{gib:.1f} GiB free; below the 2 GiB safety floor"
    if available < CAPACITY_WARNING_BYTES:
        return f"CRITICAL CAPACITY WARNING: {gib:.1f} GiB free; cleanup is required after this operation"
    return f"{gib:.1f} GiB free"


def _container_networks(runner, container: str) -> dict:
    raw = runner.run(
        ["docker", "inspect", container, "--format", "{{json .NetworkSettings.Networks}}"],
    ).stdout
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise RuntimeError("container network inventory is invalid") from error
    if not isinstance(value, dict):
        raise RuntimeError("container network inventory is invalid")
    return value


def _container_identifier(runner, container: str) -> str:
    identifier = runner.run(
        ["docker", "inspect", container, "--format", "{{.Id}}"],
    ).stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{64}", identifier):
        raise RuntimeError("container identity is invalid")
    return identifier


def _network_alias_owners(runner, network: str, alias: str) -> list[str]:
    raw = runner.run(
        ["docker", "network", "inspect", network, "--format", "{{json .Containers}}"],
    ).stdout
    try:
        containers = json.loads(raw)
    except json.JSONDecodeError as error:
        raise RuntimeError("ingress network inventory is invalid") from error
    if not isinstance(containers, dict):
        raise RuntimeError("ingress network inventory is invalid")
    owners = []
    for container in containers:
        networks = _container_networks(runner, container)
        aliases = (networks.get(network) or {}).get("Aliases") or []
        if alias in aliases:
            owners.append(container)
    return sorted(owners)


def _gateway_container(target, runner) -> str | None:
    containers = runner.run(
        [
            "docker", "ps", "-a",
            "--no-trunc",
            "--filter", f"label=com.docker.compose.project={target.project}",
            "--filter", "label=com.docker.compose.service=gateway",
            "--format", "{{.ID}}",
        ],
    ).stdout.splitlines()
    if len(containers) > 1:
        raise RuntimeError("staging gateway container identity is ambiguous")
    return containers[0] if containers else None


def _gateway_service_hash(runner, identity: dict) -> str:
    """Return Compose's exact hash for one rendered gateway identity."""
    lines = runner.run(
        compose_command(identity, ["config", "--hash", "gateway"]),
    ).stdout.splitlines()
    fields = lines[0].split() if len(lines) == 1 else []
    if (
        len(fields) != 2
        or fields[0] != "gateway"
        or not re.fullmatch(r"[0-9a-f]{64}", fields[1])
    ):
        raise RuntimeError("gateway Compose hash evidence is invalid")
    return fields[1]


def _gateway_semantic_contract(target, runner, identity: dict) -> tuple[str, str, str, dict]:
    """Hash the rendered gateway while binding its config mount by content."""
    raw = runner.run(
        compose_command(identity, ["config", "--format", "json"]),
    ).stdout
    try:
        rendered = json.loads(raw)
        gateway = rendered["services"]["gateway"]
        volumes = gateway["volumes"]
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        raise RuntimeError("gateway rendered configuration is invalid") from error
    if not isinstance(gateway, dict) or not isinstance(volumes, list):
        raise RuntimeError("gateway rendered configuration is invalid")
    config_mounts = [
        volume for volume in volumes
        if isinstance(volume, dict)
        and volume.get("target") == "/etc/nginx/usl-gateway.conf"
    ]
    if len(config_mounts) != 1:
        raise RuntimeError("gateway configuration mount identity is ambiguous")
    config_mount = config_mounts[0]
    source = config_mount.get("source")
    if config_mount.get("type") != "bind" or not isinstance(source, str) or not source.startswith("/"):
        raise RuntimeError("gateway configuration mount is invalid")
    digest_fields = runner.run(["sha256sum", "--", source]).stdout.split()
    if len(digest_fields) < 1 or not re.fullmatch(r"[0-9a-f]{64}", digest_fields[0]):
        raise RuntimeError("gateway configuration content digest is invalid")
    normalized = copy.deepcopy(gateway)
    normalized_mount = next(
        volume for volume in normalized["volumes"]
        if volume.get("target") == "/etc/nginx/usl-gateway.conf"
    )
    normalized_mount["source"] = f"sha256:{digest_fields[0]}"
    semantic_hash = hashlib.sha256(json.dumps(
        normalized, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    return semantic_hash, digest_fields[0], source, gateway


def _gateway_semantic_hash(target, runner, identity: dict) -> str:
    return _gateway_semantic_contract(target, runner, identity)[0]


def _compose_duration_nanoseconds(value: object) -> int:
    if value in (None, 0):
        return 0
    if not isinstance(value, str):
        raise RuntimeError("gateway healthcheck duration is invalid")
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(ns|us|ms|s|m|h)", value)
    if not match:
        raise RuntimeError("gateway healthcheck duration is invalid")
    scale = {
        "ns": 1,
        "us": 1_000,
        "ms": 1_000_000,
        "s": 1_000_000_000,
        "m": 60_000_000_000,
        "h": 3_600_000_000_000,
    }
    return int(float(match.group(1)) * scale[match.group(2)])


def _memory_swappiness_matches(runner, actual: object, expected: object) -> bool:
    """Compare swappiness while respecting the Docker host's cgroup model.

    Docker accepts ``--memory-swappiness`` on a cgroup-v2 host but explicitly
    discards it and reports ``MemorySwappiness: null``.  Treat that exact
    engine-normalized state as equivalent; retain an exact comparison on
    cgroup v1, where the setting is enforceable.
    """
    expected_value = int(expected or 0)
    if actual == expected_value:
        return True
    if actual is not None:
        return False
    cgroup_version = runner.run(
        ["docker", "info", "--format", "{{.CgroupVersion}}"],
    ).stdout.strip()
    if cgroup_version not in {"1", "2"}:
        raise RuntimeError("Docker cgroup capability evidence is invalid")
    return cgroup_version == "2"


def _with_stable_gateway_config(target, runner, identity: dict) -> dict:
    """Pin staging gateway configuration to a persistent content identity."""
    if target.value["environment"] != "staging":
        return identity
    semantic_hash, config_digest, source, _gateway = _gateway_semantic_contract(
        target, runner, identity,
    )
    content = runner.run(["cat", source]).stdout
    if hashlib.sha256(content.encode()).hexdigest() != config_digest:
        raise RuntimeError("gateway configuration changed while it was captured")
    gateway_root = f"{Path(target.value['state_directory']).parents[1]}/gateway/staging"
    config_root = f"{gateway_root}/configs/{config_digest}"
    config_path = f"{config_root}/gateway.conf"
    overlay_path = f"{config_root}/compose.gateway.json"
    runner.run(["install", "-d", "-m", "0755", config_root])
    _write_remote(target, runner, config_path, content, "0444")
    overlay = {
        "services": {
            "gateway": {
                "volumes": [{
                    "type": "bind",
                    "source": config_path,
                    "target": "/etc/nginx/usl-gateway.conf",
                    "read_only": True,
                }],
            },
        },
    }
    _write_remote(
        target, runner, overlay_path,
        json.dumps(overlay, indent=2, sort_keys=True) + "\n", "0444",
    )
    stable = {**identity, "compose_files": [*identity["compose_files"], overlay_path]}
    stable_hash, stable_digest, stable_source, _stable_gateway = _gateway_semantic_contract(
        target, runner, stable,
    )
    if (
        stable_hash != semantic_hash
        or stable_digest != config_digest
        or stable_source != config_path
    ):
        raise RuntimeError("content-addressed gateway configuration differs")
    return stable


def _gateway_labeled_identity(target, runner, labels: dict, canonical_identity: dict) -> dict:
    """Recover the immutable Compose identity that created the running gateway."""
    config_files = [
        item for item in labels.get("com.docker.compose.project.config_files", "").split(",")
        if item
    ]
    env_files = [
        item for item in labels.get("com.docker.compose.project.environment_file", "").split(",")
        if item
    ]
    working_directory = labels.get("com.docker.compose.project.working_dir")
    state_prefix = target.value["state_directory"].rstrip("/") + "/"
    canonical_working = canonical_identity["working_directory"]
    relative_working = target.value["compose"]["canonical"]["working_directory"]
    working_suffix = "/" + relative_working
    canonical_prefix = canonical_working.removesuffix(working_suffix)
    running_prefix = (
        working_directory.removesuffix(working_suffix)
        if isinstance(working_directory, str) and working_directory.endswith(working_suffix)
        else ""
    )
    snapshot_prefix = re.compile(
        r"/var/lib/usl-odoo/gitops-runs/[0-9a-f]{40}\.[A-Za-z0-9._-]+",
    )
    canonical_static = {
        path for path in canonical_identity["compose_files"]
        if path.startswith(canonical_working + "/")
    }
    relative_static = {
        path.removeprefix(canonical_working + "/") for path in canonical_static
    }
    running_static = {
        f"{working_directory}/{path}" for path in relative_static
    }
    gateway_root = f"{Path(target.value['state_directory']).parents[1]}/gateway/staging"
    generation_pattern = GENERATION_NAME.pattern.removesuffix(r"\Z")
    dynamic_patterns = (
        re.compile(re.escape(state_prefix) + r"generations/" + generation_pattern + r"/compose\.(?:generation|resources)\.json"),
        re.compile(re.escape(state_prefix) + r"authorities/mcp-[0-9a-f]{64}\.json"),
        re.compile(re.escape(gateway_root) + r"/configs/[0-9a-f]{64}/compose\.gateway\.json"),
    )
    if (
        not config_files
        or len(config_files) != len(set(config_files))
        or not all(path.startswith("/") for path in config_files)
        or not relative_static
        or not running_static.issubset(config_files)
        or any(
            path not in running_static
            and not any(pattern.fullmatch(path) for pattern in dynamic_patterns)
            for path in config_files
        )
        or env_files != canonical_identity["environment_file"].split(",")
        or (working_directory != canonical_working
        and running_prefix != canonical_prefix
        and not snapshot_prefix.fullmatch(running_prefix))
    ):
        raise RuntimeError("running gateway Compose identity is invalid")
    return {
        **canonical_identity,
        "working_directory": working_directory,
        "environment_file": ",".join(env_files),
        "compose_files": config_files,
    }


def _validate_gateway_container(
    target,
    runner,
    container: str,
    canonical_identity: dict,
    generation_identity: dict | None = None,
) -> None:
    try:
        inspected = json.loads(runner.run(
            ["docker", "inspect", container, "--format", "{{json .}}"],
        ).stdout)
        labels = inspected["Config"]["Labels"]
        state = inspected["State"]
        host = inspected["HostConfig"]
        mounts = inspected["Mounts"]
    except json.JSONDecodeError as error:
        raise RuntimeError("staging gateway container evidence is invalid") from error
    except (KeyError, TypeError) as error:
        raise RuntimeError("staging gateway container evidence is invalid") from error
    _gateway_labeled_identity(
        target, runner, labels, canonical_identity,
    )
    running_hash = labels.get("com.docker.compose.config-hash", "")
    if not re.fullmatch(r"[0-9a-f]{64}", running_hash):
        raise RuntimeError("running gateway Compose hash is invalid")
    semantic_hash, config_digest, _canonical_source, canonical_gateway = _gateway_semantic_contract(
        target, runner, canonical_identity,
    )
    canonical_hash = _gateway_service_hash(runner, canonical_identity)
    if generation_identity is not None:
        generation_contract = _gateway_semantic_contract(
            target, runner, generation_identity,
        )
        if generation_contract[0] != semantic_hash:
            raise RuntimeError("generation gateway semantic configuration differs")
        if _gateway_service_hash(runner, generation_identity) != canonical_hash:
            raise RuntimeError("generation gateway Compose hash differs")
    runtime_digest_fields = runner.run([
        "docker", "exec", container, "sha256sum", "--",
        "/etc/nginx/usl-gateway.conf",
    ]).stdout.split()
    if (
        len(runtime_digest_fields) < 1
        or not re.fullmatch(r"[0-9a-f]{64}", runtime_digest_fields[0])
        or runtime_digest_fields[0] != config_digest
    ):
        raise RuntimeError("running gateway configuration content differs")
    config_mounts = [
        mount for mount in mounts
        if isinstance(mount, dict) and mount.get("Destination") == "/etc/nginx/usl-gateway.conf"
    ]
    marker_mounts = [
        mount for mount in mounts
        if isinstance(mount, dict) and mount.get("Destination") == "/run/usl-gateway"
    ]
    expected_marker = f"{Path(target.value['state_directory']).parents[1]}/gateway/staging"
    expected_logging = canonical_gateway.get("logging") or {}
    expected_health = canonical_gateway.get("healthcheck") or {}
    actual_health = inspected["Config"].get("Healthcheck") or {}
    health_matches = (
        actual_health.get("Test") == expected_health.get("test")
        and actual_health.get("Interval", 0)
        == _compose_duration_nanoseconds(expected_health.get("interval"))
        and actual_health.get("Timeout", 0)
        == _compose_duration_nanoseconds(expected_health.get("timeout"))
        and actual_health.get("StartPeriod", 0)
        == _compose_duration_nanoseconds(expected_health.get("start_period"))
        and actual_health.get("Retries", 0) == expected_health.get("retries", 0)
    )
    expected_tmpfs = {}
    for item in canonical_gateway.get("tmpfs") or []:
        if not isinstance(item, str) or ":" not in item:
            raise RuntimeError("canonical gateway tmpfs configuration is invalid")
        destination, options = item.split(":", 1)
        expected_tmpfs[destination] = options
    if (
        inspected["Config"].get("Image") != canonical_gateway.get("image")
        or inspected["Config"].get("Cmd") != canonical_gateway.get("command")
        or (canonical_gateway.get("entrypoint") is not None
        and inspected["Config"].get("Entrypoint") != canonical_gateway["entrypoint"])
        or not health_matches
        or host.get("ReadonlyRootfs") is not True
        or (host.get("RestartPolicy") or {}).get("Name") != "unless-stopped"
        or host.get("NanoCpus") != int(float(canonical_gateway.get("cpus", 0)) * 1_000_000_000)
        or host.get("CpuShares") != canonical_gateway.get("cpu_shares", 0)
        or host.get("Memory") != int(canonical_gateway.get("mem_limit", 0))
        or host.get("MemoryReservation") != int(canonical_gateway.get("mem_reservation", 0))
        or host.get("MemorySwap") != int(canonical_gateway.get("memswap_limit", 0))
        or not _memory_swappiness_matches(
            runner,
            host.get("MemorySwappiness"),
            canonical_gateway.get("mem_swappiness", 0),
        )
        or host.get("OomScoreAdj") != canonical_gateway.get("oom_score_adj", 0)
        or host.get("PidsLimit") != canonical_gateway.get("pids_limit")
        or sorted(host.get("SecurityOpt") or [])
        != sorted(canonical_gateway.get("security_opt") or [])
        or (host.get("LogConfig") or {}).get("Type") != expected_logging.get("driver")
        or (host.get("LogConfig") or {}).get("Config") != expected_logging.get("options")
        or (host.get("Tmpfs") or {}) != expected_tmpfs
        or len(config_mounts) != 1
        or config_mounts[0].get("Type") != "bind"
        or config_mounts[0].get("RW") is not False
        or len(marker_mounts) != 1
        or marker_mounts[0].get("Type") != "bind"
        or marker_mounts[0].get("Source") != expected_marker
        or marker_mounts[0].get("RW") is not False
    ):
        raise RuntimeError("running gateway semantic configuration differs")
    networks = _container_networks(runner, container)
    ingress = target.value["external_networks"]["ingress"]
    default_network = target.value["compose"]["default_network"]
    ingress_aliases = (networks.get(ingress) or {}).get("Aliases") or []
    backend_aliases = (networks.get(default_network) or {}).get("Aliases") or []
    if (
        labels.get("com.docker.compose.project") != target.project
        or labels.get("com.docker.compose.service") != "gateway"
        or set(networks) != {ingress, default_network}
        or "odoo-staging" not in ingress_aliases
        or "gateway" not in backend_aliases
        or state.get("Running") is not True
        or state.get("Health", {}).get("Status") != "healthy"
    ):
        raise RuntimeError("staging gateway ownership or health differs")


def _validate_stable_gateway_generation(
    target, runner, canonical_identity: dict, generation_identity: dict,
) -> None:
    """Prove that a release cannot create or reconfigure the staging gateway."""
    if target.value["environment"] != "staging":
        return
    gateway = _gateway_container(target, runner)
    if not gateway:
        raise RuntimeError("staging release requires the stable gateway")
    _validate_gateway_container(
        target, runner, gateway, canonical_identity, generation_identity,
    )


def _probe_staging_gateway_maintenance(target, runner) -> dict:
    endpoint = target.value["endpoints"]["odoo"].rstrip("/")
    if endpoint != "https://odoo-staging.unstaticlabs.com":
        raise RuntimeError("staging public ingress endpoint differs")
    # Cloudflared and its origin connection pool may briefly retain the legacy
    # container after Docker transfers the public network alias.  Admission is
    # still fail-closed, but allow that bounded propagation window instead of
    # treating the first stale origin response as a release failure.
    last_observation = {
        "http_status": None,
        "http_retry_after": False,
        "websocket_status": None,
        "websocket_maintenance": False,
    }
    for attempt in range(30):
        nonce = str(time.time_ns())
        common = [
            "curl", "--silent", "--show-error", "--include", "--http1.1",
            "--max-time", "15", "--header", "Cache-Control: no-cache",
        ]
        http = runner.run(
            [*common, f"{endpoint}/web/health?maintenance_probe={nonce}"],
            check=False,
        )
        websocket = runner.run(
            [
                *common,
                "--header", "Connection: Upgrade",
                "--header", "Upgrade: websocket",
                "--header", f"Origin: {endpoint}",
                "--header", "Sec-WebSocket-Version: 13",
                "--header", "Sec-WebSocket-Key: dXNsLW1haW50ZW5hbmNlIQ==",
                f"{endpoint}/websocket?maintenance_probe={nonce}",
            ],
            check=False,
        )
        http_lines = http.stdout.splitlines()
        websocket_lines = websocket.stdout.splitlines()
        http_status = http_lines[0] if http_lines else ""
        websocket_status = websocket_lines[0] if websocket_lines else ""
        last_observation = {
            "http_status": 503 if " 503 " in http_status else None,
            "http_retry_after": "retry-after: 60" in http.stdout.lower(),
            "websocket_status": 503 if " 503 " in websocket_status else None,
            "websocket_maintenance": '"error":"maintenance"' in websocket.stdout,
        }
        if (
            not http.returncode
            and not websocket.returncode
            and http_lines
            and websocket_lines
            and " 503 " in http_lines[0]
            and last_observation["http_retry_after"]
            and " 503 " in websocket_lines[0]
            and '"error":"maintenance"' in websocket.stdout
        ):
            return {
                "schema": "usl-staging-gateway-maintenance/v1",
                "http_status": 503,
                "websocket_status": 503,
                "status": "passed",
            }
        if attempt < 29:
            time.sleep(2)
    raise RuntimeError(
        "staging gateway maintenance was not admitted over HTTP and WebSocket "
        "within the bounded propagation window; last observation: "
        + json.dumps(last_observation, sort_keys=True),
    )


def _wait_legacy_staging_origin(
    runner, container: str, *, timeout: float = 120.0, interval: float = 2.0,
) -> dict:
    """Wait for the exact restarted legacy Odoo container to become healthy."""
    deadline = time.monotonic() + timeout
    last = {"status": "unknown", "running": False, "health": "unknown"}
    while True:
        result = runner.run(
            ["docker", "inspect", container, "--format", "{{json .State}}"],
            check=False,
        )
        if result.returncode == 0:
            try:
                state = json.loads(result.stdout)
            except json.JSONDecodeError as error:
                raise RuntimeError("legacy staging origin state is invalid") from error
            health = (state.get("Health") or {}).get("Status")
            last = {
                "status": state.get("Status"),
                "running": state.get("Running"),
                "health": health,
            }
            if state.get("Running") is True and health == "healthy":
                return last
            if state.get("Status") in {"dead", "exited", "removing"}:
                raise RuntimeError(
                    "legacy staging origin entered a terminal state: "
                    + json.dumps(last, sort_keys=True),
                )
        if time.monotonic() >= deadline:
            raise RuntimeError(
                "legacy staging origin did not become healthy within "
                f"{int(timeout)} seconds: " + json.dumps(last, sort_keys=True),
            )
        time.sleep(interval)


def _restore_legacy_ingress(target, runner, candidate_identity: dict, legacy: str, aliases: list[str]) -> None:
    # Keep the stable gateway serving maintenance until the legacy origin is
    # genuinely ready. Docker start/restart returning only proves PID startup.
    gateway = _gateway_container(target, runner)
    runner.run(["docker", "start", legacy])
    try:
        _wait_legacy_staging_origin(runner, legacy)
    except Exception as error:
        if gateway:
            _validate_gateway_container(target, runner, gateway, candidate_identity)
            if _network_alias_owners(
                runner, target.value["external_networks"]["ingress"], "odoo-staging",
            ) != [gateway]:
                raise RuntimeError(
                    "legacy staging rollback failed and maintenance gateway lost ingress",
                ) from error
            _probe_staging_gateway_maintenance(target, runner)
        raise RuntimeError(
            "legacy staging rollback origin is not healthy; maintenance gateway remains active",
        ) from error
    if gateway:
        runner.run(
            compose_command(candidate_identity, ["rm", "--stop", "--force", "gateway"]),
        )
    ingress = target.value["external_networks"]["ingress"]
    networks = _container_networks(runner, legacy)
    if ingress not in networks:
        command = ["docker", "network", "connect"]
        for alias in aliases:
            command.extend(("--alias", alias))
        runner.run([*command, ingress, legacy])
    if _network_alias_owners(runner, ingress, "odoo-staging") != [legacy]:
        raise RuntimeError("legacy staging ingress could not be restored")


def _refresh_legacy_staging_origin(target, runner, legacy: str) -> None:
    """Terminate Cloudflared's legacy origin connection after alias transfer."""
    ingress = target.value["external_networks"]["ingress"]
    default_network = target.value["compose"]["default_network"]
    runner.run(["docker", "restart", "--time", "30", legacy])
    _wait_legacy_staging_origin(runner, legacy)
    networks = _container_networks(runner, legacy)
    backend_aliases = (networks.get(default_network) or {}).get("Aliases") or []
    if ingress in networks or "odoo-staging-app" not in backend_aliases:
        raise RuntimeError("legacy staging origin changed networks during gateway handoff")


def _adopt_staging_gateway(target, runner) -> dict:
    """Transfer first-v3 ingress to the stable gateway before writers stop."""
    adoption = target.value["compose"].get("adoption")
    if target.name != "staging" or adoption is None:
        raise RuntimeError("stable gateway adoption is staging-only")
    marker = f"{Path(target.value['state_directory']).parents[1]}/gateway/staging/maintenance"
    if runner.run(["test", "-f", marker], check=False).returncode:
        raise RuntimeError("stable gateway adoption requires the maintenance marker")
    current = inspect_runtime(target, runner)
    identity = current["compose"]
    candidate_identity = _candidate_compose_identity(target, runner, identity)
    legacy_anchor = adoption["legacy_anchor_service"]
    if identity.get("anchor_service") != legacy_anchor:
        gateway = _gateway_container(target, runner)
        if not gateway:
            raise RuntimeError("canonical staging has no stable gateway")
        _validate_gateway_container(target, runner, gateway, candidate_identity)
        maintenance = _probe_staging_gateway_maintenance(target, runner)
        return {**maintenance, "adoption": "already-canonical"}

    _validated_legacy_compose_identity(
        target,
        runner,
        _recorded_compose_identity(identity),
        current["generation"],
    )
    legacy = _container_identifier(runner, identity["container_id"])
    ingress = target.value["external_networks"]["ingress"]
    default_network = target.value["compose"]["default_network"]
    networks = _container_networks(runner, legacy)
    backend_aliases = (networks.get(default_network) or {}).get("Aliases") or []
    ingress_aliases = (networks.get(ingress) or {}).get("Aliases") or []
    expected_ingress_aliases = sorted({f"{target.project}-odoo-1", "odoo", "odoo-staging"})
    if "odoo-staging-app" not in backend_aliases:
        raise RuntimeError("legacy staging backend alias is missing")
    owners = _network_alias_owners(runner, ingress, "odoo-staging")
    already_adopted = legacy not in owners
    if not already_adopted and (owners != [legacy] or sorted(ingress_aliases) != expected_ingress_aliases):
        raise RuntimeError("legacy staging ingress aliases differ from the adoption contract")
    if already_adopted:
        gateway = _gateway_container(target, runner)
        if gateway:
            try:
                _validate_gateway_container(target, runner, gateway, candidate_identity)
                if runner.run(
                    ["docker", "exec", gateway, "test", "-f", "/run/usl-gateway/maintenance"],
                    check=False,
                ).returncode:
                    raise RuntimeError("stable staging gateway did not mount the maintenance marker")
                if owners != [gateway]:
                    raise RuntimeError("stable staging gateway does not uniquely own public ingress")
                if ingress in _container_networks(runner, legacy):
                    raise RuntimeError("legacy staging retained public ingress")
            except RuntimeError:
                # A partial earlier attempt is repaired by the normal path
                # below, whose failure handling restores the legacy ingress.
                pass
            else:
                maintenance = _probe_staging_gateway_maintenance(target, runner)
                return {**maintenance, "adoption": "already-adopted"}
    detached = False
    try:
        if not already_adopted:
            runner.run(["docker", "network", "disconnect", ingress, legacy])
            detached = True
        runner.run(
            compose_command(
                candidate_identity,
                ["up", "--detach", "--wait", "--no-deps", "gateway"],
            ),
        )
        gateway = _gateway_container(target, runner)
        if not gateway:
            raise RuntimeError("stable staging gateway was not created")
        _validate_gateway_container(target, runner, gateway, candidate_identity)
        if runner.run(
            ["docker", "exec", gateway, "test", "-f", "/run/usl-gateway/maintenance"],
            check=False,
        ).returncode:
            raise RuntimeError("stable staging gateway did not mount the maintenance marker")
        if _network_alias_owners(runner, ingress, "odoo-staging") != [gateway]:
            raise RuntimeError("stable staging gateway does not uniquely own public ingress")
        if ingress in _container_networks(runner, legacy):
            raise RuntimeError("legacy staging retained public ingress")
        # Docker alias transfer does not terminate an already pooled HTTP
        # connection.  Restart only the legacy staging Odoo origin after it is
        # detached, so Cloudflared reconnects through the stable gateway while
        # the remaining staging services and every production service stay up.
        _refresh_legacy_staging_origin(target, runner, legacy)
        maintenance = _probe_staging_gateway_maintenance(target, runner)
    except Exception as error:
        if detached or already_adopted:
            try:
                _restore_legacy_ingress(
                    target,
                    runner,
                    candidate_identity,
                    legacy,
                    expected_ingress_aliases,
                )
            except Exception as rollback_error:
                raise RuntimeError(
                    f"gateway adoption failed ({error}); ingress rollback failed "
                    f"({rollback_error})",
                ) from error
        raise
    return {**maintenance, "adoption": "already-adopted" if already_adopted else "adopted"}


RELEASE_OPERATION_LOCK = "/var/lib/usl-odoo/runtime/release-operation.lock"
# Held, in addition to the release lock, by every lifecycle operation that is
# not called from inside a release.  The GitOps launcher fails fast when the
# release lock is taken; this second lock is how it tells a lifecycle operation
# (bounded, worth waiting for) from another release (reject at once).
LIFECYCLE_OPERATION_LOCK = "/var/lib/usl-odoo/runtime/lifecycle-operation.lock"
GATEWAY_MAINTENANCE_MARKER = "/var/lib/usl-odoo/gateway/staging/maintenance"
LIFECYCLE_ACTIONS = (
    "wake", "sleep", "touch", "lease", "lifecycle", "idle-sweep", "lifecycle-daemon",
)
# Stop the applications first and the data services last, so PostgreSQL and
# Valkey see every client disconnect before they receive their own SIGTERM.
DATA_SERVICE_ROLES = ("odoo_db", "paperless_db", "paperless_broker")
SLEEP_STOP_TIMEOUT_SECONDS = 60
# A wake or sleep that has not finished after this many wake timeouts was
# interrupted (the daemon was killed, the host rebooted).  The sweep records it.
STALE_TRANSITION_FACTOR = 3


def _generation_compose_contract(target) -> dict | None:
    contract = target.value["compose"].get("canonical")
    if contract is None and target.value["environment"] != "local":
        contract = load_target(target.name, ROOT / "operations/targets-host").value["compose"].get("canonical")
    return contract


def _retained_compose_identity(target, runner, root: str, commit: str, contract: dict) -> dict:
    """Admit only the target's canonical files inside one direct immutable run."""
    runs = f"{Path(target.value['state_directory']).parents[1]}/gitops-runs"
    if not re.fullmatch(re.escape(runs) + "/" + re.escape(commit) + r"\.[A-Za-z0-9._-]+", root):
        raise RuntimeError("generation Compose archive is outside the retained GitOps root")
    working = f"{root}/{contract['working_directory']}"
    files = [f"{working}/{name}" for name in contract["compose_files"]]
    marker = f"{root}/.usl-gitops-commit"
    paths = [root, marker, working, *files, contract["environment_file"]]
    for path in paths:
        directory = path in {root, working}
        if runner.run(["test", "-d" if directory else "-f", path], check=False).returncode:
            raise RuntimeError(f"generation Compose context is missing: {path}")
        if runner.run(["readlink", "-f", "--", path]).stdout.strip() != path:
            raise RuntimeError(f"generation Compose context is not direct: {path}")
    if runner.run(["cat", marker]).stdout.strip() != commit:
        raise RuntimeError("generation Compose archive marker differs")
    return {
        "project": target.project, "working_directory": working,
        "environment_file": contract["environment_file"], "compose_files": files,
        "profiles": target.value["compose"]["profiles"],
        "anchor_service": target.value["compose"]["anchor_service"],
    }


def _generation_base_compose_identity(target, runner, active: dict, captured: dict, release: dict) -> dict:
    """Restore historical base files through admission's digested attempt claim.

    New generations record the same captured Compose provenance already used
    for legacy rollback. Older admitted generations resolve the retained run
    named by their claim; a stale anchor is never a substitute for that run.
    """
    contract = _generation_compose_contract(target)
    if release["schema"] != "usl-release/v3" or contract is None:
        return _base_compose_identity(target, captured)
    generation = active["generation"]
    generation_root = f"{target.value['state_directory']}/generations/{generation}"
    recorded = runner.run(["cat", f"{generation_root}/compose.identity.json"], check=False)
    if recorded.returncode == 0:
        try:
            value = json.loads(recorded.stdout)
            if not isinstance(value, dict):
                raise ValueError
            body = {key: item for key, item in value.items() if key != "sha256"}
            digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            if (
                set(value) != {"schema", "target", "generation", "release", "compose", "sha256"}
                or value["schema"] != "usl-generation-compose/v1" or value["target"] != target.name
                or value["generation"] != generation or value["release"] != release["identity"]
                or value["sha256"] != digest
            ):
                raise ValueError
            identity = value["compose"]
            working = identity["working_directory"]
            suffix = "/" + contract["working_directory"]
            if not working.endswith(suffix):
                raise ValueError
            root = working.removesuffix(suffix)
            commit = Path(root).name.split(".", 1)[0]
            if not GIT_COMMIT.fullmatch(commit):
                raise ValueError
            expected = _retained_compose_identity(target, runner, root, commit, contract)
            if identity != expected:
                raise ValueError
            return identity
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(f"generation Compose provenance is invalid: {generation}") from error
    admission = runner.run(["cat", f"{generation_root}/admission.json"], check=False)
    if admission.returncode:
        # Pre-receipt generations and an interrupted first activation remain
        # startable from their own captured context. They cannot borrow B's
        # context merely because B occupies the anchor container name.
        own_overlay = f"{generation_root}/compose.generation.json"
        if own_overlay not in captured["compose_files"]:
            raise RuntimeError(f"generation Compose provenance is unavailable for {generation}; retain its admitted GitOps context before retrying")
        return _base_compose_identity(target, captured)
    try:
        value = json.loads(admission.stdout)
        attempt = _release_attempt(value.get("attempt"), release["identity"])
        receipt = _validate_release_boundary_receipt(
            value, schema="usl-release-admission/v1", status="admitted", target=target,
            attempt=attempt, release=release["identity"],
        )
        claim_path = f"{target.value['state_directory']}/attempts/{attempt}/claim.json"
        claim = _release_attempt_claim(json.loads(runner.run(["cat", claim_path]).stdout), target=target, attempt=attempt, release=release["identity"])
        _require_same_attempt_boundary(claim, receipt, generation=generation, snapshot=active["snapshot"])
    except (json.JSONDecodeError, AttributeError) as error:
        raise RuntimeError(f"generation admission provenance is invalid: {generation}") from error
    commit = claim["gitops_commit"]
    if commit is None:
        if f"{generation_root}/compose.generation.json" in captured["compose_files"]:
            return _base_compose_identity(target, captured)
        raise RuntimeError(f"generation admission has no GitOps commit: {generation}")
    runs = f"{Path(target.value['state_directory']).parents[1]}/gitops-runs"
    roots = sorted(runner.run([
        "find", runs, "-mindepth", "1", "-maxdepth", "1", "-type", "d", "-name", commit + ".*", "-print",
    ]).stdout.splitlines())
    selected, definitions = None, None
    for root in roots:
        identity = _retained_compose_identity(target, runner, root, commit, contract)
        content = tuple(hashlib.sha256(runner.run(["cat", path]).stdout.encode()).hexdigest() for path in identity["compose_files"])
        if definitions is not None and definitions != content:
            raise RuntimeError(f"retained GitOps definitions are ambiguous for {generation}: {commit}")
        selected, definitions = selected or identity, content
    if selected is None:
        raise RuntimeError(f"admitted GitOps context is missing for {generation}: {commit}; restore the retained run before retrying")
    return selected


def _record_generation_compose_identity(target, runner, generation: str, release: dict, identity: dict) -> None:
    contract = _generation_compose_contract(target)
    if contract is None or release["schema"] != "usl-release/v3":
        return
    # Store the canonical base only. Generation overlays already have fixed
    # paths, and independent MCP authority can advance without changing Odoo.
    working = identity["working_directory"]
    base = {
        **_recorded_compose_identity(identity),
        "compose_files": [f"{working}/{name}" for name in contract["compose_files"]],
    }
    value = _digested_document({
        "schema": "usl-generation-compose/v1", "target": target.name,
        "generation": generation, "release": release["identity"], "compose": base,
    })
    _write_remote(target, runner, f"{target.value['state_directory']}/generations/{generation}/compose.identity.json", json.dumps(value, indent=2, sort_keys=True) + "\n", "0444")


def _runtime_start_authority(target, runner, current: dict, release: dict, *, pinned: bool) -> dict | None:
    """Keep the independent MCP ledger authoritative when restoring an older Odoo."""
    if target.value["environment"] == "local":
        return None
    if pinned:
        if release["schema"] == "usl-release/v3":
            return _candidate_mcp_authority(target, release)
        return _mcp_runtime_authority(target)
    # The daemon has no launcher checkout, and Odoo's historical base may
    # differ from the independently deployed MCP source.
    captured = _mcp_runtime_compose_identity(target, runner, current["compose"])
    authority, _observation = _observed_mcp_authority(target, runner, captured)
    root = authority["runtime_gitops_root"]
    if release["schema"] == "usl-release/v3":
        manifest = _load_deployed_gitops_json(runner, root, f"komodo/releases/usl-odoo-{target.value['environment']}-mcp-manifest.json")
        _validate_candidate_mcp_support(release, manifest.get("compatibility") or {})
    return authority


def _runtime_start_config(target, runner, current: dict, identity: dict) -> dict:
    """Check the restored Compose model before any stopped container can run."""
    try:
        config = json.loads(runner.run(compose_command(identity, ["config", "--format", "json"])).stdout)
        services = config["services"]
        if not isinstance(services, dict):
            raise TypeError
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise RuntimeError("runtime start Compose model is invalid") from error
    active = current["active_state"]
    for role, expected in active["volumes"].items():
        logical = VOLUME_LOGICAL_NAMES[role]
        if (config.get("volumes", {}).get(logical) or {}).get("name") != expected:
            raise RuntimeError(f"runtime start volume differs from active generation: {role}")
    if target.value["environment"] != "local":
        release = read_active_release(target, runner, active)
        for component, role in RELEASE_RUNTIME_SERVICES.items():
            if component != "renderer" and component not in release["components"]:
                continue
            service = target.value["services"][role]
            if (services.get(service) or {}).get("image") != _release_image(release, component):
                raise RuntimeError(f"runtime start {component} image differs from active generation")
    return config


def _runtime_service_drift(target, runner, identity: dict, config: dict, services: list[str]) -> tuple[dict, dict]:
    """Compare native Compose hashes and actual image, mounts and networks.

    Only safe identity fields are inspected. Container environment values and
    rendered secrets never enter diagnostics or the lifecycle state.
    """
    try:
        hashes = dict(line.split() for line in runner.run(
            compose_command(identity, ["config", "--hash", "*"]),
        ).stdout.splitlines() if line.strip())
    except ValueError as error:
        raise RuntimeError("runtime start Compose hashes are invalid") from error
    drift, states = {}, {}
    image_ids = {}
    for name in services:
        expected = config["services"][name]
        listing = runner.run([
            "docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={target.project}",
            "--filter", f"label=com.docker.compose.service={name}", "--format", "{{.ID}}",
        ]).stdout.split()
        if len(listing) > 1:
            raise RuntimeError(f"runtime start service identity is ambiguous: {name}")
        if not listing:
            drift[name] = ["missing"]
            states[name] = "missing"
            continue
        template = (
            '[{{json .Config.Image}},{{json .Image}},{{json (index .Config.Labels "com.docker.compose.config-hash")}},'
            "{{json .Mounts}},{{json .NetworkSettings.Networks}},{{json .State.Status}}]"
        )
        try:
            image, image_id, config_hash, mounts, networks, state = json.loads(runner.run([
                "docker", "inspect", listing[0], "--format", template,
            ]).stdout)
        except (ValueError, TypeError) as error:
            raise RuntimeError(f"runtime start container inspection is invalid: {name}") from error
        differences = []
        reference = expected["image"]
        if reference not in image_ids:
            probe = runner.run(["docker", "image", "inspect", reference, "--format", "{{.Id}}"], check=False)
            image_ids[reference] = probe.stdout.strip() if probe.returncode == 0 else None
        if image != reference or image_id != image_ids[reference]:
            differences.append("image")
        if not hashes.get(name) or config_hash != hashes[name]:
            differences.append("configuration")
        actual_mounts = {item["Destination"]: item for item in mounts}
        for mount in expected.get("volumes", []):
            if mount["type"] not in {"volume", "bind"}:
                continue
            source = mount.get("source")
            if mount["type"] == "volume" and source:
                source = config["volumes"][source]["name"]
            actual = actual_mounts.get(mount["target"], {})
            if (
                actual.get("Type") != mount["type"]
                or (source and actual.get("Name" if mount["type"] == "volume" else "Source") != source)
                or actual.get("RW") != (not mount.get("read_only", False))
            ):
                differences.append("mount:" + mount["target"])
        expected_networks = {config["networks"][key]["name"] for key in expected.get("networks", {})}
        if set(networks or {}) != expected_networks:
            differences.append("networks")
        states[name] = state
        if differences:
            drift[name] = differences
    return drift, states


def _runtime_start_plan(target, runner, current: dict, *, mcp_authority: bool) -> tuple[dict, dict, list[str], dict, dict]:
    if current["active_state"] is not None:
        release = read_active_release(target, runner, current["active_state"])
        if release["schema"] == "usl-release/v2":
            identity = _active_generation_identity(target, runner, current, mcp_authority=mcp_authority)
            return identity, {}, _compose_services(target, identity, runner), {}, {}
        base = _generation_base_compose_identity(target, runner, current["active_state"], current["compose"], release)
        identity = _active_generation_identity(target, runner, {**current, "compose": base}, mcp_authority=False)
        authority = _runtime_start_authority(target, runner, current, release, pinned=mcp_authority)
        identity = _with_mcp_runtime_authority(target, runner, identity, authority)
        config = _runtime_start_config(target, runner, current, identity)
        services = _compose_services(target, identity, runner)
        drift, states = _runtime_service_drift(target, runner, identity, config, services)
        return identity, config, services, drift, states
    # Adopted layouts have no generation contract to reconcile against. Preserve
    # their existing start semantics and the exact captured legacy anchor.
    identity = _active_generation_identity(target, runner, current, mcp_authority=mcp_authority)
    return identity, {}, _compose_services(target, identity, runner), {}, {}


def _start_runtime(target, runner, current: dict, *, mcp_authority: bool = True, wait_timeout: int | None = None, plan=None) -> dict:
    identity, config, services, drift, _states = plan or _runtime_start_plan(
        target, runner, current, mcp_authority=mcp_authority,
    )
    wait = ["--wait-timeout", str(wait_timeout)] if wait_timeout else []
    if drift:
        _report("wake", "identity", "reconciling", json.dumps(drift, sort_keys=True))
        # Stop the complete cohort before rebinding any database. Starting only
        # selected replacements could run an A application against a stale B DB.
        runner.run(compose_command(identity, ["stop", "--timeout", "60", *services]))
    runner.run(compose_command(
        identity,
        ["up", "--detach", "--wait", *wait, "--force-recreate" if drift else "--no-recreate", "--no-deps", *services],
    ))
    if config:
        remaining, _states = _runtime_service_drift(target, runner, identity, config, services)
        if remaining:
            generation = current["active_state"]["generation"]
            raise RuntimeError(f"runtime start identity differs for {generation}: " + json.dumps(remaining, sort_keys=True))
    return identity


def _lifecycle_error(error: BaseException) -> dict:
    """Operator-facing failure record.  Stack errors state fixed text plus identifiers."""
    detail = {"type": type(error).__name__}
    if isinstance(error, RuntimeError):
        detail["message"] = str(error)[:400]
    return {**_safe_error_summary(error), **detail}


def _lifecycle_config(target) -> dict:
    config = target.value["lifecycle"]
    if config["mode"] != "on_demand":
        raise RuntimeError(f"{target.name} is always on: it declares no on-demand lifecycle")
    return config


def _lifecycle_path(target) -> str:
    return f"{target.value['state_directory']}/lifecycle.json"


def _read_lifecycle(target, runner) -> dict | None:
    """The persisted lifecycle, or ``None`` when staging was never put to sleep."""
    result = runner.run(["cat", _lifecycle_path(target)], check=False)
    if result.returncode:
        if runner.run(["test", "!", "-e", _lifecycle_path(target)], check=False).returncode:
            raise RuntimeError("lifecycle state exists but cannot be read")
        return None
    try:
        return lifecycle.validate_state(json.loads(result.stdout))
    except (json.JSONDecodeError, lifecycle.LifecycleError) as error:
        raise RuntimeError(f"lifecycle state is invalid: {error}") from error


def _update_lifecycle(target, runner, change, *, now=lifecycle.utc) -> dict:
    """Read-modify-write ``lifecycle.json`` under its own short lock.

    Everything that writes the file goes through here: wake and sleep (which
    also hold the long runtime lock), the lease, the activity touch and the
    sweep's observations.  ``change(state, moment)`` receives the freshly read
    state and returns the new one, so a concurrent writer is never overwritten
    with a stale copy.
    """
    path = f"{target.value['state_directory']}/lifecycle.lock"
    runner.run(["install", "-d", "-m", "0700", target.value["state_directory"]])
    # Wait briefly: holders keep this lock for one read and one write, and a
    # release must not be rejected because the sweep was writing at that instant.
    with runner.advisory_lock(path, wait=10.0):
        moment = now()
        current = _read_lifecycle(target, runner) or lifecycle.new_state(moment)
        updated = change(current, moment)
        _write_remote(target, runner, _lifecycle_path(target), lifecycle.dumps(updated), "0644")
        return updated


def _service_container_states(target, runner) -> dict[str, str]:
    """Docker state of every declared staging service container (``missing`` if none)."""
    states: dict[str, str] = {}
    for service in sorted(set(target.value["services"].values())):
        listing = runner.run(
            [
                "docker", "ps", "-a",
                "--filter", f"label=com.docker.compose.project={target.project}",
                "--filter", f"label=com.docker.compose.service={service}",
                "--format", "{{.State}}",
            ],
            check=False,
        ).stdout.split()
        states[service] = listing[0] if listing else "missing"
    return states


def _lifecycle_busy(target, runner) -> list[str]:
    """Work in progress or awaiting recovery, discovered from the host."""
    busy = []
    if runner.run(["test", "-e", GATEWAY_MAINTENANCE_MARKER], check=False).returncode == 0:
        busy.append("maintenance marker present")
    unfinished = _unfinished_release_attempts(target, runner)
    if unfinished:
        busy.append("unfinished release attempt " + ", ".join(sorted(unfinished)))
    # A runtime operation holding ``operation.lock`` is not listed here: callers
    # run under that very lock, so acquiring it already proved no other
    # operation owns it.
    return busy


@contextmanager
def _lifecycle_exclusion(target, runner, operation: str, *, release_lock_held: bool):
    """Serialize with every GitOps release operation and every runtime operation.

    The launcher already holds ``release-operation.lock`` for the whole of a
    release and calls wake from inside it; it says so with
    ``--release-lock-held`` rather than deadlocking against itself.
    """
    if release_lock_held:
        with runtime_lock(target, runner, operation, operation):
            yield
        return
    with runner.advisory_lock(LIFECYCLE_OPERATION_LOCK):
        with runner.advisory_lock(RELEASE_OPERATION_LOCK):
            with runtime_lock(target, runner, operation, operation):
                yield


def _wait_odoo_ready(target, runner, timeout: int) -> None:
    """Wait until the Odoo container's own healthcheck reports ``healthy``.

    The healthcheck is the same ``/web/health`` probe that releases rely on,
    and reading it through Docker works from an operator's laptop (over SSH)
    and from the lifecycle daemon (a bridge-network container that cannot reach
    the host's loopback ports) alike.
    """
    service = target.value["services"]["odoo"]
    deadline = time.monotonic() + timeout
    last = "no container"
    while time.monotonic() < deadline:
        listing = runner.run(
            [
                "docker", "ps", "-a",
                "--filter", f"label=com.docker.compose.project={target.project}",
                "--filter", f"label=com.docker.compose.service={service}",
                "--format", "{{.ID}}",
            ],
            check=False,
        ).stdout.split()
        if len(listing) == 1:
            inspected = runner.run(
                ["docker", "inspect", listing[0], "--format", "{{.State.Status}} {{.State.Health.Status}}"],
                check=False,
            )
            last = inspected.stdout.strip() or f"exit {inspected.returncode}"
            if inspected.returncode == 0 and last == "running healthy":
                return
        time.sleep(3)
    raise RuntimeError(f"staging Odoo did not become healthy in {timeout}s: {last}")


class _LeaseHeld(RuntimeError):
    pass


def _activity_key(reason: str) -> str:
    return "last_ci_at" if lifecycle.kind_of(reason) == "ci" else "last_interactive_at"


def wake_staging(
    target, runner, *, reason: str, release_lock_held: bool = False,
    may_resume: bool = False, now=lifecycle.utc,
) -> dict:
    """Start every staging service of the recorded active generation.

    Waking is as intrusive as sleeping, so it refuses to start anything while a
    release left work unfinished (a failed rollback waiting for ``resume``, a
    maintenance marker).  The one exception is a staging release
    (``may_resume``): it is about to resume or complete exactly that work.
    ``release_lock_held`` only says that the caller owns the release lock.
    """
    config = _lifecycle_config(target)
    with _lifecycle_exclusion(target, runner, "wake", release_lock_held=release_lock_held):
        containers = _service_container_states(target, runner)
        running = [name for name, value in containers.items() if value == "running"]
        state = _read_lifecycle(target, runner) or lifecycle.new_state(now())
        if not may_resume:
            busy = _lifecycle_busy(target, runner)
            if busy:
                return {
                    "schema": "usl-staging-wake/v1", "status": "deferred", "reason": reason,
                    "detail": "; ".join(busy) + ": recover the release first",
                }
        started = time.monotonic()
        try:
            current = _inspect_runtime_or_admitted(target, runner, for_start=True)
            plan = _runtime_start_plan(target, runner, current, mcp_authority=False)
            _identity, _config, services, drift, states = plan
            matches = (
                not drift and all(states.get(name) == "running" for name in services)
                if _config
                else len(running) == len(containers)
            )
            if state["state"] == "active" and matches:
                # A running count alone cannot distinguish the admitted cohort
                # from containers left behind by an interrupted activation.
                _update_lifecycle(target, runner, lambda value, moment: lifecycle.record(
                    {**value, _activity_key(reason): lifecycle.stamp(moment)},
                    moment, "wake-noop", reason=reason,
                ), now=now)
                return {"schema": "usl-staging-wake/v1", "status": "already-active", "reason": reason}
            _update_lifecycle(target, runner, lambda value, moment: lifecycle.record(
                {**value, "state": "waking", "since": lifecycle.stamp(moment), "last_error": None},
                moment, "wake-started", reason=reason,
            ), now=now)
            _report("wake", "services", "started", reason)
            _start_runtime(
                target, runner, current, mcp_authority=False,
                wait_timeout=config["wake_timeout_seconds"], plan=plan,
            )
            _wait_odoo_ready(target, runner, config["wake_timeout_seconds"])
        except BaseException as error:
            failure = _lifecycle_error(error)
            _update_lifecycle(target, runner, lambda value, moment: lifecycle.record(
                {**value, "state": "failed", "since": lifecycle.stamp(moment), "last_error": failure},
                moment, "wake-failed", reason=reason,
            ), now=now)
            raise
        seconds = round(time.monotonic() - started, 1)
        _update_lifecycle(target, runner, lambda value, moment: lifecycle.record(
            {**value, "state": "active", "since": lifecycle.stamp(moment),
             "last_wake_at": lifecycle.stamp(moment), "last_wake_reason": reason,
             _activity_key(reason): lifecycle.stamp(moment), "last_error": None},
            moment, "wake-finished", reason=reason, seconds=seconds,
        ), now=now)
        _report("wake", "ready", "passed", f"{seconds}s")
        return {"schema": "usl-staging-wake/v1", "status": "woken", "reason": reason, "seconds": seconds}


def touch_staging(target, runner, *, reason: str, now=lifecycle.utc) -> dict:
    """Record activity and start nothing.

    The release launcher calls this when an operation ends, successfully or
    not, so the idle grace period starts from the end of the work.  It never
    starts a container: a failed release may deliberately have left the cohort
    stopped.
    """
    _lifecycle_config(target)

    def change(value: dict, moment) -> dict:
        if value["state"] != "active":
            return value
        return {**value, _activity_key(reason): lifecycle.stamp(moment)}

    state = _update_lifecycle(target, runner, change, now=now)
    return {
        "schema": "usl-staging-touch/v1",
        "status": "touched" if state["state"] == "active" else "ignored",
        "state": state["state"],
    }


def sleep_staging(
    target, runner, *, reason: str, force: bool = False,
    release_lock_held: bool = False, now=lifecycle.utc,
) -> dict:
    """Stop every staging service; keep volumes, generations, snapshots and the gateway."""
    config = _lifecycle_config(target)
    deferred = {"schema": "usl-staging-sleep/v1", "status": "deferred"}
    with ExitStack() as stack:
        try:
            stack.enter_context(_lifecycle_exclusion(
                target, runner, "sleep", release_lock_held=release_lock_held,
            ))
        except RuntimeError as error:
            # Someone is releasing, backing up or restoring: that is work, not idleness.
            return {**deferred, "detail": str(error)}
        moment = now()
        state = _read_lifecycle(target, runner) or lifecycle.new_state(moment)
        busy = _lifecycle_busy(target, runner)
        if busy:
            return {**deferred, "detail": "; ".join(busy)}
        lease = lifecycle.active_lease(state, moment)
        if lease:
            return {
                **deferred,
                "detail": f"leased by {lease['holder']} until {lease['until']}; "
                          "release the lease first" if force else
                          f"leased by {lease['holder']} until {lease['until']}",
            }
        if not force:
            decision = lifecycle.decide(state, moment, config, busy=[])
            if decision["action"] != "sleep":
                return {**deferred, "detail": decision["reason"]}
        def begin(value: dict, at) -> dict:
            # A lease granted since the check above still wins.
            held = lifecycle.active_lease(value, at)
            if held:
                raise _LeaseHeld(f"leased by {held['holder']} until {held['until']}")
            return lifecycle.record(
                {**value, "state": "stopping", "since": lifecycle.stamp(at)},
                at, "sleep-started", reason=reason,
            )

        try:
            _update_lifecycle(target, runner, begin, now=now)
        except _LeaseHeld as error:
            return {**deferred, "detail": str(error)}
        try:
            current = inspect_runtime(target, runner)
            identity = _active_generation_identity(target, runner, current, mcp_authority=False)
            services = _compose_services(target, identity, runner)
            data = {target.value["services"][role] for role in DATA_SERVICE_ROLES}
            for group in ([s for s in services if s not in data], [s for s in services if s in data]):
                if group:
                    runner.run(compose_command(
                        identity, ["stop", "--timeout", str(SLEEP_STOP_TIMEOUT_SECONDS), *group],
                    ))
            running = [
                name for name, value in _service_container_states(target, runner).items()
                if value == "running"
            ]
            if running:
                raise RuntimeError("services still running after stop: " + ", ".join(running))
        except BaseException as error:
            failure = _lifecycle_error(error)
            _update_lifecycle(target, runner, lambda value, at: lifecycle.record(
                {**value, "state": "failed", "since": lifecycle.stamp(at), "last_error": failure},
                at, "sleep-failed", reason=reason,
            ), now=now)
            raise
        _update_lifecycle(target, runner, lambda value, at: lifecycle.record(
            {**value, "state": "sleeping", "since": lifecycle.stamp(at),
             "last_sleep_at": lifecycle.stamp(at), "last_sleep_reason": reason,
             "last_error": None},
            at, "sleep-finished", reason=reason,
        ), now=now)
        return {"schema": "usl-staging-sleep/v1", "status": "sleeping", "reason": reason}


def lease_staging(target, runner, *, minutes: int, holder: str, now=lifecycle.utc) -> dict:
    """Pin staging awake for ``minutes`` (a long test, a demo, a debugging session)."""
    config = _lifecycle_config(target)

    def change(value: dict, moment) -> dict:
        if value["state"] != "active":
            raise RuntimeError(f"only an active staging can be leased (it is {value['state']}); wake it first")
        try:
            granted = lifecycle.grant_lease(value, moment, config, minutes=minutes, holder=holder)
        except lifecycle.LifecycleError as error:
            raise RuntimeError(str(error)) from error
        return {**granted, _activity_key(holder): lifecycle.stamp(moment)}

    state = _update_lifecycle(target, runner, change, now=now)
    return {"schema": "usl-staging-lease/v1", "status": "leased", "lease": state["lease"]}


def lifecycle_status(target, runner, *, now=lifecycle.utc) -> dict:
    config = _lifecycle_config(target)
    moment = now()
    state = _read_lifecycle(target, runner)
    containers = _service_container_states(target, runner)
    running = sorted(name for name, value in containers.items() if value == "running")
    report = {
        "schema": "usl-staging-lifecycle-status/v1",
        "target": target.name,
        "mode": config["mode"],
        "state": state["state"] if state else "active",
        "persisted": state is not None,
        "services_running": f"{len(running)}/{len(containers)}",
        "state_detail": state,
    }
    if state:
        decision = lifecycle.decide(state, moment, config, busy=[])
        report["next_sleep_not_before"] = decision.get("sleep_not_before")
        report["idle_decision"] = decision["reason"]
    return report


def _gateway_container_id(target, runner, config: dict) -> str | None:
    listing = runner.run(
        [
            "docker", "ps", "--filter", f"label=com.docker.compose.project={target.project}",
            "--filter", f"label=com.docker.compose.service={config['gateway_service']}",
            "--format", "{{.ID}}",
        ],
        check=False,
    ).stdout.split()
    return listing[0] if len(listing) == 1 else None


def idle_sweep(target, runner, *, now=lifecycle.utc, window_seconds: int | None = None) -> dict:
    """One pass of the idle policy: learn from the gateway logs, then sleep if idle."""
    config = _lifecycle_config(target)
    moment = now()
    state = _read_lifecycle(target, runner)
    if state is None:
        return {"schema": "usl-staging-sweep/v1", "status": "uninitialized",
                "detail": "staging has never been put to sleep; nothing to sweep"}
    containers = _service_container_states(target, runner)
    running = [name for name, value in containers.items() if value == "running"]
    if state["state"] in {"sleeping", "failed"} and running:
        # A release or an operator brought staging up behind our back, or a
        # failed sleep left it running.  Believe the containers, and start the
        # grace period from now.
        def believe(value: dict, at) -> dict:
            if value["state"] not in {"sleeping", "failed"}:
                return value
            return lifecycle.record(
                {**value, "state": "active", "since": lifecycle.stamp(at),
                 "last_ci_at": lifecycle.stamp(at)},
                at, "observed-running",
            )
        state = _update_lifecycle(target, runner, believe, now=now)
    if state["state"] in {"waking", "stopping"}:
        since = lifecycle.parse_stamp(state["since"]) or moment
        if moment - since > timedelta(seconds=config["wake_timeout_seconds"] * STALE_TRANSITION_FACTOR):
            def interrupted(value: dict, at) -> dict:
                if value["state"] not in {"waking", "stopping"}:
                    return value
                return lifecycle.record(
                    {**value, "state": "failed", "since": lifecycle.stamp(at),
                     "last_error": {"type": "Interrupted",
                                    "message": f"{value['state']} never finished; check the lock "
                                               "under the state directory, then rerun wake or sleep"}},
                    at, "transition-interrupted",
                )
            state = _update_lifecycle(target, runner, interrupted, now=now)
    if state["state"] != "active":
        return {"schema": "usl-staging-sweep/v1", "status": "inactive", "state": state["state"]}
    gateway = _gateway_container_id(target, runner, config)
    if gateway:
        known = lifecycle.parse_stamp(state.get("last_interactive_at"))
        since = max(known or moment - timedelta(minutes=5), moment - timedelta(seconds=window_seconds or 3600))
        logs = runner.run(
            ["docker", "logs", "--timestamps", "--since", lifecycle.stamp(since), gateway],
            check=False,
        )
        seen = lifecycle.interactive_activity((logs.stdout + "\n" + logs.stderr).splitlines())
        if seen and (known is None or seen > known):
            def observe(value: dict, at) -> dict:
                current = lifecycle.parse_stamp(value.get("last_interactive_at"))
                if value["state"] != "active" or (current and current >= seen):
                    return value
                return {**value, "last_interactive_at": lifecycle.stamp(seen)}
            state = _update_lifecycle(target, runner, observe, now=now)
    decision = lifecycle.decide(state, moment, config, busy=[])
    if decision["action"] != "sleep":
        return {"schema": "usl-staging-sweep/v1", "status": "awake", **decision}
    outcome = sleep_staging(target, runner, reason="idle", now=now)
    return {"schema": "usl-staging-sweep/v1", **outcome}


def _wake_oidc(target, runner, http=None):
    """The OIDC relying party for the wake page, or ``None`` if no client is configured.

    The daemon signs in with staging Odoo's own Pocket ID client
    (``POCKET_ID_CLIENT_ID`` / ``POCKET_ID_CLIENT_SECRET``, the Komodo variables
    the staging stack already uses), so there is no second secret to keep.
    """
    config = _lifecycle_config(target)
    client_id = os.environ.get("POCKET_ID_CLIENT_ID", "")
    client_secret = os.environ.get("POCKET_ID_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        return None
    try:
        kwargs = {"http": http} if http is not None else {}
        return wake_oidc.WakeOidc(
            issuer=config["oidc_issuer"],
            client_id=client_id,
            client_secret=client_secret,
            redirect_uri=target.value["endpoints"]["odoo"].rstrip("/") + "/__usl/callback",
            required_group=config["oidc_required_group"],
            **kwargs,
        )
    except wake_oidc.OidcError:
        return None


def lifecycle_server(target, runner, wake, *, http=None) -> "ThreadingHTTPServer":
    """The wake page and endpoint.  ``wake(reason)`` starts a wake in the background."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qsl, urlsplit as split

    config = _lifecycle_config(target)
    hostname = urlsplit(target.value["endpoints"]["odoo"]).hostname or "staging"
    # The login cookie only travels to the callback; the session cookie must reach
    # every path, because the gateway hands any request to the daemon while
    # staging sleeps (a cookie scoped to /__usl/ never reaches "/").
    login_flags = "; Path=/__usl/; HttpOnly; Secure; SameSite=Lax"
    session_flags = "; Path=/; HttpOnly; Secure; SameSite=Strict"

    class Handler(BaseHTTPRequestHandler):
        server_version = "usl-lifecycle"

        def log_message(self, format, *args):  # noqa: A002
            # The request line carries the OIDC code and state in its query
            # string: never log it.  Other messages (send_error's "code %d")
            # pass through untouched.
            if format.startswith('"%s"') and args and isinstance(args[0], str):
                args = (args[0].split("?", 1)[0].split(" ", 2)[:2], *args[1:])
                args = (" ".join(args[0]), *args[1:])
            sys.stderr.write("%s %s\n" % (self.address_string(), format % args))

        def _send(self, status: int, body: str, content_type: str = "text/html; charset=utf-8",
                  headers: list[tuple[str, str]] | None = None):
            payload = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Robots-Tag", "noindex, nofollow")
            for name, value in headers or []:
                self.send_header(name, value)
            if status == 503:
                self.send_header("Retry-After", "60")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)

        def _redirect(self, location: str, headers: list[tuple[str, str]] | None = None):
            self.send_response(302)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            for name, value in headers or []:
                self.send_header(name, value)
            self.end_headers()

        def _status(self) -> dict:
            return lifecycle.public_status(_read_lifecycle(target, runner), lifecycle.utc())

        def _person(self):
            oidc = _wake_oidc(target, runner, http)
            if oidc is None:
                return None, None
            cookies = wake_oidc.parse_cookies(self.headers.get("Cookie"))
            return oidc, oidc.read_session(cookies.get("usl_wake_session"))

        def _page(self, path: str, notice: str | None = None) -> None:
            status = self._status()
            state = status["state"]
            oidc, person = self._person()
            if state == "active":
                # The gateway only forwards here when Odoo does not answer, so
                # an active staging that reaches this page is down.
                self._send(502, "<!doctype html><title>Staging is not responding</title>"
                                "<h1>Staging is not responding</h1>"
                                "<p>Retry in a minute; an operator can run "
                                "<code>scripts/usl-stack --target staging runtime wake</code>.</p>")
            elif state != "failed" and path in {"/web/health", "/web/login/health"}:
                # A sleeping staging is healthy by design: probes must not page anyone.
                self._send(200, json.dumps({"status": state}), "application/json")
            else:
                if oidc is None:
                    notice = notice or "Web wake is not set up yet; ask an operator."
                self._send(
                    502 if state == "failed" else 503,
                    lifecycle.sleeping_page(
                        status, hostname=hostname, person=person.label if person else None, notice=notice,
                    ),
                )

        def _human(self) -> bool:
            return lifecycle.wake_attempt_allowed(self.headers.get("User-Agent", ""))

        def _admitted(self, person) -> bool:
            """A person, or the staging review identity from an automated browser."""
            return lifecycle.wake_attempt_allowed(
                self.headers.get("User-Agent", ""),
                subject=person.subject if person else "",
                review_subject=os.environ.get(STAGING_REVIEW_SUBJECT_VARIABLE, ""),
            )

        def _may_sign_in(self) -> bool:
            # Who signs in is known only at the callback, so an automated browser
            # may start a sign-in wherever a review identity is declared.
            return self._human() or bool(os.environ.get(STAGING_REVIEW_SUBJECT_VARIABLE))

        def do_GET(self):
            parts = split(self.path)
            path = parts.path
            if path == "/__usl/status":
                self._send(200, json.dumps(self._status()), "application/json")
            elif path == "/healthz":
                self._send(200, '{"status":"pass"}', "application/json")
            elif path == "/__usl/login":
                oidc, _ = self._person()
                if oidc is None or not self._may_sign_in():
                    self._page("/", "Sign-in is not available.")
                    return
                try:
                    url, cookie = oidc.begin()
                except wake_oidc.OidcError as error:
                    self._page("/", str(error))
                    return
                self._redirect(url, [("Set-Cookie", f"usl_wake_login={cookie}; Max-Age=600{login_flags}")])
            elif path == "/__usl/callback":
                oidc, _ = self._person()
                if oidc is None or not self._may_sign_in():
                    self._page("/", "Sign-in is not available.")
                    return
                cookies = wake_oidc.parse_cookies(self.headers.get("Cookie"))
                try:
                    who = oidc.complete(dict(parse_qsl(parts.query)), cookies.get("usl_wake_login"))
                except wake_oidc.OidcError as error:
                    sys.stderr.write(f"sign-in refused: {error}\n")
                    self._page("/", str(error))
                    return
                if not self._admitted(who):
                    sys.stderr.write("sign-in refused: automated client\n")
                    self._page("/", "Sign-in is not available.")
                    return
                sys.stderr.write(f"sign-in accepted: {who.label}\n")
                self._redirect("/", [
                    ("Set-Cookie", f"usl_wake_session={oidc.session_cookie(who)}; Max-Age=28800{session_flags}"),
                    ("Set-Cookie", f"usl_wake_login=; Max-Age=0{login_flags}"),
                ])
            else:
                self._page(path)

        do_HEAD = do_GET

        def do_POST(self):
            path = split(self.path).path
            if path != "/__usl/wake":
                self._page(path)
                return
            _, person = self._person()
            if not self._admitted(person):
                self._send(403, '{"error":"automated clients cannot wake staging"}', "application/json")
                return
            # A cross-site form post would carry the SameSite=Strict session cookie
            # never, but check the origin as well: it costs one comparison.
            origin = self.headers.get("Origin")
            expected = target.value["endpoints"]["odoo"].rstrip("/")
            if origin is not None and origin != expected:
                self._send(403, '{"error":"cross-site request"}', "application/json")
                return
            if person is None:
                self._send(401, '{"error":"sign in first"}', "application/json")
                return
            wake(f"web:{person.label}")
            self._send(202, '{"status":"waking"}', "application/json")

        do_PUT = do_PATCH = do_DELETE = do_POST

    return ThreadingHTTPServer(("0.0.0.0", config["listen_port"]), Handler)


def _lifecycle_daemon(target, runner, arguments: argparse.Namespace) -> int:
    """Serve the wake page and run the idle sweep; the only always-on part."""
    import threading

    config = _lifecycle_config(target)
    waking = threading.Lock()

    def wake_in_background(reason: str) -> None:
        def work() -> None:
            if not waking.acquire(blocking=False):
                return
            try:
                wake_staging(target, runner, reason=reason)
            except BaseException as error:  # noqa: BLE001 - recorded in lifecycle.json
                _report("wake", "background", "failed", json.dumps(_lifecycle_error(error)))
            finally:
                waking.release()
        threading.Thread(target=work, daemon=True).start()

    def sweeper() -> None:
        while True:
            try:
                outcome = idle_sweep(target, runner)
                if outcome.get("status") in {"sleeping", "deferred"}:
                    # Only news is logged; a quiet minute says nothing.
                    _report("sweep", outcome["status"], "ok", str(outcome.get("detail", outcome.get("reason", ""))))
            except BaseException as error:  # noqa: BLE001 - one bad pass must not end the daemon
                _report("sweep", "pass", "failed", json.dumps(_lifecycle_error(error)))
            time.sleep(config["sweep_seconds"])

    threading.Thread(target=sweeper, daemon=True).start()
    server = lifecycle_server(target, runner, wake_in_background)
    _report("daemon", "listening", "started", str(config["listen_port"]))
    server.serve_forever()
    return 0


def runtime_command(arguments: argparse.Namespace) -> int:
    target = load_target(arguments.target, arguments.targets)
    runner = target.runner()
    if arguments.action == "adopt-gateway":
        with runtime_lock(target, runner, "gateway-adoption", "gateway-adoption"):
            result = _adopt_staging_gateway(target, runner)
    elif arguments.action == "status":
        result = inspect_runtime(target, runner)
        if target.value["lifecycle"]["mode"] == "on_demand":
            result["lifecycle"] = lifecycle_status(target, runner)
    elif arguments.action in LIFECYCLE_ACTIONS:
        held = getattr(arguments, "release_lock_held", False)
        if arguments.action == "wake":
            result = wake_staging(
                target, runner, reason=arguments.reason, release_lock_held=held,
                may_resume=arguments.may_resume,
            )
        elif arguments.action == "sleep":
            result = sleep_staging(
                target, runner, reason=arguments.reason, force=arguments.force,
                release_lock_held=held,
            )
        elif arguments.action == "touch":
            result = touch_staging(target, runner, reason=arguments.reason)
        elif arguments.action == "lease":
            result = lease_staging(
                target, runner, minutes=arguments.minutes, holder=arguments.holder,
            )
        elif arguments.action == "idle-sweep":
            result = idle_sweep(target, runner)
        elif arguments.action == "lifecycle-daemon":
            return _lifecycle_daemon(target, runner, arguments)
        else:
            result = lifecycle_status(target, runner)
    else:
        current = inspect_runtime(target, runner)
        identity = current["compose"]
        if arguments.action == "start":
            identity = _start_runtime(target, runner, current)
        else:
            runner.run(compose_command(
                identity, ["stop", *_compose_services(target, identity, runner)],
            ))
        result = inspect_runtime(target, runner)
    print(json.dumps(result, indent=None if arguments.json else 2, sort_keys=True))
    return 0


def _volume_inspect(runner, name: str) -> dict:
    raw = runner.run(
        ["docker", "volume", "inspect", name, "--format", "{{json .}}"],
    ).stdout
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"volume inspection is invalid: {name}") from error
    if not isinstance(value, dict):
        raise RuntimeError(f"volume inspection is invalid: {name}")
    return value


def _volume_source_path(runner, name: str) -> str:
    value = _volume_inspect(runner, name)
    options = value.get("Options") or {}
    path = options.get("device") if options.get("type") == "none" and options.get("o") == "bind" else value.get("Mountpoint")
    if not isinstance(path, str) or not path.startswith("/"):
        raise RuntimeError(f"volume source path is invalid: {name}")
    return path


def _storage_inventory(target, runner, runtime: dict) -> tuple[list[dict], dict[str, int]]:
    inventory = []
    totals = {tier: 0 for tier in target.value["storage"]["tiers"]}
    for role, definition in sorted(runtime["volumes"].items()):
        source = _volume_source_path(runner, definition["name"])
        measured = runner.run(["du", "-sb", "--", source]).stdout.split()
        try:
            size = int(measured[0])
        except (IndexError, ValueError) as error:
            raise RuntimeError(f"cannot measure persistent volume: {definition['name']}") from error
        totals[definition["tier"]] += size
        inventory.append(
            {
                "role": role,
                "name": definition["name"],
                "tier": definition["tier"],
                "source": source,
                "bytes": size,
            },
        )
    return inventory, totals


HOST_STORAGE_CONTRACT = "/etc/usl-storage.json"
HOST_STORAGE_SCHEMA = "usl-host-storage/v1"
HOST_STORAGE_LAYOUTS = {"split", "single-disk"}


def _host_storage_layout(runner) -> str:
    """Return the storage layout that the host declares.

    A host with a separate bulk volume declares no layout, or "split". There,
    one filesystem for bulk and database means that the volume did not mount.
    A host with one local disk declares "single-disk": one filesystem is the
    design, and the database tier is still on the local disk.
    """
    result = runner.run(["cat", HOST_STORAGE_CONTRACT], check=False)
    if result.returncode:
        return "split"
    try:
        contract = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"host storage contract is not JSON: {HOST_STORAGE_CONTRACT}") from error
    if not isinstance(contract, dict) or contract.get("schema") != HOST_STORAGE_SCHEMA:
        raise RuntimeError(f"host storage contract schema is not {HOST_STORAGE_SCHEMA}")
    layout = contract.get("layout", "split")
    if not isinstance(layout, str) or layout not in HOST_STORAGE_LAYOUTS:
        raise RuntimeError(f"host storage layout is invalid: {layout!r}")
    return layout


def _source_device(source: str) -> str:
    """Return the device of a findmnt SOURCE.

    findmnt shows a bind mount as "<device>[<path in that filesystem>]".
    """
    return source.split("[", 1)[0]


def _root_filesystem_device(path: str, source: str, mountpoint: str) -> str | None:
    """Return the device if a tier path is on the root filesystem of the host.

    Two views pass. On the host, findmnt gives the mountpoint "/". In the
    release container, the launcher binds the same host path, so findmnt gives
    the mountpoint path and the source "<device>[path]". A filesystem mounted
    at the path or above it (for example at /srv) does not pass.
    """
    if mountpoint == "/":
        return source
    device = _source_device(source)
    if mountpoint == path and device and source == f"{device}[{path}]":
        return device
    return None


def _declared_single_disk_on_root(target, runner) -> bool:
    """Return True if the host declares "single-disk" and both tiers are on "/".

    A filesystem mounted below "/" (for example at /srv) is not the local disk
    of a single-disk host, so it does not pass. Both tiers must resolve to the
    same device.
    """
    devices = set()
    for tier in ("bulk", "database"):
        path = target.value["storage"]["tiers"][tier]["path"]
        probe = runner.run(
            ["findmnt", "--target", path, "--noheadings", "--output", "SOURCE,TARGET"],
            check=False,
        )
        fields = probe.stdout.split()
        if probe.returncode or len(fields) != 2:
            return False
        device = _root_filesystem_device(path, fields[0], fields[1])
        if device is None:
            return False
        devices.add(device)
    if len(devices) != 1:
        return False
    return _host_storage_layout(runner) == "single-disk"


def _storage_status(target, runner, runtime: dict) -> dict:
    failures = []
    tiers = {}
    for tier, definition in sorted(target.value["storage"]["tiers"].items()):
        probe = runner.run(
            ["findmnt", "--target", definition["path"], "--noheadings", "--output", "SOURCE,FSTYPE,UUID,TARGET"],
            check=False,
        )
        fields = probe.stdout.split()
        if probe.returncode or len(fields) < 4:
            failures.append(f"storage tier is not mounted: {tier} ({definition['path']})")
            tiers[tier] = {"path": definition["path"], "status": "missing"}
            continue
        tiers[tier] = {
            "path": definition["path"],
            "source": fields[0],
            "fstype": fields[1],
            "uuid": fields[2],
            "mountpoint": fields[3],
            "status": "mounted",
        }
    bulk, database = tiers.get("bulk", {}), tiers.get("database", {})
    bulk_device = _source_device(bulk["source"]) if "source" in bulk else None
    database_device = _source_device(database["source"]) if "source" in database else None
    if bulk_device == database_device:
        root_devices = {
            _root_filesystem_device(item["path"], item["source"], item["mountpoint"])
            if item.get("status") == "mounted"
            else None
            for item in (bulk, database)
        }
        single_disk = (
            len(root_devices) == 1
            and None not in root_devices
            and _host_storage_layout(runner) == "single-disk"
        )
        if not single_disk:
            failures.append("bulk and database tiers resolve to the same filesystem")
    generation = runtime["generation"]
    running = {
        item.get("Service"): item
        for item in runtime.get("containers", [])
        if item.get("State") == "running" and item.get("Service") and item.get("Name")
    }
    volumes = {}
    for role, definition in sorted(runtime["volumes"].items()):
        value = _volume_inspect(runner, definition["name"])
        options = value.get("Options") or {}
        actual = _volume_source_path(runner, definition["name"])
        status = "valid"
        if definition["tier"] == "database":
            if generation == "adopted":
                status = "legacy"
                failures.append(f"database volume is not generation-backed: {role}")
            else:
                expected = generation_volume_path(target, generation, role)
                if options != {"device": expected, "o": "bind", "type": "none"}:
                    status = "wrong-device"
                    failures.append(f"database volume is not bound to its generation path: {role}")
        service_key = VOLUME_RUNTIME_SERVICE_KEYS[role]
        service = target.value["services"][service_key]
        container = running.get(service)
        runtime_status = "not-running"
        if container is not None:
            inspected = runner.run(
                ["docker", "inspect", container["Name"], "--format", "{{json .Mounts}}"],
                check=False,
            )
            try:
                mounts = json.loads(inspected.stdout) if inspected.returncode == 0 else None
            except json.JSONDecodeError:
                mounts = None
            mounted_names = {
                item.get("Name")
                for item in mounts or []
                if isinstance(item, dict) and item.get("Type") == "volume"
            }
            if not isinstance(mounts, list):
                runtime_status = "inspect-failed"
                failures.append(f"running service mount inspection failed: {service}")
            elif definition["name"] not in mounted_names:
                runtime_status = "wrong-runtime-volume"
                failures.append(
                    f"running service does not mount the active volume: {service}/{role}",
                )
            else:
                runtime_status = "valid"
        volumes[role] = {
            "name": definition["name"],
            "tier": definition["tier"],
            "source": actual,
            "status": status,
            "runtime_service": service,
            "runtime_status": runtime_status,
        }
    docker_root = runner.run(["docker", "info", "--format", "{{.DockerRootDir}}"], check=False).stdout.strip()
    containerd_root = ""
    if target.value["environment"] != "local":
        containerd_config = runner.run(["containerd", "config", "dump"], check=False)
        match = re.search(r"(?m)^root\s*=\s*['\"]([^'\"]+)['\"]\s*$", containerd_config.stdout)
        containerd_root = match.group(1) if match else ""
        if containerd_config.returncode or containerd_root != "/srv/storage/containerd":
            failures.append(f"containerd root differs: {containerd_root or 'unavailable'}")
    if target.value["environment"] != "local" and docker_root != "/srv/storage/docker":
        failures.append(f"Docker root differs: {docker_root or 'unavailable'}")
    return {
        "schema": "usl-storage-status/v1",
        "target": target.name,
        "generation": generation,
        "docker_root": docker_root,
        "containerd_root": containerd_root,
        "tiers": tiers,
        "volumes": volumes,
        "failures": failures,
        "status": "passed" if not failures else "failed",
    }


def _write_adopt_generation(
    target,
    runner,
    identity: dict,
    generation: str,
    volumes: dict[str, str],
    network: str,
    snapshot: str,
    source_release_manifest: str,
) -> str:
    generation_root = f"{target.value['state_directory']}/generations/{generation}"
    runner.run(["install", "-d", "-m", "0700", "--", generation_root])
    release_raw = runner.run(["cat", source_release_manifest]).stdout
    try:
        release = json.loads(release_raw)
    except json.JSONDecodeError as error:
        raise RuntimeError("adopted release manifest is invalid JSON") from error
    release_path = f"{generation_root}/usl-release.json"
    _write_remote(target, runner, release_path, json.dumps(release, indent=2, sort_keys=True) + "\n")
    resource_path = None
    resource = _resource_overlay(target)
    if resource is not None:
        resource_path = f"{generation_root}/compose.resources.json"
        _write_remote(target, runner, resource_path, resource, "0644")
    services = set(_runtime_images(runner, identity))
    overlay_path = f"{generation_root}/compose.generation.json"
    _write_remote(
        target,
        runner,
        overlay_path,
        _generation_overlay(
            volumes,
            release,
            services,
            target.value["ingress"],
            service_names=target.value["services"],
        ),
        "0644",
    )
    return release_path


def storage_command(arguments: argparse.Namespace) -> int:
    target = load_target(arguments.target, arguments.targets)
    runner = target.runner()
    runtime = inspect_runtime(target, runner)
    if arguments.action == "status":
        result = _storage_status(target, runner, runtime)
        print(json.dumps(result, indent=None if arguments.json else 2, sort_keys=True))
        return 0 if result["status"] == "passed" else 2
    inventory, totals = _storage_inventory(target, runner, runtime)
    capacity = _require_restore_capacity(
        target,
        runner,
        "storage-adoption",
        candidate_bytes={tier: size * 2 for tier, size in totals.items()},
    )
    plan = {
        "schema": "usl-storage-adoption-plan/v1",
        "target": target.name,
        "source_generation": runtime["generation"],
        "active_generation": arguments.generation,
        "rollback_generation": arguments.rollback_generation,
        "snapshot": arguments.snapshot,
        "volumes": inventory,
        "candidate_bytes": totals,
        "materialization_bytes": {tier: size * 2 for tier, size in totals.items()},
        "capacity": capacity,
        "confirmation": (
            f"{target.name}:{arguments.generation}:{arguments.rollback_generation}:{arguments.snapshot}"
            if arguments.generation and arguments.rollback_generation and arguments.snapshot
            else None
        ),
        "status": "planned",
    }
    if arguments.action == "plan":
        print(json.dumps(plan, indent=None if arguments.json else 2, sort_keys=True))
        return 0
    if not all((arguments.generation, arguments.rollback_generation, arguments.snapshot)):
        raise RuntimeError("storage adopt requires both generations and a snapshot")
    if arguments.generation == arguments.rollback_generation:
        raise RuntimeError("active and rollback generations must differ")
    if not re.fullmatch(r"[0-9a-f]{64}", arguments.snapshot):
        raise RuntimeError("storage adoption snapshot is invalid")
    if arguments.confirm != plan["confirmation"]:
        raise RuntimeError("storage adopt requires the exact target/generations/snapshot confirmation")
    marker = f"{Path(target.value['state_directory']).parents[1]}/gateway/{target.name}/maintenance"
    if runner.run(["test", "-f", marker], check=False).returncode:
        raise RuntimeError("storage adoption requires the persistent maintenance marker")
    cohort = set(target.value["services"].values())
    running = sorted(
        item.get("Service") for item in runtime["containers"]
        if item.get("Service") in cohort and item.get("State") == "running"
    )
    if running:
        raise RuntimeError(f"storage adoption requires stopped cohort services: {running}")
    identity = runtime["compose"]
    source_release_manifest = (
        (runtime.get("active_state") or {}).get("release_manifest")
        or target.value["release_manifest"]
    )
    created = {}
    releases = {}
    networks = {}
    for generation in (arguments.rollback_generation, arguments.generation):
        volumes, network = _create_generation_resources(target, runner, generation)
        created[generation] = volumes
        networks[generation] = network
        for role, source in runtime["volumes"].items():
            source_path = _volume_source_path(runner, source["name"])
            destination_path = _volume_source_path(runner, volumes[role])
            runner.run(
                [
                    "rsync", "-aHAXS", "--numeric-ids", "--sparse", "--",
                    source_path.rstrip("/") + "/", destination_path.rstrip("/") + "/",
                ],
            )
            verified = runner.run(
                [
                    "rsync", "-aHAXScn", "--numeric-ids", "--sparse", "--itemize-changes", "--",
                    source_path.rstrip("/") + "/", destination_path.rstrip("/") + "/",
                ],
            )
            if verified.stdout.strip():
                raise RuntimeError(f"storage adoption copy differs: {generation}/{role}")
        releases[generation] = _write_adopt_generation(
            target,
            runner,
            identity,
            generation,
            volumes,
            network,
            arguments.snapshot,
            source_release_manifest,
        )
    previous = {
        "generation": arguments.rollback_generation,
        "volumes": created[arguments.rollback_generation],
        "network": networks[arguments.rollback_generation],
        "release_manifest": releases[arguments.rollback_generation],
        "snapshot": arguments.snapshot,
    }
    active_path = f"{target.value['state_directory']}/active.json"
    _write_remote(
        target,
        runner,
        active_path,
        _active_generation_state(
            target,
            arguments.generation,
            created[arguments.generation],
            networks[arguments.generation],
            arguments.snapshot,
            releases[arguments.generation],
            previous,
        ),
    )
    result = {
        **plan,
        "active_volumes": created[arguments.generation],
        "rollback_volumes": created[arguments.rollback_generation],
        "status": "adopted",
    }
    print(json.dumps(result, indent=None if arguments.json else 2, sort_keys=True))
    return 0


def _read_path(target, runner, path: Path | str) -> str:
    path = Path(path)
    if path.is_file():
        return path.read_text(encoding="utf-8")
    return runner.run(["cat", str(path)]).stdout


def _release(target, runner, override: Path | None) -> tuple[dict, str, str]:
    active = read_active_state(target, runner) if override is None else None
    path = override or Path(
        active["release_manifest"] if active is not None else target.value["release_manifest"],
    )
    raw = _read_path(target, runner, path)
    try:
        value = validate_release(json.loads(raw))
    except (ValueError, json.JSONDecodeError) as error:
        raise RuntimeError(f"release manifest is invalid: {path}") from error
    canonical = json.dumps(value, separators=(",", ":"), sort_keys=True)
    return value, hashlib.sha256(canonical.encode()).hexdigest(), canonical


def _secret_file(target, runner) -> str:
    path = target.value["secrets"]["env_file"]
    text = runner.run(["cat", path]).stdout
    validate_secret_text(text, target.value["secrets"]["allowed_keys"])
    return path


def _prepare_secret_contract(target, runner) -> str:
    """Require a complete, direct and owner-protected release secret file."""
    path = _secret_file(target, runner)
    resolved = runner.run(["readlink", "-f", "--", path]).stdout.strip()
    if resolved != path:
        raise RuntimeError("release secret file path is not direct")
    metadata = runner.run(["stat", "-c", "%F|%a", "--", path]).stdout.strip()
    try:
        kind, raw_mode = metadata.split("|", 1)
        mode = int(raw_mode, 8)
    except (ValueError, TypeError) as error:
        raise RuntimeError("release secret file metadata is invalid") from error
    if kind != "regular file" or mode & 0o077:
        raise RuntimeError("release secret file permissions are unsafe")
    text = runner.run(["cat", path]).stdout
    found = validate_secret_text(text, target.value["secrets"]["allowed_keys"])
    if found != sorted(target.value["secrets"]["allowed_keys"]):
        raise RuntimeError("release secret file is incomplete")
    for raw in text.splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and not line.split("=", 1)[1]:
            raise RuntimeError("release secret file contains an empty value")
    return path


def _local_restic_mounts(target) -> list[str]:
    # Restic reads and writes through its own container, not the host launcher.
    # Restore also needs write access for repository locks.
    return [
        argument
        for repository in target.value["backup"].values()
        if repository.startswith("/")
        for argument in ("--volume", f"{repository}:{repository}")
    ]


def _cohort_command(
    target,
    image: str,
    action: str,
    arguments: list[str],
    *,
    volumes=None,
) -> list[str]:
    if action == "anchor-verify":
        # Metadata-only verification never mounts application data or creates a
        # missing source volume while another proof is being published.
        return ["docker", "run", "--rm", "--network", target.value["compose"]["default_network"],
                "--env-file", target.value["secrets"]["env_file"],
                "--env", f"RESTIC_REPOSITORY={target.value['backup']['durable_repository']}",
                "--env", f"USL_BACKUP_CACHE_REPOSITORY={target.value['backup']['cache_repository']}",
                "--env", f"USL_TARGET={target.name}", *_local_restic_mounts(target), image, action, *arguments]
    volumes = volumes or target.value["volumes"]
    paths = target.value["paths"]
    command = [
        "docker",
        "run",
        "--rm",
        "--network",
        target.value["compose"]["default_network"],
        "--env-file",
        target.value["secrets"]["env_file"],
        "--env",
        f"RESTIC_REPOSITORY={target.value['backup']['durable_repository']}",
        "--env",
        f"USL_BACKUP_CACHE_REPOSITORY={target.value['backup']['cache_repository']}",
        "--env", f"USL_TARGET={target.name}",
        *_local_restic_mounts(target),
        # The image sets RESTIC_CACHE_DIR=/cache. Without a volume, every run
        # fetched the whole repository index from the bucket again.
        "--volume",
        f"{RESTIC_CACHE_VOLUME_PREFIX}{target.name}:/cache",
        "--volume",
        f"{target.value['state_directory']}:/cohort",
        "--volume",
        f"{volumes['odoo_filestore']['name']}:/source/odoo-data:ro",
        "--volume",
        f"{volumes['paperless_media']['name']}:/source/paperless-media:ro",
        "--volume",
        f"{volumes['paperless_data']['name']}:/source/paperless-data:ro",
        "--volume",
        f"{volumes['paperless_trash']['name']}:/source/paperless-trash:ro",
        "--volume",
        f"{volumes['paperless_consume']['name']}:/source/paperless-consume:ro",
        "--volume",
        f"{volumes['mcp_oauth']['name']}:/source/mcp-oauth:ro",
        "--volume",
        f"{paths['sign_secrets']['path']}:/source/sign-secrets:ro",
        image,
        action,
        *arguments,
    ]
    if "mcp_secrets" in paths:
        insertion = command.index(image)
        definition = paths["mcp_secrets"]
        if "files" in definition:
            command[insertion:insertion] = [
                argument
                for name, source in sorted(definition["files"].items())
                for argument in ("--volume", f"{source}:/source/mcp-secrets/{name}:ro")
            ]
        else:
            command[insertion:insertion] = [
                "--volume", f"{definition['path']}:/source/mcp-secrets:ro",
            ]
    if "renderer_secrets" in paths:
        insertion = command.index(image)
        command[insertion:insertion] = [
            "--volume", f"{paths['renderer_secrets']['path']}:/source/renderer-secrets:ro",
        ]
    if "paperless_personal_ai_keys" in paths:
        insertion = command.index(image)
        command[insertion:insertion] = [
            "--volume",
            f"{paths['paperless_personal_ai_keys']['path']}:/source/paperless-personal-ai-keys.json:ro",
        ]
    if paths["sign_evidence"]["required"]:
        insertion = command.index(image)
        command[insertion:insertion] = [
            "--volume",
            f"{paths['sign_evidence']['path']}:/source/sign-evidence:ro",
        ]
    return command


def _database_environment(target) -> list[str]:
    values = []
    for prefix, database in (("ODOO", target.value["databases"]["odoo"]), ("PAPERLESS", target.value["databases"]["paperless"])):
        values.extend(
            (
                "--env",
                f"{prefix}_DB_HOST={database['service']}",
                "--env",
                f"{prefix}_DB_PORT=5432",
                "--env",
                f"{prefix}_DB_NAME={database['name']}",
                "--env",
                f"{prefix}_DB_USER={database['user']}",
            ),
        )
    return values


def _run_cohort(
    target,
    runner,
    image: str,
    action: str,
    arguments: list[str],
    environment: list[str] | None = None,
    *,
    volumes=None,
    input_text: str | None = None,
):
    if target.value["environment"] == "production" and action in {"retention-plan", "retention-apply"}:
        anchor = _usable_recovery_anchor(target, runner)
        arguments = [*arguments, "--protected-anchor-json", json.dumps(anchor, sort_keys=True)]
    command = _cohort_command(target, image, action, arguments, volumes=volumes)
    if action == "anchor-verify" and type(getattr(runner, "deadline_monotonic", None)) in (int, float):
        remaining = runner.deadline_monotonic - time.monotonic()
        if remaining <= 0:
            raise RuntimeError("recovery anchor publication exhausted its proof deadline; previous anchor preserved")
        insertion = command.index(image)
        command[insertion:insertion] = ["--entrypoint", "/usr/bin/timeout"]
        command[insertion + 3:insertion + 3] = ["--signal=TERM", "--kill-after=5s", f"{remaining:.3f}s", "/usr/local/bin/usl-cohort-runtime"]
    if input_text is not None:
        command.insert(2, "-i")
    if environment:
        insertion = command.index(image)
        command[insertion:insertion] = environment
    result = runner.run(command, **({"input_text": input_text} if input_text is not None else {}))
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        raise RuntimeError(f"cohort {action} returned no result")
    try:
        return json.loads(lines[-1])
    except json.JSONDecodeError as error:
        raise RuntimeError(f"cohort {action} returned invalid JSON") from error


def with_writers_paused(
    runner,
    identity: dict,
    services: list[str],
    callback,
    *,
    resume_after_success: bool = True,
):
    runner.run(compose_command(identity, ["stop", "--timeout", "30", *services]))
    succeeded = False
    try:
        result = callback()
        succeeded = True
        return result
    finally:
        if resume_after_success or not succeeded:
            runner.run(
                compose_command(
                    identity,
                    ["up", "--detach", "--wait", "--no-recreate", "--no-deps", *services],
                ),
            )


def _ensure_image(runner, image: str) -> None:
    present = runner.run(["docker", "image", "inspect", image], check=False)
    if present.returncode:
        if getattr(runner, "read_only", False):
            raise RuntimeError(f"image is not present on the host and observation never pulls: {image}")
        runner.run(["docker", "pull", image])


def _operations_image(release: dict) -> str:
    """Use the selected operations runtime, independently of the data's release."""
    image = os.environ.get("USL_OPERATIONS_IMAGE")
    if image is None:
        # The release reader already validates this signed immutable reference.
        return release["components"]["backup-tool"]["digest_reference"]
    if not re.fullmatch(r"ghcr\.io/unstaticlabs/usl-odoo-backup@sha256:[0-9a-f]{64}", image):
        raise RuntimeError("operations image must be an immutable backup-tool reference")
    return image


def _require_prepared_database_tool(runner, image: str) -> None:
    result = runner.run([
        "docker", "run", "--rm", "--network", "none", "--read-only",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", image, "capabilities",
    ], check=False)
    try:
        capability = json.loads(result.stdout) if result.returncode == 0 else {}
    except ValueError:
        capability = {}
    if not isinstance(capability, dict) or capability.get("prepared_odoo_database") is not True:
        raise RuntimeError(
            "backup tool did not confirm prepared Odoo database support; "
            "select a qualified immutable backup tool with USL_OPERATIONS_IMAGE"
        )


def _release_images(release: dict, mcp_authority: dict | None = None) -> list[str]:
    """Return Odoo-cohort images needed before a restore can start.

    MCP has an independently admitted release ledger. Its image comes from the
    GitOps Compose generation and must never be downgraded to the MCP build that
    happened to qualify this Odoo release.
    """
    images = {
        _operations_image(release),
        release["components"]["distribution"]["digest_reference"],
        release["components"]["paperless"]["digest_reference"],
        release["components"]["sign-dss"]["digest_reference"],
        *(item["digest_reference"] for name, item in release["components"].items()
          if name in {"receipt-fetcher", "receipt-egress"}),
        release["renderer"]["image"],
    }
    if mcp_authority is not None:
        images.add(mcp_authority["image"])
    return sorted(images)


def _release_image(release: dict, component: str) -> str:
    if component == "renderer":
        return release["renderer"]["image"]
    return release["components"][component]["digest_reference"]


def _independent_mcp_image(
    target, images: dict[str, str], authority: dict | None = None,
) -> str:
    """Return MCP only when Compose agrees with its independent authority."""
    service = target.value["services"]["mcp"]
    image = images.get(service)
    if not isinstance(image, str) or not re.fullmatch(
        r"ghcr\.io/unstaticlabs/odoo-mcp@sha256:[0-9a-f]{64}", image,
    ):
        raise RuntimeError("independently admitted MCP image is missing or mutable")
    if authority is not None and image != authority["image"]:
        raise RuntimeError("GitOps MCP ledger and Compose image differ")
    return image


def _gitops_root() -> tuple[Path, str]:
    """Resolve the immutable GitOps checkout mounted by the fixed launcher."""
    root_value = os.environ.get("USL_RELEASE_GITOPS_ROOT", "")
    commit = os.environ.get("USL_RELEASE_GITOPS_COMMIT", "")
    if not root_value.startswith("/") or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise RuntimeError("exact GitOps identity is missing")
    root = Path(root_value)
    marker = root / ".usl-gitops-commit"
    if root.is_symlink() or not root.is_dir() or root.resolve() != root:
        raise RuntimeError("exact GitOps root is unsafe")
    if (
        marker.is_symlink()
        or not marker.is_file()
        or marker.resolve() != marker
        or marker.read_text(encoding="ascii").strip() != commit
    ):
        raise RuntimeError("exact GitOps commit marker differs")
    return root, commit


def _load_gitops_json(root: Path, relative: str) -> dict:
    path = root / relative
    try:
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise RuntimeError(f"GitOps release document is unavailable: {relative}") from error
    if path.is_symlink() or not path.is_file() or resolved != path or root not in resolved.parents:
        raise RuntimeError(f"GitOps release document is unsafe: {relative}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise RuntimeError(f"GitOps release document is invalid: {relative}") from error
    if not isinstance(value, dict):
        raise RuntimeError(f"GitOps release document is invalid: {relative}")
    return value


def _mcp_runtime_authority(target) -> dict | None:
    """Validate the independently promoted MCP state from the pinned GitOps tree."""
    if target.value["environment"] == "local":
        return None
    root, gitops_commit = _gitops_root()
    authority = _mcp_authority_from_gitops(
        target.value["environment"], gitops_commit,
        lambda relative: _load_gitops_json(root, relative),
    )
    return {**authority, "runtime_gitops_root": str(root)}


def _mcp_authority_from_gitops(environment: str, gitops_commit: str, load) -> dict:
    """Derive the MCP authority from one GitOps commit's ledger and manifest.

    ``load`` reads one GitOps document by its relative path. The launcher reads
    its local pinned checkout; an observer reads the deployed run directory on
    the host. Both reach the same digest for the same commit.
    """
    selected = load(f"komodo/releases/usl-odoo-{environment}-mcp.json")
    expected_fields = {
        "schema", "environment", "commit", "compatibility_sha256", "image",
        "oauth_vault_schema", "release_manifest",
    }
    if set(selected) != expected_fields:
        raise RuntimeError("GitOps MCP ledger fields differ")
    if (
        selected.get("schema") != "usl-odoo-mcp-environment-release/v1"
        or selected.get("environment") != environment
    ):
        raise RuntimeError("GitOps MCP ledger targets another environment")
    if (
        not re.fullmatch(r"[0-9a-f]{40}", str(selected.get("commit", "")))
        or not re.fullmatch(
            r"ghcr\.io/unstaticlabs/odoo-mcp@sha256:[0-9a-f]{64}",
            str(selected.get("image", "")),
        )
        or selected.get("oauth_vault_schema") != 1
    ):
        raise RuntimeError("GitOps MCP identity is invalid")
    release_manifest = selected.get("release_manifest")
    compatibility_sha256 = selected.get("compatibility_sha256")
    manifest_relative = f"komodo/releases/usl-odoo-{environment}-mcp-manifest.json"
    if release_manifest is None:
        raise RuntimeError("uncommissioned GitOps MCP cannot be runtime authority")
    if (
        not re.fullmatch(
            r"ghcr\.io/unstaticlabs/usl-odoo-mcp-release@sha256:[0-9a-f]{64}",
            str(release_manifest),
        )
        or not re.fullmatch(r"[0-9a-f]{64}", str(compatibility_sha256))
    ):
        raise RuntimeError("GitOps MCP release identity is invalid")
    manifest = load(manifest_relative)
    source = manifest.get("source") or {}
    image = manifest.get("image") or {}
    compatibility = manifest.get("compatibility") or {}
    if (
        manifest.get("schema") != "usl-odoo-mcp-oci-release/v2"
        or source.get("repository") != "https://github.com/unstaticlabs/odoo-mcp.git"
        or source.get("ref") != "refs/heads/main"
        or source.get("commit") != selected["commit"]
        or image.get("digest_reference") != selected["image"]
        or compatibility.get("sha256") != compatibility_sha256
        or (compatibility.get("oauth_vault") or {}).get("schema_version") != 1
    ):
        raise RuntimeError("GitOps MCP manifest and ledger differ")
    authority = {**selected, "gitops_commit": gitops_commit}
    authority["sha256"] = hashlib.sha256(json.dumps(
        authority, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    return authority


def _validate_candidate_mcp_support(release: dict, compatibility: dict) -> None:
    """Admission policy for a candidate, never a prerequisite to capture its baseline."""
    contract = release.get("mcp_contract") or {}
    version = re.fullmatch(
        r"(?P<major>0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
        r"(?:[-+][0-9A-Za-z.-]+)?",
        str(compatibility.get("server_version", "")),
    )
    if (
        contract.get("schema") != "usl-odoo-mcp-support/v1"
        or version is None
        or int(version.group("major")) != contract.get("supported_mcp_major")
        or contract.get("odoo_series") not in compatibility.get("supported_odoo_series", [])
    ):
        raise RuntimeError("GitOps MCP release is incompatible with Odoo")
    for required_name, available_name in (
        ("required_modules", "required_modules"),
        ("required_public_methods", "public_methods"),
        ("required_actions", "actions"),
    ):
        required = compatibility.get(required_name)
        available = contract.get(available_name)
        if (
            not isinstance(required, list)
            or not isinstance(available, list)
            or set(required) - set(available)
        ):
            raise RuntimeError(f"GitOps MCP {required_name} exceed Odoo support")
    required_identity = compatibility.get("required_agent_identity") or {}
    available_identity = contract.get("agent_identity") or {}
    if (
        required_identity.get("method") != available_identity.get("method")
        or required_identity.get("principal_kind") != available_identity.get("principal_kind")
        or not isinstance(required_identity.get("schema_version"), int)
        or not isinstance(available_identity.get("schema_version"), int)
        or required_identity["schema_version"] > available_identity["schema_version"]
        or not isinstance(required_identity.get("fields"), list)
        or not isinstance(available_identity.get("fields"), list)
        or set(required_identity["fields"]) - set(available_identity["fields"])
    ):
        raise RuntimeError("GitOps MCP Agent identity exceeds Odoo support")


def _candidate_mcp_authority(target, release: dict) -> dict | None:
    authority = _mcp_runtime_authority(target)
    if authority is not None:
        root, _commit = _gitops_root()
        manifest = _load_gitops_json(
            root, f"komodo/releases/usl-odoo-{target.value['environment']}-mcp-manifest.json",
        )
        _validate_candidate_mcp_support(release, manifest.get("compatibility") or {})
    return authority


GITOPS_RUN_ROOT = re.compile(
    r"(?P<root>/var/lib/usl-odoo/gitops-runs/(?P<commit>[0-9a-f]{40})\.[A-Za-z0-9._-]+)/",
)


def _deployed_gitops_run(target, runner, identity: dict) -> tuple[str, str]:
    """Read which GitOps commit the running cohort was started from.

    The launcher starts Compose from an immutable per-commit run directory,
    and the running containers carry that working directory in their labels.
    This reads it back; it never needs, and never sets, the launcher's
    ``USL_RELEASE_GITOPS_*`` variables.
    """
    working = str(identity.get("working_directory") or "")
    match = GITOPS_RUN_ROOT.match(working + "/")
    if match is None:
        raise RuntimeError(
            "exact GitOps identity is missing: the running Compose project was not "
            f"started from a pinned GitOps run ({working or 'no working directory'}); "
            "observation reads the deployed identity and never provisions one",
        )
    root, commit = match["root"], match["commit"]
    marker = runner.run(["cat", f"{root}/.usl-gitops-commit"], check=False)
    if marker.returncode or marker.stdout.strip() != commit:
        raise RuntimeError(f"deployed GitOps commit marker differs or is unavailable: {root}")
    return root, commit


def _load_deployed_gitops_json(runner, root: str, relative: str) -> dict:
    process = runner.run(["cat", f"{root}/{relative}"], check=False)
    if process.returncode:
        raise RuntimeError(f"deployed GitOps release document is unavailable: {relative}")
    try:
        value = json.loads(process.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"deployed GitOps release document is invalid: {relative}") from error
    if not isinstance(value, dict):
        raise RuntimeError(f"deployed GitOps release document is invalid: {relative}")
    return value


def _mcp_runtime_compose_identity(target, runner, fallback: dict) -> dict:
    """Independent MCP deployments may have newer Compose labels than Odoo."""
    service = target.value["services"]["mcp"]
    containers = runner.run([
        "docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={target.project}",
        "--filter", f"label=com.docker.compose.service={service}", "--format", "{{.ID}}",
    ]).stdout.split()
    if not containers:
        # Odoo's anchor can still name A's old MCP authority after an independent
        # M deployment. Neither that label nor the newest retained candidate
        # proves the latest admitted source once the MCP container is gone.
        raise RuntimeError(
            "MCP container is missing; restore the independently admitted MCP "
            "through its recovery procedure before retrying wake",
        )
    if len(containers) != 1:
        raise RuntimeError("MCP Compose identity is ambiguous")
    try:
        labels = json.loads(runner.run(["docker", "inspect", containers[0], "--format", "{{json .Config.Labels}}"]).stdout)
        if labels.get("com.docker.compose.project") != target.project or labels.get("com.docker.compose.service") != service:
            raise ValueError
        files = labels["com.docker.compose.project.config_files"].split(",")
        working = labels["com.docker.compose.project.working_dir"]
        environment = labels["com.docker.compose.project.environment_file"]
        if not files or not all(path.startswith("/") for path in [working, *files, *environment.split(",")]):
            raise ValueError
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError("MCP Compose provenance is invalid") from error
    return {**fallback, "working_directory": working, "compose_files": files, "environment_file": environment}


def _mcp_source_authority(target, runner, value: object) -> dict:
    """Validate safe MCP provenance shared with the independent GitOps launcher."""
    try:
        body = {key: item for key, item in value.items() if key != "sha256"}
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if (
            set(value) != {"schema", "target", "gitops_root", "gitops_commit", "image", "sha256"}
            or value["schema"] != "usl-mcp-runtime-source/v1" or value["target"] != target.name
            or value["sha256"] != digest
        ):
            raise ValueError
        root, commit = _deployed_gitops_run(target, runner, {"working_directory": value["gitops_root"] + "/authority"})
        if root != value["gitops_root"] or commit != value["gitops_commit"]:
            raise ValueError
        for path in (root, root + "/.usl-gitops-commit"):
            if runner.run(["readlink", "-f", "--", path]).stdout.strip() != path:
                raise ValueError
        authority = _mcp_authority_from_gitops(
            target.value["environment"], commit,
            lambda relative: _load_deployed_gitops_json(runner, root, relative),
        )
        if authority["image"] != value["image"]:
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise RuntimeError("deployed MCP source provenance is invalid") from error
    return {**authority, "runtime_gitops_root": root}


def _mcp_authority_service(authority: dict) -> dict:
    settings = {"image": authority["image"]}
    commit = authority.get("commit")
    if GIT_COMMIT.fullmatch(str(commit or "")):
        settings.update({
            "environment": {"MCP_BUILD_ID": commit},
            "labels": {"org.opencontainers.image.revision": commit},
        })
    return settings


def _independent_mcp_override(authority: dict) -> str:
    """The existing independent launcher's fixed candidate/rollback YAML."""
    image, commit = authority["image"], authority["commit"]
    return (
        "services:\n"
        "  odoo-mcp:\n"
        f"    image: {image}\n    environment:\n      MCP_BUILD_ID: {commit}\n    labels:\n      org.opencontainers.image.revision: {commit}\n"
        f"  odoo-mcp-oauth-init:\n    image: {image}\n"
    )


def _legacy_mcp_source(target, runner, path: str, content: str, *, authority_digest: str | None) -> dict:
    """Recover existing split authority from immutable retained GitOps ledgers."""
    try:
        candidates = json.loads(runner.run(["python3", "-c", MCP_RETAINED_LEDGER_SCAN, target.value["environment"]]).stdout)
        if not isinstance(candidates, list) or len(candidates) > 1000:
            raise ValueError
    except (TypeError, ValueError) as error:
        raise RuntimeError("retained MCP authority inventory is invalid") from error
    matches = []
    for candidate in candidates:
        try:
            root, commit, ledger = candidate["root"], candidate["gitops_commit"], candidate["ledger"]
            match = GITOPS_RUN_ROOT.fullmatch(root + "/")
            if match is None or match["commit"] != commit or not isinstance(ledger, dict):
                raise ValueError
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError("retained MCP authority inventory is invalid") from error
        # Discard unrelated archives before reading their manifests.
        if authority_digest is None:
            if content != _independent_mcp_override({"image": ledger.get("image"), "commit": ledger.get("commit")}):
                continue
        elif _digested_document({**ledger, "gitops_commit": commit})["sha256"] != authority_digest:
            continue
        source = _digested_document({
            "schema": "usl-mcp-runtime-source/v1", "target": target.name,
            "gitops_root": root, "gitops_commit": commit, "image": ledger.get("image"),
        })
        authority = _mcp_source_authority(target, runner, source)
        if authority_digest is not None and authority["sha256"] != authority_digest:
            continue
        matches.append(authority)
    if not matches:
        raise RuntimeError(f"deployed MCP source is unavailable for {path}; restore its retained GitOps context before retrying")
    identities = {json.dumps({key: item for key, item in value.items() if key not in {"gitops_commit", "sha256", "runtime_gitops_root"}}, sort_keys=True) for value in matches}
    if len(identities) != 1:
        raise RuntimeError("retained independent MCP authority is ambiguous")
    return matches[0]


def _observed_mcp_authority(target, runner, identity: dict) -> tuple[dict | None, dict]:
    """Prove MCP authority independently from the restored Odoo base, without writes."""
    if target.value["environment"] == "local":
        return None, {"source": "local"}
    root, commit = _deployed_gitops_run(target, runner, identity)
    files = identity.get("compose_files") or []
    path = files[-1] if files else ""
    authority_path = re.fullmatch(re.escape(target.value["state_directory"]) + r"/authorities/mcp-([0-9a-f]{64})\.json", path)
    independent_path = re.fullmatch(
        re.escape(str(Path(target.value["state_directory"]).parent))
        + r"/mcp/" + re.escape(target.name) + r"/rollbacks/[0-9a-f]{12}-[A-Za-z0-9_-]+/(?:candidate|rollback)\.yaml", path,
    )
    if not authority_path and not independent_path:
        raise RuntimeError("deployed MCP authority is not the final Compose file")
    process = runner.run(["cat", path], check=False)
    if process.returncode:
        raise RuntimeError(f"deployed MCP authority override is unreadable or differs: {path}")
    provenance = runner.run(["cat", path + ".source.json"], check=False)
    if provenance.returncode == 0:
        try:
            authority = _mcp_source_authority(target, runner, json.loads(provenance.stdout))
        except json.JSONDecodeError as error:
            raise RuntimeError("deployed MCP source provenance is invalid") from error
        source = "recorded-gitops-run"
    else:
        authority = _mcp_authority_from_gitops(
            target.value["environment"], commit,
            lambda relative: _load_deployed_gitops_json(runner, root, relative),
        )
        authority = {**authority, "runtime_gitops_root": root}
        source = "deployed-gitops-run"
        if (authority_path and authority["sha256"] != authority_path[1]) or (independent_path and process.stdout != _independent_mcp_override(authority)):
            authority = _legacy_mcp_source(target, runner, path, process.stdout, authority_digest=authority_path[1] if authority_path else None)
            source = "retained-gitops-run"
    if authority_path:
        if authority["sha256"] != authority_path[1]:
            raise RuntimeError("deployed MCP authority digest differs from its source")
        try:
            override = json.loads(process.stdout)
        except json.JSONDecodeError:
            override = None
        services = override.get("services") if isinstance(override, dict) else None
        mcp_service = target.value["services"]["mcp"]
        if (
            not isinstance(services, dict) or set(override) != {"services"}
            or mcp_service not in services or set(services) - {mcp_service, "odoo-mcp-oauth-init"}
            or services[mcp_service] not in ({"image": authority["image"]}, _mcp_authority_service(authority))
            or any(value != {"image": authority["image"]} for name, value in services.items() if name != mcp_service)
        ):
            raise RuntimeError(f"deployed MCP authority override is unreadable or differs: {path}")
    elif process.stdout != _independent_mcp_override(authority):
        raise RuntimeError("independent MCP override differs from its admitted source")
    return authority, {"source": source, "gitops_commit": authority["gitops_commit"], "override": path}


def _observed_admission_receipt(target, runner, runtime: dict) -> dict:
    """Validate the immutable admission receipt of the running generation."""
    generation = runtime.get("generation")
    if target.value["environment"] == "local":
        return {"status": "not-applicable", "generation": generation}
    if generation in {None, "adopted"}:
        # An adopted cohort predates generation receipts: nothing on the host
        # proves its admission, so the observer must not report it as proven.
        raise RuntimeError("the running cohort is adopted and has no generation admission receipt")
    path = f"{target.value['state_directory']}/generations/{generation}/admission.json"
    process = runner.run(["cat", path], check=False)
    if process.returncode:
        raise RuntimeError(f"generation admission receipt is unavailable: {path}")
    try:
        value = json.loads(process.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"generation admission receipt is invalid: {path}") from error
    release, _release_sha256, _release_raw = _release(target, runner, None)
    receipt = _validate_release_boundary_receipt(
        value,
        schema="usl-release-admission/v1",
        status="admitted",
        target=target,
        attempt=str(value.get("attempt", "")) if isinstance(value, dict) else "",
        release=release["identity"],
    )
    if receipt["generation"] != generation:
        raise RuntimeError("generation admission receipt names another generation")
    snapshot = (runtime.get("active_state") or {}).get("snapshot")
    if snapshot is not None and receipt["snapshot"] != snapshot:
        raise RuntimeError("generation admission receipt names another snapshot than the active state")
    return {
        "status": "verified",
        "path": path,
        "schema": receipt["schema"],
        "attempt": receipt["attempt"],
        "release": receipt["release"],
        "generation": receipt["generation"],
        "admitted_at": receipt["admitted_at"],
        "sha256": receipt["sha256"],
    }


def _with_mcp_runtime_authority(target, runner, identity: dict, authority: dict | None) -> dict:
    """Append the final MCP override so no historical overlay can downgrade it."""
    if authority is None:
        return identity
    authority_prefix = target.value["state_directory"] + "/authorities/"
    base_identity = {
        **identity,
        "compose_files": [
            path for path in identity["compose_files"] if not path.startswith(authority_prefix)
        ],
    }
    services = set(
        runner.run(compose_command(base_identity, ["config", "--services"])).stdout.splitlines(),
    )
    mcp_service = target.value["services"]["mcp"]
    if mcp_service not in services:
        raise RuntimeError("MCP service is absent from Compose")
    overridden = {mcp_service: _mcp_authority_service(authority)}
    if "odoo-mcp-oauth-init" in services:
        overridden["odoo-mcp-oauth-init"] = {"image": authority["image"]}
    root = f"{target.value['state_directory']}/authorities"
    path = f"{root}/mcp-{authority['sha256']}.json"
    runner.run(["install", "-d", "-m", "0700", root])
    _write_remote(
        target, runner, path,
        json.dumps({"services": overridden}, indent=2, sort_keys=True) + "\n",
        "0444",
    )
    source_root = authority.get("runtime_gitops_root")
    if source_root is not None:
        source = _digested_document({
            "schema": "usl-mcp-runtime-source/v1", "target": target.name,
            "gitops_root": source_root, "gitops_commit": authority["gitops_commit"], "image": authority["image"],
        })
        _write_remote(target, runner, path + ".source.json", json.dumps(source, indent=2, sort_keys=True) + "\n", "0444")
    result = {**base_identity, "compose_files": [*base_identity["compose_files"], path]}
    rendered = _runtime_images(runner, result)
    _independent_mcp_image(target, rendered, authority)
    if "odoo-mcp-oauth-init" in overridden and rendered.get("odoo-mcp-oauth-init") != authority["image"]:
        raise RuntimeError("MCP OAuth initializer differs from GitOps authority")
    return result


def _validate_runtime_release_images(target, runner, runtime: dict, release: dict) -> dict[str, str]:
    containers = {
        item.get("Service"): item.get("ID")
        for item in runtime["containers"]
        if item.get("State") == "running"
    }
    verified = {}
    for component, service_key in RELEASE_RUNTIME_SERVICES.items():
        if component != "renderer" and component not in release["components"]:
            continue
        service = target.value["services"][service_key]
        container = containers.get(service)
        if not container:
            raise RuntimeError(f"release service is not running: {service}")
        expected = _release_image(release, component)
        actual_id = runner.run(
            ["docker", "inspect", container, "--format", "{{.Image}}"],
        ).stdout.strip()
        expected_probe = runner.run(
            ["docker", "image", "inspect", expected, "--format", "{{.Id}}"],
            check=False,
        )
        if expected_probe.returncode:
            runner.run(["docker", "pull", expected])
            expected_probe = runner.run(
                ["docker", "image", "inspect", expected, "--format", "{{.Id}}"],
            )
        if actual_id != expected_probe.stdout.strip():
            raise RuntimeError(
                f"running {component} image differs from the selected release",
            )
        verified[component] = expected
    authority = _mcp_runtime_authority(target)
    if authority is not None:
        service = target.value["services"]["mcp"]
        container = containers.get(service)
        if not container:
            raise RuntimeError(f"release service is not running: {service}")
        actual = runner.run(
            ["docker", "inspect", container, "--format", "{{.Config.Image}}"],
        ).stdout.strip()
        if actual != authority["image"]:
            raise RuntimeError("running MCP image differs from GitOps authority")
        verified["mcp"] = authority["image"]
    return verified


def _filesystem_capacity(runner, path: str) -> tuple[str, int]:
    result = runner.run(["df", "--output=source,avail", "--block-size=1", path])
    try:
        fields = result.stdout.splitlines()[-1].split()
        return fields[0], int(fields[-1])
    except (IndexError, ValueError) as error:
        raise RuntimeError(f"disk capacity probe returned invalid output for {path}") from error


def _require_restore_capacity(
    target,
    runner,
    phase: str,
    *,
    candidate_bytes: dict[str, int] | None = None,
) -> dict:
    candidate_bytes = candidate_bytes or {}
    filesystems: dict[str, dict] = {}
    for tier, definition in target.value["storage"]["tiers"].items():
        source, available = _filesystem_capacity(runner, definition["path"])
        item = filesystems.setdefault(
            source,
            {
                "source": source,
                "tiers": [],
                "paths": [],
                "available_bytes": available,
                "candidate_bytes": 0,
                "reserve_bytes": 0,
            },
        )
        item["tiers"].append(tier)
        item["paths"].append(definition["path"])
        item["available_bytes"] = min(item["available_bytes"], available)
        item["candidate_bytes"] += candidate_bytes.get(tier, 0)
        item["reserve_bytes"] = max(item["reserve_bytes"], definition["reserve_bytes"])
    warning = False
    for source, item in filesystems.items():
        available = item["available_bytes"]
        warning = warning or available < CAPACITY_WARNING_BYTES
        if available < MINIMUM_FREE_BYTES:
            raise RuntimeError(
                f"restore {phase} refused on {source}: {_capacity_detail(available)}",
            )
        required = item["candidate_bytes"] + item["reserve_bytes"]
        item["required_bytes"] = required
        item["tiers"].sort()
        item["paths"].sort()
        if available < required:
            deficit = required - available
            raise RuntimeError(
                "restore capacity refused on "
                f"{source}: {available / 1024**3:.1f} GiB free, "
                f"{item['candidate_bytes'] / 1024**3:.1f} GiB measured candidate, "
                f"{item['reserve_bytes'] / 1024**3:.1f} GiB reserve, "
                f"{deficit / 1024**3:.1f} GiB deficit",
            )
        _report(
            "restore",
            phase,
            "capacity checked",
            f"{source} ({', '.join(item['tiers'])}): {_capacity_detail(available)}",
        )
    return {
        "schema": "usl-storage-capacity/v2",
        "filesystems": {source: filesystems[source] for source in sorted(filesystems)},
        "warning": warning,
    }


def _measure_candidate_bytes(target, runner, tool_image: str, runtime: dict) -> dict[str, int]:
    """Measure the additional persistent state a fresh generation must hold.

    Existing active and rollback generations are already reflected in free
    space, so they must not be added again. The estimate intentionally sums
    allocated file bytes rather than Docker volume metadata.
    """
    totals = {tier: 0 for tier in target.value["storage"]["tiers"]}
    seen: set[str] = set()
    for item in runtime["volumes"].values():
        name = item["name"]
        if name in seen:
            continue
        seen.add(name)
        measured = runner.run([
            "docker", "run", "--rm", "--volume", f"{name}:/source:ro",
            "--entrypoint", "du", tool_image, "-sb", "/source",
        ]).stdout.split()
        try:
            totals[item["tier"]] += int(measured[0])
        except (IndexError, ValueError) as error:
            raise RuntimeError(f"cannot measure persistent volume: {name}") from error
    for item in target.value["paths"].values():
        if not item.get("required") and item.get("class") != "durable":
            continue
        result = runner.run(["du", "-sb", item["path"]], check=False)
        if result.returncode:
            if item.get("required"):
                raise RuntimeError(f"cannot measure required persistent path: {item['path']}")
            continue
        try:
            totals[item["tier"]] += int(result.stdout.split()[0])
        except (IndexError, ValueError) as error:
            raise RuntimeError(f"cannot measure persistent path: {item['path']}") from error
    return totals


def _prepare_release_candidate(
    target,
    runner,
    release: dict,
    current: dict,
    *,
    upgrade_plan_sha256: str | None = None,
) -> dict:
    """Validate and cache a candidate without changing application runtime state."""
    _prepare_secret_contract(target, runner)
    if "receipt-fetcher" in release["components"]:
        secret_root = str(Path(target.value["secrets"]["env_file"]).parent / "receipts")
        runner.run(
            ["env", f"USL_RECEIPT_SECRET_ROOT={secret_root}", "bash", "-s"],
            input_text=(ROOT / "scripts/generate-receipt-fetcher-certs").read_text(),
        )
    mcp_authority = _candidate_mcp_authority(target, release)
    candidate_identity = _candidate_compose_identity(target, runner, current["compose"])
    for definition in target.value["storage"]["tiers"].values():
        path = definition["path"]
        if runner.run(["test", "-d", path], check=False).returncode:
            raise RuntimeError(f"release storage path is unavailable: {path}")
    for name in target.value["external_networks"].values():
        if runner.run(["docker", "network", "inspect", name], check=False).returncode:
            raise RuntimeError(f"release external network is unavailable: {name}")
    capacity_before_pull = _require_restore_capacity(target, runner, "prepare")
    for image in _release_images(release, mcp_authority):
        _ensure_image(runner, image)
    tool_image = _operations_image(release)
    _require_prepared_database_tool(runner, tool_image)
    candidate_bytes = _measure_candidate_bytes(target, runner, tool_image, current)
    capacity_after_pull = _require_restore_capacity(
        target, runner, "prepare image pull", candidate_bytes=candidate_bytes,
    )

    release_identity = {
        **candidate_identity,
        "profiles": sorted(set(candidate_identity.get("profiles", [])) | {"release"}),
    }
    services = set(
        runner.run(compose_command(release_identity, ["config", "--services"])).stdout.splitlines(),
    )
    temporary = runner.run(["mktemp", "-d", "/tmp/usl-release-prepare.XXXXXX"]).stdout.strip()
    if not re.fullmatch(r"/tmp/usl-release-prepare\.[A-Za-z0-9]{6}", temporary):
        raise RuntimeError("release Compose render workspace is invalid")
    try:
        resource_path = f"{temporary}/compose.resources.json"
        generation_path = f"{temporary}/compose.generation.json"
        resource = _resource_overlay(target)
        compose_files = list(candidate_identity["compose_files"])
        if resource is not None:
            _write_remote(target, runner, resource_path, resource, "0600")
            compose_files.append(resource_path)
        current_volumes = {role: item["name"] for role, item in current["volumes"].items()}
        _write_remote(
            target,
            runner,
            generation_path,
            _generation_overlay(
                current_volumes,
                release,
                services,
                target.value["ingress"],
                sign_secret_root=(
                    target.value["paths"]["sign_secrets"]["path"]
                    if target.value["environment"] == "production"
                    else None
                ),
                service_names=target.value["services"],
                quarantine=target.value["environment"] == "production",
            ),
            "0600",
        )
        compose_files.append(generation_path)
        render_identity = _with_mcp_runtime_authority(
            target, runner, {**release_identity, "compose_files": compose_files}, mcp_authority,
        )
        rendered = json.loads(
            runner.run(compose_command(render_identity, ["config", "--format", "json"])).stdout,
        )
        rendered_services = rendered.get("services")
        if not isinstance(rendered_services, dict):
            raise RuntimeError("release Compose render has no services")
        expected_images = {
            service: _release_image(release, component)
            for component, component_services in RELEASE_IMAGE_SERVICES.items()
            for service in component_services
            if service in rendered_services
        }
        if mcp_authority is not None:
            expected_images[target.value["services"]["mcp"]] = mcp_authority["image"]
            if "odoo-mcp-oauth-init" in rendered_services:
                expected_images["odoo-mcp-oauth-init"] = mcp_authority["image"]
        mismatched = {
            name: rendered_services[name].get("image")
            for name, image in expected_images.items()
            if rendered_services[name].get("image") != image
        }
        if mismatched:
            raise RuntimeError("release Compose image render differs: " + json.dumps(mismatched, sort_keys=True))
        canonical = json.dumps(rendered, sort_keys=True, separators=(",", ":"))
    finally:
        runner.run(["rm", "-rf", "--", temporary], check=False)
    return {
        "schema": "usl-release-prepare/v1",
        "target": target.name,
        "release": release["identity"],
        "gitops_commit": candidate_identity.get("gitops_commit"),
        "upgrade_plan_sha256": upgrade_plan_sha256,
        "compose_sha256": hashlib.sha256(canonical.encode()).hexdigest(),
        "services": sorted(rendered_services),
        "images": sorted(_release_images(release, mcp_authority)),
        "capacity": {
            "before_pull": capacity_before_pull,
            "after_pull": capacity_after_pull,
        },
        "runtime_changed": False,
        "status": "prepared",
    }


def _release_attempt(value: str | None, release_identity: str) -> str:
    if not isinstance(value, str) or not RELEASE_ATTEMPT.fullmatch(value):
        raise RuntimeError("release attempt identity is missing or invalid")
    if value == release_identity:
        raise RuntimeError("release attempt must be distinct from the desired release")
    return value


def _required_maintenance_endpoints(target) -> set[str]:
    endpoints = target.value["endpoints"]
    required = {
        endpoints["odoo"].rstrip("/") + "/web/health",
        endpoints["odoo"].rstrip("/") + "/websocket",
    }
    for service, path in (("paperless", "/api/schema/"), ("mcp", "/readyz")):
        origin = endpoints[service]
        if origin.startswith("https://"):
            required.add(origin.rstrip("/") + path)
    return required


def _maintenance_receipt(
    value: object,
    *,
    target: str,
    attempt: str,
    required_endpoints: set[str] | None = None,
) -> dict:
    expected = {"schema", "target", "attempt", "observed_at", "endpoints", "status", "sha256"}
    if not isinstance(value, dict) or set(value) != expected:
        raise RuntimeError("maintenance receipt fields differ")
    if (
        value["schema"] != "usl-maintenance-admission/v1"
        or value["target"] != target
        or value["attempt"] != attempt
        or value["status"] != "closed"
    ):
        raise RuntimeError("maintenance receipt identity differs")
    try:
        observed = datetime.fromisoformat(str(value["observed_at"]).replace("Z", "+00:00"))
    except ValueError as error:
        raise RuntimeError("maintenance receipt timestamp is invalid") from error
    if observed.tzinfo is None:
        raise RuntimeError("maintenance receipt timestamp has no timezone")
    endpoints = value["endpoints"]
    if not isinstance(endpoints, dict) or not endpoints:
        raise RuntimeError("maintenance receipt has no endpoints")
    if required_endpoints is not None and set(endpoints) != required_endpoints:
        raise RuntimeError("maintenance receipt endpoint coverage differs")
    for url, evidence in endpoints.items():
        if (
            not isinstance(url, str)
            or not url.startswith("https://")
            or not isinstance(evidence, dict)
            or set(evidence) != {"status_code", "body_sha256"}
            or evidence["status_code"] != 503
            or not re.fullmatch(r"[0-9a-f]{64}", str(evidence["body_sha256"]))
        ):
            raise RuntimeError("maintenance endpoint evidence is invalid")
    body = {key: item for key, item in value.items() if key != "sha256"}
    if value["sha256"] != hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
    ).hexdigest():
        raise RuntimeError("maintenance receipt digest differs")
    return value


def _prepare_receipt(value: object, *, target: str, attempt: str, release: str) -> dict:
    expected = {
        "schema", "target", "release", "attempt", "prepared_at", "compose_sha256",
        "gitops_commit", "upgrade_plan_sha256", "services", "images", "capacity",
        "runtime_changed", "status", "sha256",
    }
    if not isinstance(value, dict) or set(value) != expected:
        raise RuntimeError("release prepare receipt fields differ")
    if (
        value["schema"] != "usl-release-prepare/v1"
        or value["target"] != target
        or value["release"] != release
        or value["attempt"] != attempt
        or value["runtime_changed"] is not False
        or value["status"] != "prepared"
        or not re.fullmatch(r"[0-9a-f]{64}", str(value["compose_sha256"]))
        or (value["gitops_commit"] is not None
        and not re.fullmatch(r"[0-9a-f]{40}", str(value["gitops_commit"])))
        or (value["upgrade_plan_sha256"] is not None
        and not re.fullmatch(r"[0-9a-f]{64}", str(value["upgrade_plan_sha256"])))
    ):
        raise RuntimeError("release prepare receipt identity differs")
    try:
        prepared_at = datetime.fromisoformat(str(value["prepared_at"]).replace("Z", "+00:00"))
    except ValueError as error:
        raise RuntimeError("release prepare receipt timestamp is invalid") from error
    if prepared_at.tzinfo is None:
        raise RuntimeError("release prepare receipt timestamp has no timezone")
    body = {key: item for key, item in value.items() if key != "sha256"}
    if value["sha256"] != hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
    ).hexdigest():
        raise RuntimeError("release prepare receipt digest differs")
    return value


def _backup_run_receipt(
    value: object,
    *,
    target: str,
    run_id: str | None = None,
    require_quiesced: bool = False,
    expected_writer_services: list[str] | None = None,
) -> dict:
    """Validate an exact qualified cohort produced by ``backup create``."""
    required = {
        "schema", "run_id", "capture", "upload", "qualification", "performance",
        "runtime_images", "writers_quiesced", "writer_interval_complete",
        "writers_stopped_at", "writers_resumed_at", "quiescence", "status", "sha256",
    }
    # Receipts written before the online capture have no ``capture_mode``; every
    # one of them was taken with the writers stopped.
    if not isinstance(value, dict) or set(value) not in (required, required | {"capture_mode"}):
        raise RuntimeError("backup receipt fields differ")
    capture_mode = value.get("capture_mode", "quiesced")
    if capture_mode not in BACKUP_CAPTURE_MODES:
        raise RuntimeError("backup receipt capture mode is invalid")
    if value.get("schema") != "usl-backup-run/v2":
        raise RuntimeError("backup receipt schema differs")
    if value.get("status") != "qualified":
        raise RuntimeError("backup receipt is not qualified")
    if run_id is not None and value.get("run_id") != run_id:
        raise RuntimeError("backup receipt run identity differs")
    capture = value.get("capture")
    upload = value.get("upload")
    qualification = value.get("qualification")
    if not all(isinstance(item, dict) for item in (capture, upload, qualification)):
        raise RuntimeError("backup receipt cohort evidence is incomplete")
    try:
        validate_cohort_manifest(capture)
    except (ValueError, KeyError) as error:
        raise RuntimeError("backup receipt capture manifest is invalid") from error
    state_fields = {
        "schema", "cohort_schema", "run_id", "target", "durable_snapshot_id",
        "cache_snapshot_id", "status",
    }
    snapshot = qualification.get("durable_snapshot_id")
    cache_snapshot = qualification.get("cache_snapshot_id")
    if (
        capture.get("schema") != RECOVERY_COHORT_SCHEMA
        or capture.get("target") != target
        or not re.fullmatch(r"[0-9a-f]{64}", str(capture.get("release", {}).get("identity")))
        or set(upload) != state_fields
        or set(qualification) != state_fields | {"qualified_from_snapshot_id"}
        or upload.get("schema") != "usl-recovery-cohort-state/v1"
        or qualification.get("schema") != "usl-recovery-cohort-state/v1"
        or upload.get("run_id") != value.get("run_id")
        or qualification.get("run_id") != value.get("run_id")
        or upload.get("target") != target
        or qualification.get("target") != target
        or qualification.get("cohort_schema") != RECOVERY_COHORT_SCHEMA
        or qualification.get("status") != "qualified"
        or not re.fullmatch(r"[0-9a-f]{64}", str(snapshot))
        or not re.fullmatch(r"[0-9a-f]{64}", str(cache_snapshot))
        or upload.get("durable_snapshot_id") != qualification.get("qualified_from_snapshot_id")
        or not re.fullmatch(r"[0-9a-f]{64}", str(upload.get("durable_snapshot_id")))
        or upload.get("cache_snapshot_id") != cache_snapshot
    ):
        raise RuntimeError("backup receipt cohort identity differs")
    if not isinstance(value.get("runtime_images"), dict) or not value["runtime_images"]:
        raise RuntimeError("backup receipt runtime image evidence is invalid")
    for image in value["runtime_images"].values():
        if not isinstance(image, str) or "@sha256:" not in image:
            raise RuntimeError("backup receipt runtime image evidence is invalid")
    performance = value.get("performance")
    performance_fields = {
        "capture_pause_seconds", "writer_freeze_seconds", "writer_freeze_sla_seconds",
        "writer_freeze_sla_passed", "upload_seconds", "verification_seconds",
        "total_seconds",
    }
    if not isinstance(performance, dict) or set(performance) != performance_fields:
        raise RuntimeError("backup receipt performance evidence is invalid")
    try:
        created = datetime.fromisoformat(str(capture["created_at"]).replace("Z", "+00:00"))
    except ValueError as error:
        raise RuntimeError("backup receipt capture timestamp is invalid") from error
    if created.tzinfo is None:
        raise RuntimeError("backup receipt capture timestamp is invalid")
    if require_quiesced and (
        value.get("writers_quiesced") is not True
        or value.get("writer_interval_complete") is not False
        or value.get("writers_resumed_at") is not None
        or not isinstance(value.get("writers_stopped_at"), str)
    ):
        raise RuntimeError("staging checkpoint did not leave writers quiesced")
    quiescence = value.get("quiescence")
    if require_quiesced:
        required_quiescence = {
            "schema", "target", "run_id", "baseline_runtime_sha256",
            "writer_services", "prepared_at", "stopped_at", "status", "sha256",
        }
        if (
            not isinstance(quiescence, dict)
            or set(quiescence) != required_quiescence
            or quiescence["schema"] != "usl-backup-quiescence/v2"
            or quiescence["target"] != target
            or quiescence["run_id"] != value["run_id"]
            or quiescence["status"] != "quiesced"
            or not re.fullmatch(r"[0-9a-f]{64}", str(quiescence["baseline_runtime_sha256"]))
            or not isinstance(quiescence["writer_services"], list)
            or not quiescence["writer_services"]
            or (expected_writer_services is not None
            and quiescence["writer_services"] != expected_writer_services)
            or quiescence["stopped_at"] != value["writers_stopped_at"]
        ):
            raise RuntimeError("backup quiescence receipt is invalid")
        try:
            stopped = datetime.fromisoformat(
                str(quiescence["stopped_at"]).replace("Z", "+00:00"),
            )
        except ValueError as error:
            raise RuntimeError("backup quiescence timestamp is invalid") from error
        if stopped.tzinfo is None:
            raise RuntimeError("backup quiescence timestamp is invalid")
        body = {key: item for key, item in quiescence.items() if key != "sha256"}
        if quiescence["sha256"] != hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest():
            raise RuntimeError("backup quiescence receipt digest differs")
    elif quiescence is not None:
        raise RuntimeError("resumed backup unexpectedly claims writer quiescence")
    body = {key: item for key, item in value.items() if key != "sha256"}
    if value["sha256"] != hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
    ).hexdigest():
        raise RuntimeError("backup receipt digest differs")
    return value


def _resumed_capture_mode(target, runner, run_id: str) -> str:
    """The mode a backup run was captured in, from what it left on the host.

    An online capture pauses only the Sign services, which its quiescence
    artifact names. A run that left none was captured before online captures
    existed, with every writer stopped.
    """
    root = f"{target.value['state_directory']}/backup-runs/{run_id}"
    online = [target.value["services"][role] for role in BACKUP_ONLINE_PAUSE_SERVICE_ROLES]
    for filename in ("quiesced.json", "prepared.json"):
        result = runner.run(["cat", f"{root}/{filename}"], check=False)
        if not result.returncode:
            try:
                services = json.loads(result.stdout).get("writer_services")
            except (json.JSONDecodeError, AttributeError) as error:
                raise RuntimeError("resumed backup quiescence receipt is invalid") from error
            return "online" if services == online else "quiesced"
    return "quiesced"


def _backup_quiescence_receipt(
    *, target: str, run_id: str, baseline: str, services: list[str], status: str,
    prepared_at: str, stopped_at: str | None,
) -> dict:
    if status not in {"prepared", "quiesced", "resumed"}:
        raise RuntimeError("backup quiescence status is invalid")
    value = {
        "schema": "usl-backup-quiescence/v2",
        "target": target,
        "run_id": run_id,
        "baseline_runtime_sha256": baseline,
        "writer_services": services,
        "prepared_at": prepared_at,
        "stopped_at": stopped_at,
        "status": status,
    }
    value["sha256"] = hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    return value


def _validate_backup_quiescence_receipt(
    value: object, *, target: str, run_id: str, services: list[str],
) -> dict:
    required = {
        "schema", "target", "run_id", "baseline_runtime_sha256", "writer_services",
        "prepared_at", "stopped_at", "status", "sha256",
    }
    if not isinstance(value, dict) or set(value) != required:
        raise RuntimeError("backup quiescence receipt fields differ")
    if (
        value["schema"] != "usl-backup-quiescence/v2"
        or value["target"] != target
        or value["run_id"] != run_id
        or value["writer_services"] != services
        or value["status"] not in {"prepared", "quiesced", "resumed"}
        or not re.fullmatch(r"[0-9a-f]{64}", str(value["baseline_runtime_sha256"]))
        or (value["status"] == "prepared" and value["stopped_at"] is not None)
        or (value["status"] != "prepared" and not isinstance(value["stopped_at"], str))
    ):
        raise RuntimeError("backup quiescence receipt identity differs")
    timestamps = {}
    for field in ("prepared_at", "stopped_at"):
        if value[field] is None:
            continue
        try:
            timestamp = datetime.fromisoformat(str(value[field]).replace("Z", "+00:00"))
        except ValueError as error:
            raise RuntimeError("backup quiescence timestamp is invalid") from error
        if timestamp.tzinfo is None:
            raise RuntimeError("backup quiescence timestamp is invalid")
        timestamps[field] = timestamp
    if (
        "stopped_at" in timestamps
        and timestamps["stopped_at"] < timestamps["prepared_at"]
    ):
        raise RuntimeError("backup quiescence phase order is invalid")
    body = {key: item for key, item in value.items() if key != "sha256"}
    if value["sha256"] != hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest():
        raise RuntimeError("backup quiescence receipt digest differs")
    return value


def _staging_checkpoint_receipt(
    value: object,
    *,
    target,
    attempt: str,
    release: str,
) -> dict:
    required = {
        "schema", "target", "attempt", "candidate_release", "snapshot",
        "cache_snapshot", "baseline_generation", "baseline_release",
        "baseline_runtime_sha256",
        "upgrade_plan_sha256", "prepare_receipt_sha256",
        "maintenance_receipt_sha256", "resources_sha256", "controls_sha256",
        "checkpointed_at", "status", "sha256",
    }
    if not isinstance(value, dict) or set(value) != required:
        raise RuntimeError("staging checkpoint receipt fields differ")
    if (
        value["schema"] != "usl-staging-checkpoint/v1"
        or value["target"] != target.name
        or target.value["environment"] != "staging"
        or value["attempt"] != attempt
        or value["candidate_release"] != release
        or value["status"] != "checkpointed"
        or not re.fullmatch(r"[0-9a-f]{64}", str(value["snapshot"]))
        or not re.fullmatch(r"[0-9a-f]{64}", str(value["cache_snapshot"]))
        or not re.fullmatch(r"[0-9a-f]{64}", str(value["baseline_release"]))
        or not re.fullmatch(r"[0-9a-f]{64}", str(value["baseline_runtime_sha256"]))
        or any(
            not re.fullmatch(r"[0-9a-f]{64}", str(value[field]))
            for field in (
                "upgrade_plan_sha256", "prepare_receipt_sha256",
                "maintenance_receipt_sha256", "resources_sha256", "controls_sha256",
            )
        )
        or (value["baseline_generation"] is not None
        and not GENERATION_NAME.fullmatch(str(value["baseline_generation"])))
    ):
        raise RuntimeError("staging checkpoint receipt identity differs")
    try:
        created = datetime.fromisoformat(str(value["checkpointed_at"]).replace("Z", "+00:00"))
    except ValueError as error:
        raise RuntimeError("staging checkpoint timestamp is invalid") from error
    if created.tzinfo is None:
        raise RuntimeError("staging checkpoint timestamp is invalid")
    body = {key: item for key, item in value.items() if key != "sha256"}
    if value["sha256"] != hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
    ).hexdigest():
        raise RuntimeError("staging checkpoint receipt digest differs")
    return value


def _staging_reset_intent_receipt(value: object, *, target, admission: dict) -> dict:
    """Validate the immutable pre-production intent that authorizes a later reset."""
    required = {
        "schema", "staging_target", "staging_baseline_generation",
        "staging_baseline_release", "production_attempt", "production_release",
        "staging_baseline_runtime_sha256",
        "gitops_commit", "production_prepare_receipt_sha256",
        "production_upgrade_plan_sha256", "created_at", "status", "sha256",
    }
    if not isinstance(value, dict) or set(value) != required:
        raise RuntimeError("staging reset intent fields differ")
    if (
        value["schema"] != "usl-staging-reset-intent/v1"
        or value["staging_target"] != target.name
        or value["production_attempt"] != admission["attempt"]
        or value["production_release"] != admission["release"]
        or value["status"] != "planned"
        or not re.fullmatch(r"[0-9a-f]{64}", str(value["staging_baseline_release"]))
        or not re.fullmatch(
            r"[0-9a-f]{64}", str(value["staging_baseline_runtime_sha256"]),
        )
        or not re.fullmatch(r"[0-9a-f]{40}", str(value["gitops_commit"]))
        or not re.fullmatch(
            r"[0-9a-f]{64}", str(value["production_prepare_receipt_sha256"]),
        )
        or not re.fullmatch(
            r"[0-9a-f]{64}", str(value["production_upgrade_plan_sha256"]),
        )
        or (value["staging_baseline_generation"] is not None
        and not GENERATION_NAME.fullmatch(str(value["staging_baseline_generation"])))
    ):
        raise RuntimeError("staging reset intent identity differs")
    try:
        created = datetime.fromisoformat(str(value["created_at"]).replace("Z", "+00:00"))
    except ValueError as error:
        raise RuntimeError("staging reset intent timestamp is invalid") from error
    if created.tzinfo is None:
        raise RuntimeError("staging reset intent timestamp is invalid")
    body = {key: item for key, item in value.items() if key != "sha256"}
    if value["sha256"] != hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
    ).hexdigest():
        raise RuntimeError("staging reset intent digest differs")
    return value


def _staging_reset_deferred_receipt(
    *, target, admission: dict, intent: dict, observed: dict,
    observed_release: str, observed_runtime_sha256: str,
) -> dict:
    """Describe a no-touch reset deferral after staging advances."""
    body = {
        "schema": "usl-staging-reset-deferred/v1",
        "target": target.name,
        "production_attempt": admission["attempt"],
        "production_release": admission["release"],
        "intent_sha256": intent["sha256"],
        "baseline": {
            "generation": intent["staging_baseline_generation"],
            "release": intent["staging_baseline_release"],
            "runtime_sha256": intent["staging_baseline_runtime_sha256"],
        },
        "observed": {
            "generation": observed.get("generation"),
            "release": observed_release,
            "runtime_sha256": observed_runtime_sha256,
        },
        "reason": "staging-advanced",
        "deferred_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "status": "deferred",
    }
    body["sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    return body


def _runtime_baseline_sha256(runtime: dict) -> str:
    """Fingerprint every persistent/runtime identity relevant to cutover CAS."""
    compose = runtime.get("compose") or {}
    body = {
        "generation": runtime.get("generation"),
        "active_state": runtime.get("active_state"),
        "volumes": {
            role: {
                "name": item.get("name"),
                "path": item.get("path"),
            }
            for role, item in sorted((runtime.get("volumes") or {}).items())
        },
        "compose": {
            key: compose.get(key)
            for key in (
                "project", "working_directory", "environment_file", "profiles",
                "anchor_service", "compose_files", "gitops_commit",
            )
        },
    }
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
    ).hexdigest()


def _runtime_cas_sha256(target, runner, runtime: dict) -> str:
    """Bind runtime topology to rendered Compose and the exact active release."""
    release, release_sha256, _release_raw = _release(target, runner, None)
    mcp_authority = _mcp_runtime_authority(target)
    identity = _with_mcp_runtime_authority(
        target, runner, runtime["compose"], mcp_authority,
    )
    try:
        rendered = json.loads(runner.run(
            compose_command(identity, ["config", "--format", "json"]),
        ).stdout)
    except (KeyError, json.JSONDecodeError) as error:
        raise RuntimeError("runtime CAS Compose render is invalid") from error
    mcp_runtime_image = None
    if mcp_authority is not None:
        mcp_service = target.value["services"]["mcp"]
        containers = [
            item.get("ID") for item in runtime.get("containers", [])
            if item.get("Service") == mcp_service
        ]
        if len(containers) != 1:
            raise RuntimeError("runtime CAS MCP identity is ambiguous")
        mcp_runtime_image = runner.run([
            "docker", "inspect", containers[0], "--format", "{{.Config.Image}}",
        ]).stdout.strip()
        if mcp_runtime_image != mcp_authority["image"]:
            raise RuntimeError("runtime CAS MCP image differs from GitOps authority")
    body = {
        "runtime_sha256": _runtime_baseline_sha256({**runtime, "compose": identity}),
        "release": release["identity"],
        "release_manifest_sha256": release_sha256,
        "mcp_authority_sha256": None if mcp_authority is None else mcp_authority["sha256"],
        "mcp_runtime_image": mcp_runtime_image,
        "compose_sha256": hashlib.sha256(json.dumps(
            rendered, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest(),
    }
    return hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()


def _require_same_preparation(current: dict, receipt: dict) -> None:
    for field in (
        "target", "release", "gitops_commit", "upgrade_plan_sha256", "compose_sha256", "services", "images",
        "runtime_changed", "status",
    ):
        if current.get(field) != receipt.get(field):
            raise RuntimeError(f"release preparation changed after maintenance: {field}")


def _validated_release_upgrade_plan(target, value: object, release: dict) -> dict:
    if not isinstance(value, dict):
        raise PlanEvidenceError("upgrade plan must be a JSON object")
    if target.value["environment"] == "staging" and value.get("schema") == "usl-staging-upgrade-plan-evidence/v2":
        plan = verify_upgrade_plan(
            value,
            Path(target.value["plan_signing"]["public_key"]),
        )
    else:
        plan = validate_upgrade_plan(value)
    if plan["candidate_release"] != release["identity"]:
        raise ModuleReleaseError("upgrade plan targets another candidate")
    return plan


def _remove_materialization_workspace(target, runner, generation: str) -> None:
    root = target.value["state_directory"]
    if not GENERATION_NAME.fullmatch(str(generation)):
        raise RuntimeError("refusing to remove an invalid generation workspace")
    runner.run(["rm", "-rf", "--", f"{root}/generations/{generation}/work"])


@contextmanager
def _materialization_cleanup(target, runner, generation: str, network: str, volumes: dict[str, str]):
    database_containers: list[str] = []
    try:
        try:
            yield database_containers
        finally:
            for container in database_containers:
                runner.run(["docker", "rm", "--force", container], check=False)
            _remove_materialization_workspace(target, runner, generation)
    except BaseException:
        # The generation's network/volumes were already created by
        # _create_generation_resources before this context manager started; if
        # materialization fails after that, they are otherwise never adopted and
        # never torn down, leaking a `<project>-<generation>-recovery` network and
        # its volumes. Discard them once the database containers above are gone.
        _discard_generation_resources(target, runner, generation, network, volumes)
        raise


def _prepare_generation_volume_ownership(runner, release: dict, volumes: dict[str, str]) -> None:
    runner.run(
        [
            "docker",
            "run",
            "--rm",
            "--user",
            "0:0",
            "--volume",
            f"{volumes['odoo_filestore']}:/var/lib/odoo",
            "--entrypoint",
            "chown",
            release["components"]["distribution"]["digest_reference"],
            "1000:1000",
            "/var/lib/odoo",
            "/var/lib/odoo/filestore",
        ],
    )


def _wait_compose_services(target, runner, services: list[str], timeout: int = 120) -> None:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        pending = []
        for service in services:
            containers = runner.run(
                [
                    "docker", "ps", "-a",
                    "--filter", f"label=com.docker.compose.project={target.project}",
                    "--filter", f"label=com.docker.compose.service={service}",
                    "--format", "{{.ID}}",
                ],
            ).stdout.splitlines()
            if len(containers) != 1:
                pending.append(f"{service}:ambiguous")
                continue
            try:
                state = json.loads(runner.run(
                    ["docker", "inspect", containers[0], "--format", "{{json .State}}"],
                ).stdout)
            except json.JSONDecodeError as error:
                raise RuntimeError("rollback container state is invalid") from error
            health = state.get("Health", {}).get("Status")
            if state.get("Running") is not True or health not in {None, "healthy"}:
                pending.append(f"{service}:{health or state.get('Status', 'unknown')}")
        if not pending:
            return
        last = ", ".join(pending)
        time.sleep(2)
    raise RuntimeError(f"rollback services did not become ready: {last}")


def _start_rollback_identity(target, runner, identity: dict) -> None:
    """Start a rollback generation without returning legacy ingress to Odoo."""
    identity = _with_mcp_runtime_authority(
        target, runner, identity, _mcp_runtime_authority(target),
    )
    adoption = target.value["compose"].get("adoption")
    if adoption is None or identity.get("anchor_service") != adoption["legacy_anchor_service"]:
        runner.run(compose_command(
            identity,
            ["up", "--detach", "--wait", "--force-recreate", "--no-deps", *_compose_services(target, identity, runner)],
        ))
        return

    gateway = _gateway_container(target, runner)
    if not gateway:
        raise RuntimeError("legacy rollback requires the stable staging gateway")
    candidate_identity = _candidate_compose_identity(target, runner, identity)
    _validate_gateway_container(target, runner, gateway, candidate_identity)
    ingress = target.value["external_networks"]["ingress"]
    if _network_alias_owners(runner, ingress, "odoo-staging") != [gateway]:
        raise RuntimeError("legacy rollback gateway does not uniquely own public ingress")

    services = _compose_services(target, identity, runner)
    runner.run(compose_command(
        identity,
        ["up", "--no-start", "--force-recreate", "--no-deps", *services],
    ))
    legacy = runner.run(
        [
            "docker", "ps", "-a",
            "--no-trunc",
            "--filter", f"label=com.docker.compose.project={target.project}",
            "--filter", f"label=com.docker.compose.service={adoption['legacy_anchor_service']}",
            "--format", "{{.ID}}",
        ],
    ).stdout.splitlines()
    if len(legacy) != 1:
        raise RuntimeError("legacy rollback Odoo identity is ambiguous")
    networks = _container_networks(runner, legacy[0])
    default_network = target.value["compose"]["default_network"]
    if "odoo-staging-app" not in (networks.get(default_network) or {}).get("Aliases", []):
        raise RuntimeError("legacy rollback backend alias is missing")
    if ingress in networks:
        runner.run(["docker", "network", "disconnect", ingress, legacy[0]])
    if _network_alias_owners(runner, ingress, "odoo-staging") != [gateway]:
        raise RuntimeError("legacy rollback retained duplicate public ingress")
    runner.run(compose_command(identity, ["start", *services]))
    _wait_compose_services(target, runner, services)


def _rollback_after_failure(target, runner, identity: dict, error: Exception) -> None:
    _report("restore", "rollback", "started", f"activation failed: {error}")
    try:
        _start_rollback_identity(target, runner, identity)
    except Exception as rollback_error:
        raise RuntimeError(
            f"activation failed ({error}); rollback also failed ({rollback_error})",
        ) from error
    _report("restore", "rollback", "completed", "previous generation is running")


@contextmanager
def runtime_lock(target, runner, operation: str, run_id: str):
    root = target.value["state_directory"]
    lock = f"{root}/operation.lock"
    runner.run(["install", "-d", "-m", "0700", root])
    acquired = runner.run(["mkdir", lock], check=False)
    if acquired.returncode:
        raise RuntimeError(f"another operation already owns {target.name}: {lock}")
    owner = json.dumps(
        {
            "schema": "usl-operation-lock/v1",
            "target": target.name,
            "operation": operation,
            "run_id": run_id,
            "started_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        },
        sort_keys=True,
    )
    _write_remote(target, runner, f"{lock}/owner.json", owner + "\n")
    try:
        yield
    finally:
        runner.run(["rm", "-f", f"{lock}/owner.json"], check=False)
        runner.run(["rmdir", lock], check=False)


def _recover_interrupted_backup_lock(
    target,
    runner,
    *,
    run_id: str,
    quiescence: dict,
) -> bool:
    """Remove only an exact, crash-left backup lock under launcher exclusivity.

    The fixed host launcher holds its kernel ``flock`` across every lifecycle
    command.  Consequently, an inner lock observed by ``resume-staging`` cannot
    have a live owner.  This helper still requires the immutable host-side
    quiescence artifact for the same run before removing the lock; callers that
    bypass the launcher fail closed instead of guessing whether an owner lives.
    """
    root = target.value["state_directory"]
    lock = f"{root}/operation.lock"
    owner_result = runner.run(["cat", f"{lock}/owner.json"], check=False)
    if owner_result.returncode:
        present = runner.run(["test", "-d", lock], check=False)
        if present.returncode:
            return False
        raise RuntimeError("operation lock exists without exact owner evidence")
    try:
        owner = json.loads(owner_result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError("operation lock owner evidence is invalid") from error
    if (
        not isinstance(owner, dict)
        or set(owner) != {"schema", "target", "operation", "run_id", "started_at"}
        or owner.get("schema") != "usl-operation-lock/v1"
        or owner.get("target") != target.name
        or owner.get("operation") != "backup"
        or owner.get("run_id") != run_id
    ):
        raise RuntimeError("another operation still owns the target")
    try:
        started = datetime.fromisoformat(str(owner["started_at"]).replace("Z", "+00:00"))
    except ValueError as error:
        raise RuntimeError("operation lock timestamp is invalid") from error
    if started.tzinfo is None:
        raise RuntimeError("operation lock timestamp is invalid")

    artifact_root = f"{root}/backup-runs/{run_id}"
    exact_artifact = None
    for filename in ("quiesced.json", "prepared.json"):
        result = runner.run(["cat", f"{artifact_root}/{filename}"], check=False)
        if result.returncode:
            continue
        try:
            candidate = json.loads(result.stdout)
        except json.JSONDecodeError:
            continue
        if candidate.get("sha256") == quiescence.get("sha256"):
            exact_artifact = candidate
            break
    if exact_artifact != quiescence:
        raise RuntimeError("live or unproven backup lock cannot be recovered")
    removed = runner.run(["rm", "-f", f"{lock}/owner.json"], check=False)
    if removed.returncode or runner.run(["rmdir", lock], check=False).returncode:
        raise RuntimeError("interrupted backup lock could not be recovered")
    return True


def _safe_error_summary(error: BaseException) -> dict:
    """The failure message, when the raiser guarantees it carries no business data.

    A recorded ``error_type`` of ``ValueError`` tells an operator nothing: on
    2026-09-08 that single word was the whole durable record of six refused
    releases, while the sentence naming the table lived only in stdout.  Errors
    that mark themselves ``safe_summary`` state fixed text plus identifiers, so
    they are recorded in full.  Everything else keeps its type alone, because an
    arbitrary message can quote a row.
    """
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if getattr(error, "safe_summary", False):
            return {"error_summary": str(error)}
        error = error.__cause__ or error.__context__
    return {}


def _record_event(target, runner, run_id: str, operation: str, phase: str, status: str, **details) -> None:
    event = {
        "schema": "usl-operation-event/v1",
        "at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "target": target.name,
        "run_id": run_id,
        "operation": operation,
        "phase": phase,
        "status": status,
        **details,
    }
    path = f"{target.value['state_directory']}/runs/{run_id}.jsonl"
    content = json.dumps(event, sort_keys=True) + "\n"
    program = (
        "import os,pathlib,sys;"
        "p=pathlib.Path(sys.argv[1]);p.parent.mkdir(parents=True,exist_ok=True);"
        "f=p.open('ab');f.write(sys.stdin.buffer.read());f.flush();os.fsync(f.fileno());"
        "f.close();os.chmod(p,0o600)"
    )
    runner.run(["python3", "-c", program, path], input_text=content)
    if phase != "operation" or status != "started":
        detail = ""
        if "duration_seconds" in details:
            detail = f"{details['duration_seconds']:.3f}s"
        _report(operation, phase, status, detail)


def backup_command(arguments: argparse.Namespace) -> int:
    target = load_target(arguments.target, arguments.targets)
    leave_quiesced = bool(getattr(arguments, "leave_quiesced", False))
    # The release path stops every writer because its upgrade needs them stopped
    # anyway. Every other capture is taken online.
    capture_mode = "quiesced" if leave_quiesced else "online"
    if leave_quiesced and arguments.action != "create":
        raise RuntimeError("--leave-quiesced is valid only for backup create")
    if leave_quiesced and arguments.resume:
        raise RuntimeError("a resumed backup cannot establish writer quiescence")
    runner = target.runner()
    runtime = inspect_runtime(target, runner)
    release, release_sha, release_raw = _release(target, runner, arguments.release)
    _secret_file(target, runner)
    image = _operations_image(release)
    if arguments.action == "prune":
        if target.name != "staging" or not all(
            repository.startswith("/var/lib/usl-odoo/restic/staging/")
            for repository in target.value["backup"].values()
        ):
            raise RuntimeError("backup prune requires local staging repositories")
        run_id = f"retention-{datetime.now(UTC):%Y%m%dt%H%M%S}"
        with runtime_lock(target, runner, "retention", run_id):
            result = _run_cohort(target, runner, image, "retention-apply", [], volumes=runtime["volumes"])
            # Staging keeps its newest local captures.
            captures = _cleanup_captures(target, runner)
            paths = _validated_cleanup_captures(target, runner, captures)
            _delete_cleanup_resources(runner, [], [], [], [], paths)
            result = {**result, **captures}
    elif arguments.action == "list":
        result = _run_cohort(target, runner, image, "list", [], volumes=runtime["volumes"])
    elif arguments.action == "select":
        if target.name != "production":
            raise RuntimeError("backup selection is production-only")
        inventory = _run_cohort(
            target, runner, image, "list", [], volumes=runtime["volumes"],
        )
        snapshot = select_latest_recovery_snapshot(inventory.get("snapshots"))
        verified = _run_cohort(
            target,
            runner,
            image,
            "verify",
            ["--durable-snapshot", snapshot],
            volumes=runtime["volumes"],
        )
        _validate_recovery_selection(snapshot, verified)
        result = {
            "schema": "usl-recovery-selection/v1",
            "snapshot": snapshot,
            "verification": verified,
            "status": "selected",
        }
    elif arguments.action == "verify":
        if not arguments.snapshot:
            raise RuntimeError("backup verify requires --snapshot")
        result = _run_cohort(
            target,
            runner,
            image,
            "verify",
            ["--durable-snapshot", arguments.snapshot],
            volumes=runtime["volumes"],
        )
    else:
        if arguments.resume and arguments.run_id:
            raise RuntimeError("use either --run-id or --resume")
        run_id = arguments.resume or arguments.run_id or (
            f"{datetime.now(UTC):%Y%m%dt%H%M%Sz}-{release['source']['commit'][:8]}"
        )
        _ensure_image(runner, image)
        runtime_images = _validate_runtime_release_images(target, runner, runtime, release)
        with runtime_lock(target, runner, "backup", run_id):
            started = time.monotonic()
            _record_event(target, runner, run_id, "backup", "operation", "started")
            captured = None
            freeze_seconds = 0.0
            writers_stopped_at = None
            writers_resumed_at = None
            writer_services = []
            quiescence = None
            capture_maintenance = None
            baseline_runtime_sha256 = _runtime_cas_sha256(target, runner, runtime)
            if not arguments.resume:
                identity = compose_identity(target, runner)
                identity = _with_mcp_runtime_authority(
                    target, runner, identity, _mcp_runtime_authority(target),
                )
                writer_services = [
                    target.value["services"][name]
                    for name in (
                        BACKUP_WRITER_SERVICE_ROLES if capture_mode == "quiesced"
                        else BACKUP_ONLINE_PAUSE_SERVICE_ROLES
                    )
                ]

                def capture_phase(phase_arguments=(), *, with_release=True):
                    environment = [
                        *_database_environment(target),
                        "--env",
                        f"USL_TARGET={target.name}",
                        "--env",
                        f"USL_RELEASE_COMMIT={release['source']['commit']}",
                        "--env",
                        f"USL_RELEASE_IDENTITY={release['identity']}",
                        "--env",
                        f"USL_RELEASE_MANIFEST_SHA256={release_sha}",
                        "--env",
                        "USL_RELEASE_MANIFEST_STDIN=1",
                        "--env",
                        f"USL_RUNTIME_IMAGES_JSON={json.dumps(runtime_images, sort_keys=True)}",
                        "--env",
                        f"USL_OLLAMA_MODEL={target.value['ollama']['model']}",
                        "--env",
                        f"USL_OLLAMA_MANIFEST_SHA256={target.value['ollama']['manifest_sha256']}",
                        "--env",
                        f"USL_OLLAMA_DIMENSION={target.value['ollama']['dimension']}",
                    ]
                    return _run_cohort(
                        target,
                        runner,
                        image,
                        "capture",
                        ["--run-id", run_id, *phase_arguments],
                        environment,
                        volumes=runtime["volumes"],
                        input_text=release_raw if with_release else None,
                    )

                freeze_started = time.monotonic()
                prepared_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
                quiescence_root = f"{target.value['state_directory']}/backup-runs/{run_id}"
                runner.run(["install", "-d", "-m", "0700", quiescence_root])
                prepared_quiescence = _backup_quiescence_receipt(
                    target=target.name,
                    run_id=run_id,
                    baseline=baseline_runtime_sha256,
                    services=writer_services,
                    status="prepared",
                    prepared_at=prepared_at,
                    stopped_at=None,
                )
                _write_remote(
                    target, runner, f"{quiescence_root}/prepared.json",
                    json.dumps(prepared_quiescence, indent=2, sort_keys=True) + "\n", "0444",
                )
                _record_event(target, runner, run_id, "backup", "capture", "started")
                if capture_mode == "online":
                    pause_seconds = 0.0
                    try:
                        begun = capture_phase(
                            ["--mode", "online", "--phase", "begin"],
                        )
                        _record_event(
                            target, runner, run_id, "backup", "completeness", "completed",
                            **begun["completeness"],
                        )
                        pause_started = time.monotonic()
                        try:
                            runner.run(compose_command(
                                identity, ["stop", "--timeout", "30", *writer_services],
                            ))
                            stopped_quiescence = _backup_quiescence_receipt(
                                target=target.name,
                                run_id=run_id,
                                baseline=baseline_runtime_sha256,
                                services=writer_services,
                                status="quiesced",
                                prepared_at=prepared_at,
                                stopped_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                            )
                            _write_remote(
                                target, runner, f"{quiescence_root}/quiesced.json",
                                json.dumps(stopped_quiescence, indent=2, sort_keys=True) + "\n",
                                "0444",
                            )
                            capture_phase(
                                ["--mode", "online", "--phase", "sign"], with_release=False,
                            )
                        finally:
                            runner.run(compose_command(
                                identity,
                                ["up", "--detach", "--wait", "--no-recreate", "--no-deps", *writer_services],
                            ))
                            pause_seconds = round(time.monotonic() - pause_started, 3)
                        captured = capture_phase(
                            ["--mode", "online", "--phase", "finish"], with_release=False,
                        )
                        _write_remote(
                            target,
                            runner,
                            f"{quiescence_root}/capture.json",
                            json.dumps(captured, indent=2, sort_keys=True) + "\n",
                            "0444",
                        )
                    except Exception:
                        with suppress(Exception):
                            capture_phase(
                                ["--mode", "online", "--phase", "abort"], with_release=False,
                            )
                        raise
                    freeze_seconds = pause_seconds
                    _record_event(
                        target,
                        runner,
                        run_id,
                        "backup",
                        "capture",
                        "completed",
                        duration_seconds=round(time.monotonic() - freeze_started, 3),
                        sign_pause_seconds=pause_seconds,
                    )
                else:
                    capture_maintenance = backup_maintenance.acquire(target, runner, identity, run_id)
                    capture_succeeded = False
                    try:
                        runner.run(compose_command(
                            identity, ["stop", "--timeout", "30", *writer_services],
                        ))
                        writers_stopped_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
                        stopped_quiescence = _backup_quiescence_receipt(
                            target=target.name,
                            run_id=run_id,
                            baseline=baseline_runtime_sha256,
                            services=writer_services,
                            status="quiesced",
                            prepared_at=prepared_at,
                            stopped_at=writers_stopped_at,
                        )
                        _write_remote(
                            target, runner, f"{quiescence_root}/quiesced.json",
                            json.dumps(stopped_quiescence, indent=2, sort_keys=True) + "\n", "0444",
                        )
                        captured = capture_phase()
                        _write_remote(
                            target,
                            runner,
                            f"{quiescence_root}/capture.json",
                            json.dumps(captured, indent=2, sort_keys=True) + "\n",
                            "0444",
                        )
                        capture_succeeded = True
                    finally:
                        if not leave_quiesced or not capture_succeeded:
                            runner.run(compose_command(
                                identity,
                                ["up", "--detach", "--wait", "--no-recreate", "--no-deps", *writer_services],
                            ))
                            writers_resumed_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
                            backup_maintenance.release(runner, capture_maintenance)
                    if leave_quiesced:
                        quiescence = stopped_quiescence
                    freeze_seconds = round(time.monotonic() - freeze_started, 3)
                    _record_event(
                        target,
                        runner,
                        run_id,
                        "backup",
                        "capture",
                        "completed",
                        duration_seconds=freeze_seconds,
                    )
            else:
                capture_path = (
                    f"{target.value['state_directory']}/backup-runs/{run_id}/capture.json"
                )
                try:
                    captured = json.loads(_read_path(target, runner, Path(capture_path)))
                    validate_cohort_manifest(captured)
                except (json.JSONDecodeError, ValueError, KeyError) as error:
                    raise RuntimeError(
                        "resumed backup lacks its exact captured cohort manifest",
                    ) from error
                if (
                    captured.get("run_id") != run_id
                    or captured.get("target") != target.name
                    or captured.get("release", {}).get("identity") != release["identity"]
                    or captured.get("release", {}).get("manifest_sha256") != release_sha
                ):
                    raise RuntimeError("resumed backup capture identity differs")
                capture_mode = _resumed_capture_mode(target, runner, run_id)

            def resume_failed_quiescence() -> None:
                if not leave_quiesced or not writer_services:
                    return
                runner.run(compose_command(
                    identity,
                    ["up", "--detach", "--wait", "--no-recreate", "--no-deps", *writer_services],
                ))
                if _runtime_cas_sha256(
                    target, runner, inspect_runtime(target, runner),
                ) != baseline_runtime_sha256:
                    raise RuntimeError("writer recovery changed the backup baseline")
                backup_maintenance.release(runner, capture_maintenance)
            upload_started = time.monotonic()
            _record_event(target, runner, run_id, "backup", "upload", "started")
            try:
                uploaded = _run_cohort(
                    target,
                    runner,
                    image,
                    "push",
                    ["--run-id", run_id],
                    volumes=runtime["volumes"],
                )
            except Exception:
                resume_failed_quiescence()
                raise
            upload_seconds = round(time.monotonic() - upload_started, 3)
            _record_event(
                target,
                runner,
                run_id,
                "backup",
                "upload",
                "completed",
                duration_seconds=upload_seconds,
            )
            verify_started = time.monotonic()
            _record_event(target, runner, run_id, "backup", "verification", "started")
            try:
                qualified = _run_cohort(
                    target,
                    runner,
                    image,
                    "qualify",
                    ["--durable-snapshot", uploaded["durable_snapshot_id"]],
                    volumes=runtime["volumes"],
                )
            except Exception:
                resume_failed_quiescence()
                raise
            verify_seconds = round(time.monotonic() - verify_started, 3)
            total_seconds = round(time.monotonic() - started, 3)
            _record_event(
                target,
                runner,
                run_id,
                "backup",
                "operation",
                "completed",
                duration_seconds=total_seconds,
            )
            result = {
                "schema": "usl-backup-run/v2",
                "run_id": run_id,
                "capture": captured,
                "upload": uploaded,
                "qualification": qualified,
                "performance": {
                    "capture_pause_seconds": freeze_seconds,
                    "writer_freeze_seconds": None,
                    "writer_freeze_sla_seconds": 120,
                    "writer_freeze_sla_passed": None,
                    "upload_seconds": upload_seconds,
                    "verification_seconds": verify_seconds,
                    "total_seconds": total_seconds,
                },
                "runtime_images": runtime_images,
                "capture_mode": capture_mode,
                "writers_quiesced": leave_quiesced,
                "writer_interval_complete": False,
                "writers_stopped_at": writers_stopped_at,
                "writers_resumed_at": writers_resumed_at,
                "quiescence": quiescence,
                "status": "qualified",
            }
            result["sha256"] = hashlib.sha256(json.dumps(
                result, sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest()
            receipt_root = f"{target.value['state_directory']}/backup-runs/{run_id}"
            runner.run(["install", "-d", "-m", "0700", receipt_root])
            _write_remote(
                target,
                runner,
                f"{receipt_root}/receipt.json",
                json.dumps(result, indent=2, sort_keys=True) + "\n",
                "0444",
            )
            # The new capture is qualified and its receipt is written: every
            # older local copy is now a duplicate of verified Restic snapshots.
            pruned = _prune_superseded_captures(target, runner, run_id)
            _record_event(
                target, runner, run_id, "backup", "retention", pruned["status"],
                deleted_captures=len(pruned["deleted_captures"]),
            )
    print(json.dumps(result, indent=None if arguments.json else 2, sort_keys=True))
    return 0


def _validate_recovery_selection(snapshot: str, verified: dict) -> None:
    """Bind recovery admission to the exact complete production cohort."""
    if (
        verified.get("status") != "verified"
        or verified.get("durable_snapshot_id") != snapshot
        or verified.get("target") != "production"
        or verified.get("cohort_schema") != RECOVERY_COHORT_SCHEMA
    ):
        raise RuntimeError("selected production recovery snapshot verification differs")


def _psql(target, runner, identity, database_key: str, query: str) -> str:
    database = target.value["databases"][database_key]
    command = compose_command(
        identity,
        [
            "exec",
            "--no-TTY",
            database["service"],
            "psql",
            "--username",
            database["user"],
            "--dbname",
            database["name"],
            "--tuples-only",
            "--no-align",
            "--command",
            query,
        ],
    )
    return runner.run(command).stdout.strip()


def _python_probe(target, runner, identity, service_key: str, program: str) -> dict:
    service = target.value["services"][service_key]
    result = runner.run(
        compose_command(identity, ["exec", "--no-TTY", service, "python", "-c", program]),
    )
    try:
        value = json.loads(result.stdout.strip())
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{service} storage probe did not return JSON") from error
    if not isinstance(value, dict):
        raise RuntimeError(f"{service} storage probe did not return an object")
    return value


def _validate_mcp_readiness(value: object, *, require_oauth: bool) -> dict:
    if not isinstance(value, dict) or value.get("schema") != "usl-odoo-mcp-readiness/v1":
        raise RuntimeError("MCP readiness evidence schema differs")
    version = value.get("server_version")
    if not isinstance(version, str) or not re.fullmatch(r"1\.[0-9]+\.[0-9]+", version):
        raise RuntimeError("MCP readiness reports an unsupported server version")
    oauth = value.get("oauth")
    if not isinstance(oauth, dict) or oauth.get("schema_version") != 1:
        raise RuntimeError("MCP readiness reports an unsupported OAuth-vault schema")
    allowed_oauth = {"ready"} if require_oauth else {"ready", "disabled"}
    if oauth.get("status") not in allowed_oauth:
        raise RuntimeError("MCP OAuth vault is not ready")
    if value.get("status") != "ready" or not isinstance(value.get("targets"), int) or value["targets"] < 1:
        raise RuntimeError("MCP runtime is not ready")
    return {
        "schema": value["schema"],
        "server_version": version,
        "oauth": {
            "schema_version": oauth["schema_version"],
            "status": oauth["status"],
        },
        "targets": value["targets"],
        "status": value["status"],
    }


def _mcp_readiness(target, runner) -> dict:
    url = target.value["admission_endpoints"]["mcp"].rstrip("/") + "/readyz"
    result = runner.run(
        ["curl", "--silent", "--show-error", "--fail", "--max-time", "10",
         "--header", "Host: " + urlsplit(target.value["endpoints"]["mcp"]).netloc, url],
        check=False,
    )
    if result.returncode:
        raise RuntimeError("MCP readiness endpoint is unavailable")
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError("MCP readiness endpoint did not return JSON") from error
    return _validate_mcp_readiness(
        value,
        require_oauth=target.value["environment"] in {"production", "staging"},
    )


def _sign_readiness(target, runner, identity) -> dict:
    # This probe performs only trusted health reads. It records public trust
    # material identities, never provisioner keys, keystore values or secrets.
    program = (
        "import hashlib,json,os,pathlib,ssl,urllib.request;"
        "ca_url=os.environ['USL_SIGN_STEP_CA_URL'].rstrip('/');"
        "ca_bundle=os.environ['USL_SIGN_STEP_CA_CA_BUNDLE'];"
        "ca_ctx=ssl.create_default_context(cafile=ca_bundle);"
        "ca=json.load(urllib.request.urlopen(ca_url+'/health',context=ca_ctx,timeout=10));"
        "dss_url=os.environ['USL_SIGN_DSS_URL'].rstrip('/');"
        "dss_bundle=os.environ['USL_SIGN_DSS_CA_BUNDLE'];"
        "dss_ctx=ssl.create_default_context(cafile=dss_bundle);"
        "dss_ctx.load_cert_chain(os.environ['USL_SIGN_DSS_CLIENT_CERT'],os.environ['USL_SIGN_DSS_CLIENT_KEY']);"
        "req=urllib.request.Request(dss_url+'/v1/health',data=b'{}',headers={'Content-Type':'application/json','Accept':'application/json'});"
        "dss=json.load(urllib.request.urlopen(req,context=dss_ctx,timeout=10));"
        "assert ca.get('status')=='ok' and dss.get('ok') is True and dss.get('engineVersion')=='6.4';"
        "print(json.dumps({'schema':'usl-sign-readiness/v1','status':'ready',"
        "'step_ca':{'status':'ok','trust_sha256':hashlib.sha256(pathlib.Path(ca_bundle).read_bytes()).hexdigest()},"
        "'dss':{'status':'ok','engine_version':dss['engineVersion'],'trust_sha256':hashlib.sha256(pathlib.Path(dss_bundle).read_bytes()).hexdigest()}}))"
    )
    return _python_probe(target, runner, identity, "odoo", program)


def _validate_sign_readiness(value: object) -> dict:
    if (
        not isinstance(value, dict)
        or value.get("schema") != "usl-sign-readiness/v1"
        or value.get("status") != "ready"
        or not isinstance(value.get("step_ca"), dict)
        or not isinstance(value.get("dss"), dict)
        or value["step_ca"].get("status") != "ok"
        or value["dss"].get("status") != "ok"
        or value["dss"].get("engine_version") != "6.4"
    ):
        raise RuntimeError("Sign readiness evidence differs")
    for service in ("step_ca", "dss"):
        if not re.fullmatch(r"[0-9a-f]{64}", str(value[service].get("trust_sha256", ""))):
            raise RuntimeError("Sign public trust identity is invalid")
    return value


def _runtime_admission_evidence(target, runner, identity) -> dict:
    observation = None
    mcp_identity = identity
    if getattr(runner, "read_only", False):
        # Validate the Odoo context first, then follow MCP's own labels when an
        # independent deployment has advanced only that service.
        _deployed_gitops_run(target, runner, identity) if target.value["environment"] != "local" else None
        mcp_identity = _mcp_runtime_compose_identity(target, runner, identity) if target.value["environment"] != "local" else identity
        authority, observation = _observed_mcp_authority(target, runner, mcp_identity)
    else:
        authority = _mcp_runtime_authority(target)
        identity = _with_mcp_runtime_authority(target, runner, identity, authority)
        mcp_identity = identity
    images = _runtime_images(runner, mcp_identity)
    expected_mcp = _independent_mcp_image(target, images, authority)
    service = target.value["services"]["mcp"]
    containers = runner.run([
        "docker", "ps", "--filter", f"label=com.docker.compose.project={target.project}",
        "--filter", f"label=com.docker.compose.service={service}", "--format", "{{.ID}}",
    ]).stdout.splitlines()
    if len(containers) != 1:
        raise RuntimeError("running MCP identity is ambiguous")
    actual = runner.run(
        ["docker", "inspect", containers[0], "--format", "{{.Config.Image}}"],
    ).stdout.strip()
    if actual != expected_mcp:
        raise RuntimeError("running MCP image differs from GitOps authority")
    mcp = _mcp_readiness(target, runner)
    sign = _validate_sign_readiness(_sign_readiness(target, runner, identity))
    return {
        "mcp": mcp,
        "mcp_runtime": {
            "image": expected_mcp,
            "authority_sha256": None if authority is None else authority["sha256"],
            **({} if observation is None else {"observation": observation}),
        },
        "sign": sign,
    }


def _legacy_staging_baseline(target, runner, runtime: dict, release: dict) -> dict:
    """Prove the one v2 staging baseline without assuming candidate-only schema."""
    if target.value["environment"] != "staging" or release.get("schema") != "usl-release/v2":
        raise RuntimeError("legacy baseline admission requires an active staging v2 release")
    expected = set(_compose_services(target, runtime["compose"], runner))
    containers = {item.get("Service"): item for item in runtime["containers"]}
    unhealthy = sorted(
        service
        for service in expected
        if service not in containers
        or containers[service].get("State") != "running"
        or containers[service].get("Health") not in {None, "", "healthy"}
    )
    if unhealthy:
        raise RuntimeError("legacy staging services are not healthy: " + ", ".join(unhealthy))
    endpoints = {}
    paths = {"odoo": "/web/health?db_server_status=1", "paperless": "/api/", "mcp": "/healthz"}
    for name, path in paths.items():
        url = target.value["admission_endpoints"][name].rstrip("/") + path
        process = runner.run([
            "curl", "--silent", "--show-error", "--output", "/dev/null",
            "--write-out", "%{http_code}", "--max-time", "10", url,
        ], check=False)
        code = int(process.stdout) if process.returncode == 0 and process.stdout.isdigit() else 0
        ok = code == 200 if name in {"odoo", "mcp"} else 200 <= code < 500
        endpoints[name] = {"url": url, "status_code": code, "ok": ok}
    if not all(item["ok"] for item in endpoints.values()):
        raise RuntimeError("legacy staging baseline endpoint is unavailable")
    query = """
SELECT json_build_object(
  'database', current_database(),
  'companies', (SELECT count(*) FROM res_company),
  'users', (SELECT count(*) FROM res_users),
  'moves', (SELECT count(*) FROM account_move),
  'attachments', (SELECT count(*) FROM ir_attachment),
  'ledger_delta', (SELECT coalesce(sum(balance), 0) FROM account_move_line WHERE parent_state = 'posted')
)::text
"""
    try:
        database = json.loads(_psql(target, runner, runtime["compose"], "odoo", query))
    except (RuntimeError, json.JSONDecodeError) as error:
        raise RuntimeError("legacy staging baseline database probe failed") from error
    if (
        database.get("database") != target.value["databases"]["odoo"]["name"]
        or min(database.get(key, 0) for key in ("companies", "users", "moves", "attachments")) < 1
        or float(database.get("ledger_delta", 1)) != 0
    ):
        raise RuntimeError("legacy staging baseline business controls differ")
    body = {
        "schema": "usl-legacy-staging-baseline/v1",
        "target": target.name,
        "release_schema": release["schema"],
        "release_commit": release["source"]["commit"],
        "generation": runtime.get("generation"),
        "runtime_sha256": _runtime_cas_sha256(target, runner, runtime),
        "endpoints": endpoints,
        "database": database,
        "status": "passed",
    }
    body["sha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
    ).hexdigest()
    return body


def _runtime_boundary_gates(target, runner, targets: Path, runtime: dict) -> tuple[dict, dict]:
    """Use the active release's own boundary during rollback validation."""
    release, _release_sha256, _release_raw = _release(target, runner, None)
    if release.get("schema") == "usl-release/v2":
        baseline = _legacy_staging_baseline(target, runner, runtime, release)
        return baseline, baseline
    return _gate(health_command, target, targets), _gate(smoke_command, target, targets)


def _print_refusal(report: dict, target) -> None:
    """Name the failed controls on stderr: the release launcher keeps only that."""
    if report["failures"]:
        print(f"usl-stack: {_AdmissionCheckFailure(report, target)}", file=sys.stderr)


def health_command(arguments: argparse.Namespace) -> int:
    target = load_target(arguments.target, arguments.targets)
    runner = target.runner()
    status = inspect_runtime(target, runner)
    active_release, _, _ = _release(target, runner, None)
    receipts_enabled = "receipt-fetcher" in active_release["components"]
    expected = set(target.value["services"].values())
    if not receipts_enabled:
        expected -= {target.value["services"]["receipt_fetcher"], target.value["services"]["receipt_egress"]}
    containers = {item.get("Service"): item for item in status["containers"]}
    failures = []
    for service in sorted(expected):
        item = containers.get(service)
        if not item or item.get("State") != "running":
            failures.append(f"{service}:not-running")
        elif item.get("Health") not in {None, "", "healthy"}:
            failures.append(f"{service}:{item.get('Health')}")
    endpoints = {}
    paths = {"odoo": "/web/health?db_server_status=1", "paperless": "/api/", "mcp": "/readyz"}
    admission = target.value["admission_endpoints"]
    for name in ("odoo", "paperless", "mcp"):
        origin = admission[name]
        url = origin.rstrip("/") + paths[name]
        process = runner.run(
            [
                "curl",
                "--silent",
                "--show-error",
                "--output",
                "/dev/null",
                "--write-out",
                "%{http_code}",
                "--max-time",
                "10",
                "--header",
                "Host: " + urlsplit(target.value["endpoints"][name]).netloc,
                url,
            ],
            check=False,
        )
        code = int(process.stdout) if process.returncode == 0 and process.stdout.isdigit() else 0
        ok = code == 200 if name in {"odoo", "mcp"} else 200 <= code < 500
        endpoints[name] = {"url": url, "status_code": code, "ok": ok}
        if not ok:
            failures.append(f"{name}:http")
    ingress = target.value["ingress"]
    odoo_service = target.value["services"]["odoo"]
    config_probe = (
        "import configparser,json,os;"
        "c=configparser.ConfigParser();c.read('/etc/odoo/odoo.conf');"
        "o=c['options'];"
        "print(json.dumps({'proxy_mode':o.getboolean('proxy_mode'),"
        "'list_db':o.getboolean('list_db'),'dbfilter':o.get('dbfilter'),"
        "'workers':o.getint('workers'),'server_wide_modules':o.get('server_wide_modules'),"
        "'queue_channels':os.environ.get('ODOO_QUEUE_JOB_CHANNELS',''),"
        "'quarantined':os.environ.get('USL_PRODUCTION_CANDIDATE_QUARANTINED')=='1'}))"
    )
    config_result = runner.run(
        compose_command(
            status["compose"],
            ["exec", "--no-TTY", odoo_service, "python", "-c", config_probe],
        ),
        check=False,
    )
    odoo_config = None
    if config_result.returncode:
        failures.append("odoo:config-unreadable")
    else:
        try:
            odoo_config = json.loads(config_result.stdout.strip())
        except json.JSONDecodeError:
            failures.append("odoo:config-invalid")
        else:
            expected_config = {
                "proxy_mode": ingress["proxy_mode"],
                "list_db": ingress["list_db"],
                "dbfilter": ingress["dbfilter"],
            }
            if any(odoo_config.get(key) != value for key, value in expected_config.items()):
                failures.append("odoo:config-mismatch")
            if receipts_enabled:
                if target.value["environment"] == "production" and odoo_config.get("workers", 0) < 4:
                    failures.append("odoo:receipt-worker-capacity")
                modules = {
                    value.strip()
                    for value in odoo_config.get("server_wide_modules", "").split(",")
                }
                if "queue_job" not in modules:
                    failures.append("odoo:queue-job-not-loaded")
                channels = odoo_config.get("queue_channels", "").replace(" ", "")
                expected_channel = "root:0" if odoo_config.get("quarantined") else "root.receipt_fetch:2"
                if expected_channel not in channels.split(","):
                    failures.append("odoo:receipt-channel-capacity")

    receipt_mtls = receipt_containment = None
    receipt_networks = {}
    if receipts_enabled:
        receipt_mtls_probe = """
    import httpx, json, ssl
    socket_path = '/run/receipt-control/fetcher.sock'
    ca = '/run/secrets/receipt-fetcher/ca.crt'
    context = ssl.create_default_context(cafile=ca)
    context.load_cert_chain(
        '/run/secrets/receipt-fetcher/odoo.crt',
        '/run/secrets/receipt-fetcher/odoo.key',
    )
    valid = httpx.Client(
        transport=httpx.HTTPTransport(verify=context, uds=socket_path, retries=0),
        timeout=5,
        trust_env=False,
    )
    valid_ok = valid.get('https://usl-receipt-fetcher/healthz').status_code == 200
    valid.close()
    anonymous = httpx.Client(
        transport=httpx.HTTPTransport(verify=ca, uds=socket_path, retries=0),
        timeout=5,
        trust_env=False,
    )
    client_certificate_required = False
    try:
        anonymous.get('https://usl-receipt-fetcher/healthz')
    except httpx.HTTPError:
        client_certificate_required = True
    anonymous.close()
    print(json.dumps({
        'healthy': valid_ok,
        'client_certificate_required': client_certificate_required,
    }))
    """
        receipt_mtls_result = runner.run(
            compose_command(
                status["compose"],
                ["exec", "--no-TTY", odoo_service, "python", "-c", textwrap.dedent(receipt_mtls_probe)],
            ),
            check=False,
        )
        receipt_mtls = None
        if receipt_mtls_result.returncode:
            failures.append("receipt-fetcher:mtls")
        else:
            try:
                receipt_mtls = json.loads(receipt_mtls_result.stdout.strip())
            except json.JSONDecodeError:
                failures.append("receipt-fetcher:mtls-invalid")
            else:
                if receipt_mtls != {"healthy": True, "client_certificate_required": True}:
                    failures.append("receipt-fetcher:mtls")

        project = status["compose"]["project"]
        expected_networks = {
            target.value["services"]["receipt_fetcher"]: {f"{project}_receipt-proxy"},
            target.value["services"]["receipt_egress"]: {
                f"{project}_receipt-proxy",
                f"{project}_receipt-public",
            },
        }
        receipt_networks = {}
        for service, expected_service_networks in expected_networks.items():
            item = containers.get(service, {})
            actual = {
                value.strip()
                for value in str(item.get("Networks") or "").split(",")
                if value.strip()
            }
            receipt_networks[service] = sorted(actual)
            if actual != expected_service_networks:
                failures.append(f"{service}:network-boundary")

        receipt_containment_probe = """
    import httpx, json, socket
    business_names_blocked = True
    for host in ('odoo', 'db', 'paperless-webserver'):
        try:
            socket.getaddrinfo(host, 443)
            business_names_blocked = False
        except socket.gaierror:
            pass
    direct_egress_blocked = False
    try:
        connection = socket.create_connection(('1.1.1.1', 443), 1)
        connection.close()
    except OSError:
        direct_egress_blocked = True
    private_proxy_blocked = False
    try:
        client = httpx.Client(
            proxy='http://usl-receipt-egress:4750',
            verify=False,
            timeout=3,
            trust_env=False,
        )
        client.get('https://127.0.0.1/')
        client.close()
    except httpx.HTTPError:
        private_proxy_blocked = True
    print(json.dumps({
        'business_names_blocked': business_names_blocked,
        'direct_egress_blocked': direct_egress_blocked,
        'private_proxy_blocked': private_proxy_blocked,
    }))
    """
        fetcher_service = target.value["services"]["receipt_fetcher"]
        containment_result = runner.run(
            compose_command(
                status["compose"],
                ["exec", "--no-TTY", fetcher_service, "python", "-c", textwrap.dedent(receipt_containment_probe)],
            ),
            check=False,
        )
        receipt_containment = None
        if containment_result.returncode:
            failures.append("receipt-fetcher:containment")
        else:
            try:
                receipt_containment = json.loads(containment_result.stdout.strip())
            except json.JSONDecodeError:
                failures.append("receipt-fetcher:containment-invalid")
            else:
                if receipt_containment != {
                    "business_names_blocked": True,
                    "direct_egress_blocked": True,
                    "private_proxy_blocked": True,
                }:
                    failures.append("receipt-fetcher:containment")
    websocket_status = {"required": ingress["websocket"], "status_code": None, "ok": True}
    if ingress["websocket"]:
        origin = admission["odoo_websocket"].rstrip("/")
        public_origin = target.value["endpoints"]["odoo"].rstrip("/")
        # A release fails and rolls back on this probe. The websocket worker of a stack
        # started seconds ago can take longer than one short request to answer on a busy
        # host (production, 2026-11-26), so a refusal is asked again before it counts.
        websocket_ok = False
        for attempt in range(WEBSOCKET_PROBE_ATTEMPTS):
            if attempt:
                time.sleep(WEBSOCKET_PROBE_PAUSE_SECONDS)
            websocket_result = runner.run(
                [
                    "curl",
                    "--silent",
                    "--show-error",
                    "--include",
                    "--no-buffer",
                    "--http1.1",
                    "--max-time",
                    "5",
                    "--header",
                    "Connection: Upgrade",
                    "--header",
                    "Upgrade: websocket",
                    "--header",
                    f"Origin: {public_origin}",
                    "--header",
                    "Sec-WebSocket-Key: MDEyMzQ1Njc4OWFiY2RlZg==",
                    "--header",
                    "Sec-WebSocket-Version: 13",
                    origin + "/websocket",
                ],
                check=False,
            )
            first_line = websocket_result.stdout.splitlines()[0] if websocket_result.stdout else ""
            websocket_ok = first_line.startswith("HTTP/") and " 101 " in first_line
            if websocket_ok:
                break
        websocket_status = {"required": True, "status_code": 101 if websocket_ok else 0, "ok": websocket_ok}
        if not websocket_ok:
            failures.append("odoo:websocket")
    paperless = target.value["services"]["paperless"]
    ollama = target.value["ollama"]
    probe = (
        "import json,urllib.request;"
        f"u={ollama['url']!r};m={ollama['model']!r};"
        "t=json.load(urllib.request.urlopen(u+'/api/tags',timeout=10));"
        "x=[i for i in t.get('models',[]) if i.get('name')==m];"
        f"assert len(x)==1 and x[0].get('digest')=={ollama['manifest_sha256']!r};"
        "r=urllib.request.Request(u+'/api/embed',data=json.dumps({'model':m,'input':['USL health']}).encode(),headers={'Content-Type':'application/json'});"
        "e=json.load(urllib.request.urlopen(r,timeout=60)).get('embeddings',[]);"
        f"assert len(e)==1 and len(e[0])=={ollama['dimension']};"
        "print(json.dumps({'digest':x[0]['digest'],'dimension':len(e[0])}))"
    )
    identity = status["compose"]
    ollama_result = runner.run(
        compose_command(identity, ["exec", "--no-TTY", paperless, "python", "-c", probe]),
        check=False,
    )
    if ollama_result.returncode:
        failures.append("ollama:identity")
        ollama_status = None
    else:
        ollama_status = json.loads(ollama_result.stdout)
    try:
        service_evidence = _runtime_admission_evidence(target, runner, identity)
    except RuntimeError as error:
        failures.append("cohort:readiness-evidence")
        service_evidence = {"error": str(error)}
    result = {
        "schema": "usl-runtime-health/v1",
        "target": target.name,
        "status": "passed" if not failures else "failed",
        "failures": failures,
        "endpoints": endpoints,
        "configured_endpoints": target.value["endpoints"],
        "odoo_config": odoo_config,
        "receipt_mtls": receipt_mtls,
        "receipt_networks": receipt_networks,
        "receipt_containment": receipt_containment,
        "websocket": websocket_status,
        "ollama": ollama_status,
        "services": service_evidence,
    }
    print(json.dumps(result, indent=None if arguments.json else 2, sort_keys=True))
    _print_refusal(result, target)
    return 0 if not failures else 2


def _active_cron_policy(target, runner):
    """Validate a generation against the policy shipped with that generation."""
    declared = target.value["cron_policy"]
    if declared["mode"] == "unmanaged":
        return None
    release, _, _ = _release(target, runner, None)
    image = release["components"]["backup-tool"]["digest_reference"]
    _ensure_image(runner, image)
    raw = runner.run([
        "docker", "run", "--rm", "--network", "none", "--read-only",
        "--entrypoint", "cat", image, declared["path"],
    ]).stdout
    return parse_cron_policy(raw)


# One code per queue, so that a refused release names the queue to look at.
# failed_documents is reported but never refuses: it counts files that wait for a
# person in Documents. Health refuses an archive service that is down, and
# validate_restore refuses documents that fail during the upgrade, before activation.
FAILED_QUEUE_CODES = {
    "failed_mail": "odoo:failed-mail",
    "bank_failed": "odoo:failed-bank-imports",
    "payment_failed": "odoo:failed-payments",
    "sign_archive_failed": "odoo:failed-signature-archives",
}


def smoke_command(arguments: argparse.Namespace) -> int:
    target = load_target(arguments.target, arguments.targets)
    runner = target.runner()
    status = inspect_runtime(target, runner)
    identity = status["compose"]
    odoo_query = ODOO_CONTROL_SQL
    paperless_query = PAPERLESS_CONTROL_SQL
    try:
        odoo = json.loads(_psql(target, runner, identity, "odoo", odoo_query))
        paperless = json.loads(_psql(target, runner, identity, "paperless", paperless_query))
        cron_inventory = json.loads(
            _psql(target, runner, identity, "odoo", CRON_INVENTORY_SQL),
        )
        release_definitions_sha256 = release_definitions_digest(json.loads(
            _psql(target, runner, identity, "odoo", RELEASE_DEFINITIONS_SQL),
        ))
        odoo_storage = _python_probe(
            target,
            runner,
            identity,
            "odoo",
            "import json,os,pathlib;"
            "p=pathlib.Path('/var/lib/odoo/filestore')/os.environ['ODOO_DB_NAME'];"
            "print(json.dumps({'files':sum(1 for x in p.rglob('*') if x.is_file())}))",
        )
        paperless_storage = _python_probe(
            target,
            runner,
            identity,
            "paperless",
            "import json,pathlib;"
            "roots={'originals':'/usr/src/paperless/media/documents/originals',"
            "'archive':'/usr/src/paperless/media/documents/archive',"
            "'thumbnails':'/usr/src/paperless/media/documents/thumbnails',"
            "'tantivy':'/usr/src/paperless/data/index',"
            "'vectors':'/usr/src/paperless/data/llm_index'};"
            "print(json.dumps({k:sum(1 for x in pathlib.Path(v).rglob('*') if x.is_file()) for k,v in roots.items()}))",
        )
        service_evidence = _runtime_admission_evidence(target, runner, identity)
    except (RuntimeError, json.JSONDecodeError) as error:
        raise RuntimeError(f"read-only database smoke failed: {error}") from error
    failures = []
    cron_target = target.value["cron_policy"]
    try:
        cron_policy = _active_cron_policy(target, runner)
        cron_status = validate_cron_runtime(
            cron_policy,
            mode=cron_target["mode"],
            gates=cron_target["gates"],
            installed=cron_inventory["installed"],
            active=cron_inventory["active"],
            invalid_identity_count=cron_inventory["invalid_identity_count"],
        )
    except (CronPolicyError, KeyError, TypeError, RuntimeError) as error:
        if isinstance(error, RuntimeError) and not getattr(runner, "read_only", False):
            raise
        cron_status = {"status": "failed", "error": str(error)}
        failures.append("odoo:cron-policy")
    if float(odoo["ledger_delta"]) != 0:
        failures.append("accounting:unbalanced")
    if min(odoo["companies"], odoo["users"], odoo["moves"], odoo["attachments"]) < 1:
        failures.append("odoo:empty-control")
    failures.extend(code for key, code in FAILED_QUEUE_CODES.items() if odoo[key])
    if odoo["cron_failures"]:
        failures.append("odoo:cron-failures")
    if odoo.get("cron_lag"):
        cron_status["lagging_jobs"] = odoo["cron_lag"]
        cron_status["warning"] = "scheduled jobs are late; inspect after workers resume"
    if odoo_storage["files"] < odoo["stored_attachments"]:
        failures.append("odoo:filestore-coverage")
    if paperless["documents"] < 1 or paperless["with_ocr"] < 1:
        failures.append("paperless:empty-control")
    if paperless["missing_original_name"]:
        failures.append("paperless:missing-filename")
    if paperless_storage["originals"] < paperless["documents"]:
        failures.append("paperless:original-coverage")
    for role in ("archive", "thumbnails", "tantivy", "vectors"):
        if paperless_storage[role] < 1:
            failures.append(f"paperless:{role}-missing")
    admission = None
    if getattr(runner, "read_only", False):
        # A release runs smoke before it writes the receipt, so only an
        # observer of a deployed generation can ask for it.
        try:
            admission = _observed_admission_receipt(target, runner, status)
        except RuntimeError as error:
            admission = {"status": "failed", "error": str(error)}
            failures.append("release:admission-receipt")
    result = {
        "schema": "usl-runtime-smoke/v1",
        "target": target.name,
        "status": "passed" if not failures else "failed",
        "failures": failures,
        "controls": {"odoo": odoo, "paperless": paperless},
        "release_definitions_sha256": release_definitions_sha256,
        "cron_policy": cron_status,
        "services": service_evidence,
        "storage": {"odoo": odoo_storage, "paperless": paperless_storage},
        **({} if admission is None else {"admission": admission}),
    }
    print(json.dumps(result, indent=None if arguments.json else 2, sort_keys=True))
    _print_refusal(result, target)
    return 0 if not failures else 2


def generation_volume_names(target, generation: str) -> dict[str, str]:
    return {
        role: f"{target.project}-{generation}-{role.replace('_', '-')}"
        for role in target.value["volumes"]
    }


def generation_volume_path(target, generation: str, role: str) -> str:
    if not GENERATION_NAME.fullmatch(str(generation)):
        raise RuntimeError("generation name is invalid")
    if role not in target.value["volumes"]:
        raise RuntimeError("generation volume role is invalid")
    definition = target.value["volumes"][role]
    if definition["tier"] != "database":
        raise RuntimeError("only database-tier volumes have host paths")
    root = Path(target.value["storage"]["tiers"]["database"]["path"])
    generation_root = root / "usl-odoo" / target.name / "generations" / generation
    candidate = generation_root / role
    if candidate.parent != generation_root:
        raise RuntimeError("generation volume path escaped its generation root")
    return str(candidate)


def _create_generation_resources(target, runner, generation: str) -> tuple[dict[str, str], str]:
    volumes = generation_volume_names(target, generation)
    network = f"{target.project}-{generation}-recovery"
    created_volumes: list[str] = []
    created_paths: list[str] = []
    network_created = False
    try:
        for role, name in volumes.items():
            probe = runner.run(["docker", "volume", "inspect", name], check=False)
            if probe.returncode == 0:
                raise RuntimeError(f"generation volume already exists: {name}")
            tier = target.value["volumes"][role]["tier"]
            command = [
                "docker",
                "volume",
                "create",
                "--label",
                f"com.unstaticlabs.runtime.project={target.project}",
                "--label",
                f"com.unstaticlabs.runtime.target={target.name}",
                "--label",
                f"com.unstaticlabs.runtime.generation={generation}",
                "--label",
                f"com.unstaticlabs.runtime.role={role}",
                "--label",
                f"com.unstaticlabs.runtime.storage-tier={tier}",
            ]
            if tier == "database":
                device = generation_volume_path(target, generation, role)
                runner.run(["install", "-d", "-m", "0700", "--", device])
                created_paths.append(device)
                command.extend(
                    [
                        "--driver",
                        "local",
                        "--opt",
                        "type=none",
                        "--opt",
                        "o=bind",
                        "--opt",
                        f"device={device}",
                    ],
                )
            command.append(name)
            runner.run(command)
            created_volumes.append(name)
        probe = runner.run(["docker", "network", "inspect", network], check=False)
        if probe.returncode == 0:
            raise RuntimeError(f"generation network already exists: {network}")
        runner.run(
            [
                "docker",
                "network",
                "create",
                "--label",
                f"com.unstaticlabs.runtime.project={target.project}",
                "--label",
                f"com.unstaticlabs.runtime.target={target.name}",
                "--label",
                f"com.unstaticlabs.runtime.generation={generation}",
                network,
            ],
        )
        network_created = True
    except Exception:
        if network_created:
            runner.run(["docker", "network", "rm", network], check=False)
        for name in reversed(created_volumes):
            runner.run(["docker", "volume", "rm", name], check=False)
        for path in reversed(created_paths):
            runner.run(["rmdir", "--", path], check=False)
        raise
    return volumes, network


def _discard_generation_resources(target, runner, generation: str, network: str, volumes: dict[str, str]) -> None:
    """Roll back a fully-created generation whose materialization failed after creation.

    Complements `_create_generation_resources`'s own rollback, which only undoes a
    failure during creation itself; this undoes one whose network and volumes were
    all created successfully but the generation was never adopted.
    """
    runner.run(["docker", "network", "rm", network], check=False)
    for role, name in reversed(list(volumes.items())):
        runner.run(["docker", "volume", "rm", name], check=False)
        if target.value["volumes"][role]["tier"] == "database":
            runner.run(["rmdir", "--", generation_volume_path(target, generation, role)], check=False)


def _runtime_images(runner, identity: dict) -> dict[str, str]:
    result = runner.run(compose_command(identity, ["config", "--format", "json"]))
    try:
        config = json.loads(result.stdout)
        services = config["services"]
        return {name: value["image"] for name, value in services.items()}
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise RuntimeError("Compose image inventory is invalid") from error


def _generation_database_entrypoint(database_key: str, database: dict, image: str) -> list[str]:
    if database_key == "paperless":
        return [
            "--env", f"POSTGRES_USER={database['user']}", "--env", "POSTGRES_DB=postgres",
            "--entrypoint", "/bin/bash", image, "-ceu",
            f'export POSTGRES_PASSWORD="${database["password_key"]}"; '
            "exec /usr/local/bin/docker-entrypoint.sh postgres",
        ]
    role = database["user"]
    if database_key != "odoo" or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9-]{0,62}", role) or role == "postgres":
        raise RuntimeError("Odoo requires a distinct application role")
    if database["name"] in {"postgres", "template0", "template1"}:
        raise RuntimeError("Odoo requires a dedicated application database")
    initializer = Path(__file__).with_name("odoo_generation_init.sh").read_text(encoding="utf-8")
    return [
        "--env", "POSTGRES_USER=postgres", "--env", f"POSTGRES_DB={database['name']}",
        "--env", "POSTGRES_INITDB_ARGS=--auth-local=peer --auth-host=scram-sha-256",
        "--env", f"USL_PG_APP_USER={role}", "--env", f"USL_PG_APP_PASSWORD_KEY={database['password_key']}",
        "--entrypoint", "/bin/bash", image, "-ceu",
        'test ! -e "$PGDATA/PG_VERSION" || { echo "generation database already initialized" >&2; exit 1; }\n'
        'export POSTGRES_PASSWORD="$(head -c 32 /dev/urandom | base64)"\n'
        "set -o noclobber\ncat > /docker-entrypoint-initdb.d/90-usl-application.sh <<'USL_INIT'\n"
        + initializer
        + "USL_INIT\nchmod 755 /docker-entrypoint-initdb.d/90-usl-application.sh\n"
        "exec /usr/local/bin/docker-entrypoint.sh postgres",
    ]


def _ready_generation_database(runner, name: str, user: str) -> str:
    # The image uses a socket-only server for initialization. TCP opens after
    # the role, password, database and local operator mapping are all ready.
    for _attempt in range(60):
        ready = runner.run([
            "docker", "exec", name, "pg_isready", "--host", "127.0.0.1",
            "--username", user, "--dbname", "postgres",
        ], check=False)
        if ready.returncode == 0:
            return name
        time.sleep(1)
    raise RuntimeError(f"generation database did not become ready: {name}")


# Executed on the Docker host. Only the selected env-file line reaches Docker;
# the controller never transports its value, even when using an SSH runner.
_DATABASE_PASSWORD_LAUNCH = r"""
import subprocess
import sys

source, key = sys.argv[1:3]
prefix = key.encode("ascii") + b"="
selected = None
try:
    with open(source, "rb") as lines:
        for number, raw in enumerate(lines):
            if number == 0:
                raw = raw.removeprefix(b"\xef\xbb\xbf")
            line = raw.removesuffix(b"\n").removesuffix(b"\r").lstrip(b" \t")
            if not line.startswith(prefix):
                continue
            if selected is not None or not line[len(prefix):] or b"\x00" in line:
                sys.exit("database password entry is empty, invalid or duplicated")
            selected = line
except OSError:
    sys.exit("database password file is unreadable")
if selected is None:
    sys.exit("database password entry is missing")

# Use Docker's env-file parser, including its literal quotation marks, spaces
# and dollar signs. The detached container does not inherit the client's stdin.
try:
    run = subprocess.run(sys.argv[3:], input=selected + b"\n", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
except OSError:
    sys.exit("Docker could not be executed for the database container")
if run.returncode:
    sys.exit(f"Docker could not start the database container (exit {run.returncode}). Check the image, network and volume.")
"""


def _start_database_with_password(runner, environment_file, password_key, command):
    runner.run(["python3", "-c", _DATABASE_PASSWORD_LAUNCH, environment_file, password_key, *command])


def _start_generation_database(
    target,
    runner,
    generation: str,
    network: str,
    volume: str,
    image: str,
    database_key: str,
    alias: str,
) -> str:
    database = target.value["databases"][database_key]
    name = f"{target.project}-{generation}-{database_key}-db"
    _start_database_with_password(
        runner, target.value["secrets"]["env_file"], database["password_key"],
        [
            "docker",
            "run",
            "--detach",
            "--name",
            name,
            "--label",
            f"com.unstaticlabs.runtime.project={target.project}",
            "--label",
            f"com.unstaticlabs.runtime.generation={generation}",
            "--network",
            network,
            "--network-alias",
            alias,
            "--env-file", "/dev/stdin",
            "--volume",
            f"{volume}:/var/lib/postgresql/data",
            *_generation_database_entrypoint(database_key, database, image),
        ],
    )
    return _ready_generation_database(runner, name, database["user"])


def _materialize_command(
    source,
    target,
    image: str,
    snapshot: str,
    generation: str,
    network: str | list[str],
    volumes: dict[str, str],
    source_backup_env: str,
    target_environment_file: str | None = None,
    proof_identity: tuple[str, str] | None = None,
) -> list[str]:
    generation_root = f"{target.value['state_directory']}/generations/{generation}"
    command = [
        "docker",
        "run",
        "--rm",
        "--env-file",
        target_environment_file or target.value["secrets"]["env_file"],
        "--env-file",
        source_backup_env,
        "--env",
        f"RESTIC_REPOSITORY={source.value['backup']['durable_repository']}",
        "--env",
        f"USL_BACKUP_CACHE_REPOSITORY={source.value['backup']['cache_repository']}",
        *_local_restic_mounts(source),
        "--env",
        f"USL_TARGET={target.name}",
        "--env",
        f"USL_TARGET_ENVIRONMENT={target.value['environment']}",
        "--env",
        f"USL_RESTORE_GENERATION_CONFIRMED={generation}",
        "--env",
        f"USL_EXPECTED_RESTORE_CONFIRMATION={generation}",
        "--env",
        "USL_RESTORE_ODOO_PREPARED_DATABASE=1",
        *_database_environment(target),
        "--volume",
        f"{generation_root}/work:/cohort",
        "--volume",
        f"{volumes['odoo_filestore']}:/target/odoo-data",
        "--volume",
        f"{volumes['paperless_media']}:/target/paperless-media",
        "--volume",
        f"{volumes['paperless_data']}:/target/paperless-data",
        "--volume",
        f"{volumes['paperless_trash']}:/target/paperless-trash",
        "--volume",
        f"{volumes['paperless_consume']}:/target/paperless-consume",
        "--volume",
        f"{volumes['mcp_oauth']}:/target/mcp-oauth",
        "--volume",
        f"{generation_root}/mcp-secrets:/target/mcp-secrets",
        "--volume",
        f"{generation_root}/renderer-secrets:/target/renderer-secrets",
        "--volume",
        f"{generation_root}/paperless-secrets:/target/paperless-secrets",
        "--volume",
        f"{generation_root}/sign-secrets:/target/sign-secrets",
        "--volume",
        f"{generation_root}/sign-evidence:/target/sign-evidence",
        image,
        "materialize",
        "--durable-snapshot",
        snapshot,
    ]
    if proof_identity is not None:
        proof_id, container_name = proof_identity
        owned = ["--name", container_name, "--log-driver", "none"]
        for key, value in _recovery_proof_labels(proof_id, role="materializer").items():
            owned.extend(["--label", f"{key}={value}"])
        command[3:3] = owned
    for network_name in reversed([network] if isinstance(network, str) else network):
        command[3:3] = ["--network", network_name]
    return command


def _write_source_backup_environment(source, source_runner, target, target_runner, path: str) -> str:
    """Transfer only repository credentials, never source runtime secrets."""
    allowed = {
        "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "RESTIC_PASSWORD",
        "USL_BACKUP_CACHE_PASSWORD",
    }
    raw = source_runner.run(["cat", source.value["secrets"]["env_file"]]).stdout
    validate_secret_text(raw, source.value["secrets"]["allowed_keys"])
    selected: dict[str, str] = {}
    for line in raw.splitlines():
        if not line or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key in allowed:
            selected[key] = value
    if set(selected) != allowed or any(not value for value in selected.values()):
        raise RuntimeError("source backup credential contract is incomplete")
    text = "".join(f"{key}={selected[key]}\n" for key in sorted(selected))
    _write_remote(target, target_runner, path, text)
    return path


TREE_IDENTITY_PROGRAM = (
    "import hashlib,json,os,pathlib,stat,sys;"
    "r=pathlib.Path(sys.argv[1]);h=hashlib.sha256();n=0;b=0;"
    "exec(\"for p in sorted(r.rglob('*')):\\n s=p.lstat();rel=p.relative_to(r).as_posix();"
    "h.update((rel+chr(0)+oct(stat.S_IMODE(s.st_mode))+chr(0)).encode());"
    "n+=1;"
    "b+=s.st_size if p.is_file() else 0;"
    "h.update(p.read_bytes()) if p.is_file() else None\");"
    "print(json.dumps({'files':n,'bytes':b,'sha256':h.hexdigest()},sort_keys=True))"
)
# Describe an Odoo session store: how many files it holds, how many of them
# belong to somebody who is signed in, and the identifier of each of those.
# Identifiers are reported as digests so release evidence never carries session
# material.  Arguments: store root, staleness cutoff, identifier length.
SESSION_STORE_SURVEY_PROGRAM = """
import hashlib, json, pathlib, sys

root = pathlib.Path(sys.argv[1])
stale_before = float(sys.argv[2])
identifier_bytes = int(sys.argv[3])
survey = {
    "present": root.is_dir(),
    "files": 0,
    "unreadable": 0,
    "authenticated": 0,
    "anonymous": 0,
    "anonymous_stale": 0,
}
identities = set()
if survey["present"]:
    for path in root.glob("*/*"):
        if not path.is_file():
            continue
        survey["files"] += 1
        try:
            session = json.loads(path.read_text(encoding="utf-8"))
            modified = path.stat().st_mtime
        except (OSError, ValueError):
            survey["unreadable"] += 1
            continue
        if not isinstance(session, dict):
            survey["unreadable"] += 1
            continue
        if not session.get("uid"):
            survey["anonymous"] += 1
            if modified < stale_before:
                survey["anonymous_stale"] += 1
            continue
        survey["authenticated"] += 1
        identities.add(
            hashlib.sha256(path.name[:identifier_bytes].encode()).hexdigest()
        )
survey["identities"] = sorted(identities)
print(json.dumps(survey, sort_keys=True))
"""
# Drop the session files nobody is signed in to and nobody has touched since
# the cutoff.  A file that cannot be read is left alone: only a file this
# program has positively identified as abandoned may be removed.  Arguments:
# store root, staleness cutoff.
SESSION_STORE_PRUNE_PROGRAM = """
import json, pathlib, sys

root = pathlib.Path(sys.argv[1])
stale_before = float(sys.argv[2])
removed = 0
for path in sorted(root.glob("*/*")):
    if not path.is_file():
        continue
    try:
        session = json.loads(path.read_text(encoding="utf-8"))
        recent = path.stat().st_mtime >= stale_before
    except (OSError, ValueError):
        continue
    if recent or not isinstance(session, dict) or session.get("uid"):
        continue
    try:
        path.unlink()
    except OSError:
        continue
    removed += 1
for scatter in sorted(root.glob("*")):
    if scatter.is_dir():
        try:
            scatter.rmdir()
        except OSError:
            pass
print(json.dumps({"removed": removed}, sort_keys=True))
"""
# The tallies both programs agree on, and the shape release evidence keeps.
SESSION_STORE_COUNTS = (
    "files", "unreadable", "authenticated", "anonymous", "anonymous_stale",
)


def _preserve_staging_environment_state(target, runner, current: dict, volumes: dict[str, str]) -> dict:
    """Keep staging-owned OAuth state when business data is reseeded from production."""
    if target.value["environment"] != "staging":
        raise RuntimeError("staging environment-state preservation is staging-only")
    role = "mcp_oauth"
    source = _volume_source_path(runner, current["volumes"][role]["name"])
    destination = _volume_source_path(runner, volumes[role])
    mcp = target.value["services"]["mcp"]
    runner.run(compose_command(current["compose"], ["stop", "--timeout", "30", mcp]))
    try:
        source_identity = json.loads(runner.run(
            ["python3", "-c", TREE_IDENTITY_PROGRAM, source],
        ).stdout)
        common = ["-aHAXS", "--numeric-ids", "--sparse", "--delete", "--"]
        runner.run(["rsync", *common, source.rstrip("/") + "/", destination.rstrip("/") + "/"])
        verified = runner.run([
            "rsync", "-aHAXScn", "--numeric-ids", "--sparse", "--delete",
            "--itemize-changes", "--", source.rstrip("/") + "/", destination.rstrip("/") + "/",
        ])
        destination_identity = json.loads(runner.run(
            ["python3", "-c", TREE_IDENTITY_PROGRAM, destination],
        ).stdout)
        if verified.stdout.strip() or destination_identity != source_identity:
            raise RuntimeError("staging MCP OAuth preservation differs")
    finally:
        runner.run(compose_command(
            current["compose"], ["up", "--detach", "--wait", "--no-recreate", "--no-deps", mcp],
        ))
    return {
        "schema": "usl-staging-environment-state/v1",
        "mcp_oauth": {"source": source_identity, "destination": destination_identity},
        "status": "preserved",
    }


def _session_store_survey(runner, path: str, stale_before: float) -> dict:
    return json.loads(
        runner.run([
            "python3", "-c", SESSION_STORE_SURVEY_PROGRAM,
            path, repr(stale_before), str(ODOO_SESSION_IDENTIFIER_BYTES),
        ]).stdout,
    )


def _session_store_counts(survey: dict) -> dict:
    return {name: survey[name] for name in SESSION_STORE_COUNTS}


def _preserve_session_store(runner, current: dict, volumes: dict[str, str]) -> dict:
    """Carry the live Odoo HTTP session store into the candidate generation.

    Every rollout materializes a brand-new Odoo data volume and restores only
    ``filestore/<database>`` into it.  Odoo keeps its HTTP sessions as files
    under ``sessions/`` in that same volume, so without this step each release
    hands the candidate an empty session store and returns every signed-in
    person to the Pocket ID login screen.

    The receipt names the people the rollout is responsible for: the identifier
    of every session that was signed in when the copy ran.  Comparing whole
    session ids would prove nothing, because Odoo rotates the id of a live
    session every few hours while keeping its identifier.  Identifiers are
    recorded as digests, so the evidence carries no session material.

    Sessions are environment-local authentication material.  They are copied
    host-side between the outgoing and incoming generation volumes of the same
    target and never enter a backup repository or cross an environment
    boundary.  Session continuity is convenience state rather than an integrity
    control, so a failure here is reported as evidence and never fails a
    release: logging people out is strictly better than refusing the rollout.
    """
    receipt: dict = {
        "schema": "usl-session-store-preservation/v2",
        "sessions": None,
        "identities": [],
        "activated": None,
        "status": "skipped",
        "detail": "",
    }
    role = "odoo_filestore"
    stale_before = time.time() - SESSION_STORE_ANONYMOUS_GRACE_SECONDS
    try:
        source = os.path.join(
            _volume_source_path(runner, current["volumes"][role]["name"]),
            ODOO_SESSION_STORE_DIRECTORY,
        )
        destination = os.path.join(
            _volume_source_path(runner, volumes[role]), ODOO_SESSION_STORE_DIRECTORY,
        )
        if source == destination:
            # The candidate always owns a new volume.  Never let a deleting
            # copy run against the store it is meant to preserve.
            receipt["status"] = "unchanged"
            return receipt
        runner.run([
            "install", "-d", "-m", "0700",
            "-o", ODOO_RUNTIME_UID, "-g", ODOO_RUNTIME_GID, "--", destination,
        ])
        source_survey = _session_store_survey(runner, source, stale_before)
        if not source_survey["present"]:
            receipt["status"] = "absent"
            return receipt
        runner.run([
            "rsync", "-aHAXS", "--numeric-ids", "--sparse", "--delete", "--",
            source.rstrip("/") + "/", destination.rstrip("/") + "/",
        ])
        # Prune the candidate, never the outgoing generation: that store is the
        # rollback target and has to survive this release untouched.
        pruned = json.loads(
            runner.run([
                "python3", "-c", SESSION_STORE_PRUNE_PROGRAM,
                destination, repr(stale_before),
            ]).stdout,
        )
        destination_survey = _session_store_survey(runner, destination, stale_before)
    except (builtins.RuntimeError, OSError, ValueError, KeyError) as error:
        receipt["detail"] = str(error)
        receipt["status"] = "failed"
        return receipt
    carried = source_survey["identities"]
    receipt["identities"] = carried
    receipt["sessions"] = {
        "source": _session_store_counts(source_survey),
        "destination": _session_store_counts(destination_survey),
        "pruned": pruned["removed"],
    }
    missing = set(carried) - set(destination_survey["identities"])
    receipt["status"] = "preserved" if not missing else "diverged"
    return receipt


def _verify_session_store_activation(
    runner, volumes: dict[str, str], receipt: dict | None,
) -> dict | None:
    """Prove the cohort that went live still serves the sessions it was handed.

    A copy into a volume is not the claim anybody cares about; the claim is
    that the people who were signed in before the rollout are still signed in
    after it.  Reading the activated generation's own store, seconds after
    cutover, is what turns the first into the second — and it is what tells a
    later reader whether "I was signed out again" happened here or somewhere
    else.  The answer is evidence, never a gate: the release is already live.

    Unlike the copy, this reads a store that is being written to.  Rotating a
    session replaces its file, and Odoo briefly removes the old one before
    writing the new, so a single walk can step through the gap and report a
    sign-out that never happened.  Only an identifier that two independent
    walks both fail to find is reported, which is the difference between
    evidence and noise.
    """
    if receipt is None or receipt["status"] not in {"preserved", "diverged"}:
        return receipt
    stale_before = time.time() - SESSION_STORE_ANONYMOUS_GRACE_SECONDS
    carried = set(receipt["identities"])
    try:
        store = os.path.join(
            _volume_source_path(runner, volumes["odoo_filestore"]),
            ODOO_SESSION_STORE_DIRECTORY,
        )
        survey = _session_store_survey(runner, store, stale_before)
        signed_out = carried - set(survey["identities"])
        if signed_out:
            survey = _session_store_survey(runner, store, stale_before)
            signed_out &= carried - set(survey["identities"])
    except (builtins.RuntimeError, OSError, ValueError, KeyError) as error:
        receipt["detail"] = str(error)
        if receipt["status"] == "preserved":
            # ``diverged`` already names a failure and must not be softened
            # into "we did not look".  Either way ``activated`` stays null,
            # which is what says the live store went unread.
            receipt["status"] = "unverified"
        return receipt
    receipt["activated"] = {**_session_store_counts(survey), "signed_out": len(signed_out)}
    if signed_out and receipt["status"] == "preserved":
        # A copy that already diverged keeps that name: it says where the
        # sessions went, and ``signed_out`` says how many never arrived.
        receipt["status"] = "lost"
    return receipt


def _write_remote(target, runner, path: str, content: str, mode: str = "0600") -> None:
    program = (
        "import os,pathlib,sys,tempfile;"
        "p=pathlib.Path(sys.argv[1]);p.parent.mkdir(parents=True,exist_ok=True);"
        "fd,t=tempfile.mkstemp(prefix='.'+p.name+'.',dir=p.parent);"
        "exec(\"try:\\n f=os.fdopen(fd,'wb');fd=-1;os.fchmod(f.fileno(),int(sys.argv[2],8));"
        "f.write(sys.stdin.buffer.read());f.flush();os.fsync(f.fileno());f.close();"
        "os.replace(t,p);t=None;d=os.open(p.parent,os.O_RDONLY);os.fsync(d);os.close(d)"
        "\\nfinally:\\n os.close(fd) if fd>=0 else None\\n pathlib.Path(t).unlink(missing_ok=True) if t else None\")"
    )
    runner.run(["python3", "-c", program, path, mode], input_text=content)


def _resource_overlay(target) -> str | None:
    relative = target.value["compose"]["resource_overlay"]
    if relative is None:
        return None
    path = (ROOT / relative).resolve()
    if ROOT not in path.parents:
        raise RuntimeError("resource overlay escapes the repository")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"resource overlay is invalid: {relative}") from error
    if not isinstance(value, dict) or set(value) != {"services"}:
        raise RuntimeError("resource overlay must contain only services")
    services = value["services"]
    if (
        target.name == "staging"
        and target.value["environment"] == "staging"
        and target.value["services"]["odoo"] == "odoo-staging"
        and isinstance(services, dict)
        and "odoo" in services
        and "odoo-staging" not in services
    ):
        services["odoo-staging"] = services.pop("odoo")
    expected = set(target.value["services"].values())
    if not isinstance(services, dict) or set(services) != expected:
        raise RuntimeError("resource overlay service perimeter differs from the target")
    for name, limits in services.items():
        if not isinstance(limits, dict) or set(limits) != RESOURCE_FIELDS:
            raise RuntimeError(f"resource fields differ for service {name}")
        if not isinstance(limits["cpus"], (int, float)) or limits["cpus"] <= 0:
            raise RuntimeError(f"CPU limit is invalid for service {name}")
        if not isinstance(limits["cpu_shares"], int) or limits["cpu_shares"] < 2:
            raise RuntimeError(f"CPU shares are invalid for service {name}")
        if not isinstance(limits["pids_limit"], int) or limits["pids_limit"] <= 0:
            raise RuntimeError(f"PID limit is invalid for service {name}")
        if (
            not isinstance(limits["mem_swappiness"], int)
            or limits["mem_swappiness"] not in range(0, 101)
        ):
            raise RuntimeError(f"memory swappiness is invalid for service {name}")
        if (
            not isinstance(limits["oom_score_adj"], int)
            or not -1000 <= limits["oom_score_adj"] <= 1000
        ):
            raise RuntimeError(f"OOM score is invalid for service {name}")
        for field in ("mem_limit", "mem_reservation", "memswap_limit"):
            if not isinstance(limits[field], str) or not limits[field]:
                raise RuntimeError(f"{field} is invalid for service {name}")
    return json.dumps(value, indent=2, sort_keys=True) + "\n"


def _docs_evidence_environment(release: dict) -> dict[str, str]:
    """The user guide's evidence, as the environment the viewer reads.

    A release qualified since the guide became test-generated carries
    ``qualification.docs_evidence``; the built-in guide shows it as "Last
    tested … · proof" on every generated page. Older releases carry nothing
    and the guide says "Unverified build".
    """
    qualification = release.get("qualification")
    evidence = qualification.get("docs_evidence") if isinstance(qualification, dict) else None
    if not isinstance(evidence, dict):
        return {}
    return {"USL_DOCS_EVIDENCE_JSON": json.dumps(evidence, sort_keys=True, separators=(",", ":"))}


def _generation_overlay(
    volumes: dict[str, str],
    release: dict | None = None,
    available_services: set[str] | None = None,
    ingress: dict | None = None,
    sign_secret_root: str | None = None,
    service_names: dict[str, str] | None = None,
    deployment_identity: dict[str, str] | None = None,
    quarantine: bool = False,
) -> str:
    value = {
        "volumes": {
            VOLUME_LOGICAL_NAMES[role]: {"external": True, "name": name}
            for role, name in volumes.items()
        },
    }
    if release is not None:
        service_names = service_names or {}
        images = {
            "distribution": release["components"]["distribution"]["digest_reference"],
            "paperless": release["components"]["paperless"]["digest_reference"],
            "sign-dss": release["components"]["sign-dss"]["digest_reference"],
            **{name: item["digest_reference"] for name, item in release["components"].items()
               if name in {"receipt-fetcher", "receipt-egress"}},
            "renderer": release["renderer"]["image"],
        }
        value["services"] = {
            (service_names or {}).get(service, service): {"image": images[component]}
            for component, services in RELEASE_IMAGE_SERVICES.items()
            if component in images
            for service in services
            if available_services is None
            or service in available_services
            or (service_names or {}).get(service, service) in available_services
        }
        odoo_service = (service_names or {}).get("odoo", "odoo")
        init_db_service = (service_names or {}).get("odoo-upgrade", "odoo-upgrade")
        if ingress is not None and odoo_service in value["services"]:
            value["services"][odoo_service]["environment"] = {
                "ODOO_PROXY_MODE": "True" if ingress["proxy_mode"] else "False",
                "ODOO_LIST_DB": "True" if ingress["list_db"] else "False",
                "ODOO_DB_FILTER": ingress["dbfilter"],
                **(deployment_identity or {}),
                **_docs_evidence_environment(release),
            }
            if init_db_service in value["services"]:
                value["services"][init_db_service]["environment"] = dict(deployment_identity or {})
        if quarantine:
            if ingress is None:
                raise RuntimeError("production quarantine requires ingress configuration")
            odoo_environment = value["services"][odoo_service].setdefault("environment", {})
            odoo_environment.update({
                "ODOO_MAX_CRON_THREADS": "0",
                "ODOO_SMTP_SERVER": "127.0.0.1",
                "ODOO_SMTP_PORT": "1",
                "USL_EINVOICE_LIVE_ENABLED": "0",
                "USL_EREPORTING_LIVE_ENABLED": "0",
                "USL_PRODUCTION_CANDIDATE_QUARANTINED": "1",
                "ODOO_QUEUE_JOB_CHANNELS": "root:0",
            })
            value["services"][odoo_service].setdefault("labels", {})[
                "com.unstaticlabs.runtime.side-effects"
            ] = "quarantined"
            if "paperless-webserver" in value["services"]:
                value["services"]["paperless-webserver"].setdefault("environment", {}).update({
                    "PAPERLESS_EMAIL_TASK_CRON": "disable",
                    "PAPERLESS_EMPTY_TRASH_TASK_CRON": "disable",
                    "PAPERLESS_LLM_INDEX_TASK_CRON": "disable",
                    "PAPERLESS_SANITY_TASK_CRON": "disable",
                    "PAPERLESS_SHARE_LINK_BUNDLE_CLEANUP_CRON": "disable",
                    "PAPERLESS_TRAIN_TASK_CRON": "disable",
                    "PAPERLESS_WORKFLOW_SCHEDULED_TASK_CRON": "disable",
                })
                value["services"]["paperless-webserver"].setdefault("labels", {})[
                    "com.unstaticlabs.runtime.side-effects"
                ] = "quarantined"
    if sign_secret_root is not None:
        if not service_names:
            raise RuntimeError("Sign secret activation requires service names")
        sign_mounts = {
            service_names["sign_ca"]: {
                "env_file": [{"path": f"{sign_secret_root}/step-ca.env", "required": True}],
                "volumes": [f"{sign_secret_root}/step-ca:/home/step"],
            },
            service_names["sign"]: {
                "env_file": [{"path": f"{sign_secret_root}/dss.env", "required": True}],
                "volumes": [f"{sign_secret_root}/dss:/run/usl-sign-dss:ro"],
            },
            service_names["odoo"]: {
                "env_file": [{"path": f"{sign_secret_root}/odoo.env", "required": True}],
                "volumes": [f"{sign_secret_root}/odoo:/run/usl-sign:ro"],
            },
            "odoo-upgrade": {
                "env_file": [{"path": f"{sign_secret_root}/odoo.env", "required": True}],
                "volumes": [f"{sign_secret_root}/odoo:/run/usl-sign:ro"],
            },
        }
        services = value.setdefault("services", {})
        for service, settings in sign_mounts.items():
            services.setdefault(service, {}).update(settings)
    return json.dumps(value, indent=2, sort_keys=True) + "\n"


def _neutralize_generation(target, runner, release: dict, generation: str, network: str, volumes: dict[str, str]) -> None:
    if target.value["environment"] == "production":
        return
    database = target.value["databases"]["odoo"]
    image = release["components"]["distribution"]["digest_reference"]
    runner.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            network,
            "--env-file",
            target.value["secrets"]["env_file"],
            "--env",
            f"ODOO_DB_HOST={database['service']}",
            "--env",
            "ODOO_DB_PORT=5432",
            "--env",
            f"ODOO_DB_USER={database['user']}",
            "--env",
            f"ODOO_DB_NAME={database['name']}",
            "--env",
            f"ODOO_DB_FILTER=^{database['name']}$",
            "--env",
            "ODOO_MAX_CRON_THREADS=0",
            "--env",
            "USL_DEPLOYMENT_ENV=recovery",
            "--env",
            "USL_EINVOICE_LIVE_ENABLED=0",
            "--env",
            "USL_EREPORTING_LIVE_ENABLED=0",
            "--env",
            "USL_POCKET_ID_ENABLED=0",
            "--volume",
            f"{volumes['odoo_filestore']}:/var/lib/odoo",
            "--label",
            f"com.unstaticlabs.runtime.generation={generation}",
            image,
            "odoo",
            "neutralize",
            "--config=/etc/odoo/odoo.conf",
            f"--database={database['name']}",
        ],
    )


def _run_production_boundary_script(
    target, runner, release: dict, network: str, volumes: dict[str, str],
    script: str, fingerprint: str, prefix: str, *, environment_file: str | None = None,
) -> dict:
    if target.value["environment"] != "production":
        raise RuntimeError("production boundary scripts are production-only")
    database = target.value["databases"]["odoo"]
    result = runner.run(
        [
            "docker", "run", "--rm", "--interactive", "--network", network,
            *(["--env-file", environment_file] if environment_file is not None else [
                "--env-file", target.value["compose"]["canonical"]["environment_file"],
                "--env-file", target.value["secrets"]["env_file"],
            ]),
            "--env", f"ODOO_DB_HOST={database['service']}",
            "--env", "ODOO_DB_PORT=5432",
            "--env", f"ODOO_DB_USER={database['user']}",
            "--env", f"ODOO_DB_NAME={database['name']}",
            "--env", "ODOO_MAX_CRON_THREADS=0",
            "--env", "USL_EINVOICE_LIVE_ENABLED=0",
            "--env", "USL_EREPORTING_LIVE_ENABLED=0",
            "--env", f"USL_PRODUCTION_ACTIVATION_CONFIRM={fingerprint}",
            "--env", "USL_PRODUCTION_INBOUND_MAIL_ENABLED=" + (
                "1" if target.value["cron_policy"]["gates"].get("inbound_mail") else "0"
            ),
            "--volume", f"{volumes['odoo_filestore']}:/var/lib/odoo",
            release["components"]["distribution"]["digest_reference"],
            "odoo", "shell", "--config=/etc/odoo/odoo.conf",
            f"--database={database['name']}", "--no-http", "--max-cron-threads=0",
        ],
        input_text=(ROOT / "scripts" / "odoo" / script).read_text(encoding="utf-8"),
    )
    for line in reversed(result.stdout.splitlines()):
        if line.startswith(prefix):
            value = json.loads(line.removeprefix(prefix))
            if value.get("status") != "passed" or value.get("candidate_fingerprint") != fingerprint:
                raise RuntimeError(f"{script} returned invalid evidence")
            return value
    raise RuntimeError(f"{script} returned no evidence")


def _admit_production_side_effects(target, runner, release, network, volumes) -> dict:
    database = target.value["databases"]["odoo"]
    result = runner.run(
        [
            "docker", "run", "--rm", "--interactive", "--network", network,
            "--env-file", target.value["compose"]["canonical"]["environment_file"],
            "--env-file", target.value["secrets"]["env_file"],
            "--env", f"ODOO_DB_HOST={database['service']}",
            "--env", "ODOO_DB_PORT=5432",
            "--env", f"ODOO_DB_USER={database['user']}",
            "--env", f"ODOO_DB_NAME={database['name']}",
            "--env", "ODOO_MAX_CRON_THREADS=0",
            "--env", "USL_EINVOICE_LIVE_ENABLED=0",
            "--env", "USL_EREPORTING_LIVE_ENABLED=0",
            "--env", "USL_PRODUCTION_SIDE_EFFECT_MODE=admitted",
            "--env", "USL_PRODUCTION_CRON_GATES_JSON=" + json.dumps(
                target.value["cron_policy"]["gates"], sort_keys=True,
            ),
            "--volume", f"{volumes['odoo_filestore']}:/var/lib/odoo",
            release["components"]["distribution"]["digest_reference"],
            "odoo", "shell", "--config=/etc/odoo/odoo.conf",
            f"--database={database['name']}", "--no-http", "--max-cron-threads=0",
        ],
        input_text=(ROOT / "scripts" / "odoo" / "production_side_effect_boundary.py").read_text(encoding="utf-8"),
    )
    try:
        value = json.loads(result.stdout.splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as error:
        raise RuntimeError("production side-effect admission returned invalid evidence") from error
    if value.get("status") != "passed" or value.get("mode") != "admitted":
        raise RuntimeError("production side-effect admission did not pass")
    return value


def _release_attempt_claim(value: object, *, target, attempt: str, release: str) -> dict:
    """Validate the immutable, attempt-scoped operation bundle."""
    common = {
        "schema", "attempt", "target", "candidate_release", "source", "snapshot",
        "generation", "gitops_commit", "upgrade_plan_sha256", "prepare_receipt_sha256",
        "maintenance_receipt_sha256", "baseline_generation", "operation_bundle_sha256",
        "claimed_at", "status", "sha256",
    }
    v3 = {"operation_kind", "source_receipt_sha256", "baseline_runtime_sha256"}
    if (
        not isinstance(value, dict)
        or value.get("schema") not in {"usl-release-attempt/v2", "usl-release-attempt/v3"}
        or set(value) != common | (v3 if value.get("schema") == "usl-release-attempt/v3" else set())
    ):
        raise RuntimeError("release attempt claim fields differ")
    operation_fields = [
        "target", "attempt", "source", "candidate_release", "snapshot", "generation",
        "gitops_commit", "upgrade_plan_sha256", "prepare_receipt_sha256",
        "maintenance_receipt_sha256",
    ]
    if value["schema"] == "usl-release-attempt/v3":
        operation_fields.extend((
            "operation_kind", "source_receipt_sha256", "baseline_runtime_sha256",
        ))
    operation = {
        key: value[key]
        for key in operation_fields
    }
    if (
        value["target"] != target.name
        or value["attempt"] != attempt
        or value["candidate_release"] != release
        or not re.fullmatch(r"[0-9a-f]{64}", str(value["candidate_release"]))
        or value["status"] != "claimed"
        or not re.fullmatch(r"[0-9a-f]{64}", str(value["snapshot"]))
        or not re.fullmatch(r"g[a-zA-Z0-9._-]{1,31}", str(value["generation"]))
        or (
            not re.fullmatch(r"[0-9a-f]{40}", str(value["gitops_commit"]))
            if target.value["compose"].get("canonical") is not None
            # A claim is immutable, so its identity cannot depend on who reads
            # it, and the two views of one target disagree about ``canonical``:
            # ``operations/targets-host`` declares it and the launcher writes
            # the claim there, while ``operations/targets`` -- the SSH view an
            # operator uses -- does not. Require a real commit when one is
            # recorded and accept its absence; refusing a recorded commit
            # rejected, from the SSH view alone, every claim this system writes.
            else (
                value["gitops_commit"] is not None
                and not re.fullmatch(r"[0-9a-f]{40}", str(value["gitops_commit"]))
            )
        )
        or not re.fullmatch(r"[a-z][a-z0-9-]{1,31}", str(value["source"]))
        or (value["schema"] == "usl-release-attempt/v3"
        and (
            value["operation_kind"] not in {
                "production-upgrade", "staging-upgrade", "staging-reset-from-production",
            }
            or not re.fullmatch(r"[0-9a-f]{64}", str(value["source_receipt_sha256"]))
            or not re.fullmatch(r"[0-9a-f]{64}", str(value["baseline_runtime_sha256"]))
        ))
        or not all(
            re.fullmatch(r"[0-9a-f]{64}", str(value[field]))
            for field in (
                "upgrade_plan_sha256", "prepare_receipt_sha256",
                "maintenance_receipt_sha256", "operation_bundle_sha256",
            )
        )
        or value["operation_bundle_sha256"] != hashlib.sha256(
            json.dumps(operation, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest()
        or (value["baseline_generation"] is not None
        and not re.fullmatch(r"g[a-zA-Z0-9._-]{1,31}", str(value["baseline_generation"])))
    ):
        raise RuntimeError("release attempt claim identity differs")
    try:
        claimed_at = datetime.fromisoformat(str(value["claimed_at"]).replace("Z", "+00:00"))
    except ValueError as error:
        raise RuntimeError("release attempt claim timestamp is invalid") from error
    if claimed_at.tzinfo is None:
        raise RuntimeError("release attempt claim timestamp is invalid")
    digest = hashlib.sha256(
        json.dumps(
            {key: item for key, item in value.items() if key != "sha256"},
            sort_keys=True,
            separators=(",", ":"),
        ).encode(),
    ).hexdigest()
    if value["sha256"] != digest:
        raise RuntimeError("release attempt claim digest differs")
    return value


def _require_same_attempt_boundary(
    claim: dict,
    receipt: dict,
    *,
    generation: str,
    snapshot: str,
) -> None:
    if (
        receipt["operation_bundle_sha256"] != claim["operation_bundle_sha256"]
        or receipt["generation"] != generation
        or receipt["snapshot"] != snapshot
        or claim["generation"] != generation
        or claim["snapshot"] != snapshot
    ):
        raise RuntimeError("release boundary operation bundle differs")


def _forward_only_receipt(
    *,
    target,
    attempt: str,
    release: str,
    snapshot: str,
    generation: str,
    operation_bundle_sha256: str,
) -> dict:
    body = {
        "schema": "usl-release-forward-only/v1",
        "target": target.name,
        "attempt": attempt,
        "release": release,
        "snapshot": snapshot,
        "generation": generation,
        "operation_bundle_sha256": operation_bundle_sha256,
        "crossed_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "status": "forward-only",
    }
    body["sha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
    ).hexdigest()
    return body


def _validate_forward_only_receipt(
    value: object,
    *,
    target,
    attempt: str,
    release: str,
    snapshot: str,
    generation: str,
    operation_bundle_sha256: str,
) -> dict:
    expected = {
        "schema", "target", "attempt", "release", "snapshot", "generation",
        "operation_bundle_sha256", "crossed_at", "status", "sha256",
    }
    if not isinstance(value, dict) or set(value) != expected:
        raise RuntimeError("release forward-only receipt fields differ")
    if (
        value["schema"] != "usl-release-forward-only/v1"
        or value["target"] != target.name
        or value["attempt"] != attempt
        or value["release"] != release
        or value["snapshot"] != snapshot
        or value["generation"] != generation
        or value["operation_bundle_sha256"] != operation_bundle_sha256
        or value["status"] != "forward-only"
    ):
        raise RuntimeError("release forward-only receipt identity differs")
    try:
        crossed_at = datetime.fromisoformat(str(value["crossed_at"]).replace("Z", "+00:00"))
    except ValueError as error:
        raise RuntimeError("release forward-only timestamp is invalid") from error
    if crossed_at.tzinfo is None:
        raise RuntimeError("release forward-only timestamp is invalid")
    digest = hashlib.sha256(
        json.dumps(
            {key: item for key, item in value.items() if key != "sha256"},
            sort_keys=True,
            separators=(",", ":"),
        ).encode(),
    ).hexdigest()
    if value["sha256"] != digest:
        raise RuntimeError("release forward-only receipt digest differs")
    return value


def _release_boundary_receipt(
    *,
    schema: str,
    status: str,
    target,
    attempt: str,
    release: str,
    snapshot: str,
    generation: str,
    health: dict,
    smoke: dict,
    control_validation: dict,
    operation_bundle_sha256: str,
    runtime_evidence_sha256: str | None = None,
) -> dict:
    """Bind a runtime boundary to the exact candidate and its validation."""
    timestamp_key = "admitted_at" if status == "admitted" else "quarantined_at"
    body = {
        "schema": schema,
        "target": target.name,
        "attempt": attempt,
        "release": release,
        "snapshot": snapshot,
        "generation": generation,
        "operation_bundle_sha256": operation_bundle_sha256,
        "health_sha256": hashlib.sha256(
            json.dumps(health, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest(),
        "smoke_sha256": hashlib.sha256(
            json.dumps(smoke, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest(),
        "control_validation_sha256": hashlib.sha256(
            json.dumps(control_validation, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest(),
        "runtime_evidence_sha256": runtime_evidence_sha256,
        timestamp_key: datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "status": status,
    }
    body["sha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
    ).hexdigest()
    return body


def _validate_release_boundary_receipt(
    value: object,
    *,
    schema: str,
    status: str,
    target,
    attempt: str,
    release: str,
) -> dict:
    timestamp_key = "admitted_at" if status == "admitted" else "quarantined_at"
    common = {
        "schema", "target", "attempt", "release", "snapshot", "generation",
        "operation_bundle_sha256",
        "health_sha256", "smoke_sha256", "control_validation_sha256",
        timestamp_key, "status", "sha256",
    }
    actual_schema = value.get("schema") if isinstance(value, dict) else None
    expected_kind = schema.rsplit("/", 1)[0]
    allowed_schemas = {f"{expected_kind}/v1", f"{expected_kind}/v2"}
    required = common | ({"runtime_evidence_sha256"} if actual_schema == f"{expected_kind}/v2" else set())
    if (
        not isinstance(value, dict)
        or actual_schema not in allowed_schemas
        or set(value) != required
    ):
        raise RuntimeError("release boundary receipt fields differ")
    if (
        value["status"] != status
        or value["target"] != target.name
        or value["attempt"] != attempt
        or value["release"] != release
        or not re.fullmatch(r"g[a-zA-Z0-9._-]{1,31}", str(value["generation"]))
        or not re.fullmatch(r"[0-9a-f]{64}", str(value["snapshot"]))
        or not re.fullmatch(r"[0-9a-f]{64}", str(value["operation_bundle_sha256"]))
        or (actual_schema == f"{expected_kind}/v2"
        and (
            not re.fullmatch(r"[0-9a-f]{64}", str(value["runtime_evidence_sha256"]))
            if target.value["environment"] == "staging"
            else value["runtime_evidence_sha256"] is not None
        ))
    ):
        raise RuntimeError("release boundary receipt identity differs")
    digest = hashlib.sha256(
        json.dumps(
            {key: item for key, item in value.items() if key != "sha256"},
            sort_keys=True,
            separators=(",", ":"),
        ).encode(),
    ).hexdigest()
    if value["sha256"] != digest:
        raise RuntimeError("release boundary receipt digest differs")
    return value


def _release_runtime_evidence(
    value: object,
    *,
    target,
    attempt: str,
    release: str,
    snapshot: str,
    generation: str,
    operation_kind: str,
) -> dict:
    """Validate the staging-only evidence needed to replay an admission."""
    required = {
        "schema", "target", "attempt", "release", "snapshot", "generation",
        "operation_kind", "auth_compose_admission", "pocket_id_admission",
        "environment_state_preservation", "status", "sha256",
    }
    if not isinstance(value, dict) or set(value) != required:
        raise RuntimeError("release runtime evidence fields differ")
    if (
        target.value["environment"] != "staging"
        or value["schema"] != "usl-release-runtime-evidence/v1"
        or value["target"] != target.name
        or value["attempt"] != attempt
        or value["release"] != release
        or value["snapshot"] != snapshot
        or value["generation"] != generation
        or value["operation_kind"] != operation_kind
        or operation_kind not in {"staging-upgrade", "staging-reset-from-production"}
        or value["status"] != "validated"
    ):
        raise RuntimeError("release runtime evidence identity differs")
    auth = value["auth_compose_admission"]
    pocket = value["pocket_id_admission"]
    auth_common = {
        "schema", "status", "paperless_mode", "canonical_environment",
        "odoo_sso_enabled",
    }
    auth_modes = {
        "oidc": {"paperless_https_url", "paperless_sso_enabled", "paperless_client_isolated"},
        "internal-only": {
            "paperless_internal_url", "paperless_loopback_only",
            "paperless_external_route_absent", "paperless_oidc_disabled",
        },
    }
    pocket_common = {
        "schema", "status", "paperless_mode", "application_completed",
        "provider_enabled", "governed_provider", "client_id_matches",
        "database_secret_absent", "issuer_matches", "base_url_matches",
        "required_group_matches", "scopes_match", "endpoints_match_issuer",
        "odoo_authorization_accepted", "odoo_client_secret_accepted",
    }
    pocket_modes = {
        "oidc": {"paperless_authorization_accepted", "paperless_client_secret_accepted"},
        "internal-only": set(),
    }
    auth_mode = auth.get("paperless_mode") if isinstance(auth, dict) else None
    pocket_mode = pocket.get("paperless_mode") if isinstance(pocket, dict) else None
    if (
        not isinstance(auth, dict)
        or auth.get("schema") != "usl-staging-auth-compose/v1"
        or auth.get("status") != "passed"
        or auth_mode not in auth_modes
        or set(auth) != auth_common | auth_modes[auth_mode]
        or any(
            item is not True
            for key, item in auth.items()
            if key not in {"schema", "status", "paperless_mode"}
        )
        or not isinstance(pocket, dict)
        or pocket.get("schema") != "usl-pocket-id-runtime-admission/v1"
        or pocket.get("status") != "passed"
        or pocket_mode != auth_mode
        or set(pocket) != pocket_common | pocket_modes[pocket_mode]
        or any(
            item is not True
            for key, item in pocket.items()
            if key not in {"schema", "status", "paperless_mode"}
        )
    ):
        raise RuntimeError("release runtime authentication evidence differs")
    preservation = value["environment_state_preservation"]
    if operation_kind == "staging-reset-from-production":
        if (
            not isinstance(preservation, dict)
            or set(preservation) != {"schema", "mcp_oauth", "status"}
            or preservation["schema"] != "usl-staging-environment-state/v1"
            or preservation["status"] != "preserved"
            or not isinstance(preservation["mcp_oauth"], dict)
            or set(preservation["mcp_oauth"]) != {"source", "destination"}
            or preservation["mcp_oauth"]["source"]
            != preservation["mcp_oauth"]["destination"]
            or any(
                not isinstance(identity, dict)
                or set(identity) != {"files", "bytes", "sha256"}
                or not isinstance(identity["files"], int)
                or identity["files"] < 0
                or not isinstance(identity["bytes"], int)
                or identity["bytes"] < 0
                or not re.fullmatch(r"[0-9a-f]{64}", str(identity["sha256"]))
                for identity in preservation["mcp_oauth"].values()
            )
        ):
            raise RuntimeError("release runtime environment evidence differs")
    elif preservation is not None:
        raise RuntimeError("ordinary staging upgrade has unexpected environment preservation")
    body = {key: item for key, item in value.items() if key != "sha256"}
    digest = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
    ).hexdigest()
    if value["sha256"] != digest:
        raise RuntimeError("release runtime evidence digest differs")
    return value


class _AdmissionCheckFailure(RuntimeError):
    """Only predeclared diagnostic codes can enter the durable operations receipt."""

    safe_summary = True

    def __init__(self, report: dict, target) -> None:
        schema = report.get("schema")
        if schema not in ("usl-runtime-health/v1", "usl-runtime-smoke/v1"):
            schema = "runtime gate"
        public_codes = {
            "odoo:http", "paperless:http", "mcp:http", "odoo:websocket",
            "odoo:config-unreadable", "odoo:config-invalid", "odoo:config-mismatch",
            "odoo:receipt-worker-capacity", "odoo:queue-job-not-loaded", "odoo:receipt-channel-capacity",
            "receipt-fetcher:mtls", "receipt-fetcher:mtls-invalid",
            "receipt-fetcher:containment", "receipt-fetcher:containment-invalid",
            "ollama:identity", "cohort:readiness-evidence", "odoo:cron-policy",
            "accounting:unbalanced", "odoo:empty-control", "odoo:cron-failures",
            "odoo:filestore-coverage", "paperless:empty-control", "paperless:missing-filename",
            "paperless:original-coverage", "paperless:archive-missing", "paperless:thumbnails-missing",
            "paperless:tantivy-missing", "paperless:vectors-missing", "release:admission-receipt",
        }
        public_codes.update(FAILED_QUEUE_CODES.values())
        public_codes.update(
            f"{service}:{state}" for service in target.value["services"].values()
            for state in ("not-running", "starting", "unhealthy", "network-boundary")
        )
        failures = report.get("failures")
        reasons = sorted({
            code if isinstance(code, str) and code in public_codes else "unclassified"
            for code in failures
        }) if isinstance(failures, list) else []
        super().__init__(f"{schema} failed: {', '.join(reasons) or 'unclassified'}")


def _gate(handler, target, targets: Path) -> dict:
    output = io.StringIO()
    arguments = argparse.Namespace(target=target.name, targets=targets, json=True)
    with redirect_stdout(output):
        status = handler(arguments)
    lines = [line for line in output.getvalue().splitlines() if line.strip()]
    value = json.loads(lines[-1]) if lines else {"status": "failed"}
    if status:
        raise _AdmissionCheckFailure(value, target)
    return value


def _active_generation_state(
    target,
    generation: str,
    volumes: dict[str, str],
    network: str,
    snapshot: str,
    release_manifest: str,
    previous: dict,
) -> str:
    value = {
        "schema": "usl-active-generation/v1",
        "target": target.name,
        "generation": generation,
        "volumes": volumes,
        "network": network,
        "snapshot": snapshot,
        "release_manifest": release_manifest,
        "previous": previous,
    }
    return json.dumps(value, indent=2, sort_keys=True) + "\n"


def _previous_generation_record(target, current: dict) -> dict:
    """Record rollback resources plus exact validated legacy Compose provenance."""
    active = current["active_state"] or {}
    previous = {
        "generation": current["generation"],
        "volumes": {role: item["name"] for role, item in current["volumes"].items()},
        "network": active.get("network"),
        "release_manifest": active.get("release_manifest"),
        "snapshot": active.get("snapshot"),
    }
    identity = current["compose"]
    adoption = target.value["compose"].get("adoption")
    if adoption is not None and identity.get("anchor_service") == adoption["legacy_anchor_service"]:
        previous["compose"] = _recorded_compose_identity(identity)
    return previous


def _base_compose_identity(target, identity: dict) -> dict:
    generated_prefix = target.value["state_directory"] + "/generations/"
    authority_prefix = target.value["state_directory"] + "/authorities/"
    compose_files = [
        path
        for path in identity["compose_files"]
        if not (
            path.startswith(generated_prefix)
            and path.endswith(("/compose.generation.json", "/compose.resources.json"))
        )
        and not path.startswith(authority_prefix)
    ]
    if not compose_files:
        raise RuntimeError("base Compose identity is unavailable")
    return {**identity, "compose_files": compose_files}


def _recorded_compose_identity(identity: dict) -> dict:
    """Persist only the stable Compose provenance needed for rollback."""
    return {
        field: identity[field]
        for field in (
            "project",
            "working_directory",
            "environment_file",
            "compose_files",
            "profiles",
            "anchor_service",
        )
    }


def _validated_legacy_compose_identity(target, runner, value: dict, generation: str) -> dict:
    """Admit the one staging v2 layout without accepting arbitrary host paths."""
    adoption = target.value["compose"].get("adoption")
    expected_fields = {
        "project",
        "working_directory",
        "environment_file",
        "compose_files",
        "profiles",
        "anchor_service",
    }
    if adoption is None or not isinstance(value, dict) or set(value) != expected_fields:
        raise RuntimeError("legacy rollback Compose identity is invalid")
    if (
        value["project"] != target.project
        or value["anchor_service"] != adoption["legacy_anchor_service"]
        or value["profiles"] != target.value["compose"]["profiles"]
        or value["environment_file"] != adoption["candidate"]["environment_file"]
    ):
        raise RuntimeError("legacy rollback Compose identity differs from its contract")
    state_root = target.value["state_directory"]
    working_directory = value["working_directory"]
    if not re.fullmatch(re.escape(state_root) + r"/validation-[0-9a-f]{8,16}", working_directory):
        raise RuntimeError("legacy rollback working directory is outside the validation perimeter")
    allowed = {
        f"{working_directory}/compose.yaml",
        f"{working_directory}/compose.resources.json",
        f"{working_directory}/usl-staging-proxy-generation.json",
        f"{state_root}/generations/{generation}/compose.resources.json",
        f"{state_root}/generations/{generation}/compose.generation.json",
    }
    compose_files = value["compose_files"]
    if (
        not isinstance(compose_files, list)
        or not compose_files
        or len(compose_files) != len(set(compose_files))
        or set(compose_files) != allowed
    ):
        raise RuntimeError("legacy rollback Compose files are outside the validation perimeter")
    paths = [working_directory, value["environment_file"], *compose_files]
    for path in paths:
        test = ["test", "-d" if path == working_directory else "-f", path]
        if runner.run(test, check=False).returncode:
            raise RuntimeError(f"legacy rollback Compose path is missing: {path}")
        resolved = runner.run(["readlink", "-f", "--", path]).stdout.strip()
        if resolved != path:
            raise RuntimeError(f"legacy rollback Compose path is not direct: {path}")
    services = set(runner.run(compose_command(value, ["config", "--services"])).stdout.splitlines())
    expected_services = set(target.value["services"].values())
    expected_services.remove(target.value["compose"]["anchor_service"])
    expected_services.add(adoption["legacy_anchor_service"])
    if not expected_services.issubset(services) or target.value["compose"]["anchor_service"] in services:
        raise RuntimeError("legacy rollback Compose service perimeter differs")
    return value


def _compose_services(target, identity: dict, runner=None) -> list[str]:
    """Return target services using the captured runtime anchor when it is legacy."""
    services = set(target.value["services"].values())
    anchor = target.value["compose"]["anchor_service"]
    captured = identity.get("anchor_service", anchor)
    if captured != anchor:
        services.remove(anchor)
        services.add(captured)
    if runner is not None:
        available = set(runner.run(
            compose_command(identity, ["config", "--services"]),
        ).stdout.splitlines())
        missing = services - available
        introduced = {target.value["services"].get(role) for role in ("receipt_fetcher", "receipt_egress")}
        if missing - introduced:
            raise RuntimeError("captured Compose is missing required services: " + ", ".join(sorted(missing - introduced)))
        services &= available
    return sorted(services)


def _candidate_compose_identity(target, runner, current_identity: dict) -> dict:
    """Resolve the canonical base independently from a permitted legacy runtime."""
    anchor = target.value["compose"]["anchor_service"]
    canonical = target.value["compose"].get("canonical")
    if canonical is not None:
        root, commit = _gitops_root()
        working = root / canonical["working_directory"]
        files = [working / item for item in canonical["compose_files"]]
        environment = Path(canonical["environment_file"])
        identity = {
            "project": target.project,
            "working_directory": str(working),
            "environment_file": str(environment),
            "compose_files": [str(item) for item in files],
            "profiles": target.value["compose"]["profiles"],
            "anchor_service": anchor,
            "gitops_commit": commit,
        }
        approved_root = root.resolve()
        for path in (working, *files):
            try:
                resolved = path.resolve(strict=True)
            except OSError as error:
                raise RuntimeError(f"exact GitOps Compose path is unavailable: {path}") from error
            if resolved != path or (resolved != approved_root and approved_root not in resolved.parents):
                raise RuntimeError(f"exact GitOps Compose path is unsafe: {path}")
        if not environment.is_file() or environment.is_symlink():
            raise RuntimeError("exact Compose environment file is unavailable")
        services = set(
            runner.run(compose_command(identity, ["config", "--services"])).stdout.splitlines(),
        )
        if not set(target.value["services"].values()).issubset(services):
            raise RuntimeError("exact GitOps Compose service identity differs")
        return _with_stable_gateway_config(target, runner, identity)
    if current_identity.get("anchor_service", anchor) == anchor:
        return _base_compose_identity(target, current_identity)
    adoption = target.value["compose"].get("adoption")
    if adoption is None:
        raise RuntimeError("legacy runtime has no candidate Compose contract")
    candidate = adoption["candidate"]
    identity = {
        "project": target.project,
        "working_directory": candidate["working_directory"],
        "environment_file": candidate["environment_file"],
        "compose_files": list(candidate["compose_files"]),
        "profiles": target.value["compose"]["profiles"],
        "anchor_service": anchor,
    }
    if runner.run(["test", "-d", identity["working_directory"]], check=False).returncode:
        raise RuntimeError("canonical Compose working directory is missing")
    paths = [
        identity["working_directory"],
        *identity["compose_files"],
        identity["environment_file"],
    ]
    for path in paths:
        if path != identity["working_directory"] and runner.run(
            ["test", "-f", path], check=False,
        ).returncode:
            raise RuntimeError(f"canonical Compose identity file is missing: {path}")
        resolved = runner.run(["readlink", "-f", "--", path]).stdout.strip()
        if resolved != path:
            raise RuntimeError(f"canonical Compose identity path is not direct: {path}")
    services = set(
        runner.run(compose_command(identity, ["config", "--services"])).stdout.splitlines(),
    )
    legacy_anchor = adoption["legacy_anchor_service"]
    expected = set(target.value["services"].values())
    if not expected.issubset(services) or legacy_anchor in services:
        raise RuntimeError("canonical Compose service identity differs")
    return identity


def _cleanup_adoption_candidate_anchor(target, runner, current_identity: dict) -> None:
    """Remove only a failed first-adoption anchor so the v2 runtime stays retryable."""
    anchor = target.value["compose"]["anchor_service"]
    if current_identity.get("anchor_service", anchor) == anchor:
        return
    _remove_owned_compose_service(target, runner, anchor)


def _remove_owned_compose_service(target, runner, service: str) -> None:
    """Remove exactly one allowlisted Compose service after proving ownership."""
    permitted = set(target.value["services"].values())
    adoption = target.value["compose"].get("adoption")
    if adoption is not None:
        permitted.add(adoption["legacy_anchor_service"])
    if service not in permitted:
        raise RuntimeError("refusing to remove a service outside the target perimeter")
    candidates = runner.run(
        [
            "docker", "ps", "-a",
            "--filter", f"label=com.docker.compose.project={target.project}",
            "--filter", f"label=com.docker.compose.service={service}",
            "--format", "{{.ID}}",
        ],
    ).stdout.splitlines()
    for container in candidates:
        labels = json.loads(
            runner.run(
                [
                    "docker", "inspect", container,
                    "--format", "{{json .Config.Labels}}",
                ],
            ).stdout,
        )
        if (
            labels.get("com.docker.compose.project") != target.project
            or labels.get("com.docker.compose.service") != service
        ):
            raise RuntimeError("Compose service ownership differs")
        runner.run(["docker", "rm", "--force", container])


def _activate_generation(
    target,
    runner,
    current_identity: dict,
    canonical_identity: dict,
    generation_identity: dict,
) -> None:
    """Replace the current cohort while retaining its exact rollback identity."""
    authority = _mcp_runtime_authority(target)
    current_identity = _with_mcp_runtime_authority(
        target, runner, current_identity, authority,
    )
    generation_identity = _with_mcp_runtime_authority(
        target, runner, generation_identity, authority,
    )
    canonical_identity = _with_mcp_runtime_authority(
        target, runner, canonical_identity, authority,
    )
    _validate_stable_gateway_generation(
        target, runner, canonical_identity, generation_identity,
    )
    generation_services = _compose_services(target, generation_identity, runner)
    try:
        runner.run(
            compose_command(
                current_identity,
                ["stop", "--timeout", "60", *_compose_services(target, current_identity, runner)],
            ),
        )
        runner.run(
            compose_command(
                generation_identity,
                ["up", "--detach", "--wait", "--force-recreate", "--no-deps", *generation_services],
            ),
        )
    except Exception as error:
        cleanup_error = None
        try:
            _cleanup_adoption_candidate_anchor(target, runner, current_identity)
        except Exception as cleanup:
            cleanup_error = cleanup
        _rollback_after_failure(target, runner, current_identity, error)
        if cleanup_error is not None:
            raise RuntimeError(
                f"activation failed ({error}); legacy rollback completed but candidate cleanup failed "
                f"({cleanup_error})",
            ) from error
        raise


def _rollback_active_candidate(
    target,
    runner,
    *,
    current: dict,
    current_identity: dict,
    generation_identity: dict,
    active_path: str,
    error: Exception,
) -> None:
    """Restore the exact baseline after any pre-boundary candidate failure."""
    runner.run(
        compose_command(
            generation_identity,
            ["stop", "--timeout", "60", *_compose_services(target, generation_identity, runner)],
        ),
        check=False,
    )
    cleanup_error = None
    try:
        _cleanup_adoption_candidate_anchor(target, runner, current_identity)
    except Exception as cleanup:
        cleanup_error = cleanup
    if current["active_state"] is None:
        runner.run(["rm", "-f", active_path], check=False)
    else:
        _write_remote(
            target,
            runner,
            active_path,
            json.dumps(current["active_state"], indent=2, sort_keys=True) + "\n",
        )
    _rollback_after_failure(target, runner, current_identity, error)
    if cleanup_error is not None:
        raise RuntimeError(
            f"candidate failed ({error}); rollback completed but cleanup failed "
            f"({cleanup_error})",
        ) from error


def _active_generation_identity(
    target, runner, current: dict, *, mcp_authority: bool = True,
) -> dict:
    """Resolve the recorded active generation even when the anchor is still legacy.

    ``mcp_authority=False`` returns the generation files without consulting the
    launcher's pinned GitOps tree. Runtime start then restores the independent
    MCP authority from the deployed run before it may recreate a container.
    """
    active = current["active_state"]
    if active is None:
        return _with_mcp_runtime_authority(
            target, runner, current["compose"],
            _mcp_runtime_authority(target) if mcp_authority else None,
        )
    identity = _base_compose_identity(target, current["compose"])
    generation = active["generation"]
    generation_root = f"{target.value['state_directory']}/generations/{generation}"
    release_manifest = f"{generation_root}/usl-release.json"
    if active["release_manifest"] != release_manifest:
        raise RuntimeError("active release manifest path is invalid")
    overlay = f"{generation_root}/compose.generation.json"
    required = [release_manifest, overlay]
    if target.value["compose"]["resource_overlay"] is not None:
        resource = f"{generation_root}/compose.resources.json"
        required.append(resource)
        identity["compose_files"].append(resource)
    identity["compose_files"].append(overlay)
    for path in required:
        if runner.run(["test", "-f", path], check=False).returncode:
            raise RuntimeError(f"active generation file is missing: {path}")
    return _with_mcp_runtime_authority(
        target, runner, identity,
        _mcp_runtime_authority(target) if mcp_authority else None,
    )


def _previous_generation_identity(target, runner, current: dict) -> tuple[dict, str | None]:
    """Resolve only the one rollback generation recorded by active state."""
    identity = _base_compose_identity(target, current["compose"])
    active = current["active_state"]
    if active is None:
        return _with_mcp_runtime_authority(
            target, runner, identity, _mcp_runtime_authority(target),
        ), None
    previous = active.get("previous")
    required_previous = {
        "generation", "volumes", "network", "release_manifest", "snapshot",
    }
    allowed_previous = required_previous | {"compose"}
    if (
        not isinstance(previous, dict)
        or not required_previous.issubset(previous)
        or not set(previous).issubset(allowed_previous)
    ):
        raise RuntimeError("rollback generation state is incomplete")
    if previous["release_manifest"] is None:
        if previous["network"] is not None or previous["snapshot"] is not None:
            raise RuntimeError("adopted rollback state is inconsistent")
        return _with_mcp_runtime_authority(
            target, runner, identity, _mcp_runtime_authority(target),
        ), None
    generation = previous["generation"]
    if not isinstance(generation, str) or not generation.startswith("g") or len(generation) > 32:
        raise RuntimeError("rollback generation name is invalid")
    volumes = previous["volumes"]
    if (
        not isinstance(volumes, dict)
        or set(volumes) != set(target.value["volumes"])
        or not all(isinstance(value, str) and value for value in volumes.values())
    ):
        raise RuntimeError("rollback generation volume perimeter differs")
    if not isinstance(previous["network"], str) or not previous["network"]:
        raise RuntimeError("rollback generation network is invalid")
    if not re.fullmatch(r"[0-9a-f]{64}", str(previous["snapshot"])):
        raise RuntimeError("rollback generation snapshot is invalid")
    generation_root = f"{target.value['state_directory']}/generations/{generation}"
    release_manifest = f"{generation_root}/usl-release.json"
    if previous["release_manifest"] != release_manifest:
        raise RuntimeError("rollback release manifest path is invalid")
    overlay = f"{generation_root}/compose.generation.json"
    required = [release_manifest, overlay]
    if target.value["compose"]["resource_overlay"] is not None:
        resource = f"{generation_root}/compose.resources.json"
        required.append(resource)
        identity["compose_files"].append(resource)
    identity["compose_files"].append(overlay)
    for path in required:
        if runner.run(["test", "-f", path], check=False).returncode:
            raise RuntimeError(f"rollback generation file is missing: {path}")
    adoption = target.value["compose"].get("adoption")
    try:
        previous_release = json.loads(runner.run(["cat", release_manifest]).stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError("rollback release manifest is invalid") from error
    if previous_release.get("schema") == "usl-release/v2":
        if (
            target.value["environment"] != "staging"
            or adoption is None
            or previous_release.get("schema") != adoption["legacy_release_schema"]
            or "compose" not in previous
        ):
            raise RuntimeError("legacy v2 rollback lacks its exact Compose identity")
        identity = _validated_legacy_compose_identity(
            target,
            runner,
            previous["compose"],
            generation,
        )
    elif previous_release.get("schema") != "usl-release/v3":
        raise RuntimeError("rollback release schema is unsupported")
    try:
        validate_release(previous_release)
    except ReleaseManifestError as error:
        raise RuntimeError("rollback release manifest is invalid") from error
    state = _active_generation_state(
        target,
        generation,
        volumes,
        previous["network"],
        previous["snapshot"],
        release_manifest,
        {},
    )
    return _with_mcp_runtime_authority(
        target, runner, identity, _mcp_runtime_authority(target),
    ), state


def _staging_abort_neutralization(target, runner, current: dict) -> dict:
    """Re-prove that an admitted staging candidate still has no external writers."""
    if target.value["environment"] != "staging":
        raise RuntimeError("staging neutralization proof is staging-only")
    if target.value["cron_policy"].get("mode") != "neutralized":
        raise RuntimeError("staging cron policy is not neutralized")
    try:
        rendered = json.loads(
            runner.run(compose_command(current["compose"], ["config", "--format", "json"])).stdout,
        )
        services = rendered["services"]
        odoo = services[target.value["services"]["odoo"]]["environment"]
        paperless = services[target.value["services"]["paperless"]]["environment"]
        if not isinstance(odoo, dict) or not isinstance(paperless, dict):
            raise TypeError("service environment is not a mapping")
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise RuntimeError("staging neutralization Compose evidence is invalid") from error
    paperless_disabled = {
        name: paperless.get(name) == "disable"
        for name in (
            "PAPERLESS_EMAIL_TASK_CRON",
            "PAPERLESS_EMPTY_TRASH_TASK_CRON",
            "PAPERLESS_SHARE_LINK_BUNDLE_CLEANUP_CRON",
            "PAPERLESS_WORKFLOW_SCHEDULED_TASK_CRON",
        )
    }
    try:
        database = json.loads(_psql(
            target,
            runner,
            current["compose"],
            "odoo",
            """
            SELECT json_build_object(
                'database_neutralized', COALESCE((
                    SELECT lower(value) IN ('1', 'true')
                    FROM ir_config_parameter
                    WHERE key = 'database.is_neutralized'
                ), false),
                'active_crons', (SELECT count(*) FROM ir_cron WHERE active),
                'active_fetchmail', (SELECT count(*) FROM fetchmail_server WHERE active),
                'pending_mail', (
                    SELECT count(*) FROM mail_mail
                    WHERE state IN ('outgoing', 'exception')
                )
            )::text
            """,
        ))
    except (TypeError, json.JSONDecodeError) as error:
        raise RuntimeError("staging neutralization database evidence is invalid") from error
    checks = {
        "deployment_is_staging": odoo.get("USL_DEPLOYMENT_ENV") == "staging",
        "einvoice_disabled": odoo.get("USL_EINVOICE_LIVE_ENABLED") == "0",
        "ereporting_disabled": odoo.get("USL_EREPORTING_LIVE_ENABLED") == "0",
        "database_neutralized": database.get("database_neutralized") is True,
        "active_crons_absent": database.get("active_crons") == 0,
        "active_fetchmail_absent": database.get("active_fetchmail") == 0,
        "pending_mail_absent": database.get("pending_mail") == 0,
        "paperless_external_tasks_disabled": all(paperless_disabled.values()),
    }
    if not all(checks.values()):
        raise RuntimeError(
            "staging admission is no longer neutralized: "
            + ", ".join(key for key, value in checks.items() if not value),
        )
    return {
        "schema": "usl-staging-neutralization/v1",
        **checks,
        "status": "passed",
    }


def _abort_to_previous_generation(
    target,
    runner,
    targets: Path,
    gitops_commit: str | None = None,
    *,
    attempt: str | None = None,
) -> dict:
    """Restore and prove the untouched pre-reopen runtime generation."""
    marker = f"{Path(target.value['state_directory']).parents[1]}/gateway/{target.name}/maintenance"
    if attempt is not None:
        if not isinstance(attempt, str) or not RELEASE_ATTEMPT.fullmatch(attempt):
            raise RuntimeError("release abort attempt identity is invalid")
        try:
            maintenance_marker = json.loads(_read_path(target, runner, Path(marker)))
        except json.JSONDecodeError as error:
            raise RuntimeError("release abort maintenance marker is invalid") from error
        if not isinstance(maintenance_marker, dict):
            raise RuntimeError("release abort maintenance marker is invalid")
        required_marker = {"schema", "target", "attempt", "enabled_at", "sha256"}
        marker_body = {
            key: value for key, value in maintenance_marker.items() if key != "sha256"
        }
        try:
            marker_time = datetime.fromisoformat(
                str(maintenance_marker.get("enabled_at", "")).replace("Z", "+00:00"),
            )
        except ValueError as error:
            raise RuntimeError("release abort maintenance marker is invalid") from error
        if (
            set(maintenance_marker) != required_marker
            or maintenance_marker.get("schema") != "usl-maintenance-marker/v1"
            or maintenance_marker.get("target") != target.name
            or maintenance_marker.get("attempt") != attempt
            or marker_time.tzinfo is None
            or maintenance_marker.get("sha256") != hashlib.sha256(
                json.dumps(marker_body, sort_keys=True, separators=(",", ":")).encode(),
            ).hexdigest()
        ):
            raise RuntimeError("release abort maintenance marker is invalid")
    elif runner.run(["test", "-f", marker], check=False).returncode:
        raise RuntimeError("runtime rollback is allowed only while the gateway is in maintenance")
    current = inspect_runtime(target, runner)
    generation = current.get("generation")
    claim = None
    if attempt is not None:
        claim_path = f"{target.value['state_directory']}/attempts/{attempt}/claim.json"
        try:
            claim_value = json.loads(_read_path(target, runner, Path(claim_path)))
            claim = _release_attempt_claim(
                claim_value,
                target=target,
                attempt=attempt,
                release=str(claim_value.get("candidate_release", "")),
            )
        except json.JSONDecodeError as error:
            raise RuntimeError("release abort attempt claim is invalid") from error
        if generation == claim["baseline_generation"]:
            if (
                claim["schema"] == "usl-release-attempt/v3"
                and _runtime_cas_sha256(target, runner, current) != claim["baseline_runtime_sha256"]
            ):
                raise RuntimeError("rolled-back runtime differs from the claimed baseline")
            # A failed candidate may leave the unchanged baseline quiesced.
            # Resume its existing containers before checking recovery health.
            runner.run(compose_command(
                current["compose"],
                ["up", "--detach", "--wait", "--no-recreate", "--no-deps", *_compose_services(target, current["compose"], runner)],
            ))
            current = inspect_runtime(target, runner)
            health, smoke = _runtime_boundary_gates(target, runner, targets, current)
            return {
                "schema": "usl-release-abort/v1",
                "target": target.name,
                "attempt": attempt,
                "generation": generation or "adopted",
                "health": health,
                "smoke": smoke,
                "status": "already-rolled-back",
            }
        if generation != claim["generation"]:
            raise RuntimeError("release abort runtime is outside the claimed attempt")
        active = current.get("active_state") or {}
        if (
            active.get("snapshot") != claim["snapshot"]
            or active.get("release_manifest")
            != f"{target.value['state_directory']}/generations/{generation}/usl-release.json"
        ):
            raise RuntimeError("release abort candidate identity differs from its claim")
    neutralization = None
    if isinstance(generation, str):
        generation_root = f"{target.value['state_directory']}/generations/{generation}"
        activation_started = runner.run(
            ["test", "-f", f"{generation_root}/activation-started.json"],
            check=False,
        ).returncode == 0
        admission_raw = runner.run(
            ["cat", f"{generation_root}/admission.json"], check=False,
        )
        if target.name == "production":
            if activation_started or admission_raw.returncode == 0:
                raise RuntimeError(
                    "release crossed the forward-only boundary and cannot be rolled back automatically",
                )
        elif activation_started:
            raise RuntimeError("staging has an unexpected production forward-only boundary")
        elif admission_raw.returncode == 0:
            if claim is None or attempt is None:
                raise RuntimeError("staging admission rollback requires an exact release attempt")
            try:
                admission = _validate_release_boundary_receipt(
                    json.loads(admission_raw.stdout),
                    schema="usl-release-admission/v1",
                    status="admitted",
                    target=target,
                    attempt=attempt,
                    release=claim["candidate_release"],
                )
            except json.JSONDecodeError as error:
                raise RuntimeError("staging admission receipt is invalid") from error
            _require_same_attempt_boundary(
                claim,
                admission,
                generation=generation,
                snapshot=claim["snapshot"],
            )
            neutralization = _staging_abort_neutralization(target, runner, current)
    previous_identity, previous_state = _previous_generation_identity(target, runner, current)
    if gitops_commit is not None and not GIT_COMMIT.fullmatch(gitops_commit):
        raise RuntimeError("release abort GitOps commit is invalid")
    if previous_state is not None and gitops_commit is not None:
        previous = json.loads(previous_state)
        release_path = previous["release_manifest"]
        release_raw = _read_path(target, runner, release_path)
        try:
            release = validate_release(json.loads(release_raw))
        except (ValueError, json.JSONDecodeError) as error:
            raise RuntimeError("rollback release manifest is invalid") from error
        generation = previous["generation"]
        overlay = f"{target.value['state_directory']}/generations/{generation}/compose.generation.json"
        _write_remote(
            target,
            runner,
            overlay,
            _generation_overlay(
                previous["volumes"], release, set(target.value["services"].values()), target.value["ingress"],
                sign_secret_root=(
                    f"{target.value['state_directory']}/generations/{generation}/sign-secrets"
                    if target.value["environment"] == "production" else None
                ),
                service_names=target.value["services"],
                deployment_identity={
                    "USL_DEPLOYMENT_ENV": target.value["environment"],
                    "USL_RELEASE_COMMIT": release["source"]["commit"],
                    "USL_GITOPS_COMMIT": gitops_commit if GIT_COMMIT.fullmatch(gitops_commit or "") else "Unknown",
                    "USL_DEPLOYMENT_GENERATION": generation,
                    "USL_RELEASE_MANIFEST_SHA256": hashlib.sha256(
                        json.dumps(release, separators=(",", ":"), sort_keys=True).encode(),
                    ).hexdigest(),
                },
            ),
        )
    cohort_services = _compose_services(target, current["compose"], runner)
    runner.run(
        compose_command(current["compose"], ["stop", "--timeout", "60", *cohort_services]),
        check=False,
    )
    adoption = target.value["compose"].get("adoption")
    if (
        adoption is not None
        and previous_identity.get("anchor_service") == adoption["legacy_anchor_service"]
    ):
        _remove_owned_compose_service(
            target,
            runner,
            target.value["compose"]["anchor_service"],
        )
    try:
        _start_rollback_identity(target, runner, previous_identity)
    except Exception as error:
        raise RuntimeError(f"previous generation did not start: {error}") from error
    active_path = f"{target.value['state_directory']}/active.json"
    if previous_state is None:
        runner.run(["rm", "-f", active_path])
        generation = "adopted"
    else:
        _write_remote(target, runner, active_path, previous_state)
        generation = json.loads(previous_state)["generation"]
    restored_runtime = inspect_runtime(target, runner)
    health, smoke = _runtime_boundary_gates(
        target, runner, targets, restored_runtime,
    )
    result = {
        "schema": "usl-release-abort/v1",
        "target": target.name,
        "attempt": attempt,
        "generation": generation,
        "health": health,
        "smoke": smoke,
        "status": "rolled-back",
    }
    if neutralization is not None:
        result["neutralization"] = neutralization
    return result


def _validate_materialized_release(
    materialized: dict,
    release: dict,
    release_sha: str,
    *,
    require_sign_secrets: bool = False,
) -> None:
    embedded = materialized.get("release", {})
    if not isinstance(embedded.get("manifest_sha256"), str) or len(embedded["manifest_sha256"]) != 64:
        raise RuntimeError("cohort has no verified original release identity")
    if not isinstance(embedded.get("commit"), str) or len(embedded["commit"]) != 40:
        raise RuntimeError("cohort has no verified original release commit")
    if release.get("schema") == "usl-release/v2" and embedded.get("manifest_sha256") != release_sha:
        raise RuntimeError("legacy restore release differs from the cohort release")
    if require_sign_secrets and not materialized.get("sign_secrets_restored"):
        raise RuntimeError("production recovery lacks complete Sign secret material")


def _run_candidate_upgrade(
    target,
    runner,
    release,
    network,
    volumes,
    plan,
    candidate_identity=None,
) -> None:
    modules = validate_upgrade_plan(plan)["upgrade_modules"]
    if not modules:
        return
    if plan["candidate_release"] != release.get("identity"):
        raise RuntimeError("upgrade plan is not bound to the candidate release")
    database = target.value["databases"]["odoo"]
    arguments = [
        "odoo", "--config=/etc/odoo/odoo.conf",
        f"--database={database['name']}",
        f"--update={','.join(modules)}",
        "--stop-after-init", "--no-http", "--max-cron-threads=0",
    ]
    new_modules = sorted(set(modules) - set(plan["installed_modules"]))
    if new_modules:
        arguments.append(f"--init={','.join(new_modules)}")
    if target.value["environment"] == "staging":
        if candidate_identity is None:
            raise RuntimeError("staging upgrade requires the approved runtime identity")
        command = _staging_pocketid_command(
            target,
            release,
            network,
            volumes,
            candidate_identity,
            arguments,
        )
    else:
        command = [
            "docker", "run", "--rm", "--network", network,
            "--env-file", target.value["secrets"]["env_file"],
            "--env", f"ODOO_DB_HOST={database['service']}",
            "--env", "ODOO_DB_PORT=5432",
            "--env", f"ODOO_DB_USER={database['user']}",
            "--env", f"ODOO_DB_NAME={database['name']}",
            "--env", "ODOO_MAX_CRON_THREADS=0",
            "--env", "USL_EINVOICE_LIVE_ENABLED=0",
            "--env", "USL_EREPORTING_LIVE_ENABLED=0",
            "--volume", f"{volumes['odoo_filestore']}:/var/lib/odoo",
            release["components"]["distribution"]["digest_reference"],
            *arguments,
        ]
    runner.run(command)


def _staging_pocketid_runtime_environment(target, candidate_identity: dict) -> str:
    adoption = target.value["compose"].get("adoption")
    if target.value["environment"] != "staging" or adoption is None:
        raise RuntimeError("Pocket ID staging reconciliation requires the staging adoption contract")
    environment_file = candidate_identity.get("environment_file")
    if environment_file != adoption["candidate"]["environment_file"]:
        raise RuntimeError("Pocket ID staging environment differs from the approved runtime file")
    return environment_file


def _validate_staging_auth_compose(target, runner, candidate_identity: dict) -> dict:
    """Fail before materialization unless staging authentication is explicit."""
    if target.value["environment"] != "staging":
        return {"schema": "usl-staging-auth-compose/v1", "status": "not-applicable"}
    _staging_pocketid_runtime_environment(target, candidate_identity)
    rendered = runner.run(
        compose_command(candidate_identity, ["config", "--format", "json"]),
    )
    try:
        compose = json.loads(rendered.stdout)
        services = compose["services"]
        odoo = services[target.value["services"]["odoo"]]["environment"]
        upgrade = services["odoo-upgrade"]["environment"]
        paperless_service = services[target.value["services"]["paperless"]]
        paperless = paperless_service["environment"]
        paperless_preflight = services["paperless-preflight"]["environment"]
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise RuntimeError("rendered staging authentication contract is invalid") from error
    issuer = "https://auth.unstaticlabs.com"
    base_url = target.value["endpoints"]["odoo"].rstrip("/")
    paperless_url = str(paperless.get("PAPERLESS_URL", "")).rstrip("/")
    paperless_public_url = str(
        paperless_preflight.get("PAPERLESS_PUBLIC_URL", ""),
    ).rstrip("/")
    paperless_public_base = str(
        paperless_preflight.get("PAPERLESS_PUBLIC_BASE_URL", ""),
    ).rstrip("/")
    configured_paperless_urls = [
        value for value in (paperless_url, paperless_public_url, paperless_public_base) if value
    ]
    public_paperless = any(
        urlsplit(value).hostname not in {"127.0.0.1", "localhost", "::1"}
        for value in configured_paperless_urls
    )
    checks = {
        "canonical_environment": all(
            environment.get("USL_DEPLOYMENT_ENV") == "staging"
            for environment in (odoo, upgrade, paperless, paperless_preflight)
        ),
        "odoo_sso_enabled": all(
            environment.get("USL_POCKET_ID_ENABLED") == "1"
            and environment.get("USL_POCKET_ID_ISSUER", "").rstrip("/") == issuer
            and environment.get("USL_POCKET_ID_ODOO_BASE_URL", "").rstrip("/") == base_url
            and bool(environment.get("USL_POCKET_ID_CLIENT_ID"))
            and bool(environment.get("USL_POCKET_ID_CLIENT_SECRET"))
            for environment in (odoo, upgrade)
        ),
    }
    paperless_apps = {
        value.strip() for value in str(paperless.get("PAPERLESS_APPS", "")).split(",")
        if value.strip()
    }
    if public_paperless:
        try:
            providers = json.loads(paperless["PAPERLESS_SOCIALACCOUNT_PROVIDERS"])
            provider_list = providers["openid_connect"]["APPS"]
            if not isinstance(provider_list, list) or len(provider_list) != 1:
                raise KeyError("Paperless provider count")
            provider = provider_list[0]
        except (KeyError, TypeError, json.JSONDecodeError) as error:
            raise RuntimeError("rendered public Paperless OIDC contract is invalid") from error
        provider_server = str(
            (provider.get("settings") or {}).get("server_url", ""),
        ).rstrip("/")
        checks.update({
            "paperless_https_url": (
                urlsplit(paperless_url).scheme == "https"
                and paperless_url == paperless_public_url == paperless_public_base
            ),
            "paperless_sso_enabled": (
                paperless_preflight.get("PAPERLESS_OIDC_ENABLED") == "1"
                and paperless_preflight.get("PAPERLESS_DISABLE_REGULAR_LOGIN") == "true"
                and paperless.get("PAPERLESS_DISABLE_REGULAR_LOGIN") == "true"
                and paperless.get("PAPERLESS_REDIRECT_LOGIN_TO_SSO") == "true"
                and "allauth.socialaccount.providers.openid_connect" in paperless_apps
            ),
            "paperless_client_isolated": (
                provider.get("provider_id") == "pocket-id"
                and bool(provider.get("client_id"))
                and bool(provider.get("secret"))
                and provider.get("client_id") != odoo.get("USL_POCKET_ID_CLIENT_ID")
                and provider_server == issuer
                and (provider.get("settings") or {}).get("token_auth_method")
                == "client_secret_basic"
            ),
        })
        paperless_mode = "oidc"
    else:
        internal_url = target.value["endpoints"]["paperless"].rstrip("/")
        internal_endpoint = urlsplit(internal_url)
        ports = paperless_service.get("ports") or []
        networks = paperless_service.get("networks") or []
        network_names = set(networks if isinstance(networks, list) else networks)
        rendered_networks = compose.get("networks") or {}
        ingress_name = target.value["external_networks"]["ingress"]
        attached_networks = {
            str((rendered_networks.get(name) or {}).get("name", name))
            for name in network_names
        }
        ingress_route_clear = True
        for service_name, service in services.items():
            service_networks = service.get("networks") or []
            service_network_names = set(
                service_networks if isinstance(service_networks, list) else service_networks,
            )
            resolved_service_networks = {
                str((rendered_networks.get(name) or {}).get("name", name))
                for name in service_network_names
            }
            if ingress_name not in service_network_names | resolved_service_networks:
                continue
            for network_name in service_network_names:
                network_options = (
                    service_networks.get(network_name) or {}
                    if isinstance(service_networks, dict)
                    else {}
                )
                aliases = network_options.get("aliases") or []
                if any("paperless" in str(alias).lower() for alias in aliases):
                    ingress_route_clear = False
            image = str(service.get("image", "")).lower()
            if not any(proxy in image for proxy in ("nginx", "caddy", "traefik")):
                continue
            inspected_proxy_config = False
            for volume in service.get("volumes") or []:
                if not isinstance(volume, dict) or volume.get("type") != "bind":
                    continue
                source = Path(str(volume.get("source", "")))
                if source.suffix not in {".conf", ".cfg"}:
                    continue
                if not source.is_absolute():
                    source = Path(candidate_identity["working_directory"]) / source
                inspected_proxy_config = True
                if "paperless" in _read_path(target, runner, source).lower():
                    ingress_route_clear = False
            if not inspected_proxy_config:
                ingress_route_clear = False
        exact_loopback_port = len(ports) == 1 and all(
            str(port.get("host_ip", "")) == "127.0.0.1"
            and str(port.get("published", "")) == str(internal_endpoint.port)
            and str(port.get("target", "")) == "8000"
            for port in ports
            if isinstance(port, dict)
        ) and all(isinstance(port, dict) for port in ports)
        checks.update({
            "paperless_internal_url": (
                internal_endpoint.scheme == "http"
                and internal_endpoint.hostname == "127.0.0.1"
                and paperless_url == paperless_public_url == internal_url
                and not paperless_public_base
            ),
            "paperless_loopback_only": (
                exact_loopback_port
                and ingress_name not in network_names
                and ingress_name not in attached_networks
            ),
            "paperless_external_route_absent": ingress_route_clear,
            "paperless_oidc_disabled": (
                paperless_preflight.get("PAPERLESS_OIDC_ENABLED") == "0"
                and not paperless.get("PAPERLESS_SOCIALACCOUNT_PROVIDERS")
                and not paperless.get("PAPERLESS_REDIRECT_LOGIN_TO_SSO")
                and "allauth.socialaccount.providers.openid_connect" not in paperless_apps
            ),
        })
        paperless_mode = "internal-only"
    if not all(checks.values()):
        raise RuntimeError(
            "staging authentication Compose admission failed: "
            + ", ".join(key for key, value in checks.items() if not value),
        )
    return {
        "schema": "usl-staging-auth-compose/v1",
        "paperless_mode": paperless_mode,
        **checks,
        "status": "passed",
    }


def _staging_pocketid_command(target, release, network, volumes, candidate_identity, arguments):
    database = target.value["databases"]["odoo"]
    runtime_environment = _staging_pocketid_runtime_environment(target, candidate_identity)
    shell = (
        'set -eu; '
        'export USL_POCKET_ID_CLIENT_ID="${POCKET_ID_CLIENT_ID:?}"; '
        'export USL_POCKET_ID_CLIENT_SECRET="${POCKET_ID_CLIENT_SECRET:?}"; '
        'if [ "${PAPERLESS_OIDC_ENABLED:-0}" = 1 ]; then '
        ': "${POCKET_ID_PAPERLESS_CLIENT_ID:?}"; '
        ': "${POCKET_ID_PAPERLESS_CLIENT_SECRET:?}"; '
        ': "${PAPERLESS_PUBLIC_URL:?}"; fi; '
        'exec /usr/local/bin/odoo-entrypoint "$@"'
    )
    return [
        "docker", "run", "--rm", "--interactive", "--network", network,
        "--env-file", target.value["secrets"]["env_file"],
        "--env-file", runtime_environment,
        "--env", f"ODOO_DB_HOST={database['service']}",
        "--env", "ODOO_DB_PORT=5432",
        "--env", f"ODOO_DB_USER={database['user']}",
        "--env", f"ODOO_DB_NAME={database['name']}",
        "--env", "ODOO_MAX_CRON_THREADS=0",
        "--env", "USL_DEPLOYMENT_ENV=staging",
        "--env", "USL_EINVOICE_LIVE_ENABLED=0",
        "--env", "USL_EREPORTING_LIVE_ENABLED=0",
        "--env", "USL_POCKET_ID_ENABLED=1",
        "--env", "USL_POCKET_ID_ISSUER=https://auth.unstaticlabs.com",
        "--env", f"USL_POCKET_ID_ODOO_BASE_URL={target.value['endpoints']['odoo']}",
        "--env", "USL_POCKET_ID_REQUIRED_GROUP=odoo_staging",
        "--env", "USL_POCKET_ID_SCOPES=openid profile email groups",
        "--volume", f"{volumes['odoo_filestore']}:/var/lib/odoo",
        "--entrypoint", "/bin/sh",
        release["components"]["distribution"]["digest_reference"],
        "-c", shell, "usl-pocketid-reconcile", *arguments,
    ]


def _reconcile_staging_pocketid(target, runner, release, network, volumes, candidate_identity) -> dict:
    """Re-enable and prove the staging OIDC provider after neutralization."""
    if target.value["environment"] != "staging":
        return {"schema": "usl-pocket-id-runtime-admission/v1", "status": "not-applicable"}
    database = target.value["databases"]["odoo"]
    program = r'''import base64
import hashlib
import json
import os
import secrets
from urllib.parse import urlsplit

import requests

provider = env.ref("usl_pocketid.provider_pocketid").sudo()
applied = env["auth.oauth.provider"]._usl_pocketid_apply_environment()
provider.invalidate_recordset()
issuer = os.environ["USL_POCKET_ID_ISSUER"].rstrip("/")
base_url = os.environ["USL_POCKET_ID_ODOO_BASE_URL"].rstrip("/")
expected_scopes = set(os.environ["USL_POCKET_ID_SCOPES"].split())
issuer_url = urlsplit(issuer)
endpoint_fields = ("auth_endpoint", "token_endpoint", "jwks_uri", "usl_end_session_endpoint")
endpoints = [
    urlsplit(provider[field])
    for field in endpoint_fields
    if provider[field]
]



odoo_authorization, odoo_secret = synthetic_client_probe(
    os.environ["USL_POCKET_ID_CLIENT_ID"],
    os.environ["USL_POCKET_ID_CLIENT_SECRET"],
    base_url + "/auth_oauth/signin",
    provider.usl_token_auth_method,
)
paperless_mode = "oidc" if os.environ.get("PAPERLESS_OIDC_ENABLED") == "1" else "internal-only"
checks = {
    "application_completed": applied is True,
    "provider_enabled": provider.enabled is True,
    "governed_provider": provider.usl_pocketid is True,
    "client_id_matches": provider.client_id == os.environ["USL_POCKET_ID_CLIENT_ID"],
    "database_secret_absent": not provider.client_secret,
    "issuer_matches": provider.usl_oidc_issuer.rstrip("/") == issuer,
    "base_url_matches": provider.usl_public_base_url.rstrip("/") == base_url,
    "required_group_matches": provider.usl_required_group == os.environ["USL_POCKET_ID_REQUIRED_GROUP"],
    "scopes_match": set(provider.scope.split()) == expected_scopes,
    "endpoints_match_issuer": all(
        endpoint.scheme == "https"
        and endpoint.hostname == issuer_url.hostname
        and endpoint.port == issuer_url.port
        and not endpoint.username
        and not endpoint.password
        for endpoint in endpoints
    ) and all(provider[field] for field in endpoint_fields[:3]),
    "odoo_authorization_accepted": odoo_authorization,
    "odoo_client_secret_accepted": odoo_secret,
}
if paperless_mode == "oidc":
    paperless_url = os.environ["PAPERLESS_PUBLIC_URL"].rstrip("/")
    paperless_authorization, paperless_secret = synthetic_client_probe(
        os.environ["POCKET_ID_PAPERLESS_CLIENT_ID"],
        os.environ["POCKET_ID_PAPERLESS_CLIENT_SECRET"],
        paperless_url + "/accounts/oidc/pocket-id/login/callback/",
        "client_secret_basic",
    )
    checks.update({
        "paperless_authorization_accepted": paperless_authorization,
        "paperless_client_secret_accepted": paperless_secret,
    })
evidence = {
    "schema": "usl-pocket-id-runtime-admission/v1",
    "status": "passed",
    "paperless_mode": paperless_mode,
    **checks,
}
if not all(checks.values()):
    raise RuntimeError("Pocket ID runtime admission failed: " + ", ".join(
        key for key, value in checks.items() if not value
    ))
env.cr.commit()
print("USL_POCKET_ID_RUNTIME_ADMISSION=" + json.dumps(evidence, sort_keys=True))
'''
    program = CLIENT_PROBE_SCRIPT + program
    result = runner.run(
        _staging_pocketid_command(
            target,
            release,
            network,
            volumes,
            candidate_identity,
            [
                "odoo", "shell", "--config=/etc/odoo/odoo.conf",
                f"--database={database['name']}", "--no-http", "--max-cron-threads=0",
            ],
        ),
        input_text=program,
    )
    prefix = "USL_POCKET_ID_RUNTIME_ADMISSION="
    for line in reversed(result.stdout.splitlines()):
        if not line.startswith(prefix):
            continue
        try:
            evidence = json.loads(line.removeprefix(prefix))
        except json.JSONDecodeError as error:
            raise RuntimeError("Pocket ID runtime admission returned invalid evidence") from error
        common_keys = {
            "schema", "status", "application_completed", "provider_enabled",
            "governed_provider", "client_id_matches", "database_secret_absent",
            "issuer_matches", "base_url_matches", "required_group_matches",
            "scopes_match", "endpoints_match_issuer", "odoo_authorization_accepted",
            "odoo_client_secret_accepted", "paperless_mode",
        }
        paperless_mode = evidence.get("paperless_mode")
        expected_keys = set(common_keys)
        if paperless_mode == "oidc":
            expected_keys.update({
                "paperless_authorization_accepted",
                "paperless_client_secret_accepted",
            })
        elif paperless_mode != "internal-only":
            raise RuntimeError("Pocket ID runtime admission evidence differs")
        if (
            set(evidence) != expected_keys
            or evidence.get("schema") != "usl-pocket-id-runtime-admission/v1"
            or evidence.get("status") != "passed"
            or any(
                evidence[key] is not True
                for key in expected_keys - {"schema", "status", "paperless_mode"}
            )
        ):
            raise RuntimeError("Pocket ID runtime admission evidence differs")
        return evidence
    raise RuntimeError("Pocket ID runtime admission returned no evidence")


STAGING_PAPERLESS_SERVICE_USER = "odoo-integration"
STAGING_PAPERLESS_CONNECTION_PREFIX = "USL_STAGING_PAPERLESS_CONNECTION="


def _staging_paperless_internal_url(target, runner, candidate_identity: dict) -> str:
    """Return the Paperless URL that the candidate Odoo service is rendered with.

    The URL must name the staging Paperless service or one of its own network
    aliases, and that Paperless must accept it as a host. A name that another
    project on the host also uses (``paperless-webserver``) is not enough on a
    shared network, so the rendered Compose file decides, not a default.
    """
    rendered = runner.run(
        compose_command(candidate_identity, ["config", "--format", "json"]),
    )
    try:
        services = json.loads(rendered.stdout)["services"]
        odoo = services[target.value["services"]["odoo"]]["environment"]
        paperless_name = target.value["services"]["paperless"]
        paperless_service = services[paperless_name]
        paperless = paperless_service["environment"]
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise RuntimeError("rendered staging Paperless connection is invalid") from error
    internal_url = str(odoo.get("PAPERLESS_INTERNAL_URL", "")).rstrip("/")
    parsed = urlsplit(internal_url)
    networks = paperless_service.get("networks") or {}
    aliases = {paperless_name}
    if isinstance(networks, dict):
        for network in networks.values():
            aliases.update((network or {}).get("aliases") or [])
    allowed_hosts = {
        host.strip()
        for host in str(paperless.get("PAPERLESS_ALLOWED_HOSTS", "")).split(",")
        if host.strip()
    }
    if (
        parsed.scheme != "http"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.hostname not in aliases
        or (allowed_hosts and parsed.hostname not in allowed_hosts)
    ):
        raise RuntimeError("staging Paperless internal URL is not the staging Paperless service")
    return internal_url


def _reconnect_staging_paperless(
    target, runner, release, network, volumes, candidate_identity, paperless_container: str,
) -> dict:
    """Connect neutralized staging Odoo to staging Paperless with a fresh token.

    Neutralization deletes every ``usl_documents.paperless_*`` parameter, so a
    reseeded staging database holds no route to the production archive. This
    step gives it a route to its own archive. The restored Paperless database is
    a copy of production, so the service user's token is first replaced with a
    new random key: the production token stops working in staging, and the new
    key exists only in the two staging databases. The key travels on stdin,
    never on a command line, and the evidence holds no key.
    """
    if target.value["environment"] != "staging":
        return {"schema": "usl-staging-paperless-connection/v1", "status": "not-applicable"}
    internal_url = _staging_paperless_internal_url(target, runner, candidate_identity)
    public_url = target.value["endpoints"]["paperless"].rstrip("/")
    token = secrets.token_hex(20)
    paperless_database = target.value["databases"]["paperless"]
    rotated = runner.run(
        [
            "docker", "exec", "--interactive", paperless_container, "psql",
            "--username", paperless_database["user"],
            "--dbname", paperless_database["name"],
            "--tuples-only", "--no-align", "--quiet",
            "--set", "ON_ERROR_STOP=1",
        ],
        input_text=(
            "WITH service AS (\n"
            "    SELECT id FROM auth_user\n"
            f"     WHERE username = '{STAGING_PAPERLESS_SERVICE_USER}' AND is_active\n"
            "), rotated AS (\n"
            "    INSERT INTO authtoken_token (key, created, user_id)\n"
            f"    SELECT '{token}', now(), id FROM service\n"
            "    ON CONFLICT (user_id) DO UPDATE\n"
            "       SET key = EXCLUDED.key, created = EXCLUDED.created\n"
            "    RETURNING user_id\n"
            ")\n"
            "SELECT json_build_object(\n"
            "    'service_users', (SELECT count(*) FROM service),\n"
            "    'rotated_user_id', (SELECT min(user_id) FROM rotated)\n"
            ");\n"
        ),
    )
    try:
        rotation = json.loads(rotated.stdout.strip().splitlines()[-1])
        service_user_id = int(rotation["rotated_user_id"])
    except (IndexError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        raise RuntimeError("staging Paperless service token rotation failed") from error
    if rotation.get("service_users") != 1 or service_user_id < 1:
        raise RuntimeError("staging Paperless service token rotation failed")
    settings = {
        "url": internal_url,
        "public_url": public_url,
        "token": token,
        "service_user_id": service_user_id,
    }
    program = f"""import hashlib
import json

settings = json.loads({json.dumps(json.dumps(settings))})
params = env["ir.config_parameter"].sudo()
params.set_str("usl_documents.paperless_url", settings["url"])
params.set_str("usl_documents.paperless_public_url", settings["public_url"])
params.set_str("usl_documents.paperless_token", settings["token"])
params.set_int("usl_documents.paperless_service_user_id", settings["service_user_id"])
env.registry.clear_cache("stable")
client = env["usl.document"]._paperless()
checks = {{
    "configured": client.configured is True,
    "url_matches": client.base_url == settings["url"],
    "public_url_matches": client.public_url == settings["public_url"],
    "token_matches": client.token == settings["token"],
    "service_user_matches": client.owner_user_id == settings["service_user_id"],
}}
if not all(checks.values()):
    raise RuntimeError("staging Paperless connection failed: " + ", ".join(
        key for key, value in checks.items() if not value
    ))
env.cr.commit()
print({json.dumps(STAGING_PAPERLESS_CONNECTION_PREFIX)} + json.dumps({{
    "schema": "usl-staging-paperless-connection/v1",
    "status": "connected",
    "internal_url": settings["url"],
    "public_url": settings["public_url"],
    "service_user_id": settings["service_user_id"],
    "token_sha256": hashlib.sha256(settings["token"].encode()).hexdigest(),
    **checks,
}}, sort_keys=True))
"""
    database = target.value["databases"]["odoo"]
    result = runner.run(
        _staging_pocketid_command(
            target,
            release,
            network,
            volumes,
            candidate_identity,
            [
                "odoo", "shell", "--config=/etc/odoo/odoo.conf",
                f"--database={database['name']}", "--no-http", "--max-cron-threads=0",
            ],
        ),
        input_text=program,
    )
    expected = {
        "schema": "usl-staging-paperless-connection/v1",
        "status": "connected",
        "internal_url": internal_url,
        "public_url": public_url,
        "service_user_id": service_user_id,
        "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
        "configured": True,
        "url_matches": True,
        "public_url_matches": True,
        "token_matches": True,
        "service_user_matches": True,
    }
    for line in reversed(result.stdout.splitlines()):
        if not line.startswith(STAGING_PAPERLESS_CONNECTION_PREFIX):
            continue
        try:
            evidence = json.loads(line.removeprefix(STAGING_PAPERLESS_CONNECTION_PREFIX))
        except json.JSONDecodeError as error:
            raise RuntimeError("staging Paperless connection returned invalid evidence") from error
        if evidence != expected:
            raise RuntimeError("staging Paperless connection evidence differs")
        return evidence
    raise RuntimeError("staging Paperless connection returned no evidence")


STAGING_REVIEW_IDENTITY_SCHEMA = "usl-staging-review-identity/v1"
STAGING_REVIEW_IDENTITY_PREFIX = "USL_STAGING_REVIEW_IDENTITY="
STAGING_REVIEW_IDENTITY_PROFILE = "accountant_reviewer"
# The review identity's Pocket ID subject.  The lifecycle daemon reads it from
# its own environment to admit that identity on the wake page.
STAGING_REVIEW_SUBJECT_VARIABLE = "USL_STAGING_RECETTE_SUBJECT"
STAGING_REVIEW_IDENTITY_PROGRAM = r"""import json
import os
import secrets

inputs = {
    key: os.environ.get(name, "").strip()
    for key, name in (
        ("login", "USL_STAGING_RECETTE_LOGIN"),
        ("email", "USL_STAGING_RECETTE_EMAIL"),
        ("subject", "USL_STAGING_RECETTE_SUBJECT"),
    )
}
evidence = {"schema": "usl-staging-review-identity/v1", "status": "skipped"}
if all(inputs.values()):
    summary = env["res.users"].with_context(
        usl_documents_defer_user_access_sync=True,
    )._usl_pocketid_apply_user_configuration(
        [{
            "login": inputs["login"],
            "name": "Recette staging",
            "email": inputs["email"],
            "subject": inputs["subject"],
            "profile": "accountant_reviewer",
            "companies": "all",
            "create_if_missing": True,
        }],
        # Only a break-glass profile reads this value, and none is configured
        # here: the existing break-glass administrator keeps its password.
        break_glass_password=secrets.token_urlsafe(48),
        strict=False,
    )
    user = env["res.users"].sudo().search([("login", "=", inputs["login"])])
    provider = env.ref("usl_pocketid.provider_pocketid").sudo()
    identity = env["usl.oidc.identity"].sudo().search([
        ("user_id", "in", user.ids),
        ("issuer", "=", provider.usl_oidc_issuer),
        ("subject", "=", inputs["subject"]),
        ("active", "=", True),
    ])
    checks = {
        "active": len(user) == 1 and user.active is True,
        "pocketid_access": len(user) == 1 and user.usl_pocketid_access is True,
        "identity_linked": len(identity) == 1,
        "not_system_administrator": (
            len(user) == 1 and not user.has_group("base.group_system")
        ),
    }
    if not all(checks.values()):
        raise RuntimeError("staging review identity failed: " + ", ".join(
            key for key, value in checks.items() if not value
        ))
    env.cr.commit()
    evidence = {
        "schema": "usl-staging-review-identity/v1",
        "status": "ensured",
        "profile": "accountant_reviewer",
        "created": summary["users"][0]["created"] is True,
        "user_id": user.id,
        **checks,
    }
print("USL_STAGING_REVIEW_IDENTITY=" + json.dumps(evidence, sort_keys=True))
"""


def _ensure_staging_review_identity(target, runner, generation_identity) -> dict:
    """Give staging the review account that a rebuild from production removes.

    Staging is rebuilt from a production backup, so an Odoo user that exists
    only on staging disappears at every reset. This step links one staging-only
    Pocket ID subject to a human user with the accountant reviewer profile,
    through the governed identity API. That profile works in accounting
    (unlocked periods, no lock, no permanent deletion, no administration),
    which a replay of a journey needs; it is not read-only. Its three inputs are not
    secrets; the staging Compose file declares them on the Odoo service, and a
    staging without them skips the step.

    It runs in the admitted generation, after the release controls were
    compared: those controls count users, their groups and their identities
    against the restored snapshot, so the same write before the comparison
    would make every staging release refuse itself. The account is a
    convenience of the staging environment, so a failure is recorded as
    evidence and never fails a release.
    """
    receipt = {"schema": STAGING_REVIEW_IDENTITY_SCHEMA, "status": "not-applicable"}
    if target.value["environment"] != "staging":
        return receipt
    receipt["status"] = "failed"
    try:
        container = runner.run(compose_command(
            generation_identity, ["ps", "--quiet", target.value["services"]["odoo"]],
        )).stdout.strip()
        if not container or "\n" in container:
            raise ValueError("staging review identity requires one running Odoo container")
        result = runner.run(
            [
                "docker", "exec", "--interactive", container,
                "odoo", "shell", "--config=/etc/odoo/odoo.conf",
                f"--database={target.value['databases']['odoo']['name']}",
                "--no-http", "--max-cron-threads=0",
            ],
            input_text=STAGING_REVIEW_IDENTITY_PROGRAM,
        )
        evidence = None
        for line in reversed(result.stdout.splitlines()):
            if line.startswith(STAGING_REVIEW_IDENTITY_PREFIX):
                evidence = json.loads(line.removeprefix(STAGING_REVIEW_IDENTITY_PREFIX))
                break
    except (builtins.RuntimeError, OSError, ValueError, KeyError) as error:
        receipt["detail"] = type(error).__name__
        return receipt
    skipped = {"schema": STAGING_REVIEW_IDENTITY_SCHEMA, "status": "skipped"}
    if evidence == skipped:
        return skipped
    ensured = {
        "schema": STAGING_REVIEW_IDENTITY_SCHEMA,
        "status": "ensured",
        "profile": STAGING_REVIEW_IDENTITY_PROFILE,
        "active": True,
        "pocketid_access": True,
        "identity_linked": True,
        "not_system_administrator": True,
    }
    if (
        not isinstance(evidence, dict)
        or set(evidence) != set(ensured) | {"created", "user_id"}
        or any(evidence[key] != value for key, value in ensured.items())
        or type(evidence["created"]) is not bool
        or type(evidence["user_id"]) is not int
        or evidence["user_id"] < 1
    ):
        receipt["detail"] = "evidence differs"
        return receipt
    return evidence


def _record_staging_review_identity(target, runner, run_id: str, receipt: dict) -> None:
    """Write the review identity outcome to the run log, without ever raising.

    The generation is already admitted: a run log that cannot be written must
    not turn an admitted release into a failed restore.
    """
    if receipt["status"] == "not-applicable":
        return
    try:
        _record_event(
            target,
            runner,
            run_id,
            "restore",
            "review-identity",
            receipt["status"],
            **{
                key: receipt[key]
                for key in ("created", "user_id", "detail")
                if key in receipt
            },
        )
    except (builtins.RuntimeError, OSError):
        return


def _apply_generation_cron_policy(target, runner, release, network, volumes) -> dict:
    """Converge the isolated candidate before any production worker can run."""
    cron_target = target.value["cron_policy"]
    mode = cron_target["mode"]
    if mode == "unmanaged":
        return {"schema": "usl-cron-policy-application/v1", "status": "unmanaged"}
    policy = parse_cron_policy(_read_path(target, runner, Path(cron_target["path"])))
    program = render_odoo_apply_script(policy, mode=mode, gates=cron_target["gates"])
    database = target.value["databases"]["odoo"]
    result = runner.run(
        [
            "docker", "run", "--rm", "--interactive", "--network", network,
            "--env-file", target.value["secrets"]["env_file"],
            "--env", f"ODOO_DB_HOST={database['service']}",
            "--env", "ODOO_DB_PORT=5432",
            "--env", f"ODOO_DB_USER={database['user']}",
            "--env", f"ODOO_DB_NAME={database['name']}",
            "--env", "ODOO_MAX_CRON_THREADS=0",
            "--env", "USL_EINVOICE_LIVE_ENABLED=0",
            "--env", "USL_EREPORTING_LIVE_ENABLED=0",
            "--volume", f"{volumes['odoo_filestore']}:/var/lib/odoo",
            release["components"]["distribution"]["digest_reference"],
            "odoo", "shell", "--config=/etc/odoo/odoo.conf",
            f"--database={database['name']}", "--no-http", "--max-cron-threads=0",
        ],
        input_text=program,
    )
    prefix = "USL_CRON_POLICY_RESULT="
    for line in reversed(result.stdout.splitlines()):
        if line.startswith(prefix):
            try:
                applied = json.loads(line.removeprefix(prefix))
            except json.JSONDecodeError as error:
                raise RuntimeError("candidate cron policy returned invalid evidence") from error
            if applied.get("status") != "applied":
                raise RuntimeError("candidate cron policy did not converge")
            return applied
    raise RuntimeError("candidate cron policy returned no evidence")


RELEASE_NOTIFICATION_PROGRAM = """
import json
from markupsafe import Markup, escape
from odoo import fields
release_id = env.context.get("usl_release_notification_id")
notes = json.loads(env.context.get("usl_release_notification_notes"))
evidence_url = env.context.get("usl_release_notification_evidence_url")
channel = env.ref("usl_home.channel_distribution_updates").sudo()
odoobot = env.ref("base.partner_root").sudo()
external_message_id = "<usl-release-%s@unstaticlabs.com>" % release_id
message_domain = [
    ("model", "=", channel._name),
    ("res_id", "=", channel.id),
    ("message_id", "=", external_message_id),
]
message = env["mail.message"].sudo().search(message_domain, limit=1)
status = "already_posted"
TYPE_ORDER = ("feat", "fix", "perf", "refactor", "docs", "chore", "ci", "build", "test")
TYPE_LABELS = {
    "feat": "New features", "fix": "Fixes", "perf": "Performance",
    "refactor": "Internal changes", "docs": "Documentation", "chore": "Maintenance",
    "ci": "Continuous integration", "build": "Build", "test": "Tests",
    "other": "Other changes",
}
GROUPING_THRESHOLD = 5


def render_change(change):
    # A change is one merged pull request: its title, then its link. The
    # Conventional Commit prefix is deliberately absent. The title may already
    # be a plain-language sentence written for users, and the grouped view
    # below names the type in words, so the prefix only added noise.
    return Markup('<li>%s (<a href="%s">#%s</a>)</li>') % (
        escape(change["title"]),
        escape(change["url"]),
        escape(change["number"]),
    )


def render_changes(notes):
    if notes["schema"] == "usl-release-notes/v1":
        return Markup("<ul>%s</ul>") % Markup("").join(
            Markup("<li>%s</li>") % escape(item) for item in notes["changes"]
        )
    changes = notes["changes"]
    if len(changes) <= GROUPING_THRESHOLD:
        return Markup("<ul>%s</ul>") % Markup("").join(
            render_change(change) for change in changes
        )
    rendered = Markup("")
    for kind in TYPE_ORDER + ("other",):
        group = [change for change in changes if change["type"] == kind]
        if not group:
            continue
        rendered += Markup("<p><strong>%s</strong></p><ul>%s</ul>") % (
            escape(TYPE_LABELS[kind]),
            Markup("").join(render_change(change) for change in group),
        )
    return rendered


if not message:
    action = Markup("")
    if notes.get("action_required"):
        action = Markup("<p><strong>Action required:</strong> %s</p>") % escape(
            notes["action_required"]
        )
    body = (
        Markup("<h3>%s</h3><p>%s</p>%s%s")
        % (escape(notes["title"]), escape(notes["summary"]), render_changes(notes), action)
        + Markup(
            "<p>Deployed %s · release <code>%s</code></p>"
        )
        % (
            escape(fields.Datetime.now()),
            escape(release_id[:12]),
        )
    )
    if evidence_url:
        body += Markup('<p><a href="%s">technical evidence</a></p>') % escape(evidence_url)
    message = channel.message_post(
        author_id=odoobot.id,
        body=body,
        email_add_signature=False,
        message_id=external_message_id,
        message_type="comment",
        subtype_xmlid="mail.mt_comment",
    )
    posted_id = message.id
    # ``odoo shell`` rolls the transaction back at exit. Commit, then prove
    # in a fresh transaction that the message is stored before reporting it.
    env.cr.commit()
    env.invalidate_all()
    message = env["mail.message"].sudo().search(message_domain, limit=1)
    if not message or message.id != posted_id:
        raise RuntimeError(
            "release notification %s was not stored after commit" % posted_id
        )
    status = "posted"
print("USL_RELEASE_NOTIFICATION_RESULT=" + json.dumps({
    "channel": "usl_home.channel_distribution_updates",
    "message_id": message.id,
    "release": release_id,
    "status": status,
}, sort_keys=True))
"""


def _notify_release(target, runner, release_id: str) -> dict:
    """Post one persistent OdooBot note in the distribution update channel."""
    if target.value["environment"] != "production":
        raise RuntimeError("release notifications are production-only")
    if not re.fullmatch(r"[0-9a-f]{64}", release_id):
        raise RuntimeError("release notification identity is invalid")
    runtime = inspect_runtime(target, runner)
    release, _release_sha, _release_raw = _release(target, runner, None)
    if release.get("identity") != release_id:
        raise RuntimeError("release notification does not match the active release")
    active = runtime.get("active_state")
    if active is not None and active.get("release_manifest"):
        active_release = json.loads(_read_path(target, runner, active["release_manifest"]))
        if active_release.get("identity") != release_id:
            raise RuntimeError("active generation differs from the release notification")
    network = target.value["compose"]["default_network"]
    volumes = runtime["volumes"]
    database = target.value["databases"]["odoo"]
    program = RELEASE_NOTIFICATION_PROGRAM
    result = runner.run(
        [
            "docker", "run", "--rm", "--interactive", "--network", network,
            "--env-file", target.value["secrets"]["env_file"],
            "--env", f"ODOO_DB_HOST={database['service']}",
            "--env", "ODOO_DB_PORT=5432",
            "--env", f"ODOO_DB_USER={database['user']}",
            "--env", f"ODOO_DB_NAME={database['name']}",
            "--env", "ODOO_MAX_CRON_THREADS=0",
            "--env", "USL_EINVOICE_LIVE_ENABLED=0",
            "--env", "USL_EREPORTING_LIVE_ENABLED=0",
            "--volume", f"{volumes['odoo_filestore']['name']}:/var/lib/odoo",
            release["components"]["distribution"]["digest_reference"],
            "odoo", "shell", "--config=/etc/odoo/odoo.conf",
            f"--database={database['name']}", "--no-http", "--max-cron-threads=0",
        ],
        input_text=(
            "env = env(context=dict(env.context, usl_release_notification_id="
            + repr(release_id)
            + ", usl_release_notification_notes="
            + repr(json.dumps(release["release_notes"], sort_keys=True))
            + ", usl_release_notification_evidence_url="
            + repr(release["build"].get("workflow_url"))
            + "))\n"
            + program
        ),
    )
    prefix = "USL_RELEASE_NOTIFICATION_RESULT="
    for line in reversed(result.stdout.splitlines()):
        if line.startswith(prefix):
            try:
                value = json.loads(line.removeprefix(prefix))
            except json.JSONDecodeError as error:
                raise RuntimeError("release notification returned invalid evidence") from error
            if (
                value.get("status") not in {"posted", "already_posted"}
                or value.get("release") != release_id
                or value.get("channel") != "usl_home.channel_distribution_updates"
                or not isinstance(value.get("message_id"), int)
            ):
                raise RuntimeError("release notification evidence differs")
            return value
    raise RuntimeError("release notification returned no evidence")


ANNOUNCEMENT_AUDIT_SCHEMA = "usl-release-announcements/v1"

RELEASE_ANNOUNCEMENT_AUDIT_PROGRAM = """
import json
entries = json.loads(env.context.get("usl_release_audit_identities"))
channel = env.ref("usl_home.channel_distribution_updates").sudo()
found = []
for entry in entries:
    external_message_id = "<usl-release-%s@unstaticlabs.com>" % entry["release"]
    message = env["mail.message"].sudo().search([
        ("model", "=", channel._name),
        ("res_id", "=", channel.id),
        ("message_id", "=", external_message_id),
    ], limit=1)
    found.append({
        "announced": bool(message),
        "message_id": message.id if message else None,
        "posted_at": str(message.date) if message else None,
        "release": entry["release"],
        "role": entry["role"],
    })
print("USL_RELEASE_ANNOUNCEMENT_AUDIT=" + json.dumps({
    "channel": "usl_home.channel_distribution_updates",
    "releases": found,
}, sort_keys=True))
"""


def _audit_announcements(target, runner) -> dict:
    """Report whether the releases this host runs were ever announced.

    ``notify`` is stage thirteen of sixteen and its failure is forward-fix
    only, so a release can be admitted, healthy and never mentioned to the
    people it was built for. The deployment ledger cannot see that, because it
    records the deploy and not the announcement. This reads the one place that
    knows: the channel itself.

    It only reads. There is no ``message_post`` and no commit here, which is
    what makes it safe to reach through ``scripts/usl-stack-observe``.
    """
    if target.value["environment"] != "production":
        raise RuntimeError("release announcements are production-only")
    runtime = inspect_runtime(target, runner)
    active = runtime.get("active_state") or {}
    entries: list[dict] = []
    seen: set[str] = set()
    for role, manifest in (
        ("active", active.get("release_manifest")),
        ("previous", (active.get("previous") or {}).get("release_manifest")),
    ):
        if not manifest:
            continue
        identity = json.loads(_read_path(target, runner, manifest)).get("identity")
        if not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{64}", identity):
            raise RuntimeError(f"{role} release identity is invalid")
        if identity in seen:
            continue
        seen.add(identity)
        entries.append({"release": identity, "role": role})
    if not entries:
        return {
            "schema": ANNOUNCEMENT_AUDIT_SCHEMA,
            "channel": "usl_home.channel_distribution_updates",
            "releases": [],
            "unannounced": [],
        }
    release, _release_sha, _release_raw = _release(target, runner, None)
    network = target.value["compose"]["default_network"]
    volumes = runtime["volumes"]
    database = target.value["databases"]["odoo"]
    # A read by review, not by shape: see ReadOnlyRunner.run_reviewed_read.
    run = getattr(runner, "run_reviewed_read", runner.run)
    result = run(
        [
            "docker", "run", "--rm", "--interactive", "--network", network,
            "--env-file", target.value["secrets"]["env_file"],
            "--env", f"ODOO_DB_HOST={database['service']}",
            "--env", "ODOO_DB_PORT=5432",
            "--env", f"ODOO_DB_USER={database['user']}",
            "--env", f"ODOO_DB_NAME={database['name']}",
            "--env", "ODOO_MAX_CRON_THREADS=0",
            "--env", "USL_EINVOICE_LIVE_ENABLED=0",
            "--env", "USL_EREPORTING_LIVE_ENABLED=0",
            "--volume", f"{volumes['odoo_filestore']['name']}:/var/lib/odoo",
            release["components"]["distribution"]["digest_reference"],
            "odoo", "shell", "--config=/etc/odoo/odoo.conf",
            f"--database={database['name']}", "--no-http", "--max-cron-threads=0",
        ],
        input_text=(
            "env = env(context=dict(env.context, usl_release_audit_identities="
            + repr(json.dumps(entries, sort_keys=True))
            + "))\n"
            + RELEASE_ANNOUNCEMENT_AUDIT_PROGRAM
        ),
    )
    prefix = "USL_RELEASE_ANNOUNCEMENT_AUDIT="
    for line in reversed(result.stdout.splitlines()):
        if line.startswith(prefix):
            try:
                value = json.loads(line.removeprefix(prefix))
            except json.JSONDecodeError as error:
                raise RuntimeError("release announcement audit returned invalid evidence") from error
            reported = value.get("releases")
            if (
                value.get("channel") != "usl_home.channel_distribution_updates"
                or not isinstance(reported, list)
                or [item.get("release") for item in reported] != [
                    entry["release"] for entry in entries
                ]
            ):
                raise RuntimeError("release announcement audit evidence differs")
            return {
                "schema": ANNOUNCEMENT_AUDIT_SCHEMA,
                "channel": value["channel"],
                "releases": reported,
                "unannounced": [
                    item["release"] for item in reported if not item.get("announced")
                ],
            }
    raise RuntimeError("release announcement audit returned no evidence")


def _restore_unlocked(arguments: argparse.Namespace) -> int:
    restore_started = time.monotonic()
    source = load_target(arguments.source, arguments.targets)
    target = load_target(arguments.target, arguments.targets)
    if target.protected and (not arguments.replace or arguments.confirm != target.name):
        raise RuntimeError("protected restore requires --replace and exact --confirm")
    if arguments.replace and arguments.confirm != target.name:
        raise RuntimeError("replacement confirmation must equal the target name")
    gitops_commit = getattr(arguments, "gitops_commit", None)
    if gitops_commit is not None and not GIT_COMMIT.fullmatch(gitops_commit):
        raise RuntimeError("release activation GitOps commit is invalid")
    target_runner = target.runner()
    if source.value["transport"] != target.value["transport"]:
        raise RuntimeError("source and target must be reachable through the same runtime host")
    current = inspect_runtime(target, target_runner)
    _secret_file(target, target_runner)
    release_override = getattr(arguments, "target_release", None) or arguments.release
    release, release_sha, release_raw = _release(source, target_runner, release_override)
    attempt = getattr(arguments, "attempt_id", None)
    operation_kind = getattr(arguments, "operation_kind", None)
    if attempt is not None:
        attempt = _release_attempt(attempt, release.get("identity", ""))
    maintenance = getattr(arguments, "maintenance_receipt", None)
    prepared_before_downtime = getattr(arguments, "prepare_receipt", None)
    if (
        target.value["environment"] == "production"
        and getattr(arguments, "upgrade_plan", None)
        and (attempt is None or maintenance is None or prepared_before_downtime is None)
    ):
        raise RuntimeError(
            "production candidate restore requires attempt, preparation, and maintenance evidence",
        )
    if attempt is not None:
        prepared_before_downtime = _prepare_receipt(
            prepared_before_downtime,
            target=target.name,
            attempt=attempt,
            release=release["identity"],
        )
        maintenance = _maintenance_receipt(
            maintenance,
            target=target.name,
            attempt=attempt,
            required_endpoints=_required_maintenance_endpoints(target),
        )
    upgrade_plan = None
    cron_policy_application = None
    environment_state_preservation = None
    session_store_preservation = None
    pocketid_admission = None
    if getattr(arguments, "upgrade_plan", None):
        try:
            plan_value = json.loads(_read_path(target, target_runner, arguments.upgrade_plan))
            upgrade_plan = _validated_release_upgrade_plan(target, plan_value, release)
        except (json.JSONDecodeError, ModuleReleaseError, PlanEvidenceError) as error:
            raise RuntimeError("upgrade plan is invalid") from error
    tool_image = _operations_image(release)
    generation = arguments.generation or f"g{datetime.now(UTC):%Y%m%dt%H%M}-{arguments.snapshot[:8]}"
    if len(generation) > 32 or not generation.startswith("g"):
        raise RuntimeError("generation name is invalid")
    identity = current["compose"]
    candidate_identity = _candidate_compose_identity(target, target_runner, identity)
    mcp_authority = _candidate_mcp_authority(target, release)
    candidate_identity = _with_mcp_runtime_authority(
        target, target_runner, candidate_identity, mcp_authority,
    )
    auth_compose_admission = _validate_staging_auth_compose(
        target, target_runner, candidate_identity,
    )
    images = _runtime_images(target_runner, candidate_identity)
    phase_started = time.monotonic()
    _record_event(target, target_runner, generation, "restore", "image-preparation", "started")
    preparation = _prepare_release_candidate(
        target,
        target_runner,
        release,
        current,
        upgrade_plan_sha256=(upgrade_plan or {}).get("sha256"),
    )
    if prepared_before_downtime is not None:
        _require_same_preparation(preparation, prepared_before_downtime)
    capacity_before_pull = preparation["capacity"]["before_pull"]
    capacity_after_pull = preparation["capacity"]["after_pull"]
    preparation_seconds = round(time.monotonic() - phase_started, 3)
    _record_event(
        target,
        target_runner,
        generation,
        "restore",
        "image-preparation",
        "completed",
        duration_seconds=preparation_seconds,
        **capacity_after_pull,
    )
    phase_started = time.monotonic()
    _record_event(target, target_runner, generation, "restore", "materialization", "started")
    generation_root = f"{target.value['state_directory']}/generations/{generation}"
    target_runner.run(["install", "-d", "-m", "0700", generation_root])
    target_runner.run(["install", "-d", "-m", "0700", f"{generation_root}/work"])
    volumes, network = _create_generation_resources(target, target_runner, generation)
    with _materialization_cleanup(target, target_runner, generation, network, volumes) as database_containers:
        source_backup_env = _write_source_backup_environment(
            source,
            source.runner(),
            target,
            target_runner,
            f"{generation_root}/work/source-backup.env",
        )
        database_containers.append(
            _start_generation_database(
                target,
                target_runner,
                generation,
                network,
                volumes["odoo_postgres"],
                images[target.value["services"]["odoo_db"]],
                "odoo",
                target.value["databases"]["odoo"]["service"],
            ),
        )
        database_containers.append(
            _start_generation_database(
                target,
                target_runner,
                generation,
                network,
                volumes["paperless_postgres"],
                images[target.value["services"]["paperless_db"]],
                "paperless",
                target.value["databases"]["paperless"]["service"],
            ),
        )
        try:
            materialized = target_runner.run(
                _materialize_command(
                    source,
                    target,
                    tool_image,
                    arguments.snapshot,
                    generation,
                    network,
                    volumes,
                    source_backup_env,
                ),
            )
        finally:
            target_runner.run(["rm", "-f", "--", source_backup_env], check=False)
        materialize_state = json.loads(materialized.stdout.splitlines()[-1])
        _validate_materialized_release(
            materialize_state,
            release,
            release_sha,
            require_sign_secrets=target.value["environment"] == "production",
        )
        if source.name != target.name and target.value["environment"] == "staging":
            environment_state_preservation = _preserve_staging_environment_state(
                target, target_runner, current, volumes,
            )
        snapshot_release = materialize_state["release"]
        candidate_differs = snapshot_release["manifest_sha256"] != release_sha
        if candidate_differs and upgrade_plan is None:
            raise RuntimeError("cross-release restore requires a candidate-bound upgrade plan")
        preservation_baseline = None
        if candidate_differs:
            preservation_baseline = upgrade_preservation.capture(
                lambda query: json.dumps(_recovery_proof_query(
                    target, target_runner, database_containers[0], "odoo", query,
                )),
            )
            _write_remote(target, target_runner,
                f"{generation_root}/upgrade-preservation-baseline.json",
                json.dumps(preservation_baseline, sort_keys=True) + "\n")
        if upgrade_plan is not None:
            snapshot_identity = snapshot_release.get("identity", snapshot_release["manifest_sha256"])
            if upgrade_plan["active_release"] != snapshot_identity:
                raise RuntimeError("upgrade plan is not bound to the snapshot release")
            _run_candidate_upgrade(
                target,
                target_runner,
                release,
                network,
                volumes,
                upgrade_plan,
                candidate_identity,
            )
        if target.value["environment"] == "production":
            _run_production_boundary_script(
                target,
                target_runner,
                release,
                network,
                volumes,
                "production_quarantine.py",
                release["identity"],
                "USL_PRODUCTION_QUARANTINE=",
            )
        else:
            _neutralize_generation(
                target, target_runner, release, generation, network, volumes,
            )
            pocketid_admission = _reconcile_staging_pocketid(
                target,
                target_runner,
                release,
                network,
                volumes,
                candidate_identity,
            )
            paperless_connection = _reconnect_staging_paperless(
                target,
                target_runner,
                release,
                network,
                volumes,
                candidate_identity,
                database_containers[1],
            )
            _record_event(
                target,
                target_runner,
                generation,
                "restore",
                "paperless-connection",
                paperless_connection["status"],
                service_user_id=paperless_connection["service_user_id"],
                token_sha256=paperless_connection["token_sha256"],
            )
        cron_policy_application = _apply_generation_cron_policy(
            target,
            target_runner,
            release,
            network,
            volumes,
        )
        if source.name == target.name:
            # Same-target rollout: the candidate inherits the outgoing
            # generation's own database, so its signed-in sessions stay valid.
            # A cross-environment reseed replaces the users the sessions were
            # issued for, and must not carry them.
            session_store_preservation = _preserve_session_store(
                target_runner, current, volumes,
            )
            _record_event(
                target,
                target_runner,
                generation,
                "restore",
                "session-store",
                session_store_preservation["status"],
            )
        _prepare_generation_volume_ownership(target_runner, release, volumes)
    capacity_before_activation = _require_restore_capacity(target, target_runner, "activation")
    materialization_seconds = round(time.monotonic() - phase_started, 3)
    _record_event(
        target,
        target_runner,
        generation,
        "restore",
        "materialization",
        "completed",
        duration_seconds=materialization_seconds,
        **capacity_before_activation,
    )
    release_path = f"{generation_root}/usl-release.json"
    _write_remote(target, target_runner, release_path, release_raw + "\n")
    resource_overlay = _resource_overlay(target)
    resource_path = None
    if resource_overlay is not None:
        resource_path = f"{generation_root}/compose.resources.json"
        _write_remote(target, target_runner, resource_path, resource_overlay, "0644")
    overlay = f"{generation_root}/compose.generation.json"
    _write_remote(
        target,
        target_runner,
        overlay,
        _generation_overlay(
            volumes,
            release,
            set(images) | {"odoo-upgrade"},
            target.value["ingress"],
            sign_secret_root=(
                f"{generation_root}/sign-secrets"
                if target.value["environment"] == "production"
                else None
            ),
            service_names=target.value["services"],
            deployment_identity={
                "USL_DEPLOYMENT_ENV": target.value["environment"],
                "USL_RELEASE_COMMIT": release["source"]["commit"],
                "USL_GITOPS_COMMIT": gitops_commit if GIT_COMMIT.fullmatch(gitops_commit or "") else "Unknown",
                "USL_DEPLOYMENT_GENERATION": generation,
                "USL_RELEASE_MANIFEST_SHA256": release_sha,
            },
            quarantine=target.value["environment"] == "production",
        ),
    )
    compose_files = list(candidate_identity["compose_files"])
    if resource_path is not None:
        compose_files.append(resource_path)
    compose_files.append(overlay)
    generation_identity = {
        **candidate_identity,
        "anchor_service": target.value["compose"]["anchor_service"],
        "compose_files": compose_files,
    }
    generation_identity = _with_mcp_runtime_authority(
        target, target_runner, generation_identity, mcp_authority,
    )
    _record_generation_compose_identity(target, target_runner, generation, release, generation_identity)
    previous = _previous_generation_record(target, current)
    active_path = f"{target.value['state_directory']}/active.json"

    def rollback_active_candidate(error: Exception) -> None:
        _rollback_active_candidate(
            target,
            target_runner,
            current=current,
            current_identity=identity,
            generation_identity=generation_identity,
            active_path=active_path,
            error=error,
        )
    phase_started = time.monotonic()
    cutover_started = phase_started
    _record_event(target, target_runner, generation, "restore", "activation", "started")
    # A stable ingress gateway is intentionally outside this service
    # perimeter. It must keep serving the maintenance response while the
    # stateful cohort is replaced.
    _activate_generation(
        target, target_runner, identity, candidate_identity, generation_identity,
    )
    activation_seconds = round(time.monotonic() - phase_started, 3)
    try:
        _record_event(
            target,
            target_runner,
            generation,
            "restore",
            "activation",
            "completed",
            duration_seconds=activation_seconds,
        )
        _write_remote(
            target,
            target_runner,
            active_path,
            _active_generation_state(
                target,
                generation,
                volumes,
                network,
                arguments.snapshot,
                release_path,
                previous,
            ),
        )
    except Exception as error:
        rollback_active_candidate(error)
        raise
    if session_store_preservation is not None:
        # The copy happened before cutover, against a volume nobody was serving
        # from yet.  Only the live generation can say whether the people who
        # were signed in still are, so ask it, and record the answer either way.
        session_store_preservation = _verify_session_store_activation(
            target_runner, volumes, session_store_preservation,
        )
        _record_event(
            target,
            target_runner,
            generation,
            "restore",
            "session-store",
            session_store_preservation["status"],
        )
    phase_started = time.monotonic()
    _record_event(target, target_runner, generation, "restore", "validation", "started")
    try:
        health = _gate(health_command, target, arguments.targets)
        smoke = _gate(smoke_command, target, arguments.targets)
        preservation_proof = None
        compared_controls = smoke["controls"]
        if preservation_baseline is not None:
            execute = lambda query: _psql(target, target_runner, generation_identity, "odoo", query)
            preservation_proof = upgrade_preservation.verify(preservation_baseline, execute)
            compared_controls = {
                **smoke["controls"],
                "odoo": json.loads(execute(upgrade_preservation.scoped_controls_sql(
                    ODOO_CONTROL_SQL, preservation_baseline["scope"],
                ))),
            }
        try:
            control_validation = validate_restore(
                materialize_state["controls"],
                compared_controls,
                require_unchanged_release=not candidate_differs,
            )
            if preservation_proof is not None:
                control_validation["upgrade_preservation"] = preservation_proof
                control_validation["raw_candidate_controls_sha256"] = hashlib.sha256(
                    json.dumps(smoke["controls"], sort_keys=True, separators=(",", ":")).encode(),
                ).hexdigest()
        except ControlManifestError as error:
            raise RuntimeError(str(error)) from error
        production_activation = None
        if target.value["environment"] == "production" and attempt is None:
            # The candidate databases now run on the canonical Compose network.
            network = target.value["compose"]["default_network"]
            production_activation = _run_production_boundary_script(
                target,
                target_runner,
                release,
                network,
                volumes,
                "production_activate.py",
                release["identity"],
                "USL_PRODUCTION_ACTIVATION=",
            )
            production_activation["side_effect_admission"] = _admit_production_side_effects(
                target, target_runner, release, network, volumes,
            )
            _write_remote(
                target,
                target_runner,
                overlay,
                _generation_overlay(
                    volumes,
                    release,
                    set(images) | {"odoo-upgrade"},
                    target.value["ingress"],
                    sign_secret_root=f"{generation_root}/sign-secrets",
                    service_names=target.value["services"],
                    deployment_identity={
                        "USL_DEPLOYMENT_ENV": target.value["environment"],
                        "USL_RELEASE_COMMIT": release["source"]["commit"],
                        "USL_GITOPS_COMMIT": gitops_commit or "Unknown",
                        "USL_DEPLOYMENT_GENERATION": generation,
                        "USL_RELEASE_MANIFEST_SHA256": hashlib.sha256(json.dumps(release, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
                    },
                ),
            )
            target_runner.run(
                compose_command(
                    generation_identity,
                    [
                        "up", "--detach", "--wait", "--force-recreate", "--no-deps",
                        *[target.value["services"][role] for role in BACKUP_WRITER_SERVICE_ROLES],
                    ],
                ),
            )
            production_activation["pocket_id_admission"] = _reconcile_production_pocketid(
                target, target_runner, generation_identity,
            )
            health = _gate(health_command, target, arguments.targets)
            smoke = _gate(smoke_command, target, arguments.targets)
    except Exception as error:
        rollback_active_candidate(error)
        raise
    validation_seconds = round(time.monotonic() - phase_started, 3)
    admission_receipt = None
    quarantine_receipt = None
    runtime_evidence = None
    try:
        _record_event(
            target,
            target_runner,
            generation,
            "restore",
            "validation",
            "completed",
            duration_seconds=validation_seconds,
        )
        if attempt is not None:
            operation_bundle_sha256 = getattr(arguments, "operation_bundle_sha256", None)
            if not isinstance(operation_bundle_sha256, str):
                raise RuntimeError("release operation bundle identity is missing")
            production = target.value["environment"] == "production"
            if not production:
                evidence_body = {
                    "schema": "usl-release-runtime-evidence/v1",
                    "target": target.name,
                    "attempt": attempt,
                    "release": release["identity"],
                    "snapshot": arguments.snapshot,
                    "generation": generation,
                    "operation_kind": operation_kind,
                    "auth_compose_admission": auth_compose_admission,
                    "pocket_id_admission": pocketid_admission,
                    "environment_state_preservation": environment_state_preservation,
                    "status": "validated",
                }
                evidence_body["sha256"] = hashlib.sha256(
                    json.dumps(
                        evidence_body, sort_keys=True, separators=(",", ":"),
                    ).encode(),
                ).hexdigest()
                runtime_evidence = _release_runtime_evidence(
                    evidence_body,
                    target=target,
                    attempt=attempt,
                    release=release["identity"],
                    snapshot=arguments.snapshot,
                    generation=generation,
                    operation_kind=operation_kind,
                )
                runtime_evidence_path = f"{generation_root}/runtime-evidence.json"
                _write_remote(
                    target,
                    target_runner,
                    runtime_evidence_path,
                    json.dumps(runtime_evidence, indent=2, sort_keys=True) + "\n",
                    "0444",
                )
            receipt_body = _release_boundary_receipt(
                schema=(
                    "usl-release-quarantine/v2"
                    if production else "usl-release-admission/v2"
                ),
                status="quarantined" if production else "admitted",
                target=target,
                attempt=attempt,
                release=release["identity"],
                snapshot=arguments.snapshot,
                generation=generation,
                health=health,
                smoke=smoke,
                control_validation=control_validation,
                operation_bundle_sha256=operation_bundle_sha256,
                runtime_evidence_sha256=(runtime_evidence or {}).get("sha256"),
            )
            receipt_path = f"{generation_root}/{'quarantine' if production else 'admission'}.json"
            _write_remote(
                target,
                target_runner,
                receipt_path,
                json.dumps(receipt_body, indent=2, sort_keys=True) + "\n",
                "0444",
            )
            if production:
                quarantine_receipt = {"path": receipt_path, **receipt_body}
            else:
                admission_receipt = {"path": receipt_path, **receipt_body}
    except Exception as error:
        rollback_active_candidate(error)
        raise
    _record_staging_review_identity(
        target,
        target_runner,
        generation,
        _ensure_staging_review_identity(target, target_runner, generation_identity),
    )
    result = {
        "schema": "usl-restore-run/v1",
        "source": source.name,
        "target": target.name,
        "snapshot": arguments.snapshot,
        "generation": generation,
        "materialize": materialize_state,
        "health": health,
        "smoke": smoke,
        "cron_policy_application": cron_policy_application,
        "environment_state_preservation": environment_state_preservation,
        "session_store_preservation": session_store_preservation,
        "pocket_id_admission": pocketid_admission,
        "auth_compose_admission": auth_compose_admission,
        "control_validation": control_validation,
        "production_activation": production_activation,
        "capacity": {
            "before_pull": capacity_before_pull,
            "after_pull": capacity_after_pull,
            "before_activation": capacity_before_activation,
        },
        "preparation": preparation,
        "attempt": attempt,
        "admission": admission_receipt,
        "quarantine": quarantine_receipt,
        "runtime_evidence": (
            {"path": f"{generation_root}/runtime-evidence.json", **runtime_evidence}
            if runtime_evidence is not None else None
        ),
        "performance": {
            "preparation_seconds": preparation_seconds,
            "materialization_seconds": materialization_seconds,
            "activation_seconds": activation_seconds,
            "validation_seconds": validation_seconds,
            "candidate_cutover_seconds": round(time.monotonic() - cutover_started, 3),
            "total_seconds": round(time.monotonic() - restore_started, 3),
            "maintenance_seconds": None,
            "maintenance_elapsed_at_admission_seconds": (
                round((
                    datetime.now(UTC)
                    - datetime.fromisoformat(maintenance["observed_at"].replace("Z", "+00:00"))
                ).total_seconds(), 3)
                if maintenance is not None else None
            ),
            "maintenance_interval_complete": False,
            "maintenance_interval_owned_by": "release-controller",
        },
        "maintenance": maintenance,
        "prepared_before_downtime": prepared_before_downtime,
        "status": (
            "quarantined"
            if target.value["environment"] == "production" else "activated"
        ),
    }
    print(json.dumps(result, indent=None if arguments.json else 2, sort_keys=True))
    return 0


def restore_command(arguments: argparse.Namespace) -> int:
    target = load_target(arguments.target, arguments.targets)
    generation = arguments.generation or (
        f"g{datetime.now(UTC):%Y%m%dt%H%M}-{arguments.snapshot[:8]}"
    )
    arguments.generation = generation
    runner = target.runner()
    started = time.monotonic()
    with runtime_lock(target, runner, "restore", generation):
        _record_event(target, runner, generation, "restore", "operation", "started")
        try:
            status = _restore_unlocked(arguments)
        except Exception as error:
            _record_event(
                target,
                runner,
                generation,
                "restore",
                "operation",
                "failed",
                duration_seconds=round(time.monotonic() - started, 3),
                error_type=type(error).__name__,
                **_safe_error_summary(error),
            )
            _report(
                "restore",
                "failure summary",
                "failed",
                f"{type(error).__name__}: {error}",
            )
            raise
        _record_event(
            target,
            runner,
            generation,
            "restore",
            "operation",
            "completed",
            duration_seconds=round(time.monotonic() - started, 3),
        )
        return status


def _digested_document(value: dict) -> dict:
    document = dict(value)
    document["sha256"] = hashlib.sha256(
        json.dumps(document, sort_keys=True, separators=(",", ":")).encode(),
    ).hexdigest()
    return document


def _validate_digested_document(value: object, *, schema: str, proof_id: str) -> dict:
    if not isinstance(value, dict) or value.get("schema") != schema:
        raise RuntimeError("recovery proof evidence schema differs")
    fields = {
        "usl-disposable-recovery-proof-state/v2": {
            "schema", "proof_id", "source", "phase", "release_identity",
            "release_manifest_sha256", "runtime_sha256", "backup", "started_at",
            "deadline_at", "updated_at", "duration_seconds", "sha256",
        },
        "usl-disposable-recovery-proof/v2": {
            "schema", "proof_id", "source", "release", "backup", "materialization",
            "runtime", "health", "smoke", "durable_state", "reusable_cache",
            "ownership", "cleanup", "isolation", "started_at", "completed_at",
            "duration_seconds", "max_duration_seconds", "status", "sha256",
        },
        "usl-disposable-recovery-proof-failure/v2": {
            "schema", "proof_id", "source", "stage", "error_type", "error_sha256",
            "cleanup", "runtime_sha256", "started_at", "failed_at",
            "duration_seconds", "status", "sha256",
        },
    }.get(schema)
    if schema == "usl-disposable-recovery-proof/v3":
        fields = {"schema", "proof_id", "source", "release", "backup", "materialization",
                  "runtime", "health", "smoke", "durable_state", "reusable_cache",
                  "ownership", "cleanup", "isolation", "started_at", "completed_at",
                  "duration_seconds", "max_duration_seconds", "status", "sha256", "workflow_failures"}
    if fields is None or set(value) != fields:
        raise RuntimeError("recovery proof evidence fields differ")
    if value.get("proof_id") != proof_id:
        raise RuntimeError("recovery proof evidence identity differs")
    digest = value.get("sha256")
    body = {key: item for key, item in value.items() if key != "sha256"}
    if not re.fullmatch(r"[0-9a-f]{64}", str(digest)) or digest != hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
    ).hexdigest():
        raise RuntimeError("recovery proof evidence digest differs")
    return value


def _recovery_proof_timestamp(value: object, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as error:
        raise RuntimeError(f"recovery proof {field} timestamp is invalid") from error
    if parsed.tzinfo is None:
        raise RuntimeError(f"recovery proof {field} timestamp is invalid")
    return parsed


def _validate_recovery_proof_nested(value: object, path: str = "receipt") -> None:
    """Reject malformed status, digest and timestamp leaves at every nesting depth."""
    if isinstance(value, dict):
        for key, item in value.items():
            nested = f"{path}.{key}"
            if key == "status" and item not in {
                "passed", "clean", "healthy", "ready", "materialized", "verified",
                "reused", "internal", "failed", "armed",
            }:
                raise RuntimeError(f"recovery proof nested status is invalid: {nested}")
            if key.endswith("sha256") and not isinstance(item, dict) and not re.fullmatch(
                r"[0-9a-f]{64}", str(item),
            ):
                raise RuntimeError(f"recovery proof nested digest is invalid: {nested}")
            if key.endswith("_at"):
                _recovery_proof_timestamp(item, nested)
            _validate_recovery_proof_nested(item, nested)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _validate_recovery_proof_nested(item, f"{path}[{index}]")


def _validate_recovery_proof_receipt(value: object, proof_id: str) -> dict:
    schema = value.get("schema") if isinstance(value, dict) else None
    if schema not in {"usl-disposable-recovery-proof/v2", "usl-disposable-recovery-proof/v3"}:
        raise RuntimeError("recovery proof completion schema is invalid")
    receipt = _validate_digested_document(value, schema=schema, proof_id=proof_id)
    if schema == "usl-disposable-recovery-proof/v3":
        smoke_context = receipt.get("smoke")
        if not isinstance(smoke_context, dict):
            raise RuntimeError("recovery proof workflow smoke container is invalid")
        controls = smoke_context.get("controls")
        if not isinstance(controls, dict):
            raise RuntimeError("recovery proof workflow smoke controls container is invalid")
        try:
            failures = validate_workflow_failures(receipt["workflow_failures"])
            smoke_failures = validate_workflow_failures(controls.get("workflow_failures"))
        except ControlManifestError as error:
            raise RuntimeError(str(error)) from error
        if (smoke_failures != failures
                or controls.get("preserved_source_failures") != sorted(
                    role for role, item in failures["roles"].items() if item["count"])):
            raise RuntimeError("recovery proof workflow failure evidence differs")
    _validate_recovery_proof_nested(receipt)
    release = receipt["release"]
    backup = receipt["backup"]
    isolation = receipt["isolation"]
    runtime = receipt["runtime"]
    materialization = receipt["materialization"]
    health = receipt["health"]
    smoke = receipt["smoke"]
    durable = receipt["durable_state"]
    reusable_cache = receipt["reusable_cache"]
    cleanup = receipt["cleanup"]
    ownership = receipt["ownership"]
    sample_roles = {
        "odoo_filestore", "paperless_media", "paperless_archive",
        "paperless_thumbnails", "paperless_tantivy", "paperless_vectors",
    }
    cache_roles = {
        "paperless_archive", "paperless_thumbnails", "paperless_tantivy", "paperless_vectors",
    }
    expected_health_checks = {
        *(f"{role}_running" for role in RECOVERY_PROOF_RUNTIME_ROLES),
        "odoo_http", "paperless_http", "gotenberg_http", "tika_http", "paperless_redis",
        "mcp_ready", "mcp_unauthenticated_boundary", "step_ca",
        "mcp_vault_decrypt", "renderer_mtls_health", "sign_cryptographic_transaction",
    }
    samples = durable.get("samples", {}) if isinstance(durable, dict) else {}
    if (
        not isinstance(materialization, dict)
        or set(materialization) != {
            "cohort_schema", "capacity", "controls_sha256", "sign_secrets_restored",
            "mcp_secrets_restored", "renderer_secrets_restored",
            "paperless_personal_ai_keys_restored", "status",
        }
        or materialization.get("cohort_schema") != RECOVERY_COHORT_SCHEMA
        or not isinstance(materialization.get("capacity"), dict)
        or set(materialization["capacity"]) != {
            "schema", "source", "available_bytes", "candidate_bytes", "reserve_bytes",
            "required_bytes", "status",
        }
        or materialization["capacity"].get("schema") != "usl-recovery-proof-capacity/v1"
        or materialization["capacity"].get("status") != "passed"
        or any(
            not isinstance(materialization["capacity"].get(key), int)
            or materialization["capacity"].get(key) < 0
            for key in ("available_bytes", "candidate_bytes", "reserve_bytes", "required_bytes")
        )
        or materialization["capacity"].get("required_bytes")
        != materialization["capacity"].get("candidate_bytes") + materialization["capacity"].get("reserve_bytes")
        or materialization["capacity"].get("available_bytes") < materialization["capacity"].get("required_bytes")
        or not isinstance(health, dict) or set(health) != {"checks", "databases", "checked_at", "status"}
        or health.get("databases") != {"odoo": True, "paperless": True}
        or set(health.get("checks", {})) != expected_health_checks
        or any(item is not True for item in health.get("checks", {}).values())
        or not isinstance(smoke, dict) or set(smoke) != {"runtime", "controls", "status"}
        or not isinstance(smoke.get("runtime"), dict)
        or set(smoke["runtime"]) != {"http", "oauth", "signing", "status"}
        or smoke["runtime"].get("http") != {
            "odoo": "passed", "paperless": "passed", "gotenberg": "passed", "tika": "passed",
        }
        or smoke["runtime"].get("signing") != {
            "step_ca": "passed", "cryptographic_transaction": "passed",
            "renderer_mtls": "passed",
        }
        or set(smoke["runtime"].get("oauth", {})) != {
            "readiness", "unauthenticated_boundary", "schema_version", "active_enrollments",
            "refreshed", "cached", "unavailable", "vault_readability",
        }
        or smoke["runtime"]["oauth"].get("readiness") != "passed"
        or smoke["runtime"]["oauth"].get("unauthenticated_boundary") != "passed"
        or smoke["runtime"]["oauth"].get("unavailable") != 0
        or smoke["runtime"]["oauth"].get("vault_readability") not in {"empty", "decrypted"}
        or any(
            not isinstance(smoke["runtime"]["oauth"].get(key), int)
            or smoke["runtime"]["oauth"].get(key) < 0
            for key in ("active_enrollments", "refreshed", "cached")
        )
        or smoke["runtime"]["oauth"].get("refreshed", -1)
        + smoke["runtime"]["oauth"].get("cached", -1)
        != smoke["runtime"]["oauth"].get("active_enrollments")
        or not isinstance(durable, dict)
        or set(durable) != {"odoo", "paperless", "mcp_oauth", "samples", "checked_at", "status"}
        or set(durable.get("mcp_oauth", {})) != {
            "schema_version", "vault_identity_sha256", "recovered_key_material_sha256",
            "vault_key_binding_sha256", "migration", "readability", "status",
        }
        or durable.get("odoo", {}).get("status") != "passed"
        or not isinstance(durable.get("odoo", {}).get("attachment_records"), int)
        or durable.get("odoo", {}).get("attachment_records") < 1
        or durable.get("paperless", {}).get("status") != "passed"
        or not isinstance(durable.get("paperless", {}).get("document_records"), int)
        or durable.get("paperless", {}).get("document_records") < 1
        or not isinstance(durable.get("mcp_oauth", {}).get("schema_version"), int)
        or durable["mcp_oauth"]["schema_version"] < 1
        or set(samples) != sample_roles
        or any(
            not isinstance(sample, dict)
            or set(sample) != {"file_count", "sample_content_sha256", "status"}
            or not isinstance(sample["file_count"], int) or sample["file_count"] < 1
            or sample["status"] != "passed"
            for sample in samples.values()
        )
        or not isinstance(reusable_cache, dict)
        or set(reusable_cache) != {*cache_roles, "status"}
        or any(
            set(reusable_cache[role]) != {
                "file_count", "sample_content_sha256", "capture_identity_sha256", "status",
            }
            for role in cache_roles
        )
    ):
        raise RuntimeError("recovery proof completion receipt nested contract is invalid")
    if (
        receipt["source"] != "production"
        or receipt["status"] != "passed"
        or not isinstance(release, dict)
        or set(release) != {"identity", "manifest_sha256"}
        or not all(re.fullmatch(r"[0-9a-f]{64}", str(value)) for value in release.values())
        or not isinstance(backup, dict)
        or set(backup) != {
            "run_id", "receipt_sha256", "durable_snapshot_id", "cache_snapshot_id",
        }
        or backup["run_id"] != f"proof-{proof_id}"
        or not all(
            re.fullmatch(r"[0-9a-f]{64}", str(backup[key]))
            for key in ("receipt_sha256", "durable_snapshot_id", "cache_snapshot_id")
        )
        or not isinstance(materialization, dict)
        or materialization.get("status") != "materialized"
        or materialization.get("sign_secrets_restored") is not True
        or materialization.get("mcp_secrets_restored") is not True
        or materialization.get("renderer_secrets_restored") is not True
        or materialization.get("paperless_personal_ai_keys_restored") is not True
        or not isinstance(runtime, dict)
        or set(runtime) != {"network", "services", "environment", "quarantine", "status"}
        or runtime["status"] != "passed"
        or runtime["network"] != "internal"
        or set(runtime["services"]) != set(RECOVERY_PROOF_RUNTIME_ROLES)
        or any(
            not isinstance(service, dict)
            or set(service) != {"container_name_sha256", "status"}
            or service["status"] != "ready"
            for service in runtime["services"].values()
        )
        or not isinstance(runtime["environment"], dict)
        or runtime["environment"].get("status") != "passed"
        or set(runtime["environment"].get("environment_sha256", {})) != {
            "database", "odoo", "paperless", "mcp", "dss",
            "better-auth", "credential-encryption-key", "personal-ai",
        }
        or not all(
            re.fullmatch(r"[0-9a-f]{64}", str(item))
            for item in runtime["environment"]["environment_sha256"].values()
        )
        or not isinstance(runtime["quarantine"], dict)
        or set(runtime["quarantine"]) != {
            "candidate_fingerprint", "cron_count", "database_neutralized",
            "fetchmail_count", "status",
        }
        or runtime["quarantine"].get("status") != "passed"
        or runtime["quarantine"].get("database_neutralized") is not True
        or runtime["quarantine"].get("cron_count") != 0
        or runtime["quarantine"].get("fetchmail_count") != 0
        or not isinstance(health, dict) or health.get("status") != "passed"
        or not isinstance(smoke, dict) or smoke.get("status") != "passed"
        or not isinstance(durable, dict) or durable.get("status") != "passed"
        or not isinstance(durable.get("mcp_oauth"), dict)
        or durable["mcp_oauth"].get("migration") != "passed"
        or durable["mcp_oauth"].get("readability") != "passed"
        or durable["mcp_oauth"].get("status") != "passed"
        or not isinstance(reusable_cache, dict) or reusable_cache.get("status") != "reused"
        or any(
            not isinstance(reusable_cache.get(role), dict)
            or reusable_cache[role].get("status") != "passed"
            for role in (
                "paperless_archive", "paperless_thumbnails",
                "paperless_tantivy", "paperless_vectors",
            )
        )
        or not isinstance(cleanup, dict)
        or set(cleanup) != {
            "schema", "containers", "volumes", "networks", "workspaces", "status",
        }
        or cleanup["schema"] != "usl-recovery-proof-cleanup/v1"
        or cleanup["status"] != "clean"
        or not isinstance(ownership, dict)
        or set(ownership) != {"label", "resource_names_sha256"}
        or ownership["label"] != RECOVERY_PROOF_OWNER
        or not isinstance(isolation, dict)
        or isolation != {
            "active_runtime_sha256": isolation.get("active_runtime_sha256"),
            "active_runtime_unchanged": True,
            "gateway_attached": False,
            "host_ports_published": False,
            "external_networks_attached": False,
            "side_effects_neutralized": True,
            "persistent_staging_touched": False,
            "production_secrets_modified": False,
            "production_secrets_sha256": isolation.get("production_secrets_sha256"),
            "runtime_ledger_used_for_restore": False,
            "perimeter_sha256": isolation.get("perimeter_sha256"),
        }
        or not re.fullmatch(r"[0-9a-f]{64}", str(isolation["active_runtime_sha256"]))
        or receipt["max_duration_seconds"] != RECOVERY_PROOF_MAX_SECONDS
        or not isinstance(receipt["duration_seconds"], (int, float))
        or not 0 <= receipt["duration_seconds"] < RECOVERY_PROOF_MAX_SECONDS
    ):
        raise RuntimeError("recovery proof completion receipt is invalid")
    started = _recovery_proof_timestamp(receipt["started_at"], "started_at")
    completed = _recovery_proof_timestamp(receipt["completed_at"], "completed_at")
    nested_times = [
        _recovery_proof_timestamp(health.get("checked_at"), "health.checked_at"),
        _recovery_proof_timestamp(durable.get("checked_at"), "durable_state.checked_at"),
    ]
    if (
        completed < started
        or (completed - started).total_seconds() >= RECOVERY_PROOF_MAX_SECONDS
        or any(not started <= item <= completed for item in nested_times)
    ):
        raise RuntimeError("recovery proof completion duration is invalid")
    return receipt


def _validate_recovery_proof_state(value: object, proof_id: str) -> dict:
    state = _validate_digested_document(
        value,
        schema="usl-disposable-recovery-proof-state/v2",
        proof_id=proof_id,
    )
    if (
        state["source"] != "production"
        or state["phase"] not in {
            "backup-started", "backup-qualified", "resources-created", "materialized",
            "runtime-started", "validated", "finalizing",
        }
        or not re.fullmatch(r"[0-9a-f]{64}", str(state["release_identity"]))
        or not re.fullmatch(r"[0-9a-f]{64}", str(state["release_manifest_sha256"]))
        or not re.fullmatch(r"[0-9a-f]{64}", str(state["runtime_sha256"]))
        or (state["backup"] is not None and not isinstance(state["backup"], dict))
    ):
        raise RuntimeError("recovery proof state is invalid")
    started = _recovery_proof_timestamp(state["started_at"], "state.started_at")
    deadline = _recovery_proof_timestamp(state["deadline_at"], "state.deadline_at")
    updated = _recovery_proof_timestamp(state["updated_at"], "state.updated_at")
    if not started <= updated < deadline or not isinstance(
        state["duration_seconds"], (int, float),
    ) or not 0 <= state["duration_seconds"] < RECOVERY_PROOF_MAX_SECONDS:
        raise RuntimeError("recovery proof state timestamp is invalid")
    return state


def _recovery_proof_capacity(target, runner, tool_image: str, runtime: dict) -> dict:
    docker_root = runner.run(
        ["docker", "info", "--format", "{{.DockerRootDir}}"],
    ).stdout.strip()
    if not docker_root.startswith("/"):
        raise RuntimeError("recovery proof Docker storage root is invalid")
    source, available = _filesystem_capacity(runner, docker_root)
    # Disposable proof volumes all live on Docker's filesystem. Honour the
    # largest configured reserve for that filesystem without adding the same
    # reserve twice when several storage tiers share it.
    reserve = MINIMUM_FREE_BYTES
    for definition in target.value["storage"]["tiers"].values():
        tier_source, tier_available = _filesystem_capacity(runner, definition["path"])
        if tier_source == source:
            reserve = max(reserve, definition["reserve_bytes"])
            available = min(available, tier_available)
    candidate = _measure_candidate_bytes(target, runner, tool_image, runtime)
    candidate_bytes = sum(candidate.values())
    required = candidate_bytes + reserve
    if available < required:
        raise RuntimeError(
            "recovery proof capacity refused on "
            f"{source}: {available / 1024**3:.1f} GiB free, "
            f"{candidate_bytes / 1024**3:.1f} GiB measured cohort, "
            f"{reserve / 1024**3:.1f} GiB reserve",
        )
    return {
        "schema": "usl-recovery-proof-capacity/v1",
        "source": source,
        "available_bytes": available,
        "candidate_bytes": candidate_bytes,
        "reserve_bytes": reserve,
        "required_bytes": required,
        "status": "passed",
    }


def _recovery_proof_root(target, evidence_directory: Path, proof_id: str) -> str:
    if not RECOVERY_PROOF_ID.fullmatch(proof_id):
        raise RuntimeError("recovery proof identity is invalid")
    evidence = str(evidence_directory)
    path = Path(evidence)
    if not path.is_absolute() or ".." in path.parts or path == Path("/"):
        raise RuntimeError("recovery proof evidence directory must be an absolute scoped path")
    protected = [
        Path(target.value["state_directory"]),
        Path(target.value["secrets"]["env_file"]),
        Path(target.value["secrets"]["env_file"]).parent,
        *(Path(item["path"]) for item in target.value["paths"].values()),
    ]
    for protected_path in protected:
        if path == protected_path or path in protected_path.parents or protected_path in path.parents:
            raise RuntimeError(
                "recovery proof evidence directory overlaps environment-owned state",
            )
    for tier in target.value["storage"]["tiers"].values():
        storage_root = Path(tier["path"])
        if path == storage_root or path in storage_root.parents:
            raise RuntimeError("recovery proof evidence directory contains a storage root")
    return str(path / proof_id)


def _prepare_recovery_proof_root(runner, proof_root: str) -> None:
    program = (
        "import os,pathlib,stat,sys;"
        "p=pathlib.Path(sys.argv[1]);"
        "exec(\"for a in [*reversed(p.parents),p]:\\n"
        " if a==pathlib.Path('/') or not a.exists(): continue\\n"
        " s=a.lstat()\\n if stat.S_ISLNK(s.st_mode): raise SystemExit('symlink')\");"
        "p.mkdir(parents=True,exist_ok=True);os.chmod(p,0o700);"
        "s=p.lstat();"
        "assert stat.S_ISDIR(s.st_mode) and stat.S_IMODE(s.st_mode)==0o700 and s.st_uid==os.geteuid()"
    )
    runner.run(["python3", "-c", program, proof_root])


def _recovery_proof_protected_secrets_sha256(target, runner) -> str:
    paths = [
        target.value["secrets"]["env_file"],
        *(
            item["path"] for name, item in sorted(target.value["paths"].items())
            if "secret" in name or name.endswith("_keys")
        ),
    ]
    program = (
        "import hashlib,json,pathlib,stat,sys;h=hashlib.sha256();"
        "exec(\"for root in map(pathlib.Path,sys.argv[1:]):\\n"
        " if not root.exists(): raise SystemExit('missing protected secret')\\n"
        " ps=[root] if root.is_file() else sorted(root.rglob('*'))\\n"
        " for p in ps:\\n  s=p.lstat();h.update(json.dumps([str(p),stat.S_IMODE(s.st_mode),s.st_size],separators=(',',':')).encode())\\n"
        "  h.update(p.read_bytes()) if p.is_file() else None\");print(h.hexdigest())"
    )
    digest = runner.run(["python3", "-c", program, *paths]).stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise RuntimeError("recovery proof protected secret identity is invalid")
    return digest


def _recovery_proof_names(target, proof_id: str) -> dict:
    token = hashlib.sha256(proof_id.encode()).hexdigest()[:16]
    prefix = f"usl-recovery-proof-{token}"
    return {
        "containers": {
            "odoo_db": f"{prefix}-odoo-db",
            "paperless_db": f"{prefix}-paperless-db",
            "materializer": f"{prefix}-materializer",
            **{
                role: f"{prefix}-{role.replace('_', '-')}"
                for role in RECOVERY_PROOF_RUNTIME_ROLES
            },
        },
        "volumes": {
            role: f"{prefix}-{role.replace('_', '-')}"
            for role in target.value["volumes"]
        },
        "network": f"{prefix}-network",
        "materialization_network": f"{prefix}-materialization-egress",
    }


def _recovery_proof_labels(proof_id: str, *, role: str) -> dict[str, str]:
    return {
        "com.unstaticlabs.recovery-proof.owner": RECOVERY_PROOF_OWNER,
        "com.unstaticlabs.recovery-proof.id": proof_id,
        "com.unstaticlabs.recovery-proof.source": "production",
        "com.unstaticlabs.recovery-proof.role": role,
    }


def _docker_labels(runner, resource_type: str, name: str) -> dict[str, str] | None:
    command = ["docker"]
    if resource_type != "container":
        command.append(resource_type)
    command.extend(["inspect", name, "--format", "{{json .Config.Labels}}"])
    if resource_type in {"volume", "network"}:
        command[-1] = "{{json .Labels}}"
    result = runner.run(command, check=False)
    if result.returncode:
        return None
    try:
        labels = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"recovery proof {resource_type} labels are invalid") from error
    if not isinstance(labels, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in labels.items()
    ):
        raise RuntimeError(f"recovery proof {resource_type} labels are invalid")
    return labels


def _require_recovery_proof_owner(
    runner,
    resource_type: str,
    name: str,
    proof_id: str,
    role: str,
) -> bool:
    labels = _docker_labels(runner, resource_type, name)
    if labels is None:
        return False
    expected = _recovery_proof_labels(proof_id, role=role)
    if any(labels.get(key) != value for key, value in expected.items()):
        raise RuntimeError(
            f"refusing foreign {resource_type} at recovery proof perimeter: {name}",
        )
    return True


def _cleanup_recovery_proof_resources(target, runner, proof_id: str, proof_root: str) -> dict:
    names = _recovery_proof_names(target, proof_id)
    removed = {"containers": [], "volumes": [], "networks": [], "workspaces": []}
    for role, name in names["containers"].items():
        if _require_recovery_proof_owner(runner, "container", name, proof_id, role):
            result = runner.run(["docker", "rm", "--force", name], check=False)
            if result.returncode:
                raise RuntimeError(f"recovery proof container cleanup failed: {name}")
            removed["containers"].append(name)
    for role, name in names["volumes"].items():
        if _require_recovery_proof_owner(runner, "volume", name, proof_id, role):
            result = runner.run(["docker", "volume", "rm", name], check=False)
            if result.returncode:
                raise RuntimeError(f"recovery proof volume cleanup failed: {name}")
            removed["volumes"].append(name)
    network = names["network"]
    if _require_recovery_proof_owner(runner, "network", network, proof_id, "private-network"):
        result = runner.run(["docker", "network", "rm", network], check=False)
        if result.returncode:
            raise RuntimeError(f"recovery proof network cleanup failed: {network}")
        removed["networks"].append(network)
    egress = names["materialization_network"]
    if _require_recovery_proof_owner(runner, "network", egress, proof_id, "materialization-egress"):
        result = runner.run(["docker", "network", "rm", egress], check=False)
        if result.returncode:
            raise RuntimeError(f"recovery proof network cleanup failed: {egress}")
        removed["networks"].append(egress)
    generation = f"gproof-{hashlib.sha256(proof_id.encode()).hexdigest()[:16]}"
    workspace = f"{proof_root}/generations/{generation}"
    if not workspace.startswith(proof_root.rstrip("/") + "/generations/gproof-"):
        raise RuntimeError("recovery proof workspace escaped its evidence root")
    if runner.run(["test", "-e", workspace], check=False).returncode == 0:
        if runner.run(["test", "-L", workspace], check=False).returncode == 0:
            raise RuntimeError("recovery proof workspace is a symlink")
        runner.run(["rm", "-rf", "--", workspace])
        removed["workspaces"].append(workspace)
    label = f"com.unstaticlabs.recovery-proof.id={proof_id}"
    owner_label = f"com.unstaticlabs.recovery-proof.owner={RECOVERY_PROOF_OWNER}"
    survivors = {}
    for resource_type, command in {
        "containers": ["docker", "ps", "--all", "--filter", f"label={owner_label}", "--filter", f"label={label}", "--format", "{{.Names}}"],
        "volumes": ["docker", "volume", "ls", "--filter", f"label={owner_label}", "--filter", f"label={label}", "--format", "{{.Name}}"],
        "networks": ["docker", "network", "ls", "--filter", f"label={owner_label}", "--filter", f"label={label}", "--format", "{{.Name}}"],
    }.items():
        names_left = [item for item in runner.run(command).stdout.splitlines() if item]
        if names_left:
            survivors[resource_type] = names_left
    if survivors:
        raise RuntimeError("recovery proof owned resources survived cleanup")
    return {
        "schema": "usl-recovery-proof-cleanup/v1",
        **removed,
        "status": "clean",
    }


def _create_recovery_proof_resources(target, runner, proof_id: str) -> dict:
    names = _recovery_proof_names(target, proof_id)
    created: list[tuple[str, str, str]] = []
    try:
        for role, name in names["volumes"].items():
            if _docker_labels(runner, "volume", name) is not None:
                raise RuntimeError(f"recovery proof volume already exists: {name}")
            command = ["docker", "volume", "create"]
            for key, value in _recovery_proof_labels(proof_id, role=role).items():
                command.extend(["--label", f"{key}={value}"])
            command.append(name)
            runner.run(command)
            created.append(("volume", role, name))
        network = names["network"]
        if _docker_labels(runner, "network", network) is not None:
            raise RuntimeError(f"recovery proof network already exists: {network}")
        command = ["docker", "network", "create"]
        for key, value in _recovery_proof_labels(
            proof_id, role="private-network",
        ).items():
            command.extend(["--label", f"{key}={value}"])
        command.extend(["--internal", network])
        runner.run(command)
        created.append(("network", "private-network", network))
    except Exception:
        for resource_type, _role, name in reversed(created):
            command = ["docker"]
            command.append(resource_type)
            command.extend(["rm", name])
            runner.run(command, check=False)
        raise
    return names


def _create_recovery_proof_materialization_network(runner, proof_id: str, names: dict) -> str:
    network = names["materialization_network"]
    if _docker_labels(runner, "network", network) is not None:
        raise RuntimeError(f"recovery proof materialization network already exists: {network}")
    command = ["docker", "network", "create"]
    for key, value in _recovery_proof_labels(proof_id, role="materialization-egress").items():
        command.extend(["--label", f"{key}={value}"])
    command.append(network)
    runner.run(command)
    return network


def _start_recovery_proof_database(
    target,
    runner,
    proof_id: str,
    names: dict,
    images: dict[str, str],
    database_key: str,
    runtime_env: str,
) -> str:
    role = f"{database_key}_db"
    database = target.value["databases"][database_key]
    service_role = "odoo_db" if database_key == "odoo" else "paperless_db"
    alias = database["service"]
    command = [
        "docker", "run", "--detach", "--name", names["containers"][role],
        "--log-driver", "none",
        "--security-opt", "no-new-privileges:true",
    ]
    for key, value in _recovery_proof_labels(proof_id, role=role).items():
        command.extend(["--label", f"{key}={value}"])
    command.extend([
        "--network", names["network"], "--network-alias", alias,
        "--env-file", "/dev/stdin",
        "--volume", f"{names['volumes'][database_key + '_postgres']}:/var/lib/postgresql/data",
        *_generation_database_entrypoint(database_key, database, images[target.value["services"][service_role]]),
    ])
    _start_database_with_password(runner, runtime_env, database["password_key"], command)
    return _ready_generation_database(runner, names["containers"][role], database["user"])


def _recovery_proof_runtime_config(runner, identity: dict) -> dict:
    try:
        rendered = json.loads(
            runner.run(compose_command(identity, ["config", "--format", "json"])).stdout,
        )
    except json.JSONDecodeError as error:
        raise RuntimeError("recovery proof Compose configuration is invalid") from error
    if not isinstance(rendered.get("services"), dict):
        raise RuntimeError("recovery proof Compose service configuration is invalid")
    return rendered


def _recovery_proof_environment(
    target,
    runner,
    proof_root: str,
    rendered: dict,
    mcp_secrets_sha256: str,
    paperless_keys_sha256: str,
) -> tuple[dict[str, str], dict]:
    """Write least-privilege, disposable service environments outside the receipt tree."""
    proof_id = proof_root.rstrip("/").rsplit("/", 1)[-1]
    workspace = f"{proof_root}/generations/gproof-{hashlib.sha256(proof_id.encode()).hexdigest()[:16]}"
    services = rendered["services"]
    selected: dict[str, dict[str, str]] = {}
    allow = {
        "database": {"ODOO_DB_PASSWORD", "PAPERLESS_DBPASS"},
        "odoo": {
            "ODOO_ADMIN_PASSWORD", "ODOO_DB_PASSWORD", "ODOO_ADDONS_PATH",
            "USL_USER_DOCS_PATH", "USL_RELEASE_COMMIT",
        },
        "paperless": {
            "PAPERLESS_DBPASS", "PAPERLESS_SECRET_KEY", "PAPERLESS_TIME_ZONE",
            "PAPERLESS_OCR_LANGUAGE", "PAPERLESS_APPS", "USL_PERSONAL_AI_MASTER_KEYS_PATH",
        },
        "mcp": {
            "MCP_TARGET_CONCURRENCY", "MCP_MAX_REQUEST_BYTES", "MCP_MAX_RESPONSE_BYTES",
        },
        "dss": {
            key for key in services[target.value["services"]["sign"]].get("environment", {})
            if key.endswith("_PASSWORD")
        },
    }
    database_environment = services[target.value["services"]["odoo"]].get("environment", {})
    paperless_environment = services[target.value["services"]["paperless"]].get("environment", {})
    database_environment = {**database_environment, **paperless_environment}
    selected["database"] = {
        key: str(value) for key, value in database_environment.items() if key in allow["database"]
    }
    paperless_dbpass = paperless_environment.get("PAPERLESS_DBPASS")
    if not paperless_dbpass:
        raise RuntimeError("recovery proof Paperless database password is missing")
    selected["database"]["PAPERLESS_DB_PASSWORD"] = str(paperless_dbpass)
    selected["odoo"] = {
        key: str(value)
        for key, value in services[target.value["services"]["odoo"]].get("environment", {}).items()
        if key in allow["odoo"]
        or (key.startswith("USL_SIGN_") and not key.endswith("PASSWORD"))
        or key.startswith("USL_DOCUMENT_RENDERER_")
    }
    selected["odoo"].update({
        "ODOO_DB_HOST": target.value["databases"]["odoo"]["service"],
        "ODOO_DB_PORT": "5432",
        "ODOO_DB_USER": target.value["databases"]["odoo"]["user"],
        "ODOO_DB_NAME": target.value["databases"]["odoo"]["name"],
        "ODOO_DB_FILTER": f"^{target.value['databases']['odoo']['name']}$",
        "ODOO_HTTP_INTERFACE": "0.0.0.0",
        "ODOO_LIST_DB": "False",
        "ODOO_PROXY_MODE": "False",
        "ODOO_WORKERS": "0",
        "ODOO_MAX_CRON_THREADS": "0",
        "ODOO_SMTP_SERVER": "127.0.0.1",
        "ODOO_SMTP_PORT": "1",
        "ODOO_SMTP_USER": "",
        "ODOO_SMTP_PASSWORD": "",
        "ODOO_QUEUE_JOB_CHANNELS": "root:0",
        "USL_DEPLOYMENT_ENV": "recovery-proof",
        "USL_EINVOICE_LIVE_ENABLED": "0",
        "USL_EREPORTING_LIVE_ENABLED": "0",
        "USL_POCKET_ID_ENABLED": "0",
        "USL_SIGN_ADDONS_PATH": "/opt/odoo/custom-addons",
        "PAPERLESS_INTERNAL_URL": "http://paperless-webserver:8000",
    })
    selected["paperless"] = {
        key: str(value)
        for key, value in paperless_environment.items()
        if key in allow["paperless"] or key.startswith("PAPERLESS_")
    }
    gotenberg_api_major = paperless_environment.get("USL_PAPERLESS_GOTENBERG_API_MAJOR")
    if gotenberg_api_major in (None, ""):
        renderer = services.get(target.value["services"].get("paperless_gotenberg"), {})
        renderer_image = renderer.get("image")
        image_hint = paperless_environment.get("USL_PAPERLESS_GOTENBERG_IMAGE")
        # Standalone Compose shares one pin between the client and renderer.
        # Copy only its API major, and only if the recovered renderer uses that same pin.
        if isinstance(renderer_image, str) and renderer_image == image_hint:
            renderer_name = renderer_image.partition("@")[0].rsplit("/", 1)[-1]
            tag = renderer_name.partition(":")[2]
            major = re.match(r"^(8|9)(?:[.-]|$)", tag)
            if major:
                gotenberg_api_major = major[1]
    if gotenberg_api_major in ("8", "9"):
        selected["paperless"]["USL_PAPERLESS_GOTENBERG_API_MAJOR"] = gotenberg_api_major
    tika_client_path = paperless_environment.get("PYTHONPATH")
    if tika_client_path == "/opt/usl/tika-client-v4":
        selected["paperless"]["PYTHONPATH"] = tika_client_path
    selected["paperless"].update({
        "PAPERLESS_REDIS": "redis://paperless-broker:6379",
        "PAPERLESS_DBHOST": target.value["databases"]["paperless"]["service"],
        "PAPERLESS_DBNAME": target.value["databases"]["paperless"]["name"],
        "PAPERLESS_DBUSER": target.value["databases"]["paperless"]["user"],
        "PAPERLESS_URL": "http://paperless-webserver:8000",
        "PAPERLESS_PUBLIC_URL": "http://paperless-webserver:8000",
        "PAPERLESS_PUBLIC_BASE_URL": "http://paperless-webserver:8000",
        "PAPERLESS_ALLOWED_HOSTS": "paperless-webserver",
        "PAPERLESS_CORS_ALLOWED_HOSTS": "http://paperless-webserver:8000",
        "PAPERLESS_CSRF_TRUSTED_ORIGINS": "http://paperless-webserver:8000",
        "PAPERLESS_AI_ENABLED": "false",
        "PAPERLESS_AI_LLM_EMBEDDING_ENDPOINT": "http://127.0.0.1:1",
        "PAPERLESS_USL_DEFER_SEMANTIC_INDEX": "true",
        "PAPERLESS_OIDC_ENABLED": "0",
        "PAPERLESS_DISABLE_REGULAR_LOGIN": "false",
        "PAPERLESS_APPS": "paperless_personal_ai",
        "PAPERLESS_EMAIL_TASK_CRON": "disable",
        "PAPERLESS_TRAIN_TASK_CRON": "disable",
        "PAPERLESS_SANITY_TASK_CRON": "disable",
        "PAPERLESS_EMPTY_TRASH_TASK_CRON": "disable",
        "PAPERLESS_WORKFLOW_SCHEDULED_TASK_CRON": "disable",
        "PAPERLESS_SHARE_LINK_BUNDLE_CLEANUP_CRON": "disable",
        "PAPERLESS_LLM_INDEX_TASK_CRON": "disable",
    })
    selected["mcp"] = {
        key: str(value)
        for key, value in services[target.value["services"]["mcp"]].get("environment", {}).items()
        if key in allow["mcp"]
    }
    selected["mcp"].update({
        "MCP_HOST": "0.0.0.0", "MCP_PORT": "3000",
        "MCP_PUBLIC_ORIGIN": target.value["endpoints"]["mcp"],
        "MCP_ALLOWED_HOSTS": "odoo-mcp", "MCP_HEALTHCHECK_HOST": "odoo-mcp",
        "MCP_ALLOWED_ORIGINS": target.value["endpoints"]["mcp"],
        "MCP_ALLOW_LOCAL_HTTP_ODOO": "false",
        "ODOO_PUBLIC_ORIGIN": target.value["endpoints"]["odoo"],
        "ODOO_INTERNAL_ORIGIN": "http://odoo:8069",
        "ODOO_DATABASE": target.value["databases"]["odoo"]["name"],
        "MCP_OAUTH_ENABLED": "true", "MCP_OAUTH_DATABASE": "/data/oauth.sqlite",
        "BETTER_AUTH_SECRET_FILE": "/run/secrets/better-auth.secret",
        "MCP_CREDENTIAL_ENCRYPTION_KEY_FILE": "/run/secrets/credential-encryption-key.secret",
        "MCP_OAUTH_TRUSTED_ORIGINS": target.value["endpoints"]["mcp"],
    })
    selected["dss"] = {
        key: str(value)
        for key, value in services[target.value["services"]["sign"]].get("environment", {}).items()
        if key in allow["dss"] or (key.startswith("USL_DSS_") and not key.endswith("_URL"))
    }
    selected["dss"].update({
        "USL_DSS_PORT": "8443", "USL_DSS_LOTL_URL": "", "USL_DSS_OJ_URL": "",
        "USL_DSS_TSA_URL": "", "USL_DSS_PLATFORM_KEYSTORE": "/run/usl-sign-dss/platform.p12",
        "USL_DSS_MANIFEST_KEYSTORE": "/run/usl-sign-dss/manifest.p12",
        "USL_DSS_TLS_KEYSTORE": "/run/usl-sign-dss/server.p12",
        "USL_DSS_CLIENT_TRUSTSTORE": "/run/usl-sign-dss/client-trust.p12",
        "USL_DSS_LOCAL_TRUSTSTORE": "/run/usl-sign-dss/local-trust.p12",
    })
    paths: dict[str, str] = {}
    digests: dict[str, str] = {}
    for role, environment in selected.items():
        if any("\n" in key or "\n" in value for key, value in environment.items()):
            raise RuntimeError("recovery proof environment contains a newline")
        text = "".join(f"{key}={environment[key]}\n" for key in sorted(environment))
        path = f"{workspace}/{role}.env"
        _write_remote(target, runner, path, text)
        paths[role] = path
        digests[role] = hashlib.sha256(text.encode()).hexdigest()
    if not re.fullmatch(r"[0-9a-f]{64}", str(mcp_secrets_sha256)):
        raise RuntimeError("recovery proof MCP secret identity is invalid")
    paths["better-auth"] = f"{workspace}/mcp-secrets/better-auth.secret"
    paths["credential-encryption-key"] = (
        f"{workspace}/mcp-secrets/credential-encryption-key.secret"
    )
    digests["better-auth"] = mcp_secrets_sha256
    digests["credential-encryption-key"] = mcp_secrets_sha256
    if not re.fullmatch(r"[0-9a-f]{64}", str(paperless_keys_sha256)):
        raise RuntimeError("recovery proof Paperless keyring identity is invalid")
    paths["personal-ai"] = f"{workspace}/paperless-secrets/personal-ai-keys.json"
    digests["personal-ai"] = paperless_keys_sha256
    return paths, {"environment_sha256": digests, "status": "passed"}


def _recovery_proof_query(target, runner, container: str, database_key: str, query: str) -> dict:
    database = target.value["databases"][database_key]
    result = runner.run([
        "docker", "exec", container, "psql", "--username", database["user"],
        "--dbname", database["name"], "--tuples-only", "--no-align",
        "--command", query,
    ])
    try:
        value = json.loads(result.stdout.strip())
    except json.JSONDecodeError as error:
        raise RuntimeError(f"recovery proof {database_key} control query is invalid") from error
    if not isinstance(value, dict):
        raise RuntimeError(f"recovery proof {database_key} control query is invalid")
    return value


def _run_recovery_proof_container(
    runner,
    proof_id: str,
    names: dict,
    role: str,
    image: str,
    *,
    alias: str,
    arguments: list[str] | None = None,
    env_file: str | list[str] | None = None,
    environment: dict[str, str] | None = None,
    volumes: list[str] | None = None,
    cap_add: list[str] | None = None,
) -> str:
    command = [
        "docker", "run", "--detach", "--name", names["containers"][role],
        "--log-driver", "none",
        "--security-opt", "no-new-privileges:true",
    ]
    for key, value in _recovery_proof_labels(proof_id, role=role).items():
        command.extend(["--label", f"{key}={value}"])
    command.extend(["--network", names["network"], "--network-alias", alias])
    if env_file:
        for path in [env_file] if isinstance(env_file, str) else env_file:
            command.extend(["--env-file", path])
    for key, value in sorted((environment or {}).items()):
        command.extend(["--env", f"{key}={value}"])
    for volume in volumes or []:
        command.extend(["--volume", volume])
    for capability in cap_add or []:
        command.extend(["--cap-add", capability])
    command.append(image)
    command.extend(arguments or [])
    runner.run(command)
    return names["containers"][role]


def _start_recovery_proof_runtime(
    target,
    runner,
    proof_id: str,
    proof_root: str,
    names: dict,
    release: dict,
    images: dict[str, str],
    env: dict[str, str],
) -> dict:
    """Start only restored services on the proof's Docker-internal network."""
    mcp_image = _independent_mcp_image(target, images)
    generation = f"gproof-{hashlib.sha256(proof_id.encode()).hexdigest()[:16]}"
    secrets = f"{proof_root}/generations/{generation}/sign-secrets"
    renderer_secrets = f"{proof_root}/generations/{generation}/renderer-secrets"
    volumes = names["volumes"]
    _prepare_generation_volume_ownership(runner, release, volumes)
    started: dict[str, str] = {}
    started["paperless_broker"] = _run_recovery_proof_container(
        runner, proof_id, names, "paperless_broker",
        images[target.value["services"]["paperless_broker"]], alias="paperless-broker",
        arguments=["valkey-server", "--save", "", "--appendonly", "no"],
    )
    started["paperless_gotenberg"] = _run_recovery_proof_container(
        runner, proof_id, names, "paperless_gotenberg",
        images[target.value["services"]["paperless_gotenberg"]], alias="paperless-gotenberg",
        arguments=["gotenberg", "--chromium-disable-javascript=true"],
    )
    started["paperless_tika"] = _run_recovery_proof_container(
        runner, proof_id, names, "paperless_tika",
        images[target.value["services"]["paperless_tika"]], alias="paperless-tika",
    )
    started["sign_ca"] = _run_recovery_proof_container(
        runner, proof_id, names, "sign_ca", images[target.value["services"]["sign_ca"]],
        alias="usl-sign-step-ca",
        arguments=[
            "step-ca", "/home/step/config/ca.json", "--password-file", "/home/step/password",
        ],
        volumes=[f"{secrets}/step-ca:/home/step"],
        cap_add=["NET_BIND_SERVICE"],
    )
    started["sign"] = _run_recovery_proof_container(
        runner, proof_id, names, "sign", release["components"]["sign-dss"]["digest_reference"],
        alias="usl-sign-dss", env_file=[f"{secrets}/dss.env", env["dss"]],
        environment={
            "USL_DSS_PORT": "8443", "USL_DSS_LOTL_URL": "", "USL_DSS_OJ_URL": "",
            "USL_DSS_TSA_URL": "",
        },
        volumes=[f"{secrets}/dss:/run/usl-sign-dss:ro"],
    )
    started["renderer"] = _run_recovery_proof_container(
        runner, proof_id, names, "renderer", release["renderer"]["image"],
        alias="usl-document-renderer",
        environment={
            "USL_RENDERER_TLS_CERT": "/run/renderer/server.crt",
            "USL_RENDERER_TLS_KEY": "/run/renderer/server.key",
            "USL_RENDERER_TLS_CLIENT_CA": "/run/renderer/client-ca.crt",
            "USL_RENDER_CONCURRENCY": "1", "USL_RENDER_TIMEOUT_SECONDS": "30",
        },
        volumes=[
            f"{renderer_secrets}/renderer.crt:/run/renderer/server.crt:ro",
            f"{renderer_secrets}/renderer.key:/run/renderer/server.key:ro",
            f"{renderer_secrets}/ca.crt:/run/renderer/client-ca.crt:ro",
        ],
    )
    started["odoo"] = _run_recovery_proof_container(
        runner, proof_id, names, "odoo", release["components"]["distribution"]["digest_reference"],
        alias="odoo", env_file=[f"{secrets}/odoo.env", env["odoo"]],
        volumes=[
            f"{volumes['odoo_filestore']}:/var/lib/odoo",
            f"{secrets}/odoo:/run/usl-sign:ro",
            f"{renderer_secrets}/ca.crt:/run/secrets/document-renderer/ca.crt:ro",
            f"{renderer_secrets}/odoo.crt:/run/secrets/document-renderer/odoo.crt:ro",
            f"{renderer_secrets}/odoo.key:/run/secrets/document-renderer/odoo.key:ro",
        ],
    )
    started["paperless"] = _run_recovery_proof_container(
        runner, proof_id, names, "paperless", release["components"]["paperless"]["digest_reference"],
        alias="paperless-webserver", env_file=env["paperless"],
        volumes=[
            f"{volumes['paperless_data']}:/usr/src/paperless/data",
            f"{volumes['paperless_media']}:/usr/src/paperless/media",
            f"{volumes['paperless_export']}:/usr/src/paperless/export",
            f"{volumes['paperless_consume']}:/usr/src/paperless/consume",
            f"{volumes['paperless_trash']}:/usr/src/paperless/trash",
            f"{env['personal-ai']}:/run/secrets/usl_personal_ai_master_keys:ro",
        ],
    )
    mcp_common = {
        "alias": "odoo-mcp", "env_file": env["mcp"],
        "volumes": [
            f"{volumes['mcp_oauth']}:/data",
            f"{env['better-auth']}:/run/secrets/better-auth.secret:ro",
            f"{env['credential-encryption-key']}:/run/secrets/credential-encryption-key.secret:ro",
        ],
    }
    runner.run([
        "docker", "run", "--rm", "--network", names["network"],
        "--env-file", env["mcp"],
        "--volume", f"{volumes['mcp_oauth']}:/data",
        "--volume", f"{env['better-auth']}:/run/secrets/better-auth.secret:ro",
        "--volume", f"{env['credential-encryption-key']}:/run/secrets/credential-encryption-key.secret:ro",
        mcp_image, "node", "dist/auth/cli.js", "migrate",
    ])
    started["mcp"] = _run_recovery_proof_container(
        runner, proof_id, names, "mcp", mcp_image, **mcp_common,
    )
    if set(started) != set(RECOVERY_PROOF_RUNTIME_ROLES):
        raise RuntimeError("recovery proof runtime service perimeter differs")
    return {
        "network": "internal",
        "services": {
            role: {
                "container_name_sha256": hashlib.sha256(name.encode()).hexdigest(),
                "status": "ready",
            }
            for role, name in started.items()
        },
        "status": "passed",
    }


class RecoveryProofServiceExited(RuntimeError):
    """A disposable service stopped and cannot become ready without repair."""


def _recovery_proof_runtime_health_once(target, runner, names: dict, release: dict) -> tuple[dict, dict]:
    checks: dict[str, bool] = {}
    for role in RECOVERY_PROOF_RUNTIME_ROLES:
        state = runner.run([
            "docker", "inspect", names["containers"][role],
            "--format", "{{.State.Status}}",
        ], check=False)
        status = state.stdout.strip()
        if state.returncode == 0 and status in {"exited", "dead"}:
            raise RecoveryProofServiceExited(f"recovery proof service {role} stopped: {status}")
        checks[f"{role}_running"] = state.returncode == 0 and status == "running"
    commands = {
        "odoo_http": [
            "python", "-c",
            "import urllib.request;"
            "urllib.request.urlopen('http://odoo:8069/web/health?db_server_status=1',"
            "timeout=10).read()",
        ],
        "paperless_http": [
            "python", "-c",
            "import urllib.request;urllib.request.urlopen('http://paperless-webserver:8000/api/',timeout=10).read()",
        ],
        "gotenberg_http": [
            "python", "-c",
            "import urllib.request;urllib.request.urlopen('http://paperless-gotenberg:3000/health',timeout=10).read()",
        ],
        "tika_http": [
            "python", "-c",
            "import urllib.request;urllib.request.urlopen('http://paperless-tika:9998/version',timeout=10).read()",
        ],
    }
    for name, command in commands.items():
        result = runner.run([
            "docker", "run", "--rm", "--network", names["network"], "--entrypoint",
            command[0], release["components"]["distribution"]["digest_reference"], *command[1:],
        ], check=False)
        checks[name] = result.returncode == 0
    checks["paperless_redis"] = runner.run([
        "docker", "exec", names["containers"]["paperless_broker"], "redis-cli", "ping",
    ], check=False).stdout.strip() == "PONG"
    mcp_ready = runner.run([
        "docker", "exec", names["containers"]["mcp"], "node", "-e",
        "require('http').get({host:'127.0.0.1',port:3000,path:'/readyz',"
        "headers:{host:'odoo-mcp'}},r=>{let b='';r.on('data',c=>b+=c);"
        "r.on('end',()=>{if(r.statusCode!==200)process.exit(1);process.stdout.write(b)})})"
        ".on('error',()=>process.exit(1))",
    ], check=False)
    try:
        mcp_readiness = _validate_mcp_readiness(
            json.loads(mcp_ready.stdout), require_oauth=True,
        )
    except (json.JSONDecodeError, RuntimeError):
        mcp_readiness = None
    checks["mcp_ready"] = mcp_ready.returncode == 0 and mcp_readiness is not None
    checks["mcp_unauthenticated_boundary"] = runner.run([
        "docker", "exec", names["containers"]["mcp"], "node", "-e",
        "require('http').get({host:'127.0.0.1',port:3000,path:'/mcp',"
        "headers:{host:'odoo-mcp'}},r=>process.exit(r.statusCode===401?0:1))"
        ".on('error',()=>process.exit(1))",
    ], check=False).returncode == 0
    active_vault = runner.run([
        "docker", "exec", names["containers"]["mcp"], "node", "-e",
        "const D=require('better-sqlite3');const d=new D('/data/oauth.sqlite',{readonly:true});"
        "const n=d.prepare('SELECT count(*) n FROM odoo_enrollment WHERE grant_expires_at > ?')"
        ".get(Math.floor(Date.now()/1000)).n;process.stdout.write(String(n))",
    ], check=False)
    prepared_vault = runner.run([
        "docker", "exec", names["containers"]["mcp"], "node", "dist/auth/cli.js", "prepare",
    ], check=False)
    match = re.fullmatch(
        r"OAuth schema is current; access snapshots: ([0-9]+) refreshed, "
        r"([0-9]+) cached, ([0-9]+) unavailable\.\n?",
        prepared_vault.stdout,
    )
    try:
        active_count = int(active_vault.stdout.strip())
        refreshed, cached, unavailable = (int(item) for item in match.groups()) if match else (-1, -1, -1)
    except ValueError:
        active_count, refreshed, cached, unavailable = -1, -1, -1, -1
    checks["mcp_vault_decrypt"] = (
        active_vault.returncode == 0 and prepared_vault.returncode == 0
        and active_count >= 0 and unavailable == 0 and refreshed + cached == active_count
    )
    checks["step_ca"] = runner.run([
        "docker", "exec", names["containers"]["sign_ca"], "step", "ca", "health",
        "--ca-url", "https://localhost:9000", "--root", "/home/step/certs/root_ca.crt",
    ], check=False).returncode == 0
    renderer = runner.run([
        "docker", "exec", names["containers"]["odoo"], "python", "-c",
        "import requests;u='https://usl-document-renderer:8443/health';"
        "r=requests.get(u,cert=('/run/secrets/document-renderer/odoo.crt','/run/secrets/document-renderer/odoo.key'),"
        "verify='/run/secrets/document-renderer/ca.crt',timeout=15);r.raise_for_status();"
        "v=r.json();assert v.get('status')=='ok' and v.get('template_revision')==__import__('sys').argv[1]",
        release["renderer"]["commit"],
    ], check=False)
    checks["renderer_mtls_health"] = renderer.returncode == 0
    if not all(checks.values()):
        raise RuntimeError(
            "recovery proof runtime health failed: "
            + ", ".join(name for name, passed in checks.items() if not passed),
        )
    sign_transaction = runner.run(
        ["docker", "exec", "--interactive", names["containers"]["odoo"], "python", "-"],
        check=False,
        input_text=(ROOT / "scripts/sign-services-smoke.py").read_text(encoding="utf-8"),
    )
    checks["sign_cryptographic_transaction"] = (
        sign_transaction.returncode == 0
        and "alteration checks passed" in sign_transaction.stdout
    )
    if not all(checks.values()):
        raise RuntimeError(
            "recovery proof runtime health failed: "
            + ", ".join(name for name, passed in checks.items() if not passed),
        )
    health = {"checks": checks, "checked_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"), "status": "passed"}
    smoke = {
        "http": {
            "odoo": "passed", "paperless": "passed",
            "gotenberg": "passed", "tika": "passed",
        },
        "oauth": {
            "readiness": "passed", "unauthenticated_boundary": "passed",
            "schema_version": mcp_readiness["oauth"]["schema_version"],
            "active_enrollments": active_count, "refreshed": refreshed, "cached": cached,
            "unavailable": unavailable,
            "vault_readability": "empty" if active_count == 0 else "decrypted",
        },
        "signing": {
            "step_ca": "passed", "cryptographic_transaction": "passed",
            "renderer_mtls": "passed",
        },
        "status": "passed",
    }
    return health, smoke


def _recovery_proof_runtime_health(
    target,
    runner,
    names: dict,
    release: dict,
    *,
    started: float,
    deadline_at: str,
) -> tuple[dict, dict]:
    last_error: RuntimeError | None = None
    for attempt in range(60):
        _require_recovery_proof_deadline(started, deadline_at)
        try:
            return _recovery_proof_runtime_health_once(target, runner, names, release)
        except RecoveryProofServiceExited:
            raise
        except RuntimeError as error:
            last_error = error
            if attempt < 59:
                time.sleep(5)
    raise RuntimeError(f"recovery proof runtime did not become ready: {last_error}") from last_error


def _validate_recovered_services(
    target, runner, names: dict, release: dict, backup: dict, proof_root: str,
    images: dict, source_failures: dict, *, started: float, deadline_at: str,
) -> tuple[dict, dict, dict, dict]:
    """Finish service journeys before attesting that source failures stayed exact."""
    health, smoke = _recovery_proof_runtime_health(
        target, runner, names, release, started=started, deadline_at=deadline_at,
    )
    durable, cache = _recovery_proof_durable_state(
        target, runner, names, release, backup, proof_root, images,
    )
    try:
        baseline = validate_workflow_failures(source_failures)
        final_failures = validate_workflow_failures(_recovery_proof_query(
            target, runner, names["containers"]["odoo_db"], "odoo", workflow_failure_sql(),
        ))
    except ControlManifestError as error:
        raise RuntimeError(str(error)) from error
    if baseline != final_failures:
        raise RuntimeError("recovery service journeys changed failed-work identity, state or error evidence")
    return health, smoke, durable, cache


def _recovery_proof_isolation(runner, names: dict) -> str:
    network = runner.run([
        "docker", "network", "inspect", names["network"],
        "--format", "{{json .Internal}}",
    ])
    try:
        internal = json.loads(network.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError("recovery proof network isolation evidence is invalid") from error
    perimeter: dict[str, dict] = {}
    for role, name in names["containers"].items():
        if role == "materializer":
            if _docker_labels(runner, "container", name) is not None:
                raise RuntimeError("recovery proof materializer survived into runtime phase")
            continue
        result = runner.run([
            "docker", "inspect", name, "--format",
            "{{json .HostConfig.PortBindings}}|{{json .NetworkSettings.Networks}}",
        ])
        try:
            raw_ports, raw_networks = result.stdout.strip().split("|", 1)
            ports = json.loads(raw_ports)
            networks = json.loads(raw_networks)
        except (ValueError, json.JSONDecodeError) as error:
            raise RuntimeError("recovery proof container isolation evidence is invalid") from error
        if ports not in (None, {}) or not isinstance(networks, dict) or set(networks) != {names["network"]}:
            raise RuntimeError(f"recovery proof container escaped its private perimeter: {role}")
        perimeter[role] = {"networks": sorted(networks), "ports": {}}
    if internal is not True:
        raise RuntimeError("recovery proof network is not Docker-internal")
    return hashlib.sha256(json.dumps(
        {"internal": internal, "containers": perimeter},
        sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()


RECOVERY_FILE_SAMPLE_SCRIPT = """
import hashlib
import sys
from pathlib import Path

root = Path(sys.argv[2]).resolve(strict=True)
path = Path(sys.argv[1]).resolve(strict=True)
path.relative_to(root)
files = [path] if path.is_file() else sorted(p for p in path.rglob('*') if p.is_file())
if not files:
    raise ValueError('no readable sample files')
for candidate in files:
    candidate.resolve(strict=True).relative_to(root)
digest = hashlib.sha256()
with files[0].open('rb') as stream:
    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
        digest.update(chunk)
print(f'{len(files)}:{digest.hexdigest()}')
"""


def _recovery_proof_durable_state(
    target, runner, names: dict, release: dict, backup: dict, proof_root: str,
    images: dict[str, str],
) -> tuple[dict, dict]:
    odoo = _recovery_proof_query(
        target, runner, names["containers"]["odoo_db"], "odoo",
        """
        SELECT json_build_object(
            'records', (SELECT count(*) FROM ir_attachment WHERE store_fname IS NOT NULL),
            'sample', COALESCE((SELECT min(store_fname) FROM ir_attachment WHERE store_fname IS NOT NULL), '')
        )::text
        """,
    )
    paperless = _recovery_proof_query(
        target, runner, names["containers"]["paperless_db"], "paperless",
        "SELECT json_build_object('documents', (SELECT count(*) FROM documents_document))::text",
    )
    sample = str(odoo.get("sample", ""))
    if sample and (Path(sample).is_absolute() or ".." in Path(sample).parts or "\0" in sample):
        raise RuntimeError("recovery proof Odoo filestore sample path is unsafe")
    file_checks = {
        "odoo_filestore": (
            f"/sample/filestore/{target.value['databases']['odoo']['name']}/{sample}"
            if sample else "/sample/filestore"
        ),
        "paperless_media": "/sample/documents/originals",
        "paperless_archive": "/sample/documents/archive",
        "paperless_thumbnails": "/sample/documents/thumbnails",
        "paperless_tantivy": "/sample/index",
        "paperless_vectors": "/sample/llm_index",
    }
    volume_for = {
        "odoo_filestore": names["volumes"]["odoo_filestore"],
        "paperless_media": names["volumes"]["paperless_media"],
        "paperless_archive": names["volumes"]["paperless_media"],
        "paperless_thumbnails": names["volumes"]["paperless_media"],
        "paperless_tantivy": names["volumes"]["paperless_data"],
        "paperless_vectors": names["volumes"]["paperless_data"],
    }
    samples: dict[str, dict] = {}
    for role, path in file_checks.items():
        result = runner.run([
            "docker", "run", "--rm", "--network", "none",
            "--volume", f"{volume_for[role]}:/sample:ro", "--entrypoint", "python",
            release["components"]["paperless"]["digest_reference"], "-c",
            RECOVERY_FILE_SAMPLE_SCRIPT, path,
            f"/sample/filestore/{target.value['databases']['odoo']['name']}"
            if role == "odoo_filestore" and sample else "/sample",
        ], check=False)
        if result.returncode:
            raise RuntimeError(f"recovery proof durable sample is missing: {role}")
        try:
            count_text, digest = result.stdout.strip().split(":", 1)
            count = int(count_text)
        except (ValueError, TypeError) as error:
            raise RuntimeError(f"recovery proof durable sample count is invalid: {role}") from error
        if count < 1:
            raise RuntimeError(f"recovery proof durable sample is empty: {role}")
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise RuntimeError(f"recovery proof durable sample digest is invalid: {role}")
        samples[role] = {"file_count": count, "sample_content_sha256": digest, "status": "passed"}
    oauth = runner.run([
        "docker", "run", "--rm", "--network", "none",
        "--volume", f"{names['volumes']['mcp_oauth']}:/data:ro",
        _independent_mcp_image(target, images),
        "node", "-e",
        "const D=require('better-sqlite3');const d=new D('/data/oauth.sqlite',{readonly:true});"
        "const ok=d.pragma('integrity_check',{simple:true});const v=d.pragma('schema_version',{simple:true});"
        "if(ok!=='ok'||!Number.isInteger(v)||v<1)process.exit(1);process.stdout.write(String(v))",
    ], check=False)
    if oauth.returncode or not oauth.stdout.strip().isdigit():
        raise RuntimeError("recovery proof MCP OAuth database integrity failed")
    try:
        oauth_identity = backup["capture"]["resources"]["mcp_oauth"]["identity"]["sha256"]
        backup["capture"]["resources"]["mcp_secrets"]["identity"]["sha256"]
    except (KeyError, TypeError) as error:
        raise RuntimeError("recovery proof MCP OAuth key binding is incomplete") from error
    generation = f"gproof-{hashlib.sha256(proof_root.rstrip('/').rsplit('/', 1)[-1].encode()).hexdigest()[:16]}"
    key_path = f"{proof_root}/generations/{generation}/mcp-secrets/credential-encryption-key.secret"
    key_identity = runner.run(["sha256sum", key_path]).stdout.split()[0]
    if not re.fullmatch(r"[0-9a-f]{64}", key_identity):
        raise RuntimeError("recovery proof MCP recovered key digest is invalid")
    vault_binding = hashlib.sha256(f"{oauth_identity}:{key_identity}".encode()).hexdigest()
    durable = {
        "odoo": {"attachment_records": int(odoo.get("records", -1)), "status": "passed"},
        "paperless": {"document_records": int(paperless.get("documents", -1)), "status": "passed"},
        "mcp_oauth": {
            "schema_version": int(oauth.stdout.strip()),
            "vault_identity_sha256": oauth_identity,
            "recovered_key_material_sha256": key_identity,
            "vault_key_binding_sha256": vault_binding,
            "migration": "passed", "readability": "passed", "status": "passed",
        },
        "samples": samples,
        "checked_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "status": "passed",
    }
    cache = {
        role: {
            **samples[role],
            "capture_identity_sha256": hashlib.sha256(json.dumps(
                target.value["volumes"][
                    "paperless_media" if role in {"paperless_archive", "paperless_thumbnails"}
                    else "paperless_data"
                ], sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest(),
        }
        for role in ("paperless_archive", "paperless_thumbnails", "paperless_tantivy", "paperless_vectors")
    }
    cache["status"] = "reused"
    return durable, cache


def _require_recovery_proof_deadline(started: float, deadline_at: str | None = None) -> float:
    elapsed = time.monotonic() - started
    if elapsed >= RECOVERY_PROOF_MAX_SECONDS or (deadline_at is not None and (
        datetime.now(UTC) >= _recovery_proof_timestamp(deadline_at, "deadline_at")
    )):
        raise RuntimeError("recovery proof exceeded its 1800-second hard deadline")
    return round(elapsed, 3)


def _write_recovery_proof_failure(
    target,
    runner,
    proof_root: str,
    proof_id: str,
    stage: str,
    error: BaseException,
    cleanup: dict,
    runtime_sha: str,
    started_at: str,
    started_monotonic: float,
) -> dict:
    return _write_recovery_proof_evidence(
        target, runner, f"{proof_root}/failure.json",
        {
            "schema": "usl-disposable-recovery-proof-failure/v2",
            "proof_id": proof_id, "source": "production", "stage": stage,
            "error_type": type(error).__name__,
            "error_sha256": hashlib.sha256(str(error).encode()).hexdigest(),
            "cleanup": cleanup, "runtime_sha256": runtime_sha,
            "started_at": started_at,
            "failed_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "duration_seconds": round(time.monotonic() - started_monotonic, 3),
            "status": "failed",
        },
    )


def _write_recovery_proof_evidence(target, runner, path: str, value: dict, mode: str = "0600") -> dict:
    document = _digested_document(value)
    content = json.dumps(document, indent=2, sort_keys=True) + "\n"
    _write_remote(target, runner, path, content, mode)
    persisted = runner.run(["cat", path]).stdout
    if persisted != content:
        raise RuntimeError("recovery proof durable evidence read-back differs")
    return document


def _read_recovery_proof_evidence(target, runner, path: str) -> dict | None:
    result = runner.run(["cat", path], check=False)
    if result.returncode:
        return None
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError("recovery proof evidence is invalid JSON") from error
    if not isinstance(value, dict):
        raise RuntimeError("recovery proof evidence is not an object")
    return value


def _run_recovery_proof_backup(arguments, release: dict) -> dict:
    output = io.StringIO()
    backup_arguments = argparse.Namespace(
        target=arguments.target,
        targets=arguments.targets,
        action="create",
        release=arguments.release,
        run_id=None if arguments.resume_backup else f"proof-{arguments.proof_id}",
        resume=f"proof-{arguments.proof_id}" if arguments.resume_backup else None,
        leave_quiesced=False,
        snapshot=None,
        json=True,
    )
    with redirect_stdout(output):
        status = backup_command(backup_arguments)
    if status:
        raise RuntimeError("recovery proof backup did not complete")
    try:
        receipt = json.loads(output.getvalue())
    except json.JSONDecodeError as error:
        raise RuntimeError("recovery proof backup receipt is invalid") from error
    receipt = _backup_run_receipt(
        receipt,
        target="production",
        run_id=f"proof-{arguments.proof_id}",
    )
    capture_release = receipt["capture"]["release"]
    if (
        capture_release.get("identity") != release["identity"]
        or capture_release.get("manifest_sha256")
        != hashlib.sha256(
            json.dumps(release, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest()
    ):
        raise RuntimeError("recovery proof backup differs from the active release")
    return receipt


def _recover_recovery_proof_backup(target, runner, run_id: str, runtime_sha: str) -> bool:
    root = f"{target.value['state_directory']}/backup-runs/{run_id}"
    quiescence = None
    for filename in ("quiesced.json", "prepared.json"):
        result = runner.run(["cat", f"{root}/{filename}"], check=False)
        if not result.returncode:
            try:
                quiescence = json.loads(result.stdout)
            except json.JSONDecodeError as error:
                raise RuntimeError("interrupted recovery proof quiescence receipt is invalid") from error
            break
    if quiescence is None:
        raise RuntimeError(
            "interrupted recovery proof backup has no quiescence receipt",
        )
    # An interrupted online capture can have stopped only the Sign services; an
    # older, fully quiesced one stopped every writer.
    services = [target.value["services"][name] for name in BACKUP_WRITER_SERVICE_ROLES]
    online_services = [
        target.value["services"][name] for name in BACKUP_ONLINE_PAUSE_SERVICE_ROLES
    ]
    if isinstance(quiescence, dict) and quiescence.get("writer_services") == online_services:
        services = online_services
    quiescence = _validate_backup_quiescence_receipt(
        quiescence,
        target="production",
        run_id=run_id,
        services=services,
    )
    if (
        quiescence["status"] not in {"prepared", "quiesced"}
        or quiescence["baseline_runtime_sha256"] != runtime_sha
    ):
        raise RuntimeError("interrupted recovery proof backup identity differs")
    _recover_interrupted_backup_lock(
        target,
        runner,
        run_id=run_id,
        quiescence=quiescence,
    )
    identity = compose_identity(target, runner)
    runner.run(compose_command(
        identity,
        ["up", "--detach", "--wait", "--no-recreate", "--no-deps", *services],
    ))
    if _runtime_cas_sha256(target, runner, inspect_runtime(target, runner)) != runtime_sha:
        raise RuntimeError("recovery proof writer resumption changed the production baseline")
    if quiescence["status"] == "prepared":
        return False
    captured_result = runner.run(["cat", f"{root}/capture.json"], check=False)
    if captured_result.returncode:
        return False
    try:
        captured = json.loads(captured_result.stdout)
        validate_cohort_manifest(captured)
    except (json.JSONDecodeError, ValueError, KeyError) as error:
        raise RuntimeError("interrupted recovery proof captured cohort is invalid") from error
    if captured.get("run_id") != run_id or captured.get("target") != "production":
        raise RuntimeError("interrupted recovery proof capture identity differs")
    return True


def recovery_proof_command(arguments: argparse.Namespace) -> int:
    command_started_monotonic = time.monotonic()
    target = load_target(arguments.target, arguments.targets)
    _recovery_proof_root(target, arguments.evidence_directory, arguments.proof_id)
    runner = target.runner()
    lock_root = str(arguments.evidence_directory / ".locks")
    _prepare_recovery_proof_root(runner, lock_root)
    lock = f"{lock_root}/{arguments.proof_id}.lock"
    with runner.advisory_lock(lock):
        return _recovery_proof_command_locked(arguments, command_started_monotonic)


def _recovery_proof_command_locked(
    arguments: argparse.Namespace,
    started_monotonic: float | None = None,
) -> int:
    started_monotonic = started_monotonic or time.monotonic()
    target = load_target(arguments.target, arguments.targets)
    if target.name != "production" or target.value["environment"] != "production":
        raise RuntimeError("daily recovery proof is production-source only")
    proof_id = arguments.proof_id
    proof_root = _recovery_proof_root(target, arguments.evidence_directory, proof_id)
    runner = target.runner()
    runner.deadline_monotonic = (
        started_monotonic + RECOVERY_PROOF_MAX_SECONDS - RECOVERY_PROOF_CLEANUP_RESERVE_SECONDS
    )
    _prepare_recovery_proof_root(runner, proof_root)
    receipt_path = f"{proof_root}/receipt.json"
    state_path = f"{proof_root}/state.json"
    existing_receipt = _read_recovery_proof_evidence(target, runner, receipt_path)
    if existing_receipt is not None:
        receipt = _validate_recovery_proof_receipt(existing_receipt, proof_id)
        print(json.dumps(receipt, indent=None if arguments.json else 2, sort_keys=True))
        return 0

    protected_secrets_sha = _recovery_proof_protected_secrets_sha256(target, runner)
    current = inspect_runtime(target, runner)
    release, release_sha, _release_raw = _release(target, runner, arguments.release)
    observed_runtime_sha = _runtime_cas_sha256(target, runner, current)
    runtime_sha = observed_runtime_sha
    existing_state = _read_recovery_proof_evidence(target, runner, state_path)
    backup = None
    started_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    deadline_at = (
        datetime.now(UTC) + timedelta(seconds=RECOVERY_PROOF_MAX_SECONDS)
    ).isoformat().replace("+00:00", "Z")
    if existing_state is not None:
        state = _validate_recovery_proof_state(existing_state, proof_id)
        backup_interrupted = state.get("phase") == "backup-started" and state.get("backup") is None
        if (
            state.get("source") != "production"
            or state.get("release_identity") != release["identity"]
            or state.get("release_manifest_sha256") != release_sha
            or (not backup_interrupted and state.get("runtime_sha256") != observed_runtime_sha)
        ):
            raise RuntimeError("recovery proof retry baseline differs")
        runtime_sha = state["runtime_sha256"]
        backup = state.get("backup")
        arguments.resume_backup = backup_interrupted
        started_at = state["started_at"]
        deadline_at = state["deadline_at"]
        remaining = (_recovery_proof_timestamp(deadline_at, "deadline_at") - datetime.now(UTC)).total_seconds()
        runner.deadline_monotonic = time.monotonic() + max(
            0.0, remaining - RECOVERY_PROOF_CLEANUP_RESERVE_SECONDS,
        )
        if datetime.now(UTC) >= _recovery_proof_timestamp(deadline_at, "deadline_at"):
            error = RuntimeError("recovery proof retry exceeded its 1800-second hard deadline")
            recovery_runner = target.runner()
            recovery_runner.deadline_monotonic = (
                time.monotonic() + RECOVERY_PROOF_CLEANUP_RESERVE_SECONDS
            )
            cleanup = _cleanup_recovery_proof_resources(
                target, recovery_runner, proof_id, proof_root,
            )
            _write_recovery_proof_failure(
                target, recovery_runner, proof_root, proof_id, "cleanup", error, cleanup,
                runtime_sha, started_at, started_monotonic,
            )
            raise error
    else:
        arguments.resume_backup = False

    try:
        cleanup = _cleanup_recovery_proof_resources(target, runner, proof_id, proof_root)
    except Exception as error:
        recovery_runner = target.runner()
        recovery_runner.deadline_monotonic = time.monotonic() + RECOVERY_PROOF_CLEANUP_RESERVE_SECONDS
        cleanup = {
            "schema": "usl-recovery-proof-cleanup/v1", "status": "failed",
            "error_sha256": hashlib.sha256(str(error).encode()).hexdigest(),
        }
        _write_recovery_proof_failure(
            target, recovery_runner, proof_root, proof_id, "cleanup", error, cleanup,
            runtime_sha, started_at, started_monotonic,
        )
        raise

    def write_state(phase: str, backup_receipt: dict | None) -> dict:
        elapsed = _require_recovery_proof_deadline(started_monotonic, deadline_at)
        return _write_recovery_proof_evidence(
            target,
            runner,
            state_path,
            {
                "schema": "usl-disposable-recovery-proof-state/v2",
                "proof_id": proof_id,
                "source": "production",
                "phase": phase,
                "release_identity": release["identity"],
                "release_manifest_sha256": release_sha,
                "runtime_sha256": runtime_sha,
                "backup": backup_receipt,
                "started_at": started_at,
                "deadline_at": deadline_at,
                "updated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "duration_seconds": elapsed,
            },
        )

    stage = "initialized"
    names = None
    materialized = None
    control_validation = None
    runtime = None
    runtime_environment = None
    health = None
    smoke = None
    durable_state = None
    cache_roles = None
    perimeter_sha = None
    failure_armed = False
    try:
        tool_image = _operations_image(release)
        _require_prepared_database_tool(runner, tool_image)
        if backup is None:
            stage = "backup-started"
            backup_run_id = f"proof-{proof_id}"
            persisted_backup = None
            if arguments.resume_backup:
                persisted_backup = _read_recovery_proof_evidence(
                    target,
                    runner,
                    f"{target.value['state_directory']}/backup-runs/"
                    f"{backup_run_id}/receipt.json",
                )
            if persisted_backup is not None:
                backup = _backup_run_receipt(
                    persisted_backup,
                    target="production",
                    run_id=backup_run_id,
                )
            else:
                if arguments.resume_backup:
                    arguments.resume_backup = _recover_recovery_proof_backup(
                        target, runner, backup_run_id, runtime_sha,
                    )
                write_state(stage, None)
                backup = _run_recovery_proof_backup(arguments, release)
        else:
            backup = _backup_run_receipt(
                backup,
                target="production",
                run_id=f"proof-{proof_id}",
            )
        stage = "backup-qualified"
        write_state(stage, backup)
        if arguments.failure_after == stage:
            raise RuntimeError(f"injected recovery proof failure after {stage}")

        current_after_backup = inspect_runtime(target, runner)
        if _runtime_cas_sha256(target, runner, current_after_backup) != runtime_sha:
            raise RuntimeError("production runtime changed while taking recovery proof backup")
        identity = current_after_backup["compose"]
        identity = _with_mcp_runtime_authority(
            target, runner, identity, _mcp_runtime_authority(target),
        )
        rendered = _recovery_proof_runtime_config(runner, identity)
        images = {name: value["image"] for name, value in rendered["services"].items()}
        capacity = _recovery_proof_capacity(
            target, runner, tool_image, current_after_backup,
        )
        names = _create_recovery_proof_resources(target, runner, proof_id)
        generation = f"gproof-{hashlib.sha256(proof_id.encode()).hexdigest()[:16]}"
        generation_root = f"{proof_root}/generations/{generation}"
        runner.run(["install", "-d", "-m", "0700", f"{generation_root}/work"])
        env, runtime_environment = _recovery_proof_environment(
            target, runner, proof_root, rendered,
            backup["capture"]["resources"]["mcp_secrets"]["identity"]["sha256"],
            backup["capture"]["resources"]["paperless_personal_ai_keys"]["identity"]["sha256"],
        )
        proof_value = copy.deepcopy(target.value)
        proof_value["state_directory"] = proof_root
        proof_target = Target(target.path, proof_value)
        _start_recovery_proof_database(
            target, runner, proof_id, names, images, "odoo", env["database"],
        )
        _start_recovery_proof_database(
            target, runner, proof_id, names, images, "paperless", env["database"],
        )
        stage = "resources-created"
        write_state(stage, backup)
        if arguments.failure_after == stage:
            raise RuntimeError(f"injected recovery proof failure after {stage}")

        source_backup_env = _write_source_backup_environment(
            target,
            runner,
            proof_target,
            runner,
            f"{generation_root}/work/source-backup.env",
        )
        materialization_network = _create_recovery_proof_materialization_network(
            runner, proof_id, names,
        )
        try:
            materialize_result = runner.run(
                _materialize_command(
                    target,
                    proof_target,
                    tool_image,
                    backup["qualification"]["durable_snapshot_id"],
                    generation,
                    [materialization_network, names["network"]],
                    names["volumes"],
                    source_backup_env,
                    env["database"],
                    (proof_id, names["containers"]["materializer"]),
                ),
            )
        finally:
            runner.run(["rm", "-f", "--", source_backup_env], check=False)
            if _require_recovery_proof_owner(
                runner, "network", materialization_network, proof_id, "materialization-egress",
            ):
                removed = runner.run(
                    ["docker", "network", "rm", materialization_network], check=False,
                )
                if removed.returncode:
                    raise RuntimeError("recovery proof materialization network cleanup failed")
        try:
            materialized = json.loads(materialize_result.stdout.splitlines()[-1])
        except (IndexError, json.JSONDecodeError) as error:
            raise RuntimeError("recovery proof materialization evidence is invalid") from error
        _validate_materialized_release(
            materialized,
            release,
            release_sha,
            require_sign_secrets=True,
        )
        if (
            materialized.get("durable_snapshot_id")
            != backup["qualification"]["durable_snapshot_id"]
            or materialized.get("cache_snapshot_id")
            != backup["upload"]["cache_snapshot_id"]
            or materialized.get("run_id") != backup["run_id"]
            or materialized.get("release", {}).get("identity") != release["identity"]
            or materialized.get("release", {}).get("manifest_sha256") != release_sha
            or materialized.get("transformations") != []
            or materialized.get("mcp_secrets_restored") is not True
            or materialized.get("renderer_secrets_restored") is not True
            or materialized.get("paperless_personal_ai_keys_restored") is not True
        ):
            raise RuntimeError("recovery proof is not an exact same-release materialization")
        for role in ("better-auth", "credential-encryption-key", "personal-ai"):
            digest = runner.run(["sha256sum", env[role]]).stdout.split()[0]
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise RuntimeError(f"recovery proof restored MCP secret digest is invalid: {role}")
            runtime_environment["environment_sha256"][role] = digest
        restored_dss = runner.run([
            "sha256sum", f"{generation_root}/sign-secrets/dss.env",
        ]).stdout.split()[0]
        restored_odoo = runner.run([
            "sha256sum", f"{generation_root}/sign-secrets/odoo.env",
        ]).stdout.split()[0]
        if not all(re.fullmatch(r"[0-9a-f]{64}", item) for item in (restored_dss, restored_odoo)):
            raise RuntimeError("recovery proof restored Sign environment digest is invalid")
        runtime_environment["environment_sha256"]["dss"] = hashlib.sha256(
            f"{runtime_environment['environment_sha256']['dss']}:{restored_dss}".encode(),
        ).hexdigest()
        runtime_environment["environment_sha256"]["odoo"] = hashlib.sha256(
            f"{runtime_environment['environment_sha256']['odoo']}:{restored_odoo}".encode(),
        ).hexdigest()
        stage = "materialized"
        write_state(stage, backup)
        if arguments.failure_after == stage:
            raise RuntimeError(f"injected recovery proof failure after {stage}")

        # The verified dump has been restored, and no application or quarantine
        # code has run yet. This is the trusted baseline, not a caller assertion.
        source_workflow_failures = validate_workflow_failures(_recovery_proof_query(
            target, runner, names["containers"]["odoo_db"], "odoo", workflow_failure_sql(),
        ))
        quarantine = _run_production_boundary_script(
            target, runner, release, names["network"], names["volumes"],
            "production_quarantine.py", release["identity"], "USL_PRODUCTION_QUARANTINE=",
            environment_file=env["database"],
        )
        runtime = _start_recovery_proof_runtime(
            target, runner, proof_id, proof_root, names, release, images, env,
        )
        runtime["environment"] = runtime_environment
        runtime["quarantine"] = quarantine
        perimeter_sha = _recovery_proof_isolation(runner, names)
        stage = "runtime-started"
        write_state(stage, backup)
        if arguments.failure_after == stage:
            raise RuntimeError(f"injected recovery proof failure after {stage}")

        database_health = {}
        for database_key, container in names["containers"].items():
            if database_key not in {"odoo_db", "paperless_db"}:
                continue
            logical_database_key = database_key.removesuffix("_db")
            database = target.value["databases"][logical_database_key]
            ready = runner.run([
                "docker", "exec", container, "pg_isready", "--username", database["user"],
                "--dbname", database["name"],
            ], check=False)
            database_health[logical_database_key] = ready.returncode == 0
        if not all(database_health.values()):
            raise RuntimeError("recovery proof restored database is not ready")
        restored_controls = {
            "odoo": _recovery_proof_query(
                target, runner, names["containers"]["odoo_db"], "odoo", ODOO_CONTROL_SQL,
            ),
            "paperless": _recovery_proof_query(
                target,
                runner,
                names["containers"]["paperless_db"],
                "paperless",
                PAPERLESS_CONTROL_SQL,
            ),
        }
        try:
            restored_workflow_failures = _recovery_proof_query(
                target, runner, names["containers"]["odoo_db"], "odoo", workflow_failure_sql(),
            )
            control_validation = validate_recovery_restore(
                materialized["controls"], restored_controls,
                source_failures=source_workflow_failures,
                restored_failures=restored_workflow_failures,
            )
        except ControlManifestError as error:
            raise RuntimeError(str(error)) from error
        cache_role_names = (
            "paperless_archive",
            "paperless_thumbnails",
            "paperless_tantivy",
            "paperless_vectors",
        )
        try:
            captured_cache = {
                role: backup["capture"]["resources"][role]["identity"]
                for role in cache_role_names
            }
        except (KeyError, TypeError) as error:
            raise RuntimeError("recovery proof reusable cache evidence is incomplete") from error
        if not all(
            backup["capture"]["resources"][role].get("class") == "cache"
            for role in cache_role_names
        ):
            raise RuntimeError("recovery proof reusable cache classification differs")
        health, smoke, durable_state, cache_roles = _validate_recovered_services(
            target, runner, names, release, backup, proof_root, images, source_workflow_failures,
            started=started_monotonic, deadline_at=deadline_at,
        )
        health["databases"] = database_health
        for role, identity in captured_cache.items():
            cache_roles[role]["capture_identity_sha256"] = hashlib.sha256(json.dumps(
                identity, sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest()
        stage = "validated"
        write_state(stage, backup)
        if arguments.failure_after == stage:
            raise RuntimeError(f"injected recovery proof failure after {stage}")
    except BaseException as error:
        recovery_runner = target.runner()
        recovery_runner.deadline_monotonic = time.monotonic() + max(
            0.0,
            (_recovery_proof_timestamp(deadline_at, "deadline_at") - datetime.now(UTC)).total_seconds(),
        )
        try:
            cleanup = _cleanup_recovery_proof_resources(
                target, recovery_runner, proof_id, proof_root,
            )
        except Exception as cleanup_error:
            cleanup = {
                "schema": "usl-recovery-proof-cleanup/v1", "status": "failed",
                "error_sha256": hashlib.sha256(str(cleanup_error).encode()).hexdigest(),
            }
        try:
            _write_recovery_proof_failure(
                target, recovery_runner, proof_root, proof_id, stage, error, cleanup,
                runtime_sha, started_at, started_monotonic,
            )
        except Exception:
            if not failure_armed:
                raise
        raise

    stage = "finalizing"
    runner.deadline_monotonic = time.monotonic() + max(
        0.0,
        (_recovery_proof_timestamp(deadline_at, "deadline_at") - datetime.now(UTC)).total_seconds(),
    )
    final_failure_runner = target.runner()
    final_failure_runner.deadline_monotonic = time.monotonic() + RECOVERY_PROOF_CLEANUP_RESERVE_SECONDS
    try:
        _write_recovery_proof_evidence(
            target, runner, f"{proof_root}/failure.json",
            {
                "schema": "usl-disposable-recovery-proof-failure/v2",
                "proof_id": proof_id, "source": "production", "stage": stage,
                "error_type": "FinalizationPending",
                "error_sha256": hashlib.sha256(b"finalization pending").hexdigest(),
                "cleanup": cleanup, "runtime_sha256": runtime_sha,
                "started_at": started_at,
                "failed_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "duration_seconds": _require_recovery_proof_deadline(started_monotonic, deadline_at),
                "status": "armed",
            },
        )
        failure_armed = True
        write_state(stage, backup)
    except Exception as error:
        _write_recovery_proof_failure(
            target, final_failure_runner, proof_root, proof_id, "final-write", error, cleanup,
            runtime_sha, started_at, started_monotonic,
        )
        raise
    try:
        cleanup = _cleanup_recovery_proof_resources(target, runner, proof_id, proof_root)
    except Exception as error:
        cleanup = {
            "schema": "usl-recovery-proof-cleanup/v1", "status": "failed",
            "error_sha256": hashlib.sha256(str(error).encode()).hexdigest(),
        }
        _write_recovery_proof_failure(
            target, final_failure_runner, proof_root, proof_id, "cleanup", error, cleanup,
            runtime_sha, started_at, started_monotonic,
        )
        raise
    if arguments.failure_after == "cleanup":
        error = RuntimeError("injected recovery proof failure after cleanup")
        _write_recovery_proof_failure(
            target, final_failure_runner, proof_root, proof_id, "cleanup", error, cleanup,
            runtime_sha, started_at, started_monotonic,
        )
        raise error
    try:
        final_runtime = inspect_runtime(target, runner)
        if _runtime_cas_sha256(target, runner, final_runtime) != runtime_sha:
            raise RuntimeError("production runtime changed during disposable recovery proof")
        if _recovery_proof_protected_secrets_sha256(target, runner) != protected_secrets_sha:
            raise RuntimeError("production protected secrets changed during recovery proof")
    except Exception as error:
        _write_recovery_proof_failure(
            target, final_failure_runner, proof_root, proof_id, "runtime-cas", error, cleanup,
            runtime_sha, started_at, started_monotonic,
        )
        raise
    if arguments.failure_after == "cas-verified":
        error = RuntimeError("injected recovery proof failure after cas-verified")
        _write_recovery_proof_failure(
            target, final_failure_runner, proof_root, proof_id, "cas-verified", error, cleanup,
            runtime_sha, started_at, started_monotonic,
        )
        raise error
    duration_seconds = _require_recovery_proof_deadline(started_monotonic, deadline_at)
    if arguments.failure_after == "final-write":
        error = RuntimeError("injected recovery proof failure at final-write")
        _write_recovery_proof_failure(
            target, final_failure_runner, proof_root, proof_id, "final-write", error, cleanup,
            runtime_sha, started_at, started_monotonic,
        )
        raise error
    try:
        receipt = _write_recovery_proof_evidence(
        target,
        runner,
        receipt_path,
        {
            "schema": "usl-disposable-recovery-proof/v3",
            "workflow_failures": source_workflow_failures,
            "proof_id": proof_id,
            "source": "production",
            "release": {
                "identity": release["identity"],
                "manifest_sha256": release_sha,
            },
            "backup": {
                "run_id": backup["run_id"],
                "receipt_sha256": backup["sha256"],
                "durable_snapshot_id": backup["qualification"]["durable_snapshot_id"],
                "cache_snapshot_id": backup["upload"]["cache_snapshot_id"],
            },
            "materialization": {
                "cohort_schema": materialized["cohort_schema"],
                "capacity": capacity,
                "controls_sha256": hashlib.sha256(json.dumps(
                    materialized["controls"], sort_keys=True, separators=(",", ":"),
                ).encode()).hexdigest(),
                "sign_secrets_restored": materialized["sign_secrets_restored"],
                "mcp_secrets_restored": materialized["mcp_secrets_restored"],
                "renderer_secrets_restored": materialized["renderer_secrets_restored"],
                "paperless_personal_ai_keys_restored": materialized["paperless_personal_ai_keys_restored"],
                "status": materialized["status"],
            },
            "runtime": runtime,
            "health": health,
            "smoke": {"runtime": smoke, "controls": control_validation, "status": "passed"},
            "durable_state": durable_state,
            "reusable_cache": cache_roles,
            "ownership": {
                "label": RECOVERY_PROOF_OWNER,
                "resource_names_sha256": hashlib.sha256(json.dumps(
                    names, sort_keys=True, separators=(",", ":"),
                ).encode()).hexdigest(),
            },
            "cleanup": cleanup,
            "isolation": {
                "active_runtime_sha256": runtime_sha,
                "active_runtime_unchanged": True,
                "gateway_attached": False,
                "host_ports_published": False,
                "external_networks_attached": False,
                "side_effects_neutralized": True,
                "persistent_staging_touched": False,
                "production_secrets_modified": False,
                "production_secrets_sha256": protected_secrets_sha,
                "runtime_ledger_used_for_restore": False,
                "perimeter_sha256": perimeter_sha,
            },
            "started_at": started_at,
            "completed_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "duration_seconds": duration_seconds,
            "max_duration_seconds": RECOVERY_PROOF_MAX_SECONDS,
            "status": "passed",
        },
            "0444",
        )
        persisted = _validate_recovery_proof_receipt(
            _read_recovery_proof_evidence(target, runner, receipt_path), proof_id,
        )
        if persisted != receipt:
            raise RuntimeError("recovery proof final receipt read-back differs")
        _require_recovery_proof_deadline(started_monotonic, deadline_at)
        _publish_usable_recovery_anchor(target, runner, receipt, tool_image)
    except Exception as error:
        _write_recovery_proof_failure(
            target, final_failure_runner, proof_root, proof_id, "final-write", error, cleanup,
            runtime_sha, started_at, started_monotonic,
        )
        raise
    runner.run(["rm", "-f", "--", f"{proof_root}/failure.json"])
    _retain_recovery_proof_captures(target)
    print(json.dumps(receipt, indent=None if arguments.json else 2, sort_keys=True))
    return 0


def _inspect_runtime_or_admitted(target, runner, *, for_start: bool = False) -> dict:
    """Recover on-demand inventory from admission when its anchor is absent.

    Normal inspection remains strict and cheap. Cold wake additionally resolves
    only the recorded generation's Compose provenance, never desired files.
    """
    try:
        return inspect_runtime(target, runner)
    except RuntimeError as error:
        anchor = target.value["compose"]["anchor_service"]
        missing = f"expected one {target.project}/{anchor} container, found 0"
        if target.value["lifecycle"]["mode"] != "on_demand" or str(error) != missing:
            raise
    active = read_active_state(target, runner)
    if active is None:
        raise RuntimeError("retained runtime requires an admitted generation")
    release = read_active_release(target, runner, active)
    definitions, generation = effective_volumes(target, runner)
    if generation != active["generation"]:
        raise RuntimeError("retained runtime generation changed during inspection")
    for role, definition in definitions.items():
        volume = _volume_inspect(runner, definition["name"])
        labels = volume.get("Labels") or {}
        expected_labels = {
            "com.unstaticlabs.runtime.project": target.project,
            "com.unstaticlabs.runtime.target": target.name,
            "com.unstaticlabs.runtime.generation": generation,
            "com.unstaticlabs.runtime.role": role,
        }
        if volume.get("Name") != definition["name"] or any(
            labels.get(key) != expected for key, expected in expected_labels.items()
        ):
            raise RuntimeError("retained runtime volume ownership differs from admission")
    identifiers = runner.run([
        "docker", "ps", "--all", "--filter",
        f"label=com.docker.compose.project={target.project}", "--format", "{{.ID}}",
    ]).stdout.split()
    containers = []
    template = ('[{{json .Id}},{{json .State.Status}},'
                '{{json (index .Config.Labels "com.docker.compose.service")}}]')
    for identifier in identifiers:
        value = json.loads(runner.run(["docker", "inspect", identifier, "--format", template]).stdout)
        identifier, state, service = value
        if service == anchor:
            raise RuntimeError("retained runtime anchor appeared during inspection")
        containers.append({"ID": identifier, "State": state, "Service": service})
    current = {
        "volumes": definitions, "generation": generation,
        "active_state": active, "containers": containers,
    }
    _observed_admission_receipt(target, runner, current)
    if for_start:
        if release["schema"] != "usl-release/v3" or _generation_compose_contract(target) is None:
            raise RuntimeError("cold wake requires retained generation Compose provenance")
        current["compose"] = _generation_base_compose_identity(target, runner, active, {}, release)
    return current


def _cleanup_workspaces(target, runner, protected_generations: set[str]) -> list[str]:
    state_root = target.value["state_directory"]
    generations_root = f"{state_root}/generations"
    if runner.run(["test", "-L", state_root], check=False).returncode == 0:
        raise RuntimeError("cleanup state root must not be a symlink")
    root_probe = runner.run(
        ["find", generations_root, "-mindepth", "0", "-maxdepth", "0", "-printf", "%y\\n"],
        check=False,
    )
    if root_probe.returncode:
        absent = runner.run(["test", "!", "-e", generations_root], check=False)
        not_symlink = runner.run(["test", "!", "-L", generations_root], check=False)
        if absent.returncode == 0 and not_symlink.returncode == 0:
            return []
        raise RuntimeError("cleanup generations root cannot be inspected")
    if root_probe.stdout.strip() != "d":
        raise RuntimeError("cleanup generations root is not a directory")
    generations = runner.run(
        [
            "find", generations_root, "-mindepth", "1", "-maxdepth", "1",
            "-printf", "%f\\t%y\\n",
        ],
    )
    known_generations: set[str] = set()
    for line in generations.stdout.splitlines():
        try:
            generation, kind = line.split("\t", 1)
        except ValueError as error:
            raise RuntimeError("cleanup generation inventory is invalid") from error
        if not GENERATION_NAME.fullmatch(generation) or kind != "d":
            raise RuntimeError(f"cleanup generation directory is invalid: {generation}")
        known_generations.add(generation)
    workspaces = runner.run(
        [
            "find", generations_root, "-mindepth", "2", "-maxdepth", "2",
            "-name", "work", "-printf", "%P\\t%y\\n",
        ],
    )
    candidates = []
    for line in workspaces.stdout.splitlines():
        try:
            relative, kind = line.split("\t", 1)
            generation, leaf = relative.split("/", 1)
        except ValueError as error:
            raise RuntimeError("cleanup workspace inventory is invalid") from error
        if leaf != "work" or generation not in known_generations or kind != "d":
            raise RuntimeError(f"cleanup workspace is invalid: {relative}")
        if generation not in protected_generations:
            candidates.append(f"{generations_root}/{generation}/work")
    return sorted(candidates)


def _capture_attempt(target, run_id: str) -> str | None:
    """Return the release attempt that owns one managed local capture run.

    Only the run identities that the fixed release launcher creates are
    managed: production ``release-{pre,candidate,admitted}-<attempt>`` and
    staging ``<attempt>``.  Production daily proof captures have no attempt;
    ``_proof_capture`` names them.  Every other entry of the state directory
    is outside capture retention and is never touched.
    """
    environment = target.value["environment"]
    if environment == "production":
        for prefix in PRODUCTION_CAPTURE_PREFIXES:
            if run_id.startswith(prefix):
                attempt = run_id.removeprefix(prefix)
                return attempt if CAPTURE_ATTEMPT.fullmatch(attempt) else None
        return None
    if environment == "staging":
        return run_id if CAPTURE_ATTEMPT.fullmatch(run_id) else None
    return None


def _proof_capture(target, run_id: str) -> bool:
    """Return whether one state-directory entry is a production daily proof capture."""
    return target.value["environment"] == "production" and PROOF_CAPTURE.fullmatch(run_id) is not None


def _qualified_capture(target, runner, run_id: str) -> dict | None:
    """Return the capture creation time when the run is qualified, else None.

    ``qualified`` is written by the cohort tool only after both Restic
    snapshots were restored, verified and tagged ``recovery-eligible``.
    A missing, unreadable or unqualified state protects the capture.
    """
    root = f"{target.value['state_directory']}/{run_id}"
    state_result = runner.run(["cat", f"{root}/state.json"], check=False)
    if state_result.returncode:
        return None
    try:
        state = json.loads(state_result.stdout)
    except json.JSONDecodeError:
        return None
    if (
        not isinstance(state, dict)
        or state.get("schema") != RECOVERY_STATE_SCHEMA
        or state.get("run_id") != run_id
        or state.get("target") != target.name
        or state.get("status") != "qualified"
        or not all(
            re.fullmatch(r"[0-9a-f]{64}", str(state.get(key, "")))
            for key in ("durable_snapshot_id", "cache_snapshot_id")
        )
    ):
        return None
    manifest_result = runner.run(["cat", f"{root}/manifest.json"], check=False)
    if manifest_result.returncode:
        return None
    try:
        manifest = validate_cohort_manifest(json.loads(manifest_result.stdout))
        created_at = datetime.fromisoformat(
            str(manifest["created_at"]).replace("Z", "+00:00"),
        )
    except (
        json.JSONDecodeError, RecoveryCohortError, AttributeError, KeyError, TypeError, ValueError,
    ):
        return None
    if (
        manifest["run_id"] != run_id
        or manifest["target"] != target.name
        or created_at.tzinfo is None
    ):
        return None
    return {"created_at": created_at}


def _legacy_capture_retirement(
    target, runner, run_id: str, replacement: str, protected_commits: set[str],
) -> dict:
    """Review one explicitly named legacy payload; never infer ownership from age.

    This only retires local copies. Qualified remote snapshots and retained
    receipts remain under the cohort retention policy.
    """
    reserved = {"generations", "runs", "attempts", "backup-runs", "retired-captures"}
    if (
        not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", run_id)
        or run_id in reserved or run_id == replacement
        or _capture_attempt(target, run_id) is not None or _proof_capture(target, run_id)
    ):
        raise RuntimeError("legacy capture identity is invalid or already managed")
    if _capture_attempt(target, replacement) is None and not _proof_capture(target, replacement):
        raise RuntimeError("replacement must be a managed qualified capture")
    identities = {}
    dates = {}
    for label, name in (("capture", run_id), ("replacement", replacement)):
        root = f"{target.value['state_directory']}/{name}"
        probe = runner.run(
            ["find", root, "-mindepth", "0", "-maxdepth", "0", "-printf", "%y\\n"],
            check=False,
        )
        if probe.returncode or probe.stdout.strip() != "d":
            raise RuntimeError(f"{label} must be a real directory")
        capture = _qualified_capture(target, runner, name)
        if capture is None:
            raise RuntimeError(f"{label} is not qualified")
        raw = runner.run(["cat", f"{root}/manifest.json"]).stdout
        manifest = validate_cohort_manifest(json.loads(raw))
        state = json.loads(runner.run(["cat", f"{root}/state.json"]).stdout)
        if label == "capture" and manifest["release"]["commit"] in protected_commits:
            raise RuntimeError("legacy capture belongs to a protected release")
        identities[label] = {
            "manifest_sha256": hashlib.sha256(raw.encode()).hexdigest(),
            "durable_snapshot_id": state["durable_snapshot_id"],
            "cache_snapshot_id": state["cache_snapshot_id"],
            "release_commit": manifest["release"]["commit"],
        }
        dates[label] = capture["created_at"]
    if dates["replacement"] <= dates["capture"]:
        raise RuntimeError("replacement must be newer than the legacy capture")
    return {
        "schema": "usl-legacy-capture-retirement/v1", "target": target.name,
        "capture": run_id, "replacement": replacement,
        "capture_identity": identities["capture"], "replacement_identity": identities["replacement"],
    }


def _historical_capture_retirement(
    target, runner, run_id: str, protected_commits: set[str], archive: dict,
    repository: str, image: str,
) -> dict:
    """Relocate historical bytes using their own exact offsite archive anchor."""
    reserved = {"generations", "runs", "attempts", "backup-runs", "retired-captures", "historical-archives"}
    if (
        not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", run_id)
        or run_id in reserved or _capture_attempt(target, run_id) is not None
        or _proof_capture(target, run_id)
    ):
        raise RuntimeError("historical capture identity is invalid or already managed")
    path = f"{target.value['state_directory']}/{run_id}"
    probe = runner.run([
        "find", path, "-mindepth", "0", "-maxdepth", "0", "-printf", "%y\\n",
    ], check=False)
    if probe.returncode or probe.stdout.strip() != "d":
        raise RuntimeError("historical capture must be a real directory")
    identity = historical_capture.capture_identity(
        runner.run(["cat", f"{path}/manifest.json"]).stdout,
        json.loads(runner.run(["cat", f"{path}/state.json"]).stdout),
        target=target.name, capture=run_id,
    )
    if identity["release_commit"] in protected_commits:
        raise RuntimeError("historical capture belongs to a protected release")
    program = (
        "import json;from pathlib import Path;from operations.cohort import tree_identity;"
        "from operations.historical_capture import metadata_identity;"
        "p=Path('/capture');print(json.dumps({'tree':tree_identity(p),"
        "'metadata_sha256':metadata_identity(p)}))"
    )
    tree = json.loads(runner.run([
        "docker", "run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL",
        "--cap-add", "DAC_OVERRIDE", "--user", "0:0", "--volume", f"{path}:/capture:ro", "--entrypoint", "python3", image, "-c", program,
    ]).stdout)
    historical_capture.validate_archive(
        archive, target=target.name, capture=run_id, manifest_sha256=identity["manifest_sha256"],
        repository=repository, actual_tree=tree["tree"],
        actual_metadata_sha256=tree["metadata_sha256"],
    )
    return {
        "schema": "usl-legacy-capture-retirement/v1", "target": target.name,
        "capture": run_id, "capture_identity": identity,
        "historical_archive": archive, "preservation_kind": "exact-historical-archive",
        "modern_recovery_certified": False,
    }


def _canonical_filesystem_paths(runner, paths: list[str]) -> list[str]:
    observed = host_filesystem.observe(runner, paths)
    if observed is not None:
        return observed["canonical_paths"]
    values = runner.run(["readlink", "-m", "--", *paths]).stdout.splitlines()
    if len(values) != len(paths) or any(not value.startswith("/") for value in values):
        raise RuntimeError("capture filesystem references are invalid")
    return values


def _assert_capture_unmounted(runner, path: str) -> None:
    # Mount targets alone miss captures bound elsewhere on the same filesystem.
    # Compare kernel filesystem roots as well, without treating broad ancestor
    # management mounts as references to every file they can see.
    observed = host_filesystem.observe(runner, [path])
    path = observed["canonical_paths"][0] if observed is not None else _canonical_filesystem_paths(runner, [path])[0]
    try:
        inventory = {"filesystems": observed["mounts"]} if observed is not None else json.loads(runner.run([
            "findmnt", "--json", "--output", "TARGET,FSROOT,MAJ:MIN,FSTYPE",
        ]).stdout)
        pending = list(inventory["filesystems"])
        mounts = []
        while pending:
            mount = pending.pop()
            destination, root, device, filesystem = (mount[key] for key in ("target", "fsroot", "maj:min", "fstype"))
            if (
                not isinstance(destination, str) or not destination.startswith("/")
                or not isinstance(root, str) or not isinstance(filesystem, str) or not filesystem
                or (not root.startswith("/") and filesystem not in {"nsfs", "anon_inodefs", "pipefs", "sockfs"})
                or not isinstance(device, str) or not re.fullmatch(r"[0-9]+:[0-9]+", device)
            ):
                raise ValueError("invalid mount identity")
            if destination == path or destination.startswith(path + "/"):
                raise RuntimeError("legacy capture contains a mounted filesystem")
            if root.startswith("/"):
                mounts.append(mount)
            pending.extend(mount.get("children", []))
        ancestors = [m for m in mounts if path.startswith(m["target"].rstrip("/") + "/")]
        if not ancestors:
            raise ValueError("capture filesystem is missing")
        base = max(ancestors, key=lambda m: len(m["target"]))
        relative = path[len(base["target"].rstrip("/")):].lstrip("/")
        capture_root = base["fsroot"].rstrip("/") + "/" + relative
        for mount in mounts:
            root = mount["fsroot"]
            if mount["maj:min"] == base["maj:min"] and (
                root == capture_root or root.startswith(capture_root + "/")
            ):
                raise RuntimeError("legacy capture contains a mounted filesystem source")
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
        raise RuntimeError("legacy capture mount inventory is invalid") from error


def _assert_capture_not_bound(runner, path: str) -> None:
    """Keep a capture explicitly mounted by any retained container.

    Broad host-management mounts do not classify every host file as in use;
    native host operations are serialized by the lifecycle lock instead.
    """
    sources = []
    containers = runner.run(["docker", "ps", "--all", "--quiet"]).stdout.split()
    if any(not re.fullmatch(r"[a-f0-9]{12,64}", identifier) for identifier in containers):
        raise RuntimeError("legacy capture container inventory is invalid")
    try:
        lines = (runner.run(["docker", "inspect", "--format", "{{json .Mounts}}", *containers]).stdout.splitlines()
                 if containers else [])
        if len(lines) != len(containers):
            raise ValueError("incomplete container mounts")
        for line in lines:
            for mount in json.loads(line):
                source = mount.get("Source", "")
                if not isinstance(source, str):
                    raise ValueError("invalid bind source")
                if source == path or source.startswith(path + "/"):
                    raise RuntimeError("legacy capture is bound by a retained container")
                if source.startswith("/"):
                    sources.append(source)
    except (json.JSONDecodeError, TypeError, ValueError, AttributeError) as error:
        raise RuntimeError("legacy capture container mounts are invalid") from error
    # A local named volume can alias a capture through Options.device while
    # containers report only Docker's _data mountpoint. Preserve even an unused
    # retained volume: it may be needed by a stopped or future recovery runtime.
    names = runner.run(["docker", "volume", "ls", "--quiet"]).stdout.split()
    for name in names:
        volume = _volume_inspect(runner, name)
        options = volume.get("Options") or {}
        if not isinstance(options, dict):
            raise RuntimeError("legacy capture volume options are invalid")
        flags = {flag.strip() for flag in str(options.get("o", "")).split(",")}
        if options.get("type") in ("nfs", "nfs4", "cifs", "smb", "smb3") and not flags & {"bind", "rbind"}:
            continue  # Explicit bind flags still identify local paths, regardless of type.
        device = options.get("device", "")
        if not isinstance(device, str):
            raise RuntimeError("legacy capture volume device is invalid")
        if device == path or device.startswith(path + "/"):
            raise RuntimeError("legacy capture is referenced by a retained named volume")
        if device.startswith("/"):
            sources.append(device)
    canonical = _canonical_filesystem_paths(runner, [path, *sources])
    capture = canonical[0]
    if any(source == capture or source.startswith(capture + "/") for source in canonical[1:]):
        raise RuntimeError("legacy capture is referenced through a filesystem source alias")


def _assert_historical_archive_remote(target, runner, image: str, archive: dict) -> None:
    _secret_file(target, runner)
    program = (
        "import json,sys;from operations.historical_capture import verify_remote_archive;"
        "verify_remote_archive(json.load(sys.stdin))"
    )
    runner.run([
        "docker", "run", "--rm", "--interactive", "--read-only", "--cap-drop", "ALL",
        "--env-file", target.value["secrets"]["env_file"],
        "--env", f"RESTIC_REPOSITORY={archive['repository']}",
        "--env", "RESTIC_CACHE_DIR=/cache", "--tmpfs", "/cache:rw,size=67108864",
        "--entrypoint", "python3", image, "-c", program,
    ], input_text=json.dumps(archive))


def _retire_legacy_capture(arguments, target, runner) -> dict:
    archive_path = getattr(arguments, "historical_archive_receipt", None)
    if not all((arguments.capture, arguments.owner, arguments.reason)):
        raise RuntimeError("legacy retirement requires --capture, --owner and --reason")
    if bool(archive_path) == bool(arguments.replacement):
        raise RuntimeError("choose exactly one --replacement or --historical-archive-receipt")
    apply = arguments.action == "retire-apply"
    if apply and arguments.confirm != target.name:
        raise RuntimeError("legacy retirement apply requires exact --confirm")
    run_id = f"retire-{datetime.now(UTC):%Y%m%dt%H%M%S}"
    with runtime_lock(target, runner, "cleanup", run_id):
        current = _inspect_runtime_or_admitted(target, runner)
        inventory = _cleanup_inventory(target, runner, current)
        protected_commits = set()
        generations = inventory["protected_generations"]
        if archive_path:
            generations = inventory.get("historical_capture_protected_generations", generations)
        for generation in generations:
            path = f"{target.value['state_directory']}/generations/{generation}/usl-release.json"
            release = validate_release(json.loads(runner.run(["cat", path]).stdout))
            protected_commits.add(release["source"]["commit"])
        payload = f"{target.value['state_directory']}/{arguments.capture}"
        _assert_capture_unmounted(runner, payload)
        _assert_capture_not_bound(runner, payload)
        archive = None
        if archive_path:
            expected = f"{target.value['state_directory']}/historical-archives/{arguments.capture}.json"
            if str(archive_path) != expected:
                raise RuntimeError("historical archive receipt path differs from the capture")
            archive = json.loads(runner.run(["cat", expected]).stdout)
            production = load_target("production", arguments.targets)
            repository = production.value["backup"]["durable_repository"]
            release, _sha, _raw = _release(target, runner, None)
            image = _operations_image(release)

        def review():
            if archive is not None:
                plan = _historical_capture_retirement(
                    target, runner, arguments.capture, protected_commits, archive, repository, image,
                )
                _assert_historical_archive_remote(production, runner, image, archive)
                return plan
            return _legacy_capture_retirement(
                target, runner, arguments.capture, arguments.replacement, protected_commits,
            )

        plan = review()
        size = runner.run(["du", "-s", "-B1", "--", payload]).stdout.split()
        if len(size) != 2 or not size[0].isdigit() or size[1] != payload:
            raise RuntimeError("legacy capture allocation could not be measured")
        plan.update({
            "owner": arguments.owner, "reason": arguments.reason,
            "reviewed_at": datetime.now(UTC).isoformat(),
            "payload_allocated_bytes": int(size[0]),
        })
        if apply:
            # Persist the identities before removing anything. Re-evaluate under
            # the same lifecycle lock, then retain a second durable completion.
            receipt = f"{target.value['state_directory']}/retired-captures/{arguments.capture}.json"
            _write_recovery_proof_evidence(target, runner, receipt, {**plan, "status": "prepared"})
            checked = review()
            if any(checked[key] != plan[key] for key in checked):
                raise RuntimeError("legacy capture changed during retirement")
            _assert_capture_unmounted(runner, payload)
            _assert_capture_not_bound(runner, payload)
            runner.run(["rm", "-rf", "--one-file-system", "--", payload])
            if runner.run(["test", "!", "-e", payload], check=False).returncode:
                raise RuntimeError("legacy capture payload remains after retirement")
            plan["payload_remaining_bytes"] = 0
            _write_recovery_proof_evidence(target, runner, receipt, {**plan, "status": "retired"})
        return {**plan, "status": "retired" if apply else "planned"}


def _unfinished_release_attempts(target, runner) -> set[str]:
    """Return attempts whose persisted launcher run may still resume a capture."""
    runs_root = f"{target.value['state_directory']}/runs"
    listing = runner.run(
        [
            "find", runs_root, "-mindepth", "1", "-maxdepth", "1",
            "-name", "release-*.json", "-printf", "%f\\t%y\\n",
        ],
        check=False,
    )
    if listing.returncode:
        if runner.run(["test", "!", "-e", runs_root], check=False).returncode == 0:
            return set()
        raise RuntimeError("release run inventory cannot be inspected")
    attempts: set[str] = set()
    for line in listing.stdout.splitlines():
        try:
            name, kind = line.split("\t", 1)
        except ValueError as error:
            raise RuntimeError("release run inventory is invalid") from error
        if kind != "f":
            raise RuntimeError(f"release run state is not a file: {name}")
        if not RELEASE_RUN_STATE.fullmatch(name):
            # The launcher archives a failed attempt beside its run state as
            # release-<identity>.failed-<digest>.json, and operators leave
            # similar side-cars. Those are immutable evidence of work that has
            # already ended; only the exact run-state name can still resume.
            continue
        try:
            value = json.loads(runner.run(["cat", f"{runs_root}/{name}"]).stdout)
        except json.JSONDecodeError as error:
            raise RuntimeError(f"release run state is invalid: {name}") from error
        if not isinstance(value, dict):
            raise RuntimeError(f"release run state is invalid: {name}")
        if value.get("status") not in UNFINISHED_RELEASE_STATUSES:
            continue
        attempt = str(value.get("attempt", ""))
        if not RELEASE_ATTEMPT.fullmatch(attempt):
            raise RuntimeError(f"release run attempt is invalid: {name}")
        attempts.add(attempt)
    return attempts


def _cleanup_captures(target, runner) -> dict:
    """Select the qualified local captures that retention may delete.

    A qualified capture is a local duplicate of its verified Restic
    snapshots: restore, rollback and proofs read the snapshots, and a fast
    rollback uses the previous generation volumes.  Production therefore
    deletes every qualified release capture, and keeps the newest daily proof
    capture and the capture of the usable recovery anchor.  Staging keeps the newest
    ``STAGING_CAPTURE_KEEP`` captures.  Both keep captures that are not
    ``qualified`` and captures of attempts whose launcher run is still
    running or resumable.  Entries that are not managed capture runs are
    ignored.  ``cleanup apply`` keeps the anchor capture, but every
    successful backup deletes it (see ``_prune_superseded_captures``).
    """
    captures: dict[str, str] = {}
    proofs: list[str] = []
    for name, kind in _state_root_entries(target, runner):
        attempt = _capture_attempt(target, name)
        if attempt is None and not _proof_capture(target, name):
            continue
        if kind != "d":
            raise RuntimeError(f"cleanup capture is not a directory: {name}")
        if attempt is None:
            proofs.append(name)
        else:
            captures[name] = attempt
    proof_retention = _select_proof_captures(target, runner, proofs)
    if not captures:
        return proof_retention
    unfinished = _unfinished_release_attempts(target, runner)
    protected: set[str] = set()
    qualified: dict[str, datetime] = {}
    for run_id, attempt in sorted(captures.items()):
        capture = _qualified_capture(target, runner, run_id)
        if capture is None or attempt in unfinished:
            protected.add(run_id)
        else:
            qualified[run_id] = capture["created_at"]
    if target.value["environment"] != "production":
        newest = sorted(qualified, key=lambda run_id: (qualified[run_id], run_id), reverse=True)
        protected.update(newest[:STAGING_CAPTURE_KEEP])
    return {
        "protected_captures": sorted(protected | set(proof_retention["protected_captures"])),
        "delete_captures": sorted(
            (set(qualified) - protected) | set(proof_retention["delete_captures"]),
        ),
    }


def _state_root_entries(target, runner) -> list[tuple[str, str]]:
    """List the names and find(1) types directly under the state directory."""
    state_root = target.value["state_directory"]
    if runner.run(["test", "-L", state_root], check=False).returncode == 0:
        raise RuntimeError("cleanup state root must not be a symlink")
    listing = runner.run(
        ["find", state_root, "-mindepth", "1", "-maxdepth", "1", "-printf", "%f\\t%y\\n"],
        check=False,
    )
    if listing.returncode:
        if runner.run(["test", "!", "-e", state_root], check=False).returncode == 0:
            return []
        raise RuntimeError("cleanup capture inventory cannot be inspected")
    entries = []
    for line in listing.stdout.splitlines():
        try:
            name, kind = line.split("\t", 1)
        except ValueError as error:
            raise RuntimeError("cleanup capture inventory is invalid") from error
        entries.append((name, kind))
    return entries


def _select_proof_captures(target, runner, run_ids: list[str]) -> dict:
    """Keep the newest qualified daily proof capture and the anchor capture.

    A capture that is not ``qualified`` is kept: its backup may still resume
    from it. The last full usable-service passed proof stays in addition to
    the newest data-qualified capture, even after later service proofs fail.
    If no anchor exists yet, every qualified capture stays and nothing is
    deleted, so a release cleanup does not stop on a missing anchor.
    ``cleanup apply`` keeps the anchor capture; every successful backup deletes
    it, and older unqualified captures, through ``_prune_superseded_captures``.
    """
    protected: set[str] = set()
    qualified: dict[str, datetime] = {}
    for run_id in run_ids:
        capture = _qualified_capture(target, runner, run_id)
        if capture is None:
            protected.add(run_id)
        else:
            qualified[run_id] = capture["created_at"]
    if len(qualified) > PROOF_CAPTURE_KEEP and target.value["environment"] == "production":
        # An unreadable anchor still refuses. A missing anchor is a
        # preservation hold: keep everything and report it.
        try:
            anchor = _usable_recovery_anchor(target, runner)
        except RecoveryAnchorUnavailable as error:
            print(f"recovery proof capture retention held: {error}", file=sys.stderr)
            return {"protected_captures": sorted(protected | set(qualified)), "delete_captures": []}
        protected.add(anchor["run_id"])
    newest = sorted(qualified, key=lambda run_id: (qualified[run_id], run_id), reverse=True)
    protected.update(newest[:PROOF_CAPTURE_KEEP])
    return {
        "protected_captures": sorted(protected),
        "delete_captures": sorted(set(qualified) - protected),
    }


def _read_usable_anchor_document(runner, path: str) -> dict | None:
    # Full proof/backup receipts contain bounded control summaries, not dumps or
    # the embedded release contract. Reject unexpected types/oversized evidence
    # before reading it; missing legacy pointers can use canonical receipts.
    program = """import json,pathlib,stat,sys
p=pathlib.Path(sys.argv[1])
try: kind=p.lstat().st_mode
except FileNotFoundError:
    print('null');raise SystemExit(0)
if not stat.S_ISREG(kind):raise SystemExit('anchor evidence is not a regular file')
with p.open('rb') as stream:raw=stream.read(1024*1024+1)
if len(raw)>1024*1024:raise SystemExit('anchor evidence exceeds its bound')
value=json.loads(raw)
if not isinstance(value,dict):raise SystemExit('anchor evidence is not an object')
print(json.dumps(value))
"""
    result = runner.run(["python3", "-c", program, path], check=False)
    if result.returncode:
        raise RuntimeError("full usable recovery anchor evidence is unreadable, unsafe or oversized")
    try:
        value = json.loads(result.stdout)
    except (ValueError, TypeError) as error:
        raise RuntimeError("full usable recovery anchor evidence is invalid JSON") from error
    if value is not None and not isinstance(value, dict):
        raise RuntimeError("full usable recovery anchor evidence is not an object")
    return value


class RecoveryAnchorUnavailable(RuntimeError):
    """No complete published/legacy passed proof can authorize retention."""


def _usable_anchor_binding(target, runner, candidate: dict) -> dict:
    proof_id = candidate.get("proof_id")
    if not isinstance(proof_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{7,95}", proof_id):
        raise RuntimeError("full usable recovery anchor proof identity is invalid")
    receipt = _validate_recovery_proof_receipt(candidate, proof_id)
    backup = receipt["backup"]
    root = f"{target.value['state_directory']}/backup-runs/{backup['run_id']}"
    value = _read_usable_anchor_document(runner, root + "/receipt.json")
    bound = _backup_run_receipt(value, target="production", run_id=backup["run_id"])
    if (bound["sha256"] != backup["receipt_sha256"]
            or bound["qualification"]["durable_snapshot_id"] != backup["durable_snapshot_id"]
            or bound["qualification"]["cache_snapshot_id"] != backup["cache_snapshot_id"]
            or bound["capture"]["release"]["identity"] != receipt["release"]["identity"]
            or bound["capture"]["release"]["manifest_sha256"] != receipt["release"]["manifest_sha256"]):
        raise RuntimeError("full usable recovery anchor backup binding differs")
    quiesced = _read_usable_anchor_document(runner, root + "/quiesced.json")
    if quiesced is not None:
        quiesced = _validate_backup_quiescence_receipt(
            quiesced, target="production", run_id=backup["run_id"], services=quiesced.get("writer_services"),
        )
        if quiesced["status"] != "quiesced" or (bound["writers_stopped_at"] is not None
                and quiesced["stopped_at"] != bound["writers_stopped_at"]):
            raise RuntimeError("full usable recovery anchor capture interval differs")
        captured_at = quiesced["prepared_at"]
    else:
        # Older complete receipts retain their sealed writer-stop boundary; an
        # online capture stops no writer and is dated by its manifest.
        captured_at = bound["writers_stopped_at"] or bound["capture"]["created_at"]
    _recovery_proof_timestamp(captured_at, "anchor captured_at")
    return {
        "schema": "usl-usable-recovery-anchor/v1", "proof_id": proof_id,
        "proof_receipt_sha256": receipt["sha256"], "backup_receipt_sha256": backup["receipt_sha256"],
        "run_id": backup["run_id"], "durable_snapshot_id": backup["durable_snapshot_id"],
        "cache_snapshot_id": backup["cache_snapshot_id"], "captured_at": captured_at,
    }


def _usable_recovery_anchor(target, runner) -> dict:
    """Read published authority; adopt complete legacy passes without writes."""
    pointer = f"{target.value['state_directory']}/recovery-anchor.json"
    current = _read_usable_anchor_document(runner, pointer)
    if current is not None:
        return _usable_anchor_binding(target, runner, current)
    root = f"{Path(target.value['state_directory']).parents[1]}/recovery-proofs"
    listing = runner.run(["find", root, "-mindepth", "2", "-maxdepth", "2", "-type", "f", "-name", "receipt.json", "-print"], check=False)
    paths = listing.stdout.splitlines() if listing.returncode == 0 else []
    if len(paths) > 10000:
        raise RuntimeError("full usable recovery anchor inventory exceeds its bound")
    checked, rejected = [], 0
    for path in paths:
        relative = Path(path).relative_to(root)
        if len(relative.parts) != 2 or relative.parts[1] != "receipt.json":
            raise RuntimeError("full usable recovery anchor path differs")
        # A final receipt can exist while publication is still armed, or after
        # a later finalization failure. It has not become legacy authority.
        if runner.run(["test", "-e", str(Path(path).with_name("failure.json"))], check=False).returncode == 0:
            rejected += 1
            continue
        try:
            receipt = _read_usable_anchor_document(runner, path)
            if receipt is None or receipt.get("proof_id") != relative.parts[0]:
                raise RuntimeError("full usable recovery anchor proof directory differs")
            checked.append(_usable_anchor_binding(target, runner, receipt))
        except (RuntimeError, ValueError, TypeError, KeyError):
            rejected += 1
    if rejected:
        print(f"legacy recovery anchor: {rejected} incomplete or unpublished receipts ignored; preserve and review their metadata", file=sys.stderr)
    if not checked:
        raise RecoveryAnchorUnavailable("no full usable-service recovery anchor with complete backing metadata; preserve snapshots and restore the receipts or run a new proof")
    return max(checked, key=lambda value: (_recovery_proof_timestamp(value["captured_at"], "captured_at"), value["proof_id"]))


def _publish_usable_recovery_anchor(target, runner, receipt: dict, image: str) -> dict:
    # Native cleanup and capture already use this mutex. The outer proof lease
    # precedes it, just as it does during backup, so there is no inverse order.
    with runtime_lock(target, runner, "recovery-anchor", receipt["proof_id"]):
        candidate = _usable_anchor_binding(target, runner, receipt)
        try:
            current = _usable_recovery_anchor(target, runner)
        except RecoveryAnchorUnavailable:
            current = None
        verified = _run_cohort(target, runner, image, "anchor-verify", [
            "--protected-anchor-json", json.dumps(candidate, sort_keys=True),
        ])
        if (verified.get("schema") != "usl-usable-recovery-anchor-verification/v1"
                or verified.get("status") != "verified" or verified.get("anchor") != candidate):
            raise RuntimeError("full usable recovery anchor remote pair could not be verified; previous anchor preserved")
        if current is not None:
            old_time = _recovery_proof_timestamp(current["captured_at"], "captured_at")
            new_time = _recovery_proof_timestamp(candidate["captured_at"], "captured_at")
            if new_time < old_time or (new_time == old_time and current["proof_id"] != candidate["proof_id"]):
                print("recovery anchor publication retained a newer captured point", file=sys.stderr)
                return {"status": "retained_newer", "anchor": current}
        path = f"{target.value['state_directory']}/recovery-anchor.json"
        _write_remote(target, runner, path, json.dumps(receipt, indent=2, sort_keys=True) + "\n", "0600")
        if _read_usable_anchor_document(runner, path) != receipt:
            raise RuntimeError("recovery proof anchor read-back differs")
        return {"status": "published", "anchor": candidate}


def _prune_superseded_captures(target, runner, keep_run_id: str) -> dict:
    """Delete every older local capture once a newer backup has qualified.

    Nothing reads a finished capture directory again: restore, rollback and
    proofs read the Restic snapshots; the anchor reads ``backup-runs/`` receipts
    and the remote snapshot pair; ``--resume`` and ``push`` read only the run
    they continue. A capture owned by an unfinished release attempt and any
    newer capture are kept; older failed (unqualified) captures are deleted. The backup has already
    succeeded, so a failure here is reported and never fails it. Deletion goes
    through the same validation as ``cleanup apply``.
    """
    if target.value["environment"] not in {"production", "staging"}:
        return {"status": "skipped", "deleted_captures": []}
    try:
        kept = _qualified_capture(target, runner, keep_run_id)
        if kept is None:
            raise RuntimeError(f"the new capture is not qualified: {keep_run_id}")
        unfinished = _unfinished_release_attempts(target, runner)
        older = []
        for name, kind in _state_root_entries(target, runner):
            attempt = _capture_attempt(target, name)
            if name == keep_run_id or (attempt is None and not _proof_capture(target, name)):
                continue
            if kind != "d":
                raise RuntimeError(f"cleanup capture is not a directory: {name}")
            capture = _qualified_capture(target, runner, name)
            # Once a newer backup has qualified, an older failed run can no
            # longer be resumed; it must be re-run with a new run id.
            if attempt in unfinished or (
                capture is not None and capture["created_at"] > kept["created_at"]
            ):
                continue
            older.append(name)
        paths = _validated_cleanup_captures(
            target, runner, {"delete_captures": sorted(older)},
            keep_anchor_capture=False, require_qualified=False,
        )
        _delete_cleanup_resources(runner, [], [], [], [], paths)
    except Exception as error:  # noqa: BLE001 - the backup already succeeded and is recorded
        print(f"older capture deletion skipped: {error}", file=sys.stderr)
        return {"status": "skipped", "deleted_captures": []}
    return {"status": "completed", "deleted_captures": sorted(older)}


def _retain_recovery_proof_captures(target) -> dict:
    """Delete the old qualified daily proof captures after a passed proof.

    Releases run the same rule through ``cleanup apply``, but a host can go
    weeks without a release while each daily proof adds a capture. This step
    never fails the proof: when another operation owns the runtime lock, it
    reports ``skipped`` and the next proof or release retries it.
    """
    runner = target.runner()
    run_id = f"proof-retention-{datetime.now(UTC):%Y%m%dt%H%M%S}"
    try:
        with runtime_lock(target, runner, "proof-retention", run_id):
            proofs = [
                name for name, kind in _state_root_entries(target, runner)
                if kind == "d" and _proof_capture(target, name)
            ]
            inventory = _select_proof_captures(target, runner, proofs)
            paths = _validated_cleanup_captures(target, runner, inventory)
            _delete_cleanup_resources(runner, [], [], [], [], paths)
    except Exception as error:  # noqa: BLE001 - the proof already passed and is recorded
        print(f"recovery proof capture retention skipped: {error}", file=sys.stderr)
        return {"status": "skipped", "deleted_captures": []}
    return {"status": "applied", "deleted_captures": inventory["delete_captures"]}


def _staging_previous_releasable(target, runner, state: dict, current: dict) -> bool:
    """Return whether staging may delete its previous generation.

    Staging is rebuilt from production snapshots, so once its active release
    is admitted and the gateway has left maintenance, the previous generation
    is no longer needed as a rollback target. It stays while the running
    generation is not the admitted active one, and while the maintenance
    marker exists: a staging abort, which still runs after admission when
    public ingress fails, requires that marker and returns to the previous
    generation. Production always keeps its previous generation.
    """
    if target.value["environment"] != "staging":
        return False
    generation = state.get("generation")
    if (
        not isinstance(generation, str)
        or not GENERATION_NAME.fullmatch(generation)
        or generation != current.get("generation")
    ):
        return False
    marker = f"{Path(target.value['state_directory']).parents[1]}/gateway/{target.name}/maintenance"
    if runner.run(["test", "!", "-e", marker], check=False).returncode:
        return False
    admission = f"{target.value['state_directory']}/generations/{generation}/admission.json"
    if runner.run(["test", "-f", admission], check=False).returncode:
        return False
    return not _unfinished_release_attempts(target, runner)


def _cleanup_inventory(target, runner, current: dict) -> dict:
    active = {item["name"] for item in current["volumes"].values()}
    state_path = f"{target.value['state_directory']}/active.json"
    state_result = runner.run(["cat", state_path], check=False)
    previous: set[str] = set()
    protected_networks: set[str] = set()
    protected_generations = {current["generation"]} if current.get("generation") else set()
    if state_result.returncode == 0:
        try:
            state = json.loads(state_result.stdout)
        except json.JSONDecodeError as error:
            raise RuntimeError("cleanup active state is invalid") from error
        if state.get("network"):
            protected_networks.add(state["network"])
        if not _staging_previous_releasable(target, runner, state, current):
            previous = set((state.get("previous") or {}).get("volumes", {}).values())
            previous_network = (state.get("previous") or {}).get("network")
            if previous_network:
                protected_networks.add(previous_network)
            previous_generation = (state.get("previous") or {}).get("generation")
            if previous_generation:
                protected_generations.add(previous_generation)
    historical_capture_generations = set(protected_generations)
    # Compose may reuse sidecars across rollback; their config labels still
    # reference candidate files even when the database has returned to baseline.
    prefix = f"{target.value['state_directory']}/generations/"
    suffix = "/compose.generation.json"
    # A target that sleeps has stopped cohort containers whose labels protect
    # exactly what running ones would: the recovery network and volumes the next
    # wake needs.  Only cohort services count, so exited one-shots (such as
    # odoo-upgrade) keep being cleaned up as before.
    cohort = set(target.value["services"].values())
    sleeps = target.value["lifecycle"]["mode"] == "on_demand"
    for container in current.get("containers", []):
        holds = container.get("State") == "running" or (
            sleeps and container.get("Service") in cohort
        )
        if not holds or not container.get("ID"):
            continue
        labels = json.loads(runner.run([
            "docker", "inspect", container["ID"], "--format", "{{json .Config.Labels}}",
        ]).stdout)
        for path in labels.get("com.docker.compose.project.config_files", "").split(","):
            if path.startswith(prefix) and path.endswith(suffix):
                generation = path.removeprefix(prefix).removesuffix(suffix)
                if not GENERATION_NAME.fullmatch(generation):
                    raise RuntimeError("running service generation label is invalid")
                protected_generations.add(generation)
                # The stable gateway can retain old Compose labels indefinitely.
                # Keep that provenance/config protected, without treating an
                # independently archived backup copy as current business data.
                if container.get("Service") != "gateway":
                    historical_capture_generations.add(generation)
                active.update(generation_volume_names(target, generation).values())
                protected_networks.add(f"{target.project}-{generation}-recovery")
    inventory = runner.run(
        [
            "docker",
            "volume",
            "ls",
            "--filter",
            f"label=com.unstaticlabs.runtime.target={target.name}",
            "--format",
            "{{.Name}}",
        ],
    )
    candidates = sorted(
        name for name in inventory.stdout.splitlines() if name and name not in active | previous
    )
    network_inventory = runner.run(
        [
            "docker",
            "network",
            "ls",
            "--filter",
            f"label=com.unstaticlabs.runtime.target={target.name}",
            "--format",
            "{{.Name}}",
        ],
    )
    network_candidates = sorted(
        name
        for name in network_inventory.stdout.splitlines()
        if name and name not in protected_networks
    )
    return {
        "protected_volumes": sorted(active | previous),
        "protected_networks": sorted(protected_networks),
        "protected_generations": sorted(protected_generations),
        "historical_capture_protected_generations": sorted(historical_capture_generations),
        "delete_volumes": candidates,
        "delete_networks": network_candidates,
        "delete_workspaces": _cleanup_workspaces(target, runner, protected_generations),
        **_cleanup_captures(target, runner),
    }


def _validated_cleanup_volume(target, runner, name: str, docker_root: str) -> dict:
    volume = _volume_inspect(runner, name)
    labels = volume.get("Labels")
    if not isinstance(labels, dict):
        raise RuntimeError(f"cleanup candidate labels are invalid: {name}")
    generation = labels.get("com.unstaticlabs.runtime.generation")
    role = labels.get("com.unstaticlabs.runtime.role")
    if (
        volume.get("Name") != name
        or volume.get("Driver") != "local"
        or labels.get("com.unstaticlabs.runtime.project") != target.project
        or labels.get("com.unstaticlabs.runtime.target") != target.name
        or not isinstance(generation, str)
        or not GENERATION_NAME.fullmatch(generation)
        or role not in target.value["volumes"]
    ):
        raise RuntimeError(f"cleanup candidate identity differs: {name}")
    expected_name = generation_volume_names(target, generation)[role]
    if name != expected_name:
        raise RuntimeError(f"cleanup candidate name differs: {name}")
    tier = target.value["volumes"][role]["tier"]
    storage_label = labels.get("com.unstaticlabs.runtime.storage-tier")
    options = volume.get("Options")
    mountpoint = volume.get("Mountpoint")
    managed_mountpoint = f"{docker_root}/volumes/{name}/_data"
    if tier == "database":
        database_path = generation_volume_path(target, generation, role)
        bind_options = {"device": database_path, "o": "bind", "type": "none"}
        if options == bind_options:
            if storage_label != tier:
                raise RuntimeError(f"cleanup database volume labels differ: {name}")
            path_probe = runner.run(
                ["find", database_path, "-mindepth", "0", "-maxdepth", "0", "-printf", "%y\\n"],
                check=False,
            )
            if path_probe.returncode or path_probe.stdout.strip() != "d":
                raise RuntimeError(f"cleanup database volume path is invalid: {name}")
            return {
                "name": name,
                "generation": generation,
                "database_path": database_path,
            }
        if options not in (None, {}) or mountpoint != managed_mountpoint or storage_label is not None:
            raise RuntimeError(f"cleanup legacy database volume differs: {name}")
        return {"name": name, "generation": generation, "database_path": None}
    if storage_label not in (None, tier):
        raise RuntimeError(f"cleanup volume labels differ: {name}")
    if options not in (None, {}) or mountpoint != managed_mountpoint:
        raise RuntimeError(f"cleanup managed volume differs: {name}")
    return {"name": name, "generation": generation, "database_path": None}


def _validated_cleanup_network(target, runner, name: str) -> dict[str, str]:
    raw = runner.run(
        ["docker", "network", "inspect", name, "--format", "{{json .}}"],
    ).stdout
    try:
        network = json.loads(raw)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"network inspection is invalid: {name}") from error
    if not isinstance(network, dict) or not isinstance(network.get("Labels"), dict):
        raise RuntimeError(f"network inspection is invalid: {name}")
    labels = network["Labels"]
    generation = labels.get("com.unstaticlabs.runtime.generation")
    expected_name = (
        f"{target.project}-{generation}-recovery"
        if isinstance(generation, str) and GENERATION_NAME.fullmatch(generation)
        else None
    )
    if (
        network.get("Name") != name
        or network.get("Driver") != "bridge"
        or labels.get("com.unstaticlabs.runtime.project") != target.project
        or labels.get("com.unstaticlabs.runtime.target") != target.name
        or name != expected_name
    ):
        raise RuntimeError(f"cleanup network identity differs: {name}")
    return {"name": name, "generation": generation}


def _validated_cleanup_containers(
    target,
    runner,
    volumes: list[dict],
    networks: list[dict],
    protected_volumes: set[str],
    protected_networks: set[str],
) -> list[str]:
    """Select only Compose containers bound to validated stale generations."""
    candidates = {item["name"]: item["generation"] for item in volumes}
    candidate_networks = {item["name"]: item["generation"] for item in networks}
    candidate_generations = set(candidates.values()) | set(candidate_networks.values())
    attached = runner.run([
        "docker", "ps", "-a", "--no-trunc", "--filter",
        f"label=com.docker.compose.project={target.project}", "--format", "{{.ID}}",
    ])
    identifiers = {line for line in attached.stdout.splitlines() if line}
    validated = []
    for identifier in sorted(identifiers):
        try:
            container = json.loads(runner.run(
                ["docker", "inspect", identifier, "--format", "{{json .}}"],
            ).stdout)
        except json.JSONDecodeError as error:
            raise RuntimeError("cleanup candidate container inspection is invalid") from error
        labels = (container.get("Config") or {}).get("Labels")
        mounts = container.get("Mounts")
        if not isinstance(labels, dict) or not isinstance(mounts, list):
            raise RuntimeError("cleanup candidate container inspection is invalid")
        mounted = {
            item.get("Name") for item in mounts
            if isinstance(item, dict) and item.get("Type") == "volume"
        }
        attached_networks = set((container.get("NetworkSettings") or {}).get("Networks") or {})
        config_files = {
            item for item in labels.get(
                "com.docker.compose.project.config_files", "",
            ).split(",") if item
        }
        prefix = f"{target.value['state_directory']}/generations/"
        suffix = "/compose.generation.json"
        generations = {
            path.removeprefix(prefix).removesuffix(suffix)
            for path in config_files
            if path.startswith(prefix) and path.endswith(suffix)
        }
        selected = generations & candidate_generations
        if not selected:
            continue
        if labels.get("com.docker.compose.service") == "gateway":
            raise RuntimeError("cleanup refuses the stable gateway")
        generation = next(iter(selected)) if len(selected) == 1 else None
        expected_overlay = f"{prefix}{generation}{suffix}"
        if (
            container.get("Id") != identifier
            or labels.get("com.docker.compose.project") != target.project
            or not labels.get("com.docker.compose.service")
            or generations != {generation}
            or expected_overlay not in config_files
            or mounted & protected_volumes
            or attached_networks & protected_networks
        ):
            raise RuntimeError("cleanup candidate container ownership differs")
        validated.append(identifier)
    return validated


def _validated_cleanup_resources(
    target, runner, inventory: dict,
) -> tuple[list[str], list[dict], list[str]]:
    docker_root = runner.run(
        ["docker", "info", "--format", "{{.DockerRootDir}}"],
    ).stdout.strip().rstrip("/")
    if not docker_root.startswith("/") or docker_root == "/" or str(Path(docker_root)) != docker_root:
        raise RuntimeError("Docker root directory is invalid")
    volumes = [
        _validated_cleanup_volume(target, runner, name, docker_root)
        for name in inventory["delete_volumes"]
    ]
    networks = [
        _validated_cleanup_network(target, runner, name)
        for name in inventory["delete_networks"]
    ]
    containers = _validated_cleanup_containers(
        target,
        runner,
        volumes,
        networks,
        set(inventory["protected_volumes"]),
        set(inventory["protected_networks"]),
    )
    generations_root = f"{target.value['state_directory']}/generations"
    for workspace in inventory["delete_workspaces"]:
        relative = workspace.removeprefix(generations_root + "/")
        parts = relative.split("/")
        if (
            workspace == relative
            or len(parts) != 2
            or not GENERATION_NAME.fullmatch(parts[0])
            or parts[1] != "work"
        ):
            raise RuntimeError(f"cleanup workspace path is invalid: {workspace}")
        probe = runner.run(
            ["find", workspace, "-mindepth", "0", "-maxdepth", "0", "-printf", "%y\\n"],
            check=False,
        )
        if probe.returncode or probe.stdout.strip() != "d":
            raise RuntimeError(f"cleanup workspace became invalid: {workspace}")
        _assert_capture_unmounted(runner, workspace)
        _assert_capture_not_bound(runner, workspace)
    return containers, volumes, networks


def _validated_cleanup_captures(
    target, runner, inventory: dict, *, keep_anchor_capture: bool = True,
    require_qualified: bool = True,
) -> list[str]:
    """Re-check every capture directory immediately before deletion."""
    state_root = target.value["state_directory"]
    paths = []
    for run_id in inventory["delete_captures"]:
        if _capture_attempt(target, run_id) is None and not _proof_capture(target, run_id):
            raise RuntimeError(f"cleanup capture identity is invalid: {run_id}")
        if keep_anchor_capture and target.value["environment"] == "production" and _proof_capture(target, run_id):
            if _usable_recovery_anchor(target, runner)["run_id"] == run_id:
                raise RuntimeError("cleanup cannot delete the last full usable recovery anchor capture")
        path = f"{state_root}/{run_id}"
        probe = runner.run(
            ["find", path, "-mindepth", "0", "-maxdepth", "0", "-printf", "%y\\n"],
            check=False,
        )
        if probe.returncode or probe.stdout.strip() != "d":
            raise RuntimeError(f"cleanup capture became invalid: {path}")
        if require_qualified and _qualified_capture(target, runner, run_id) is None:
            raise RuntimeError(f"cleanup capture is not qualified: {run_id}")
        _assert_capture_unmounted(runner, path)
        _assert_capture_not_bound(runner, path)
        paths.append(path)
    return paths


def _delete_cleanup_resources(
    runner,
    containers: list[str],
    volumes: list[dict],
    networks: list[dict],
    workspaces: list[str],
    captures: list[str] | tuple[str, ...] = (),
) -> None:
    for identifier in containers:
        runner.run(["docker", "rm", "--force", identifier])
    for item in volumes:
        runner.run(["docker", "volume", "rm", item["name"]])
        if item["database_path"] is not None:
            runner.run(
                ["find", item["database_path"], "-xdev", "-mindepth", "1", "-delete"],
            )
            runner.run(["rmdir", "--", item["database_path"]])
    for name in networks:
        runner.run(["docker", "network", "rm", name["name"]])
    for workspace in workspaces:
        runner.run(["rm", "-rf", "--", workspace])
    for capture in captures:
        runner.run(["rm", "-rf", "--", capture])


def _cleanup_plan(target, inventory: dict, retention_plan: dict | None) -> dict:
    return {
        "schema": "usl-cleanup-plan/v1",
        "target": target.name,
        **inventory,
        "backup_retention": retention_plan,
    }


def cleanup_command(arguments: argparse.Namespace) -> int:
    target = load_target(arguments.target, arguments.targets)
    runner = target.runner()
    retention_image = None
    if arguments.action in {"retire-plan", "retire-apply"}:
        plan = _retire_legacy_capture(arguments, target, runner)
        print(json.dumps(plan, indent=None if arguments.json else 2, sort_keys=True))
        return 0
    if arguments.action == "apply":
        if arguments.confirm != target.name:
            raise RuntimeError("cleanup apply requires exact --confirm")
        run_id = f"cleanup-{datetime.now(UTC):%Y%m%dt%H%M%S}"
        with runtime_lock(target, runner, "cleanup", run_id):
            current = _inspect_runtime_or_admitted(target, runner)
            inventory = _cleanup_inventory(target, runner, current)
            retention_plan = None
            if target.value["environment"] == "production" and not getattr(
                arguments, "runtime_only", False,
            ):
                release, _release_sha, _release_raw = _release(target, runner, None)
                _secret_file(target, runner)
                retention_image = _operations_image(release)
                retention_plan = _run_cohort(
                    target, runner, retention_image, "retention-plan", [],
                    volumes=current["volumes"],
                )
            containers, volumes, networks = _validated_cleanup_resources(
                target, runner, inventory,
            )
            captures = _validated_cleanup_captures(target, runner, inventory)
            if any(item["database_path"] is not None for item in volumes):
                database_source, _available = _filesystem_capacity(
                    runner, target.value["storage"]["tiers"]["database"]["path"],
                )
                bulk_source, _available = _filesystem_capacity(
                    runner, target.value["storage"]["tiers"]["bulk"]["path"],
                )
                if database_source == bulk_source and not _declared_single_disk_on_root(
                    target, runner,
                ):
                    raise RuntimeError("cleanup database tier is not local NVMe")
            _delete_cleanup_resources(
                runner, containers, volumes, networks, inventory["delete_workspaces"], captures,
            )
            if retention_image is not None:
                retention_plan = _run_cohort(
                    target,
                    runner,
                    retention_image,
                    "retention-apply",
                    [],
                    volumes=current["volumes"],
                )
            plan = _cleanup_plan(target, inventory, retention_plan)
        plan["status"] = "applied"
    else:
        current = _inspect_runtime_or_admitted(target, runner)
        inventory = _cleanup_inventory(target, runner, current)
        retention_plan = None
        if target.value["environment"] == "production" and not getattr(
            arguments, "runtime_only", False,
        ):
            release, _release_sha, _release_raw = _release(target, runner, None)
            _secret_file(target, runner)
            retention_image = _operations_image(release)
            retention_plan = _run_cohort(
                target, runner, retention_image, "retention-plan", [],
                volumes=current["volumes"],
            )
        plan = _cleanup_plan(target, inventory, retention_plan)
        plan["status"] = "planned"
    print(json.dumps(plan, indent=None if arguments.json else 2, sort_keys=True))
    return 0


def _reconcile_production_pocketid(target, runner, identity) -> dict:
    """Restore environment-owned identity after production neutralization."""
    container = runner.run(compose_command(
        identity, ["ps", "--quiet", target.value["services"]["odoo"]],
    )).stdout.strip()
    if not container or "\n" in container:
        raise RuntimeError("production identity requires one running Odoo container")
    program = r"""
import base64
import hashlib
import json
import os
import secrets

import requests

applied = env["auth.oauth.provider"]._usl_pocketid_apply_environment()
provider = env.ref("usl_pocketid.provider_pocketid").sudo()
if not applied or not provider.enabled:
    raise RuntimeError("Production Pocket ID is not enabled")
if provider.client_id != os.environ["USL_POCKET_ID_CLIENT_ID"]:
    raise RuntimeError("Production Pocket ID client differs from runtime")
if provider.usl_public_base_url.rstrip("/") != os.environ["USL_POCKET_ID_ODOO_BASE_URL"].rstrip("/"):
    raise RuntimeError("Production Pocket ID callback origin differs from runtime")




authorization, client_secret = synthetic_client_probe(
    os.environ['USL_POCKET_ID_CLIENT_ID'], os.environ['USL_POCKET_ID_CLIENT_SECRET'],
    os.environ['USL_POCKET_ID_ODOO_BASE_URL'].rstrip('/') + '/auth_oauth/signin',
    provider.usl_token_auth_method,
)
if not authorization or not client_secret:
    raise RuntimeError('Production Pocket ID client admission failed')

env.cr.commit()
print("USL_PRODUCTION_POCKET_ID=" + json.dumps({
    "client_id": provider.client_id,
    "issuer": provider.usl_oidc_issuer,
    "odoo_base_url": provider.usl_public_base_url,
    "enabled": provider.enabled,
    "authorization_accepted": authorization,
    "client_secret_accepted": client_secret,
    "status": "passed",
}, sort_keys=True))
"""
    program = CLIENT_PROBE_SCRIPT + program
    result = runner.run([
        "docker", "exec", "--interactive", container,
        "odoo", "shell", "--config=/etc/odoo/odoo.conf",
        f"--database={target.value['databases']['odoo']['name']}",
        "--no-http", "--max-cron-threads=0",
    ], input_text=program)
    for line in reversed(result.stdout.splitlines()):
        if line.startswith("USL_PRODUCTION_POCKET_ID="):
            value = json.loads(line.split("=", 1)[1])
            if value.get("status") == "passed" and value.get("enabled") is True:
                return value
    raise RuntimeError("production Pocket ID returned no admission evidence")


def _activate_quarantined_release(target, runner, arguments, release: dict) -> dict:
    """Cross the production side-effect boundary for one exact generation."""
    if target.value["environment"] != "production":
        raise RuntimeError("release activation is production-only")
    attempt = _release_attempt(arguments.attempt_id, release["identity"])
    if not arguments.quarantine_receipt or not arguments.maintenance_receipt:
        raise RuntimeError(
            "release activation requires quarantine and maintenance receipts",
        )
    runtime = inspect_runtime(target, runner)
    active = runtime.get("active_state")
    generation = runtime.get("generation")
    if not isinstance(active, dict) or not isinstance(generation, str):
        raise RuntimeError("production has no quarantined candidate generation")
    if active.get("snapshot") != arguments.snapshot:
        raise RuntimeError("production activation snapshot differs")
    active_release = validate_release(json.loads(
        _read_path(target, runner, Path(active.get("release_manifest", ""))),
    ))
    if active_release.get("identity") != release["identity"]:
        raise RuntimeError("production activation release differs")
    generation_root = f"{target.value['state_directory']}/generations/{generation}"
    attempt_path = f"{target.value['state_directory']}/attempts/{attempt}/claim.json"
    try:
        claim = _release_attempt_claim(
            json.loads(_read_path(target, runner, Path(attempt_path))),
            target=target,
            attempt=attempt,
            release=release["identity"],
        )
    except json.JSONDecodeError as error:
        raise RuntimeError("release attempt claim is invalid") from error
    quarantine_path = f"{generation_root}/quarantine.json"
    if str(arguments.quarantine_receipt) != quarantine_path:
        raise RuntimeError("production quarantine receipt path differs")
    quarantine = _validate_release_boundary_receipt(
        json.loads(_read_path(target, runner, arguments.quarantine_receipt)),
        schema="usl-release-quarantine/v1",
        status="quarantined",
        target=target,
        attempt=attempt,
        release=release["identity"],
    )
    if quarantine["schema"].endswith("/v1"):
        raise RuntimeError("legacy v1 quarantine is audit-only and cannot be activated")
    _require_same_attempt_boundary(
        claim,
        quarantine,
        generation=generation,
        snapshot=arguments.snapshot,
    )
    maintenance = _maintenance_receipt(
        json.loads(_read_path(target, runner, arguments.maintenance_receipt)),
        target=target.name,
        attempt=attempt,
        required_endpoints=_required_maintenance_endpoints(target),
    )
    if datetime.fromisoformat(maintenance["observed_at"].replace("Z", "+00:00")) > datetime.fromisoformat(
        quarantine["quarantined_at"].replace("Z", "+00:00"),
    ):
        raise RuntimeError("production quarantine predates maintenance admission")

    admission_path = f"{generation_root}/admission.json"
    forward_path = f"{generation_root}/activation-started.json"
    existing = runner.run(["cat", admission_path], check=False)
    if existing.returncode == 0:
        admission = _validate_release_boundary_receipt(
            json.loads(existing.stdout),
            schema="usl-release-admission/v1",
            status="admitted",
            target=target,
            attempt=attempt,
            release=release["identity"],
        )
        _require_same_attempt_boundary(
            claim,
            admission,
            generation=generation,
            snapshot=arguments.snapshot,
        )
        try:
            forward = _validate_forward_only_receipt(
                json.loads(_read_path(target, runner, Path(forward_path))),
                target=target,
                attempt=attempt,
                release=release["identity"],
                snapshot=arguments.snapshot,
                generation=generation,
                operation_bundle_sha256=claim["operation_bundle_sha256"],
            )
        except json.JSONDecodeError as error:
            raise RuntimeError("release forward-only receipt is invalid") from error
        return {
            "schema": "usl-production-release-activation/v1",
            "target": target.name,
            "attempt": attempt,
            "release": release["identity"],
            "generation": generation,
            "forward_only": {"path": forward_path, **forward},
            "admission": {"path": admission_path, **admission},
            "status": "already-activated",
        }

    identity = runtime["compose"]
    overlay = f"{generation_root}/compose.generation.json"
    if overlay not in identity["compose_files"]:
        raise RuntimeError("production generation overlay is unavailable")
    volumes = {role: item["name"] for role, item in runtime["volumes"].items()}
    network = target.value["compose"]["default_network"]
    existing_forward = runner.run(["cat", forward_path], check=False)
    if existing_forward.returncode == 0:
        try:
            forward = _validate_forward_only_receipt(
                json.loads(existing_forward.stdout),
                target=target,
                attempt=attempt,
                release=release["identity"],
                snapshot=arguments.snapshot,
                generation=generation,
                operation_bundle_sha256=claim["operation_bundle_sha256"],
            )
        except json.JSONDecodeError as error:
            raise RuntimeError("release forward-only receipt is invalid") from error
    else:
        forward = _forward_only_receipt(
            target=target,
            attempt=attempt,
            release=release["identity"],
            snapshot=arguments.snapshot,
            generation=generation,
            operation_bundle_sha256=claim["operation_bundle_sha256"],
        )
        _write_remote(
            target,
            runner,
            forward_path,
            json.dumps(forward, indent=2, sort_keys=True) + "\n",
            "0444",
        )
    activation = _run_production_boundary_script(
        target,
        runner,
        release,
        network,
        volumes,
        "production_activate.py",
        release["identity"],
        "USL_PRODUCTION_ACTIVATION=",
    )
    activation["side_effect_admission"] = _admit_production_side_effects(
        target, runner, release, network, volumes,
    )
    images = _runtime_images(runner, identity)
    _write_remote(
        target,
        runner,
        overlay,
        _generation_overlay(
            volumes,
            release,
            set(images) | {"odoo-upgrade"},
            target.value["ingress"],
            sign_secret_root=f"{generation_root}/sign-secrets",
            service_names=target.value["services"],
            deployment_identity={
                "USL_DEPLOYMENT_ENV": target.value["environment"],
                "USL_RELEASE_COMMIT": release["source"]["commit"],
                "USL_GITOPS_COMMIT": claim["gitops_commit"] or "Unknown",
                "USL_DEPLOYMENT_GENERATION": generation,
                "USL_RELEASE_MANIFEST_SHA256": hashlib.sha256(json.dumps(release, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            },
        ),
    )
    runner.run(
        compose_command(
            identity,
            [
                "up", "--detach", "--wait", "--force-recreate", "--no-deps",
                *[target.value["services"][role] for role in BACKUP_WRITER_SERVICE_ROLES],
            ],
        ),
    )
    activation["pocket_id_admission"] = _reconcile_production_pocketid(target, runner, identity)
    health = _gate(health_command, target, arguments.targets)
    smoke = _gate(smoke_command, target, arguments.targets)
    receipt = {
        **{key: quarantine[key] for key in (
            "target", "attempt", "release", "snapshot", "generation",
            "control_validation_sha256", "operation_bundle_sha256",
            "runtime_evidence_sha256",
        )},
        "schema": "usl-release-admission/v2",
        "health_sha256": hashlib.sha256(
            json.dumps(health, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest(),
        "smoke_sha256": hashlib.sha256(
            json.dumps(smoke, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest(),
        "admitted_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "status": "admitted",
    }
    receipt["sha256"] = hashlib.sha256(
        json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode(),
    ).hexdigest()
    _write_remote(
        target, runner, admission_path,
        json.dumps(receipt, indent=2, sort_keys=True) + "\n", "0444",
    )
    return {
        "schema": "usl-production-release-activation/v1",
        "target": target.name,
        "attempt": attempt,
        "release": release["identity"],
        "generation": generation,
        "forward_only": {"path": forward_path, **forward},
        "production_activation": activation,
        "health": health,
        "smoke": smoke,
        "admission": {"path": admission_path, **receipt},
        "status": "activated",
    }


def release_command(arguments: argparse.Namespace) -> int:
    target = load_target(arguments.target, arguments.targets)
    runner = target.runner()
    state_path = f"{target.value['state_directory']}/release-state.json"
    if arguments.action == "baseline-check":
        runtime = inspect_runtime(target, runner)
        release, _release_sha256, _release_raw = _release(target, runner, None)
        value = _legacy_staging_baseline(target, runner, runtime, release)
        print(json.dumps(value, indent=None if arguments.json else 2, sort_keys=True))
        return 0
    if arguments.action == "resume-staging":
        if target.value["environment"] != "staging" or not (
            arguments.backup_receipt or arguments.quiescence_receipt
        ):
            raise RuntimeError("staging writer resume requires exact quiescence evidence")
        attempt = str(arguments.attempt_id or "")
        services = [target.value["services"][role] for role in BACKUP_WRITER_SERVICE_ROLES]
        try:
            if arguments.quiescence_receipt:
                quiescence = _validate_backup_quiescence_receipt(
                    json.loads(_read_path(target, runner, arguments.quiescence_receipt)),
                    target=target.name, run_id=attempt, services=services,
                )
                backup_sha256 = None
            else:
                backup = _backup_run_receipt(
                    json.loads(_read_path(target, runner, arguments.backup_receipt)),
                    target=target.name,
                    run_id=attempt,
                    require_quiesced=True,
                    expected_writer_services=services,
                )
                quiescence = backup["quiescence"]
                backup_sha256 = backup["sha256"]
        except json.JSONDecodeError as error:
            raise RuntimeError("staging writer resume receipt is invalid") from error
        _recover_interrupted_backup_lock(
            target, runner, run_id=attempt, quiescence=quiescence,
        )
        with runtime_lock(target, runner, "resume-staging", attempt):
            runtime = inspect_runtime(target, runner)
            baseline = quiescence["baseline_runtime_sha256"]
            if _runtime_cas_sha256(target, runner, runtime) != baseline:
                raise RuntimeError("staging writer resume baseline differs")
            services = quiescence["writer_services"]
            runner.run(compose_command(
                runtime["compose"],
                ["up", "--detach", "--wait", "--no-recreate", "--no-deps", *services],
            ))
            resumed = inspect_runtime(target, runner)
            if _runtime_cas_sha256(target, runner, resumed) != baseline:
                raise RuntimeError("staging writer resume changed the runtime baseline")
        value = {
            "schema": "usl-staging-writer-resume/v1",
            "target": target.name,
            "attempt": attempt,
            "backup_receipt_sha256": backup_sha256,
            "quiescence_receipt_sha256": quiescence["sha256"],
            "baseline_runtime_sha256": baseline,
            "services": services,
            "resumed_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "status": "resumed",
        }
        value["sha256"] = hashlib.sha256(json.dumps(
            value, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        print(json.dumps(value, indent=None if arguments.json else 2, sort_keys=True))
        return 0
    if arguments.action == "prepare":
        if not arguments.candidate_release:
            raise RuntimeError("release prepare requires a candidate release")
        try:
            release = validate_release(json.loads(
                _read_path(target, runner, arguments.candidate_release),
            ))
        except (json.JSONDecodeError, ReleaseManifestError) as error:
            raise RuntimeError("candidate release manifest is invalid") from error
        if release.get("schema") != "usl-release/v3":
            raise RuntimeError("release prepare requires a v3 candidate")
        attempt = _release_attempt(arguments.attempt_id, release["identity"])
        if not arguments.upgrade_plan:
            raise RuntimeError("release prepare requires an exact upgrade plan")
        try:
            plan_value = json.loads(_read_path(target, runner, arguments.upgrade_plan))
            prepared_plan = _validated_release_upgrade_plan(target, plan_value, release)
        except (json.JSONDecodeError, ModuleReleaseError, PlanEvidenceError) as error:
            raise RuntimeError("release prepare upgrade plan is invalid") from error
        current = inspect_runtime(target, runner)
        value = _prepare_release_candidate(
            target,
            runner,
            release,
            current,
            upgrade_plan_sha256=prepared_plan["sha256"],
        )
        value["attempt"] = attempt
        value["prepared_at"] = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        value["sha256"] = hashlib.sha256(
            json.dumps(value, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest()
        print(json.dumps(value, indent=None if arguments.json else 2, sort_keys=True))
        return 0
    if arguments.action == "staging-reset-intent":
        if target.value["environment"] != "staging":
            raise RuntimeError("staging reset intent is staging-only")
        if not arguments.candidate_release or not arguments.prepare_receipt:
            raise RuntimeError(
                "staging reset intent requires production candidate and prepare receipt",
            )
        try:
            production_release = validate_release(json.loads(
                _read_path(target, runner, arguments.candidate_release),
            ))
        except (json.JSONDecodeError, ReleaseManifestError) as error:
            raise RuntimeError("staging reset intent candidate is invalid") from error
        production_attempt = _release_attempt(
            arguments.attempt_id, production_release["identity"],
        )
        try:
            production_prepare = _prepare_receipt(
                json.loads(_read_path(target, runner, arguments.prepare_receipt)),
                target="production",
                attempt=production_attempt,
                release=production_release["identity"],
            )
        except json.JSONDecodeError as error:
            raise RuntimeError("staging reset intent preparation is invalid") from error
        if production_prepare["gitops_commit"] is None:
            raise RuntimeError("staging reset intent has no immutable GitOps commit")
        staging_runtime = inspect_runtime(target, runner)
        staging_release, _staging_sha, _staging_raw = _release(target, runner, None)
        value = {
            "schema": "usl-staging-reset-intent/v1",
            "staging_target": target.name,
            "staging_baseline_generation": staging_runtime.get("generation"),
            "staging_baseline_release": staging_release["identity"],
            "staging_baseline_runtime_sha256": _runtime_cas_sha256(
                target, runner, staging_runtime,
            ),
            "production_attempt": production_attempt,
            "production_release": production_release["identity"],
            "gitops_commit": production_prepare["gitops_commit"],
            "production_prepare_receipt_sha256": production_prepare["sha256"],
            "production_upgrade_plan_sha256": production_prepare["upgrade_plan_sha256"],
            "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "status": "planned",
        }
        value["sha256"] = hashlib.sha256(json.dumps(
            value, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        output = arguments.output or Path(
            f"{target.value['state_directory']}/reset-intents/{production_attempt}.json",
        )
        runner.run([
            "install", "-d", "-m", "0700", str(Path(str(output)).parent),
        ])
        existing = runner.run(["cat", str(output)], check=False)
        if existing.returncode == 0:
            try:
                existing_value = _staging_reset_intent_receipt(
                    json.loads(existing.stdout),
                    target=target,
                    admission={
                        "attempt": production_attempt,
                        "release": production_release["identity"],
                    },
                )
            except json.JSONDecodeError as error:
                raise RuntimeError("existing staging reset intent is invalid") from error
            stable = set(value) - {"created_at", "sha256"}
            if any(existing_value.get(key) != value[key] for key in stable):
                raise RuntimeError("existing staging reset intent differs")
            print(json.dumps(
                {"path": str(output), **existing_value},
                indent=None if arguments.json else 2, sort_keys=True,
            ))
            return 0
        _write_remote(
            target, runner, str(output),
            json.dumps(value, indent=2, sort_keys=True) + "\n", "0444",
        )
        print(json.dumps(
            {"path": str(output), **value},
            indent=None if arguments.json else 2,
            sort_keys=True,
        ))
        return 0
    if arguments.action == "staging-checkpoint":
        if target.value["environment"] != "staging":
            raise RuntimeError("staging checkpoint is staging-only")
        if not all((
            arguments.candidate_release,
            arguments.upgrade_plan,
            arguments.prepare_receipt,
            arguments.maintenance_receipt,
            arguments.backup_receipt,
        )):
            raise RuntimeError(
                "staging checkpoint requires candidate, plan, prepare, maintenance, and backup receipts",
            )
        try:
            release = validate_release(json.loads(
                _read_path(target, runner, arguments.candidate_release),
            ))
            plan = _validated_release_upgrade_plan(
                target,
                json.loads(_read_path(target, runner, arguments.upgrade_plan)),
                release,
            )
        except (json.JSONDecodeError, ReleaseManifestError, ModuleReleaseError, PlanEvidenceError) as error:
            raise RuntimeError("staging checkpoint release evidence is invalid") from error
        attempt = _release_attempt(arguments.attempt_id, release["identity"])
        try:
            prepared = _prepare_receipt(
                json.loads(_read_path(target, runner, arguments.prepare_receipt)),
                target=target.name,
                attempt=attempt,
                release=release["identity"],
            )
            maintenance = _maintenance_receipt(
                json.loads(_read_path(target, runner, arguments.maintenance_receipt)),
                target=target.name,
                attempt=attempt,
                required_endpoints=_required_maintenance_endpoints(target),
            )
            backup = _backup_run_receipt(
                json.loads(_read_path(target, runner, arguments.backup_receipt)),
                target=target.name,
                run_id=attempt,
                require_quiesced=True,
                expected_writer_services=[
                    target.value["services"][role]
                    for role in BACKUP_WRITER_SERVICE_ROLES
                ],
            )
        except json.JSONDecodeError as error:
            raise RuntimeError("staging checkpoint input receipt is invalid") from error
        if prepared["upgrade_plan_sha256"] != plan["sha256"]:
            raise RuntimeError("staging checkpoint plan differs from preparation")
        prepared_at = datetime.fromisoformat(prepared["prepared_at"].replace("Z", "+00:00"))
        maintenance_at = datetime.fromisoformat(maintenance["observed_at"].replace("Z", "+00:00"))
        capture_at = datetime.fromisoformat(backup["capture"]["created_at"].replace("Z", "+00:00"))
        if maintenance_at < prepared_at or capture_at < maintenance_at:
            raise RuntimeError("staging checkpoint phase ordering differs")
        active_release, _active_sha, _active_raw = _release(target, runner, None)
        if backup["capture"]["release"]["identity"] != active_release["identity"]:
            raise RuntimeError("staging checkpoint does not describe the active release")
        runtime = inspect_runtime(target, runner)
        image = _operations_image(active_release)
        verified = _run_cohort(
            target,
            runner,
            image,
            "verify",
            ["--durable-snapshot", backup["qualification"]["durable_snapshot_id"]],
            volumes=runtime["volumes"],
        )
        if (
            verified.get("status") != "verified"
            or verified.get("target") != "staging"
            or verified.get("cohort_schema") != RECOVERY_COHORT_SCHEMA
            or verified.get("durable_snapshot_id")
            != backup["qualification"]["durable_snapshot_id"]
            or verified.get("cache_snapshot_id")
            != backup["qualification"]["cache_snapshot_id"]
        ):
            raise RuntimeError("staging checkpoint verification differs")
        value = {
            "schema": "usl-staging-checkpoint/v1",
            "target": target.name,
            "attempt": attempt,
            "candidate_release": release["identity"],
            "snapshot": verified["durable_snapshot_id"],
            "cache_snapshot": verified["cache_snapshot_id"],
            "baseline_generation": runtime.get("generation"),
            "baseline_release": active_release["identity"],
            "baseline_runtime_sha256": _runtime_cas_sha256(target, runner, runtime),
            "upgrade_plan_sha256": plan["sha256"],
            "prepare_receipt_sha256": prepared["sha256"],
            "maintenance_receipt_sha256": maintenance["sha256"],
            "resources_sha256": hashlib.sha256(json.dumps(
                backup["capture"]["resources"], sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest(),
            "controls_sha256": hashlib.sha256(json.dumps(
                backup["capture"]["controls"], sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest(),
            "checkpointed_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "status": "checkpointed",
        }
        if (
            backup["quiescence"]["baseline_runtime_sha256"]
            != value["baseline_runtime_sha256"]
        ):
            raise RuntimeError("staging checkpoint baseline differs from quiescence")
        value["sha256"] = hashlib.sha256(json.dumps(
            value, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        checkpoint_root = f"{target.value['state_directory']}/checkpoints/{attempt}"
        runner.run([
            "install", "-d", "-m", "0700",
            f"{target.value['state_directory']}/checkpoints",
        ])
        path = f"{checkpoint_root}/receipt.json"
        if runner.run(["mkdir", checkpoint_root], check=False).returncode:
            existing = runner.run(["cat", path], check=False)
            if existing.returncode:
                raise RuntimeError("staging checkpoint attempt is incomplete")
            try:
                existing_value = _staging_checkpoint_receipt(
                    json.loads(existing.stdout), target=target, attempt=attempt,
                    release=release["identity"],
                )
            except json.JSONDecodeError as error:
                raise RuntimeError("existing staging checkpoint is invalid") from error
            stable = set(value) - {"checkpointed_at", "sha256"}
            if any(existing_value.get(key) != value[key] for key in stable):
                raise RuntimeError("existing staging checkpoint differs")
            print(json.dumps(
                {"path": path, **existing_value},
                indent=None if arguments.json else 2, sort_keys=True,
            ))
            return 0
        _write_remote(
            target, runner, path,
            json.dumps(value, indent=2, sort_keys=True) + "\n", "0444",
        )
        print(json.dumps(
            {"path": path, **value}, indent=None if arguments.json else 2, sort_keys=True,
        ))
        return 0
    if arguments.action == "status":
        value = observe_release_status(target, runner)
        print(json.dumps(value, indent=None if arguments.json else 2, sort_keys=True))
        return 0
    if arguments.action == "abort":
        if not arguments.attempt_id:
            raise RuntimeError("release abort requires the exact attempt identity")
        state = runner.run(["cat", state_path], check=False)
        controller_state = None
        if state.returncode == 0:
            try:
                controller_state = abort_release_state(parse_release_state(state.stdout))
            except ReleaseControllerError as error:
                raise RuntimeError(str(error)) from error
        run_id = f"abort-{datetime.now(UTC):%Y%m%dt%H%M%S}"
        with runtime_lock(target, runner, "release-abort", run_id):
            rollback = _abort_to_previous_generation(
                target,
                runner,
                arguments.targets,
                attempt=arguments.attempt_id,
                gitops_commit=getattr(arguments, "gitops_commit", None),
            )
            # Recovery has proved the baseline. Preserve the failed claim as history
            # and allow the same immutable release inputs to be retried.
            attempt_root = f"{target.value['state_directory']}/attempts/{arguments.attempt_id}"
            archived_root = f"{target.value['state_directory']}/aborted-attempts/{arguments.attempt_id}-{time.time_ns()}"
            runner.run(["install", "-d", "-m", "0700", str(Path(archived_root).parent)])
            runner.run(["mv", "--", attempt_root, archived_root])
        if controller_state is not None:
            _write_remote(
                target,
                runner,
                state_path,
                json.dumps(controller_state, indent=2, sort_keys=True) + "\n",
            )
        value = {**rollback, "controller_state": controller_state}
        print(json.dumps(value, indent=None if arguments.json else 2, sort_keys=True))
        return 0
    if arguments.action == "notify":
        value = _notify_release(target, runner, arguments.release_id or "")
        print(json.dumps(value, indent=None if arguments.json else 2, sort_keys=True))
        return 0
    if arguments.action == "announcements":
        value = _audit_announcements(target, runner)
        print(json.dumps(value, indent=None if arguments.json else 2, sort_keys=True))
        return 0
    if arguments.action == "activate":
        if not arguments.snapshot or not arguments.candidate_release:
            raise RuntimeError(
                "release activation requires snapshot and candidate release",
            )
        try:
            release = validate_release(json.loads(
                _read_path(target, runner, arguments.candidate_release),
            ))
        except (json.JSONDecodeError, ReleaseManifestError) as error:
            raise RuntimeError("release activation candidate is invalid") from error
        value = _activate_quarantined_release(target, runner, arguments, release)
        print(json.dumps(value, indent=None if arguments.json else 2, sort_keys=True))
        return 0
    if arguments.action == "plan":
        if arguments.attest:
            if target.value["environment"] != "staging":
                raise RuntimeError("only staging may attest an upgrade plan")
            if not arguments.upgrade_plan or not arguments.snapshot or not arguments.candidate_release:
                raise RuntimeError("plan attestation requires upgrade plan, snapshot, and candidate release")
            try:
                plan = validate_upgrade_plan(json.loads(_read_path(target, runner, arguments.upgrade_plan)))
            except (json.JSONDecodeError, ModuleReleaseError) as error:
                raise RuntimeError("unsigned staging upgrade plan is invalid") from error
            candidate_raw = _read_path(target, runner, arguments.candidate_release)
            try:
                candidate = validate_release(json.loads(candidate_raw))
            except (ValueError, json.JSONDecodeError) as error:
                raise RuntimeError("candidate release manifest is invalid") from error
            if candidate.get("identity") != plan["candidate_release"]:
                raise RuntimeError("staging plan targets another candidate release")
            runtime = inspect_runtime(target, runner)
            generation = runtime.get("generation")
            if not isinstance(generation, str) or not generation.startswith("g"):
                raise RuntimeError("staging has no admitted generation to attest")
            health = _gate(health_command, target, arguments.targets)
            smoke = _gate(smoke_command, target, arguments.targets)
            evidence = sign_upgrade_plan(
                plan,
                Path(target.value["plan_signing"]["private_key"]),
                snapshot=arguments.snapshot,
                generation=generation,
                health=health,
                smoke=smoke,
            )
            output = arguments.output or arguments.upgrade_plan
            _write_remote(target, runner, str(output), json.dumps(evidence, indent=2, sort_keys=True) + "\n", "0644")
            print(json.dumps({"schema": evidence["schema"], "path": str(output), "plan_sha256": plan["sha256"], "generation": generation, "status": "signed"}, indent=None if arguments.json else 2, sort_keys=True))
            return 0
        current, _current_sha, _current_raw = _release(target, runner, arguments.active_release)
        candidate_raw = _read_path(target, runner, arguments.candidate_release)
        try:
            candidate = validate_release(json.loads(candidate_raw))
        except (ValueError, json.JSONDecodeError) as error:
            raise RuntimeError("candidate release manifest is invalid") from error
        if candidate.get("schema") != "usl-release/v3":
            raise RuntimeError("upgrade planning requires a v3 candidate release")
        runtime = inspect_runtime(target, runner)
        installed_raw = _psql(
            target,
            runner,
            runtime["compose"],
            "odoo",
            "SELECT coalesce(json_agg(name ORDER BY name), '[]'::json) FROM ir_module_module WHERE state = 'installed' AND name LIKE 'usl_%' OR state = 'installed' AND name = 'rebuild_account_migration';",
        )
        installed = set(json.loads(installed_raw))
        all_installed_raw = _psql(
            target,
            runner,
            runtime["compose"],
            "odoo",
            "SELECT coalesce(json_agg(name ORDER BY name), '[]'::json) FROM ir_module_module WHERE state = 'installed';",
        )
        installed_foundation = set(json.loads(all_installed_raw)) - installed
        try:
            if current.get("schema") == "usl-release/v2":
                plan = derive_legacy_upgrade_plan(
                    candidate,
                    installed,
                    active_identity=hashlib.sha256(_current_raw.encode()).hexdigest(),
                    installed_foundation_modules=installed_foundation,
                )
            elif current.get("schema") == "usl-release/v3":
                plan = derive_upgrade_plan(
                    current, candidate, installed,
                    installed_foundation_modules=installed_foundation,
                )
            else:
                raise RuntimeError("active release schema cannot be upgraded")
        except ModuleReleaseError as error:
            raise RuntimeError(str(error)) from error
        output = arguments.output or Path(
            f"{target.value['state_directory']}/plans/{plan['sha256']}.json",
        )
        _write_remote(target, runner, str(output), json.dumps(plan, indent=2, sort_keys=True) + "\n", "0644")
        print(json.dumps({**plan, "path": str(output)}, indent=None if arguments.json else 2, sort_keys=True))
        return 0
    operation_kind = None
    source_receipt_sha256 = None
    if arguments.action == "reconcile-staging":
        if target.value["environment"] != "staging":
            raise RuntimeError("ordinary staging reconciliation is staging-only")
        if arguments.source not in (None, "staging"):
            raise RuntimeError("ordinary staging reconciliation must preserve staging data")
        if not arguments.checkpoint_receipt or not arguments.candidate_release:
            raise RuntimeError("ordinary staging reconciliation requires its exact checkpoint")
        try:
            release_for_checkpoint = validate_release(json.loads(
                _read_path(target, runner, arguments.candidate_release),
            ))
            checkpoint = _staging_checkpoint_receipt(
                json.loads(_read_path(target, runner, arguments.checkpoint_receipt)),
                target=target,
                attempt=_release_attempt(
                    arguments.attempt_id, release_for_checkpoint["identity"],
                ),
                release=release_for_checkpoint["identity"],
            )
        except (json.JSONDecodeError, ReleaseManifestError) as error:
            raise RuntimeError("staging checkpoint receipt is invalid") from error
        current = inspect_runtime(target, runner)
        if current.get("generation") != checkpoint["baseline_generation"]:
            raise RuntimeError("staging changed after its checkpoint")
        if _runtime_cas_sha256(target, runner, current) != checkpoint["baseline_runtime_sha256"]:
            raise RuntimeError("staging runtime changed after its checkpoint")
        arguments.source = "staging"
        arguments.snapshot = checkpoint["snapshot"]
        operation_kind = "staging-upgrade"
        source_receipt_sha256 = checkpoint["sha256"]
    elif arguments.action == "staging-reset-from-production":
        if target.value["environment"] != "staging":
            raise RuntimeError("production-derived staging reset is staging-only")
        if (
            not arguments.production_admission_receipt
            or not arguments.backup_receipt
            or not arguments.staging_reset_intent
            or not arguments.production_claim
        ):
            raise RuntimeError(
                "production-derived staging reset requires production admission, backup, and intent",
            )
        production = load_target("production", arguments.targets)
        try:
            admission_value = json.loads(_read_path(target, runner, arguments.production_admission_receipt))
            admission = _validate_release_boundary_receipt(
                admission_value,
                schema="usl-release-admission/v1",
                status="admitted",
                target=production,
                attempt=str(admission_value.get("attempt", "")),
                release=str(admission_value.get("release", "")),
            )
            if admission["schema"].endswith("/v1"):
                raise RuntimeError(
                    "legacy v1 production admission cannot authorize a staging reset",
                )
            backup = _backup_run_receipt(
                json.loads(_read_path(target, runner, arguments.backup_receipt)),
                target="production",
            )
            reset_intent = _staging_reset_intent_receipt(
                json.loads(_read_path(target, runner, arguments.staging_reset_intent)),
                target=target,
                admission=admission,
            )
            claim_value = json.loads(_read_path(target, runner, arguments.production_claim))
            production_claim = _release_attempt_claim(
                claim_value,
                target=production,
                attempt=admission["attempt"],
                release=admission["release"],
            )
        except json.JSONDecodeError as error:
            raise RuntimeError("production-derived staging reset evidence is invalid") from error
        observed_staging = inspect_runtime(target, runner)
        observed_staging_release, _observed_sha, _observed_raw = _release(
            target, runner, None,
        )
        observed_runtime_sha256 = _runtime_cas_sha256(target, runner, observed_staging)
        if (
            observed_staging.get("generation") != reset_intent["staging_baseline_generation"]
            or observed_staging_release["identity"]
            != reset_intent["staging_baseline_release"]
            or observed_runtime_sha256 != reset_intent["staging_baseline_runtime_sha256"]
        ):
            deferred = _staging_reset_deferred_receipt(
                target=target,
                admission=admission,
                intent=reset_intent,
                observed=observed_staging,
                observed_release=observed_staging_release["identity"],
                observed_runtime_sha256=observed_runtime_sha256,
            )
            print(json.dumps(
                deferred, indent=None if arguments.json else 2, sort_keys=True,
            ))
            return 0
        if (
            production_claim.get("operation_kind") != "production-upgrade"
            or production_claim["source"] != production.name
            or production_claim["operation_bundle_sha256"]
            != admission["operation_bundle_sha256"]
            or production_claim["snapshot"] != admission["snapshot"]
            or production_claim["generation"] != admission["generation"]
            or production_claim["gitops_commit"] != reset_intent["gitops_commit"]
            or production_claim["prepare_receipt_sha256"]
            != reset_intent["production_prepare_receipt_sha256"]
            or production_claim["upgrade_plan_sha256"]
            != reset_intent["production_upgrade_plan_sha256"]
        ):
            raise RuntimeError("production staging-reset evidence is cross-wired")
        admitted_at = datetime.fromisoformat(admission["admitted_at"].replace("Z", "+00:00"))
        captured_at = datetime.fromisoformat(backup["capture"]["created_at"].replace("Z", "+00:00"))
        if captured_at <= admitted_at:
            raise RuntimeError("staging reset backup predates production admission")
        if backup["capture"]["release"]["identity"] != admission["release"]:
            raise RuntimeError("staging reset backup is not from the admitted production release")
        production_runner = production.runner()
        production_release, _production_sha, _production_raw = _release(
            production, production_runner, None,
        )
        if production_release["identity"] != admission["release"]:
            raise RuntimeError("production changed after the accepted backup")
        production_runtime = inspect_runtime(production, production_runner)
        verified = _run_cohort(
            production,
            production_runner,
            _operations_image(production_release),
            "verify",
            ["--durable-snapshot", backup["qualification"]["durable_snapshot_id"]],
            volumes=production_runtime["volumes"],
        )
        _validate_recovery_selection(
            backup["qualification"]["durable_snapshot_id"], verified,
        )
        if verified.get("cache_snapshot_id") != backup["qualification"]["cache_snapshot_id"]:
            raise RuntimeError("staging reset reusable cache verification differs")
        arguments.source = "production"
        arguments.snapshot = backup["qualification"]["durable_snapshot_id"]
        operation_kind = "staging-reset-from-production"
        source_receipt_sha256 = hashlib.sha256(json.dumps(
            {
                "admission": admission["sha256"],
                "backup": backup,
                "intent": reset_intent["sha256"],
                "claim": production_claim["sha256"],
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()).hexdigest()
    elif arguments.action == "reconcile":
        if target.value["environment"] != "production":
            raise RuntimeError(
                "use reconcile-staging for ordinary staging upgrades or "
                "staging-reset-from-production after production admission",
            )
        if arguments.source not in (None, "production"):
            raise RuntimeError("production reconciliation requires a production snapshot")
        if not arguments.backup_receipt:
            raise RuntimeError("production reconciliation requires its exact qualified backup")
        try:
            production_backup = _backup_run_receipt(
                json.loads(_read_path(target, runner, arguments.backup_receipt)),
                target="production",
                require_quiesced=True,
                expected_writer_services=[
                    target.value["services"][role]
                    for role in BACKUP_WRITER_SERVICE_ROLES
                ],
            )
        except json.JSONDecodeError as error:
            raise RuntimeError("production reconciliation backup receipt is invalid") from error
        if arguments.snapshot != production_backup["qualification"]["durable_snapshot_id"]:
            raise RuntimeError("production reconciliation snapshot differs from backup receipt")
        active_release, _active_sha, _active_raw = _release(target, runner, None)
        if production_backup["capture"]["release"]["identity"] != active_release["identity"]:
            raise RuntimeError("production backup does not describe the active release")
        runtime = inspect_runtime(target, runner)
        verified = _run_cohort(
            target,
            runner,
            _operations_image(active_release),
            "verify",
            ["--durable-snapshot", arguments.snapshot],
            volumes=runtime["volumes"],
        )
        _validate_recovery_selection(arguments.snapshot, verified)
        arguments.source = "production"
        operation_kind = "production-upgrade"
        source_receipt_sha256 = production_backup["sha256"]
    if operation_kind is not None:
        if not arguments.snapshot or not arguments.candidate_release or not arguments.upgrade_plan:
            raise RuntimeError("release reconcile requires snapshot, candidate release, and upgrade plan")
        try:
            release_value = validate_release(json.loads(
                _read_path(target, runner, arguments.candidate_release),
            ))
        except (json.JSONDecodeError, ReleaseManifestError) as error:
            raise RuntimeError("release reconcile candidate is invalid") from error
        attempt = _release_attempt(arguments.attempt_id, release_value["identity"])
        if not arguments.prepare_receipt:
            raise RuntimeError("release reconcile requires pre-downtime preparation evidence")
        try:
            prepare_receipt = _prepare_receipt(
                json.loads(_read_path(target, runner, arguments.prepare_receipt)),
                target=target.name,
                attempt=attempt,
                release=release_value["identity"],
            )
        except json.JSONDecodeError as error:
            raise RuntimeError("release prepare receipt is invalid") from error
        if not arguments.maintenance_receipt:
            raise RuntimeError("release reconcile requires observed maintenance evidence")
        try:
            maintenance_receipt = _maintenance_receipt(
                json.loads(_read_path(target, runner, arguments.maintenance_receipt)),
                target=target.name,
                attempt=attempt,
                required_endpoints=_required_maintenance_endpoints(target),
            )
        except json.JSONDecodeError as error:
            raise RuntimeError("maintenance receipt is invalid") from error
        prepared_at = datetime.fromisoformat(prepare_receipt["prepared_at"].replace("Z", "+00:00"))
        maintenance_at = datetime.fromisoformat(maintenance_receipt["observed_at"].replace("Z", "+00:00"))
        if maintenance_at < prepared_at:
            raise RuntimeError("maintenance was observed before release preparation")
        try:
            plan_value = json.loads(_read_path(target, runner, arguments.upgrade_plan))
            exact_plan = _validated_release_upgrade_plan(target, plan_value, release_value)
        except (json.JSONDecodeError, ModuleReleaseError, PlanEvidenceError) as error:
            raise RuntimeError("release reconcile upgrade plan is invalid") from error
        if prepare_receipt["upgrade_plan_sha256"] != exact_plan["sha256"]:
            raise RuntimeError("release upgrade plan changed after preparation")
        generation = arguments.generation or (
            "g" + datetime.now(UTC).strftime("%Y%m%dt%H%M-")
            + hashlib.sha256(attempt.encode()).hexdigest()[:8]
        )
        attempt_root = f"{target.value['state_directory']}/attempts/{attempt}"
        attempt_path = f"{attempt_root}/claim.json"
        baseline = inspect_runtime(target, runner)
        operation = {
            "target": target.name,
            "attempt": attempt,
            "source": arguments.source,
            "candidate_release": release_value["identity"],
            "snapshot": arguments.snapshot,
            "generation": generation,
            "gitops_commit": prepare_receipt["gitops_commit"],
            "upgrade_plan_sha256": exact_plan["sha256"],
            "prepare_receipt_sha256": prepare_receipt["sha256"],
            "maintenance_receipt_sha256": maintenance_receipt["sha256"],
            "operation_kind": operation_kind,
            "source_receipt_sha256": source_receipt_sha256,
            "baseline_runtime_sha256": _runtime_cas_sha256(target, runner, baseline),
        }
        operation_bundle_sha256 = hashlib.sha256(
            json.dumps(operation, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest()
        claim = {
            "schema": "usl-release-attempt/v3",
            **operation,
            "baseline_generation": baseline.get("generation"),
            "operation_bundle_sha256": operation_bundle_sha256,
            "claimed_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "status": "claimed",
        }
        claim["sha256"] = hashlib.sha256(
            json.dumps(claim, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest()
        runner.run(["install", "-d", "-m", "0700", str(Path(attempt_root).parent)])
        if runner.run(["mkdir", attempt_root], check=False).returncode != 0:
            existing_raw = runner.run(["cat", attempt_path], check=False)
            if existing_raw.returncode:
                raise RuntimeError("release attempt is incomplete; abort before retry")
            try:
                existing_claim = _release_attempt_claim(
                    json.loads(existing_raw.stdout), target=target, attempt=attempt,
                    release=release_value["identity"],
                )
            except json.JSONDecodeError as error:
                raise RuntimeError("existing release attempt is invalid") from error
            stable = set(claim) - {"claimed_at", "sha256"}
            if any(existing_claim.get(key) != claim[key] for key in stable):
                raise RuntimeError("existing release attempt differs")
            active = inspect_runtime(target, runner)
            if active.get("generation") != generation:
                raise RuntimeError("release attempt is incomplete; abort before retry")
            production = target.value["environment"] == "production"
            receipt_name = "quarantine" if production else "admission"
            receipt_raw = runner.run([
                "cat", f"{target.value['state_directory']}/generations/{generation}/{receipt_name}.json",
            ], check=False)
            if receipt_raw.returncode:
                raise RuntimeError("release attempt has no durable boundary receipt")
            receipt = _validate_release_boundary_receipt(
                json.loads(receipt_raw.stdout),
                schema=("usl-release-quarantine/v2" if production else "usl-release-admission/v2"),
                status=("quarantined" if production else "admitted"),
                target=target, attempt=attempt, release=release_value["identity"],
            )
            if receipt["schema"].endswith("/v1"):
                raise RuntimeError(
                    "legacy v1 boundary is audit-only and cannot replay reconciliation",
                )
            _require_same_attempt_boundary(
                existing_claim, receipt, generation=generation, snapshot=arguments.snapshot,
            )
            runtime_evidence = None
            if production:
                if receipt["runtime_evidence_sha256"] is not None:
                    raise RuntimeError("production boundary has staging runtime evidence")
            else:
                runtime_evidence_path = (
                    f"{target.value['state_directory']}/generations/{generation}/"
                    "runtime-evidence.json"
                )
                try:
                    runtime_evidence = _release_runtime_evidence(
                        json.loads(_read_path(target, runner, Path(runtime_evidence_path))),
                        target=target,
                        attempt=attempt,
                        release=release_value["identity"],
                        snapshot=arguments.snapshot,
                        generation=generation,
                        operation_kind=operation_kind,
                    )
                except json.JSONDecodeError as error:
                    raise RuntimeError("release runtime evidence is invalid") from error
                if receipt["runtime_evidence_sha256"] != runtime_evidence["sha256"]:
                    raise RuntimeError("release boundary runtime evidence differs")
            value = {
                "schema": "usl-release-reconcile-replay/v1",
                "target": target.name,
                "attempt": attempt,
                "operation_kind": operation_kind,
                "claim": {"path": attempt_path, **existing_claim},
                receipt_name: {
                    "path": f"{target.value['state_directory']}/generations/{generation}/{receipt_name}.json",
                    **receipt,
                },
                "runtime_evidence": (
                    {"path": runtime_evidence_path, **runtime_evidence}
                    if runtime_evidence is not None else None
                ),
                "status": "already-" + receipt["status"],
            }
            if runtime_evidence is not None:
                value.update({
                    "auth_compose_admission": runtime_evidence["auth_compose_admission"],
                    "pocket_id_admission": runtime_evidence["pocket_id_admission"],
                    "environment_state_preservation": runtime_evidence[
                        "environment_state_preservation"
                    ],
                })
            print(json.dumps(value, indent=None if arguments.json else 2, sort_keys=True))
            return 0
        _write_remote(
            target, runner, attempt_path,
            json.dumps(claim, indent=2, sort_keys=True) + "\n", "0444",
        )
        restore_arguments = argparse.Namespace(
            targets=arguments.targets,
            source=arguments.source,
            target=arguments.target,
            snapshot=arguments.snapshot,
            release=None,
            target_release=arguments.candidate_release,
            upgrade_plan=arguments.upgrade_plan,
            generation=generation,
            attempt_id=attempt,
            maintenance_receipt=maintenance_receipt,
            prepare_receipt=prepare_receipt,
            operation_bundle_sha256=operation_bundle_sha256,
            operation_kind=operation_kind,
            replace=arguments.replace,
            confirm=arguments.confirm,
            json=arguments.json,
            gitops_commit=getattr(arguments, "gitops_commit", None),
        )
        return restore_command(restore_arguments)
    raise RuntimeError(f"unsupported release action: {arguments.action}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--targets", type=Path, default=DEFAULT_TARGETS)
    parser.add_argument("--target")
    commands = parser.add_subparsers(dest="command", required=True)
    runtime = commands.add_parser("runtime")
    runtime.add_argument(
        "action",
        choices=("status", "start", "stop", "adopt-gateway", *LIFECYCLE_ACTIONS),
    )
    runtime.add_argument("--target", dest="command_target")
    runtime.add_argument("--json", action="store_true")
    runtime.add_argument(
        "--reason", default="manual:operator",
        help="why staging is woken or put to sleep; ci:/release:/pipeline: reasons get the short idle grace",
    )
    runtime.add_argument("--force", action="store_true", help="sleep now instead of waiting for idleness")
    runtime.add_argument("--minutes", type=int, default=60, help="lease length")
    runtime.add_argument("--holder", default="manual:operator", help="who holds the lease")
    runtime.add_argument(
        "--may-resume", action="store_true",
        help="wake even though a release left work unfinished (only a staging release resumes it)",
    )
    runtime.add_argument(
        "--release-lock-held", action="store_true",
        help="the GitOps launcher already holds release-operation.lock",
    )
    runtime.set_defaults(handler=runtime_command)
    storage = commands.add_parser("storage")
    storage.add_argument("action", choices=("plan", "adopt", "status"))
    storage.add_argument("--target", dest="command_target")
    storage.add_argument("--generation")
    storage.add_argument("--rollback-generation")
    storage.add_argument("--snapshot")
    storage.add_argument("--confirm")
    storage.add_argument("--json", action="store_true")
    storage.set_defaults(handler=storage_command)
    backup = commands.add_parser("backup")
    backup.add_argument("action", choices=("create", "list", "select", "verify", "prune"))
    backup.add_argument("--target", dest="command_target")
    backup.add_argument("--release", type=Path)
    backup.add_argument("--run-id")
    backup.add_argument("--resume")
    backup.add_argument(
        "--leave-quiesced",
        action="store_true",
        help="leave cohort writers stopped after a successful capture",
    )
    backup.add_argument("--snapshot")
    backup.add_argument("--json", action="store_true")
    backup.set_defaults(handler=backup_command)
    health = commands.add_parser("health")
    health.add_argument("--target", dest="command_target")
    health.add_argument("--json", action="store_true")
    health.set_defaults(handler=health_command)
    smoke = commands.add_parser("smoke")
    smoke.add_argument("--target", dest="command_target")
    smoke.add_argument("--json", action="store_true")
    smoke.set_defaults(handler=smoke_command)
    restore = commands.add_parser("restore")
    restore.add_argument("action", choices=("run",))
    restore.add_argument("--source", required=True)
    restore.add_argument("--target", dest="command_target")
    restore.add_argument("--snapshot", required=True)
    restore.add_argument("--release", type=Path)
    restore.add_argument("--target-release", type=Path)
    restore.add_argument("--upgrade-plan", type=Path)
    restore.add_argument("--generation")
    restore.add_argument("--replace", action="store_true")
    restore.add_argument("--confirm")
    restore.add_argument("--json", action="store_true")
    restore.set_defaults(handler=restore_command)
    recovery_proof = commands.add_parser("recovery-proof")
    recovery_proof.add_argument("action", choices=("run",))
    recovery_proof.add_argument("--target", dest="command_target", required=True)
    recovery_proof.add_argument("--proof-id", required=True)
    recovery_proof.add_argument("--evidence-directory", type=Path, required=True)
    recovery_proof.add_argument("--release", type=Path)
    recovery_proof.add_argument(
        "--failure-after",
        choices=RECOVERY_PROOF_FAILURE_STAGES,
        help="inject one deterministic failure after the named durable phase",
    )
    recovery_proof.add_argument("--json", action="store_true")
    recovery_proof.set_defaults(handler=recovery_proof_command)
    cleanup = commands.add_parser("cleanup")
    cleanup.add_argument("action", choices=("plan", "apply", "retire-plan", "retire-apply"))
    cleanup.add_argument("--target", dest="command_target")
    cleanup.add_argument("--confirm")
    cleanup.add_argument("--capture", help="explicit legacy local capture identity")
    cleanup.add_argument("--replacement", help="newer managed qualified recovery capture")
    cleanup.add_argument(
        "--historical-archive-receipt", type=Path,
        help="exact raw historical archive read-back receipt; does not certify modern recovery",
    )
    cleanup.add_argument("--owner", help="person or task responsible for retirement")
    cleanup.add_argument("--reason", help="why this local legacy payload is obsolete")
    cleanup.add_argument(
        "--runtime-only",
        action="store_true",
        help="remove only obsolete generation-owned Docker resources",
    )
    cleanup.add_argument("--json", action="store_true")
    cleanup.set_defaults(handler=cleanup_command)
    release = commands.add_parser("release")
    release.add_argument(
        "action",
        choices=(
            "prepare", "plan", "staging-checkpoint", "reconcile", "baseline-check",
            "staging-reset-intent",
            "resume-staging",
            "reconcile-staging", "staging-reset-from-production",
            "activate", "status", "abort", "notify", "announcements",
        ),
    )
    release.add_argument("--target", dest="command_target")
    release.add_argument("--source")
    release.add_argument("--active-release", type=Path)
    release.add_argument("--candidate-release", type=Path)
    release.add_argument("--upgrade-plan", type=Path)
    release.add_argument("--attest", action="store_true")
    release.add_argument("--snapshot")
    release.add_argument("--generation")
    release.add_argument("--output", type=Path)
    release.add_argument("--replace", action="store_true")
    release.add_argument("--confirm")
    release.add_argument("--release-id")
    release.add_argument("--gitops-commit")
    release.add_argument("--attempt-id")
    release.add_argument("--maintenance-receipt", type=Path)
    release.add_argument("--prepare-receipt", type=Path)
    release.add_argument("--quarantine-receipt", type=Path)
    release.add_argument("--backup-receipt", type=Path)
    release.add_argument("--quiescence-receipt", type=Path)
    release.add_argument("--checkpoint-receipt", type=Path)
    release.add_argument("--production-admission-receipt", type=Path)
    release.add_argument("--production-claim", type=Path)
    release.add_argument("--staging-reset-intent", type=Path)
    release.add_argument("--json", action="store_true")
    release.set_defaults(handler=release_command)
    return parser


def main() -> int:
    arguments = build_parser().parse_args()
    arguments.target = getattr(arguments, "command_target", None) or arguments.target
    if not arguments.target:
        print("usl-stack: --target is required", file=sys.stderr)
        return 2
    try:
        return arguments.handler(arguments)
    except RuntimeError as error:
        print(f"usl-stack: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
