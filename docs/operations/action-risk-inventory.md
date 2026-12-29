# Distribution action-risk inventory

The action-risk inventory is the release contract for the exact delivered Odoo
registry. It complements Odoo ACLs and record rules; it does not add another
CRUD permission. Every externally reachable product action and every
consequential internal mutation sink must be discovered, reviewed, classified
and covered by automated evidence. There is no legacy baseline, wildcard
exception or “review later” state.

The two authoritative product artifacts ship in `usl_access_control`:

- `policy/action_surface.json` is generated from the reviewed source and exact
  runtime registry;
- `policy/action_policy.json` contains the explicit classification and evidence
  contract for each stable action key.

Two compiled derivatives ship beside them and are what the running server loads:
`policy/protected_runtime_policy.json` and
`policy/agent_readonly_runtime_policy.json`. Both are the exact recompilation of
the reviewed pair, and `check-source` proves it by recompiling and comparing the
whole artifact rather than trusting a recorded digest.

The canonical combined SHA-256 of all four is stored in release identity,
embedded in the Distribution image label
`com.unstaticlabs.odoo.action-risk-policy-sha256`, and verified against the
database and candidate before production admission. That label is the value the
audit trail names as the policy an action was judged against.

## No artifact records a digest of itself

None of the four files stores `surface_sha256`, `module_set_sha256`,
`qualified_policy_digest` or `runtime_policy_sha256`. Every consumer recomputes
them from the delivered content, and a file that still carries one is refused as
stale — by `check-source` and by the server at load.

They were removed because each was a single summary line that every reseal
rewrote. Two branches touching unrelated modules therefore contended for the
same six lines and conflicted, although neither had read the other's actions:
the 45 MB of per-module data merged cleanly and only the summaries did not. A
one-module reseal now leaves every byte another module owns untouched, and the
two compiled derivatives usually do not change at all.

Nothing was weakened. The self-digests were verified by recomputing them from
the same file, which proved only that the file agreed with itself; the recompile
comparison and the image label are what actually bind the set together.

## Classifications

Every discovered action key appears exactly once in the policy:

| Classification | Meaning | Required evidence |
| --- | --- | --- |
| `read_only` | Cannot mutate product or external state | static/runtime proof that no mutation or external sink is reachable |
| `operational` | A fixed, reviewed product workflow whose ordinary business effects are governed by native Odoo access, company and audit rules | execute the exact workflow and verify its intended effect, access boundary and attribution |
| `recoverable` | A supported product workflow restores the prior governed state and preserves required history | perform, reverse and verify the documented reversal action |
| `protected` | Crosses the irreversible-action boundary | stable guard key plus ordinary-human, Agent, `sudo()` Agent, authorized-human and immutable-audit tests |
| `transport` | Only validates or forwards input to declared classified actions | exact target action keys and proof that no other sink is reachable |
| `system_internal` | Required framework behavior that an ordinary RPC/controller actor cannot invoke | explicit reachability proof and internal caller evidence |

Grouping is allowed only through explicit action-key lists. Module-wide rules,
prefix patterns and wildcards are forbidden because they could silently
classify a newly introduced action.

Authorization or company-scope changes, accounting lock movement, creation or
execution of unreviewed code or jobs, module lifecycle, permanent deletion of
governed business roots or evidence, and external registration or deletion
default to `protected`. An external
effect may be `recoverable` only when its remote reversal and preservation of
local evidence are both tested. Uncertainty is resolved as `protected` until
stronger recovery evidence exists.

`operational` is intentionally distinct from `recoverable`. Posting an entry,
validating a picking, sending an approved message or running a fixed maintenance
job may create an attributable business effect that is corrected by a later
workflow rather than erased bit-for-bit. That fact alone does not make the
action an administrator-only irreversible action. Native ACLs, record rules,
company rules, accounting controls and the owning application's audit history
remain responsible for those normal workflows.

The classifier reviews fixed server actions individually by immutable XML ID.
A fixed action is not protected merely because Odoo implements it with Python
code. The creation or modification of server actions and scheduled jobs remains
protected; a runtime-created or otherwise unqualified server action fails
closed. A reviewed fixed action that reaches a protected sink is itself
`protected`, while reviewed ordinary application actions are `operational`.
Classification may also be state-sensitive inside the smallest semantic guard.
For example, the same attachment deletion entry point allows unattached or
transient upload cleanup but protects evidence already linked to a persistent
business record. A broad model-operation guard is used only when every call has
the protected consequence.

