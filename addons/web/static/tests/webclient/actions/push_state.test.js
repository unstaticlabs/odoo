import { beforeEach, describe, expect, test } from "@odoo/hoot";
import { queryAllTexts } from "@odoo/hoot-dom";
import { Deferred, animationFrame } from "@odoo/hoot-mock";
import { Component, onMounted, xml } from "@odoo/owl";
import {
    contains,
    defineActions,
    defineMenus,
    defineModels,
    editSearch,
    fields,
    getService,
    models,
    mountWebClient,
    mountWithCleanup,
    onRpc,
    patchWithCleanup,
    toggleMenuItem,
    toggleSearchBarMenu,
    validateSearch,
} from "@web/../tests/web_test_helpers";

import { browser } from "@web/core/browser/browser";
import { router } from "@web/core/browser/router";
import { registry } from "@web/core/registry";
import { SearchModel } from "@web/search/search_model";
import { redirect } from "@web/core/utils/urls";
import { SelectCreateDialog } from "@web/views/view_dialogs/select_create_dialog";
import { WebClient } from "@web/webclient/webclient";

describe.current.tags("desktop");

const actionRegistry = registry.category("actions");

defineActions([
    {
        id: 3,
        xml_id: "action_3",
        name: "Partners",
        res_model: "partner",
        views: [
            [false, "list"],
            [1, "kanban"],
            [false, "form"],
        ],
    },
    {
        id: 4,
        xml_id: "action_4",
        name: "Partners Action 4",
        res_model: "partner",
        views: [
            [1, "kanban"],
            [2, "list"],
            [false, "form"],
        ],
    },
    {
        id: 8,
        xml_id: "action_8",
        name: "Favorite Ponies",
        res_model: "pony",
        views: [
            [false, "list"],
            [false, "form"],
        ],
    },
    {
        id: 9,
        name: "Default filtered partners",
        res_model: "partner",
        views: [[2, "list"]],
        context: { search_default_yop: 1 },
    },
    {
        id: 10,
        name: "Paged partners",
        res_model: "partner",
        views: [[2, "list"]],
        limit: 2,
    },
    {
        id: 11,
        name: "Partners graph",
        res_model: "partner",
        views: [[false, "graph"]],
        search_view_id: [5, "search"],
    },
    {
        id: 12,
        name: "Partners pivot",
        res_model: "partner",
        views: [[false, "pivot"]],
        search_view_id: [5, "search"],
        context: { pivot_row_groupby: ["name"] },
    },
    {
        id: 13,
        name: "Partners pivot with a default filter",
        res_model: "partner",
        views: [[false, "pivot"]],
        search_view_id: [5, "search"],
        context: { search_default_only_yop: 1 },
    },
    {
        id: 1001,
        tag: "__test__client__action__",
        target: "main",
        type: "ir.actions.client",
        params: { description: "Id 1" },
    },
    {
        id: 1002,
        tag: "__test__client__action__",
        target: "main",
        type: "ir.actions.client",
        params: { description: "Id 2" },
    },
]);

defineMenus([
    { id: 0 }, // prevents auto-loading the first action
    { id: 1, actionID: 1001 },
    { id: 2, actionID: 1002 },
]);

class Partner extends models.Model {
    name = fields.Char();
    foo = fields.Char();
    score = fields.Integer();
    parent_id = fields.Many2one({ relation: "partner" });
    child_ids = fields.One2many({ relation: "partner", relation_field: "parent_id" });

    _records = [
        { id: 1, name: "First record", foo: "yop" },
        { id: 2, name: "Second record", foo: "blip" },
        { id: 3, name: "Third record", foo: "gnap" },
        { id: 4, name: "Fourth record", foo: "plop" },
        { id: 5, name: "Fifth record", foo: "zoup" },
    ];
    _views = {
        "kanban,1": /* xml */ `
            <kanban>
                <templates>
                    <t t-name="card">
                        <field name="foo"/>
                    </t>
                </templates>
            </kanban>
        `,
        "list,2": /* xml */ `
            <list>
                <field name="foo" />
            </list>
        `,
        form: /* xml */ `
            <form>
                <header>
                    <button name="object" string="Call method" type="object"/>
                    <button name="4" string="Execute action" type="action"/>
                </header>
                <group>
                    <field name="display_name"/>
                    <field name="foo"/>
                </group>
            </form>
        `,
        search: /* xml */ `
            <search>
                <field name="foo" string="Foo" />
                <filter name="yop" string="Yop" domain="[('foo', '=', 'yop')]"/>
                <filter name="groupby_foo" string="Foo" context="{'group_by': 'foo'}"/>
            </search>
        `,
        "search,5": /* xml */ `
            <search>
                <filter name="groupby_foo" string="Foo" context="{'group_by': 'foo'}"/>
                <filter name="only_yop" string="Only yop" domain="[('foo', '=', 'yop')]"/>
                <filter name="groupby_parent" string="Parent" context="{'group_by': 'parent_id'}"/>
            </search>
        `,
        graph: `<graph/>`,
        pivot: `<pivot/>`,
    };
}

