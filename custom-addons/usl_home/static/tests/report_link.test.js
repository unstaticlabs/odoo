import { beforeEach, expect, test } from "@odoo/hoot";
import { queryAllTexts } from "@odoo/hoot-dom";
import { animationFrame, Deferred } from "@odoo/hoot-mock";
import {
    contains,
    defineActions,
    defineModels,
    fields,
    getFacetTexts,
    getService,
    makeServerError,
    models,
    mountWebClient,
    mountWithCleanup,
    onRpc,
    patchWithCleanup,
    toggleMenuItem,
    toggleMenuItemOption,
    toggleSearchBarMenu,
} from "@web/../tests/web_test_helpers";
import { defineMailModels } from "@mail/../tests/mail_test_helpers";
import { browser } from "@web/core/browser/browser";
import { router } from "@web/core/browser/router";
import { redirect } from "@web/core/utils/urls";
import { WebClient } from "@web/webclient/webclient";

class Kettle extends models.Model {
    _name = "report.kettle";
    name = fields.Char();
    foo = fields.Char();
    score = fields.Integer();
    weight = fields.Float();
    parent_id = fields.Many2one({ relation: "report.kettle" });
    day = fields.Date();
    details = fields.Properties({
        definition_record: "parent_id",
        definition_record_field: "details_definition",
    });
    details_definition = fields.PropertiesDefinition({ groupable: false });
    _records = [
        { id: 1, name: "First", foo: "yop", score: 3, weight: 1, day: "2019-03-08",
            details_definition: [
                { name: "due", string: "Due", type: "date" },
                { name: "label", string: "Label", type: "char" },
            ] },
        { id: 2, name: "Second", foo: "blip", score: 4, weight: 2 },
        { id: 3, name: "Third", foo: "gnap", score: 5, weight: 3 },
        { id: 4, name: "Fourth", foo: "plop", score: 6, weight: 4 },
        { id: 5, name: "Fifth", foo: "zoup", score: 7, weight: 5 },
    ];
    _views = {
        search: `
            <search>
                <filter name="only_yop" string="Only yop" domain="[('foo', '=', 'yop')]"/>
                <filter name="heavy" string="Heavy" domain="[('weight', '&gt;', 1)]"/>
                <filter name="groupby_foo" string="Foo" context="{'group_by': 'foo'}"/>
                <filter name="groupby_parent" string="Parent" context="{'group_by': 'parent_id'}"/>
                <filter name="groupby_day" string="Day" context="{'group_by': 'day'}"/>
            </search>`,
        graph: `<graph/>`,
        pivot: `<pivot/>`,
    };
}

defineMailModels();
defineModels([Kettle]);
defineActions([
    { id: 11, name: "Graph", res_model: "report.kettle", views: [[false, "graph"], [false, "pivot"]] },
    { id: 12, name: "Pivot", res_model: "report.kettle", views: [[false, "pivot"], [false, "graph"]],
        context: { pivot_row_groupby: ["name"] } },
    { id: 13, name: "Pivot with a default filter", res_model: "report.kettle", views: [[false, "pivot"]],
        context: { search_default_only_yop: 1 } },
    { id: 14, name: "Graph with a default filter", res_model: "report.kettle", views: [[false, "graph"]],
        context: { search_default_as_pie: 1 } },
]);

let reads;
beforeEach(() => {
    reads = [];
    onRpc("report.kettle", "formatted_read_group", ({ kwargs }) => {
        reads.push(kwargs);
    });
});

const url = () => new URL(browser.location.href);
const viewContext = () => JSON.parse(url().searchParams.get("viewContext") || "null");
const mode = () => document.querySelector(".o_graph_button.active")?.dataset.mode;
const rows = () => queryAllTexts(".o_pivot tbody th");
const columns = () => queryAllTexts(".o_pivot thead th");

async function openAction(id) {
    await mountWithCleanup(WebClient);
    await getService("action").doAction(id);
    await animationFrame();
}

/** Open an address alone, as a colleague does. */
async function openLink(id, settings, extra = "") {
    redirect(`/odoo/action-${id}?viewContext=${encodeURIComponent(JSON.stringify(settings))}${extra}`);
    await mountWebClient();
    await animationFrame();
    await animationFrame();
}

async function chooseMode(name) {
    await contains(`.o_graph_button[data-mode="${name}"]`).click();
    await animationFrame();
}

async function addFilter(name = "Heavy") {
    await toggleSearchBarMenu();
    await toggleMenuItem(name);
    await animationFrame();
}

/** Group the columns from the header of the table, in place of the ones shown. */
async function chooseColumns(label) {
    if (columns().length > 2) {
        await contains(".o_pivot thead th:contains(Total)").click(); // fold
        await animationFrame();
    }
    await contains(".o_pivot thead th:contains(Total)").click();
    await contains(`.o-dropdown--menu .o_menu_item:contains(${label})`).click();
    await animationFrame();
}