## Required review procedure

For every product, Odoo or pinned OCA revision that changes the discovered
surface:

1. Build the closure with `make action-risk-db`, then run
   `make action-risk-discover` and inspect the candidate diff. Discovery reads
   the `odoo_action_risk` registry and never creates policy decisions.
   The surface takes its module set from that database, so check parity before
   trusting a diff: the installed modules must equal `modules` in the tracked
   `action_surface.json`. Initializing from the tracked `root_modules` is not
   enough on its own, because Odoo also installs every `auto_install` module
   whose dependencies are then present, and the delivered closure does not
   carry them. Uninstall the extras and reload the registry first; a database
   that is one module wide of the tracked set produces thousands of spurious
   entries and hides the change under review.

   Build it from scratch, never over an existing database. A matching module
   set is not sufficient: a few Odoo action records store a raw database row id
   that is fixed on first install and never rewritten — `base.ir_cron_act`
   embeds the id of `mail.ir_cron_module_update_notification`, and the two
   account payment-receipt actions embed the id of the receipt mail template —
   so a registry that inherited another database's rows reports exactly those
   entries as changed. `make action-risk-db` recreates its own database for
   this reason, and `check-source` names the cause when only such entries move.
   Those digests are correct as recorded; reseal them only when an upstream
   change to Odoo or a pinned OCA revision actually moved them.
2. Trace each added or changed entry point through delegates to its mutation,
   `sudo()`, raw SQL, filesystem, messaging and provider sinks. Check its ACLs,
   record rules, company behavior and externally reachable callers.
3. Compare the native Odoo/OCA recoverable workflow with ACL/record-rule
   restriction, an `operational` classification and a protected capability
   gate. Prefer a real recovery path; never label a destructive workflow
   recoverable merely because a button is named “Reset”, and never protect a
   normal fixed workflow merely because it mutates data.
4. Add one explicit classification, consequence, rationale, domain and
   automated evidence identifier. Add a reversal key for `recoverable`, a
   stable guard key for `protected`, exact targets for `transport`, or
   reachability proof for `system_internal`.
5. Add or reference behavioral evidence. Protected authorization must execute
   before any local or remote side effect.
6. Install the central irreversible guard at the smallest semantic boundary
   when the action is protected. Keep ordinary application access in its
   owning module.
7. Run `make action-risk-refresh`. Refresh accepts only reviewed policy; it
   must not invent, copy forward or auto-approve classifications. It seals the
   canonical digest and derives the compact protected runtime policy. After a
   policy-only edit that does not refresh the surface, run
   `make action-risk-compile-policy`.
8. Run `make action-risk-inventory`, the affected add-on tests, and
   `make action-risk-runtime` against `odoo_action_risk`, then compile the
   delivered bundles with `make product-assets`. A release also runs the check on a
   disposable clean installation and the reconstructed target registry.

Agents may divide review into bounded module or functional-domain batches. The
coordinating agent owns the merged snapshot, resolves overlaps, and must finish
with zero unclassified, ambiguous or stale entries. A named human attestation
and reviewer date are not required; the rationale and passing evidence are the
review record.

## Discovery and release gates

`scripts/action_risk_inventory.py` provides `discover`, `refresh`,
`compile-runtime-policy`, `carry-moved-sinks`, and `check-source`. The checker reports stable action
keys, source locations, module identity, normalized implementation digest,
delegates and detected sinks. It fails for an added, removed, changed,
multiply classified, unclassified or stale action; missing rationale/evidence;
a missing reversal, target, reachability proof or guard; product-module drift;
a stale or modified runtime policy; or a mandatory-risk invariant classified
below `protected`.

The complete surface and reviewed classification remain authoritative release
artifacts. Odoo workers do not parse those large files. They lazily load only
`protected_runtime_policy.json`, an exact generated projection of protected
entries bound to both its own digest and the canonical qualified-policy digest.
The source gate proves that projection is exact, and the Distribution image
environment binds it to the qualified image label. A regression test keeps the
worker artifact below 512 KiB.

`scripts/odoo/action_risk_inventory.py` compares the installed module set,
public model methods, routes, stored view buttons, reports, client actions,
crons and server actions with the tracked surface. The clean-registry CI job
runs this exact comparison with `ACTION_RISK_MODE=check`. The reconstructed
target also has a strict finalization check. Release v3 admission verifies the
qualified release identity, compiled controls, preservation, health and smoke
evidence in `operations/stack.py`. Its receipt records those checks.

