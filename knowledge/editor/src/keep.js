// What the server has not confirmed yet, kept on this device. Closing the tab,
// a crash or days offline lose none of it: it is sent the next time the canvas,
// or simply Odoo or Obsidian, is open.
//
// Only IndexedDB: Chrome writes localStorage seconds later, a crash loses it.
// canvas_action.js of the Odoo module reads these stores too.

import { newId } from "./model.js";

const STORES = ["changes", "images"];
let opening;

function database() {
    opening ??= new Promise((answer, fail) => {
        const request = indexedDB.open("usl-canvas", 2);
        request.onupgradeneeded = () => {
            const had = request.result.objectStoreNames;
            for (const name of STORES.filter((store) => !had.contains(store))) {
                request.result.createObjectStore(name, { keyPath: "n", autoIncrement: true }).createIndex("canvas", "canvas");
            }
            request.result.createObjectStore("drafts");
        };
        request.onsuccess = () => {
            // Another version of the page wants the database: let it, and open it again.
            request.result.onversionchange = () => {
                request.result.close();
                opening = null;
            };
            answer(request.result);
        };
        request.onerror = () => fail(request.error);
    });
    opening.catch(() => (opening = null));
    return opening;
}

async function use(names, mode, action, options) {
    const transaction = (await database()).transaction(names, mode, options);
    const done = new Promise((answer, fail) => {
        transaction.oncomplete = answer;
        transaction.onabort = transaction.onerror = () => fail(transaction.error);
    });
    const result = action(...names.map((name) => transaction.objectStore(name)));
    await done;
    return result;
}

/** What waits on this device: the canvases of each person, and `…/tasks` for what they chose on cards (outbox.js). */
export async function waiting() {
    const rows = await use(STORES, "readonly", (...stores) => stores.map((store) => store.getAll()));
    const drafts = await use(["drafts"], "readonly", (store) => store.getAllKeys());
    const choices = drafts.result.flatMap((key) => key.match(/^.*\/\d+\/tasks(?=\/)/) ?? []);
    return [...new Set([...rows.flatMap(({ result }) => result).map(({ canvas }) => canvas), ...choices])];
}

/** A title being typed, or moves Odoo did not receive: closing the tab keeps them. */
export const draft = {
    async get(key) {
        return (await use(["drafts"], "readonly", (drafts) => drafts.get(key)).catch(() => null))?.result || "";
    },
    /** Those whose key begins with `prefix`, as [rest of the key, value]. */
    async all(prefix) {
        const mine = IDBKeyRange.bound(prefix, `${prefix}\uffff`);
        const [keys, values] = await use(["drafts"], "readonly", (drafts) => [drafts.getAllKeys(mine), drafts.getAll(mine)]).catch(() => [{ result: [] }, {}]);
        return keys.result.map((key, index) => [key.slice(prefix.length), values.result[index]]);
    },
    /** Replaces what is kept by what `action` makes of it, with no other tab in between. */
    async change(key, action) {
        await use(["drafts"], "readwrite", (drafts) => {
            const was = drafts.get(key);
            was.onsuccess = () => {
                const value = action(was.result);
                value ? drafts.put(value, key) : drafts.delete(key);
            };
        });
    },
    set(key, value) {
        // When this device keeps nothing, the page still holds it.
        use(["drafts"], "readwrite", (drafts) => (value ? drafts.put(value, key) : drafts.delete(key))).catch(() => {});
    },
};

/**
 * The title of a task being typed. Each open window has its own, and takes over
 * one that a closed tab left. `key` is where it is kept, `letGo` leaves it.
 */
export async function openTitle(canvas, typed) {
    const kept = [["", await draft.get(canvas)], ...(await draft.all(`${canvas}/title/`)).map(([id, text]) => [`/title/${id}`, text])];
    for (const [end, text] of [...kept.filter(([, text]) => text), [`/title/${newId()}`, ""]]) {
        const letGo = await device.claim(canvas, `title${end}`, { now: true });
        if (letGo && text && typed()) {
            // Typed before the device answered: this one waits for the next time.
            letGo();
        } else if (letGo) {
            return { key: canvas + end, text, letGo };
        }
    }
}

export const device = {
    /**
     * What one tab wrote has one page that sends it: two would each write it
     * again on a new history, and one would replace the other. Gives a function
     * that lets it go, as closing the page does; null when `now` and another
     * page has it.
     */
    claim(canvas, tab, { now, signal } = {}) {
        const locks = globalThis.navigator?.locks;
        if (!locks) {
            return Promise.resolve(() => {});
        }
        return new Promise((answer, fail) => {
            const options = now ? { ifAvailable: true } : { signal };
            locks.request(`usl-canvas/${canvas}/${tab}`, options, (lock) => lock ? new Promise((release) => answer(release)) : answer(null)).catch(fail);
        });
    },
    async read(canvas) {
        const [changes, images] = await use(STORES, "readonly", (...stores) => stores.map((store) => store.index("canvas").getAll(canvas)));
        return { changes: changes.result, images: images.result };
    },
    /** A row with its number `n` replaces that one. `safe` waits for the disk itself, not only for the browser. */
    async put(store, row, safe) {
        const request = await use([store], "readwrite", (rows) => rows.put(row), { durability: safe ? "strict" : "relaxed" });
        return request.result;
    },
    async remove(store, ids) {
        await use([store], "readwrite", (rows) => ids.forEach((id) => rows.delete(id)));
    },
};
