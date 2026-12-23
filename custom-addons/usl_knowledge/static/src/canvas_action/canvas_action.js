/* global USLCanvasEditor */
import { Component, onMounted, onWillStart, onWillUnmount, useRef, useState } from "@odoo/owl";
import { loadBundle } from "@web/core/assets";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { router } from "@web/core/browser/router";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { session } from "@web/session";
import { Layout } from "@web/search/layout";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";
import { patch } from "@web/core/utils/patch";
import { Thread } from "@mail/core/common/thread_model";

import { RecordDialog } from "../record_dialog/record_dialog";
import { Discussion } from "./discussion";

const MODEL = "usl.knowledge.canvas";
const COMMENT = "usl.knowledge.comment";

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

/** The editor of the canvas on the screen, and the notices about work Odoo no longer takes. */
const open = new Map();
const notices = new Map();

// Not through useService(): changes are still sent after the page is left.
const callOdoo = async (env, method, args, context = {}) => {
    const expired = (value) => open.forEach(({ live }) => live.setExpired(value));
    try {
        const result = await env.services.orm.silent.call(MODEL, method, args, { context: { ...context, usl_knowledge_person: person() } });
        expired(false);
        return result;
    } catch (reason) {
        const error = readable(reason);
        error.expired && expired(true);
        throw error;
    }
};
const callCanvas = (env, canvasId, method, args = [], context) => callOdoo(env, method, [[canvasId], ...args], context);

/** What this person chose on the cards of tasks, for all pages of Odoo. */
const choicesOf = (env) =>
    USLCanvasEditor.choices({
        key: person(),
        lang: user.lang,
        changeTasks: (choices) => callOdoo(env, "change_tasks", [choices]),
        notify: (message, sticky = false) => env.services.notification.add(message, { type: "danger", sticky }),
    });

/** Gives the shared canvas editor its access to Odoo. */
export class CanvasAction extends Component {
    static template = "usl_knowledge.CanvasAction";
    static components = { Discussion, Layout };
    static props = { ...standardActionServiceProps };

    setup() {
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.root = useRef("root");
        this.canvasId = this.props.action.context?.active_id;
        this.state = useState({ discussion: null });
        onWillStart(async () => {
            // Not through call(): Odoo explains a missing or closed canvas itself.
            const info = this.env.services.orm.call(MODEL, "open_info", [[this.canvasId]]);
            [this.info] = await Promise.all([info, loadBundle("usl_knowledge.assets_canvas_editor")]);
            this.env.config.setDisplayName(this.info.name);
        });
        onMounted(() => {
            // From now on the canvas itself tells about its work.
            const key = keyOf(this.canvasId);
            notices.get(key)?.();
            this.editor = USLCanvasEditor.mount(this.root.el, this.host());
            open.set(key, this.editor);
        });
        onWillUnmount(() => {
            const { live } = this.editor;
            const { saved, link } = live.getState();
            open.delete(keyOf(this.canvasId));
            this.editor.unmount();
            if (!saved && !live.refused && link !== "live") {
                this.notification.add(_t("Your changes to “%s” are kept on this device. They are sent as soon as Odoo answers.", this.info.name), { type: "info" });
            }
        });
    }

    call(method, ...args) {
        return callCanvas(this.env, this.canvasId, method, args);
    }

    /** Shows a discussion, until the person closes it or opens another one. */
    discuss({ model, id, name, done }) {
        this.state.discussion?.close();
        const { orm } = this.env.services;
        return new Promise((left) => {
            const close = () => {
                this.state.discussion = null;
                left(model === COMMENT && orm.silent.call(COMMENT, "discard", [[id]]));
            };
            const resolve = () => orm.call(COMMENT, "write", [[id], { done: !done }]).then(close);
            const thread = this.env.services["mail.store"]["mail.thread"].insert({ model, id });
            this.state.discussion = { key: `${model},${id}`, thread, name, done, close, ...(model === COMMENT && { resolve }) };
        });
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
            // The one a notification leads to.
            comment: this.props.action.context?.usl_comment_id || Number(router.current.comment) || null,
            readComments: () => {
                // Asked again when one changed: the open discussion may have a new message.
                this.state.discussion?.thread.fetchNewMessages();
                return this.call("read_comments");
            },
            addComment: ({ name, card, x, y }) => this.call("add_comment", name, card, x, y),
            discuss: (thread) => this.discuss(thread),
            createRecord: ({ title, notes = "", stage = false }) => this.call("create_record", title, notes, stage),
            setField: ({ model, id, field, value }) => this.call("set_field", model, id, field, value),
            choices: choicesOf(this.env),
            searchPeople: (query) => this.call("search_people", query),
            openRecord: ({ model, id, name }) => this.dialog.add(RecordDialog, { resModel: model, resId: id, title: name }),
            notify: (message, type = "danger") => this.notification.add(message, { type }),
        };
    }
}

