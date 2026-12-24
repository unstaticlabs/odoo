# B2C operator and accounting-session workflow

## Personas

- **B2C reviewer** can inspect orders, source coverage, events, fulfilments,
  mappings, sessions, and native drill-downs but cannot write anything. On an
  order, the customer's name, email, shipping address and linked contacts stay
  hidden.
- **B2C operator** can also read those contact details to prepare shipments,
  verify or reject mappings and evidence links, refresh and review sessions, and
  lock a reviewed session.
- **B2C manager** can also configure channels, unlock sessions, and grant the
  restricted provider-evidence role.

Raw provider evidence may contain customer PII. Grant its separate role only
for a documented investigation. Do not export it into shared analytical files.

Use the coverage states consistently: **Verified** is an exact direct match;
**Partial** is honest monthly aggregate coverage without individual allocation;
**Not applicable** means the relationship does not apply or the locked evidence
contains no matching ledger/catalog fact; **Pending** is an unexplained gap;
and **Rejected** is a disproved proposal.

## SKU review

1. Open **B2C → Operations → Product and SKU Mappings** and filter `Pending`.
2. Compare the immutable source SKU, listing, name, variation, and restricted
   evidence with the native catalog. Never infer a match from name similarity.
3. Select the verified product and choose **Verify Mapping**, or record a reason
   and choose **Reject**. Use **Not applicable** with a clear evidence note when
   no defensible catalog match exists; leave only genuinely unexplained evidence
   pending.
4. Confirm affected order lines and the original SKU remain visible.

## Accounting and bank links

Create a link only when the source identifier, amount, date, currency, and
counterparty jointly support it. Choose the appropriate revenue, refund, fee,
payout, bank, clearing, supplier-cost, COGS, or supporting-evidence type. A
verified link points to existing Accounting evidence; it never edits that
evidence. Reject a disproved candidate, use not applicable where the
relationship honestly does not exist, and leave only an unexplained
relationship pending. Never turn monthly aggregate coverage into a direct
order allocation.

## Monthly session

1. Open **B2C → Accounting Sessions → Monthly Sessions** and choose the company,
   first day of month, optional channel, and optional provider.
2. Select **Refresh Evidenced Totals**. Review revenue, units, refunds, fees,
   COGS, margin, unallocated revenue, unknown amounts, conversion gaps, mapping
   gaps, and link coverage.
3. Drill through each separate report grain. Do not compare a mixed-currency
   transaction total with a company-currency ledger total.
4. Resolve only supported mappings and links; refresh again.
5. Record remaining discrepancies in the review note and choose **Mark
   Reviewed**. A reviewed session is not a declaration that unknown coverage is
   zero.
6. Lock the session after accountant approval. Locked sessions are immutable;
   only a B2C manager may return one to reviewed state, with an audit note.

Platform Billing sessions are separate and must not be used for Etsy, Medusa,
Stripe, Revolut, or Printful commerce.

## One-off native reconstruction

The historical reconstruction runs once, through
`migration/internal/b2c-restore`, and is then removed. Each stage is idempotent
and refuses to continue on drift, so a stage can be repeated safely.

```bash
migration/internal/b2c-restore install
migration/internal/b2c-restore import
migration/internal/b2c-restore catalog
migration/internal/b2c-restore native-history-dry-run
migration/internal/b2c-restore native-history
migration/internal/b2c-restore finalize
```

`import` rebuilds the canonical evidence from the frozen source. `catalog`
creates the reviewed products, their variants, one alias per channel identity
and the bills of materials, then points every order line at its variant.
`native-history` promotes the customer sales into native Sales, Purchase, stock
and manufacturing records, and refuses to run unless the evidence still matches
its pinned fingerprints.

Marketing and prototyping spend is corrected separately, because the promotion
asserts that it changes no Accounting at all:

```bash
USL_B2C_MARKETING_COST_MODE=dry_run migration/internal/b2c-restore reclassify-marketing
```

