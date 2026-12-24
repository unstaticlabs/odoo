import { expect, test } from "@odoo/hoot";
import { press } from "@odoo/hoot-dom";
import { animationFrame } from "@odoo/hoot-mock";
import { ActivityMenu } from "@mail/core/web/activity_menu";
import { defineMailModels } from "@mail/../tests/mail_test_helpers";
import {
    contains,
    mockService,
    mountWithCleanup,
    onRpc,
    patchWithCleanup,
} from "@web/../tests/web_test_helpers";
import { UslHome } from "../src/home/home";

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

/** The focused element, which must show a focus ring. */
function focusedWithRing() {
    const style = getComputedStyle(document.activeElement);
    expect(style.outlineStyle).toBe("solid");
    expect(parseFloat(style.outlineWidth)).toBeGreaterThan(1);
    return document.activeElement;
}

async function openMenuWithKeyboard() {
    patchWithCleanup(ActivityMenu.prototype, {
        onBeforeOpen() {
            this.store.activityGroups = [
                { type: "activity", model: "res.partner", name: "Contact", icon: "/base/static/description/icon.png",
                    overdue_count: 1, today_count: 0, planned_count: 0 },
            ];
        },
        openActivityGroup(group) {
            expect.step(group.model);
        },
    });
    await mountWithCleanup(ActivityMenu);
    await press("Tab");
    expect("button.o-dropdown").toBeFocused();
    await press("Enter");
    await animationFrame();
    expect(".o-mail-ActivityMenu").toHaveCount(1);
}

for (const key of ["Tab", "ArrowDown"]) {
    test(`${key} then Enter opens "View all activities" from the activities menu`, async () => {
        const calls = trackActions();
        await openMenuWithKeyboard();
        await press(key);
        await animationFrame();
        expect(focusedWithRing()).toHaveClass("o-mail-ActivityGroup");
        await press(key);
        await animationFrame();
        expect(focusedWithRing()).toHaveText("View all activities");
        await press("Enter");
        await animationFrame();
        expect(calls).toHaveLength(1);
        expectAllActivities(calls[0]);
        expect(".o-mail-ActivityMenu").toHaveCount(0);
    });
}

test("Enter on a row of the activities menu opens that row", async () => {
    await openMenuWithKeyboard();
    await press("Tab");
    await animationFrame();
    await press("Enter");
    expect.verifySteps(["res.partner"]);
});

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

    // The same button with the keyboard only.
    document.activeElement.blur();
    for (let presses = 0; presses < 30 && !document.activeElement.closest("footer"); presses++) {
        await press("Tab");
    }
    expect(focusedWithRing()).toHaveText("Show all activities");
    await press("Enter");
    await animationFrame();
    expect(calls).toHaveLength(2);
    expectAllActivities(calls[1]);
});
