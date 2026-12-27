import { defineMailModels } from "@mail/../tests/mail_test_helpers";
import { beforeEach, expect, test } from "@odoo/hoot";
import { animationFrame, disableAnimations, runAllTimers } from "@odoo/hoot-mock";
import { press, queryAll, queryAllTexts, queryOne, queryRect, waitFor } from "@odoo/hoot-dom";
import { contains, defineActions, defineModels, fields, getService, MockServer, models, mountWithCleanup, onRpc, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { browser } from "@web/core/browser/browser";
import { router, routerBus } from "@web/core/browser/router";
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
        list: `<list><field name="name"/></list>`,
        kanban: `<kanban js_class="usl_knowledge_cards"><field name="kind"/><field name="project_id"/><templates><t t-name="card"><field name="name"/></t></templates></kanban>`,
        search: `<search><field name="search_text" string="Notes"/></search>`,
    };
}

defineMailModels();
defineModels([Project, File]);
defineActions([
    { id: 1, xml_id: "usl_knowledge.action_canvases", path: "knowledge", name: "Notes", res_model: "usl.knowledge.canvas", mobile_view_mode: false, views: ["kanban", "usl_folders", "usl_columns", "list", "form"].map((view) => [false, view]) },
    { id: 2, xml_id: "usl_knowledge.action_note", path: "note", name: "Note", type: "ir.actions.client", tag: "usl_knowledge.note" },
]);

const TEXTS = { 1: "See Heat 9", 2: "", 3: "", 4: "" };

beforeEach(() => {
    disableAnimations();
    onRpc("has_access", () => true);
    onRpc("search_related", () => []);
    onRpc("open_info", ({ args: [[id]] }) => MockServer.env["usl.knowledge.canvas"].read([id], ["name", "kind"])[0]);
    patchWithCleanup(FileSheet.prototype, {
        async start() {
            this.root.el.tabIndex = 0;
            this.root.el.textContent = `page of ${this.props.id} ${TEXTS[this.props.id] ?? "new"} ${this.props.heading || ""}`.trim();
        },
        stop() {},
    });
});

async function open(...views) {
    await mountWithCleanup(WebClient);
    // The files that the address names, when there are some.
    Object.assign(router.current, views.find((view) => view.notes));
    views = views.filter((view) => !view.notes);
    await getService("action").doAction({ type: "ir.actions.act_window", name: "Notes", res_model: "usl.knowledge.canvas", views: views.map((view) => [false, view]) });
    await animationFrame();
}
const rows = () => queryAllTexts(".o_usl_files .o_usl_row");
const pages = () => queryAllTexts(".o_usl_sheet:not(.o_usl_covered) .o_usl_file");
/** What the scroll ends on. */
const still = async () => {
    for (let turn = 0; turn < 3; turn++) {
        await animationFrame();
        await runAllTimers();
    }
    await animationFrame();
};
const address = async () => {
    await still();
    return String(router.current.notes);
};
const more = (count) => {
    for (let id = 11; id < 11 + count; id++) {
        File._records.push({ id, name: `Trial ${id}`, kind: "note", place: "", project_id: 1, changed_at: "2026-11-01 08:00:00" });
    }
    return Array.from({ length: count }, (_, at) => at + 11);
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
    // From the list: nothing leaves.
    await contains(".o_usl_row:contains(Heat 10)", { visible: false }).click();
    expect(await address()).toBe("1-4-2");
    patchWithCleanup(browser, { open: (url) => expect.step(url) });
    sheets[2].openFile({ id: 3, kind: "note" }, { newTab: true, heading: "#Up & down" });
    expect.verifySteps(["/odoo/3/note?heading=%23Up%20%26%20down"]);
});

