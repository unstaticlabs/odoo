// One shared canvas: the document, who is here, and the connection.
import * as decoding from "lib0/decoding";
import * as encoding from "lib0/encoding";
import { Awareness, applyAwarenessUpdate, encodeAwarenessUpdate, removeAwarenessStates } from "y-protocols/awareness";
import { readSyncMessage, writeSyncStep1, writeUpdate } from "y-protocols/sync";
import * as Y from "yjs";

import { newId, textChange } from "./model.js";

const SYNC = 0;
const AWARENESS = 1;
const JSON_MESSAGE = 100;
const LOCAL = "local";

function readNode(id, map) {
    const { pos = [0, 0], size = [250, 60], text, ...rest } = Object.fromEntries(map.entries());
    const node = { ...rest, id, x: pos[0], y: pos[1], width: size[0], height: size[1] };
    if (text !== undefined) {
        node.text = String(text);
    }
    return node;
}

const readEdge = (id, map) => ({ ...Object.fromEntries(map.entries()), id });
const byOrder = (a, b) => (a.ord || 0) - (b.ord || 0) || (a.id < b.id ? -1 : 1);

export class LiveCanvas {
    constructor(host) {
        this.host = host;
        this.doc = new Y.Doc();
        this.nodes = this.doc.getMap("nodes");
        this.edges = this.doc.getMap("edges");
        this.awareness = new Awareness(this.doc);
        this.undo = new Y.UndoManager([this.nodes, this.edges], { trackedOrigins: new Set([LOCAL]), captureTimeout: 400 });
        this.listeners = new Set();
        this.recordListeners = new Set();
        this.state = { nodes: [], edges: [], link: "connecting", saved: true, canWrite: false, problem: null, ready: false, expired: false };
        this.retry = 0;
        this.closed = false;
        this.nodes.observeDeep((events) => this._refresh("nodes", this.nodes, readNode, events));
        this.edges.observeDeep((events) => this._refresh("edges", this.edges, readEdge, events));
        this.doc.on("update", (update, origin) => {
            if (origin === this) {
                return;
            }
            this._set({ saved: false });
            const encoder = encoding.createEncoder();
            encoding.writeVarUint(encoder, SYNC);
            writeUpdate(encoder, update);
            this._send(encoding.toUint8Array(encoder));
        });
        this.awareness.on("update", ({ added, updated, removed }, origin) => {
            if (origin !== this) {
                this._sendAwareness([...added, ...updated, ...removed]);
            }
        });
        this.awareness.setLocalState({ user: host.user, cursor: null, drag: null, editing: null });
        this._online = () => this._connect();
        window.addEventListener("online", this._online);
        this._connect();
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

    _refresh(name, map, read, events) {
        const changed = new Set();
        for (const event of events) {
            if (event.target === map) {
                event.changes.keys.forEach((_, key) => changed.add(key));
            } else {
                changed.add(event.path[0]);
            }
        }
        const kept = this.state[name].filter((item) => !changed.has(item.id));
        const fresh = [...changed].filter((id) => map.has(id)).map((id) => read(id, map.get(id)));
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
                this._set({ link: "denied" });
                return;
            }
            return this._later();
        }
        this.opening = false;
        if (this.closed) {
            return;
        }
        this.session = session;
        const socket = new WebSocket(session.url, ["usl-knowledge", session.token]);
        socket.binaryType = "arraybuffer";
        this.socket = socket;
        socket.onmessage = ({ data }) => this._receive(new Uint8Array(data));
        socket.onclose = () => {
            if (this.socket !== socket) {
                return;
            }
            this.socket = null;
            const others = [...this.awareness.getStates().keys()].filter((id) => id !== this.doc.clientID);
            removeAwarenessStates(this.awareness, others, this);
            this._later();
        };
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
            const encoder = encoding.createEncoder();
            encoding.writeVarUint(encoder, SYNC);
            const step = readSyncMessage(decoder, encoder, this.doc, this);
            if (encoding.length(encoder) > 1) {
                this._send(encoding.toUint8Array(encoder));
            }
            if (step === 1) {
                this._set({ ready: true });
            }
        }
    }

    _receiveJson(payload) {
        if (payload.type === "hello") {
            if (this.epoch && this.epoch !== payload.epoch) {
                // The server started a new history: mixing both would duplicate cards.
                this.host.onReset();
                return;
            }
            this.epoch = payload.epoch;
            this.retry = 0;
            this._set({ link: "live", canWrite: payload.canWrite, saved: payload.saved });
            const encoder = encoding.createEncoder();
            encoding.writeVarUint(encoder, SYNC);
            writeSyncStep1(encoder, this.doc);
            this._send(encoding.toUint8Array(encoder));
            this._sendAwareness([this.doc.clientID]);
        } else if (payload.type === "status") {
            this._set({ saved: payload.saved, problem: payload.problem || null });
        } else if (payload.type === "records") {
            this.recordListeners.forEach((listener) => listener(payload.refs));
        }
    }

    close() {
        this.closed = true;
        clearTimeout(this.timer);
        window.removeEventListener("online", this._online);
        this.awareness.destroy();
        this.socket?.close();
        this.undo.destroy();
        this.doc.destroy();
    }

    // -- edits --------------------------------------------------------------

    change(action) {
        this.doc.transact(action, LOCAL);
    }

    _nextOrder() {
        return this.state.nodes.reduce((top, node) => Math.max(top, node.ord || 0), 0) + 1;
    }

    addNode({ id, x, y, width, height, text, ...rest }) {
        this.change(() => {
            const map = new Y.Map(Object.entries(rest));
            map.set("pos", [Math.round(x), Math.round(y)]);
            map.set("size", [Math.round(width), Math.round(height)]);
            map.set("ord", this._nextOrder());
            if (text !== undefined) {
                map.set("text", new Y.Text(text));
            }
            this.nodes.set(id, map);
        });
    }

    addEdge({ id, ...rest }) {
        this.change(() => this.edges.set(id, new Y.Map(Object.entries({ ...rest, ord: this.edges.size + 1 }))));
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
            for (const [key, value] of Object.entries(node ? { ...values, ...(text && { text: new Y.Text(text) }) } : {})) {
                value === undefined ? node.delete(key) : node.set(key, value);
            }
        });
    }

    move(positions) {
        this.change(() => {
            for (const [id, [x, y]] of Object.entries(positions)) {
                this.nodes.get(id)?.set("pos", [Math.round(x), Math.round(y)]);
            }
        });
    }

    remove(nodeIds, edgeIds) {
        this.change(() => {
            nodeIds.forEach((id) => this.nodes.delete(id));
            edgeIds.forEach((id) => this.edges.delete(id));
            this.edges.forEach((edge, id) => {
                if (nodeIds.includes(edge.get("fromNode")) || nodeIds.includes(edge.get("toNode"))) {
                    this.edges.delete(id);
                }
            });
        });
    }

    text(id) {
        const text = this.nodes.get(id)?.get("text");
        return text instanceof Y.Text ? text : null;
    }

    writeText(id, value) {
        const text = this.text(id);
        const { at, remove, insert } = textChange(text.toString(), value);
        this.change(() => {
            if (remove) {
                text.delete(at, remove);
            }
            if (insert) {
                text.insert(at, insert);
            }
        });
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

    async image(path) {
        try {
            return await (await this._http(`image?path=${encodeURIComponent(path)}`)).blob();
        } catch {
            return null;
        }
    }

    async addImage(file, x, y) {
        const bitmap = await createImageBitmap(file);
        const scale = Math.min(1, 480 / bitmap.width);
        const { path } = await (
            await this._http(`image?name=${encodeURIComponent(file.name || "image.png")}`, { method: "POST", body: file })
        ).json();
        this.addNode({ id: newId(), type: "file", file: path, x, y, width: bitmap.width * scale, height: bitmap.height * scale });
    }

    share(values) {
        this.awareness.setLocalState({ ...this.awareness.getLocalState(), ...values });
    }
}