registry.category("actions").add("usl_knowledge.canvas", CanvasAction);

/** A notification opens the comment on its canvas, not as a form. */
registry.category("actions").add("usl_knowledge.comment", async ({ services: { action, orm } }, { params }) => {
    const wanted = await orm.call(COMMENT, "get_formview_action", [[params.id]]);
    const shown = action.currentController?.action;
    const here = shown?.tag === wanted.tag && shown.context.active_id === wanted.context.active_id;
    return action.doAction(wanted, here ? { stackPosition: "replaceCurrentAction" } : {});
});
patch(Thread.prototype, {
    get openRecordActionRequest() {
        return this.model === COMMENT ? { type: "ir.actions.client", tag: "usl_knowledge.comment", params: { id: this.id } } : super.openRecordActionRequest;
    },
});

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

/** What the editor keeps on this device in these stores (keep.js), read without loading it. */
async function readKept(stores, read) {
    const answer = (request) =>
        new Promise((ok, fail) => {
            request.onsuccess = () => ok(request.result);
            request.onerror = () => fail(request.error);
        });
    if (!(await indexedDB.databases()).some(({ name }) => name === "usl-canvas")) {
        return [];
    }
    const database = await answer(indexedDB.open("usl-canvas"));
    try {
        const kept = database.transaction(stores);
        return (await Promise.all(stores.map((name) => answer(read(kept.objectStore(name)))))).flat();
    } finally {
        database.close();
    }
}
const startingWith = (prefix) => IDBKeyRange.bound(prefix, `${prefix}\uffff`);

/** Sends what was written offline and never sent, wherever the person is in Odoo. */
async function sendUnsent(env, notification) {
    const mine = keyOf("");
    // A browser that refuses IndexedDB keeps nothing: there is nothing to send.
    const rows = await readKept(["changes", "images"], (store) => store.index("canvas").getAll(startingWith(mine))).catch(() => []);
    if (!rows.length) {
        return;
    }
    await loadBundle("usl_knowledge.assets_canvas_editor");
    // Also a canvas of a company that is not ticked now.
    const context = { allowed_company_ids: user.allowedCompanies.map(({ id }) => id) };
    for (const key of new Set(rows.map(({ canvas }) => canvas))) {
        USLCanvasEditor.flush({
            key,
            user: { name: user.name },
            openSession: () => callCanvas(env, Number(key.slice(mine.length)), "open_session", [], context),
            onEnd: (live) => live.getState().saved || tellRefused(notification, live),
        });
    }
}

/** The same for what was chosen on the cards of tasks. */
async function sendChoices(env) {
    const kept = await readKept(["drafts"], (store) => store.getAllKeys(startingWith(`${person()}/tasks/`))).catch(() => []);
    if (kept.length) {
        await loadBundle("usl_knowledge.assets_canvas_editor");
        await choicesOf(env).send();
    }
}

registry.category("services").add("usl_knowledge.unsent", {
    dependencies: ["orm", "notification"],
    start(env, { notification }) {
        env.bus.addEventListener("WEB_CLIENT_READY", () => {
            sendUnsent(env, notification);
            // Again when another page, closed since, may have left something.
            sendChoices(env);
            for (const event of ["online", "focus"]) {
                window.addEventListener(event, () => sendChoices(env));
            }
        }, { once: true });
    },
});