/**
 * A favorite saved from a graph or a pivot: the search had no group-by of its own, the
 * grouping on screen is the one the view wrote in the context.
 */
function defineReportFavorite(context, isDefault = true) {
    Kettle._filters = [
        {
            id: 7,
            name: "My report",
            user_ids: [2],
            is_default: isDefault,
            domain: "[]",
            sort: "[]",
            context: JSON.stringify({ group_by: [], ...context }),
        },
    ];
}

function getURLGroupBy() {
    const groupBy = new URL(browser.location.href).searchParams.get("groupBy");
    return groupBy && JSON.parse(groupBy);
}

/** Load the page again from its URL alone, as a reload or another tab does. */
async function reopenURL() {
    browser.sessionStorage.clear();
    await getService("action").loadState(router.urlToState(new URL(browser.location.href)));
    await animationFrame();
    expect(".o_searchview_facet .fa-star").toHaveCount(0);
}

test(`the URL of a graph favorite carries the grouping on screen`, async () => {
    defineReportFavorite({ graph_groupbys: ["foo"], graph_mode: "line", graph_measure: "score" });
    const groupings = [];
    const measures = [];
    onRpc("report.kettle", "formatted_read_group", ({ kwargs }) => {
        groupings.push(kwargs.groupby);
        measures.push(kwargs.aggregates);
    });
    await mountWithCleanup(WebClient);
    await getService("action").doAction(11);
    await animationFrame();
    expect(groupings.at(-1)).toEqual(["foo"]);
    expect(getURLGroupBy()).toEqual(["foo"]);

    // The chart itself is the same too, not only its grouping.
    await reopenURL();
    expect(groupings.at(-1)).toEqual(["foo"]);
    expect(`.o_graph_button[data-mode="line"]`).toHaveClass("active");
    expect(measures.at(-1)).toInclude("score:sum");

    await toggleSearchBarMenu();
    await toggleMenuItem("Parent");
    await animationFrame();
    expect(groupings.at(-1)).toEqual(["foo", "parent_id"]);
    expect(getURLGroupBy()).toEqual(["foo", "parent_id"]);

    await reopenURL();
    expect(groupings.at(-1)).toEqual(["foo", "parent_id"]);
});

test(`the URL of a pivot favorite carries the rows on screen`, async () => {
    defineReportFavorite({ pivot_row_groupby: ["foo"] });
    await mountWithCleanup(WebClient);
    await getService("action").doAction(12);
    await animationFrame();
    expect(rows()).toEqual(["Total", "blip", "gnap", "plop", "yop", "zoup"]);
    expect(getURLGroupBy()).toEqual(["foo"]);

    // The action has its own default rows: the grouping of the URL wins over them.
    await reopenURL();
    expect(rows()).toEqual(["Total", "blip", "gnap", "plop", "yop", "zoup"]);
    expect(getURLGroupBy()).toEqual(["foo"]);
});

test(`rows regrouped from the headers of a pivot are in the URL`, async () => {
    defineReportFavorite({ pivot_row_groupby: ["foo"] });
    await mountWithCleanup(WebClient);
    await getService("action").doAction(12);
    await animationFrame();

    await contains(".o_pivot tbody th:contains(Total)").click(); // fold the rows
    await animationFrame();
    await contains(".o_pivot tbody th:contains(Total)").click(); // choose others
    await contains(".o-dropdown--menu .o_menu_item:contains(Parent)").click();
    await animationFrame();
    expect(queryAllTexts(".o_pivot tbody th")).toEqual(["Total", "None"]);
    expect(getURLGroupBy()).toEqual(["parent_id"]);

    await contains(".o_pivot thead th:contains(Total)").click(); // and the columns
    await contains(".o-dropdown--menu .o_menu_item:contains(Foo)").click();
    await animationFrame();
    const columns = ["blip", "gnap", "plop", "yop", "zoup"];
    expect(queryAllTexts(".o_pivot thead th")).toInclude(columns[0]);
    await reopenURL();
    for (const column of columns) {
        expect(queryAllTexts(".o_pivot thead th")).toInclude(column);
    }
    expect(queryAllTexts(".o_pivot tbody th")).toEqual(["Total", "None"]);
    expect(getURLGroupBy()).toEqual(["parent_id"]);
});

