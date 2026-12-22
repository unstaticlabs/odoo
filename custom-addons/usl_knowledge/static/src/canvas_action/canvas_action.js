/* global USLCanvasEditor */
import { Component, onMounted, onWillStart, onWillUnmount, useRef } from "@odoo/owl";
import { loadBundle } from "@web/core/assets";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { Layout } from "@web/search/layout";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

const MODEL = "usl.knowledge.canvas";

function readable(error) {
    const denied = ["odoo.exceptions.AccessError", "odoo.exceptions.MissingError"].includes(error.data?.name);
    const expired = error.data?.name === "odoo.http.session.SessionExpiredException";
    return Object.assign(new Error(error.data?.message || error.message), { denied, expired });
}

/** Gives the shared canvas editor its access to Odoo. */
export class CanvasAction extends Component {
    static template = "usl_knowledge.CanvasAction";
    static components = { Layout };
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.root = useRef("root");
        this.canvasId = this.props.action.context?.active_id;
        onWillStart(async () => {
            // Not through call(): Odoo explains a missing or closed canvas itself.
            const info = this.orm.call(MODEL, "open_info", [[this.canvasId]]);
            [this.info] = await Promise.all([info, loadBundle("usl_knowledge.assets_canvas_editor")]);
            this.env.config.setDisplayName(this.info.name);
        });
        onMounted(() => {
            this.editor = USLCanvasEditor.mount(this.root.el, this.host());
        });
        onWillUnmount(() => this.editor?.unmount());
    }

    async call(method, ...args) {
        try {
            const result = await this.orm.silent.call(MODEL, method, [[this.canvasId], ...args]);
            this.editor?.live.setExpired(false);
            return result;
        } catch (error) {
            const failure = readable(error);
            failure.expired && this.editor?.live.setExpired(true);
            throw failure;
        }
    }

    host() {
        return {
            lang: user.lang,
            user: this.info.user,
            project: this.info.project,
            openSession: () => this.call("open_session"),
            // In a new tab: this one holds the changes not sent yet.
            signIn: () => window.open(`/web/login?${new URLSearchParams({ redirect: window.location.pathname })}`, "_blank"),
            readStages: async () => this.info.stages,
            readRecords: (refs, complete) => this.call("read_records", refs, complete),
            previewLink: (url) => this.call("preview_link", url),
            searchRecords: (query) => this.call("search_records", query),
            createRecord: ({ title, notes = "", stage = false }) => this.call("create_record", title, notes, stage),
            setField: ({ model, id, field, value }) => this.call("set_field", model, id, field, value),
            openRecord: ({ model, id }) =>
                this.action.doAction({ type: "ir.actions.act_window", res_model: model, res_id: id, views: [[false, "form"]], target: "new" }),
            notify: (message, type = "danger") => this.notification.add(message, { type }),
        };
    }
}

registry.category("actions").add("usl_knowledge.canvas", CanvasAction);
