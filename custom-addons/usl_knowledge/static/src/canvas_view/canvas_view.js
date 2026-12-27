/* global USLCanvasEditor */
// The "Canvas" view of projects and tasks, next to Kanban and List. The search bar
// and its filters are Odoo's own; the map is drawn by the shared canvas editor.
import { Component, onMounted, onWillStart, onWillUnmount, onWillUpdateProps, useRef } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { router } from "@web/core/browser/router";
import { loadBundle } from "@web/core/assets";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { ProjectTaskModelMixin } from "@project/views/project_task_model_mixin";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { CogMenu } from "@web/search/cog_menu/cog_menu";
import { Layout } from "@web/search/layout";
import { SearchBar } from "@web/search/search_bar/search_bar";
import { useSearchBarToggler } from "@web/search/search_bar/search_bar_toggler";
import { standardViewProps } from "@web/views/standard_view_props";

import { callModel, choicesOf, person } from "../file/live_files";
import { useOpenPage } from "../file/file_action";
import { RecordDialog } from "../record_dialog/record_dialog";
import { MAP, PlanSheet } from "./plan_sheet";

/** The project to arrive on, told once to the map of all projects. */
const ARRIVAL = "usl_canvas_view/arrive";
/** What the columns of a project may be. */
const LENSES = ["stage_id", "milestone_id"];
/** Which tasks a view of Odoo shows: sub-tasks only where they are asked for. */
const TaskSearch = ProjectTaskModelMixin(class {});

export class CanvasViewController extends Component {
    static template = "usl_knowledge.CanvasView";
    static components = { Layout, SearchBar, CogMenu, PlanSheet };
    static props = { ...standardViewProps };

    setup() {
        // Not through useService(): a canvas being made still gets its tasks after the page is left.
        this.orm = this.env.services.orm;
        this.dialog = useService("dialog");
        this.action = useService("action");
        this.notification = useService("notification");
        this.searchBarToggler = useSearchBarToggler();
        this.root = useRef("root");
        const openFile = useOpenPage();
        onWillStart(async () => {
            const { projectId } = this;
            const [plan] = await Promise.all([projectId && this.orm.call(MAP, "open_plan", [projectId]), loadBundle("usl_knowledge.assets_canvas_editor")]);
            if (plan?.live) {
                this.map = {};
                this.plan = {
                    projectId, plan, openFile, handle: this.map, comment: this.props.context.usl_comment_id || Number(router.current.comment) || undefined, up: () => this.openAllProjects(projectId),
                    tasks: { groupBy: () => this.groupBy(), load: (groupBy) => callModel(this.env, MAP, "plan_tasks", [projectId, this.searched(), groupBy, this.order()], this.props.context) },
                };
            }
        });
        onMounted(() => {
            this.map ??= USLCanvasEditor.mountMap(this.root.el, this.host());
        });
        onWillUpdateProps((next) => {
            const searched = ({ domain, groupBy, context }) => JSON.stringify([domain, groupBy, context.active_id]);
            if (searched(next) !== searched(this.props)) {
                // Once Odoo has the new search as the props of this view.
                browser.setTimeout(() => this.map?.refresh?.());
            }
        });
        onWillUnmount(() => this.plan || this.map?.unmount());
    }

    get projectId() {
        const { context, resModel } = this.props;
        return (resModel === "project.task" && context.default_project_id) || false;
    }

    groupBy() {
        const { groupBy, context } = this.props;
        // As the Kanban of the same menu groups them when nothing is chosen.
        const usual = context.my_tasks ? "personal_stage_type_id" : this.projectId ? "stage_id" : "project_id";
        return groupBy[0] || usual;
    }

    searched() {
        const { domain, resModel } = this.props;
        return resModel === "project.task" ? Object.assign(new TaskSearch(), { env: this.env })._processSearchDomain(domain) : domain;
    }

    order() {
        return (this.props.orderBy || []).map(({ name, asc }) => `${name} ${asc === false ? "desc" : "asc"}`).join(", ");
    }

    async openAllProjects(projectId) {
        const staged = await user.hasGroup("project.group_project_stages");
        const name = staged ? "open_view_project_all_group_stage" : "open_view_project_all";
        browser.sessionStorage.setItem(ARRIVAL, projectId);
        const action = await this.action.loadAction(`project.${name}`);
        // On a phone, Odoo opens this one whatever `viewType` says.
        await this.action.doAction({ ...action, mobile_view_mode: "canvas" }, { viewType: "canvas", clearBreadcrumbs: true });
    }

    openCanvas(id) {
        return this.action.doActionButton({ type: "object", name: "action_open", resModel: "usl.knowledge.canvas", resId: id });
    }

    host() {
        const { resModel, context } = this.props;
        const { actionId, config } = this.env;
        const place = `usl_canvas_view/${person()}/${resModel}/${config.actionId || actionId || ""}/${this.projectId || ""}`;
        const root = this.projectId || resModel === "project.project" ? _t("All projects") : this.env.config.getDisplayName();
        // The context too: an archived project shows its archived tasks.
        const call = (method, ...args) => this.orm.silent.call(MAP, method, args, { context: this.props.context });
        const arrival = resModel === "project.project" && Number(browser.sessionStorage.getItem(ARRIVAL));
        browser.sessionStorage.removeItem(ARRIVAL);
        return {
            lang: user.lang,
            model: resModel,
            root,
            choices: choicesOf(this.env),
            // The columns and the project named in the address, on the map of all projects.
            shown: resModel === "project.project" && {
                columns: LENSES.find((name) => name === router.current.columns),
                project: arrival || Number(router.current.project) || undefined,
            },
            show: ({ columns, project }) =>
                resModel === "project.project" && router.replaceState({ columns: columns === LENSES[0] ? undefined : columns, project: project || undefined }, { sync: true }),
            groupBy: () => this.groupBy(),
            loadScene: (groupBy) => call("scene", resModel, this.searched(), groupBy, this.order(), this.projectId),
            loadCards: (zones, groupBy) => call("cards", resModel, this.searched(), groupBy, zones),
            up: this.projectId ? (id) => this.openAllProjects(id) : null,
            openRecord: (id, title) => new Promise((onClose) => this.dialog.add(RecordDialog, { resModel: "project.task", resId: id, title }, { onClose })),
            openBoard: (id) => this.openCanvas(id),
            place: {
                get: () => JSON.parse(browser.sessionStorage.getItem(place) || "null"),
                set: (value) => browser.sessionStorage.setItem(place, JSON.stringify(value)),
            },
            notify: (message, type = "danger") => this.notification.add(message, { type }),
        };
    }
}

const views = registry.category("views");

export const canvasView = {
    type: "canvas",
    searchMenuTypes: ["filter", "groupBy", "favorite"],
    Controller: CanvasViewController,
    props: (genericProps) => genericProps,
};
views.add("canvas", canvasView);
// Projects have no grouping of their own here: each shows its stages or milestones.
views.add("usl_project_canvas", { ...canvasView, searchMenuTypes: ["filter", "favorite"] });