test(`a favorite chosen in a pivot adds one history entry`, async () => {
    defineReportFavorite(
        { pivot_row_groupby: ["foo"], pivot_column_groupby: ["parent_id"] },
        false
    );
    await mountWithCleanup(WebClient);
    await getService("action").doAction(12);
    await animationFrame();
    await contains(".o_pivot thead th:contains(Total)").click(); // other columns, by hand
    await contains(".o-dropdown--menu .o_menu_item:contains(Foo)").click();
    await animationFrame();
    const before = browser.location.href;
    expect(before).toInclude("pivot_column_groupby");

    patchWithCleanup(browser.history, {
        pushState() {
            expect.step("pushState");
            return super.pushState(...arguments);
        },
    });
    await toggleSearchBarMenu();
    await toggleMenuItem("My report");
    await animationFrame();
    expect.verifySteps(["pushState"]);
    expect(getURLGroupBy()).toEqual(["foo"]);
    const viewContext = new URL(browser.location.href).searchParams.get("viewContext");
    expect(JSON.parse(viewContext).pivot_column_groupby).toEqual(["parent_id"]);

    browser.history.back();
    await animationFrame();
    await animationFrame();
    expect(browser.location.href).toBe(before);
    expect(queryAllTexts(".o_pivot thead th")).toInclude("blip");
});

test(`the default filters of an action do not come back on a favorite without filter`, async () => {
    defineReportFavorite({ pivot_column_groupby: ["foo"] });
    const domains = [];
    onRpc("report.kettle", "formatted_read_grouping_sets", ({ kwargs }) => {
        domains.push(kwargs.domain);
    });
    await mountWithCleanup(WebClient);
    await getService("action").doAction(13);
    await animationFrame();
    expect(domains.at(-1)).toEqual([]);

    await reopenURL();
    expect(domains.at(-1)).toEqual([]);
    expect(".o_searchview_facet").toHaveCount(0);
    expect(queryAllTexts(".o_pivot thead th")).toInclude("blip");
});

test(`a pivot with its default grouping has a plain URL`, async () => {
    await mountWithCleanup(WebClient);
    await getService("action").doAction(12);
    await animationFrame();
    expect(queryAllTexts(".o_pivot tbody th")).toHaveLength(6);
    expect(new URL(browser.location.href).search).toBe("");
});

test(`the settings chosen in a graph are in the URL`, async () => {
    await openAction(11);
    expect(url().search).toBe("");
    await chooseMode("line");
    expect(viewContext()).toEqual({ graph_mode: "line" });
    await reopenURL();
    expect(mode()).toBe("line");
    await chooseMode("bar");
    expect(viewContext()).toBe(null);
});

test(`the measures chosen in a pivot are in the URL`, async () => {
    await openAction(12);
    await contains("button:contains(Measures)").click();
    await contains(".o-dropdown--menu .o_menu_item:contains(Score)").click();
    await animationFrame();
    expect(viewContext()).toEqual({ pivot_measures: ["__count", "score"] });
    await reopenURL();
    expect(columns()).toInclude("Score");
});

for (const [id, settings] of [
    [11, { graph_mode: "pie" }],
    [12, { pivot_column_groupby: ["parent_id"] }],
]) {
    test(`opening a link with ${JSON.stringify(settings)} adds no history entry`, async () => {
        const addresses = [];
        patchWithCleanup(browser.history, {
            pushState(state, title, address) {
                addresses.push(address);
                return super.pushState(...arguments);
            },
        });
        // The address stays as it is while a slow server prepares the view, and after.
        const answer = new Deferred();
        for (const method of ["formatted_read_group", "formatted_read_grouping_sets"]) {
            onRpc("report.kettle", method, async () => {
                await answer;
            });
        }
        await openLink(id, settings, `&groupBy=${encodeURIComponent('["foo"]')}`);
        await animationFrame();
        answer.resolve();
        await animationFrame();
        await animationFrame();
        expect(addresses).toEqual([]);
        expect(viewContext()).toEqual(settings);
        expect(getURLGroupBy()).toEqual(["foo"]);
    });
}

test(`a later choice in a graph wins over the settings of its link`, async () => {
    await openLink(11, { graph_mode: "line", graph_measure: "score" });
    expect(mode()).toBe("line");
    await chooseMode("bar");
    await addFilter();
    expect(mode()).toBe("bar");
    expect(reads.at(-1).aggregates).toInclude("score:sum");
    expect(viewContext()).toEqual({ graph_measure: "score" });
});

for (const [label, settings, choose, expected] of [
    ["Bar", { graph_mode: "line" }, () => chooseMode("bar"), { graph_measure: "score" }],
    [
        "no sort order",
        { graph_order: "DESC" },
        () => contains(".fa-sort-amount-desc").click(),
        { graph_measure: "score" },
    ],
]) {
    test(`${label} chosen after a link stays when another measure is chosen`, async () => {
        await openLink(11, settings);
        expect(viewContext()).toEqual(settings);
        await choose();
        await animationFrame();
        await contains(".o_report_measures").click();
        await toggleMenuItem("Score");
        await animationFrame();
        expect(mode()).toBe("bar");
        expect(viewContext()).toEqual(expected);
    });
}

