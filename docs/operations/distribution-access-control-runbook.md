# Distribution Access Control Runbook

## Safety boundary

Keep these guards disabled in development, test, staging, reconstruction and
copied databases:

```text
USL_EINVOICE_LIVE_ENABLED=0
USL_EREPORTING_LIVE_ENABLED=0
```

Never test Peppol or French Approved Platform protection against a live
provider. Use the synthetic offline fixtures and mocked provider calls.

## Canonical named-user policy

The finalization policy in `scripts/pocket_id_dev.py` reconciles existing Odoo
users by exact login and email. It does not replace an existing identity with a
new record. Immutable Pocket ID subjects remain attached to the same users.

| Login | Profile | Company scope |
| --- | --- | --- |
| `admin` | sealed local `break_glass` / Full Product Administrator | all approved companies |
| `valentin` | Full Product Administrator | all approved companies |
| `roger@unstaticlabs.com` | Product Administrator | all approved companies |
| `prosper` | Accounting Reviewer | Unstatic Labs and USL MEDIA |

The historical `roger@xaic.cat` record remains inactive/historical and is not
reused as the active Roger identity. It is marked optional: migrated databases
classify the existing record, while clean installations do not manufacture a
historical user.

The policy explicitly keeps **Unstatic Labs** as Valentin's and Roger's default
company even though both users may switch to every approved company.

Apply the normal target-finalization workflow documented in the Pocket ID SSO
runbook. Run it twice during rehearsal. The second run must report the same
Odoo user IDs, provider subjects, company scopes and effective role groups; it
must not create another user or identity link.

After reconciliation, verify on each user form under **Access Rights**:

- the Distribution access summary names the intended role;
- only explicitly approved human administrators and the sealed administrator show Irreversible Actions;
- no AI Agent shows Irreversible Actions;
- Roger reaches all product applications and Accounting management;
- Prosper reaches Accounting and its evidence, but not unrelated applications;
- allowed companies match the table above.

## Project Contributor

An employee who needs a few projects and nothing else gets the **Project
Contributor** role. [The how-to](../users/how-to/give-access-to-chosen-projects.md)
gives the steps. Its Pocket ID profile is `project_contributor`.

The other roles add rights. This one takes them away, because every internal user
can read orders, contacts, products and taxes, and each new module adds more:

- The other groups of the person do not count while they have the role
  (`_compute_all_group_ids`), except the few in `KEPT`, which give no right. They
  count again when the role is taken off. Two things do not come back alone: the
  Distribution Role that this one replaced, and what the Agent of that person was
  delegated.
- `project_contributor.py` lists the models the role reads (`READ`) and changes
  (`WORK`). A model absent from the lists is refused. A page that needs one more
  model fails with an access error: add the model, and a rule when its rows are not
  all theirs.
- The `rule_contributor_*` record rules keep each listed model to the projects the
  person follows. They have no group, so they narrow every other rule. For another
  user they are always true.

- A Contributor links a record only to what they can read, in every write, default
  and onchange, and adds only such people to a record or a message
  (`_usl_without_closed_links` and `_usl_check_linked`, on the links that
  `_usl_links` finds). Odoo shows the name behind a link without a check, and
  shows them whoever follows their projects.
- A link that somebody else made to a record closed to them reads as empty, on a
  form, in a list and in what comes through that link (`_read_format`). A group of
  records says **No access** in place of its name.
- A form sends that empty link back. It then never replaces the link that Odoo
  or somebody else set (`_usl_seen_empty`). The next occurrence of a recurring
  task and the copy of a task or a milestone keep its order line.
- They cannot move an activity or a file to a record they cannot open
  (`_usl_check_documents`).
- They are notified of nothing on a record they cannot open, by email, in Odoo or
  on their phone, even when they still follow it from before they got the role
  (`_usl_kept_out`). They read no message and no activity
  about it either, even one written to them or by them (`_access_domain`).
- Of a contact they can open, they see the name, the email and the phone. The
  address, the VAT number, the reference and the internal note are fields for the
  other employees, with `groups` on the field, and the form is their own.

A Contributor has no Agent: they cannot create one, and one they already own
reaches nothing.

## Agent ownership and delegation

Do not create an ordinary internal user and mark it as autonomous. An Agent is
created by its accountable human owner from **My Agents**, or by an authorized
administrator from **Settings > Users & Companies > Agents**. Odoo creates and
governs the non-interactive backing user; it has no password, Pocket ID link,
invitation flow or Home session.

An Agent's effective authority is set by:

- its owner's current authority and record rules, plus the records shared
  with the Agent itself;
- the applications and access levels delegated on the Agent;
- the Agent's selected companies;
- the qualified action policy.

New Agents receive owner-scoped read-only application access. The owner may
grant a native write-capable level per application and may mix read-only and
read/write access. Installing an application or later expanding the owner's
rights never expands an existing Agent silently. An Agent can never receive
Irreversible Actions, directly or through an implied or composite group.

Create and rotate API credentials from the Agent record. Credentials identify
the Agent, while permissions remain on the Agent itself. Suspending the Agent,
reducing the owner's authority or transferring ownership is effective for all
of its credentials. See [Autonomous Agents](../product/agents.md) and
[Odoo MCP operations](odoo-mcp.md) for the complete operating contract.

## Human and Agent access changes

1. For a human, decide application access and allowed companies separately.
2. For an Agent, select the owner, purpose, companies and each application
   access level on the Agent record. Do not edit its backing user directly.
3. Grant Irreversible Actions only to a named human with an approved need.
4. Never grant Irreversible Actions to an Agent. The backend rejects both a
   direct grant and a group that implies both capabilities.
