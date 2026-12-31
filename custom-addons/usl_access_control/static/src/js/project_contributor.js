/** @odoo-module **/

import "@sign_oca/js/systray_service.esm";
import { registry } from "@web/core/registry";
import { session } from "@web/session";

// They have no documents to sign here.
if (session.usl_project_contributor) {
    registry.category("systray").remove("sign_oca.SignerMenuView");
}
