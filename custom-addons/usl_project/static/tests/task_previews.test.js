import { beforeEach, expect, test } from "@odoo/hoot";
import { mailModels } from "@mail/../tests/mail_test_helpers";
import { defineProjectModels, projectModels } from "@project/../tests/project_models";
import { browser } from "@web/core/browser/browser";
import {
    contains,
    fields,
    getDropdownMenu,
    getKanbanRecord,
    mockOffline,
    mountView,
    toggleKanbanRecordDropdown,
} from "@web/../tests/web_test_helpers";

defineProjectModels();

const TOGGLE = ".o_control_panel_navigation .o_usl_toggle_previews";

beforeEach(() => {
    const { ProjectTask } = projectModels;
    ProjectTask._fields.usl_project_nsfw = fields.Boolean();
    ProjectTask._fields.displayed_image_id = fields.Many2one({ relation: "ir.attachment" });
    mailModels.IrAttachment._records = [
        { id: 1, name: "cover.png", mimetype: "image/png" },
        { id: 2, name: "new.png", mimetype: "image/png", res_model: "project.task", res_id: 3 },
    ];
    ProjectTask._records = [
        { id: 1, name: "Private card", stage_id: 1, priority: "0", usl_project_nsfw: true, displayed_image_id: 1 },
        { id: 2, name: "Ordinary card", stage_id: 2, priority: "1", displayed_image_id: 1 },
        { id: 3, name: "Private card without preview", stage_id: 2, priority: "1", usl_project_nsfw: true },
    ];
});

function mountBoard({ groupBy = ["stage_id"], domain = [] } = {}) {
    return mountView({
        resModel: "project.task",
        type: "kanban",
        groupBy,
        domain,
        arch: `<kanban js_class="usl_task_swimlanes"><templates>
            <t t-name="menu">
                <a type="set_cover" data-field="displayed_image_id" class="dropdown-item">Set Cover Image</a>
            </t>
            <t t-name="card">
                <field name="name"/><field name="displayed_image_id" widget="attachment_image"/>
            </t>
        </templates></kanban>`,
    });
}

test("NSFW previews start blurred, and the choice stays on the device", async () => {
    await mountBoard();
    expect(".o_attachment_image img").toHaveCount(2);
    expect(".o_usl_preview_blurred").toHaveCount(2);
    expect(".o_kanban_record:contains(Ordinary card) .o_usl_preview_blurred").toHaveCount(0);
    expect(TOGGLE).toHaveAttribute("aria-label", "Show previews");

    await contains(TOGGLE).click();
    expect(".o_usl_preview_blurred").toHaveCount(0);
    expect(TOGGLE).toHaveAttribute("aria-label", "Blur previews");
    expect(browser.localStorage.getItem("usl_project.show_nsfw_previews")).toBe("true");

    await contains(TOGGLE).click();
    expect(".o_kanban_record:contains(Private card) .o_usl_preview_blurred").toHaveCount(2);
    expect(browser.localStorage.getItem("usl_project.show_nsfw_previews")).toBe("false");
});

test("a device that chose to show previews opens the board with them", async () => {
    browser.localStorage.setItem("usl_project.show_nsfw_previews", "true");
    await mountBoard();
    expect(".o_usl_preview_blurred").toHaveCount(0);
    expect(TOGGLE).toHaveAttribute("aria-label", "Blur previews");
});

test("swimlanes and ungrouped boards have the same toggle", async () => {
    await mountBoard({ groupBy: ["stage_id", "priority"] });
    expect(TOGGLE).toHaveCount(1);
    expect(".o_kanban_record:contains(Private card) .o_usl_preview_blurred img").toHaveCount(1);
});

test("a board without NSFW previews has no toggle", async () => {
    await mountBoard({ groupBy: [], domain: [["id", "!=", 1]] });
    expect(".o_attachment_image img").toHaveCount(1);
    expect(TOGGLE).toHaveCount(0);
});

test("a cover chosen from the card menu is blurred too", async () => {
    await mountBoard({ groupBy: [], domain: [["id", "=", 3]] });
    expect(TOGGLE).toHaveCount(0);

    await toggleKanbanRecordDropdown(0);
    await contains("a:contains(Set Cover Image)", {
        root: getDropdownMenu(getKanbanRecord({ index: 0 })),
    }).click();
    await contains(".modal .o_kanban_cover_image img").click();
    expect('.o_usl_preview_blurred img[data-src*="/web/image/2"]').toHaveCount(1);
    expect(TOGGLE).toHaveCount(1);
});

test("previews can be blurred again without a connection", async () => {
    browser.localStorage.setItem("usl_project.show_nsfw_previews", "true");
    const setOffline = mockOffline();
    await mountBoard();
    await setOffline(true);
    await contains(TOGGLE).click();
    expect(".o_usl_preview_blurred").toHaveCount(2);
});
