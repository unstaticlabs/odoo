// One shared file: the document, who is here, and the connection. A canvas
// (live.js) and a note (note.js) say what is in the document.
import * as decoding from "lib0/decoding";
import * as encoding from "lib0/encoding";
import { Awareness, applyAwarenessUpdate, encodeAwarenessUpdate, removeAwarenessStates } from "y-protocols/awareness";
import { readSyncMessage, writeSyncStep1, writeUpdate } from "y-protocols/sync";
import * as Y from "yjs";

import { device } from "./keep.js";
import { imageName, newId } from "./model.js";

const SYNC = 0;
const AWARENESS = 1;
const JSON_MESSAGE = 100;
export const LOCAL = "local";
// Not an edit of this person now: changes read back from the device.
export const KEPT = "kept";
const IMAGE_LIMIT = 20 * 1024 * 1024;
const within = (promise, ms) => Promise.race([promise, new Promise((_, fail) => setTimeout(() => fail(new Error("timeout")), ms))]);

/**
 * Every change stays in `pending`, and on this device, until the server says it
 * is on its disk. `host.key` names this person and this file on the device.
 */
export class Live {
    /** How long the server may stay silent before the connection counts as dead. */
    static patience = 15000;
    /** How long to wait for what this device kept before connecting without it. */
    static reading = 3000;
    /** Those of this page, also the ones left that still send. */
    static all = new Set();

    constructor(host, { pending, images, claims } = {}) {
        this.host = host;
        this.keep = host.keep || device;
        this.pending = pending || [];
        this.images = images || new Map();
        // The same person may write in two tabs of a browser: what each wrote is
        // sent by one page, and by another one when that page is gone.
        this.tab = newId();
        this.turn = 0;
        this.claims = claims || [];
        this.ending = new AbortController();
        this.sent = 0;
        this.doc = new Y.Doc();
        this.awareness = new Awareness(this.doc);
        this.listeners = new Set();
        this.recordListeners = new Set();
        this.imageListeners = new Set();
        this.state = {
            link: "connecting", saved: true, kept: true, canWrite: false, problem: null, ready: false, expired: false,
            // How many times the server sent the whole document.
            visits: 0,
        };
        this.retry = 0;
        this.closed = false;
        this.awareness.on("update", ({ added, updated, removed }, origin) => {
            if (origin !== this) {
                this._sendAwareness([...added, ...updated, ...removed]);
            }
        });
        this.awareness.setLocalState({ user: host.user });
        this._online = () => this._connect();
        // Back on this page: the session or the access may be back too.
        ["online", "focus"].forEach((event) => window.addEventListener(event, this._online));
        // Only while something is neither on the server nor on this device yet.
        this._leaving = (event) => this._held().some(({ loose }) => loose) && event.preventDefault();
        window.addEventListener("beforeunload", this._leaving);
        // The person comes back to a page that was still sending: they see it now.
        [...Live.all].forEach((other) => other.host.key === host.key && other._hurry());
        Live.all.add(this);
        this._start(!pending);
    }

    // -- never lose a change ------------------------------------------------

    async _start(read) {
        this._claim(this.tab).catch(() => {});
        const found = read && this.host.key ? this._find() : Promise.resolve();
        const settled = found.catch(() => {}).then(() => {
            this.settled = true;
            this._tell();
        });
        // What the page before this one was still keeping.
        Promise.all(this._held().map(({ row }) => row)).then(() => this._tell());
        // A slow device does not hold the page back: what it kept joins later.
        await within(settled, this.constructor.reading).catch(() => {});
        this.closed || this._connect();
    }

    async _claim(tab, now) {
        const release = await this.keep.claim(this.host.key, tab, { now, signal: this.ending.signal });
        release && (this.closed ? release() : this.claims.push(release));
        return Boolean(release) && !this.closed;
    }

    /** What earlier visits left on this device. */
    async _find() {
        const left = async () => {
            const { changes, images } = await this.keep.read(this.host.key);
            return [...new Set([...changes, ...images].map(({ tab }) => tab))];
        };
        const [mine, others] = [new Set(), []];
        for (const tab of (await left()).filter((one) => one !== this.tab)) {
            (await this._claim(tab, true)) ? mine.add(tab) : others.push(tab);
        }
        for (const tab of others) {
            // Its page is still open. When it stops, what it did not send comes here.
            this._claim(tab).then((got) => got && this._adopt(new Set([tab]))).catch(() => {});
        }
        mine.size && (await this._adopt(mine));
    }

