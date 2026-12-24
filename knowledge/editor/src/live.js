// One shared canvas: the document, who is here, and the connection.
import * as decoding from "lib0/decoding";
import * as encoding from "lib0/encoding";
import { Awareness, applyAwarenessUpdate, encodeAwarenessUpdate, removeAwarenessStates } from "y-protocols/awareness";
import { readSyncMessage, writeSyncStep1, writeUpdate } from "y-protocols/sync";
import * as Y from "yjs";

import { device } from "./keep.js";
import { imageName, newId, textChange } from "./model.js";
import { asCanvas, bothNames, byTab, carry, combine, CONTENT, content } from "./pending.js";

const SYNC = 0;
const AWARENESS = 1;
const JSON_MESSAGE = 100;
const LOCAL = "local";
// Not an edit of this person now: changes read back from the device, and cards
// put back after somebody else deleted them.
const KEPT = "kept";
const BACK = "back";
const COMPLETED = "completed";
// The mark of a deleted card or arrow, see canvas_doc.py: its data stays.
const GONE = "x-usl-gone";
const IMAGE_LIMIT = 20 * 1024 * 1024;
const within = (promise, ms) => Promise.race([promise, new Promise((_, fail) => setTimeout(() => fail(new Error("timeout")), ms))]);
const nothing = () => ({ nodes: {}, edges: {} });
/** Without the values that are not there: in the file they would be `null`. */
const given = (values) => Object.entries(values).filter(([, value]) => value !== undefined);
const finite = (values, others) => others.map((other, at) => (Number.isFinite(values?.[at]) ? values[at] : other));

function readNode(id, map) {
    const { pos, size, text, ...rest } = Object.fromEntries(map.entries());
    const [x, y, width, height] = [...finite(pos, [0, 0]), ...finite(size, [250, 60])];
    const node = { ...rest, id, x, y, width, height };
    if (text !== undefined) {
        node.text = String(text);
    }
    return node;
}

const nodeValues = ({ id, x, y, width, height, text, ...rest }) => ({
    ...rest,
    pos: [Math.round(x), Math.round(y)],
    size: [Math.round(width), Math.round(height)],
});
const nodeMap = (node) =>
    new Y.Map(given({ ...nodeValues(node), ...(node.text !== undefined && { text: new Y.Text(node.text) }) }));

const readEdge = (id, map) => ({ ...Object.fromEntries(map.entries()), id });
const byOrder = (a, b) => (a.ord || 0) - (b.ord || 0) || (a.id < b.id ? -1 : 1);

/**
 * Every change stays in `pending`, and on this device, until the server says it
 * is on its disk. `host.key` names this person and this canvas on the device.
 */
export class LiveCanvas {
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
        this.touched = nothing();
        this.lost = [];
        // The same person may write in two tabs of a browser: what each wrote is
        // sent by one page, and by another one when that page is gone.
        this.tab = newId();
        this.turn = 0;
        this.claims = claims || [];
        this.ending = new AbortController();
        // What each card and arrow said when this person added or deleted it.
        this.own = new Map();
        // The next change puts an earlier version back.
        this.replaces = false;
        this.sent = 0;
        this.doc = new Y.Doc();
        this.nodes = this.doc.getMap("nodes");
        this.edges = this.doc.getMap("edges");
        this.awareness = new Awareness(this.doc);
        this.undo = new Y.UndoManager([this.nodes, this.edges], { trackedOrigins: new Set([LOCAL]), captureTimeout: 400 });
        this.listeners = new Set();
        this.recordListeners = new Set();
        this.imageListeners = new Set();
        this.state = {
            nodes: [], edges: [], link: "connecting", saved: true, kept: true, canWrite: false, problem: null, ready: false, expired: false,
            // How many times the server sent the whole canvas.
            visits: 0,
        };
        this.retry = 0;
        this.closed = false;
        this.nodes.observeDeep((events, { origin }) => this._refresh("nodes", this.nodes, readNode, events, origin));
        this.edges.observeDeep((events, { origin }) => this._refresh("edges", this.edges, readEdge, events, origin));
        this.doc.on("afterTransaction", () => this._putBack());
        this.doc.on("update", (update, origin) => {
            const touched = this.touched;
            this.touched = nothing();
            if (origin !== this && origin !== KEPT) {
                for (const change of Object.values(touched.edges).filter(({ now }) => now)) {
                    change.ends = this.state.nodes.filter(({ id }) => id === change.now.fromNode || id === change.now.toNode);
                }
                const replaces = this.replaces;
                this.replaces = false;
                this._hold({ canvas: host.key, epoch: this.epoch, tab: this.tab, turn: this.turn++, update, replaces, ...touched });
            }
        });
        this.awareness.on("update", ({ added, updated, removed }, origin) => {
            if (origin !== this) {
                this._sendAwareness([...added, ...updated, ...removed]);
            }
        });
        this.awareness.setLocalState({ user: host.user, cursor: null, drag: null, editing: null });
        this._online = () => this._connect();
        window.addEventListener("online", this._online);
        // Only while something is neither on the server nor on this device yet.
        this._leaving = (event) => this._held().some(({ loose }) => loose) && event.preventDefault();
        window.addEventListener("beforeunload", this._leaving);
        // The person comes back to a canvas that was still sending: they see it now.
        [...LiveCanvas.all].forEach((other) => other.host.key === host.key && other._hurry());
        LiveCanvas.all.add(this);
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
        // What the canvas before this one was still keeping.
        Promise.all(this._held().map(({ row }) => row)).then(() => this._tell());
        // A slow device does not hold the canvas back: what it kept joins later.
        await within(settled, LiveCanvas.reading).catch(() => {});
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
     * this device. Ends a canvas that was left with changes.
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
            .then((known) => known ?? this.keep.add(store, row, offline))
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