test(`columns chosen after a link stay when another measure is chosen`, async () => {
    await openLink(12, { pivot_column_groupby: ["foo"] });
    await chooseColumns("Parent");
    await contains(".o_report_measures").click();
    await toggleMenuItem("Score");
    await animationFrame();
    expect(columns()).not.toInclude("blip");
    expect(viewContext()).toEqual({
        pivot_column_groupby: ["parent_id"],
        pivot_measures: ["__count", "score"],
    });
});

test(`a link keeps a measure that its view declares and that is not a number`, async () => {
    Kettle._views.pivot = `<pivot><field name="parent_id" type="measure"/><field name="score" type="measure"/></pivot>`;
    await openAction(12);
    await contains(".o_report_measures").click();
    await toggleMenuItem("Score");
    await animationFrame();
    expect(viewContext()).toEqual({ pivot_measures: ["parent_id"] });
    await reopenURL();
    expect(".o_notification").toHaveCount(0);
    expect(viewContext()).toEqual({ pivot_measures: ["parent_id"] });
    expect(columns()).toEqual(["", "Total", "Parent"]);
});

test(`a link keeps a measure that its graph declares and that is not a number`, async () => {
    Kettle._views.graph = `<graph><field name="parent_id" type="measure"/><field name="score" type="measure"/></graph>`;
    await openLink(11, { graph_measure: "parent_id" });
    expect(".o_notification").toHaveCount(0);
    expect(reads.at(-1).aggregates).toInclude("parent_id:count_distinct");
    expect(viewContext()).toEqual({ graph_measure: "parent_id" });
});

test(`a later choice in a pivot wins over the settings of its link`, async () => {
    await openLink(12, { pivot_column_groupby: ["foo"] });
    expect(columns()).toInclude("blip");
    await chooseColumns("Parent");
    expect(columns()).toInclude("None");
    await addFilter();
    expect(columns()).toInclude("None");
    expect(columns()).not.toInclude("blip");
    expect(viewContext()).toEqual({ pivot_column_groupby: ["parent_id"] });
});

/** Open an address on a slow server, search while the view still loads, then get the answers. */
async function searchWhileLoading(id, settings, search, extra) {
    const answer = new Deferred();
    for (const method of ["formatted_read_group", "formatted_read_grouping_sets"]) {
        onRpc("report.kettle", method, async () => {
            await answer;
        });
    }
    await openLink(id, settings, extra);
    await toggleSearchBarMenu();
    await toggleMenuItem(search);
    await animationFrame();
    answer.resolve();
    await animationFrame();
    await animationFrame();
}

test(`a favorite chosen while a graph loads wins over the settings of its link`, async () => {
    defineReportFavorite({ graph_mode: "pie" }, false);
    await searchWhileLoading(11, { graph_mode: "line", graph_measure: "score" }, "My report");
    expect(mode()).toBe("pie");
    expect(viewContext()).toEqual({ graph_measure: "score", graph_mode: "pie" });
});

test(`a filter chosen while a graph loads keeps the settings of its link`, async () => {
    await searchWhileLoading(11, { graph_mode: "line", graph_measure: "score" }, "Heavy");
    expect(mode()).toBe("line");
    expect(viewContext()).toEqual({ graph_measure: "score", graph_mode: "line" });
});

test(`a favorite chosen while a pivot loads wins over the settings of its link`, async () => {
    defineReportFavorite({ pivot_column_groupby: ["parent_id"] }, false);
    await searchWhileLoading(12, { pivot_column_groupby: ["foo"] }, "My report");
    expect(columns()).toInclude("None");
    expect(columns()).not.toInclude("blip");
    expect(viewContext()).toEqual({ pivot_column_groupby: ["parent_id"] });
});

test(`a filter chosen while a pivot loads keeps the rows and columns of its link`, async () => {
    const extra = `&groupBy=${encodeURIComponent('["foo"]')}`;
    await searchWhileLoading(12, { pivot_column_groupby: ["parent_id"] }, "Heavy", extra);
    expect(rows()).toInclude("blip");
    expect(columns()).toInclude("None");
    expect(viewContext()).toEqual({ pivot_column_groupby: ["parent_id"] });
    expect(getURLGroupBy()).toEqual(["foo"]);
});

test(`the settings of a link survive another view`, async () => {
    await openLink(11, { graph_mode: "pie", graph_measure: "score" });
    await getService("action").switchView("pivot");
    await animationFrame();
    expect("div.o_pivot").toHaveCount(1);
    await getService("action").switchView("graph");
    await animationFrame();
    await animationFrame();
    expect(mode()).toBe("pie");
    expect(viewContext()).toEqual({ graph_measure: "score", graph_mode: "pie" });
    await reopenURL();
    expect(mode()).toBe("pie");
});

