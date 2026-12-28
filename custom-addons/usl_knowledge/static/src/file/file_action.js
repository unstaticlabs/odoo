import { Component, onWillStart } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { router } from "@web/core/browser/router";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { omit } from "@web/core/utils/objects";
import { patch } from "@web/core/utils/patch";
import { ControlPanel } from "@web/search/control_panel/control_panel";
import { Layout } from "@web/search/layout";
import { session } from "@web/session";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";
import { Thread } from "@mail/core/common/thread_model";

import { COMMENT } from "./discussion";
import { FileSheet, pageOf } from "./file_sheet";
import { FILES } from "./live_files";

/** The files that an address names: "3-1-2". */
export const idsOf = (notes) => String(notes || "").split("-").map(Number).filter(Boolean);

/** The files that were open in a list: { stack, note }. An earlier version left the stack alone in the history. */
export const openIn = (globalState) => {
    const kept = globalState?.usl_notes;
    return Array.isArray(kept) ? { stack: kept } : kept;
};

/** Opens a file on its page, with the way back in the breadcrumbs. */
export function useOpenPage() {
    const action = useService("action");
    return ({ id, kind }, { newTab, heading, isNew } = {}) =>
        newTab
            ? browser.open(pageOf({ id, kind }, heading), "_blank")
            : action.doAction(`usl_knowledge.action_${kind}`, { additionalContext: { active_id: id, usl_heading: heading, usl_is_new: isNew } });
}

/** The buttons of the views lead from the page of a file to its list. */
class FileControlPanel extends ControlPanel {
    switchView(type, newWindow) {
        return this.env.config.showInList(type, newWindow);
    }
}

/** The last list that a page was opened from, with its domain, its context and its search. */
let listBelow = null;

/** Where that list is kept for a reload: Odoo then knows its address only. */
const placeOf = (trail) => `usl_knowledge.list${trail.map(({ action, active_id }) => `/${active_id || ""}/${action}`).join("")}`;

/** The page of one note or canvas. */
export class FileAction extends Component {
    static template = "usl_knowledge.FileAction";
    static components = { FileSheet, Layout };
    static props = { ...standardActionServiceProps };

    setup() {
        const { active_id: id, parent_action_id, usl_comment_id: comment, usl_heading: heading, usl_is_new: isNew } = this.props.action.context || {};
        const openPage = useOpenPage();
        const { config, services } = this.env;
        this.action = services.action;
        this.sheet = {
            id,
            heading: heading || router.current.heading || undefined,
            isNew: Boolean(isNew),
            comment: comment || Number(router.current.comment) || undefined,
            openFile: openPage,
            onChange: ({ name }) => config.setDisplayName(name),
            onGone: () => config.historyBack(),
        };
        // This page is not the current one yet: it is the one below.
        const below = this.action.currentController;
        if (below?.action.res_model === FILES && below.views) {
            listBelow = below;
            const { _originalAction, context, domain, globalState } = below.action;
            const kept = { _originalAction, domain, context: omit(context, ...Object.keys(user.context)), globalState: { searchModel: globalState?.searchModel } };
            browser.sessionStorage.setItem(placeOf(below.state.actionStack), JSON.stringify(kept));
        }
        // The way back stays in the address, for a reload and for the next page: the files that are open
        // in the list, and whether the tab of a project opened its only file at once.
        const { notes, note, tab = parent_action_id && 1 } = router.current;
        this.props.updateActionState?.({ notes, note, tab: tab || undefined });
        onWillStart(async () => {
            // Not through FileSheet: Odoo explains a missing or closed file itself.
            [this.sheet.info, this.list] = await Promise.all([
                services.orm.call(FILES, "open_info", [[id]]),
                this.action.loadAction("usl_knowledge.action_canvases"),
            ]);
            if (this.sheet.info.plan) {
                // The plan of a project is its Canvas view. This page never shows.
                await services.action.doAction(await services.orm.call(FILES, "action_open", [[id]]));
                return new Promise(() => {});
            }
            config.setDisplayName(this.sheet.info.name);
            Object.assign(config, { ControlPanel: FileControlPanel, viewSwitcherEntries: this.views, showInList: this.showInList.bind(this) });
        });
    }

    get views() {
        const views = this.list.views.map(([, type]) => ({ type, ...session.view_info[type] })).filter(({ type, multi_record }) => multi_record && type !== "search");
        // On a phone, one button shows the current view. This page is none of them.
        return views.map(({ type, icon, display_name: name }, at) => ({ type, icon, name, active: this.env.isSmall && !at }));
    }

    /** Shows the list in this view, with the files that are open in it and those of the pages that lead here. */
    async showInList(type, newWindow) {
        const { actionStack, notes, tab } = router.current;
        const first = actionStack.findLastIndex(({ action }) => !["note", "canvas"].includes(action)) + 1;
        const pages = actionStack.slice(first).map(({ active_id }) => active_id);
        const below = actionStack[first - 1]?.action === this.list.path && actionStack[first - 1];
        const crumb = below && this.env.config.breadcrumbs[first - 1];
        const known = crumb && crumb.jsId === listBelow?.jsId && listBelow.action;
        const isCards = !["usl_folders", "usl_columns"].includes(type);
        if (known && isCards && !newWindow && type === below.view_type) {
            return crumb.onSelected();
        }
        const list = known || (below ? this.keptList(actionStack.slice(0, first)) : tab && await this.projectList(pages[0])) || this.list;
        const { _originalAction, context, domain } = list;
        const { stack } = openIn(list.globalState) || { stack: idsOf(notes) };
        const globalState = { ...list.globalState, usl_notes: { stack: isCards ? stack : [...new Set([...stack, ...pages])], note: this.sheet.id } };
        return this.action.doAction(
            { ...JSON.parse(_originalAction), context, domain, help: this.list.help },
            {
                index: below ? first - 1 : first,
                newWindow,
                props: { globalState },
                // The next view gets it from there.
                onActionReady: (action) => Object.assign(action, { globalState }),
                viewType: type,
            }
        );
    }

    keptList(trail) {
        return JSON.parse(browser.sessionStorage.getItem(placeOf(trail)));
    }

    /** The files of the project of this file. */
    async projectList(only) {
        const [{ project_id: [id] }] = await this.env.services.orm.read(FILES, [only], ["project_id"]);
        return {
            ...this.list,
            context: { ...this.props.action.context, active_id: id, active_model: "project.project", default_project_id: id },
            domain: [...this.list.domain, ["project_id", "=", id]],
        };
    }
}

registry.category("actions").add("usl_knowledge.canvas", FileAction).add("usl_knowledge.note", FileAction);

/** A notification opens the comment on its canvas, not as a form. */
registry.category("actions").add("usl_knowledge.comment", async ({ services: { action, orm } }, { params }) => {
    const wanted = await orm.call(COMMENT, "get_formview_action", [[params.id]]);
    const { action: shown, view } = action.currentController || {};
    const isPage = wanted.tag || view?.type === "canvas";
    const here = isPage && shown?.tag === wanted.tag && shown.context.active_id === wanted.context.active_id;
    return action.doAction(wanted, here ? { stackPosition: "replaceCurrentAction" } : {});
});
patch(Thread.prototype, {
    get openRecordActionRequest() {
        return this.model === COMMENT ? { type: "ir.actions.client", tag: "usl_knowledge.comment", params: { id: this.id } } : super.openRecordActionRequest;
    },
});