    async _adopt(tabs) {
        // Read again: the page that had them may have sent them just before.
        const kept = await this.keep.read(this.host.key);
        const [changes, images] = [kept.changes, kept.images].map((rows) => rows.filter(({ tab }) => tabs.has(tab)));
        // One that the device refused at first came in late.
        changes.sort((a, b) => a.turn - b.turn);
        if (this.closed) {
            return;
        }
        this.pending.unshift(...changes.map((change) => ({ ...change, row: change.n, stored: true })));
        this.images = new Map([...images.map((image) => [image.path, { ...image, row: image.n }]), ...this.images]);
        // Found after the connection began: begin again, with it.
        changes.length + images.length && this._dropped(this.socket);
    }

    /** All that the server has not confirmed; `loose` while this device does not have it either. */
    _held() {
        return [...this.pending, ...this.images.values()];
    }

    /**
     * Whether everything is on the server, and if not, whether all of it is on
     * this device. Ends a page that was left with changes.
     */
    _tell() {
        const held = this._held();
        const [saved, kept] = [!held.length, !held.some(({ loose }) => loose)];
        if (saved !== this.state.saved || kept !== this.state.kept) {
            this._set({ saved, kept });
        }
        (saved || this.refused) && this.left && this.settled && this.end();
    }

    /** Odoo no longer takes what this person writes here. */
    get refused() {
        const { link, canWrite } = this.state;
        return link === "denied" || (link === "live" && !canWrite);
    }

    _hold(change) {
        // What this device refused goes first: the new change builds on it.
        this._storeAgain(1);
        this.pending.push(change);
        this._store("changes", change);
        this._tell();
        if (this.answered) {
            this._write([change], (encoder) => writeUpdate(encoder, change.update));
        }
    }

    _store(store, item) {
        const { canvas, epoch, tab, turn, update, replaces, nodes, edges, path, file, node } = item;
        item.loose = true;
        item.refused = false;
        if (!canvas) {
            return;
        }
        const offline = this.state.link !== "live";
        // Ask the browser not to clean this up when it runs short of space.
        offline && globalThis.navigator?.storage?.persist?.().catch(() => {});
        const row = store === "images" ? { canvas, tab, path, file, node } : { canvas, epoch, tab, turn, update, replaces, nodes, edges };
        item.row = Promise.resolve(item.row)
            .then((known) => known ?? this.keep.put(store, { ...row, kind: this.kind }, offline))
            .catch(() => undefined)
            .then((number) => {
                item.loose = item.refused = number === undefined;
                // It takes things again.
                item.loose || this._storeAgain();
                this._tell();
                return number;
            });
    }

    /** Try again what this device refused, not what it is still writing. */
    _storeAgain(count) {
        const refused = this._held().filter((item) => item.refused);
        refused.slice(0, count).forEach((item) => this._store(item.path ? "images" : "changes", item));
    }

    async _forget(store, held) {
        const rows = (await Promise.all(held.map(({ row }) => row))).filter((row) => row !== undefined);
        rows.length && (await this.keep.remove(store, rows).catch(() => {}));
    }

    /** Send changes in one message. */
    _write(changes, write) {
        const encoder = encoding.createEncoder();
        encoding.writeVarUint(encoder, SYNC);
        write(encoder);
        this._send(encoding.toUint8Array(encoder));
        this._sentWith(changes);
    }

    /** The message just sent holds these: the server says how many it has on its disk. */
    _sentWith(changes) {
        this.sent++;
        changes.forEach((change) => (change.at = this.sent));
        this.allowed && this._expectAnswer();
    }

    /** The server has the first `count` messages of this connection on its disk. */
    _confirmed(count) {
        const done = this.pending.filter(({ at }) => at <= count);
        if (done.length) {
            this.pending = this.pending.filter(({ at }) => !(at <= count));
            this._forget("changes", done);
        }
        this._tell();
    }

    download(name) {
        this.waitingFiles(name).forEach(([path, file], index) => {
            const link = document.createElement("a");
            link.href = URL.createObjectURL(new Blob([file]));
            link.download = path;
            // One after the other: a browser drops downloads started at once.
            setTimeout(() => link.click(), 300 * index);
            setTimeout(() => URL.revokeObjectURL(link.href), 60000 + 300 * index);
        });
    }

    /** The person has the file, or does not want these changes. */
    forgetWaiting() {
        return Promise.all([this._forget("changes", this.pending), this._forget("images", [...this.images.values()])]);
    }

    // -- store read by the page ---------------------------------------------

    subscribe = (listener) => {
        this.listeners.add(listener);
        return () => this.listeners.delete(listener);
    };

    getState = () => this.state;

    _set(values) {
        this.state = { ...this.state, ...values };
        this.listeners.forEach((listener) => listener());
    }

    // -- connection ---------------------------------------------------------

    /** The host says whether the person must sign in again. */
    setExpired(expired) {
        if (expired !== this.state.expired) {
            this._set({ expired });
            expired || this._connect();
        }
    }

