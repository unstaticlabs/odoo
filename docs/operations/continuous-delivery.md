# Continuous delivery

The permanent delivery path starts from two protected branches:

- `19-usl-staging` is the integration branch;
- `19-usl` is the production branch.

Feature work reaches staging through a pull request and merge queue. Production
accepts only `19-usl-staging` or an `urgent/**` pull request.

Production advances on its own whenever an `urgent/**` branch merges into it,
and every promotion adds a merge commit that exists only on `19-usl`. Both leave
staging behind, so `Back-merge production into staging` opens a `19-usl` ->
`19-usl-staging` pull request as soon as production is no longer an ancestor of
staging, and an hourly run catches anything the push-triggered run missed. The
back-merge is the one operation that restores the shared ancestry; staging is
never expected to sit behind production.

The back-merge has to open its pull request as a GitHub app rather than as the
default `github.token`. A pull request authored by the github-actions bot has
its checks held at `action_required` until a human presses "Approve and run",
and `USL qualification` is a required check on `19-usl-staging` — so such a
pull request can never satisfy its own ruleset. Auto-merge is armed, the queue
never admits it, and the back-merge waits on an approval nobody is told is
owed. On 2026-09-14 three had stacked up that way (#235, #236 and #238) and
staging had been behind production since the 11th.

Set the `BACK_MERGE_APP_ID` repository variable and the
`BACK_MERGE_APP_PRIVATE_KEY` secret to an app installed here with
`contents: write` and `pull-requests: write`. Without them the workflow still
opens a correct pull request under `github.token` and logs a warning saying it
will need the manual approval; the back-merge keeps working, it just stops
being unattended.

An urgent fix therefore reaches staging after it merges to production rather
than in parallel with it. The earlier arrangement mirrored the urgent branch
into a second staging pull request, which kept the content in step but merged
the same work twice from unrelated commits: the two branches ended up with equal
trees and no common history, and nothing could bring them back together because
the source policy rejected the back-merge that would have done it.

Both branch rules intentionally require zero approving reviews. Qualification
checks and merge queues are machine admission boundaries, and qualified
promotion pull requests are expected to merge unattended. Protected CI/GitOps
is the default execution path, not an exclusive authority: when the owner
explicitly instructs it, an operator may deploy manually or bypass CI. Before a
manual production change, the operator must verify a current qualified,
restorable backup and confirm that the current GitOps checkout and desired-state
ledgers describe the exact intended release.

## Release contract

The `Distribution release` workflow publishes `usl-release/v3` as an immutable
OCI artifact. The artifact binds the source ref and commit, every component
image digest, renderer and tested MCP identity, SBOM/provenance subjects, the
complete product-module inventory, foundation inputs, Ollama model contract,
qualification evidence, and the Odoo-provided MCP support surface. The tested
MCP commit and image remain qualification evidence; they do not permanently
lock an environment to that MCP build. A separately released MCP may advance
when its declared modules, methods, actions, Agent identity schema, Odoo series
and major version all fit the support contract in the admitted Odoo release.
SBOM subjects are retained as passive build evidence; no release decision or
admission gate depends on SBOM enforcement.

Every installable product module records its version, dependencies, source
digest and stored-model digest. Release construction fails for missing
dependencies. The upgrade plan compares these values across two v3 releases.

- A change to an installed module’s source or stored-model digest schedules an
  upgrade even when the manifest version stays the same.
- The plan also upgrades installed product modules that depend on the changed module.
- A foundation change upgrades every affected installed product module.
- An unknown installed module stops the plan.

Increase the module version when the upgrade needs to run a versioned migration
script. Odoo uses the version to select the script.

The plan is applied by a one-shot Odoo command. The normal Compose definition
does not contain a permanent `--update` list.

After the candidate passes staging health and read-only control checks,
staging signs its exact plan with a dedicated Ed25519 key. Only a staging
target verifies that `usl-staging-upgrade-plan-evidence/v2` envelope.

Production does not consume a staging-signed plan. A production merge creates
a different release identity because its source ref and commit differ, so
production derives its own plan with `release plan` from its active release
manifest and the product modules installed in its database. The plan schema
is `usl-module-upgrade-plan/v1`. Production accepts the plan when its `sha256`
matches its content and its `candidate_release` equals the candidate identity.
A modified plan or a plan for another candidate fails closed. Materialization
binds the plan again: the plan's `active_release` must equal the release that
the backup snapshot records, and the preparation receipt must carry the same
plan `sha256`. User-facing release notes may describe the branch-specific
release and do not affect the qualified runtime tree.

The staging-signed production plan promotion no longer exists. The
`release plan --promote` command and the
`usl-production-upgrade-plan-promotion/v1` envelope were removed after the
first native production rollout on 2026-09-06. Staging signs its plan only for
its own admission. The GitOps daily controller compares the `19-usl` and
`19-usl-staging` branches before it requests a production release.

Qualification has one consolidated host-side compatibility job and one
event-gated database job. Staging pull requests and merge-queue commits run no
database qualification, with one exception: a staging pull request that
changes `addons/web/**` also runs the core web HOOT suites, desktop and mobile
(`/web:WebSuite.test_unit_desktop` and `/web:MobileWebSuite.test_unit_mobile`).
`qualification-test-plan --web-suites` compares the tested merge commit with
its first parent, the staging tip it was merged into, so a staging that moved
after the pull request opened does not change the answer. The
`Core web HOOT suites` job installs the canonical product database through
`ci-product-database` with `USL_WEB_SUITES_ONLY=1`, and `USL qualification`
fails unless the suites passed. Pull requests that touch nothing under
`addons/web` skip the job. The merge queue and the push to `19-usl-staging` do
not repeat it: the pull request is where a fork regression in `addons/web`
should be caught, and a queue batch only combines pull requests that each
passed it. A push merged into `19-usl-staging` installs every
module, upgrades every module twice, and derives focused module tests plus
reverse dependencies from the exact before/head comparison. A production pull
request installs and repeatedly upgrades the complete product and runs every
shipped module suite. Its small qualification artifact binds the source and
base commits to the qualified Git tree. The production merge queue runs no
database a second time: it accepts only the associated PR artifact whose
qualified tree exactly equals the merge-group tree. A changed base or content
therefore requires fresh PR qualification.

The database image is built once with Buildx's GitHub Actions layer cache and
loaded into the same runner. `ci-product-database` consumes that exact image;
its local-build fallback remains available for developer runs. Test outcomes
are never reused between different commits.

`usl-release/v2` remains readable for historical recovery verification. The
first transition to v3 is deliberately conservative: because v2 contains no
module inventory, every installed owned product module is upgraded once. All
later upgrades use exact v3-to-v3 digest comparison.

## Operations interface

`scripts/usl-stack` is the only public runtime interface:

```bash
scripts/usl-stack --target production release plan \
  --active-release /path/to/active.json \
  --candidate-release /path/to/candidate.json \
  --output /path/to/upgrade-plan.json

scripts/usl-stack --target staging backup create \
  --run-id <unique-attempt-id> --leave-quiesced --json

scripts/usl-stack --target staging release staging-checkpoint \
  --attempt-id <unique-attempt-id> \
  --candidate-release /path/to/candidate.json \
  --upgrade-plan /path/to/upgrade-plan.json \
  --prepare-receipt /path/to/prepare.json \
  --maintenance-receipt /path/to/maintenance.json \
  --backup-receipt /path/to/qualified-staging-backup.json \
  --output /path/to/staging-checkpoint.json

scripts/usl-stack --target staging release reconcile-staging \
  --source staging \
  --attempt-id <unique-attempt-id> \
  --candidate-release /path/to/candidate.json \
  --upgrade-plan /path/to/upgrade-plan.json \
  --prepare-receipt /path/to/prepare.json \
  --maintenance-receipt /path/to/maintenance.json \
  --checkpoint-receipt /path/to/staging-checkpoint.json

# Run from the fixed launcher's failure handler before any successful cutover.
scripts/usl-stack --target staging release resume-staging \
  --attempt-id <unique-attempt-id> \
  --quiescence-receipt \
  /var/lib/usl-odoo/runtime/staging/backup-runs/<unique-attempt-id>/quiesced.json

# Production plans from its own active release; see the first command above.
scripts/usl-stack --target production release prepare \
  --attempt-id <unique-attempt-id> \
  --candidate-release /path/to/production-release.json \
  --upgrade-plan /path/to/upgrade-plan.json

scripts/usl-stack --target production release status
scripts/usl-stack --target production release announcements
scripts/usl-stack --target production release abort --attempt-id <attempt>
scripts/usl-stack --target production backup create
scripts/usl-stack --target production backup list
scripts/usl-stack --target production backup select
scripts/usl-stack --target production backup verify --snapshot <snapshot>
scripts/usl-stack --target staging health
scripts/usl-stack --target staging smoke
scripts/usl-stack --target staging cleanup plan
scripts/usl-stack --target production storage plan \
  --generation gactive --rollback-generation grollback --snapshot <snapshot>
scripts/usl-stack --target production storage status
```

Backup capture streams the complete canonical release manifest through Docker
stdin (`docker run -i`, `USL_RELEASE_MANIFEST_STDIN=1`). This avoids Linux argument
limits as MCP context grows. The backup tool still accepts the legacy
`USL_RELEASE_MANIFEST_JSON` environment input; both paths verify the exact bytes,
digest, source commit and release identity. The immutable `USL_OPERATIONS_IMAGE`
override lets a corrected tool capture an older deployed release without changing
the release being backed up.

The first upgrade from the historical `usl-release/v2` staging runtime is the
one exception to the generic preflight commands above. Candidate `health` and
`smoke` require the new MCP readiness and Agent tables, so they cannot describe
the unchanged legacy runtime. Before that upgrade, use the version-locked,
read-only baseline gate instead:

```bash
scripts/usl-stack --target staging release baseline-check --json
```

It accepts only an active staging v2 release, requires every owned container to
be running and healthy, checks the Odoo, Paperless and legacy MCP endpoints,
and proves basic business counts plus a balanced posted ledger. The ordinary
qualified backup remains the durable pre-change checkpoint. After the v3
candidate starts, the controller always runs the full current `health` and
`smoke` admission; rollback selects the v2 baseline gate only when the restored
release manifest is v2.

The fixed controller additionally uses a release-bound internal notification
operation after production admission. It can announce only the exact active
64-character release identity. OdooBot posts the reviewed user-facing notes
from that signed release manifest in the dedicated internal **USL Distribution
Updates** Discuss channel. Current and future internal users are subscribed;
portal and public identities are excluded. The post is persistent, links to
technical evidence, and is idempotent for the release identity; it is not a
transient browser popup. Notification failure is retryable operational
evidence and never rolls back a healthy release.

The notification program runs through `odoo shell`, which rolls its
transaction back at exit. The program commits after `message_post`, reads the
message again in a fresh transaction, and fails when the message is not
stored. Before the commit step existed, the launcher recorded message ids that
never existed in the database.

`release announcements` answers the question the deployment ledger cannot.
`notify` is stage thirteen of sixteen and its failure is forward-fix only, so a
release can be admitted, healthy, and never mentioned to the people it was built
for; a deployment marked `success` does not by itself prove an announcement. The
audit reads the channel for the message id of the active release and of the
generation before it, and reports which of them were posted. It only searches:
there is no `message_post` and no commit in its program, which is what lets
`scripts/usl-stack-observe production announcements` reach it while every
mutating verb, `notify` included, stays unreachable. Run it alongside the deploy
proof when promoting.

Whether the residual gap is real depends on when the launcher reports the
deployment status. If it reports `success` only once the controller reaches
`admitted`, after `notify`, then the last successful deployment *is* the last
announcement and the audit is a belt-and-braces check. If it reports at
admission instead, the gap is real and the audit is the only thing that sees it.
### Changelog source

The release notes are a changelog of the pull requests merged since the
previous release. The `Distribution release` workflow runs
`scripts/release-notes` before `scripts/release-manifest`. The generator:

1. Lists the commits in the pushed range `github.event.before..github.sha`
   with `gh api` and the workflow token. A push to `19-usl` is a production
   release; a push to `19-usl-staging` is a staging release. Without a usable
   `before` (first push, force push, manual dispatch) it uses the last 20
   commits.
2. Asks GitHub for the pull requests associated with those commits. It keeps
   merged pull requests of this repository and drops the promotion pull
   request (`19-usl-staging` into `19-usl`). The pull requests that the
   promotion carries stay, because their commits are part of the range.
3. Writes `usl-release-notes/v2` notes: a dated title, a one-sentence
   summary with the changed scopes, one object per pull request (`type`,
   `scope`, `title`, `number`, `url`, `author`) ordered by Conventional
   Commit type, and `action_required` from the title of a pull request
   labelled `action-required`.

A release that publishes but never reaches production would otherwise leave its
changes out of every later changelog, because the next push starts from the
branch tip that already carried them. On 2026-09-09 the promotion of
`8f55edd3440a` failed at 04:09 and rolled back; the release that replaced it at
10:31 announced one pull request and never mentioned the five that the failed
release carried, one of which users could see.

The changelog therefore does not start at `github.event.before` on a production
push. It starts at the last production release that actually reached users,
read from the `production-release` GitHub deployments the GitOps launcher
already writes and that `scripts/check-release-health` and the promotion gate in
`operations/staging_deployment.py` already trust. No second ledger is kept, and
no one has to remember anything. `--ref` is what tells the generator the push is
a production one; a staging changelog nobody reads keeps the pushed range.

Both `product-image.yml` and the `publish` job that calls it grant
`deployments: read`. A called workflow's token cannot exceed its caller's, so
one grant alone would 403 and the changelog would silently narrow to the pushed
range — the exact failure the ledger exists to prevent.

The base resolves in this order: the reviewed record, then the last delivered
release, then the pushed range. Every uncertainty resolves towards the older
base. A base that is too old repeats a change across two announcements; a base
that is too new loses it for good, and only one of those is recoverable. So an
unreadable ledger, a deployment naming a commit this branch no longer contains,
a compare that fails, or nothing delivered yet all fall back to the pushed range
and say so in the job log and the step summary. Nothing here can fail the
release: the changelog is built before the GitOps hand-off, and a changelog that
raises would leave every component image published and production never told to
collect them. The reviewed fallback notes are read the same way, and a minimal
built-in set of notes is used when even that file cannot be parsed.

`operations/release-notes-base.json` remains as the reviewed manual override for
the case the ledger cannot answer. While it exists the generator starts there,
and it fails loudly rather than silently narrowing the range when the record is
malformed — a record a person wrote by hand is never silently ignored. Remove
the file in the first pull request after the release it covers is deployed.

When no pull request was merged, or when GitHub is unreachable, the generator
writes the reviewed `operations/release-notes.json` (`usl-release-notes/v1`)
instead and says so in the job log. The v3 builder accepts both schemas,
rejects missing, empty, oversized, or structurally unknown notes, and binds
the accepted content into the signed release identity. OdooBot renders a v2
changelog as one list item per pull request, the title with a link to the pull
request, grouped under a small bold heading per type when the release has more
than five changes. The message uses no table so that it stays readable on a
phone.

### Summarized for users

The people reading the distribution channel run a business in Odoo. A
Conventional Commit subject does not tell them what changed for them, so a
production release rewrites the notes with Gemini before they are signed.

`scripts/release-notes --summarize` sends the merged titles, numbers, types and
scopes in one `generateContent` call, and writes the answer back into the notes
it already built:

- `summary` becomes a two-to-four-sentence overview of what the release means
  for a user, replacing the mechanical count of changes.
- each `changes[].title` becomes one sentence describing what the reader will
  notice, replacing the Conventional Commit subject.
- `number`, `url`, `type`, `scope` and `author` are never sent back to the
  notes from the model. Links are rebuilt from the changelog, so every merged
  pull request stays linked exactly once whatever the model returns.
- `action_required` stays mechanical. It is the one safety-critical sentence in
  the announcement and the model must not soften it.

**The schema does not change.** The notes stay `usl-release-notes/v2` with the
same fields and the same limits, so an operations image older than this change
still validates and renders them. That is deliberate: `_object` in
`operations/release_manifest.py` requires an exact field set, so a new notes
schema would make `release plan`, `prepare` and `activate` fail on any
operations image that predates it — blocking a healthy release. The only
version-dependent behaviour left is cosmetic: an older image still prefixes
each line with `type(scope):`.

The workflow passes `--summarize` only when the `GEMINI_API_KEY` secret is set
and the push is to `refs/heads/19-usl`. A staging release is never announced —
`release notify` is production-only — so summarizing one would spend on notes
nobody reads. Nothing else has to be enabled: removing the secret returns the
changelog to its mechanical form.

Every failure keeps the mechanical changelog and the job still succeeds. A
missing key, an unreachable provider, an invalid answer, a sentence carrying
markup or a link, a number that was never merged: each degrades that one field
and leaves the rest. `--strict` does not cover the summary, because a missing
summary loses no changelog, while fallback notes do.

The key never reaches a command line or a URL: `operations/gemini.py` reads
`GEMINI_API_KEY` from the environment and sends it in the `x-goog-api-key`
header, refuses redirects so it is never replayed at another host, and never
relays provider prose, which can echo prompts. The call carries no tools and no
stored state, and merged titles are given to the model as untrusted data.

The operations image includes a pinned Docker client and Compose plugin, so the
fixed host launcher does not depend on whatever client happens to be installed
inside another application image. Docker CLI remains at 28.5.1; Compose is
pinned separately to the official 5.5.0 multi-architecture image, with release
binary SHA-256 checks for amd64 and arm64. Compose 5.5.0 first includes
[the native `config --hash` env_file fix](https://github.com/docker/compose/pull/14002).
The previous 2.40.3 plugin hashes an unresolved service environment while `up`
hashes its resolved values. A service using `env_file` can therefore fail the
post-recreation identity check even after its correct container starts.

Keep the native configuration-hash, image, mount and network comparisons. Do
not work around this defect by rendering configuration and parsing it again:
that introduces another secret-bearing representation and can reinterpret
literal dollar signs or relative paths. The pinned plugin handles those inputs
through Compose's normal resolution. The
[5.5.0 release notes](https://github.com/docker/compose/releases/tag/v5.5.0)
also describe a possible first-up recreation after image-digest reconciliation
changes; the existing serialized cohort reconciliation handles this transition.

The disposable recovery proof must use the plugin from the built operations
image, rather than the workstation plugin:

```bash
docker build -f docker/backup.Dockerfile -t usl-operations-qa .
USL_RUNTIME_DOCKER_QA=1 USL_RUNTIME_QA_OPERATIONS_IMAGE=usl-operations-qa \
  python3 -m unittest scripts.tests.test_staging_wake_docker -v
```

It exercises the admitted A / failed B / desired C recovery with service-level
relative `env_file` and bind paths, literal dollars, empty and absent values,
inline precedence, a rejected volume identity mismatch, independent MCP
retention, matching container IDs, network drift and unchanged marker volumes.
Set `USL_RUNTIME_QA_PREVIOUS_OPERATIONS_IMAGE` to the previous operations image
to seed B with its shipped plugin and qualify the version transition too. The
fixture owns and removes only its generated containers, images, networks and
marker volumes; no Odoo database or provider is involved.

## Backup capture maintenance

An ordinary production or staging backup is captured online: it uses the
existing runtime operation lock, creates no maintenance marker and stops only
the Sign and Step CA services while it copies their recovery material. A backup
captured with `--leave-quiesced` (the release path) uses the existing runtime
operation lock, enables the native gateway's maintenance marker before stopping
writers, and removes its own marker only after the existing Compose `up --wait`
has resumed them. The marker is created exclusively. A release-owned, empty or
legacy marker is preserved byte for byte; a marker replaced by another owner
is retained. An unhealthy resume keeps maintenance enabled for recovery.

| Input | Maintenance behavior |
|---|---|
| Ordinary (online) production or staging backup | No marker; Odoo, Paperless and MCP keep serving. Only Sign and Step CA stop, briefly. |
| `--leave-quiesced` production or staging backup | Owned marker during capture; production MCP receives the existing JSON 503 and `Retry-After: 60`. On success the marker stays for the release (next rows); it is removed only after a failed capture's healthy resume. On the staging gateway the marker covers Odoo/WebSocket; direct loopback staging MCP remains outside it until its separate routing companion is delivered. |
| Release-owned or legacy maintenance | Preserve the existing marker through capture, resume and errors. |
| Successful `--leave-quiesced` capture | Preserve maintenance and leave writers quiesced for the caller. |
| Failed capture or partial stop | Attempt the existing healthy writer resume; remove only the capture's marker after success. |
| Unhealthy resume | Retain the capture's marker. |
| Changed baseline during quiesced upload/verification recovery | Retain the capture's marker. |
| Concurrent backup/release operation | The existing runtime lock refuses overlap before writer or marker changes. |
| Local/bootstrap runtime without a gateway | Retain the existing capture/resume behavior; no gateway is provisioned. |
| Upload/verification retry from an existing capture | No new writer freeze or maintenance claim. |

The 12 November 2026 incident mapped to the ordinary proof-backup class of that
time: its 111-second writer freeze temporarily removed the MCP Docker DNS
upstream and returned gateway 502. Online capture removed that class: the proof
backup no longer stops Odoo, Paperless or MCP. Receipts of that class stay
valid input. The retained pre-release backup from the same day is the other
legitimate class: qualified v2 receipt, non-null quiesced evidence,
`writers_quiesced=true`, and `writer_interval_complete=false`. It must keep
release-owned maintenance. Tests use synthetic equivalents of both classes;
private receipts and payloads remain on the host.

The opt-in Docker fixture uses the exact checksum-pinned native production and
staging gateway configs, a synthetic HTTP writer, no published ports or
external networks, and its own generated Compose project. It verifies
200→503→200, the existing body/Retry-After, capture failure recovery, and
preservation of a pre-existing marker while writers stay quiesced. Production
MCP and staging Odoo coverage are distinct. Run it against a reviewed GitOps
checkout:

```bash
USL_BACKUP_GATEWAY_QA=1 \
USL_BACKUP_GATEWAY_CONFIG_ROOT=/path/to/gitops/komodo/stacks/prod-odoo-nbg1-2 \
python3 -m unittest scripts.tests.test_backup_maintenance_docker -v
```

A controlled 503 signals a real writer outage. It does not promise a particular
error presentation in an external MCP client or uninterrupted access while
writers are quiesced. No provider binding, delegation or admission authority
changes.

## Read-only observation

`scripts/usl-stack-observe <target> <observation>` is the agent-safe view of a
deployed runtime. It maps six observations (`runtime`, `release`, `health`,
`smoke`, `storage`, `announcements`) to their read-only verbs, and it runs
them under `observation_only()`: every runner a target hands out is a
`ReadOnlyRunner`, which refuses before execution anything outside a short list
of reads: `cat`, `test`, `stat`, `df`, `du`, `findmnt`, `sha256sum`,
`readlink`; `docker ps`/`inspect`/`logs`/`info`; `docker compose ps` and
`config --services|--format json`; `curl` with only the options the probes
use; and Compose `exec` probes. A `psql` probe must have the exact shape
`_psql` sends and a single SELECT with no data-modifying keyword or function
outside string literals. A `python -c` probe must parse, and its syntax tree
must contain no file, process or HTTP write and no import of `subprocess`,
`shutil` or similar. Directory creation, file writes, `docker pull`, locks,
Compose lifecycle verbs and any command with standard input fail with
`observation refused a write-capable command: <verb>`. The embedding request
the health probe sends to the shared Ollama is a computation, not a write, and
is allowed. The one exception is the
announcement audit's `odoo shell`, routed through `run_reviewed_read` because
its program never commits and the shell rolls back at exit;
`scripts/tests/test_observation_read_only.py` fails if a second caller appears.

`release` reads the legacy `release-state.json` and the fixed launcher's exact
`runs/release-<identity>.json` files. The only additional host command allowed
is a depth-one `find` that prints matching names and file types; mutation and
execution options remain refused. Failed-attempt archives and sidecars do not
participate in status selection.

A single running run takes precedence over terminal history. With no running
run, the validated active generation's release manifest selects the matching
terminal run. Multiple running runs, malformed state and terminal history
without an active-release match produce explicit errors; timestamps never
choose a winner. Production and local targets retain `idle` before a run exists.

Staging reports the latest instrumented `staging-upgrade` attempt from the
launcher. The response contains the release identity, desired-state digest,
observed phase and timestamp. A running attempt must still hold the observer's
file lock with the same attempt token. If its writer has stopped without recording a terminal
result, the observer reports `interrupted`. Staging with no progress record or
legacy run reports `unobserved`. The runtime and health observers still report
the current active generation, including when a separate staging reset took
place after the last upgrade.

Fixed-v3 responses use `usl-release-status/v1`, identify
`source_schema: usl-fixed-release-run/v3`, and include the validated source
checksum, release, attempt, status, phase, completed stages and stage digests.
The complete native checksum and every stage digest are checked before
projection. Private `evidence.value` trees are omitted. Failure metadata and
recovery boundaries are reported when present. This is observation of launcher
progress, not a replacement for the separate admission or health checks.

The synthetic `scripts/tests/fixtures/fixed-release-run-v3.json` was emitted by
GitOps' native `run_stages` on 2026-11-12 with deterministic, disposable stage
handlers, paused at `post-admission-backup`. The producer source SHA-256 was
`be20a0f345110a7cd51091ac51d2aa60b131eb7278578ba63436208ee6a18106`.
No host state or private evidence was copied into the fixture.

Health and smoke share their MCP check with releases. A release provisions the
authority override (`authorities/mcp-<sha256>.json`) from the launcher's
pinned GitOps checkout. An observer does not have that checkout, which is why
`smoke` used to stop with "exact GitOps identity is missing", and it must not
provision anything. It follows MCP's own captured Compose labels, since an
independent MCP deployment may advance separately from Odoo. A final override's
`.source.json` binds the immutable GitOps run, exact commit marker and image to
the ledger and manifest that derive its authority digest. This permits recovery
of an older Odoo base while retaining a compatible, independently admitted MCP.

Older overrides without source metadata retain the same-base validation path.
For a split historical source, observation can resolve the exact authority
digest or the independent launcher's fixed candidate/rollback YAML against
retained immutable ledgers. One fixed read-only host probe inventories at most
1,000 runs under the fixed GitOps root, avoiding one SSH request per archive.
The observer permits only that exact program and a staging or production argument;
all checks remain read-only. A missing or invalid source fails with recovery
context, and observation never creates provenance or rewrites an admission.

`smoke` under observation also validates the immutable receipt of the running
generation, `generations/<generation>/admission.json`: schema, `admitted`
status, target, the active release identity, the generation and the receipt's
own digest, and the snapshot named by the active state. An adopted cohort has
no receipt, so smoke fails with `release:admission-receipt` rather than report
an admission it cannot prove. A GitHub deployment marked `success` says the launcher reported a
release; the receipt check is the independent proof that the host admitted
that release in that generation. The retained `control-plane-execution.json`
artifact lives with the GitOps pipeline, not on the host, and is not read here.

When `health` or `smoke` refuses a release, `usl-stack` names the failed
controls on standard error. Failed work has one code per queue:
`odoo:failed-mail`, `odoo:failed-bank-imports`, `odoo:failed-payments` or
`odoo:failed-signature-archives`. Correct the failed work, then start the
release again.

`smoke` never refuses a release for a failed document. It reports the number in
`controls.odoo.failed_documents`. Most often it is one file that Paperless did
not archive. The number alone cannot tell that from an archive service that
answers but does not work: it returns errors on uploads, refuses the account of
Odoo, or never finishes a file. Look at the messages when the number grows. Two
other checks still refuse:

- `health` refuses when the archive service is down or unhealthy
  (`paperless:http`, `paperless-webserver:unhealthy`);
- the comparison before and after the upgrade, before activation, refuses when
  the number of failed documents grows. Nobody can add a file then, so the
  release caused it. After activation, a document that fails does not refuse.

The failures wait in the **Needs attention** view, which the Documents sidebar
does not list. Open it with this path on the Odoo host:
`/odoo/action-usl_documents.action_documents_workspace?usl_filters=%7B%22workspace%22%3A%22attention%22%7D`.
Read the message and select **Dismiss**. Only a Document User who sent the file
or a Document Administrator can do this, and the company of the file must be
selected. The view shows the 20 newest items; reload it after you dismiss some.
If the view is empty, check the selected companies, check that you are a
Document Administrator, and clear the search.

## Rollout of the production planner

The native production planner rolled out on 2026-09-06 with release
`0c453b55`. A native production rollout needs two parts:

- an operations image that contains commit `ba3e6a44d` of this repository.
  It accepts a `usl-module-upgrade-plan/v1` plan on a production target.
- the GitOps launcher from merge request !299 of `unstaticlabs/infra/gitops`.
  It derives the production plan with `release plan` and passes that plan to
  `release prepare` and `release reconcile`.

An operations image with this change rejects an old promotion envelope with
`upgrade plan fields differ`. No supported launcher sends that envelope.

## Restore and admission

A restore creates labelled volumes and a private materialization network for a
new generation. It verifies the source snapshot and original release, restores
the databases and durable resources, reuses compatible OCR, previews, Tantivy
and vectors, applies the exact candidate plan, neutralizes staging, and starts
the candidate only after offline materialization succeeds. While the isolated
candidate database is still attached to its temporary private PostgreSQL
container, its Docker client receives only that database’s password from the
protected environment file on the target host. Recovery proofs use the same
selection for each database. The controller then applies the target's complete
scheduled-action
policy through Odoo's ORM. Production receives its explicitly gated set and
staging receives no active jobs. Unknown, missing or ambiguously identified
jobs stop the candidate before the active generation is touched.

Odoo keeps its HTTP sessions as files beside the filestore, and materialization
restores only `filestore/<database>` into the candidate's new data volume. A
rollout onto the same target therefore copies the outgoing generation's
`sessions` directory into the candidate before it starts, so people who were
signed in stay signed in instead of returning to the Pocket ID login screen.
The copy is host-side between the two generation volumes: session material
never enters a backup repository and never crosses an environment boundary, so
a staging reset from production starts with an empty session store. Session
continuity is convenience state rather than an integrity control. The run
records it as `session_store_preservation`, and a failure is reported there
rather than failing the release.

That receipt states an outcome, not an intention. Before copying, the run reads
the outgoing store and records the identifier of every session that is signed
in; after cutover it reads the store the live generation is actually serving
and reports how many of those identifiers are still there. It compares
identifiers rather than session ids because Odoo rotates the id of a live
session every few hours while keeping its identifier, so a rotation is not
mistaken for a sign-out. Identifiers are recorded as digests, so the evidence
carries no session material. The status is `preserved` when everyone survived,
`diverged` when the copy itself dropped someone, `lost` when the live
generation no longer serves a session the rollout carried, and `unverified`
when the store could not be read after cutover. The release is already live by
then, so none of these fail it — they answer "was I signed out by this
release?" without an investigation.

The copy also leaves the outgoing store's abandoned sessions behind. Anything
that reaches Odoo without signing in is given a session file, including the
uptime probe, which mints one a minute and never returns; Odoo only reaps them
after a week. The rollout carries the sessions that are signed in plus the
anonymous ones touched within the last hour, which are the in-flight Pocket ID
handshakes it must not interrupt. Pruning happens on the candidate only: the
outgoing generation's store is the rollback target and is left exactly as
found.

An ordinary `19-usl-staging` release never selects a production snapshot. It
takes an attempt-bound staging checkpoint, clones the current staging database,
filestore, Paperless state, staging Sign material, MCP OAuth vault and reusable
OCR/vector caches, then upgrades that clone. `reconcile-staging` performs the
neutralized cutover, internal admission and durable receipt atomically. The
gateway remains in maintenance until the control plane completes its public
checks. If those checks fail, the same attempt may restore the exact previous
staging generation while maintenance remains continuously proven.

A production-derived staging refresh is a different operation. Before the
production attempt, `staging-reset-intent` captures the full current staging
runtime identity. Only after production admission and a newer qualified
production backup may `staging-reset-from-production` consume that backup. A
changed staging identity returns a content-digested
`usl-staging-reset-deferred/v1` receipt with the intended and observed
generation, release and runtime CAS values. The reset does not touch staging or
fail the successful production release; CI reports the receipt as a warning.
Production runtime secrets, Sign keys and
MCP OAuth data never cross environments; the reset preserves the paused,
environment-owned staging OAuth vault and records non-secret source and
destination tree identities. A run with no production change performs a
backup and disposable recovery proof only—it does not reset persistent staging.
The same proof also runs every four hours (GitLab schedule `20 */4 * * *`, UTC).
The GitOps launcher invokes the public interface with a stable attempt ID and a
dedicated evidence root:

```bash
scripts/usl-stack recovery-proof run \
  --target production \
  --proof-id "$DAILY_ATTEMPT_ID" \
  --evidence-directory /var/lib/usl-recovery-proofs \
  --json
```

The command qualifies the production backup before it creates a proof resource.
It then performs a candidate-independent same-release restore using only
proof-labelled volumes, a private network and database-only containers. It
never invokes staging reset, release reconciliation, activation, gateway or
runtime-ledger restore paths. The retained completion receipt binds the release
manifest, backup receipt, durable and cache snapshot IDs, restored controls,
owned-resource inventory digest, cleanup result and unchanged production
runtime identity.

Backups that deliberately leave writers stopped persist a canonical
`usl-backup-quiescence/v2` receipt before stopping and advance it immediately
after the stop. The fixed launcher holds its kernel lock across the complete
operation. Its failure handler can therefore use `resume-staging` to remove
only an exact crash-left inner backup lock and restart only the receipt-bound
writer set. Wrong owners, missing host-side receipts and changed runtime
content fail closed.

Production Sign secrets are restored only to a production generation. Staging
keeps its own Pocket ID, Sign and runtime secrets and never mounts production
Sign PKI or MCP OAuth grants.

`release prepare` is the mandatory pre-downtime gate. It validates the target
secret contract, storage paths and external networks, pulls every immutable
Odoo-cohort image, measures candidate capacity, validates the plan checksum
and its candidate binding, and renders the exact target Compose topology with
release images, resource limits, generation volumes, Sign mounts, and
production quarantine settings. The MCP
image remains the immutable digest from the environment's independently
admitted GitOps MCP ledger; an Odoo prepare, restore, activation, rollback, or
recovery proof must not replace it with the historical tested MCP identity in
the Odoo manifest. The runtime validates that ledger against the stored MCP
release document and Odoo support contract; an uncommissioned legacy ledger
without signed release evidence is not runtime authority. It then appends a content-addressed
MCP override after every generation file. This final override also supersedes
historical overlays during start, abort and rollback. Runtime and preparation
evidence bind its digest, so changing MCP authority invalidates a stale retry.
It returns a
content-addressed render receipt and does not stop, recreate, or reconfigure a
running service. `release reconcile` repeats this gate so a caller cannot skip
it accidentally. Host releases must supply an immutable GitOps archive root
and its exact 40-character commit. The archive marker, Compose paths, rendered
services, and commit are validated and bound into the preparation receipt;
neither a mutable checkout nor the currently running container labels can
silently select a different topology later in the attempt.

Every rollout attempt has an identity distinct from the desired release. The
controller binds preparation, observed public HTTP 503 evidence, generation,
backup and final admission to that attempt. `release reconcile` requires a
digested `usl-maintenance-admission/v1` receipt for the same target and attempt,
with exact 503 coverage of Odoo HTTP and WebSocket plus every public Paperless
and MCP writer ingress affected by the release,
then consumes the attempt exactly once. Its immutable attempt claim binds the
source snapshot, candidate release, exact checksum-bound upgrade plan, archived
GitOps commit and Compose render, preparation and maintenance receipts,
baseline, and new generation into one operation-bundle digest. Quarantine and admission
receipts must carry that same digest; mixing evidence from retries or concurrent
promotions fails closed. In production reconciliation stops at an immutable
`usl-release-quarantine/v2` receipt. The controller must complete every
rollback-eligible check and candidate backup before it calls `release activate`
with that exact receipt. A failed or interrupted attempt is
terminal: after verified recovery, automation must create a fresh attempt and
fresh backup/generation identities. It may never reuse an old pre-release
snapshot merely because the desired release is unchanged. Only the immutable
`usl-release-admission/v2` receipt written after final health, smoke,
preservation, and side-effect checks proves admission; an active image plus a
healthy endpoint is not sufficient. Historical v1 boundary receipts remain
readable for exact rollback and audit only; they do not claim the v2 runtime
evidence binding.

Production candidates remain quarantined behind maintenance until activation.
Odoo starts with zero cron threads, a closed SMTP endpoint, disabled regulatory
flags, and a neutralization marker. The candidate database records and disables
the exact active incoming-mail server, while the versioned cron policy may be
checked without any scheduler thread executing it. Paperless starts with every
scheduled external or destructive task disabled. After health, smoke, business
preservation, release-owned controls, and the candidate backup pass, the
controller crosses the irreversible boundary with `release activate`. That
command writes an immutable, attempt-bound forward-only receipt immediately
before its first database activation mutation. A killed invocation resumes the
same idempotent activation, but automatic rollback is permanently refused once
that receipt exists—even if the process stopped before it could write final
admission. The command then explicitly clears
the matching quarantine identity, restores only the recorded approved incoming
server, replaces the quarantine overlay with the admitted environment, recreates
the affected services, and repeats health and smoke. The side-effect admission
check runs while the quarantine overlay is still active, so an invalid SMTP,
inbound-mail, cron, or regulatory contract cannot race a newly started worker.
Any failure before `release activate` rolls back while public ingress remains
closed. Once activation begins, recovery is forward-only because an external
worker may have observed the new state.

An online backup stops no writer, so its receipt records no writer interval and
no writer-freeze SLA result (`capture_mode: "online"`); `capture_pause_seconds`
is the time Sign and Step CA were stopped. A capture that deliberately leaves
writers stopped has no synthetic completion time or SLA result either; the
release controller must close that interval only when the admitted generation
starts.

Admission compares captured before/after controls rather than merely checking
that tables are non-empty. Controls are deliberately separated into three
classes:

- business-history controls must remain exactly equal through restore and
  upgrade, including posted Accounting and reconciliation fingerprints;
- release-owned access controls may change. A plan that production derives
  itself carries no staging digest to compare;
- known pending queues may drain while writers are stopped, but may not grow,
  and every failed queue or cron count must remain zero. Failed documents are
  the exception: their number may not grow.

Unknown or missing control fields fail closed. Control manifest v2 adds
fingerprints for company structure, user/company/group authority, Pocket ID
links, Agent ownership and delegated access, balances per company/account/
currency, journal controls, lock dates, group implications, cron policy, and
Paperless document identities, tags, permissions, and Trash. Historical v1
snapshots remain restorable into a v2 runtime, but a v2 snapshot may not
regress to the weaker v1 controls. Counts and fingerprints also cover
attachments and filestore coverage, Projects, Platform Billing, and TESE.
The immutable operations image carries the versioned 55-cron policy. After
candidate convergence, read-only smoke admission independently rejects
unknown, missing, ambiguously identified, unexpectedly active, failed, or
overdue scheduled actions. Production's explicit gate decisions and staging's
fully neutralized state are separate target policy.
Sign service identities and semantic MCP OAuth-vault controls are implemented
as read-only admission evidence. Their live staging, recovery, and rollback
drills remain activation gates. Production admission is read-only; mutation
journeys belong in CI and staging.

Candidate health is measured through target-host loopback ports while the
stable gateway still serves maintenance. Odoo HTTP and websocket probes use
their distinct host ports; Paperless and MCP use their private host bindings.
The fixed controller therefore runs with host networking and must not use a
public route as pre-reopen evidence. Public HTTPS and websocket checks are a
separate post-reopen control-plane gate.

The gateway is not part of an Odoo release generation. Activation, candidate
rollback, canonical rollback, and `runtime start` name the complete application
cohort explicitly and use dependency-free Compose starts, so none of those
paths can reconcile or recreate the gateway. First staging adoption is the only
release operation allowed to create it. Before activation, the controller
compares the canonical and generated gateway as normalized rendered services.
It replaces the checkout-dependent `gateway.conf` bind source with the file's
SHA-256 content identity, so different immutable checkout paths do not create
false drift. The controller also copies that exact content to a persistent,
content-addressed path and appends an override for new gateway creation. The
running gateway may still name a deleted launcher snapshot, so admission
strictly validates that recorded path shape without reopening it. It requires a
valid Compose hash label and compares the container's image, command, resource
and security settings, mounts, live configuration digest, networks, aliases,
and health with the canonical contract. Missing, malformed, or unequal
evidence fails before any cohort service stops.

The first v3 staging release has one additional, automated ingress-adoption
step. After the controller creates the maintenance marker and before it pauses
writers, it runs `scripts/usl-stack --target staging runtime adopt-gateway
--json`. The command validates the recorded legacy Compose runtime and the
canonical GitOps gateway, transfers the single `odoo-staging` Cloudflare alias,
restarts only the detached legacy staging Odoo origin so Cloudflared cannot
retain its pooled direct connection, waits up to two minutes for that exact
container to become healthy, and requires public HTTP and websocket probes to
return the maintenance 503. Production and the shared Cloudflared service are
not restarted. A retry that finds the healthy gateway already owning ingress
does not restart legacy Odoo again.
If any transfer or gateway check fails, rollback keeps the admitted maintenance
gateway online until the legacy origin is healthy, then restores the exact
legacy aliases. If legacy health does not recover, ingress remains safely in
maintenance instead of being pointed at an unavailable origin. Repeating the
command after interruption is safe.

One operation lock is held per exact target, and a second host-wide lock
serializes Odoo, MCP, and recovery procedures. Backup stages persist evidence
and support bounded resume. Interrupted partial capture workspaces are safely
recreated, while completed uploads are reused instead of taking a second
snapshot. The fixed launcher persists every canonical release stage as an
atomic, checksummed JSON record and resumes only where the same attempt has
remained continuously closed and its active baseline is unchanged. It rejects
tampered evidence and will not resume a post-reopen failure as a rollback.
Candidate generation names and pre/post-release backup run IDs are
attempt-derived, so a rollback followed by reopen terminally invalidates them
instead of reusing an older database snapshot for the same desired release.

Public status and abort operations reject malformed state instead of rewriting
it. A release backup can leave all cohort writers stopped after successful
capture; capture failure always restarts them. If an interruption leaves an
unadmitted candidate active, the controller restores and validates the previous
generation. If it reopens access, the attempt becomes terminal and the next run
must prepare a fresh attempt, capture fresh backup identities, and create a new
generation. Full live interruption drills remain an activation gate.

## Failure boundary

Before user access reopens, a failed candidate is stopped and the untouched
previous generation is restored. `release abort` requires the exact consumed
attempt and is permitted only while the target gateway retains the valid,
digested maintenance marker for that same target and attempt. Production
refuses every generation with an activation or final admission receipt.
Staging may roll back after internal admission but before public acceptance
only when the exact admission receipt matches the attempt and fresh read-only
checks prove the database, crons, inbound/outbound queues, regulatory flags and
Paperless external tasks remain neutralized. It otherwise fails closed.
The abort path
recognizes an already-restored attempt idempotently, and reconstructs the one
recorded rollback generation from validated state, starts it, and runs both
health and read-only smoke admission. The fixed production launcher removes
maintenance only after that proof; failed or ambiguous recovery leaves the
HTTP 503 in place. After access has reopened, automation must never discard
current data by restoring an older database; recovery requires a forward fix
or explicit incident approval.

During the one-time staging v2-to-v3 transition, `active.previous` also carries
the stable fields of the captured legacy Compose identity. Admission accepts
only the staging validation directory, exact generation overlays, approved
staging environment file and expected service perimeter. This lets failures
after activation restore the real legacy `odoo` service without turning the
state file into an arbitrary host-path execution surface. That service is
recreated with its recorded volumes, detached from Cloudflare before it starts,
and exposed only through `odoo-staging-app` behind the stable gateway. Rollback
therefore cannot reintroduce duplicate public aliases; an incomplete rollback
keeps maintenance closed.

Persistent resources declare one of three storage tiers. On production hosts,
`bulk` is the Hetzner EXT4 Volume mounted at `/srv/storage`, `database` is the
local-NVMe `/srv/db`, and `local` covers small host security state. PostgreSQL,
the Paperless broker and the MCP OAuth vault use generation-specific
bind-backed Docker volumes below
`/srv/db/usl-odoo/<target>/generations/<generation>/<role>`. Images, layers,
filestores, Paperless content and ordinary named volumes remain Docker-managed
on the bulk tier. Active, candidate and rollback database paths are therefore
independent; a static singleton database bind is forbidden.

A production host can also have one local disk and no Hetzner Volume. Then
`/srv/storage` and `/srv/db` are folders on the root filesystem. Such a host
declares `"layout": "single-disk"` in `/etc/usl-storage.json` (schema
`usl-host-storage/v1`). A host without the file, or with no `layout`, or with
`"layout": "split"`, uses the split layout above. The tooling refuses a
contract with another schema or an unknown layout.

`storage plan` is read-only and measures every adopted source, its tier and the
two-copy requirement needed to create an initial active and retained rollback
generation. `storage adopt` additionally requires persistent maintenance,
stopped cohort writers, a 64-character recovery snapshot and an exact
target/generation/snapshot confirmation. It copies with archive, ACL, xattr,
hard-link, numeric-ID and sparse-file preservation, checksum-verifies each
copy, and writes `active.json` only after both generations exist. `storage
status` rejects legacy database volumes, wrong bind options, shared bulk/DB
filesystems, or Docker/containerd roots outside `/srv/storage`. It compares
the device of each tier, so two binds of one filesystem count as shared. On a
declared single-disk host, it accepts one shared filesystem only if both tiers
are on the root filesystem of the host (see below).

Capacity admission groups tiers by the filesystem device that actually backs
their paths. `/srv/storage` must hold the measured candidate bulk delta plus
the full 6 GiB reserve. Local NVMe must hold the transactional/local candidate
delta plus its 2 GiB hard reserve; the existing 8 GiB warning remains. A single
filesystem shared by multiple declared tiers receives its reserve once, and
active/rollback bytes already represented by free space are never added again.
Checks run before and after image pulls and again before activation. Cleanup
removes a transactional directory only after its labelled Docker volume is
removed, it is outside active/rollback, its exact generation-derived bind is
verified, and the database and bulk devices are distinct. On a declared
single-disk host, cleanup accepts one shared device only if both tiers are on
the root filesystem of the host.

A tier is on the root filesystem of the host if `findmnt --target <tier>`
shows one of two views. On the host, the mount target is `/`. In the release
container, the launcher binds the tier path from the host, so the target is
the tier path and the source is `<device>[<tier path>]`. Both tiers must show
the same device. A filesystem mounted at `/srv`, at the tier path, or a bind
of another path does not pass.

## Activation boundary

The workflows and GitOps procedures are intentionally shipped disabled first.
The desired GitHub branch protection is versioned in two payloads. `USL
Distribution — Staging` targets only `19-usl-staging`, requires the aggregate
qualification, and batches qualified changes through its merge queue. `USL
Distribution — Production` targets only `19-usl`, permits one merge-queue entry
at a time, and separately requires the `USL source policy`, `USL compatibility`
and `USL production promotion` checks. Both rulesets require
zero approving reviews by design. There is no required-deployment-environment
gate. The source policy accepts a production pull request only when it comes
from `unstaticlabs/odoo:19-usl-staging` or an
`unstaticlabs/odoo:urgent/**` branch; a fork cannot pass by reusing one of those
branch names. A staging pull request accepts any feature branch and, for the
back-merge, `unstaticlabs/odoo:19-usl`; that source carries the same repository
check, so a fork cannot pass by naming a branch `19-usl` either. Staging never
accepts itself as a source.

The `USL source policy` and `USL production promotion` jobs run only for a
pull request or merge group whose base is `19-usl`. On a staging pull request,
a staging merge group or a back-merge run, the workflow skips both jobs and
names them `USL source policy not applicable` and
`USL production promotion not applicable`. A skipped job under a different name
never satisfies a production required check. GitHub therefore waits for the
actual production qualification of a commit before it admits that commit to
the production merge queue, even when staging already ran on the same commit.

For a production pull request, `USL qualification` retains a small digest-bound
artifact containing the pull-request number, source and base commits, exact
qualified Git tree, database mode and child results. The promotion check
validates that artifact in the same run. GitHub's merge-group event does not
carry the original pull-request source fields, so the merge-queue run resolves
exactly one associated PR through the GitHub commit API, downloads the latest
successful artifact named for that PR and source head, and requires its
qualified tree to equal the merge-group tree. Missing, stale, wrong-source,
wrong-base or tree-mismatched evidence fails closed and requires fresh PR
qualification. The old within-run evidence attestation round trip is removed;
release artifact and component signatures remain enforced at GitOps intake.

A repository administrator applies the rulesets after both
permanent branches and the `staging-release` environment exist:

```bash
GH_CONFIG_DIR=/path/to/authorized/gh \
  gh api --method PUT \
  repos/unstaticlabs/odoo/rulesets/22231715 \
  --input operations/contracts/github-usl-distribution-ruleset.json

GH_CONFIG_DIR=/path/to/authorized/gh \
  gh api --method PUT \
  repos/unstaticlabs/odoo/rulesets/21452332 \
  --input operations/contracts/github-usl-production-ruleset.json
```

If either ruleset does not yet exist, use `POST` on
`repos/unstaticlabs/odoo/rulesets` for that payload instead of inventing a
duplicate name. The payloads preserve merge commits, resolved conversations,
zero-review unattended operation and the all-green merge queues while
preventing an untested staging commit from reaching production.

Enable them only after the GitHub/GitLab protection and credentials are in
place, the fixed Komodo launcher is installed, and all of these drills pass:

1. qualified production backup and clean staging restore in under 30 minutes;
2. release-A to release-B upgrade using the staging-produced exact plan;
3. injected staging failure with the old generation still available;
4. injected pre-reopen production failure with verified rollback;
5. maintenance routing and all notification destinations;
6. canonical product database boundary and read-only admission.

The Odoo Online export is never a release or rollback source. The admitted
production database remains authoritative.