class Pony extends models.Model {
    name = fields.Char();

    _records = [
        { id: 4, name: "Twilight Sparkle" },
        { id: 6, name: "Applejack" },
        { id: 9, name: "Fluttershy" },
    ];
    _views = {
        list: `<list><field name="name"/></list>`,
        form: `<form><field name="name"/></form>`,
    };
}

class User extends models.Model {
    _name = "res.users";
    has_group() {
        return true;
    }
}

defineModels([Partner, Pony, User]);

class TestClientAction extends Component {
    static template = xml`
        <div class="test_client_action">
            ClientAction_<t t-out="this.props.action.params?.description"/>
        </div>
    `;
    static props = ["*"];

    setup() {
        onMounted(() => {
            this.env.config.setDisplayName(`Client action ${this.props.action.id}`);
        });
    }
}

onRpc("has_group", () => true);

beforeEach(() => {
    actionRegistry.add("__test__client__action__", TestClientAction);
    patchWithCleanup(browser.location, {
        origin: "http://example.com",
    });
    redirect("/odoo");
});

async function openFilteredPagedActionA() {
    await getService("action").doAction(10);
    await editSearch("p");
    await validateSearch();
    await contains(`th.o_column_sortable[data-name="foo"]`).click();
    await contains(".o_pager_next").click();
    await animationFrame();
    router.pushState({ groupBy: JSON.stringify(["foo"]) });
    await animationFrame();

    const url = new URL(browser.location.href);
    expect(url.searchParams.get("domain")).toInclude("ilike");
    expect(url.searchParams.get("groupBy")).toBe('["foo"]');
    expect(url.searchParams.get("orderBy")).toBe('[{"name":"foo","asc":true}]');
    expect(url.searchParams.get("offset")).toBe("2");
}

test(`basic action as App`, async () => {
    await mountWithCleanup(WebClient);
    expect(browser.location.href).toBe("http://example.com/odoo");
    expect(router.current).toEqual({});

    await contains(`.o_navbar_apps_menu button`).click();
    await contains(`.o-dropdown-item:eq(2)`).click();
    await animationFrame(); // one render for the blank component, one for the client action
    expect(router.current.action).toBe(1002);
    expect(browser.location.href).toBe("http://example.com/odoo/action-1002");
    expect(`.test_client_action`).toHaveText("ClientAction_Id 2");
    expect(`.o_menu_brand`).toHaveText("App2");
});

test(`do action keeps menu in url`, async () => {
    await mountWithCleanup(WebClient);
    expect(browser.location.href).toBe("http://example.com/odoo");
    expect(router.current).toEqual({});

    await contains(`.o_navbar_apps_menu button`).click();
    await contains(`.o-dropdown-item:eq(2)`).click();
    await animationFrame(); // one render for the blank component, one for the client action
    expect(browser.location.href).toBe("http://example.com/odoo/action-1002");
    expect(router.current.action).toBe(1002);
    expect(`.test_client_action`).toHaveText("ClientAction_Id 2");
    expect(`.o_menu_brand`).toHaveText("App2");

    await getService("action").doAction(1001, { clearBreadcrumbs: true });
    expect(browser.location.href).toBe("http://example.com/odoo/action-1001");
    expect(router.current.action).toBe(1001);
    expect(`.test_client_action`).toHaveText("ClientAction_Id 1");
    expect(`.o_menu_brand`).toHaveText("App2");
});

