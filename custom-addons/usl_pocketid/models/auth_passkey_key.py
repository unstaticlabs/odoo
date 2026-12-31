from odoo import models

from odoo.addons.base.models.res_users import check_identity


class AuthPasskeyKey(models.Model):
    _inherit = "auth.passkey.key"

    @check_identity
    def action_delete_passkey(self):
        self.env.user._usl_check_own_session()
        return super().action_delete_passkey()


class AuthPasskeyKeyCreate(models.TransientModel):
    _inherit = "auth.passkey.key.create"

    @check_identity
    def make_key(self, registration=None):
        self.env.user._usl_check_own_session()
        return super().make_key(registration=registration)