    async _connect() {
        if (this.closed || this.opening || (this.socket && this.socket.readyState <= WebSocket.OPEN)) {
            return;
        }
        clearTimeout(this.timer);
        this.opening = true;
        let session;
        try {
            session = await this.host.openSession();
        } catch (error) {
            this.opening = false;
            if (error.denied) {
                // What waits stays on this device; nothing more can be written.
                this._set({ link: "denied", canWrite: false });
                this._tell();
                return;
            }
            return this._later();
        }
        this.opening = false;
        if (this.closed) {
            return;
        }
        this.session = session;
        this.answered = false;
        this.sent = 0;
        this.pending.forEach((change) => delete change.at);
        const socket = new WebSocket(session.url, ["usl-knowledge", session.token]);
        socket.binaryType = "arraybuffer";
        this.socket = socket;
        socket.onmessage = ({ data }) => this._receive(new Uint8Array(data));
        socket.onclose = () => this._dropped(socket);
        this._expectAnswer();
    }

    _hurry() {
        this.retry = 0;
        this._connect();
    }

    _dropped(socket) {
        if (!socket || this.socket !== socket) {
            return;
        }
        this.socket = null;
        this.answered = false;
        clearTimeout(this.watch);
        this.watch = null;
        socket.close();
        const others = [...this.awareness.getStates().keys()].filter((id) => id !== this.doc.clientID);
        removeAwarenessStates(this.awareness, others, this);
        this._later();
    }

    /** After a sleep or a change of network, a dead connection still looks open. */
    _expectAnswer() {
        this.watch ??= setTimeout(() => this._dropped(this.socket), this.constructor.patience);
    }

    _answered() {
        clearTimeout(this.watch);
        this.watch = null;
        this.pending.some(({ at }) => at) && this._expectAnswer();
    }

    _later() {
        if (this.closed) {
            return;
        }
        // The first retry is immediate: a pass that expires must go unnoticed.
        const delay = this.retry ? Math.min(500 * 2 ** this.retry, 10000) : 0;
        if (this.retry) {
            this._set({ link: "offline" });
        }
        this.retry++;
        this.timer = setTimeout(() => this._connect(), delay);
    }

    _send(message) {
        if (this.socket?.readyState === WebSocket.OPEN) {
            this.socket.send(message);
        }
    }

    _sendJson(payload) {
        const body = new TextEncoder().encode(JSON.stringify(payload));
        this._send(new Uint8Array([JSON_MESSAGE, ...body]));
    }

    _sendAwareness(ids) {
        const encoder = encoding.createEncoder();
        encoding.writeVarUint(encoder, AWARENESS);
        encoding.writeVarUint8Array(encoder, encodeAwarenessUpdate(this.awareness, ids));
        this._send(encoding.toUint8Array(encoder));
    }

    _receive(message) {
        if (message[0] === JSON_MESSAGE) {
            return this._receiveJson(JSON.parse(new TextDecoder().decode(message.subarray(1))));
        }
        const decoder = decoding.createDecoder(message);
        const kind = decoding.readVarUint(decoder);
        if (kind === AWARENESS) {
            applyAwarenessUpdate(this.awareness, decoding.readVarUint8Array(decoder), this);
        } else if (kind === SYNC) {
            const reply = encoding.createEncoder();
            const step = readSyncMessage(decoder, reply, this.doc, this);
            if (step === 0) {
                // The server says what it knows; the answer holds all it lacks.
                const answer = encoding.toUint8Array(reply);
                this._write(this.allowed ? this.pending.filter(({ epoch }) => epoch === this.epoch) : [], (encoder) =>
                    encoding.writeUint8Array(encoder, answer)
                );
                this.answered = this.allowed;
            } else if (step === 1) {
                // Not before: a document received in part hides changes that wait
                // here, and what is written then would replace them.
                this.retry = 0;
                this._set({ ready: true, link: "live", canWrite: this.allowed, visits: this.state.visits + 1 });
                this._joined();
                this._sendImages();
                this._tell();
            }
        }
    }