### Compare action references after a restore

An operator comparing two installations of the **same revision** can identify
two harmless differences: the local ID of the Product Feedback board and the
retained label of the server action generated by the French PDP scheduled job.
Capture the clean reference and the restored candidate with the same language,
collector revision and installed module cohort. In each registry, run the usual
Odoo shell invocation with `ACTION_RISK_MODE=reference-diagnostic` and
`scripts/odoo/action_risk_inventory.py` on standard input. Save the last stdout
line from each successful invocation to a separate JSON file. Compare them:

```sh
python3 scripts/action_risk_inventory.py compare-reference-diagnostics \
  --expected clean.json --candidate restored.json
```

The command exits successfully for identical receipts or for equivalent
references. In the latter case it names each affected action. A different
target, unresolved context, changed code, schedule, model, delegated action,
unexpected execution principal, module change or other changed runtime
fingerprint requires investigation and returns a nonzero exit code.
The Feedback check resolves the board by external ID and checks its project
type and Feedback flag. The window destination, desktop and mobile modes,
ordered effective views, search view and groups are compared by stable external
reference where they refer to records. A record without a portable external ID
or a window with implicit views or embedded actions requires a separate review. The PDP check verifies its declared cron, linked server
action, original `noupdate` bindings, execution order and declared execution
principal. Explicit execution groups or a change to the scheduled action's
execution configuration require review.
The versioned `usl-action-reference-diagnostic/v3` receipts carry counts,
fingerprints, public action keys and fixed diagnostic messages. Actual execution
user identities stay in the registry. The clean-registry checks and release
procedures continue consuming their existing strict inventory and receipts.

Sink keys embed the source file of their helper. When a refactor moves a
method to another file of the same module without changing its code, the
surface loses one key and gains another with the same module, qualified name,
sink kind, ordinal and normalized digest. `carry-moved-sinks --candidate
CANDIDATE [--module NAME]` renames exactly such pairs in the policy so the
existing review follows the code; a removed key with no single identical
successor is reported and stays a manual review. Run `refresh` afterwards so
the sealed surface records the new locations. Moving an entry point still
requires review because its sources change.

## Shared evidence contracts

- `read_only`: exercise the action and prove no reachable local or external
  mutation sink.
- `operational`: exercise the exact fixed workflow and prove its intended
  effect is attributable, company-scoped and governed by the owning
  application's normal access and audit controls.
- `recoverable`: perform the action, verify the changed state, execute the
  declared reversal, and verify governed state and required history.
- `protected`: prove denial for an ordinary human, denial for an Agent, denial
  for an Agent retaining its actor UID through `sudo()`, success for an
  authorized human, authorization before the side effect, and a committed
  immutable audit event carrying the action key and policy digest.
- `transport`: exercise declared targets and prove that no undeclared target or
  sink is reachable.
- `system_internal`: prove ordinary RPC/controller actors cannot reach it and
  exercise the intended internal caller.

Company-scoped actions also require cross-company denial evidence. Accounting
recovery must cover locked periods, reconciliation and retained legal history.
Provider tests use synthetic offline fixtures with
`USL_EINVOICE_LIVE_ENABLED=0` and `USL_EREPORTING_LIVE_ENABLED=0`.

Denied protected calls remain structured
`USL_PROTECTED_ACTION_DENIED` warnings because a database event in the refused
transaction would roll back. Successful protected and Agent mutations are
stored in immutable Distribution Audit events with the stable action key and
qualified policy digest.

## Product feedback actions

`usl.feedback.submission.feedback_submit_initial` is an operational action that
creates one attributable native task in the fixed **Odoo Product Feedback**
Project before any external request. Its elevated region runs only after the
message, source company, exact release identity, sanitized page details and draft
attachment ownership have been validated. Recovery is to retain or move the
Inbox card, or restore the consistent database and filestore backup after a
failed deployment.

The messages-drawer client collects typed action/model/record/viewport
candidates and never a URL or arbitrary browser state. The server rechecks
readable source records. A local DOM renderer reproduces only the visible Odoo
tab, excluding messaging surfaces, alerts, password fields, private-marked
elements, external media and inaccessible frames. It never uses display
capture or serializes HTML to the server. The selected JPEG remains on the
device until Send and can be removed before submission.