test.tags("desktop");
test("a long stack scrolls, and what is out of sight keeps its name on a side", async () => {
    await open("usl_columns", { notes: more(20).join("-") });
    await still();
    expect(".o_usl_sheet").toHaveCount(20);
    // Those far away start when one goes to them.
    expect(".o_usl_sheet:first .o_usl_file").toHaveCount(0);
    const strip = queryOne(".o_usl_strip");
    expect(strip.scrollWidth).toBeGreaterThan(strip.clientWidth);
    // The last one is whole, and all have the same width.
    const { right } = queryRect(strip);
    expect(queryRect(".o_usl_sheet:last").right).toBeCloseTo(right, { margin: 1 });
    expect(new Set(queryAll(".o_usl_sheet").map((sheet) => sheet.offsetWidth)).size).toBe(1);
    const names = () => queryAllTexts(".o_usl_covered > .o_usl_spine");
    expect(names()).toInclude("Trial 11");
    expect(names()).not.toInclude("Trial 30");
    // Each name keeps its place on the screen, on the left then on the right.
    expect(queryRect(".o_usl_sheet:first").left).toBeWithin(1, 60);
    strip.scrollTo({ left: 0 });
    await still();
    expect(names()).toInclude("Trial 30");
    expect(names()).not.toInclude("Trial 11");
    expect(queryRect(".o_usl_sheet:last").left).toBeWithin(right - 60, right - 1);
    await contains(".o_usl_spine:contains(Trial 20)").click();
    await still();
    expect(pages()).toInclude("page of 20 new");
    expect(names()).not.toInclude("Trial 20");
    expect(router.current.note).toBe(20);
    // Then they stay.
    expect(names()).toInclude("Trial 11");
    expect(".o_usl_sheet:first .o_usl_file").toHaveCount(1);
});

test.tags("desktop");
test("a file that is open already is shown, not opened twice", async () => {
    const sheets = {};
    patchWithCleanup(FileSheet.prototype, {
        setup() {
            super.setup();
            sheets[this.props.id] = this.props;
        },
    });
    const ids = more(12);
    await open("usl_columns", { notes: ids.join("-") });
    await still();
    expect(pages()).not.toInclude("page of 12 new");
    sheets[22].openFile({ id: 12, kind: "note" });
    expect(await address()).toBe(ids.join("-"));
    expect(pages()).toInclude("page of 12 new");
});

test.tags("desktop");
test("what is written in a note out of sight brings it back", async () => {
    await open("usl_columns", { notes: more(12).join("-") });
    await still();
    queryOne(".o_usl_sheet:last .o_usl_file_root").focus();
    queryOne(".o_usl_strip").scrollTo({ left: 0 });
    await still();
    // Shift is held to scroll with a wheel.
    await press("Shift");
    await still();
    expect(pages()).not.toInclude("page of 22 new");
    await press("a");
    await still();
    expect(pages()).toInclude("page of 22 new");
});

test.tags("desktop");
test("the next and the previous note by keyboard", async () => {
    await open("usl_columns", { notes: more(12).join("-") });
    await still();
    for (let turn = 0; turn < 4; turn++) {
        await press(["alt", "p"]);
        await still();
    }
    expect(router.current.note).toBe(18);
    expect(pages()).toInclude("page of 18 new");
    await press(["alt", "n"]);
    await still();
    expect(router.current.note).toBe(19);
});

test.tags("desktop");
test("the files stay open in another view", async () => {
    await open("usl_columns", "usl_folders", "kanban");
    for (const name of ["Bricks", "Heat 9", "Window"]) {
        await contains(`.o_usl_row:contains(${name})`, { visible: false }).click();
    }
    expect(await address()).toBe("1-3-4");
    await contains(".o_usl_sheet:eq(1) .o_usl_file_root", { visible: false }).focus();
    await contains(".o_switch_view.o_usl_folders").click();
    await still();
    expect(pages()).toEqual(["page of 3"]);
    expect(".o_usl_row[aria-current=true]").toHaveText("Heat 9");
    expect(await address()).toBe("1-3-4");
    // In the place of the one that shows.
    await contains(".o_usl_row:contains(Heat 10)").click();
    expect(await address()).toBe("1-2-4");
    await contains(".o_switch_view.o_kanban").click();
    await still();
    await contains(".o_switch_view.o_usl_columns").click();
    expect(await address()).toBe("1-2-4");
    expect(".o_usl_sheet").toHaveCount(3);
    expect(router.current.note).toBe(2);
});

test.tags("desktop");
test("the address keeps the files after a search", async () => {
    await open("usl_columns");
    await contains(".o_usl_row:contains(Bricks)").click();
    await still();
    await contains(".o_searchview_input").edit("heat");
    await press("Enter");
    expect(await address()).toBe("1");
});

/** Opens a file on its page, as a card does. */
const openPage = (id, context) => getService("action").doAction("usl_knowledge.action_note", { additionalContext: { active_id: id, ...context } });
/** What Odoo does after a reload, or with the Back button of the browser. */
const reload = async () => {
    await still();
    routerBus.trigger("ROUTE_CHANGE");
    await still();
};
const switches = () => queryAll(".o_switch_view").map(({ dataset }) => dataset.tooltip);