test(`actions can push state`, async () => {
    class ClientActionPushes extends Component {
        static template = xml`
            <div class="test_client_action" t-on-click="this._actionPushState">
                ClientAction_<t t-out="this.props.params and this.props.params.description"/>
            </div>
        `;
        static props = ["*"];

        _actionPushState() {
            router.pushState({ arbitrary: "actionPushed" });
        }
    }
    actionRegistry.add("client_action_pushes", ClientActionPushes);

    await mountWithCleanup(WebClient);
    expect(browser.location.href).toBe("http://example.com/odoo");
    expect(browser.history.length).toBe(1);
    expect(router.current).toEqual({});

    await getService("action").doAction("client_action_pushes");
    expect(browser.location.href).toBe("http://example.com/odoo/client_action_pushes");
    expect(browser.history.length).toBe(2);
    expect(router.current.action).toBe("client_action_pushes");
    expect(router.current.menu_id).toBe(undefined);

    await contains(`.test_client_action`).click();
    expect(browser.location.href).toBe(
        "http://example.com/odoo/client_action_pushes?arbitrary=actionPushed"
    );
    expect(browser.history.length).toBe(3);
    expect(router.current.action).toBe("client_action_pushes");
    expect(router.current.arbitrary).toBe("actionPushed");
});

test("dynamic action titles are persisted for page reloads", async () => {
    class DynamicTitleAction extends Component {
        static template = xml`
            <button class="dynamic_title_action" t-on-click="this.updateTitle">
                Update title
            </button>
        `;
        static props = ["*"];

        updateTitle() {
            this.env.config.setDisplayName("Updated navigation title");
        }
    }
    actionRegistry.add("dynamic_title_action", DynamicTitleAction);

    await mountWithCleanup(WebClient);
    await getService("action").doAction("dynamic_title_action");
    await contains(".dynamic_title_action").click();

    const storedState = JSON.parse(browser.sessionStorage.getItem("current_state"));
    expect(storedState.actionStack.at(-1).displayName).toBe("Updated navigation title");
    expect(router.current.actionStack.at(-1).displayName).toBe("Updated navigation title");
});

test(`actions override previous state`, async () => {
    class ClientActionPushes extends Component {
        static template = xml`
            <div class="test_client_action" t-on-click="this._actionPushState">
                ClientAction_<t t-out="this.props.params and this.props.params.description"/>
            </div>
        `;
        static props = ["*"];

        _actionPushState() {
            router.pushState({ arbitrary: "actionPushed" });
        }
    }
    actionRegistry.add("client_action_pushes", ClientActionPushes);

    await mountWithCleanup(WebClient);
    expect(browser.location.href).toBe("http://example.com/odoo");
    expect(browser.history.length).toBe(1);
    expect(router.current).toEqual({});

    await getService("action").doAction("client_action_pushes");
    await contains(`.test_client_action`).click();
    expect(browser.location.href).toBe(
        "http://example.com/odoo/client_action_pushes?arbitrary=actionPushed"
    );
    expect(browser.history.length).toBe(3); // Two history entries
    expect(router.current.action).toBe("client_action_pushes");
    expect(router.current.arbitrary).toBe("actionPushed");

    await getService("action").doAction(1001);
    expect(browser.location.href).toBe("http://example.com/odoo/action-1001", {
        message: "client_action_pushes removed from url because action 1001 is in target main",
    });
    expect(browser.history.length).toBe(4);
    expect(router.current.action).toBe(1001);
    expect(router.current.arbitrary).toBe(undefined);
});

test(`actions override previous state from menu click`, async () => {
    class ClientActionPushes extends Component {
        static template = xml`
            <div class="test_client_action" t-on-click="this._actionPushState">
                ClientAction_<t t-out="this.props.params and this.props.params.description"/>
            </div>
        `;
        static props = ["*"];

        _actionPushState() {
            router.pushState({ arbitrary: "actionPushed" });
        }
    }
    actionRegistry.add("client_action_pushes", ClientActionPushes);

    await mountWithCleanup(WebClient);
    expect(browser.location.href).toBe("http://example.com/odoo");
    expect(router.current).toEqual({});

    await getService("action").doAction("client_action_pushes");
    await contains(`.test_client_action`).click();
    await contains(`.o_navbar_apps_menu button`).click();
    await contains(`.o-dropdown-item:eq(2)`).click();
    await animationFrame(); // one render for the blank component, one for the client action
    expect(browser.location.href).toBe("http://example.com/odoo/action-1002");
    expect(router.current.action).toBe(1002);
});