`project.task.feedback_withdraw` is a recoverable reporter action on the
reporter's own feedback only. It locks the task, makes active assistant runs
stale, uses Odoo's native cancelled task state and posts an attributable chatter
event. It does not delete the task, files or conversation. Feedback maintainers
can restore the native task state when recovery is warranted.

`usl.feedback.agent.run` is a system-internal, audited orchestration surface.
The minute cron and reporter polling may submit or poll a background Gemini
Interaction. The allowed external targets are Google's fixed Interactions and
model endpoints, one validated HTTPS `/mcp/projects` endpoint, and a
release-pinned public repository URL provided to Gemini URL context. The MCP
credential belongs to a dedicated non-human **Feedback Agent (read-only
service)** identity. It is denied Internal User and Feedback Maintainer group
membership and has read ACLs/rules only for the governed Project surface.

Provider output is untrusted structured data. A private sudo-only apply method
validates state, lengths, category, priority and related-card membership before
updating the same task and posting as the Feedback Assistant. Safe run evidence
keeps hashes and operational metadata, not secrets, prompts, responses or
reasoning. Retry is bounded; provider/configuration failures leave the card in
Inbox and expose only a generic error.

The shared board lets internal employees search, group, read and discuss every
feedback card and attachment. Ordinary users are negative-tested against card
field/stage mutations, activity mutations, follower changes for others,
generic Project creation/deletion and unrelated source-company records. The
explicit **Feedback Maintainer** group is the only non-superuser operator.
Model-level guards also reject generic Project-manager mutation of the governed
Project, its workflow stages and its explicitly marked category tags; this
includes crafted RPC and import paths.
Feedback tasks are company-neutral with a separately validated source-company
field, avoiding company-switch disappearance without opening business data.

## Governed document actions

The LaTeX renderer does not receive an Odoo credential and is not an authority
boundary: Odoo checks report and record access before producing each
company-scoped payload. Renderer health checks and previews use synthetic or
configured company data and are recoverable local diagnostics. Downloading an
existing attachment is read-only.

Official-letter finalization is protected because it snapshots legal identity
and issues an immutable company document. Marking a letter sent is protected
because it records an externally meaningful lifecycle fact, and cancelling a
finalized letter is protected because the issued PDF remains retained while
its legal status changes. Cancelling a draft and creating a draft correction
remain ordinary recoverable workflows. The exact guards are
`documents.letter.finalize`, `documents.letter.mark_sent`, and
`documents.letter.cancel_issued`; authorization must occur before rendering,
attachment creation, chatter or state mutation. Report rendering itself
retains the caller's native model/report permissions and is not a route around
those document-lifecycle guards.

The action-risk discovery, reviewed policy refresh, runtime compilation and
clean-registry checks are required whenever a covered report binding or
letter action changes.

## Boundary

The inventory covers the exact installed Odoo registry and Odoo-facing
integrations. Migration-only services, direct PostgreSQL administration,
Docker, host shell commands and Paperless internals are separate operational
trust boundaries. Any Odoo action that invokes one of those systems is in the
inventory. Runtime-created or otherwise unqualified server-action execution
remains protected because authored code cannot be exhaustively classified in
advance. Fixed server actions and their scheduled jobs are dispatched according
to their exact reviewed classifications. Manually triggering a qualified
ordinary job therefore does not require the Irreversible Actions capability,
while an unknown job or a qualified protected job still fails closed.


## Agent read-only projection

The compiler includes every reviewed `read_only` RPC in the Agent read-only
projection, except methods already using the existing collaboration contract.
A method does not need a second generic-name or individually named helper grant.
Native access, current owner/company ceilings and protected operations remain
runtime responsibilities. Changing an action's reviewed classification still
requires the normal evidence and digest review; method names alone neither
approve a mutation nor veto an already reviewed read.


### Accounting report session effects

The native report client's load, group-toggle and PDF/XLSX export calls need
recoverable temporary state. Their exact model/method keys use the existing
collaboration projection; this does not admit other methods with the same name
or change their reviewed risk classifications. Generic wizard writes, tax
adjustments and official generation actions retain their existing delegation.

For an Accounting delegation that cannot write, the report extension replaces
the generic operation scope with private, identity-bound session provenance.
The cooperative ORM effect check admits native report records, their generated
preview children and the session's export-file attachment. Native ACLs, fields,
owner authority and company checks continue. Native empty create/write/unlink
operations delegate to Odoo without a report-session requirement; guessed
nonempty IDs are never shrunk into an authorized no-op. No other transient or business model acquires
write authority. Existing writable delegations use the unchanged native engine
and operation scope.

