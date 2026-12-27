from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Build the indexes that Odoo left out while the database had no pg_trgm."""
    del version
    registry = api.Environment(cr, SUPERUSER_ID, {}).registry
    registry.check_indexes(cr, registry)