test(`action in target new do not push state`, async () => {
    defineActions([
        {
            id: 2001,
            tag: "__test__client__action__",
            target: "new",
            type: "ir.actions.client",
            params: { description: "Id 1" },
        },
    ]);

    patchWithCleanup(browser.history, {
        pushState() {
            throw new Error("should not push state");
        },
    });

    await mountWithCleanup(WebClient);
    expect(browser.location.href).toBe("http://example.com/odoo");
    expect(browser.history.length).toBe(1);

    await getService("action").doAction(2001);
    expect(`.modal .test_client_action`).toHaveCount(1);

    expect(browser.location.href).toBe("http://example.com/odoo", {
        message: "url did not change",
    });
    expect(browser.history.length).toBe(1, { message: "did not create a history entry" });
    expect(router.current).toEqual({});
});

test(`properly push state`, async () => {
    await mountWithCleanup(WebClient);
    expect(browser.location.href).toBe("http://example.com/odoo");
    expect(browser.history.length).toBe(1);

    await getService("action").doAction(4);
    expect(browser.location.href).toBe("http://example.com/odoo/action-4");
    expect(browser.history.length).toBe(2);
    expect(router.current).toEqual({
        action: 4,
        actionStack: [
            {
                action: 4,
                displayName: "Partners Action 4",
                view_type: "kanban",
            },
        ],
    });

    await getService("action").doAction(8);
    expect(browser.location.href).toBe("http://example.com/odoo/action-4/action-8");
    expect(browser.history.length).toBe(3);
    expect(router.current).toEqual({
        action: 8,
        actionStack: [
            {
                action: 4,
                displayName: "Partners Action 4",
                view_type: "kanban",
            },
            {
                action: 8,
                displayName: "Favorite Ponies",
                view_type: "list",
            },
        ],
    });

    await contains(`tr .o_data_cell:first`).click();
    expect(browser.location.href).toBe("http://example.com/odoo/action-4/action-8/4");
    expect(browser.history.length).toBe(4);
    expect(router.current).toEqual({
        action: 8,
        actionStack: [
            {
                action: 4,
                displayName: "Partners Action 4",
                view_type: "kanban",
            },
            {
                action: 8,
                displayName: "Favorite Ponies",
                view_type: "list",
            },
            {
                action: 8,
                displayName: "Twilight Sparkle",
                resId: 4,
                view_type: "form",
            },
        ],
        resId: 4,
    });
});

test(`push state after action is loaded, not before`, async () => {
    const def = new Deferred();
    onRpc("get_views", () => def);

    await mountWithCleanup(WebClient);
    expect(browser.location.href).toBe("http://example.com/odoo");
    expect(browser.history.length).toBe(1);

    getService("action").doAction(4);

    expect(browser.location.href).toBe("http://example.com/odoo");
    expect(browser.history.length).toBe(1);
    expect(router.current).toEqual({});

    def.resolve();
    await animationFrame();
    expect(browser.location.href).toBe("http://example.com/odoo/action-4");
    expect(browser.history.length).toBe(2);
    expect(router.current).toEqual({
        action: 4,
        actionStack: [
            {
                action: 4,
                displayName: "Partners Action 4",
                view_type: "kanban",
            },
        ],
    });
});

test(`do not push state when action fails`, async () => {
    onRpc("read", () => Promise.reject());

    await mountWithCleanup(WebClient);
    expect(browser.location.href).toBe("http://example.com/odoo");
    expect(browser.history.length).toBe(1);

    await getService("action").doAction(8);
    expect(browser.location.href).toBe("http://example.com/odoo/action-8");
    expect(browser.history.length).toBe(2);
    expect(router.current).toEqual({
        action: 8,
        actionStack: [
            {
                action: 8,
                displayName: "Favorite Ponies",
                view_type: "list",
            },
        ],
    });

    await contains(`tr.o_data_row:first`).click();
    // we make sure here that the list view is still in the dom
    expect(`.o_list_view`).toHaveCount(1, {
        message: "there should still be a list view in dom",
    });

    expect(browser.location.href).toBe("http://example.com/odoo/action-8");
    expect(browser.history.length).toBe(2);
    expect(router.current).toEqual({
        action: 8,
        actionStack: [
            {
                action: 8,
                displayName: "Favorite Ponies",
                view_type: "list",
            },
        ],
    });
});