for (const [id, settings] of [
    [11, { graph_measure: "secret" }],
    [11, { graph_measure: "name" }],
    [11, { graph_mode: "radar" }],
    [11, { graph_groupbys: ["secret"] }],
    [11, { graph_order: "sideways" }],
    [12, { pivot_measures: ["secret"] }],
    [12, { pivot_measures: "score" }],
    [12, { pivot_column_groupby: ["secret"] }],
    [12, { pivot_row_groupby: ["foo:month"] }],
    [12, { default_name: "Forged" }],
]) {
    // A field that the user cannot read is absent from the fields of the view, like an unknown one.
    test(`a link with ${JSON.stringify(settings)} opens the default view and says so`, async () => {
        await openLink(id, settings);
        expect(".o_error_dialog").toHaveCount(0);
        expect(".o_notification").toHaveText("Shared filters couldn't be applied");
        if (id === 11) {
            expect(mode()).toBe("bar");
            expect(reads.at(-1).context.default_name).toBe(undefined);
        } else {
            expect(rows()).toHaveLength(6);
            expect(columns()).toEqual(["", "Total", "Count"]);
        }
        expect(viewContext()).toBe(null);
    });
}

test(`a link keeps its valid settings when another one is not`, async () => {
    await openLink(11, { graph_mode: "pie", graph_measure: "secret" });
    expect(mode()).toBe("pie");
    expect(".o_notification").toHaveText("Warning: Not all shared filters applied");
    expect(viewContext()).toEqual({ graph_mode: "pie" });
});

test(`a link that is not JSON opens the default view`, async () => {
    redirect("/odoo/action-11?viewContext=not-json");
    await mountWebClient();
    await animationFrame();
    expect(mode()).toBe("bar");
    expect(".o_notification").toHaveText("Shared filters couldn't be applied");
});

test(`a chart type chosen over a default favorite is in the URL`, async () => {
    defineReportFavorite({ graph_mode: "line" });
    await openAction(11);
    expect(mode()).toBe("line");
    await chooseMode("bar");
    await reopenURL();
    expect(mode()).toBe("bar");
});

/** The filters sent to the server by the last load of a pivot. */
function recordDomains() {
    const domains = [];
    onRpc("report.kettle", "formatted_read_grouping_sets", ({ kwargs }) => {
        domains.push(kwargs.domain);
    });
    return domains;
}

test(`the default filters stay out after a refresh of a link without filter`, async () => {
    const domains = recordDomains();
    await openLink(13, { pivot_measures: ["__count"] }); // the default settings
    expect(domains.at(-1)).toEqual([]);
    await reopenURL();
    expect(domains.at(-1)).toEqual([]);
    expect(".o_searchview_facet").toHaveCount(0);
    expect(columns()).toEqual(["", "Total", "Count"]);
});

test(`a default filter that the person removed stays out after a refresh`, async () => {
    const domains = recordDomains();
    await openAction(13);
    expect(domains.at(-1)).toEqual([["foo", "=", "yop"]]);
    expect(viewContext()).toBe(null);
    await addFilter("Only yop"); // click again to remove it
    expect(domains.at(-1)).toEqual([]);
    await reopenURL();
    expect(domains.at(-1)).toEqual([]);
    expect(".o_searchview_facet").toHaveCount(0);

    // With its default filter again, the view needs no settings in its address.
    await addFilter("Only yop");
    expect(viewContext()).toBe(null);
});

test(`Month added to the Year of a date on a slow server adds one history entry`, async () => {
    await openAction(11);
    await toggleSearchBarMenu();
    await toggleMenuItem("Day");
    await toggleMenuItemOption("Day", "Year");
    await animationFrame();
    const before = browser.location.href;
    expect(getURLGroupBy()).toEqual(["day:year"]);

    const addresses = [];
    patchWithCleanup(browser.history, {
        pushState(state, title, address) {
            addresses.push(address);
            return super.pushState(...arguments);
        },
    });
    const answer = new Deferred();
    onRpc("report.kettle", "formatted_read_group", async () => {
        await answer;
    });
    await toggleMenuItemOption("Day", "Month");
    await animationFrame();
    answer.resolve();
    await animationFrame();
    await animationFrame();
    // A chart keeps the finest interval of a date.
    expect(reads.at(-1).groupby).toEqual(["day:month"]);
    expect(getURLGroupBy()).toEqual(["day:month"]);
    expect(addresses).toHaveLength(1);

    browser.history.back();
    await animationFrame();
    await animationFrame();
    expect(browser.location.href).toBe(before);
    expect(reads.at(-1).groupby).toEqual(["day:year"]);
});