It moves what the print supplier billed for orders that were never sales out of
purchases of goods and into samples, one entry per month, and declines any month
inside a closed financial year.

Run the whole sequence, verify it, and finalize before warehouse work resumes.
The promotion proves a repeat by re-reading every record it created against the
same evidence, so ordinary operations afterwards make that proof fail — which is
deliberate: after finalization the reconstruction is history.

### Against a deployed database

`migration/internal/b2c-restore` writes to a disposable database inside its own
Compose project. To reconstruct into a database that is serving users, use
`migration/internal/b2c-restore-deployed`. It is a separate command rather than
a flag on the first one, because a deployed run is a different act and should
not be reachable by forgetting to unset something.

It takes one stage at a time. `all` and `test` are refused: `all` hides a chain
of writes behind one word, and `test` builds and drops databases.

Everything about the target is derived from one running container, the stack
anchor, because the parts that matter are generation-scoped and change on every
deploy — the filestore volume above all. Naming them by hand is how a run ends
up writing attachments into a volume nobody reads.

```bash
scripts/usl-stack --target staging backup create --run-id b2c-$(date -u +%Y%m%dT%H%M%SZ) --json

B2C_DEPLOYED_ANCHOR=usl-odoo-staging-main-odoo-staging-1 \
ODOO_DEV_DB=odoo_staging \
B2C_TARGET_CONFIRM=odoo_staging \
B2C_BACKUP_RECEIPT=/var/lib/usl-odoo/runtime/staging/backup-runs/<run>/receipt.json \
USL_ONLINE_DUMP_DIR=/var/lib/usl-odoo/b2c-source \
USL_MIGRATION_SOURCE_SHA256=<pinned source digest> \
ODOO_IMAGE=<the digest the stack runs> \
  migration/internal/b2c-restore-deployed catalog
```

The run refuses unless `B2C_TARGET_CONFIRM` repeats the database name, the
frozen source still matches its pinned digest, and `B2C_BACKUP_RECEIPT` names a
`usl-backup-run` receipt that qualified, captured that same database, and is
less than `B2C_MAX_BACKUP_AGE_MINUTES` old (120 by default). A backup of another
database does not authorise writing to this one.

Freeze user writes before a stage that writes, and unfreeze after verifying it.
On failure, restore the snapshot the receipt names.

## Cost of goods on the native history

Print-on-demand merchandise is never received into stock, so nothing in
Inventory knows what a unit cost. The cost lives on the fulfilment events: what
the supplier billed for shipping an order. `usl_b2c` treats each event as the
cost of goods of the native sale lines it is linked to, spreads it over those
lines in proportion to their revenue (by quantity when none of them earned
anything), and writes the result as the line's unit cost. Every event linked to
a line takes part, so refunds and second shipments net out. The most recent
shipped unit cost also becomes the product's standard price, which is what the
margin on the next order assumes. Stocked products are left alone; they are
valued by their receipts and manufacturing orders.

This runs whenever an event is created or its lines, cost, state or date
change, which includes the reconstruction's own linking step.

Products made in house are costed by Odoo's own valuation. The chains and
padlocks leave stock at their average cost when a manufacturing order consumes
them; with a moving cost on the finished product, the unit produced is worth
those components and the delivery that ships it is worth that unit. That
moving cost comes from the "Goods / GBC Finished Products" category, which is
why the catalog materializer files every product it creates for own stock
there.

Version `saas~19.3.1.5.0` of `usl_b2c` replayed both once over the existing
history: it filed the print-on-demand products under "Goods / GBC Print on
Demand" and allocated their fulfilment costs, and it filed the made products
under "Goods / GBC Finished Products", valued each completed production at its
components, each delivery at the unit made for it, and each product at its
last production cost.

Sales > Reporting > Sales, with Margin as the measure, is the place to read the
result. The B2C monthly sessions show the same cost after fees and refunds.
