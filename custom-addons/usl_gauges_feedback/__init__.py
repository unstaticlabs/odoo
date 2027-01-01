from . import controllers, models, services


def _uninstall_hook(env):
    # A later installation must start closed, as the first one did.
    env["ir.config_parameter"].search([("key", "=like", "usl_gauges_feedback.%")]).unlink()
