import { describe, expect, test } from "@odoo/hoot";
import { animationFrame } from "@odoo/hoot-mock";
import { ActivityMenu } from "@mail/core/web/activity_menu";
import { defineMailModels } from "@mail/../tests/mail_test_helpers";
import {
    contains,
    mockService,
    mountWithCleanup,
    onRpc,
} from "@web/../tests/web_test_helpers";
import { UslHome } from "../src/home/home";

describe.current.tags("desktop");
defineMailModels();

function trackActions() {
    const calls = [];
    mockService("action", {
        async loadAction(request) {
            // What the server returns for the stock action: Overdue and Today preset.
            return {
                xml_id: request,
                type: "ir.actions.act_window",
                res_model: "mail.activity",
                context: {
                    force_search_count: 1,
                    search_default_filter_activities_my: 1,
                    search_default_activities_today: 1,
                    search_default_activities_overdue: 1,
                },
            };
        },
        doAction(action, options) {
            calls.push({ action, options });
        },
    });
    return calls;
}

function expectAllActivities(call) {
    expect(call.action.xml_id).toBe("mail.mail_activity_action_my");
    // Only the "My Activities" facet is preset: no Overdue or Today facet.
    expect(call.action.context).toEqual({
        force_search_count: 1,
        search_default_filter_activities_my: 1,
    });
    expect(call.options.clearBreadcrumbs).toBe(true);
}

test("systray 'View all activities' opens the whole list, not Overdue and Today", async () => {
    const calls = trackActions();
    await mountWithCleanup(ActivityMenu);
    await contains(".o_menu_systray button, button").click();
    await animationFrame();
    await contains(".o-mail-ActivityMenu span:contains('View all activities')").click();
    expect(calls).toHaveLength(1);
    expectAllActivities(calls[0]);
    expect(Boolean(calls[0].options.newWindow)).toBe(false);
});

test("Home 'Show all activities' opens the whole list, not Overdue and Today", async () => {
    onRpc("usl.home.service", "get_configuration", () => ({
        layout: { version: 1, order: ["activities"], hidden: [] },
        available_widgets: ["activities"],
        active_company: { id: 1, name: "Unstatic Labs" },
        company_scope: {
            mode: "single",
            combined: false,
            active_company: { id: 1, name: "Unstatic Labs" },
            companies: [{ id: 1, name: "Unstatic Labs" }],
            label: "Unstatic Labs",
        },
        favorites: [],
        available_destinations: [],
    }));
    onRpc("usl.home.service", "get_activities", () => ({ today: "2026-08-28", items: [] }));
    const calls = trackActions();
    await mountWithCleanup(UslHome);
    await animationFrame();
    await contains(".o_usl_home_widget[data-widget='activities'] footer button").click();
    expect(calls).toHaveLength(1);
    expectAllActivities(calls[0]);
});
