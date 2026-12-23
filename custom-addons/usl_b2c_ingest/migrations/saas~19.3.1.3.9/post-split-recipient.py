"""Move recipient contact data out of the values every B2C reader can read.

Only keys move, from ``values`` to ``recipient``, in one statement per batch of
rows, so nothing is dropped. A row already split holds none of the keys and is
skipped, which makes a second run do nothing.
"""

import logging

from odoo.addons.usl_b2c_ingest.models.import_row import RECIPIENT_KEYS

_logger = logging.getLogger(__name__)

BATCH_SIZE = 1000


def migrate(cr, version):
    keys = sorted(RECIPIENT_KEYS)
    moved = 0
    while True:
        cr.execute(
            """
            WITH batch AS (
                SELECT id FROM b2c_import_row
                 WHERE jsonb_exists_any("values", %(keys)s)
                 ORDER BY id
                 LIMIT %(limit)s
            )
            UPDATE b2c_import_row AS row
               SET recipient = COALESCE(row.recipient, '{}'::jsonb) || (
                       SELECT jsonb_object_agg(item.key, item.value)
                         FROM jsonb_each(row."values") AS item
                        WHERE item.key = ANY(%(keys)s)
                   ),
                   "values" = row."values" - %(keys)s::text[]
              FROM batch
             WHERE row.id = batch.id
            """,
            {"keys": keys, "limit": BATCH_SIZE},
        )
        if not cr.rowcount:
            break
        moved += cr.rowcount
    _logger.info("Moved the recipient contact data of %s import row(s).", moved)
