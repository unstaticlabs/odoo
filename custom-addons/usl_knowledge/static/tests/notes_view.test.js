import { defineMailModels } from "@mail/../tests/mail_test_helpers";
import { beforeEach, expect, test } from "@odoo/hoot";
import { animationFrame, runAllTimers } from "@odoo/hoot-mock";
import { queryAllTexts, waitFor } from "@odoo/hoot-dom";
import { contains, defineModels, fields, getService, MockServer, models, mountWithCleanup, onRpc, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { browser } from "@web/core/browser/browser";
import { router } from "@web/core/browser/router";
import { WebClient } from "@web/webclient/webclient";

import { FileSheet } from "@usl_knowledge/file/file_sheet";

class Project extends models.Model {
    _name = "project.project";

    name = fields.Char();

    _records = [
        { id: 1, name: "Kiln" },
        { id: 2, name: "Shop" },
    ];
}

class File extends models.Model {
    _name = "usl.knowledge.canvas";

    name = fields.Char();
    kind = fields.Selection({ selection: [["note", "Note"], ["canvas", "Canvas"]] });
    place = fields.Char();
    project_id = fields.Many2one({ relation: "project.project" });
    changed_at = fields.Datetime();
    excerpt = fields.Char();
    relevance = fields.Float();
    by_meaning = fields.Boolean();
    search_text = fields.Char();

    _records = [
        { id: 1, name: "Bricks", kind: "note", place: "", project_id: 1, changed_at: "2026-12-01 08:00:00", search_text: "bricks", excerpt: "Red ones", relevance: 0.9 },
        { id: 2, name: "Heat 10", kind: "note", place: "Tests/Old", project_id: 1, changed_at: "2026-12-03 08:00:00", search_text: "heat", excerpt: "Too hot", relevance: 0.5 },
        { id: 3, name: "Heat 9", kind: "note", place: "Tests/Old", project_id: 1, changed_at: "2026-12-02 08:00:00", search_text: "heat", excerpt: "Fine" },
        { id: 4, name: "Window", kind: "canvas", place: "", project_id: 2, changed_at: "2026-12-04 08:00:00", search_text: "window" },
    ];
    _views = {
        usl_folders: "<usl_folders/>",
        usl_columns: "<usl_columns/>",
        kanban: `<kanban js_class="usl_knowledge_cards"><field name="kind"/><field name="project_id"/><templates><t t-name="card"><field name="name"/></t></templates></kanban>`,
        search: `<search><field name="search_text" string="Notes"/></search>`,
    };
}

defineMailModels();
defineModels([Project, File]);

const TEXTS = { 1: "See Heat 9", 2: "", 3: "", 4: "" };

beforeEach(() => {
    onRpc("has_access", () => true);
    onRpc("search_related", () => []);
    patchWithCleanup(FileSheet.prototype, {
        async start() {
            this.root.el.textContent = `page of ${this.props.id} ${TEXTS[this.props.id] ?? "new"} ${this.props.heading || ""}`.trim();
        },
        stop() {},
    });
});

async function open(...views) {
    await mountWithCleanup(WebClient);
    await getService("action").doAction({ type: "ir.actions.act_window", name: "Notes", res_model: "usl.knowledge.canvas", views: views.map((view) => [false, view]) });
    await animationFrame();
}
const rows = () => queryAllTexts(".o_usl_files .o_usl_row");
const pages = () => queryAllTexts(".o_usl_sheet:not(.d-none)");
const address = async () => {
    await runAllTimers();
    return String(router.current.notes);
};

test.tags("desktop");
test("folders hold the files of each project, and stay closed", async () => {
    await open("usl_folders");
    expect(rows()).toEqual(["Kiln", "Bricks", "Tests", "Old", "Heat 9", "Heat 10", "Shop", "Window"]);
    await contains(".o_usl_row:contains(Tests)").click();
    expect(rows()).toEqual(["Kiln", "Bricks", "Tests", "Shop", "Window"]);
    expect(JSON.parse(browser.localStorage.getItem("usl_knowledge/closed_folders"))).toEqual({ "1/1/Tests": true });
});

test.tags("desktop");
test("a file opens next to the folders, in the place of the last one", async () => {
    await open("usl_folders");
    await contains(".o_usl_row:contains(Bricks)").click();
    expect(pages()).toEqual(["page of 1 See Heat 9"]);
    expect(await address()).toBe("1");
    await contains(".o_usl_row:contains(Heat 9)").click();
    expect(pages()).toEqual(["page of 3"]);
    expect(await address()).toBe("3");
    expect(".o_usl_row[aria-current=true]").toHaveText("Heat 9");
});

test.tags("desktop");
test("side by side, a link opens after the file that has it", async () => {
    const sheets = {};
    patchWithCleanup(FileSheet.prototype, {
        setup() {
            super.setup();
            sheets[this.props.id] = this.props;
        },
    });
    await open("usl_columns");
    expect(rows()).toEqual(["Window", "Heat 10", "Heat 9", "Bricks"]);
    await contains(".o_usl_row:contains(Bricks)").click();
    sheets[1].openFile({ id: 3, kind: "note", name: "Heat 9" });
    await animationFrame();
    sheets[3].openFile({ id: 2, kind: "note", name: "Heat 10" });
    await animationFrame();
    expect(await address()).toBe("1-3-2");
    expect(".o_usl_sheet").toHaveCount(3);
    // From the first one: what was open after it leaves.
    sheets[1].openFile({ id: 4, kind: "canvas", name: "Window" });
    await animationFrame();
    expect(await address()).toBe("1-4");
    await contains(".o_usl_row:contains(Heat 10)").click();
    expect(await address()).toBe("2");
    patchWithCleanup(browser, { open: (url) => expect.step(url) });
    sheets[2].openFile({ id: 3, kind: "note" }, { newTab: true, heading: "#Up & down" });
    expect.verifySteps(["/odoo/3/note?heading=%23Up%20%26%20down"]);
});

test.tags("desktop");
test("the files stay open in another view", async () => {
    await open("usl_columns", "usl_folders");
    await contains(".o_usl_row:contains(Bricks)").click();
    await contains(".o_switch_view.o_usl_folders").click();
    await animationFrame();
    expect(pages()).toEqual(["page of 1 See Heat 9"]);
    expect(await address()).toBe("1");
});

test("a search shows what it found, then what is near by subject", async () => {
    onRpc("search_related", ({ args }) => {
        expect.step(JSON.stringify(args[0]));
        MockServer.env["usl.knowledge.canvas"].write([1], { by_meaning: true });
        return [[1, 0.4]];
    });
    await mountWithCleanup(WebClient);
    await getService("action").doAction({
        type: "ir.actions.act_window", name: "Notes", res_model: "usl.knowledge.canvas", views: [[false, "usl_folders"]], domain: [["search_text", "ilike", "heat"]],
    });
    await animationFrame();
    await expect.waitForSteps([`[["search_text","ilike","heat"]]`]);
    await waitFor(".o_usl_row:contains(Bricks)");
    expect(".o_usl_row").toHaveCount(3);
    expect(".o_usl_row:contains(Heat 10)").toHaveText(/Too hot[^]*50%/);
    expect(".o_usl_row:contains(Bricks)").toHaveText(/Near by subject,/);
});

test.tags("mobile");
test("on a phone, a file takes the place of the list", async () => {
    await open("usl_folders");
    await contains(".o_usl_row:contains(Bricks)").click();
    expect(".o_usl_files").toHaveCount(0);
    expect(pages()).toEqual(["page of 1 See Heat 9"]);
    await contains(".o_usl_sheets > .btn-link").click();
    expect(".o_usl_files").toHaveCount(1);
});

test("a new note is made at once in the project of the page", async () => {
    onRpc("web_save", () => expect.step("form"));
    onRpc("usl.knowledge.canvas", "create", ({ args }) => {
        expect.step(args[0][0]);
    });
    await mountWithCleanup(WebClient);
    await getService("action").doAction({
        type: "ir.actions.act_window", name: "Notes", res_model: "usl.knowledge.canvas", views: [[false, "usl_folders"]], domain: [["project_id", "=", 1]], context: { default_project_id: 1 },
    });
    await animationFrame();
    await contains(".btn-primary:contains(New note)").click();
    await animationFrame();
    expect.verifySteps([{ name: "", kind: "note", project_id: 1 }]);
    expect(pages()).toEqual(["page of 5 new"]);
});