    /** What each tab did to each card and arrow. */
    _combined(changes) {
        return byTab(changes).flatMap((tab) => [...combine(tab, "nodes"), ...combine(tab, "edges")]);
    }

    /** Send changes, and first what this person read on all they delete. */
    _write(changes, write) {
        const cards = {};
        for (const [id, { was, now, seen }] of this._combined(changes)) {
            if (!now && (was || seen)) {
                const read = [was, seen].filter(Boolean).map((item) => Object.fromEntries(CONTENT.map((key) => [key, item[key]])));
                cards[id] = (cards[id] || []).concat(read);
            }
        }
        if (changes.some(({ replaces }) => replaces)) {
            this._sendJson({ type: "replacing" });
        }
        if (Object.keys(cards).length) {
            this._sendJson({ type: "deleting", cards });
        }
        const encoder = encoding.createEncoder();
        encoding.writeVarUint(encoder, SYNC);
        write(encoder);
        this._send(encoding.toUint8Array(encoder));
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

    /** Deleted while somebody else changes it: it stays, with what went with it. */
    _putBack() {
        const tokens = new Set(this.lost.map((id) => (this.nodes.get(id) || this.edges.get(id))?.get(GONE)).filter(Boolean));
        this.lost = [];
        if (tokens.size) {
            this.doc.transact(() => {
                for (const map of [this.nodes, this.edges]) {
                    map.forEach((item) => tokens.has(item.get(GONE)) && item.delete(GONE));
                }
            }, BACK);
        }
    }

    /** Whether this person is changing a card or an arrow, or an arrow of this card. */
    _changing(id) {
        const mine = ([one, { now }]) => now && (one === id || now.fromNode === id || now.toNode === id);
        return this.awareness.getLocalState()?.editing === id || this._combined(this.pending).some(mine);
    }

    /** Whether somebody else is writing on this card now. */
    isWrittenOn(id) {
        return [...this.awareness.getStates()].some(([who, state]) => who !== this.doc.clientID && state?.editing === id);
    }

    _isOwn(id, item) {
        this.own.set(id, (this.own.get(id) || new Set()).add(content(item)));
    }

    /** Whether what undo just hid holds nothing that somebody else added. */
    _onlyOwn(id, hidden) {
        const held = [...this.edges.values()].some((edge) => !edge.has(GONE) && (edge.get("fromNode") === id || edge.get("toNode") === id));
        return !held && Boolean(this.own.get(id)?.has(content(hidden)));
    }

    /** The server lost its history: write the waiting changes on the new one. */
    _carry() {
        const strangers = this.pending.filter(({ epoch }) => epoch !== this.epoch);
        if (!strangers.length || !this.state.canWrite) {
            return;
        }
        this.pending = this.pending.filter(({ epoch }) => epoch === this.epoch);
        const { nodes, edges, gone } = carry(strangers, this.state);
        gone.length && this.remove(gone, gone);
        this.doc.transact(() => {
            for (const node of nodes) {
                this.nodes.has(node.id) ? this._rewrite(this.nodes.get(node.id), nodeValues(node), node.text) : this.nodes.set(node.id, nodeMap(node));
            }
            edges.forEach(({ id, ...edge }) => this.edges.set(id, new Y.Map(given(edge))));
        }, BACK);
        // Only once they are on this device again, as changes of the new history.
        const again = [...this.pending];
        Promise.all(again.map(({ row }) => row)).then(() => again.some(({ loose }) => loose) || this._forget("changes", strangers));
        this._tell();
    }

    /**
     * Of two names given to a zone or an arrow at the same time, the shared canvas
     * holds one. Another one that came while this person was away, such as the one
     * of an earlier version, does not take theirs: both show.
     */
    _keepNames() {
        if (!this.state.canWrite) {
            return;
        }
        this.doc.transact(() => {
            for (const [id, { was, now }] of this._combined(this.pending)) {
                const item = this.nodes.get(id) || this.edges.get(id);
                if (item && was && now?.label && now.label !== was.label) {
                    const [label, both] = [item.get("label"), bothNames(item.get("label"), was.label, now.label)];
                    label === both || item.set("label", both);
                }
            }
        }, BACK);
    }

    /** What waits here, as [path, content]: a canvas, then its images next to it. */
    waitingFiles(name, folder = "") {
        const images = [...this.images.values()];
        const moved = new Map(images.map(({ path }) => [path, folder + path.split("/").at(-1)]));
        return [[`${folder}${name}.canvas`, asCanvas(this.pending, moved, images.map(({ node }) => node))], ...images.map(({ path, file }) => [moved.get(path), file])];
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

    // -- store read by React ------------------------------------------------

    subscribe = (listener) => {
        this.listeners.add(listener);
        return () => this.listeners.delete(listener);
    };

    getState = () => this.state;

    _set(values) {
        this.state = { ...this.state, ...values };
        this.listeners.forEach((listener) => listener());
    }

    _refresh(name, map, read, events, origin) {
        const changed = new Set();
        for (const event of events) {
            if (event.target === map) {
                event.changes.keys.forEach((_, key) => changed.add(key));
            } else {
                changed.add(event.path[0]);
            }
        }
        const old = this.state[name].filter((item) => changed.has(item.id));
        const kept = this.state[name].filter((item) => !changed.has(item.id));
        const alive = (id) => map.has(id) && !map.get(id).has(GONE);
        const fresh = [...changed].filter(alive).map((id) => read(id, map.get(id)));
        if (origin === this) {
            this.lost.push(...[...changed].filter((id) => !alive(id) && this._changing(id)));
        } else {
            const find = (items, id) => items.find((item) => item.id === id) || null;
            for (const id of changed) {
                const [was, now] = [find(old, id), find(fresh, id)];
                this.touched[name][id] = { was, now };
                if (origin === this.undo && was && !now) {
                    // It may say something else once hidden: a restored card had other words before.
                    this.touched[name][id].hidden = read(id, map.get(id));
                }
                if (origin === this.undo) {
                    was && !now && !this._onlyOwn(id, read(id, map.get(id))) && this.lost.push(id);
                } else if ((origin === LOCAL && !was !== !now) || origin === COMPLETED) {
                    this._isOwn(id, now || was);
                }
            }
        }
        this._set({ [name]: [...kept, ...fresh].sort(byOrder) });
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
        this.watch ??= setTimeout(() => this._dropped(this.socket), LiveCanvas.patience);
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
                // Not before: a canvas received in part hides changes that wait
                // here, and what is written then would replace them.
                this.retry = 0;
                this._set({ ready: true, link: "live", canWrite: this.allowed, visits: this.state.visits + 1 });
                this._carry();
                this._keepNames();
                this._sendImages();
                this._tell();
            }
        }
    }

