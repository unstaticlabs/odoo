"""The test of an import changes nothing in Paperless."""

from odoo import models


class BaseImport(models.TransientModel):
    _inherit = "base_import.import"

    def execute_import(self, fields, columns, options, dryrun=False):
        if not dryrun:
            return super().execute_import(fields, columns, options, dryrun=dryrun)
        # Odoo undoes the rows of a test, and Paperless would keep the readers.
        # The mark is on the cursor: a caller cannot set it, as it could a context.
        data = self.env.cr.postrollback.data
        data["usl_documents.import_test"] = True
        try:
            return super().execute_import(fields, columns, options, dryrun=dryrun)
        finally:
            data.pop("usl_documents.import_test", None)
