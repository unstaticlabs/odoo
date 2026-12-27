import { Component, onWillStart } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { router } from "@web/core/browser/router";
import { registry } from "@web/core/registry";
import { patch } from "@web/core/utils/patch";
import { useService } from "@web/core/utils/hooks";
import { Layout } from "@web/search/layout";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";
import { Thread } from "@mail/core/common/thread_model";

import { COMMENT } from "./discussion";
import { FileSheet, pageOf } from "./file_sheet";
import { FILES } from "./live_files";

/** Opens a file on its page, with the way back in the breadcrumbs. */
export function useOpenPage() {
    const action = useService("action");
    return ({ id, kind }, { newTab, heading, isNew } = {}) =>
        newTab
            ? browser.open(pageOf({ id, kind }, heading), "_blank")
            : action.doAction(`usl_knowledge.action_${kind}`, { additionalContext: { active_id: id, usl_heading: heading, usl_is_new: isNew } });
}

/** The page of one note or canvas. */
export class FileAction extends Component {
    static template = "usl_knowledge.FileAction";
    static components = { FileSheet, Layout };
    static props = { ...standardActionServiceProps };

    setup() {
        const { active_id: id, usl_comment_id: comment, usl_heading: heading, usl_is_new: isNew } = this.props.action.context || {};
        const openPage = useOpenPage();
        const { config, services } = this.env;
        this.sheet = {
            id,
            heading: heading || router.current.heading || undefined,
            isNew: Boolean(isNew),
            comment: comment || Number(router.current.comment) || undefined,
            openFile: openPage,
            onChange: ({ name }) => config.setDisplayName(name),
            onGone: () => config.historyBack(),
        };
        onWillStart(async () => {
            // Not through FileSheet: Odoo explains a missing or closed file itself.
            this.sheet.info = await services.orm.call(FILES, "open_info", [[id]]);
            if (this.sheet.info.plan) {
                // The plan of a project is its Canvas view. This page never shows.
                await services.action.doAction(await services.orm.call(FILES, "action_open", [[id]]));
                return new Promise(() => {});
            }
            config.setDisplayName(this.sheet.info.name);
        });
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
