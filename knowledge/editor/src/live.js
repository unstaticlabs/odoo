// One shared canvas: its cards and arrows, on top of what every shared file has.
import * as Y from "yjs";

import { KEPT, Live, LOCAL } from "./connection.js";
import { device } from "./keep.js";
import { imageName, newId, textChange } from "./model.js";
import { asCanvas, bothNames, byTab, carry, combine, CONTENT, content } from "./pending.js";

// Not an edit of this person now: cards put back after somebody else deleted them. No step of undo.
export const BACK = "back";
const COMPLETED = "completed";
// The mark of a deleted card or arrow, see canvas_doc.py: its data stays.
export const GONE = "x-usl-gone";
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

export class LiveCanvas extends Live {
    kind = "canvas";

    constructor(host, carried) {
        super(host, carried);
        this.touched = nothing();
        this.lost = [];
        // What each card and arrow said when this person added or deleted it.
        this.own = new Map();
        // The next change puts an earlier version back.
        this.replaces = false;
        this.nodes = this.doc.getMap("nodes");
        this.edges = this.doc.getMap("edges");
        this.undo = new Y.UndoManager([this.nodes, this.edges], { trackedOrigins: new Set([LOCAL]), captureTimeout: 400 });
        Object.assign(this.state, { nodes: [], edges: [] });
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
        this.awareness.setLocalState({ user: host.user, cursor: null, drag: null, editing: null });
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
        super._write(changes, write);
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

    /** Deleted by somebody before these changes came here: it stays, as when the deletion comes after them. */
    _found(changes) {
        for (const [id, { now }] of this._combined(changes)) {
            now && this.lost.push(...[id, now.fromNode, now.toNode].filter(Boolean));
        }
        this._putBack();
    }

    _joined() {
        this._carry();
        this._keepNames();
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
        this.put({ nodes, edges });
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

    // -- edits --------------------------------------------------------------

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

    /** Cards and arrows that say this from now on, deleted before or not. No step of undo. */
    put({ nodes = [], edges = [] }) {
        const order = this._nextOrder();
        this.doc.transact(() => {
            nodes.forEach((node, at) => {
                const said = { ...node, ord: node.ord ?? order + at };
                this.nodes.has(node.id) ? this._rewrite(this.nodes.get(node.id), nodeValues(said), node.text) : this.nodes.set(node.id, nodeMap(said));
            });
            for (const { id, ...edge } of edges) {
                const said = { ...edge, ord: edge.ord ?? this.edges.size + 1 };
                this.edges.has(id) ? this._rewrite(this.edges.get(id), said) : this.edges.set(id, new Y.Map(given(said)));
            }
        }, BACK);
    }

    /**
     * What every page writes the first time, maybe without seeing the others: the places on a
     * plan. Of two cards made under one id, the document keeps one, and loses what was then said
     * on the other. So all make the very same one, as if `maker(id)` had, a number no page has.
     */
    found(nodes, maker) {
        const fresh = nodes.filter(({ id }) => !this.nodes.has(id));
        const made = new Y.Doc();
        for (const node of fresh) {
            const first = new Y.Doc();
            first.clientID = maker(node.id);
            first.getMap("nodes").set(node.id, new Y.Map());
            Y.applyUpdate(made, Y.encodeStateAsUpdate(first));
            const map = made.getMap("nodes").get(node.id);
            given({ ...nodeValues(node), text: node.text && new Y.Text(node.text) }).forEach(([key, value]) => map.set(key, value));
        }
        fresh.length && Y.applyUpdate(this.doc, Y.encodeStateAsUpdate(made), BACK);
        // Those of another app, and those that somebody deleted there since.
        const others = nodes.filter((node) => !fresh.includes(node) || !this.nodes.has(node.id));
        others.length && this.put({ nodes: others });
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

    remove(nodeIds, edgeIds, origin = LOCAL) {
        const gone = newId();
        this.doc.transact(() => {
            nodeIds.forEach((id) => this.nodes.get(id)?.set(GONE, gone));
            this.edges.forEach((edge, id) => {
                const tied = [id, edge.get("fromNode"), edge.get("toNode")];
                if (!edge.has(GONE) && tied.some((one) => edgeIds.includes(one) || nodeIds.includes(one))) {
                    edge.set(GONE, gone);
                }
            });
        }, origin);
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

    /** The image shows at once, and is sent when the server answers. */
    async addImage(file, x, y) {
        const name = this._imageName(file);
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
}
