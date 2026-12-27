from odoo import SUPERUSER_ID, api
from odoo.modules.db import has_trigram


def migrate(cr, version):
    """Give the database pg_trgm, which finds a word written with a mistake.

    Odoo adds it to each database it creates. The one of a release is created by
    the PostgreSQL image, and never had it.
    """
    del version
    cr.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    # The registry looked before that. The modules loaded next build their indexes with it.
    api.Environment(cr, SUPERUSER_ID, {}).registry.has_trigram = has_trigram(cr)