test(`view_type is in url when not the default one`, async () => {
    await mountWithCleanup(WebClient);
    expect(browser.location.href).toBe("http://example.com/odoo");
    expect(browser.history.length).toBe(1);

    await getService("action").doAction(3);
    expect(browser.location.href).toBe("http://example.com/odoo/action-3");
    expect(browser.history.length).toBe(2);
    expect(router.current).toEqual({
        action: 3,
        actionStack: [
            {
                action: 3,
                displayName: "Partners",
                view_type: "list",
            },
        ],
    });
    expect(`.breadcrumb`).toHaveCount(0);

    await getService("action").doAction(3, { viewType: "kanban" });
    expect(browser.location.href).toBe("http://example.com/odoo/action-3?view_type=kanban");
    expect(browser.history.length).toBe(3, { message: "created a history entry" });
    expect(`.breadcrumb`).toHaveCount(1, {
        message: "created a breadcrumb entry",
    });
    expect(router.current).toEqual({
        action: 3,
        view_type: "kanban", // view_type is on the state when it's not the default one
        actionStack: [
            {
                action: 3,
                displayName: "Partners",
                view_type: "list",
            },
            {
                action: 3,
                displayName: "Partners",
                view_type: "kanban",
            },
        ],
    });
});

test(`switchView pushes the stat but doesn't add to the breadcrumbs`, async () => {
    await mountWithCleanup(WebClient);
    expect(browser.location.href).toBe("http://example.com/odoo");
    expect(browser.history.length).toBe(1);

    await getService("action").doAction(3);
    expect(browser.location.href).toBe("http://example.com/odoo/action-3");
    expect(browser.history.length).toBe(2);
    expect(router.current).toEqual({
        action: 3,
        actionStack: [
            {
                action: 3,
                displayName: "Partners",
                view_type: "list",
            },
        ],
    });
    expect(`.breadcrumb`).toHaveCount(0);

    await getService("action").switchView("kanban");
    expect(browser.location.href).toBe("http://example.com/odoo/action-3?view_type=kanban");
    expect(browser.history.length).toBe(3, { message: "created a history entry" });
    expect(`.breadcrumb`).toHaveCount(0, { message: "didn't create a breadcrumb entry" });
    expect(router.current).toEqual({
        action: 3,
        view_type: "kanban", // view_type is on the state when it's not the default one
        actionStack: [
            {
                action: 3,
                displayName: "Partners",
                view_type: "kanban",
            },
        ],
    });
});

test(`properly push globalState`, async () => {
    await mountWithCleanup(WebClient);
    expect(browser.location.href).toBe("http://example.com/odoo");
    expect(browser.history.length).toBe(1);

    await getService("action").doAction(4);
    expect(browser.location.href).toBe("http://example.com/odoo/action-4");
    expect(browser.history.length).toBe(2);
    expect(router.current).toEqual({
        action: 4,
        actionStack: [
            {
                action: 4,
                displayName: "Partners Action 4",
                view_type: "kanban",
            },
        ],
    });

    // add element on the search Model
    await editSearch("blip");
    await validateSearch();
    expect(queryAllTexts(".o_facet_value")).toEqual(["blip"]);

    //open record
    await contains(".o_kanban_record").click();
    expect(".o_form_view").toHaveCount(1);
    expect(browser.location.href).toBe(
        "http://example.com/odoo/action-4/2?domain=%5B(%22foo%22%2C%20%22ilike%22%2C%20%22blip%22)%5D"
    );
    expect(router.current).toEqual({
        action: 4,
        actionStack: [
            {
                action: 4,
                displayName: "Partners Action 4",
                domain: '[("foo", "ilike", "blip")]',
                view_type: "kanban",
            },
            {
                action: 4,
                displayName: "Second record",
                domain: '[("foo", "ilike", "blip")]',
                resId: 2,
                view_type: "form",
            },
        ],
        domain: '[("foo", "ilike", "blip")]',
        resId: 2,
    });

    // came back using the browser
    browser.history.back(); // Click on back button
    await animationFrame();

    // The search Model should be restored
    expect(queryAllTexts(".o_facet_value")).toEqual(["blip"]);
    expect(browser.location.href).toBe(
        "http://example.com/odoo/action-4?domain=%5B(%22foo%22%2C%20%22ilike%22%2C%20%22blip%22)%5D"
    );
});

