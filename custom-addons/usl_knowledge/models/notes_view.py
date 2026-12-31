"""The "Folders" and "Side by side" views of notes and canvases, next to Kanban and List."""

from odoo import fields, models

NOTE_VIEWS = [("usl_folders", "Folders"), ("usl_columns", "Side by side")]
ICONS = {"usl_folders": "fa fa-folder-open-o", "usl_columns": "fa fa-columns"}


class IrUiView(models.Model):
    _inherit = "ir.ui.view"

    type = fields.Selection(selection_add=NOTE_VIEWS)

    def _get_view_info(self):
        return {name: {"icon": icon} for name, icon in ICONS.items()} | super()._get_view_info()


class IrActionsActWindowView(models.Model):
    _inherit = "ir.actions.act_window.view"

    view_mode = fields.Selection(selection_add=NOTE_VIEWS, ondelete={name: "cascade" for name, _title in NOTE_VIEWS})
