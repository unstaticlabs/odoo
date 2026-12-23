/* global USLCanvasEditor */
import { Component, onMounted, onWillStart, onWillUnmount, useRef } from "@odoo/owl";
import { loadBundle } from "@web/core/assets";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { session } from "@web/session";
import { Layout } from "@web/search/layout";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

import { RecordDialog } from "../record_dialog/record_dialog";

const MODEL = "usl.knowledge.canvas";

function readable(error) {
    const denied = ["odoo.exceptions.AccessError", "odoo.exceptions.MissingError"].includes(error.data?.name);
    const expired = error.data?.name === "odoo.http.session.SessionExpiredException";
    // Without an answer from Odoo, nothing is refused: the editor tries again.
    const refused = Boolean(error.data) && !expired;
    return Object.assign(new Error(error.data?.message || error.message), { denied, expired, refused });
}

/** Who this page is for: another tab may sign in as somebody else meanwhile. */
const person = () => `${session.db}/${user.userId}`;
/** Names this person's canvases among what the editor keeps on this device. */
const keyOf = (canvasId) => `${person()}/${canvasId}`;

// Not through useService(): changes are still sent after the page is left.
const callCanvas = async (env, canvasId, method, args = [], context = {}) => {
    try {
        return await env.services.orm.silent.call(MODEL, method, [[canvasId], ...args], { context: { ...context, usl_knowledge_person: person() } });
    } catch (error) {
        throw readable(error);
    }
};

/** The canvas on the screen, and the notices about work Odoo no longer takes. */
const open = new Set();
const notices = new Map();

/** Gives the shared canvas editor its access to Odoo. */
export class CanvasAction extends Component {
    static template = "usl_knowledge.CanvasAction";
    static components = { Layout };
    static props = { ...standardActionServiceProps };

    setup() {
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.root = useRef("root");
        this.canvasId = this.props.action.context?.active_id;
        onWillStart(async () => {
            // Not through call(): Odoo explains a missing or closed canvas itself.
            const info = this.env.services.orm.call(MODEL, "open_info", [[this.canvasId]]);
            [this.info] = await Promise.all([info, loadBundle("usl_knowledge.assets_canvas_editor")]);
            this.env.config.setDisplayName(this.info.name);
        });
        onMounted(() => {
            // From now on the canvas itself tells about its work.
            const key = keyOf(this.canvasId);
            open.add(key);
            notices.get(key)?.();
            this.editor = USLCanvasEditor.mount(this.root.el, this.host());
        });
        onWillUnmount(() => {
            const { live } = this.editor;
            const { saved, link } = live.getState();
            open.delete(keyOf(this.canvasId));
            this.editor.unmount();
            this.left = true;
            if (!saved && !live.refused && link !== "live") {
                this.notification.add(_t("Your changes to “%s” are kept on this device. They are sent as soon as Odoo answers.", this.info.name), { type: "info" });
            }
        });
    }

    async call(method, ...args) {
        try {
            const result = await callCanvas(this.env, this.canvasId, method, args);
            this.left || this.editor?.live.setExpired(false);
            return result;
        } catch (error) {
            error.expired && !this.left && this.editor?.live.setExpired(true);
            throw error;
        }
    }

    host() {
        return {
            key: keyOf(this.canvasId),
            lang: user.lang,
            user: this.info.user,
            project: this.info.project,
            openSession: () => this.call("open_session"),
            onEnd: (live) => live.getState().saved || tellRefused(this.notification, live),
            // In a new tab: this one holds the changes not sent yet.
            signIn: () => window.open(`/web/login?${new URLSearchParams({ redirect: window.location.pathname })}`, "_blank"),
            readStages: async () => this.info.stages,
            readRecords: (refs, complete) => this.call("read_records", refs, complete),
            previewLink: (url) => this.call("preview_link", url),
            searchRecords: (query) => this.call("search_records", query),
            createRecord: ({ title, notes = "", stage = false }) => this.call("create_record", title, notes, stage),
            setField: ({ model, id, field, value }) => this.call("set_field", model, id, field, value),
            openRecord: ({ model, id, name }) => this.dialog.add(RecordDialog, { resModel: model, resId: id, title: name }),
            notify: (message, type = "danger") => this.notification.add(message, { type }),
        };
    }
}

registry.category("actions").add("usl_knowledge.canvas", CanvasAction);

/** One notice a canvas, gone as soon as the canvas is opened again. */
function tellRefused(notification, live) {
    const { key } = live.host;
    if (open.has(key)) {
        return;
    }
    notices.get(key)?.();
    const close = notification.add(_t("You can no longer change a canvas. What you wrote there was not sent."), {
        type: "warning",
        sticky: true,
        onClose: () => notices.get(key) === close && notices.delete(key),
        buttons: [
            { name: _t("Download my changes"), primary: true, onClick: () => live.download("canvas") },
            { name: _t("Delete them"), onClick: () => live.forgetWaiting().then(close) },
        ],
    });
    notices.set(key, close);
}

/** The canvases with changes still on this device, read without loading the editor (keep.js). */
async function unsentKeys(prefix) {
    const answer = (request) =>
        new Promise((ok, fail) => {
            request.onsuccess = () => ok(request.result);
            request.onerror = () => fail(request.error);
        });
    if (!(await indexedDB.databases()).some(({ name }) => name === "usl-canvas")) {
        return [];
    }
    const database = await answer(indexedDB.open("usl-canvas"));
    const stores = ["changes", "images"];
    const kept = database.transaction(stores);
    const mine = IDBKeyRange.bound(prefix, `${prefix}\uffff`);
    const rows = await Promise.all(stores.map((name) => answer(kept.objectStore(name).index("canvas").getAll(mine))));
    database.close();
    return [...new Set(rows.flat().map(({ canvas }) => canvas))];
}

/** Sends what was written offline and never sent, wherever the person is in Odoo. */
async function sendUnsent(env, notification) {
    const mine = keyOf("");
    // A browser that refuses IndexedDB keeps nothing: there is nothing to send.
    const kept = await unsentKeys(mine).catch(() => []);
    if (!kept.length) {
        return;
    }
    await loadBundle("usl_knowledge.assets_canvas_editor");
    // Also a canvas of a company that is not ticked now.
    const context = { allowed_company_ids: user.allowedCompanies.map(({ id }) => id) };
    for (const key of kept) {
        USLCanvasEditor.flush({
            key,
            user: { name: user.name },
            openSession: () => callCanvas(env, Number(key.slice(mine.length)), "open_session", [], context),
            onEnd: (live) => live.getState().saved || tellRefused(notification, live),
        });
    }
}

registry.category("services").add("usl_knowledge.unsent", {
    dependencies: ["orm", "notification"],
    start(env, { notification }) {
        env.bus.addEventListener("WEB_CLIENT_READY", () => sendUnsent(env, notification), { once: true });
    },
});
