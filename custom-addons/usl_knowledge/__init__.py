from . import controllers
from . import models


def uninstall_hook(env):
    """Without this module Odoo does not know the view: take it off the actions."""
    for action in env["ir.actions.act_window"].search([("view_mode", "like", "canvas")]):
        modes = [mode for mode in action.view_mode.split(",") if mode != "canvas"]
        action.view_mode = ",".join(modes) or "list,form"
