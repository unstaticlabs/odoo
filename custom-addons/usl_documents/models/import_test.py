"""The test of an import changes nothing in Paperless."""

from odoo import models

from .paperless_client import IMPORT_TEST


class BaseImport(models.TransientModel):
    _inherit = "base_import.import"

    def execute_import(self, fields, columns, options, dryrun=False):
        if not dryrun:
            return super().execute_import(fields, columns, options, dryrun=dryrun)
        # The client of Paperless reads this mark. It is on the cursor: a caller
        # cannot set it, as it could a context.
        data = self.env.cr.postrollback.data
        data[IMPORT_TEST] = -1
        try:
            return super().execute_import(fields, columns, options, dryrun=dryrun)
        finally:
            data.pop(IMPORT_TEST, None)