    _receiveJson(payload) {
        if (payload.type === "hello") {
            if (this.epoch && this.epoch !== payload.epoch) {
                // The server started a new history: mixing both would duplicate
                // cards. The waiting changes are written again on the new one.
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
            // Deleted by somebody before these changes came here: it stays, as
            // when the deletion comes after them.
            for (const [id, { now }] of this._combined(found)) {
                now && this.lost.push(...[id, now.fromNode, now.toNode].filter(Boolean));
            }
            this._putBack();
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
        } else if (payload.type === "image") {
            this.imageListeners.forEach((listener) => listener(payload.path));
        } else if (payload.type === "records") {
            this.recordListeners.forEach((listener) => listener(payload.refs));
        }
    }

    /** Leave the canvas. With changes still waiting, keep sending them unseen. */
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
        LiveCanvas.all.delete(this);
        clearTimeout(this.timer);
        window.removeEventListener("online", this._online);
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

    _nextOrder() {
        return this.state.nodes.reduce((top, node) => Math.max(top, node.ord || 0), 0) + 1;
    }

    /**
     * Written as deleted, then shown: undoing it only hides the cards again, and
     * destroys nothing that somebody else wrote on them.
     */
    add({ nodes = [], edges = [] }) {
        let [order, line] = [this._nextOrder(), this.edges.size];
        const added = [
            ...nodes.map((node) => [this.nodes, node.id, nodeMap({ ...node, ord: order++ })]),
            ...edges.map(({ id, ...rest }) => [this.edges, id, new Y.Map(given({ ...rest, ord: ++line }))]),
        ];
        added.forEach(([, , map]) => map.set(GONE, newId()));
        this.doc.transact(() => added.forEach(([container, id, map]) => container.set(id, map)), BACK);
        this.change(() => added.forEach(([container, id]) => container.get(id).delete(GONE)));
    }

    addNode(node) {
        this.add({ nodes: [node] });
    }

    addEdge(edge) {
        this.add({ edges: [edge] });
    }

    /** A card or an arrow says this and nothing else. What somebody writes on it at the same time stays. */
    _rewrite(map, values, text) {
        const now = map.get("text");
        [...map.keys()].filter((key) => key !== "text" && values[key] === undefined).forEach((key) => map.delete(key));
        given(values).forEach(([key, value]) => JSON.stringify(map.get(key)) === JSON.stringify(value) || map.set(key, value));
        if (text !== undefined) {
            now instanceof Y.Text ? this._writeText(now, text) : map.set("text", new Y.Text(text));
        } else if (now instanceof Y.Text) {
            map.delete("text");
        }
    }

    /** What the canvas said before, newest first, from the number `from`; `more` when there are others. */
    async versions(from = 0) {
        return (await this._http(`history?from=${from}`)).json();
    }

    /** One of these versions, as `state` holds a canvas. */
    async version(id) {
        const { nodes, edges } = await (await this._http(`history?version=${id}`)).json();
        const ordered = (items) => items.map((item, at) => ({ ...item, ord: at + 1 }));
        return { nodes: ordered(nodes), edges: ordered(edges) };
    }

    /** The canvas says again what it said then. One undo brings everything back. */
    restore({ nodes, edges }) {
        const strange = (container) => ({ id }) => !container.has(id);
        const others = (now, then) => now.map(({ id }) => id).filter((id) => !then.some((item) => item.id === id));
        this.undo.stopCapturing();
        // Undo hides those that were deleted again, with what they said then.
        for (const [container, items, read] of [[this.nodes, nodes, readNode], [this.edges, edges, readEdge]]) {
            items.filter(({ id }) => container.get(id)?.has(GONE)).forEach(({ id }) => this._isOwn(id, read(id, container.get(id))));
        }
        // The service first keeps the canvas as it is now among the versions.
        this.replaces = true;
        this.add({ nodes: nodes.filter(strange(this.nodes)), edges: edges.filter(strange(this.edges)) });
        this.change(() => {
            // One by one: a card that somebody writes on now stays, alone.
            others(this.state.edges, edges).forEach((id) => this.remove([], [id]));
            others(this.state.nodes, nodes).forEach((id) => this.remove([id], []));
            nodes.forEach((node) => this._rewrite(this.nodes.get(node.id), nodeValues(node), node.text));
            edges.forEach(({ id, ...edge }) => this._rewrite(this.edges.get(id), edge));
        });
        this.replaces = false;
        this.undo.stopCapturing();
    }

    patch(container, id, values) {
        this.change(() => {
            const map = container.get(id);
            for (const [key, value] of Object.entries(map ? values : {})) {
                if (value === undefined || value === null) {
                    map.delete(key);
                } else {
                    map.set(key, value);
                }
            }
        });
    }

    /** Completes what was just added: undoing the addition undoes both. */
    complete(id, { text, ...values }) {
        this.doc.transact(() => {
            const node = this.nodes.get(id);
            for (const [key, value] of Object.entries(node ? values : {})) {
                value === undefined ? node.delete(key) : node.set(key, value);
            }
            if (node && text) {
                this.text(id) ? this._writeText(this.text(id), text) : node.set("text", new Y.Text(text));
            }
        }, COMPLETED);
    }

    move(positions) {
        this.change(() => {
            for (const [id, [x, y]] of Object.entries(positions)) {
                this.nodes.get(id)?.set("pos", [Math.round(x), Math.round(y)]);
            }
        });
    }

    remove(nodeIds, edgeIds) {
        const gone = newId();
        this.change(() => {
            nodeIds.forEach((id) => this.nodes.get(id)?.set(GONE, gone));
            this.edges.forEach((edge, id) => {
                const tied = [id, edge.get("fromNode"), edge.get("toNode")];
                if (!edge.has(GONE) && tied.some((one) => edgeIds.includes(one) || nodeIds.includes(one))) {
                    edge.set(GONE, gone);
                }
            });
        });
    }

    text(id) {
        const text = this.nodes.get(id)?.get("text");
        return text instanceof Y.Text ? text : null;
    }

    /** Another text altogether: what somebody adds to the old one at the same time stays beside it. */
    replaceText(id, value) {
        this.change(() => {
            const text = this.text(id);
            text.delete(0, text.length);
            text.insert(0, value);
        });
    }

    writeText(id, value) {
        this.change(() => this._writeText(this.text(id), value));
    }

    _writeText(text, value) {
        const { at, remove, insert } = textChange(text.toString(), value);
        remove && text.delete(at, remove);
        insert && text.insert(at, insert);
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

    /** The image shows at once, and is sent when the server answers. */
    async addImage(file, x, y) {
        const name = imageName(file);
        if (!name || file.size > IMAGE_LIMIT) {
            throw new Error(name ? "size" : "type");
        }
        const bitmap = await createImageBitmap(file);
        const scale = Math.min(1, 480 / bitmap.width);
        const card = { id: newId(), type: "file", x, y, width: bitmap.width * scale, height: bitmap.height * scale };
        this.addNode({ ...card, file: this._keepImage(name, file, card) });
        this._sendImages();
    }

    /** A card came with an image of another project: this one gets its own copy. */
    copyImage(card, file) {
        const name = imageName({ name: card.file.split("/").pop().replace(/-[0-9a-f]{16}(?=\.\w+$)/, ""), type: file.type });
        if (name) {
            this.complete(card.id, { file: this._keepImage(name, file, card) });
            this._sendImages();
        }
        return Boolean(name);
    }

    _keepImage(name, file, card) {
        const path = `${this.imageFolder}/${name}`;
        // With its card: the canvas may have it long before the image.
        const image = { canvas: this.host.key, tab: this.tab, path, file, node: { ...card, file: path } };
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
                await this._http(`image?path=${encodeURIComponent(image.path)}`, { method: "POST", body: image.file });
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

/**
 * Write on a canvas about to be made: on this device first, like any change, as a
 * browser may refuse. Gives a function that takes the key of the canvas, once
 * made; without one, nothing stays. It is sent when the canvas opens.
 */
export async function seed({ nodes }, keep = device) {
    const made = nodes.map((node, at) => [node.id, { was: null, now: { ...node, ord: at + 1 } }]);
    // No server wrote with this history: `_carry` puts it on the one of the canvas.
    const change = { epoch: "", tab: newId(), turn: 0, update: new Uint8Array(), nodes: Object.fromEntries(made), edges: {} };
    const held = await keep.add("changes", { ...change, canvas: "" }, true);
    return async (canvas) => {
        canvas && (await keep.add("changes", { ...change, canvas }, true));
        await keep.remove("changes", [held]);
    };
}
