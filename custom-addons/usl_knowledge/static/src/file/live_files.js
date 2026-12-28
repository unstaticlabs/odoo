/* global USLCanvasEditor */
// What the pages of shared files have in common: who asks Odoo, and what waits on this device.
import { loadBundle } from "@web/core/assets";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { session } from "@web/session";

export const FILES = "usl.knowledge.canvas";
export const loadEditor = () => loadBundle("usl_knowledge.assets_canvas_editor");

function readable(error) {
    const denied = ["odoo.exceptions.AccessError", "odoo.exceptions.MissingError"].includes(error.data?.name);
    const expired = error.data?.name === "odoo.http.session.SessionExpiredException";
    // Without an answer from Odoo, nothing is refused: the editor tries again.
    const refused = Boolean(error.data) && !expired;
    return Object.assign(new Error(error.data ? error.data.message : _t("Odoo does not answer. Try again.")), { denied, expired, refused });
}

/** Who this page is for: another tab may sign in as somebody else meanwhile. */
export const person = () => `${session.db}/${user.userId}`;
/** Names this person's files among what the editor keeps on this device. */
export const keyOf = (id) => `${person()}/${id}`;

/** The editors of the files on the screen, and the notices about work Odoo no longer takes. */
const open = new Map();
const notices = new Map();
/** From now on the page of the file itself tells about its work. Returns what ends that. */
export function opened(key, editor) {
    notices.get(key)?.();
    open.set(key, editor);
    return () => open.get(key) === editor && open.delete(key);
}

// Not through useService(): changes are still sent after the page is left.
export const callModel = async (env, model, method, args, context = {}) => {
    const expired = (value) => open.forEach(({ live }) => live.setExpired(value));
    try {
        const result = await env.services.orm.silent.call(model, method, args, { context: { ...context, usl_knowledge_person: person() } });
        expired(false);
        return result;
    } catch (reason) {
        const error = readable(reason);
        // A refusal comes from Odoo too: the session works.
        (error.expired || error.refused) && expired(error.expired);
        throw error;
    }
};
export const callOdoo = (env, method, args, context) => callModel(env, FILES, method, args, context);
export const callFile = (env, id, method, args = [], context) => callOdoo(env, method, [[id], ...args], context);

/** What this person chose on the cards of tasks, for all pages of Odoo. */
export const choicesOf = (env) =>
    USLCanvasEditor.choices({
        key: person(),
        lang: user.lang,
        changeTasks: (choices) => callOdoo(env, "change_tasks", [choices]),
        notify: (message, sticky = false) => env.services.notification.add(message, { type: "danger", sticky }),
    });

/** One notice a file, gone as soon as the file is opened again. */
export function tellRefused(notification, live) {
    const { key } = live.host;
    if (open.has(key)) {
        return;
    }
    notices.get(key)?.();
    const close = notification.add(_t("You can no longer change a note or a canvas. What you wrote there was not sent."), {
        type: "warning",
        sticky: true,
        onClose: () => notices.get(key) === close && notices.delete(key),
        buttons: [
            { name: _t("Download my changes"), primary: true, onClick: () => live.download(live.kind) },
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
    await loadEditor();
    // Also a file of a company that is not ticked now.
    const context = { allowed_company_ids: user.allowedCompanies.map(({ id }) => id) };
    for (const key of new Set(rows.map(({ canvas }) => canvas))) {
        USLCanvasEditor.flush({
            key,
            user: { name: user.name },
            openSession: () => callFile(env, Number(key.slice(mine.length)), "open_session", [], context),
            onEnd: (live) => live.getState().saved || tellRefused(notification, live),
        });
    }
}

/** The same for what was chosen on the cards of tasks. */
async function sendChoices(env) {
    const kept = await readKept(["drafts"], (store) => store.getAllKeys(startingWith(`${person()}/tasks/`))).catch(() => []);
    if (kept.length) {
        await loadEditor();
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