/** The mock server knows no property: give the answer of records without a value. */
function answerPropertyGroups() {
    const groupings = [];
    const definitions = Object.fromEntries(
        Kettle._records[0].details_definition.map((definition) => [definition.name, definition])
    );
    onRpc("report.kettle", "get_property_definition", ({ args }) => {
        // A view asks for the property alone, never with the interval of a date.
        expect(args).toHaveLength(1);
        expect(args[0]).toMatch(/^details\.\w+$/);
        return definitions[args[0].split(".")[1]] || {};
    });
    const isProperty = (spec) => spec.startsWith("details.");
    const withoutValue = (specs) => ({
        __count: 5,
        __extra_domain: [],
        ...Object.fromEntries(specs.map((spec) => [spec, false])),
    });
    onRpc("report.kettle", "formatted_read_grouping_sets", ({ kwargs }) => {
        const sets = kwargs.grouping_sets;
        groupings.push(sets.flat());
        if (sets.flat().some(isProperty)) {
            return sets.map((set) => [withoutValue(set)]);
        }
    });
    onRpc("report.kettle", "formatted_read_group", ({ kwargs }) => {
        if (kwargs.groupby.some(isProperty)) {
            reads.push(kwargs);
            return [withoutValue(kwargs.groupby)];
        }
    });
    return groupings;
}

test(`a date property in the columns of a pivot stays after a refresh`, async () => {
    const groupings = answerPropertyGroups();
    await openLink(12, { pivot_column_groupby: ["details.due:month"] });
    expect(".o_notification").toHaveCount(0);
    expect(groupings.flat()).toInclude("details.due:month");
    expect(viewContext()).toEqual({ pivot_column_groupby: ["details.due:month"] });
    groupings.length = 0;
    await reopenURL();
    expect(groupings.flat()).toInclude("details.due:month");
    expect(columns()).toInclude("None");
});

for (const spec of ["details.due:fortnight", "secret.due:month"]) {
    test(`a pivot ignores the unknown column ${spec} of a link`, async () => {
        await openLink(12, { pivot_column_groupby: [spec] });
        expect(".o_error_dialog").toHaveCount(0);
        expect(".o_notification").toHaveText("Shared filters couldn't be applied");
        expect(columns()).toEqual(["", "Total", "Count"]);
    });
}

/** The search menu offers the properties of the records, as a list of groups. */
function offerPropertyGroups() {
    Kettle._views.search = Kettle._views.search.replace(
        "</search>",
        `<filter name="groupby_details" string="Details" context="{'group_by': 'details'}"/></search>`
    );
}

/** The facets of the search, which a phone shows only once its search bar is open. */
async function facets() {
    if (getService("ui").isSmall && !document.querySelector(".o_searchview")) {
        await contains(".o_control_panel_navigation .fa-search").click();
    }
    return getFacetTexts();
}

/** Group by a property from the search menu, which loads the properties when it opens. */
async function groupByProperty(label, option) {
    if (!document.querySelector(".o_accordion_toggle")) {
        await toggleSearchBarMenu();
    }
    await contains(".o_accordion_toggle:text(Details)").click();
    await animationFrame();
    if (option) {
        await contains(`.o_accordion_values .o_accordion_toggle:text(${label})`).click();
        await contains(`.o_accordion_values .o_item_option:text(${option})`).click();
    } else {
        await toggleMenuItem(label);
    }
    await animationFrame();
}

for (const [label, option, spec, facet] of [
    ["Label", undefined, "details.label", "Label"],
    ["Due", "Month", "details.due:month", "Due: Month"],
]) {
    test(`a graph grouped by the property ${spec} keeps its group after a refresh`, async () => {
        answerPropertyGroups();
        offerPropertyGroups();
        await openAction(11);
        await groupByProperty(label, option);
        expect(reads.at(-1).groupby).toEqual([spec]);
        expect(getURLGroupBy()).toEqual([spec]);
        expect(await facets()).toEqual([facet]);

        await reopenURL();
        expect(".o_notification").toHaveCount(0);
        expect(reads.at(-1).groupby).toEqual([spec]);
        expect(await facets()).toEqual([facet]);
        expect(getURLGroupBy()).toEqual([spec]);
    });
}

test(`a pivot grouped by a property keeps its default filters out after a refresh`, async () => {
    const groupings = answerPropertyGroups();
    const domains = recordDomains();
    offerPropertyGroups();
    await openAction(13);
    expect(domains.at(-1)).toEqual([["foo", "=", "yop"]]);
    await toggleSearchBarMenu();
    await toggleMenuItem("Only yop"); // remove the default filter
    await groupByProperty("Label");
    expect(domains.at(-1)).toEqual([]);
    expect(groupings.at(-1)).toInclude("details.label");
    expect(getURLGroupBy()).toEqual(["details.label"]);

    groupings.length = 0;
    await reopenURL();
    expect(".o_notification").toHaveCount(0);
    expect(domains.at(-1)).toEqual([]);
    expect(await facets()).toEqual(["Label"]);
    expect(groupings.at(-1)).toInclude("details.label");
    expect(rows()).toEqual(["Total", "None"]);
});