5. Re-run the named-user policy after an approved profile change and capture
   the before/after user IDs, companies and effective groups for human users.
   For an Agent change, record its owner, companies, application summary and
   credential status in Distribution Audit.

Roger uses the Product Administrator role for full application, Accounting and
technical configuration. During initial company setup he may also receive the
separate Irreversible Actions capability. After setup, change his governed
Pocket ID profile to `product_administrator`; this removes only protected
destructive and security-changing actions.

Prosper may create or adjust annual-review accounting records, post, reset and
reconcile in unlocked periods for both Unstatic Labs and USL MEDIA. A lock
change or permanent deletion must be performed by an authorized human after
separate review. Any further company grant still requires explicit approval.

## Action-surface change procedure

The machine-checked inventory in
[Action-risk inventory](action-risk-inventory.md)
is authoritative. Any Odoo, OCA, product-module, view, controller, job or
provider change that alters the exposed action surface must be classified before
the branch can qualify:

```bash
make action-risk-discover
# review and edit policy/action_policy.json; add behavioral evidence
make action-risk-refresh
# for a policy-only edit: make action-risk-compile-policy
make action-risk-inventory
make action-risk-runtime
```

Discovery and refresh are deliberately separate: generation may identify a new
action but never decides that action's risk. Do not use a wildcard or a
module-wide default to clear a diff. Trace the action to its final local and
external sinks and use an explicit stable action key.

For a fixed server action or scheduled job, classify the immutable XML ID rather
than the generic dispatcher. Normal reports, workflow helpers, notifications
and bounded maintenance may be `operational`; destructive, security-changing or
control-plane actions remain `protected`. Creating or modifying automation is
protected. An action without a qualified XML ID is treated as unreviewed and
fails closed. Do not grant the Irreversible Actions capability merely to make
an ordinary job run; qualify the exact action instead.

`action-risk-refresh` seals the reviewed full-policy digest and regenerates the
small protected runtime policy. Never edit
`policy/protected_runtime_policy.json` directly. If the source gate reports a
stale runtime policy, regenerate it from the reviewed artifacts with
`make action-risk-compile-policy`; do not reconcile the generated entries by
hand.

When the runtime check fails after a module update, do not bypass it or edit the
qualified digest in place. Regenerate from the exact delivered registry,
review every diff, add the required evidence, and repeat clean-install and
reconstructed-target qualification. An already-qualified production runtime is
not stopped solely because a later checkout differs; the mismatch blocks the
next finalization or release.

## Audit review

Open **Settings > Distribution Audit**. Review by actor, Agent, owner, company,
time, action key, model, operation, origin and correlation ID. Agent events
include submitted values and selected before-values; secrets and binary
payloads are redacted. Protected human
actions are recorded before their business operation in the same transaction,
so only successful committed work remains in the database.

Denied protected calls are emitted as `USL_PROTECTED_ACTION_DENIED` structured
warnings. They include the actor, Agent flag, model, record IDs, origin and
correlation ID. Review centralized Odoo logs for denied-attempt evidence: a
database row created inside the refused transaction would roll back with it.

Distribution audit rows cannot be changed or deleted through the ORM, including
by Full Product Administrators. Database and backup administrators remain an
external trust boundary. Protect database logs and backups with the production
retention and access policy.

## Break-glass use

The local `admin` identity is the single sealed emergency administrator. Keep
its password outside the application, rotate it through the existing Pocket ID
finalization procedure, and use it only when Pocket ID or the normal named
administrator is unavailable. Record the incident, reason, exact protected
actions and resulting Distribution Audit correlation IDs. Do not convert a
normal user to local-password login during an outage.

## Recovery after a refusal

- For a normal user, use the recoverable workflow or ask Valentin to perform
  the exact protected action.
- For an Agent, do not add a destructive group. Hand the action and context to
  an authorized human.
- For an unexpected refusal in an internal Odoo workflow, capture the action
  key, model, operation and correlation ID. First decide whether the consequence
  is an ordinary attributable workflow, truly reversible work, or a protected
  security/destructive boundary. Reproduce it with offline fixtures and amend
  the exact action or smallest enforcement point. Never bypass the central
  helper broadly or downgrade an entire model because one operation is safe.
- If the refusal concerns electronic invoicing, leave both live guards at zero
  until the approved production activation runbook explicitly says otherwise.

### Checked document deletion callers

Permanent-deletion approval and emptying Trash retain their existing
Irreversible Actions checks and native Documents Manager, reason, approval,
retention, hold and relationship requirements. The checked native actions pass
separate in-process markers to avoid repeating a check already performed by
the same action. Client context values cannot stand in for those markers.
The public Agent API already refuses these protected actions before model
execution; the markers preserve the same authority for direct native callers.

### Conditional company Settings writes

`res.company.write` is an operational gateway: native company and field access,
owner authority and delegated application access still govern ordinary Settings
writes. Its five accounting lock-date keys reach `guard:accounting.lock.change`
before any write, including mixed metadata/date payloads and unchanged values.
The native closing workflow checks that same authority before propagating an
in-process marker to its company write. A client context value or ordinary Agent
operation scope cannot substitute for lock authority. Keep this conditional
guard when changing the public gateway classification; protecting the whole
gateway prevents ordinary delegated Settings collaboration.

Company configuration follows native ERP Manager’s global `res.company` record
rule. Do not infer that a company-configuration target must be in the business
company selection, or add an Agent-only target allowlist. Invalid selected-company
context is still refused, and company-owned business models keep their existing
company and owner ceilings. Test these distinct native input classes separately.