test(`search changes update the URL and browser history`, async () => {
    await mountWithCleanup(WebClient);
    await getService("action").doAction(4);
    expect(browser.location.href).toBe("http://example.com/odoo/action-4");
    expect(browser.history.length).toBe(2);

    await editSearch("blip");
    await validateSearch();
    await animationFrame();

    const filteredUrl = new URL(browser.location.href);
    expect(filteredUrl.searchParams.get("domain")).toInclude("blip");
    expect(browser.history.length).toBe(3, {
        message: "applying a filter creates a restorable history entry",
    });
    expect(queryAllTexts(".o_facet_value")).toEqual(["blip"]);

    await contains(".o_facet_remove").click();
    await animationFrame();
    expect(new URL(browser.location.href).searchParams.has("domain")).toBe(false);
    expect(browser.history.length).toBe(4, {
        message: "removing a filter creates a restorable history entry",
    });
    expect(router.current.actionStack.at(-1)).toEqual({
        action: 4,
        displayName: "Partners Action 4",
        view_type: "kanban",
    });

    browser.history.back();
    await animationFrame();
    expect(queryAllTexts(".o_facet_value")).toEqual(["Shared"], {
        message: "browser history restores the portable domain as a shared filter",
    });
    expect(new URL(browser.location.href).searchParams.get("domain")).toInclude("blip");

    browser.history.forward();
    await animationFrame();
    expect(queryAllTexts(".o_facet_value")).toEqual([]);
    expect(new URL(browser.location.href).searchParams.has("domain")).toBe(false);
});

test(`default filters are present in the initial action URL`, async () => {
    await mountWithCleanup(WebClient);
    await getService("action").doAction(9);

    const url = new URL(browser.location.href);
    expect(url.searchParams.get("domain")).toBe("[(\"foo\", \"=\", \"yop\")]", {
        message: "refreshing the initial URL preserves the default filter",
    });
    expect(queryAllTexts(".o_facet_value")).toEqual(["Yop"]);
    expect(browser.history.length).toBe(2, {
        message: "initial search state is part of the action entry, not a duplicate entry",
    });
});

test(`grouping and list ordering update the URL and restore with browser history`, async () => {
    await mountWithCleanup(WebClient);
    await getService("action").doAction(3);

    await toggleSearchBarMenu();
    await toggleMenuItem("Foo");
    await animationFrame();
    expect(JSON.parse(new URL(browser.location.href).searchParams.get("groupBy"))).toEqual([
        "foo",
    ]);

    await contains(`th.o_column_sortable[data-name="foo"]`).click();
    await animationFrame();
    expect(JSON.parse(new URL(browser.location.href).searchParams.get("orderBy"))).toEqual([
        { name: "foo", asc: true },
    ]);

    browser.history.back();
    await animationFrame();
    expect(new URL(browser.location.href).searchParams.has("orderBy")).toBe(false);
    expect(JSON.parse(new URL(browser.location.href).searchParams.get("groupBy"))).toEqual([
        "foo",
    ]);

    browser.history.forward();
    await animationFrame();
    expect(JSON.parse(new URL(browser.location.href).searchParams.get("orderBy"))).toEqual([
        { name: "foo", asc: true },
    ]);
});

test(`list pagination updates the URL and restores with browser history`, async () => {
    let activeSearchModel;
    patchWithCleanup(SearchModel.prototype, {
        getURLState() {
            activeSearchModel = this;
            return super.getURLState(...arguments);
        },
    });
    await mountWithCleanup(WebClient);
    await getService("action").doAction(10);
    expect(queryAllTexts(".o_data_cell[name=foo]")).toEqual(["yop", "blip"]);
    expect(new URL(browser.location.href).searchParams.has("offset")).toBe(false);

    await contains(".o_pager_next").click();
    await animationFrame();
    expect(new URL(browser.location.href).searchParams.get("offset")).toBe("2");
    expect(queryAllTexts(".o_data_cell[name=foo]")).toEqual(["gnap", "plop"]);

    const historyLength = browser.history.length;
    activeSearchModel.trigger("update");
    await animationFrame();
    expect(new URL(browser.location.href).searchParams.get("offset")).toBe("2", {
        message: "an unrelated search-model refresh does not reset the current page",
    });
    expect(browser.history.length).toBe(historyLength);

    browser.history.back();
    await animationFrame();
    expect(new URL(browser.location.href).searchParams.has("offset")).toBe(false);
    expect(queryAllTexts(".o_data_cell[name=foo]")).toEqual(["yop", "blip"]);

    browser.history.forward();
    await animationFrame();
    expect(new URL(browser.location.href).searchParams.get("offset")).toBe("2");
    expect(queryAllTexts(".o_data_cell[name=foo]")).toEqual(["gnap", "plop"]);

    await editSearch("yop");
    await validateSearch();
    await animationFrame();
    expect(new URL(browser.location.href).searchParams.has("offset")).toBe(false, {
        message: "changing the filter resets the page in the route",
    });
    expect(queryAllTexts(".o_data_cell[name=foo]")).toEqual(["yop"]);
});

