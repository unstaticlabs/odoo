import { defineMailModels } from "@mail/../tests/mail_test_helpers";
import { after, beforeEach, expect, test } from "@odoo/hoot";
import { animationFrame, Deferred, disableAnimations, runAllTimers } from "@odoo/hoot-mock";
import { press, queryAll, queryAllTexts, queryOne, queryRect, waitFor } from "@odoo/hoot-dom";
import { contains, defineActions, defineModels, fields, getService, makeServerError, mockService, MockServer, models, mountWithCleanup, onRpc, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { assets } from "@web/core/assets";
import { browser } from "@web/core/browser/browser";
import { router, routerBus, startRouter } from "@web/core/browser/router";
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
    is_plan = fields.Boolean();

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
        form: `<form><field name="name"/><field name="kind"/><field name="project_id"/></form>`,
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

/** What the editors of the files got, and those that ended. */
let hosts, ended;

beforeEach(() => {
    disableAnimations();
    onRpc("has_access", () => true);
    onRpc("search_related", () => []);
    onRpc("open_info", ({ args: [[id]] }) => MockServer.env["usl.knowledge.canvas"].read([id], ["name", "kind"]).map((file) => ({ ...file, write: true }))[0]);
    patchWithCleanup(assets, { loadBundle: async () => {} });
    [hosts, ended] = [{}, []];
    // Stands for the editors: a text that says which file it is.
    const mount = (element, host) => {
        const id = Number(host.key.split("/").at(-1));
        hosts[id] = host;
        element.innerHTML = host.canWrite === undefined ? "<div></div>" : `<div class="uk-text"><div class="cm-content" contenteditable="true"></div></div>`;
        const goTo = (heading) => (element.querySelector("div:not(:has(div))").textContent = `page of ${id} ${TEXTS[id] ?? "new"} ${heading}`.trim());
        goTo("");
        return { live: { getState: () => ({ saved: true }), setExpired: () => {} }, goTo, unmount: () => ended.push(id) };
    };
    window.USLCanvasEditor = { mount, mountNote: mount, choices: () => ({}) };
    after(() => delete window.USLCanvasEditor);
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
const pages = () => queryAllTexts(".o_usl_sheet:not(.o_usl_covered) .o_usl_file_root");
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
test("the names that do not fit leave the place to the nearest ones", async () => {
    await open("usl_columns", { notes: more(100).join("-") });
    await still();
    const strip = queryOne(".o_usl_strip");
    const box = queryRect(strip);
    const names = () => queryAll(".o_usl_covered > .o_usl_spine").filter((name) => getComputedStyle(name).visibility === "visible");
    for (const id of [11, 12, 14, 35, 60, 61, 98, 109, 110]) {
        // Also while the list is out of sight.
        queryAll(".o_usl_row").find((row) => row.textContent === `Trial ${id}`).click();
        await still();
        const { left, right } = queryRect(`.o_usl_sheet[data-id='${id}']`);
        expect(left).toBeWithin(box.left, box.right - 560 + 25);
        expect(right).toBeWithin(box.left + 560 - 25, box.right + 25);
        expect(pages()).toInclude(`page of ${id} new`);
        const shown = names().map((name) => [name.textContent, name.getBoundingClientRect()]);
        // Wide enough to read, one next to the other, and the list is always the first one.
        for (const [, { width, left: start, right: end }] of shown) {
            expect(width).toBeWithin(24, 40);
            expect(start).toBeGreaterThan(box.left - 1);
            expect(end).toBeLessThan(box.right + 1);
        }
        expect(new Set(shown.map(([, { left: start }]) => Math.round(start))).size).toBe(shown.length);
        const ids = shown.map(([name]) => Number(name.split(" ")[1])).filter(Boolean);
        expect(ids.length).toBeGreaterThan(10);
        expect(ids.every((one) => Math.abs(one - id) <= shown.length)).toBe(true);
        const isShown = (one) => ids.includes(one) || pages().includes(`page of ${one} new`);
        expect([id - 2, id - 1, id + 1, id + 2].filter((one) => one > 10 && one < 111 && !isShown(one))).toEqual([]);
        id === 11 || expect(shown[0][0]).toBe("Notes and canvases");
    }
});

test.tags("desktop");
test("a file out of sight goes on, until one closes it", async () => {
    await open("usl_columns", { notes: more(12).join("-") });
    await still();
    queryOne(".o_usl_strip").scrollTo({ left: 0 });
    await still();
    expect(pages()).not.toInclude("page of 22 new");
    expect(ended).toEqual([]);
    expect(".o_usl_sheet:last .cm-content").toHaveCount(1);
    hosts[22].close();
    await still();
    expect(ended).toEqual([22]);
});

test.tags("desktop");
test("a file that Odoo does not give keeps its place, and starts when Odoo answers", async () => {
    let answers = false;
    const cut = (route, answer) => onRpc(route, () => (answers ? answer : new Response("", { status: 502 })), { pure: true });
    cut("/web/webclient/version_info", {});
    cut("/web/dataset/call_kw/usl.knowledge.canvas/open_info", { jsonrpc: "2.0", result: { name: "File", kind: "note", write: true } });
    await open("usl_columns", { notes: "1-3-2" });
    await animationFrame();
    await waitFor(".o_usl_sheet p:contains(Odoo does not answer)");
    expect(queryAllTexts(".o_usl_sheet:not(.o_usl_covered) h2")).toInclude("Heat 10");
    expect(await address()).toBe("1-3-2");
    expect(".o_usl_sheet").toHaveCount(3);
    expect(".o_notification").toHaveCount(0);
    answers = true;
    await getService("offline").checkConnection();
    await still();
    expect(pages()).toInclude("page of 2");
    expect(".o_usl_sheet p").toHaveCount(0);
});

test.tags("desktop");
test("a file that failed starts again when one comes back to it; one that is gone leaves", async () => {
    let refuses = true;
    onRpc("open_info", ({ args: [[id]] }) => {
        if (id === 22 && refuses) {
            throw makeServerError({ message: "Too many at once" });
        }
        if (id === 21) {
            throw makeServerError({ type: "MissingError" });
        }
    });
    mockService("notification", { add: (message) => expect.step(message) });
    await open("usl_columns", { notes: more(12).join("-") });
    await still();
    expect(await address()).toBe("11-12-13-14-15-16-17-18-19-20-22");
    expect.verifySteps(["This file was deleted, or you no longer have access to it."]);
    expect(".o_usl_sheet:last p").toHaveText("Too many at once");
    refuses = false;
    queryOne(".o_usl_strip").scrollTo({ left: 0 });
    await still();
    queryOne(".o_usl_strip").scrollTo({ left: 100000 });
    await still();
    expect(pages()).toInclude("page of 22 new");
});

test.tags("desktop");
test("without the editor, the files do not start each other without end", async () => {
    let calls = 0;
    let isMissing = true;
    onRpc("open_info", () => {
        // One that has no end would freeze the test.
        isMissing = ++calls < 20 && isMissing;
    });
    patchWithCleanup(assets, { loadBundle: async () => isMissing && Promise.reject(new Error("No editor")) });
    await open("usl_columns", { notes: "1-3-2" });
    await still();
    expect(calls).toBeLessThan(10);
    expect(".o_usl_sheet p").not.toHaveCount(0);
    // It is back.
    isMissing = false;
    window.dispatchEvent(new Event("focus"));
    await still();
    expect(pages()).toInclude("page of 2");
});

test.tags("desktop");
test("only the canvas that one reads takes the keys", async () => {
    File._records.push({ id: 5, name: "Door", kind: "canvas", place: "", project_id: 1 });
    await open("usl_columns", "usl_folders", { notes: "4-5" });
    for (const view of ["usl_columns", "usl_folders"]) {
        await contains(`.o_switch_view.o_${view}`).click();
        await still();
        // A click on its background leaves the focus nowhere else: a canvas hears the keys of the page, and its own.
        const root = queryOne(".o_usl_sheet:last .o_usl_file_root");
        await contains(root).click();
        expect(document.activeElement === document.body || root.contains(document.activeElement)).toBe(true);
        expect(hosts[5].isActive()).toBe(true);
        if (view === "usl_columns") {
            expect(hosts[4].isActive()).toBe(false);
            await press(["alt", "p"]);
            await still();
            expect(hosts[4].isActive()).toBe(true);
            expect(hosts[5].isActive()).toBe(false);
            expect(queryOne(".o_usl_sheet:first .o_usl_file_root").contains(document.activeElement)).toBe(true);
            await press(["alt", "n"]);
            await still();
        }
    }
});

test("the names and the way back work without a connection", async () => {
    await open("usl_columns", { notes: "1-3-2" });
    await still();
    getService("offline").offline = true;
    await animationFrame();
    expect(".o_usl_row:not([disabled])").toHaveCount(0);
    expect(".o_usl_spine[disabled], .o_usl_notes > .btn-link[disabled]").toHaveCount(0);
    getService("offline").offline = false;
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
    queryOne(".o_usl_sheet:last .cm-content").focus();
    for (const [keys, isBack] of [["Shift", false], [["ctrl", "c"], false], ["a", true], [["ctrl", "v"], true]]) {
        queryOne(".o_usl_strip").scrollTo({ left: 0 });
        await still();
        expect(router.current.note).toBe(12);
        // Shift is held to scroll with a wheel. A copy writes nothing.
        await press(keys);
        await still();
        expect(pages().includes("page of 22 new")).toBe(isBack);
        // The one that is written in, not the first one that shows.
        expect(router.current.note).toBe(isBack ? undefined : 12);
    }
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
    // One writes there at once.
    expect(".o_usl_sheet[data-id='19'] .cm-content").toBeFocused();
});

test.tags("desktop");
test("a smooth scroll that stops on its way still ends on its file", async () => {
    await open("usl_columns", { notes: more(12).join("-") });
    await still();
    const strip = queryOne(".o_usl_strip");
    strip.style.scrollBehavior = "auto";
    // Half of the way, then the rest in the frame that comes after the pause.
    const scrollTo = ({ left }) => {
        strip.scrollLeft = (strip.scrollLeft + left) / 2;
        setTimeout(() => requestAnimationFrame(() => (strip.scrollLeft = left)), 149);
    };
    Object.defineProperty(strip, "scrollTo", { value: scrollTo });
    await contains(".o_usl_sheet[data-id='17'] > .o_usl_spine").click();
    await still();
    expect(router.current.note).toBe(17);
    expect(pages()).toInclude("page of 17 new");
});

test.tags("desktop");
test("the files stay open in another view", async () => {
    await open("usl_columns", "usl_folders", "kanban");
    for (const name of ["Bricks", "Heat 9", "Window"]) {
        await contains(`.o_usl_row:contains(${name})`, { visible: false }).click();
    }
    expect(await address()).toBe("1-3-4");
    await contains(".o_usl_sheet:eq(1) .cm-content", { visible: false }).focus();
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
/** A new page knows what its address says, and what Odoo keeps for the tab. */
const reload = async () => {
    await still();
    startRouter();
    router.hideKeyFromUrl("globalState");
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
test("the Back and Forward buttons of the browser", async () => {
    await mountWithCleanup(WebClient);
    await getService("action").doAction("usl_knowledge.action_canvases", { viewType: "usl_columns" });
    await still();
    for (const name of ["Bricks", "Heat 9", "Window"]) {
        await contains(`.o_usl_row:contains(${name})`, { visible: false }).click();
        await still();
    }
    const url = () => browser.location.pathname + browser.location.search;
    expect(url()).toBe("/odoo/knowledge?view_type=usl_columns&notes=1-3-4");
    const go = async (way) => {
        browser.history[way]();
        await still();
    };
    await go("back");
    expect(url()).toBe("/odoo/knowledge?view_type=usl_columns&notes=1-3");
    expect(".o_usl_sheet").toHaveCount(2);
    await go("forward");
    expect(".o_usl_sheet").toHaveCount(3);
    await openPage(2);
    await still();
    expect(url()).toBe("/odoo/knowledge/2/note?notes=1-3-4");
    await contains(".o_switch_view.o_usl_columns").click();
    await still();
    expect(url()).toBe("/odoo/knowledge?view_type=usl_columns&notes=1-3-4-2");
    await go("back");
    expect(url()).toBe("/odoo/knowledge/2/note?notes=1-3-4");
    expect(".o_usl_strip").toHaveCount(0);
    await go("back");
    expect(url()).toBe("/odoo/knowledge?view_type=usl_columns&notes=1-3-4");
    expect(".o_usl_sheet").toHaveCount(3);
    await reload();
    expect(".o_usl_sheet").toHaveCount(3);
    // Of a file that is open, then of the others again.
    await contains(".o_usl_sheet:first .o_usl_spine", { visible: false }).click();
    await reload();
    expect(router.current.note).toBe(1);
    expect(".o_usl_sheet").toHaveCount(3);
});

test.tags("desktop");
test("an entry of the history from the version before still opens", async () => {
    await mountWithCleanup(WebClient);
    await getService("action").doAction("usl_knowledge.action_canvases", { viewType: "usl_columns", props: { globalState: { usl_notes: [1, 3] } } });
    expect(await address()).toBe("1-3");
    expect(".o_usl_sheet").toHaveCount(2);
});

test.tags("desktop");
test("the views of a page keep the search, after a reload too", async () => {
    await mountWithCleanup(WebClient);
    await getService("action").doAction("usl_knowledge.action_canvases", { viewType: "usl_columns" });
    await contains(".o_searchview_input").edit("heat");
    await press("Enter");
    await still();
    expect(rows()).toHaveLength(2);
    await openPage(3);
    await reload();
    await contains(".o_switch_view.o_usl_folders").click();
    await still();
    expect(rows()).toHaveLength(2);
    expect(".o_searchview_facet").toHaveCount(1);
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
test("a link of the only file of a project goes back to the files of this project too", async () => {
    await mountWithCleanup(WebClient);
    await openPage(4, { parent_action_id: 9 });
    await still();
    const resolve = () => [{ id: 3, kind: "note", name: "Heat 9" }];
    onRpc("resolve", resolve);
    await hosts[4].openNote("Heat 9", new MouseEvent("click"));
    await reload();
    expect(router.current.active_id).toBe(3);
    await contains(".o_switch_view.o_usl_columns").click();
    expect(await address()).toBe("4-3");
    expect(rows()).toEqual(["Window"]);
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

test("the plan of a project opens as the Canvas view of this project", async () => {
    onRpc("action_open", ({ args: [[id]] }) => {
        expect.step(`plan ${id}`);
        return { type: "ir.actions.act_window", name: "Tasks", res_model: "usl.knowledge.canvas", views: [[false, "kanban"]] };
    });
    onRpc("resolve", () => [{ id: 4, kind: "canvas", name: "Window", is_plan: true }]);
    await open("usl_folders");
    MockServer.env["usl.knowledge.canvas"].write([4], { is_plan: true });
    await contains(".o_usl_row:contains(Bricks)").click();
    await hosts[1].links.openLink("Window");
    await expect.waitForSteps(["plan 4"]);
    await waitFor(".o_kanban_view");
    expect(Object.keys(hosts)).toEqual(["1"]);
    // Only a search finds it.
    await getService("action").doAction({ type: "ir.actions.act_window", name: "Notes", res_model: "usl.knowledge.canvas", views: [[false, "usl_folders"]], domain: [["search_text", "ilike", "window"]] });
    await contains(".o_usl_row:contains(Window)").click();
    await expect.waitForSteps(["plan 4"]);
    expect(Object.keys(hosts)).toEqual(["1"]);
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
test("on a phone, the list is as wide as the screen", async () => {
    File._records.push({ id: 5, name: "A very long name that says all that there is to say about the kiln", kind: "note", place: "", project_id: 1, excerpt: "Word ".repeat(80), relevance: 0.5 });
    await mountWithCleanup(WebClient);
    for (const view of ["usl_folders", "usl_columns"]) {
        for (const domain of [[], [["search_text", "ilike", "kiln"]]]) {
            await getService("action").doAction({ type: "ir.actions.act_window", name: "Notes", res_model: "usl.knowledge.canvas", views: [[false, view]], domain });
            await still();
            expect(queryOne(".o_usl_files").offsetWidth).toBe(queryOne(".o_usl_strip").clientWidth);
            expect(queryOne(".o_usl_strip").scrollWidth).toBe(queryOne(".o_usl_strip").clientWidth);
        }
    }
});

for (const [name, view] of [["side by side", "usl_columns"], ["in folders", "usl_folders"]]) {
    test.tags("mobile");
    test(`on a phone, a search shows what it found, and the open files stay open ${name}`, async () => {
        await open(view, { notes: "1-3-2", note: 3 });
        await still();
        expect(".o_usl_files").toHaveCount(0);
        const answer = new Deferred();
        onRpc("web_search_read", () => answer);
        await contains(".o_control_panel_navigation .fa-search").click();
        await contains(".o_searchview_input").edit("window");
        await press("Enter");
        await still();
        // Until Odoo answers, the file stays where it is.
        expect(queryRect(".o_usl_sheet[data-id='3']").left).toBeCloseTo(queryRect(".o_usl_strip").left, { margin: 1 });
        answer.resolve();
        await still();
        expect(".o_usl_row:visible").toHaveCount(1);
        expect(".o_usl_row").toHaveText(/^Window/);
        expect(".o_usl_sheet:visible").toHaveCount(0);
        expect(ended).toEqual([]);
        // Back to the file that was on the screen.
        await contains(".o_usl_notes > .btn-link:contains(Heat 9)").click();
        await still();
        expect(".o_usl_files").toHaveCount(0);
        expect(await address()).toBe("1-3-2");
        expect(router.current.note).toBe(3);
        expect(queryRect(".o_usl_sheet[data-id='3']").left).toBeCloseTo(queryRect(".o_usl_strip").left, { margin: 1 });
    });
}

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

for (const view of ["usl_folders", "usl_columns"]) {
    test.tags("desktop");
    test(`a file made in a dialog is in the list at once ${view}`, async () => {
        await open(view);
        await contains(".btn-secondary:contains(New canvas)").click();
        await contains(".modal .o_field_widget[name=name] input").edit("Shelves");
        await contains(".modal .o_form_button_save").click();
        await still();
        expect(".modal").toHaveCount(0);
        expect(rows()).toInclude("Shelves");
        expect(pages()).toEqual(["page of 5 new"]);
    });
}