test(`a link grouped by a deleted property opens the default view and says so`, async () => {
    answerPropertyGroups();
    offerPropertyGroups();
    await openLink(11, {}, `&groupBy=${encodeURIComponent('["details.gone"]')}`);
    expect(".o_error_dialog").toHaveCount(0);
    expect(".o_notification").toHaveText("Shared filters couldn't be applied");
    expect(await facets()).toEqual([]);
    expect(reads.at(-1).groupby).toEqual([]);
});

test(`a link grouped by a property opens the default view when the properties cannot be read`, async () => {
    answerPropertyGroups();
    offerPropertyGroups();
    refusePropertyDefinitions();
    await openLink(11, {}, `&groupBy=${encodeURIComponent('["details.label"]')}`);
    expect(".o_error_dialog").toHaveCount(0);
    expect(".o_notification").toHaveText("Shared filters couldn't be applied");
    expect(await facets()).toEqual([]);
    expect(reads.at(-1).groupby).toEqual([]);
});

/** Property definitions that the person cannot read anymore. */
function refusePropertyDefinitions() {
    onRpc("report.kettle", "web_search_read", ({ kwargs }) => {
        if ("details_definition" in kwargs.specification) {
            throw makeServerError({ type: "AccessError", message: "No access" });
        }
    });
}

for (const [label, spec, refuse] of [
    ["names a deleted property", "details.gone", false],
    ["cannot read the properties", "details.label", true],
]) {
    test(`a pivot link that ${label} opens the default rows and says so once`, async () => {
        const groupings = answerPropertyGroups();
        offerPropertyGroups();
        if (refuse) {
            refusePropertyDefinitions();
        }
        await openLink(12, {}, `&groupBy=${encodeURIComponent(JSON.stringify([spec]))}`);
        expect(".o_error_dialog").toHaveCount(0);
        expect(".o_notification").toHaveCount(1);
        expect(".o_notification").toHaveText("Shared filters couldn't be applied");
        expect(rows()).toEqual(["Total", "Fifth", "First", "Fourth", "Second", "Third"]);
        expect([...groupings.flat(), ...reads.flatMap((read) => read.groupby)]).not.toInclude(spec);
        expect(decodeURIComponent(url().search)).not.toInclude("details.");
    });
}

for (const [id, spec] of [
    [11, "details.due:fortnight"],
    [12, "details.due:fortnight"],
    [11, "day:fortnight"],
    [12, "day:fortnight"],
]) {
    test(`a link of action ${id} grouped by ${spec} opens the default view and says so`, async () => {
        answerPropertyGroups();
        offerPropertyGroups();
        await openLink(id, {}, `&groupBy=${encodeURIComponent(JSON.stringify([spec]))}`);
        expect(".o_error_dialog").toHaveCount(0);
        expect(".o_notification").toHaveCount(1);
        expect(".o_notification").toHaveText("Shared filters couldn't be applied");
        expect(await facets()).toEqual([]);
        expect(decodeURIComponent(url().search)).not.toInclude("fortnight");
    });
}

for (const id of [11, 12]) {
    test(`a link of action ${id} with an interval on a property that is not a date says so`, async () => {
        answerPropertyGroups();
        offerPropertyGroups();
        await openLink(id, {}, `&groupBy=${encodeURIComponent('["details.label:month"]')}`);
        expect(".o_error_dialog").toHaveCount(0);
        expect(".o_notification").toHaveCount(1);
        expect(".o_notification").toHaveText("Shared filters couldn't be applied");
        expect(await facets()).toEqual([]);
        expect(decodeURIComponent(url().search)).not.toInclude("details.label");
    });
}

/** The search offers no group for an html property, and the server refuses to group by it. */
for (const id of [11, 12]) {
    test(`a link of action ${id} grouped by a property that the search does not offer says so`, async () => {
        const definitions = Kettle._records[0].details_definition;
        definitions.push({ name: "note_html", string: "Note", type: "html" });
        try {
            const groupings = answerPropertyGroups();
            offerPropertyGroups();
            await openLink(id, {}, `&groupBy=${encodeURIComponent('["details.note_html"]')}`);
            expect(".o_error_dialog").toHaveCount(0);
            expect(".o_notification").toHaveCount(1);
            expect(".o_notification").toHaveText("Shared filters couldn't be applied");
            expect(await facets()).toEqual([]);
            const grouped = [...groupings.flat(), ...reads.flatMap((read) => read.groupby)];
            expect(grouped).not.toInclude("details.note_html");
            expect(decodeURIComponent(url().search)).not.toInclude("details.note_html");
        } finally {
            definitions.pop();
        }
    });
}