test(`portable state from a filtered page does not seed a different action`, async () => {
    await mountWithCleanup(WebClient);
    await openFilteredPagedActionA();

    await getService("action").doAction(3);
    await animationFrame();

    expect(queryAllTexts(".o_facet_value")).toEqual([]);
    expect(queryAllTexts(".o_data_cell[name=foo]")).toEqual(["yop", "blip", "gnap", "plop", "zoup"]);
    const url = new URL(browser.location.href);
    expect(url.pathname.endsWith("/action-3")).toBe(true);
    for (const key of ["domain", "groupBy", "orderBy", "offset"]) {
        expect(url.searchParams.has(key)).toBe(false);
    }
});

test(`portable state from a filtered page does not seed a target-new action`, async () => {
    await mountWithCleanup(WebClient);
    await openFilteredPagedActionA();
    const sourceUrl = browser.location.href;

    await getService("action").doAction({
        type: "ir.actions.act_window",
        name: "Choose a partner",
        res_model: "partner",
        views: [[2, "list"]],
        target: "new",
        limit: 2,
    });
    await animationFrame();

    expect(".modal .o_searchview_facet").toHaveCount(0);
    expect(queryAllTexts(".modal .o_data_cell[name=foo]")).toEqual(["yop", "blip"]);
    expect(browser.location.href).toBe(sourceUrl, {
        message: "the dialog neither consumes nor replaces its opener's URL state",
    });
});

test(`portable state from a filtered page does not seed a list selection dialog`, async () => {
    await mountWithCleanup(WebClient);
    await openFilteredPagedActionA();

    getService("dialog").add(SelectCreateDialog, {
        noCreate: true,
        multiSelect: true,
        resModel: "partner",
        onSelected() {},
    });
    await animationFrame();

    expect(".modal .o_searchview_facet").toHaveCount(0);
    expect(queryAllTexts(".modal .o_data_cell[name=foo]")).toEqual([
        "yop",
        "blip",
        "gnap",
        "plop",
        "zoup",
    ]);
});

test(`a hostile route cannot override the action page size or request an unbounded offset`, async () => {
    redirect("/odoo/action-10?limit=999999999&offset=999999999");

    await mountWebClient();

    expect(queryAllTexts(".o_data_cell[name=foo]")).toEqual(["yop", "blip"]);
    expect(new URL(browser.location.href).searchParams.has("limit")).toBe(false);
    expect(new URL(browser.location.href).searchParams.has("offset")).toBe(false);
});

/**
 * A favorite saved from a graph or a pivot: the search had no group-by of its own, the
 * grouping on screen is the one the view wrote in the context.
 */
function defineReportFavorite(context, isDefault = true) {
    Partner._filters = [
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
    onRpc("partner", "formatted_read_group", ({ kwargs }) => {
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
    const rows = () => queryAllTexts(".o_pivot tbody th");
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
    onRpc("partner", "formatted_read_grouping_sets", ({ kwargs }) => {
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

test(`a URL gives a graph its own settings only`, async () => {
    const viewContext = { graph_mode: "pie", pivot_measures: ["score"], default_name: "Forged" };
    redirect(`/odoo/action-11?viewContext=${encodeURIComponent(JSON.stringify(viewContext))}`);
    onRpc("partner", "formatted_read_group", ({ kwargs }) => {
        expect.step("read");
        expect(kwargs.context.default_name).toBe(undefined);
        expect(kwargs.context.pivot_measures).toBe(undefined);
    });
    await mountWebClient();
    await animationFrame();
    expect.verifySteps(["read"]);
    expect(`.o_graph_button[data-mode="pie"]`).toHaveClass("active");

    await getService("action").loadState(
        router.urlToState(new URL("http://example.com/odoo/action-11?viewContext=not-json"))
    );
    await animationFrame();
    expect.verifySteps(["read"]);
    expect(`.o_graph_button[data-mode="bar"]`).toHaveClass("active");
});
