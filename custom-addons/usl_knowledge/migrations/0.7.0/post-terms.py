"""Take the French of the tabs and buttons that have another name now.

An upgrade replaces their English name, and keeps the translation of the old one.
"""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    env["ir.module.module"].search([("name", "=", "usl_knowledge")])._update_translations(overwrite=True)