    _receiveJson(payload) {
        if (payload.type === "hello") {
            if (this.epoch && this.epoch !== payload.epoch) {
                // The server started a new history: mixing both would duplicate
                // everything. The waiting changes are written again on the new one.
                this.replaced = true;
                this.host.onReset({ pending: this.pending, images: this.images, claims: this.claims });
                return;
            }
            this.epoch = payload.epoch;
            this.imageFolder = payload.images;
            this.allowed = payload.canWrite;
            const found = this.pending.filter(({ stored, epoch }) => stored && epoch === this.epoch);
            for (const change of found) {
                change.stored = false;
                Y.applyUpdate(this.doc, change.update, KEPT);
            }
            this._found(found);
            const encoder = encoding.createEncoder();
            encoding.writeVarUint(encoder, SYNC);
            writeSyncStep1(encoder, this.doc);
            this._send(encoding.toUint8Array(encoder));
            this._sendAwareness([this.doc.clientID]);
            // An image may have arrived while this page was away.
            this.imageListeners.forEach((listener) => listener());
        } else if (payload.type === "status") {
            this._set({ problem: payload.problem || null });
            this._confirmed(payload.got);
            this._answered();
        } else if (payload.type === "git") {
            this._set({ inGit: payload.has });
        } else if (payload.type === "image") {
            this.imageListeners.forEach((listener) => listener(payload.path));
        } else if (payload.type === "records") {
            this.recordListeners.forEach((listener) => listener(payload.refs));
        }
    }

    /** These changes of an earlier visit are in the document again. */
    _found() {}

    /** The document is the one of the server, with what waited here. */
    _joined() {}

    /** Leave the page. With changes still waiting, keep sending them unseen. */
    close() {
        this.left = true;
        this.listeners.clear();
        this.recordListeners.clear();
        this.imageListeners.clear();
        this.awareness.setLocalState(null);
        this._tell();
    }

    end() {
        if (this.closed) {
            return;
        }
        this.closed = true;
        Live.all.delete(this);
        clearTimeout(this.timer);
        ["online", "focus"].forEach((event) => window.removeEventListener(event, this._online));
        window.removeEventListener("beforeunload", this._leaving);
        this.awareness.destroy();
        clearTimeout(this.imageTimer);
        clearTimeout(this.watch);
        this.socket?.close();
        this.undo.destroy();
        this.doc.destroy();
        this.ending.abort();
        if (!this.replaced) {
            // The host may still save what waits: another page takes it after that.
            const release = () => this.claims.forEach((letGo) => letGo());
            Promise.resolve(this.host.onEnd?.(this)).then(release, release);
        }
    }

    // -- edits --------------------------------------------------------------

    change(action) {
        this.doc.transact(action, LOCAL);
    }

    /** What the file said before, newest first, from the number `from`; `more` when there are others. */
    async versions(from = 0) {
        return (await this._http(`history?from=${from}`)).json();
    }

    async _http(path, options = {}) {
        const response = await fetch(new URL(path, this.session.http), {
            ...options,
            headers: { ...options.headers, Authorization: `Bearer ${this.session.token}` },
        });
        if (!response.ok) {
            throw new Error(String(response.status));
        }
        return response;
    }

    /**
     * An image, null when there is none, undefined when the server did not answer. A version may show
     * others than now. With a size, one whose sides are not much longer.
     */
    async image(path, version, size) {
        if (this.images.has(path)) {
            return this.images.get(path).file;
        }
        try {
            return await (await this._http(`image?${new URLSearchParams({ path, ...(version && { version }), ...(size && { size }) })}`)).blob();
        } catch (error) {
            return error.message === "404" ? null : undefined;
        }
    }

    /** The name an image will have in the project. */
    _imageName(file) {
        const name = imageName(file);
        if (!name || file.size > IMAGE_LIMIT) {
            throw new Error(name ? "size" : "type");
        }
        return name;
    }

    _keepImage(name, file, card) {
        const path = `${this.imageFolder}/${name}`;
        // With its card: the canvas may have it long before the image.
        const image = { canvas: this.host.key, tab: this.tab, path, file, node: card && { ...card, file: path } };
        this.images.set(path, image);
        this._store("images", image);
        return path;
    }

    async _sendImages() {
        if (this.sending || this.closed || !this.images.size || !this.state.canWrite || this.state.link !== "live") {
            return;
        }
        this.sending = true;
        clearTimeout(this.imageTimer);
        // Those added meanwhile too; one that is refused does not hold the others.
        const tried = new Set();
        for (let image; (image = [...this.images.values()].find((one) => !tried.has(one))); tried.add(image)) {
            try {
                // A note may have gone to another folder meanwhile. It names the image alone.
                const path = `${this.imageFolder}/${image.path.split("/").at(-1)}`;
                await this._http(`image?${new URLSearchParams({ path })}`, { method: "POST", body: image.file });
                this.images.delete(image.path);
                await this._forget("images", [image]);
            } catch {
                // Tried again below, with the others that failed.
            }
        }
        this.sending = false;
        this.imageTimer = this.images.size && !this.closed ? setTimeout(() => this._sendImages(), 5000) : null;
        this._tell();
    }

    share(values) {
        this.left || this.awareness.setLocalState({ ...this.awareness.getLocalState(), ...values });
    }
}