for (const id of [11, 12]) {
    test(`a link of action ${id} grouped by a date property without interval groups by month`, async () => {
        const groupings = answerPropertyGroups();
        offerPropertyGroups();
        await openLink(id, {}, `&groupBy=${encodeURIComponent('["details.due"]')}`);
        expect(".o_error_dialog").toHaveCount(0);
        expect(".o_notification").toHaveCount(0);
        expect(await facets()).toEqual(["Due: Month"]);
        const grouped = [...groupings.flat(), ...reads.flatMap((read) => read.groupby)];
        expect(grouped).toInclude("details.due:month");
        expect(getURLGroupBy()).toEqual(["details.due:month"]);
        if (id === 12) {
            expect(rows()).toEqual(["Total", "None"]);
        }
    });
}

/** A restored pivot comes from the saved search, which did not read the URL: nothing was refused. */
const chooseParent = () => contains(".o-dropdown--menu .o_menu_item:contains(Parent)").click();
const chooseLabel = async () => {
    await contains(".o-dropdown--menu .o_accordion_toggle:text(Details)").click();
    await animationFrame();
    await contains(".o-dropdown--menu .o_menu_item:contains(Label)").click();
};
for (const [kind, spec, choose] of [
    ["field", "parent_id", chooseParent],
    ["property", "details.label", chooseLabel],
]) {
    test(`rows regrouped by a ${kind} from the header come back after another action`, async () => {
        answerPropertyGroups();
        offerPropertyGroups();
        await openAction(12);
        await contains(".o_pivot tbody th:contains(Total)").click(); // fold the rows
        await animationFrame();
        await contains(".o_pivot tbody th:contains(Total)").click(); // choose others
        await choose();
        await animationFrame();
        expect(rows()).toEqual(["Total", "None"]);
        expect(getURLGroupBy()).toEqual([spec]);

        await getService("action").doAction(11);
        await animationFrame();
        await getService("action").restore();
        await animationFrame();
        await animationFrame();
        expect(".o_notification").toHaveCount(0);
        expect(rows()).toEqual(["Total", "None"]);
        expect(getURLGroupBy()).toEqual([spec]);
    });
}

test(`the default filters of a stale property link keep their context`, async () => {
    answerPropertyGroups();
    offerPropertyGroups();
    Kettle._views.search = Kettle._views.search.replace(
        "</search>",
        `<filter name="as_pie" string="As pie" context="{'graph_mode': 'pie'}"/></search>`
    );
    await openLink(14, {}, `&groupBy=${encodeURIComponent('["details.gone"]')}`);
    expect(".o_notification").toHaveText("Shared filters couldn't be applied");
    expect(await facets()).toEqual(["As pie"]);
    expect(mode()).toBe("pie");
});

/** Only a date property gets the default interval of the search; a date field keeps its row. */
test(`rows by a plain date field keep their interval after a refresh`, async () => {
    const { search, pivot } = Kettle._views;
    Kettle._views.search = search.replace("'group_by': 'day'", "'group_by': 'day:week'");
    Kettle._views.pivot = `<pivot><field name="day" type="row"/></pivot>`;
    try {
        await openAction(13);
        expect(rows()).toEqual(["Total", "March 2019"]);
        await contains(".o_pivot tbody th:contains(March 2019)").click();
        await contains(".o-dropdown--menu .o_menu_item:contains(Foo)").click();
        await animationFrame();
        expect(rows()).toEqual(["Total", "March 2019", "yop"]);
        const before = getURLGroupBy();
        expect(before).toEqual(["day", "foo"]);
        await reopenURL();
        expect(".o_notification").toHaveCount(0);
        expect(rows()).toInclude("March 2019");
        expect(rows()).not.toInclude("W10 2019");
        expect(getURLGroupBy()).toEqual(before);
    } finally {
        Object.assign(Kettle._views, { search, pivot });
    }
});

for (const [label, groupBy] of [["cut short", '["foo"'], ["null", "null"]]) {
    test(`a grouping ${label} beside a valid domain still warns`, async () => {
        const domain = encodeURIComponent('[["foo","=","yop"]]');
        await openLink(11, {}, `&domain=${domain}&groupBy=${encodeURIComponent(groupBy)}`);
        expect(".o_error_dialog").toHaveCount(0);
        expect(".o_notification").toHaveCount(1);
        expect(".o_notification").toHaveText("Warning: Not all shared filters applied");
    });
}