test.tags("desktop");
test("the page of a file has the views of its list", async () => {
    await mountWithCleanup(WebClient);
    await getService("action").doAction("usl_knowledge.action_canvases", { viewType: "usl_columns" });
    await contains(".o_usl_row:contains(Bricks)").click();
    await contains(".o_usl_row:contains(Window)").click();
    await still();
    await openPage(3);
    await still();
    expect(switches()).toHaveLength(4);
    expect(".o_switch_view.active").toHaveCount(0);
    expect(await address()).toBe("1-4");
    await reload();
    await contains(".o_switch_view.o_usl_columns").click();
    expect(await address()).toBe("1-4-3");
    expect(pages()).toInclude("page of 3");
    expect(".o_breadcrumb").toHaveText("Notes");
    await openPage(3);
    await still();
    await contains(".o_switch_view.o_usl_folders").click();
    await still();
    expect(pages()).toEqual(["page of 3"]);
    await openPage(3);
    await still();
    await contains(".o_switch_view.o_list").click();
    await still();
    expect(".o_list_view").toHaveCount(1);
    expect(".o_breadcrumb").toHaveText("Notes");
    await contains(".o_switch_view.o_usl_columns").click();
    expect(await address()).toBe("1-4-3");
});

test.tags("desktop");
test("a page opened from a project goes back to its files only", async () => {
    await mountWithCleanup(WebClient);
    const list = await getService("action").loadAction("usl_knowledge.action_canvases");
    await getService("action").doAction({ ...JSON.parse(list._originalAction), domain: [["project_id", "=", 1]], context: { default_project_id: 1 } });
    await animationFrame();
    await openPage(3);
    await reload();
    onRpc("usl.knowledge.canvas", "create", ({ args }) => {
        expect.step(args[0][0].project_id);
    });
    await contains(".o_switch_view.o_usl_folders").click();
    await still();
    expect(rows()).toEqual(["Bricks", "Tests", "Old", "Heat 9", "Heat 10"]);
    await contains(".btn-primary:contains(New note)").click();
    expect.verifySteps([1]);
});

test.tags("desktop");
test("the only file of a project goes back to the files of this project", async () => {
    await mountWithCleanup(WebClient);
    // The tab of the project opens it at once.
    await openPage(4, { parent_action_id: 9 });
    await still();
    await contains(".o_switch_view.o_usl_folders").click();
    await still();
    expect(rows()).toEqual(["Window"]);
    expect(pages()).toEqual(["page of 4"]);
});

test.tags("desktop");
test("a page opened from elsewhere has the same views, with the pages it leads to", async () => {
    await mountWithCleanup(WebClient);
    await openPage(1);
    await still();
    await openPage(3);
    await still();
    await contains(".o_switch_view.o_usl_columns").click();
    expect(await address()).toBe("1-3");
    expect(pages()).toEqual(["page of 1 See Heat 9", "page of 3"]);
    expect(".o_breadcrumb").toHaveText("Notes");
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
    await contains(".o_usl_notes > .btn-link").click();
    expect(".o_usl_files").toHaveCount(1);
});

test.tags("mobile");
test("on a phone, each file fills the width and one swipes to the other", async () => {
    await open("usl_columns", { notes: "1-3-2" });
    await still();
    const strip = queryOne(".o_usl_strip");
    expect(queryAll(".o_usl_sheet").map((sheet) => sheet.offsetWidth)).toEqual(Array(3).fill(strip.clientWidth));
    expect(".o_usl_notes > .btn-link").toHaveText("Heat 9");
    strip.scrollTo({ left: strip.clientWidth });
    await still();
    expect(router.current.note).toBe(3);
    // The way back closes the file on the screen, and what came after it.
    expect(".o_usl_notes > .btn-link").toHaveText("Bricks");
    await contains(".o_usl_notes > .btn-link").click();
    expect(await address()).toBe("1");
});

test.tags("mobile");
test("on a phone, the page of a file has the views too", async () => {
    await mountWithCleanup(WebClient);
    await getService("action").doAction("usl_knowledge.action_canvases");
    await openPage(3);
    await still();
    await contains(".o_cp_switch_buttons button").click();
    await contains(".o_cp_switch_buttons .dropdown-item:eq(1)").click();
    await still();
    expect(pages()).toEqual(["page of 3"]);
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