The binary field stores its download in an attachment, so inspecting only the
TransientModel would miss a real effect. Qualification must cover native PDF
provenance, XLSX replacement, refresh and source-line identifiers, plus atomic
rollback when a linked closing export reaches its ordinary business-write
boundary. Preserve original business attachments and financial records through
predecessor and repeated upgrades; do not treat temporary export files as a
reason to weaken the release preservation gate.
Native grouping-set aggregation is resolved as an inherited helper effect, not
as a setter because `_read_grouping_sets` contains `_set`. Source discovery
includes the helper implementations for the effective model, and the public
`formatted_read_grouping_sets` runtime digest binds its installed helper MRO.
Real writes in an override remain mutation evidence; a method name or
`@api.readonly` decorator does not override that evidence. Native read-only
formatting may retain `sudo` for relation labels and fold metadata. Review that
read context without treating it as a product mutation.

Authenticated native read-only calls defer best-effort Agent credential usage
telemetry until commit, using a separate writable governance cursor. The
callback retains only the database name, credential ID and timestamp; a denied
or rolled-back request does not run it. Authority, expiry and transport checks
still run before dispatch. Native grouping field specifications also pass their
field identities through the existing secret-field checker, including aggregate
suffixes and nested grouping sets; this does not change the secret field list.

## Exact native structured reads

An Agent that may search and read a model may also read it nested. The reviewed
`web_search_read` actions are `read_only` on every model that inherits the native
implementation in `addons/web/models/models.py` and whose `web_read` and
`search_read` are reviewed reads. Its `@api.readonly` routine calls native
`search_fetch`, `web_read` and result formatting/counting. Two overrides are
reviewed as reads too: `account.move.line` ranks its result for a
reconciliation, and `usl.knowledge.canvas` rewrites a text search. Two models
stay recoverable: reading `iap.account` updates its balance from the provider,
and `ir.module.module` can call the Apps server.

Each exact action keeps its reviewed body digest; the method name is not a
general read grant. A custom override or upstream body change requires another
source review and qualification. In particular, an override that forces ordinary
reads onto a write cursor must not inherit this decision without review. A new
model needs its own `web_search_read` decision, and
`scripts.tests.test_native_structured_read_policy` fails while it differs from
the rule above.

These decisions preserve native model, field, record, delegated owner and
selected-company checks. The ordinary `search_read` path and the classifications
of `create`, `write` and `unlink` stay unchanged. The secret-field check reads a
`specification` at every depth, each field under its own model. Through a
relation, a model hidden from Agents gives only its id and name. Through a
reference, only the record tells the model, so the check refuses every field
name listed as secret for any model. The synthetic HTTP
contract verifies two permitted companies, a third company outside the Agent
scope, private records, an unreadable field, secret fields, missing application
access and mutation rejection even from a permitted read delegate. Full-row
snapshots of projects, tasks, contacts, messages, attachments and companies
remain equal during these read/refusal journeys; credential and security
telemetry are outside that assertion.

The source provenance is recorded by
`native-structured-query-readonly-v1` in `action_policy.json`. Reproduce with
`python3.13 -m unittest scripts.tests.test_native_structured_read_policy` and
the `usl_native_structured_reads` native test tag. The existing inventory
contract suite also verifies that stale overrides require review and that an
unreviewed model does not become readonly from its method name.

After actual canonical runtime discovery, regenerate through
`scripts/action_risk_inventory.py refresh --candidate <runtime-candidate>` and
check the source, runtime and compiled policies normally. Only reviewed
`web_search_read` keys move from `write_actions` to `read_only_actions`; no
wildcard, model ACL, record rule, delegation or additional collaboration token
is introduced. A policy change needs a process restart with the new qualified
policy pin, not a schema migration. Keep every unrelated reviewed decision
unchanged during regeneration.

When qualifying the MCP path against this new contract, use
`ODOO_SEARCH_QA_SPECIFICATION_ALLOWED=1` for the synthetic RO and RW profiles.
Older native contracts can still refuse the structured selection. Preserve
that refusal as an observed result rather than silently retrying it through
a different operation. This classification fix is independent of the
explicit relevance order delivered for Home, tasks, projects and contacts.
