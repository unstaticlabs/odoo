"""One normalised row from a dropped file, and how it resolves against Odoo."""

from odoo import api, fields, models

from odoo.addons.usl_b2c.models.constants import SOURCE_PROVIDERS

GRAINS = [
    ("order", "Order"),
    ("line", "Order line"),
    ("charge", "Statement entry"),
]

MAPPINGS = [
    ("mapped", "A confirmed alias says so"),
    ("derived", "Matched exactly, alias not written yet"),
    ("unmapped", "No product yet"),
    ("not_applicable", "Not a line"),
]

RESOLUTIONS = [
    ("new", "Not in Odoo yet"),
    ("known", "Already in Odoo"),
    ("conflicting", "Conflicts with what Odoo holds"),
    ("orphan_line", "Line without an order"),
    ("supplier", "Supplier fulfilment"),
    ("statement", "What the money-handler kept or paid out"),
]


#: The normalised facts that say who bought or received, and where to reach
#: them. They are stored in ``recipient``, never in ``values``. The country
#: stays in ``values``: it decides the tax and reaches nobody.
RECIPIENT_KEYS = frozenset(
    {
        "customer_email",
        "customer_name",
        "shipping_name",
        "shipping_street",
        "shipping_street2",
        "shipping_city",
        "shipping_state",
        "shipping_zip",
    },
)


def _split_recipient(vals):
    """Move the recipient's contact data out of the ``values`` being stored."""
    values = vals.get("values")
    if not values or not RECIPIENT_KEYS & values.keys():
        return vals
    return vals | {
        "values": {key: item for key, item in values.items() if key not in RECIPIENT_KEYS},
        "recipient": {key: item for key, item in values.items() if key in RECIPIENT_KEYS},
    }


class B2cImportRow(models.Model):
    _name = "b2c.import.row"
    _description = "B2C Import Source Row"
    _order = "occurred_at desc, external_order_id, external_line_id"

    batch_id = fields.Many2one(
        "b2c.import.batch",
        required=True,
        ondelete="cascade",
        index=True,
    )
    file_id = fields.Many2one("b2c.import.file", ondelete="cascade", index=True)
    format_id = fields.Char(required=True, readonly=True, index=True)
    provider = fields.Selection(SOURCE_PROVIDERS, required=True, readonly=True, index=True)
    grain = fields.Selection(GRAINS, required=True, readonly=True, index=True)
    external_order_id = fields.Char(required=True, readonly=True, index=True)
    external_line_id = fields.Char(readonly=True, index=True)
    source_row_number = fields.Integer(readonly=True)
    occurred_at = fields.Datetime(readonly=True, index=True)
    payload_digest = fields.Char(required=True, readonly=True, index=True)
    values = fields.Json(readonly=True, string="Normalised values")
    recipient = fields.Json(
        readonly=True,
        string="Recipient contact",
        groups="usl_b2c.group_b2c_sensitive_evidence",
        help="The recipient's name, address and email, as normalised from the source.",
    )
    payload = fields.Json(
        readonly=True,
        string="Source payload",
        groups="usl_b2c.group_b2c_sensitive_evidence",
        help="The unmodified source row. It can contain customer personal data.",
    )
    resolution = fields.Selection(RESOLUTIONS, readonly=True, index=True)
    mapping = fields.Selection(MAPPINGS, readonly=True, index=True)
    product_id = fields.Many2one("product.product", readonly=True, ondelete="set null")
    alias_id = fields.Many2one("b2c.product.alias", readonly=True, ondelete="set null")
    order_id = fields.Many2one("b2c.order", readonly=True, ondelete="set null", index=True)
    note = fields.Char(readonly=True)

    _batch_identity_unique = models.Constraint(
        "UNIQUE(batch_id, format_id, external_order_id, external_line_id, grain)",
        "A batch reads each source row once per format.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        return super().create([_split_recipient(vals) for vals in vals_list])

    def write(self, vals):
        return super().write(_split_recipient(vals))

    def _values_with_recipient(self):
        """Return ``values`` with the recipient, for building the sale's own records.

        An importer without the sensitive role still has to create the contact
        and tie a fulfilment to its sale, so this reads past the field group.
        Being private, it cannot be called over RPC.
        """
        self.ensure_one()
        return (self.values or {}) | (self.sudo().recipient or {})
