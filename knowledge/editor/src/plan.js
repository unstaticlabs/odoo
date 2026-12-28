// The plan of a project: its canvases, open side by side, its tasks, and what people put
// between them. Each canvas stays its own file, with its own connection. Here they become
// one, which the page of a canvas (App.jsx) reads and writes as it does a LiveCanvas.
//
// A part is one of those joined: undefined for the file of the plan, the number of a canvas,
// or "tasks". A card has the id of its file there, and another one on the plan: "12/<id>".
import { Live } from "./connection.js";
import { CLOSED, around, below, leading, smallest, takes } from "./frames.js";
import { BACK, GONE, LiveCanvas } from "./live.js";
import { COLUMN, FRAME, HOME, RECORD, TASKS, ZONE, contains, isFixed, isRecord, named, newId, recordKey, valueOf } from "./model.js";
import { linkedZones, zoneMoves } from "./moves.js";
import { Steps } from "./steps.js";
import { TASK, Tasks } from "./tasks.js";

const BASE = "x-base";
const SHUT = "x-closed";
const LIST = "x-odoo-tasks";
/**
 * The place that a page found, [x, y, closed], and the one that somebody chose, [x, y] and its
 * `BASE`: it stays when another page finds one too, maybe around a canvas that grew since.
 */
const FOUND = "x-found";
const CHOSEN = "x-chosen";
/** On an arrow of the plan: the card inside a canvas that each end reaches. */
const ENDS = "x-ends";
/** A canvas with more cards than that shows none until somebody asks. */
const MANY = 400;
/** After this long, a request without an answer is made again. */
const PAUSE = 15000;
const EMPTY = { nodes: [], edges: [] };
const LINKS = ["live", "connecting", "offline", "denied"];

const placeId = (key) => (key === TASKS ? TASKS : `board-${key}`);
const isPlace = (id) => id === TASKS || /^board-\d+$/.test(id);
const keyOf = (id) => (id === TASKS ? TASKS : Number(id.slice(6)));
/** Who makes the place of a part, see LiveCanvas.found(). */
const maker = (id) => (id === TASKS ? 1 : keyOf(id) + 1);
/** What a place says: as another app moved it since, or as chosen here, or as found. */
function placed(place) {
    const { [FOUND]: found, [CHOSEN]: chosen } = place;
    if (!found) {
        return place;
    }
    const shut = { [SHUT]: place[SHUT] ?? found[2] };
    if (!chosen || ![found, chosen].some((known) => String(corner(place)) === String(known.slice(0, 2)))) {
        return { ...place, ...shut };
    }
    const [x, y, ...base] = chosen;
    return { ...place, x, y, ...(base.length && { [BASE]: base }), ...shut };
}
const ofTasks = (id) => /^(tasks\/|task-\d)/.test(id);
const plus = ([x, y], [dx, dy]) => [x + dx, y + dy];
const minus = ([x, y], [dx, dy]) => [x - dx, y - dy];
const corner = ({ x, y }) => [x, y];
const at = ({ x, y }) => ({ x, y, width: 0, height: 0 });
const spot = ({ key, id }) => `${key}/${id}`;
const PLACE = new Set(["pos", "ord", "fromNode", "toNode", ENDS, GONE]);
/** What a shared card or arrow says, wherever it is, also once deleted. */
const wordsOf = (map) => map && JSON.stringify(Object.entries(map.toJSON()).filter(([key]) => !PLACE.has(key)).map(([key, value]) => [key, key === "size" ? value.map(Math.round) : value]).sort());
/** What belongs to the file it is in. */
const fixed = ({ x, y, ord, fromNode, toNode, [ENDS]: ends }) => (fromNode ? { fromNode, toNode, [ENDS]: ends, ord } : { x, y, ord });
/** The array of before when it holds the same objects: the page compares them. */
const same = (before, now) => (before.length === now.length && before.every((one, at) => one === now[at]) ? before : now);

/** One canvas, also across a new history on the server: as `follow` in index.jsx. */
function join(host, show) {
    let live;
    let left = false;
    const start = (carried) => {
        const before = live;
        live = new LiveCanvas({ ...host, onReset: start }, carried);
        left ? live.close() : show(live, before);
        before?.end();
    };
    start();
    return () => {
        left = true;
        live.close();
    };
}

/** Tells whether the server then has on its disk what this part says now. */
function onDisk(part) {
    const { live } = part;
    const held = new Set(live.pending);
    // On a new history, all is sent again.
    return () => (part.live === live ? !live.pending.some((change) => held.has(change)) : Boolean(part.live?.getState().ready && part.live.getState().saved));
}

/** One file on the plan. */
class Part {
    live = null;
    offset = [0, 0];
    frame = null;
    closed = false;
    // Where it shows as long as the file of the plan does not say: { at, closed, held, guess },
    // `held` being the frame around its cards then, in its own coordinates.
    free = null;
    // The cards and arrows shown under another id than usual.
    names = new Map();
    // Those on their way to another file, and the id they have on the plan, from there.
    away = new Map();
    // Counts the changes of these two.
    turn = 0;
    cards = new WeakMap();

    constructor(key, host) {
        Object.assign(this, { key, host });
    }

    /** Odoo gives no access to it: only its frame shows. */
    get denied() {
        return !this.last && this.live?.getState().link === "denied";
    }

    /** Whether it is known what it holds. */
    get known() {
        return Boolean(this.closed || this.last || this.live?.getState().ready);
    }

    /** Whether something may be written here. */
    get open() {
        const state = this.live?.getState();
        return Boolean(!this.closed && state?.ready && state.canWrite);
    }

    /** What the file says. After a new history, what it said, until all is there again. */
    get content() {
        const state = this.live?.getState();
        if (state?.ready) {
            this.last = state;
        }
        return this.last || EMPTY;
    }

    shown(id) {
        return this.names.get(id) ?? (this.key === undefined ? id : `${this.key}/${id}`);
    }

    /** The frame around its cards, in its own coordinates. */
    around(base) {
        const { nodes } = this.content;
        if (this.held?.nodes !== nodes || String(this.held.base) !== String(base)) {
            this.held = { nodes, base, box: around(nodes, base) };
        }
        return this.held.box;
    }

    /** What the plan shows of this canvas. Nothing is made again for what did not change. */
    view(offset) {
        const { nodes, edges } = this.content;
        const before = this.seen;
        if (before?.nodes !== nodes || before.edges !== edges || before.turn !== this.turn || String(before.offset) !== String(offset)) {
            this.seen = { nodes, edges, turn: this.turn, offset, view: this.show(offset, this.cards) };
        }
        return this.seen.view;
    }

    show([dx, dy], made = new WeakMap()) {
        const { nodes, edges } = this.content;
        const kept = (raw, make, ...on) => {
            const old = made.get(raw);
            if (!old?.on.every((one, at) => one === on[at])) {
                made.set(raw, { on, one: make() });
            }
            return made.get(raw).one;
        };
        const here = nodes.filter(({ id }) => !this.away.has(id));
        return {
            ids: new Set(here.map(({ id }) => id)),
            nodes: here.map((raw) => {
                const id = this.shown(raw.id);
                return kept(raw, () => ({ ...raw, id, x: raw.x + dx, y: raw.y + dy, [HOME]: this.key }), id, dx, dy);
            }),
            edges: edges.filter(({ id }) => !this.away.has(id)).map((raw) => {
                const [id, fromNode, toNode] = [raw.id, raw.fromNode, raw.toNode].map((one) => this.shown(one));
                return kept(raw, () => ({ ...raw, id, fromNode, toNode }), id, fromNode, toNode);
            }),
        };
    }
}

export class LivePlan {
    kind = "canvas";
    /** How long the page waits for all the canvases before it shows without them. */
    static patience = 4000;

    constructor(host, t) {
        Object.assign(this, { host, t, left: false, ready: false, holding: 0, visits: 0 });
        this.own = new Part(undefined, host);
        this.boards = new Map();
        // The cards shown under another id than usual: where each one is.
        this.ids = new Map();
        // Cards on their way from a file to another.
        this.waiting = new Set();
        [this.listeners, this.recordListeners, this.imageListeners, this.watchers] = [new Set(), new Set(), new Set(), new Set()];
        // What was made for the page, by what it was made from.
        [this.frames, this.lines, this.heard] = [new Map(), new WeakMap(), new WeakMap()];
        this.undo = new Steps(() => this._parts().filter(({ live }) => live), (action) => this._hold(action));
        // The containers that the page gives back to patch().
        const container = (kind) => ({ get: (id) => this._container(kind, id) });
        [this.nodes, this.edges] = [container("nodes"), container("edges")];
        this.awareness = {
            on: (_, listener) => this.watchers.add(listener),
            off: (_, listener) => this.watchers.delete(listener),
            getStates: () => this._people(),
        };
        this.state = { ...EMPTY, link: "connecting", saved: true, kept: true, canWrite: false, problem: null, ready: false, expired: false, visits: 0 };
        const block = (this.block = new Tasks(host.tasks, () => this._changed()));
        this.tasks = {
            more: (key) => block.more(key),
            refresh: () => block.refresh(),
            /** The field whose values are the columns now. */
            get groupBy() {
                return block.groupBy;
            },
        };
        this.me = newId();
        if (host.plan) {
            this._open(this.own);
        } else {
            // A reader may open a project that has no plan yet: its canvases show, and nothing is written between them.
            this.own.last = EMPTY;
        }
        this.setBoards(host.boards);
    }

    // -- the files it joins -------------------------------------------------

    _parts() {
        return [this.own, ...this.boards.values()];
    }

    _part(key) {
        return key === undefined ? this.own : this.boards.get(key);
    }

    /** Those made, renamed or gone since. Without an answer, the next time. */
    async readBoards() {
        const boards = !this.left && (await this.host.readBoards().catch(() => null));
        boards && this.setBoards(boards);
    }

    setBoards(list) {
        if (this.left) {
            return;
        }
        const before = this.boards;
        this.boards = new Map(list.map(({ id, name, path }) => [id, Object.assign(before.get(id) || new Part(id, this.host.boardHost(id)), { name, path })]));
        before.forEach((part, key) => this.boards.has(key) || this._leave(part, true));
        this._show();
    }

    _open(part) {
        part.leave = join(part.host, (live, before) => {
            part.live = live;
            live.subscribe(() => part.live === live && this._changed());
            live.recordListeners.add((refs) => this._told(refs));
            live.imageListeners.add((path) => this.imageListeners.forEach((listener) => listener(path)));
            live.awareness.on("change", (change) => this._moved(part, change));
            this.undo.watch(part);
            if (before) {
                this.undo.forget(part);
                const writing = before.awareness.getLocalState()?.editing;
                // The field on the page is about the text of before: it closes.
                writing && this._name(part, writing, newId());
                part === this.own && this._missed();
            }
            if (part === this.own) {
                this.me = live.doc.clientID;
                this.boards.forEach((board) => board.live?.share({ plan: this.me }));
            } else {
                live.share({ plan: this.me });
            }
        });
    }

    /** `gone`: the canvas is not on this plan any more, whatever waits for it. */
    _leave(part, gone) {
        if (part.live && (gone || ![...this.waiting].some(({ keys }) => keys.has(part.key)))) {
            this.moving?.stop(part);
            this.undo.forget(part, true);
            part.leave();
            Object.assign(part, { live: null, last: null });
        }
    }

    /** What the room of one file says of records. */
    _told(refs) {
        const all = refs.some(([model]) => model === "project.project");
        // Many tasks changed at once: nobody says which ones.
        const told = all ? [...refs, ...this.state.nodes.filter(isRecord).map(({ [RECORD]: { model, id } }) => [model, id])] : refs;
        this.recordListeners.forEach((listener) => listener(told));
        (all || refs.some(([model]) => model === TASK)) && this.block.soon();
        all && this.readBoards();
    }

    /** What changed while this page was away was not said here. */
    _missed() {
        this.block.soon();
        this.readBoards();
    }

    /** With changes still waiting, the files keep sending them unseen. */
    close() {
        this.left = true;
        [this.listeners, this.recordListeners, this.imageListeners, this.watchers].forEach((listeners) => listeners.clear());
        clearTimeout(this.timer);
        this.block.end();
        for (const part of this._parts()) {
            part.live?.awareness.setLocalState(null);
            // One that waits for the end of a move leaves after it.
            this._leave(part);
        }
    }

    end() {
        const lives = this._parts().map(({ live }) => live);
        this.waiting.forEach(({ later }) => clearTimeout(later));
        this.waiting.clear();
        this.close();
        lives.forEach((live) => live?.end());
    }

    // -- store read by the page ---------------------------------------------

    subscribe = (listener) => {
        this.listeners.add(listener);
        return () => this.listeners.delete(listener);
    };

    getState = () => this.state;

    get doc() {
        return { clientID: this.me };
    }

    get imageFolder() {
        return this._parts().find(({ live }) => live?.imageFolder)?.live.imageFolder;
    }

    get refused() {
        return this._parts().some(({ live }) => live && !live.getState().saved && live.refused);
    }

    setExpired(expired) {
        this._parts().forEach(({ live }) => live?.setExpired(expired));
    }

    forgetWaiting() {
        return Promise.all(this._parts().map(({ live }) => live?.forgetWaiting()));
    }

    waitingFiles(name, folder = "") {
        return this._parts().filter(({ live }) => live && !live.getState().saved).flatMap((part) => part.live.waitingFiles(part.name || name, folder));
    }

    download(name) {
        Live.prototype.download.call(this, name);
    }

    _changed() {
        if (this.holding) {
            this.stale = true;
        } else if (this.left) {
            this._settle();
        } else {
            this._show();
        }
    }

    /** Shown once, after all of it. */
    _hold(action) {
        this.holding++;
        try {
            return action();
        } finally {
            if (!--this.holding && this.stale) {
                this.stale = false;
                this._changed();
            }
        }
    }

    /** One gesture: one step of undo, shown once. */
    _together(action) {
        return this._hold(() => this.undo.together(action));
    }

    _show() {
        this._arrange();
        const { nodes, edges, spots } = this._view(this.own.content, (node) => this._kept(node), (part, where) => part.view(where));
        spots.forEach(({ frame, offset }, part) => Object.assign(part, { frame, ...(offset && { offset }) }));
        // A canvas that this person may not read is no trouble of the plan, unless they wrote in it.
        const lives = this._parts().filter(({ live }) => live).filter((part) => part === this.own || part.live.getState().link !== "denied" || !part.live.getState().saved).map(({ live }) => live.getState());
        const all = (name) => lives.every((state) => state[name]);
        this.state = {
            // The page moved some cards itself, and they go back: it looks again when the array is another one.
            nodes: this.again ? nodes : same(this.state.nodes, nodes),
            edges: same(this.state.edges, edges),
            ready: this.ready,
            link: LINKS[Math.max(0, ...lives.map(({ link }) => LINKS.indexOf(link)))],
            saved: all("saved"),
            kept: all("kept"),
            canWrite: Boolean(this.own.live?.getState().canWrite),
            problem: lives.find(({ problem }) => problem)?.problem || null,
            expired: lives.some(({ expired }) => expired),
            visits: lives.reduce((sum, { visits }) => sum + visits, 0),
            inGit: all("inGit") || (lives.some(({ inGit }) => inGit === false) ? false : null),
        };
        this.again = false;
        this.byId = null;
        const visits = this.own.live?.getState().visits || 0;
        visits > this.visits && this.visits && this._missed();
        this.visits = visits;
        this.moving?.start();
        this.listeners.forEach((listener) => listener());
        this._settle();
    }

    _kept(node) {
        const text = JSON.stringify([node, node[FRAME]]);
        this.frames.get(node.id)?.text === text || this.frames.set(node.id, { text, node });
        return this.frames.get(node.id).node;
    }

    _node(id) {
        this.byId ||= new Map(this.state.nodes.map((node) => [node.id, node]));
        return this.byId.get(id);
    }

    // -- where each part lies -----------------------------------------------

    /** What the file of the plan says of each part. */
    _places(nodes) {
        return new Map(nodes.filter(({ id }) => isPlace(id)).map((node) => [keyOf(node.id), placed(node)]));
    }

    /** Joins the canvases that are open, and finds a place for those that have none. */
    _arrange() {
        if (!this.own.known && this.own.live.getState().link !== "denied") {
            return;
        }
        const places = this._places(this.own.content.nodes);
        const boards = [...this.boards.values()];
        for (const part of boards) {
            const place = places.get(part.key);
            if (!place && (!part.free || part.free.guess) && part.content.nodes.length > MANY) {
                part.free = { closed: true, held: part.around() };
            }
            part.closed = Boolean(place ? place[SHUT] : part.free?.closed);
            part.closed ? this._leave(part) : part.live || this._open(part);
        }
        const all = [this.block, ...boards];
        if (!this.ready) {
            this.timer ??= setTimeout(() => ((this.late = true), this._changed()), LivePlan.patience);
            // One that has a place already shows its frame first: only the size of the others counts for the rest.
            this.ready = this.late || all.every((part) => places.has(part.key) || part.known || part.denied);
        }
        if (!this.ready) {
            return;
        }
        clearTimeout(this.timer);
        const placed = (part) => places.has(part.key) || (part.free?.at && !(part.free.guess && part.known));
        const missing = all.filter((part) => !placed(part));
        if (missing.length) {
            const frames = all.filter(placed).map((part) => this._spot(part, places.get(part.key), (part, at) => part.view(at)).frame);
            const held = missing.map((part) => (part === this.block ? part.view([0, 0]).frame : part.free?.held || part.around()));
            const sizes = missing.map((part, index) => (part.closed || part.denied ? CLOSED : held[index]));
            below([...frames, ...this.own.content.nodes.filter(({ id }) => !isPlace(id))], sizes).forEach((at, index) => {
                const part = missing[index];
                part.free = { closed: part.closed, at, held: part.known ? held[index] : null, guess: !part.known };
            });
        }
    }

    /** Where a part shows: its frame, and how far its cards are from where their file says. */
    _spot(part, place, view) {
        const at = place ? corner(place) : part.free?.at;
        if (!at) {
            return null;
        }
        if (part.closed || part.denied || place?.[SHUT]) {
            return { frame: { x: at[0], y: at[1], ...CLOSED }, closed: true };
        }
        if (part === this.block && (part.loaded || !place)) {
            return { frame: view(part, at).frame };
        }
        if (part === this.block || !part.known) {
            // As large as it was, until what it holds is here.
            const { width, height } = place || part.around();
            return { frame: { x: at[0], y: at[1], width, height } };
        }
        const base = place ? place[BASE] : part.free.held && corner(part.free.held);
        const box = part.around(base);
        const offset = minus(at, base || corner(box));
        return { frame: { ...box, x: box.x + offset[0], y: box.y + offset[1] }, offset };
    }

    /** All that the plan shows when its file says this: `view` gives what each part shows. */
    _view({ nodes: planned, edges: arrows }, kept, view) {
        const places = this._places(planned);
        const [spots, frames, cards, lines] = [new Map(), [], [], []];
        // The id on the plan of each card that shows, by its part.
        const shown = new Map();
        for (const part of [this.block, ...this.boards.values()]) {
            const place = places.get(part.key);
            const found = this._spot(part, place, view);
            if (!found) {
                continue;
            }
            const { frame, offset, closed = false } = found;
            spots.set(part, found);
            const lock = place?.["x-lock"] && { "x-lock": true };
            if (part === this.block) {
                const { nodes, cards: held } = view(part, corner(frame));
                frames.push(kept({ id: TASKS, type: "group", label: this.host.tasks.title, ...frame, ...lock, [FRAME]: { part: TASKS, ready: part.loaded } }));
                cards.push(nodes);
                shown.set(TASKS, (id) => (held.has(id) ? id : undefined));
                continue;
            }
            const body = closed ? { type: "file", file: part.path } : { type: "group", label: part.name };
            frames.push(kept({ id: placeId(part.key), ...body, ...frame, ...lock, [FRAME]: { part: part.key, canvas: part.key, name: part.name, closed, ready: closed || Boolean(offset) } }));
            if (offset) {
                const { nodes, edges, ids } = view(part, offset);
                cards.push(nodes);
                lines.push(edges);
                shown.set(part.key, (id) => (ids.has(id) ? part.shown(id) : undefined));
            }
        }
        const { own } = this;
        const between = planned.filter(({ id }) => !isPlace(id) && !own.away.has(id)).map((node) => this._renamed(node, { id: own.shown(node.id) }));
        const here = new Set([...frames, ...between].map(({ id }) => id));
        shown.set(undefined, (id) => (here.has(own.shown(id)) ? own.shown(id) : undefined));
        const crossing = arrows.filter(({ id }) => !own.away.has(id)).flatMap((edge) => {
            const [fromNode, toNode] = this._ends(undefined, edge).map((end) => shown.get(end.key)?.(end.id));
            return fromNode && toNode ? [this._renamed(edge, { id: own.shown(edge.id), fromNode, toNode })] : [];
        });
        return { spots, nodes: [...frames, ...cards.flat(), ...between], edges: [...lines.flat(), ...crossing] };
    }

    /** A card or an arrow of the plan with the ids of the page, the same object each time. */
    _renamed(item, ids) {
        const alike = (one) => Object.entries(ids).every(([key, id]) => one[key] === id);
        if (alike(item)) {
            return item;
        }
        const old = this.lines.get(item);
        if (!old || !alike(old)) {
            this.lines.set(item, { ...item, ...ids });
        }
        return this.lines.get(item);
    }

    /** The places that nobody chose are written with the first change of the plan: from then on, all have the same. */
    _writePlaces() {
        const nodes = this.own.open ? this._unwritten() : [];
        nodes.length && this._hold(() => this.own.live.found(nodes, maker));
    }

    _unwritten() {
        const places = this._places(this.own.content.nodes);
        return [this.block, ...this.boards.values()].flatMap((part) => {
            const [place, free] = [places.get(part.key), part.free];
            if (place) {
                // Somebody placed it in another app.
                return part !== this.block && part.last && !part.closed && !place[SHUT] && !place[BASE] ? [{ ...place, [BASE]: minus(corner(place), part.offset) }] : [];
            }
            if (!free?.at || free.guess) {
                return [];
            }
            // Its size once open: a page shows that until its cards are here.
            const { width, height } = part.closed ? free.held : part.frame;
            const what = part === this.block ? { type: "text", text: this.host.tasks.text, [LIST]: true } : { type: "file", file: part.path, [BASE]: corner(free.held) };
            const [x, y] = free.at.map(Math.round);
            return [{ id: placeId(part.key), ...what, x, y, width, height, ord: 0, [FOUND]: [x, y, Boolean(free.closed)] }];
        });
    }

    /** Moves a frame: only its place in the file of the plan. */
    _moveFrame(id, to) {
        const part = keyOf(id) === TASKS ? this.block : this._part(keyOf(id));
        const place = this._places(this.own.content.nodes).get(keyOf(id));
        if (place) {
            const pos = plus(corner(place), minus(to, corner(part.frame))).map(Math.round);
            const base = place[BASE];
            this.own.live.patch(this.own.live.nodes, id, { pos, ...(base && { [BASE]: base }), [CHOSEN]: [...pos, ...(base || [])], ...this._size(part) });
        }
    }

    /** How large an open part is now, for the pages that show it before its cards. */
    _size(part) {
        return part.closed || part.denied ? {} : { size: [part.frame.width, part.frame.height] };
    }

    setClosed(canvas, closed) {
        this._together(() => {
            this._writePlaces();
            this.own.live?.patch(this.own.live.nodes, placeId(canvas), { [SHUT]: closed, ...this._size(this._part(canvas)) });
        });
    }

    /** The smallest of the open parts that this is true of. */
    _under(test) {
        return smallest([...this.boards.values(), this.block].filter((part) => part.frame && !part.closed && !part.denied && test(part)));
    }

    frameOf(point) {
        const part = this._under(({ frame }) => contains(frame, at(point)));
        return part && this._node(placeId(part.key))?.[FRAME];
    }

    /** The part that holds a card once it is there. It stays in its canvas as long as its middle does. */
    _goal(node, home = this.own) {
        return home !== this.own && contains(home.frame, node) ? home : this._under((part) => part.open && takes(part.frame, node)) || this.own;
    }

    /** The frame that would take what is dragged to these places, or the column of a task. */
    over(places) {
        const cards = Object.keys(places).map((id) => this._node(id)).filter((node) => node && !node[FRAME] && !node[COLUMN]);
        for (const [node, lead] of leading(cards)) {
            const there = { ...node, x: places[node.id][0], y: places[node.id][1] };
            if (node[HOME] === TASKS && contains(this.block.frame, there)) {
                const column = this.block.columnFor(node.id, there);
                if (column) {
                    return `${TASKS}/${column.key}`;
                }
            } else if (node === lead) {
                const home = node[HOME] === TASKS ? this.own : this._part(node[HOME]);
                const goal = home.open ? this._goal(there, home) : home;
                if (goal !== home) {
                    return goal === this.own ? null : placeId(goal.key);
                }
            }
        }
        return null;
    }

    /** What "select all" chooses: the cards of the canvas these are in, or those of the plan itself. */
    together([first]) {
        const home = this._node(first)?.[HOME];
        return this.state.nodes.filter((node) => node[HOME] === home && !node[FRAME] && !node[COLUMN]).map(({ id }) => id);
    }

    // -- the ids of the page and those of the files ---------------------------

    /** Where the card or the arrow with this id on the page is: { key, id }. */
    _find(id) {
        const [, key, raw] = /^(\d+)\/(.*)$/s.exec(id) || [];
        return this.ids.get(id) || (this.boards.has(Number(key)) ? { key: Number(key), id: raw } : { key: undefined, id });
    }

    _name(part, id, shown) {
        part.names.set(id, shown);
        part.turn++;
        this.ids.set(shown, { key: part.key, id });
    }

    /** The shared card or arrow behind an id. What the plan draws itself has none. */
    _container(kind, shown) {
        const { key, id } = this._find(shown);
        return isPlace(shown) ? undefined : this._part(key)?.live?.[kind].get(id);
    }

    /** The two ends of an arrow of this part, as { key, id }. */
    _ends(key, edge) {
        return ["from", "to"].map((side) => {
            const [node, inner] = [edge[`${side}Node`], key === undefined ? edge[ENDS]?.[side] : undefined];
            return inner === undefined ? { key, id: node } : { key: keyOf(node), id: inner };
        });
    }

    _endOf(shown) {
        return ofTasks(shown) ? { key: TASKS, id: shown.replace(/^(task-\d+)\/.*$/, "$1") } : this._find(shown);
    }

    /** What an arrow says of its ends in the file that holds it: that of a canvas for two of its cards, or the plan. */
    _tied([from, to], inPlan) {
        if (!inPlan && from.key === to.key && this._part(from.key)?.open) {
            return { key: from.key, fromNode: from.id, toNode: to.id, [ENDS]: undefined };
        }
        const [first, second] = [from, to].map(({ key, id }) => (key === undefined ? { node: id } : { node: placeId(key), inner: id }));
        const inner = { ...(first.inner && { from: first.inner }), ...(second.inner && { to: second.inner }) };
        return { key: undefined, fromNode: first.node, toNode: second.node, [ENDS]: Object.keys(inner).length ? inner : undefined };
    }

    // -- edits --------------------------------------------------------------

    change(action) {
        // The first places are written apart: they are no step of undo.
        const inner = this._parts().filter((part) => part.live && !(part === this.own && this._unwritten().length));
        this._together(inner.reduce((run, { live }) => () => live.change(run), action));
    }

    patch(container, shown, values) {
        if (container === this.nodes && isPlace(shown)) {
            const { pos, size, ...rest } = values;
            return this._together(() => {
                this._writePlaces();
                this.own.live?.patch(this.own.live.nodes, shown, rest);
                pos && this._moveFrame(shown, pos);
            });
        }
        const { key, id } = this._find(shown);
        const part = this._part(key);
        if (!part?.open) {
            return;
        }
        if (container === this.nodes) {
            return this._together(() => {
                part === this.own && this._writePlaces();
                part.live.patch(part.live.nodes, id, { ...values, ...(values.pos && { pos: minus(values.pos, part.offset).map(Math.round) }) });
            });
        }
        const edge = part.content.edges.find((one) => one.id === id);
        if (!edge || !(values.fromNode || values.toNode)) {
            return part.live.patch(part.live.edges, id, values);
        }
        const now = this._ends(key, edge).map((end, side) => {
            const reached = values[["fromNode", "toNode"][side]];
            return reached ? this._endOf(reached) : end;
        });
        const { key: home, ...ends } = this._tied(now, key === undefined);
        this._together(() => {
            home === undefined && this._writePlaces();
            part.live.patch(part.live.edges, id, { ...values, ...(home === key ? ends : { fromNode: edge.fromNode, toNode: edge.toNode }) });
            home === key || this._carry([], [{ kind: "edges", from: { key, id }, to: { key: home, id: newId(), fixed: ends } }]);
        });
    }

    complete(shown, values) {
        const { key, id } = this._find(shown);
        this._part(key)?.live?.complete(id, values);
    }

    move(places) {
        const nodes = Object.keys(places).map((id) => this._node(id)).filter(Boolean);
        const frames = this._framesOf(nodes);
        const cards = Map.groupBy(nodes.filter((node) => !isFixed(node) && !frames.has(node[HOME])), (node) => this._part(node[HOME]));
        this._together(() => {
            (frames.size || cards.has(this.own)) && this._writePlaces();
            this._moveFrames(frames, places);
            cards.forEach((held, part) => part.open && part.live.move(this._raw(part, places, held)));
        });
    }

    /** The parts whose frame is among these nodes: what they hold goes along. */
    _framesOf(nodes) {
        return new Set(nodes.filter((node) => node[FRAME]).map((node) => node[FRAME].part));
    }

    _moveFrames(keys, places) {
        keys.forEach((key) => this._moveFrame(placeId(key), places[placeId(key)]));
    }

    /** These places as the file of the part says them. */
    _raw(part, places, cards) {
        return Object.fromEntries(cards.map(({ id }) => [this._find(id).id, minus(places[id], part.offset)]));
    }

    remove(ids, edgeIds) {
        const [cards, arrows] = [ids.filter((id) => !isPlace(id) && !ofTasks(id)), edgeIds].map((list) => list.map((id) => this._find(id)));
        const gone = new Set(cards.map(spot));
        // Those of the plan that reach a card of another canvas go with it, as those of its own file do.
        const tied = this.own.content.edges.filter((edge) => this._ends(undefined, edge).some((end) => gone.has(spot(end)))).map(({ id }) => ({ key: undefined, id }));
        const of = (list, part) => list.filter(({ key }) => key === part.key).map(({ id }) => id);
        this._together(() => {
            for (const part of this._parts().filter(({ open }) => open)) {
                const [nodes, edges] = [of(cards, part), of([...arrows, ...tied], part)];
                nodes.length + edges.length && part.live.remove(nodes, edges);
            }
            this._removeSources(new Set([...cards, ...arrows, ...tied].map(spot)));
        });
    }

    /** A new card goes in the canvas it says, or the one under its middle, or under the middle of the group that holds it. */
    _destination(node, lead = node) {
        const wanted = node[HOME] === undefined ? null : this._part(node[HOME]);
        return wanted?.open ? wanted : this._goal(lead);
    }

    /** The canvas that would get this card, as its cards say it: none for the plan itself. */
    homeFor(node) {
        return this._destination(node).key;
    }

    /** They keep their ids on this page. */
    add({ nodes = [], edges = [] }) {
        const lead = leading(nodes);
        const homes = new Map(nodes.map((node) => [node.id, this._destination(node, lead.get(node))]));
        const end = (id) => (homes.has(id) ? { key: homes.get(id).key, id } : this._endOf(id));
        const made = new Map();
        const put = (part, kind, item) => {
            made.has(part) || made.set(part, { nodes: [], edges: [] });
            made.get(part)[kind].push(item);
            part === this.own || this._name(part, item.id, item.id);
        };
        for (const node of nodes) {
            const part = homes.get(node.id);
            put(part, "nodes", { ...node, x: node.x - part.offset[0], y: node.y - part.offset[1] });
        }
        for (const edge of edges) {
            const { key, ...ends } = this._tied([end(edge.fromNode), end(edge.toNode)]);
            put(this._part(key), "edges", { ...edge, ...ends });
        }
        this._together(() => {
            made.has(this.own) && this._writePlaces();
            made.forEach((content, part) => part.live?.add(content));
        });
    }

    addNode(node) {
        this.add({ nodes: [node] });
    }

    addEdge(edge) {
        this.add({ edges: [edge] });
    }

    text(shown) {
        const { key, id } = this._find(shown);
        return (!isPlace(shown) && this._part(key)?.live?.text(id)) || null;
    }

    writeText(shown, value) {
        const { key, id } = this._find(shown);
        this.text(shown) && this._part(key).live.writeText(id, value);
    }

    replaceText(shown, value) {
        const { key, id } = this._find(shown);
        this.text(shown) && this._part(key).live.replaceText(id, value);
    }

    isWrittenOn(shown) {
        const { key, id } = this._find(shown);
        return Boolean(this._part(key)?.live?.isWrittenOn(id));
    }

    // -- images and versions --------------------------------------------------

    async addImage(file, x, y) {
        const part = this._under(({ frame, open }) => open && contains(frame, at({ x, y }))) || this.own;
        part === this.own && this._writePlaces();
        return part.live.addImage(file, ...minus([x, y], part.offset));
    }

    copyImage(card, file) {
        const { key, id } = this._find(card.id);
        const part = this._part(key);
        const [x, y] = minus(corner(card), part.offset);
        return part.live.copyImage({ ...card, id, x, y }, file);
    }

    /** From a canvas that shows it: the live service gives an image to those only. */
    image(path, version, size) {
        const shows = ({ live, content }) => live && content.nodes.some(({ file }) => file === path);
        const part = this._parts().find(({ live }) => live?.images.has(path)) || [...this.boards.values()].find(shows) || this.own;
        // An earlier version is one of the plan, around the canvases of now.
        return part.live ? part.live.image(path, part === this.own ? version : undefined, size) : Promise.resolve(null);
    }

    versions(from) {
        return this.own.live ? this.own.live.versions(from) : Promise.resolve({ versions: [], more: false });
    }

    /** The plan of then, around the canvases of now. `plan` is what restore() needs. */
    async version(id) {
        const then = await this.own.live.version(id);
        const places = this._places(then.nodes);
        // A canvas made since keeps its place.
        const since = [...this._places(this.own.content.nodes)].filter(([key]) => !places.has(key)).map(([, place]) => place);
        const plan = { nodes: [...then.nodes, ...since], edges: then.edges };
        const { nodes, edges } = this._view(plan, (node) => node, (part, where) => part.show(where));
        return { nodes, edges, plan };
    }

    restore({ plan }) {
        this._together(() => this.own.live.restore(plan));
    }

    // -- cards that change file -----------------------------------------------

    /** What zoneMoves() gives, for all the files. */
    moves({ host, ...deps }) {
        const [made, started] = [new Map(), new Map()];
        const of = (part) => {
            made.has(part) || made.set(part, zoneMoves({
                ...deps,
                live: { getState: () => part.content, move: (places) => part.live?.move(places) },
                host: { ...host, key: part.host.key, setField: (ask) => this.host.setField({ ...ask, canvas: part.key ?? this.host.plan }) },
            }));
            return made.get(part);
        };
        const find = (shown) => {
            const { key, id } = this._find(shown);
            const part = this._part(key) || this.own;
            return { moves: of(part), part, id };
        };
        const moving = {
            start: () => this._parts().filter((part) => part.live?.getState().ready && !started.has(part)).forEach((part) => started.set(part, of(part).start())),
            stop: (part) => {
                started.get(part)?.();
                started.delete(part);
            },
        };
        return {
            apply: (shown, zone, record, back, before) => {
                const { moves, part, id } = find(shown);
                return moves.apply(id, zone, record, back && minus(back, part.offset), before);
            },
            putAway: (shown, { x, y, ...size }) => {
                const { moves, part, id } = find(shown);
                moves.putAway(id, { ...size, x: x - part.offset[0], y: y - part.offset[1] });
            },
            isMoving: (shown, field) => {
                const { moves, id } = find(shown);
                return moves.isMoving(id, field);
            },
            choosing: (change) => this._parts().filter(({ live }) => live).reduce((run, part) => () => of(part).choosing(run), change)(),
            start: () => {
                this.moving = moving;
                moving.start();
                return () => {
                    [...started.keys()].forEach(moving.stop);
                    this.moving = this.moving === moving ? null : this.moving;
                };
            },
            settle: (places, start, records) => this._drop(places, start, records, of),
        };
    }

    /**
     * Cards let go at these places. One that leaves its canvas goes in the file of the one
     * under it, or of the plan.
     */
    _drop(places, start, records, of) {
        const nodes = Object.keys(places).map((id) => this._node(id)).filter((node) => node && !node[COLUMN]);
        const frames = this._framesOf(nodes);
        const free = nodes.filter((node) => !node[FRAME] && !frames.has(node[HOME]));
        const there = (node) => ({ ...node, x: places[node.id][0], y: places[node.id][1] });
        const [stays, leaves] = [new Map(), []];
        for (const [node, lead] of leading(free.filter((node) => node[HOME] !== TASKS))) {
            const home = this._part(node[HOME]);
            const unmoved = String(places[lead.id]) === String(corner(lead));
            const goal = unmoved || !home.open ? home : this._goal(there(lead), home);
            if (goal !== home) {
                leaves.push({ node, home, goal, alone: node === lead });
            } else if (home.open) {
                stays.set(home, [...(stays.get(home) || []), node]);
            }
        }
        // Those that go back are where the page put them.
        this.again = this.stale = true;
        this._together(() => {
            (frames.size || stays.has(this.own)) && this._writePlaces();
            this._moveFrames(frames, places);
            stays.forEach((held, part) => of(part).settle(this._raw(part, places, held), this._raw(part, start, held), records));
            const cards = leaves.map(({ node, home, goal }) => {
                const [x, y] = minus(places[node.id], goal.offset);
                return { kind: "nodes", from: { key: home.key, id: this._find(node.id).id }, to: { key: goal.key, id: newId(), fixed: { x, y, ord: undefined } } };
            });
            if (cards.length && this._carry(cards)) {
                leaves.filter(({ alone }) => alone).forEach(({ node }) => this._enter(node, records, of));
            }
            free.filter((node) => node[HOME] === TASKS).forEach((node) => this._dropTask(node, there(node), records, of));
        });
    }

    /** A card that comes in a zone of another canvas: its task gets that stage. */
    _enter({ id: shown, [RECORD]: ref }, records, of) {
        const record = ref && records[recordKey(ref)];
        const { key, id } = this._find(shown);
        const { nodes } = this._part(key).content;
        const card = nodes.find((node) => node.id === id);
        for (const zone of record && !record.hidden && card ? linkedZones(nodes, card) : []) {
            zone[ZONE].value === valueOf(record, zone[ZONE].field) || of(this._part(key)).apply(id, zone, record);
        }
    }

    /** A task let go in another column changes in Odoo; let go elsewhere, it gets a card there. */
    _dropTask({ id: shown, [RECORD]: ref }, there, records, of) {
        const record = records[recordKey(ref)];
        if (!record || record.hidden) {
            return;
        }
        if (!contains(this.block.frame, there)) {
            const { [HOME]: _, ...card } = there;
            const made = { ...card, id: newId(), text: named({ [RECORD]: ref }, record) };
            this.addNode(made);
            this._enter(made, records, of);
            return;
        }
        const choose = this.block.drop(shown, there, record);
        choose?.redo() && this.undo.did(choose);
    }

    /** A card or an arrow of a file, unless it is deleted. */
    _item(kind, { key, id }) {
        return this._part(key)?.live?.getState()[kind].find((item) => item.id === id);
    }

    _said(kind, { key, id }) {
        return wordsOf(this._part(key)?.live?.[kind].get(id));
    }

    /**
     * Cards that go from a file to another, with their arrows: { kind, from, to }, each side
     * as { key, id, fixed }, `fixed` being what belongs to its file. The id is always a new one:
     * when two people bring the same card at once, neither replaces the other.
     */
    _carry(cards, arrows = []) {
        const next = new Map(cards.map(({ from, to }) => [spot(from), to]));
        // Arrows of the plan that stay in its file, and reach the cards where they are now.
        const ends = [];
        for (const part of next.size ? new Set([this.own, ...cards.map(({ from }) => this._part(from.key))]) : []) {
            for (const edge of part.content.edges) {
                const was = this._ends(part.key, edge);
                const now = was.map((end) => next.get(spot(end)) || end);
                if (now.some((end, side) => end !== was[side])) {
                    const { key, ...tied } = this._tied(now, part === this.own && edge[ENDS]);
                    if (key === part.key) {
                        ends.push({ id: edge.id, was: { fromNode: edge.fromNode, toNode: edge.toNode, [ENDS]: edge[ENDS] }, now: tied });
                    } else {
                        arrows.push({ kind: "edges", from: { key: part.key, id: edge.id }, to: { key, id: newId(), fixed: tied } });
                    }
                }
            }
        }
        const copies = [...cards, ...arrows];
        const move = { copies, ends, keys: new Set([...copies.flatMap(({ from, to }) => [from.key, to.key]), ...(ends.length ? [undefined] : [])]) };
        const sent = this._send(move, "from", "to");
        sent && this.undo.did({ keys: move.keys, undo: () => this._send(move, "to", "from"), redo: () => this._send(move, "from", "to") });
        return sent;
    }

    /** They show in the other file at once. The first one keeps them until that one is on a disk. */
    _send(move, from, to) {
        if (![...move.keys].every((key) => this._part(key)?.open)) {
            return false;
        }
        const written = new Map();
        const put = (part, kind, item) => {
            written.has(part) || written.set(part, { nodes: [], edges: [] });
            written.get(part)[kind].push(item);
        };
        for (const one of move.copies) {
            const [source, target] = [one[from], one[to]];
            const now = this._item(one.kind, source);
            // Deleted since, by somebody: it stays deleted.
            one.over = !now;
            if (now) {
                const [first, second] = [source, target].map(({ key }) => this._part(key));
                const [said, before] = [source, target].map((side) => this._said(one.kind, side));
                const there = this._item(one.kind, target);
                const hidden = second.away.has(target.id);
                // Where it goes back, somebody wrote on it meanwhile.
                const later = before !== undefined && before !== one.said;
                const theirs = later && there && hidden && said === one.said;
                source.fixed = fixed(now);
                const mine = first.shown(source.id);
                second.away.delete(target.id);
                if ((later && !theirs) || (there && !hidden)) {
                    // Both have other words: both stay.
                    target.id = newId();
                }
                const other = second.shown(target.id);
                first.away.set(source.id, mine);
                this._name(second, target.id, mine);
                this._name(first, source.id, other);
                put(second, one.kind, { ...(theirs ? there : now), ...target.fixed, id: target.id });
                // What the one that goes away says: _finish() lets it go only as long as it says that.
                one.said = said;
            }
        }
        for (const { id, was, now } of move.ends) {
            const edge = this._item("edges", { key: undefined, id });
            edge && put(this.own, "edges", { ...edge, ...(from === "from" ? now : was) });
        }
        written.has(this.own) && this._writePlaces();
        written.forEach((content, part) => part.live.put(content));
        clearTimeout(move.later);
        Object.assign(move, { from, to, told: false, disks: [...written.keys()].map(onDisk) });
        // The last one sent comes last, see _follows().
        this.waiting.delete(move);
        this.waiting.add(move);
        this._changed();
        return written.size > 0;
    }

    /** Goes on with the cards on their way. */
    _settle() {
        for (const move of [...this.waiting]) {
            this._hold(() => this._finish(move));
        }
        if (this.left && !this.waiting.size) {
            this._parts().forEach((part) => this._leave(part));
        }
    }

    /** It is back in its first file on this page. */
    _back(one, side) {
        one.over = true;
        const part = this._part(one[side].key);
        if (part) {
            part.away.delete(one[side].id);
            part.turn++;
        }
        this.stale = true;
    }

    /** What this person deletes in its new file goes from the first one too, instead of coming back. */
    _removeSources(gone) {
        for (const { copies, from, to } of this.waiting) {
            for (const one of copies.filter((one) => !one.over && gone.has(spot(one[to])))) {
                const id = [one[from].id];
                this._part(one[from].key)?.live?.remove(one.kind === "nodes" ? id : [], one.kind === "edges" ? id : [], BACK);
                this._back(one, from);
            }
        }
    }

    /**
     * Takes the cards away from their first file, once the other one is on the disk of the
     * server. In doubt, a card stays in both: a second one is better than a word lost.
     */
    _finish(move) {
        const { from, to } = move;
        const going = () => move.copies.filter(({ over }) => !over);
        if (this._follows(move)) {
            return;
        }
        const lives = [...move.keys].map((key) => this._part(key)?.live);
        if (lives.some((live) => !live || live.refused)) {
            going().forEach((one) => this._back(one, from));
        } else if (!move.disks.every((done) => done()) || !lives.every((live) => live.getState().ready)) {
            return;
        }
        for (const one of going()) {
            const [first, second] = [from, to].map((side) => this._item(one.kind, one[side]));
            const [said, there] = [from, to].map((side) => this._said(one.kind, one[side]));
            if (first && second && said !== one.said && there === one.said) {
                // Somebody still wrote on the first one: the other says it too.
                const part = this._part(one[to].key);
                part.live.put({ [one.kind]: [{ ...first, ...fixed(second), id: second.id }] });
                one.said = said;
                move.disks.push(onDisk(part));
            } else if (!first || !second || said !== one.said) {
                this._back(one, from);
            }
        }
        const cards = () => going().filter(({ kind }) => kind === "nodes");
        const reached = new Set(cards().flatMap((one) => this._reached(one[from])));
        cards().filter((one) => reached.has(spot(one[from]))).forEach((one) => this._back(one, from));
        if (!going().length) {
            this.waiting.delete(move);
            return;
        }
        if (going().some((one) => this._part(one[from].key).live.isWrittenOn(one[from].id)) || !move.disks.every((done) => done())) {
            return;
        }
        if (move.told !== true) {
            move.told || this._moveComments(move, cards());
            return;
        }
        this.waiting.delete(move);
        for (const [key, all] of Map.groupBy(going(), (one) => one[from].key)) {
            const of = (kind) => all.filter((one) => one.kind === kind).map((one) => one[from].id);
            this._part(key).live.remove(of("nodes"), of("edges"), BACK);
            all.forEach((one) => this._back(one, from));
        }
    }

    /** Whether an earlier move still brings these cards where this one takes them from. */
    _follows(move) {
        const mine = new Set(move.copies.map((one) => spot(one[move.from])));
        const earlier = [...this.waiting].slice(0, [...this.waiting].indexOf(move));
        return earlier.some(({ copies, to }) => copies.some((one) => !one.over && mine.has(spot(one[to]))));
    }

    /** The ends of the arrows that somebody drew meanwhile to a card on its way, in its first file. */
    _reached(end) {
        const parts = new Set([this.own, this._part(end.key)]);
        return [...parts].flatMap((part) => part.content.edges.filter(({ id }) => !part.away.has(id)).flatMap((edge) => this._ends(part.key, edge).map(spot))).filter((one) => one === spot(end));
    }

    /** The discussions on these cards follow them, before the first file lets the cards go. */
    async _moveComments(move, cards) {
        const { from, to } = move;
        move.told = "asked";
        const canvas = ({ key }) => key ?? this.host.plan;
        const ask = () => Promise.all(
            [...Map.groupBy(cards, (one) => `${one[from].key}>${one[to].key}`).values()].map((all) =>
                this.host.moveComments(canvas(all[0][from]), canvas(all[0][to]), Object.fromEntries(all.map((one) => [one[from].id, one[to].id])))
            )
        );
        // After those of before: an undo sends them back.
        const asked = (move.asked = (move.asked || Promise.resolve()).catch(() => {}).then(ask));
        const failed = await asked.then(() => null, (error) => error);
        if (!this.waiting.has(move) || move.asked !== asked) {
            return;
        }
        if (failed && !failed.refused) {
            move.later = setTimeout(() => {
                move.told = false;
                this._changed();
            }, PAUSE);
            return;
        }
        failed && move.copies.filter(({ over }) => !over).forEach((one) => this._back(one, from));
        move.told = true;
        this._changed();
    }

    // -- people ---------------------------------------------------------------

    /** Each room hears what concerns its own file, as a page of that canvas alone says it. */
    share(values) {
        if (this.left) {
            return;
        }
        const { cursor, drag, editing } = values;
        const under = cursor && this._under(({ frame, key }) => key !== TASKS && contains(frame, at(cursor)));
        const written = editing ? this._find(editing) : null;
        const dragged = Object.entries(drag || {}).filter(([id]) => this._node(id));
        // A frame says enough for all it holds.
        const frames = this._framesOf(dragged.map(([id]) => this._node(id)));
        const held = Map.groupBy(dragged.filter(([id]) => !frames.has(this._node(id)[HOME])), ([id]) => this._find(id).key);
        for (const part of this._parts().filter(({ live }) => live)) {
            const { key, live, offset } = part;
            const cards = held.get(key)?.map(([id, place]) => [this._find(id).id, minus(place, offset)]);
            const here = cursor && (part === this.own || part === under) ? { x: cursor.x - offset[0], y: cursor.y - offset[1] } : null;
            const says = {
                ...("cursor" in values && { cursor: here }),
                ...("view" in values && part === this.own && { view: values.view }),
                ...("drag" in values && { drag: cards ? Object.fromEntries(cards) : null }),
                ...("editing" in values && { editing: written && written.key === key ? written.id : null }),
            };
            const before = live.awareness.getLocalState() || {};
            Object.keys(says).some((name) => JSON.stringify(says[name]) !== JSON.stringify(before[name] ?? null)) && live.share(says);
        }
    }

    _moved(part, { added, updated, removed }) {
        const { live } = part;
        const who = (id) => (id === live.doc.clientID ? this.me : live.awareness.getStates().get(id)?.plan ?? id);
        this.watchers.forEach((listener) => listener({ added: added.map(who), updated: updated.map(who), removed: removed.map(who) }));
        // Somebody may just have finished writing on a card that changes file.
        this.waiting.size && this._changed();
    }

    /** Everybody once: who has the plan open is in the room of each canvas too. */
    _people() {
        const people = new Map();
        for (const part of this._parts().filter(({ live }) => live)) {
            for (const [client, state] of part.live.awareness.getStates()) {
                const id = client === part.live.doc.clientID ? this.me : state.plan ?? client;
                const [known, says] = [people.get(id), this._says(part, state)];
                people.set(id, known ? { ...known, cursor: known.cursor || says.cursor, editing: known.editing || says.editing, drag: known.drag || says.drag ? { ...known.drag, ...says.drag } : null } : says);
            }
        }
        return people;
    }

    /** What somebody shares in the room of a part, as the plan shows it. */
    _says(part, state) {
        const { nodes } = this.state;
        if (this.heard.get(state)?.nodes !== nodes) {
            const { cursor, view, drag, editing } = state;
            const moved = (rect) => rect && { ...rect, x: rect.x + part.offset[0], y: rect.y + part.offset[1] };
            const places = Object.entries(drag || {}).flatMap(([id, place]) => (part === this.own && isPlace(id) ? this._carried(id, place) : [[part.shown(id), plus(place, part.offset)]]));
            const says = { ...state, cursor: moved(cursor), ...(view && { view: moved(view) }), editing: editing && part.shown(editing), drag: drag && Object.fromEntries(places) };
            this.heard.set(state, { nodes, says });
        }
        return this.heard.get(state).says;
    }

    /** The places of all that a frame holds, when somebody drags it. */
    _carried(id, [x, y]) {
        const frame = this._node(id);
        const held = frame ? this.state.nodes.filter((node) => node === frame || node[HOME] === frame[FRAME].part) : [];
        return held.map((node) => [node.id, [node.x + x - frame.x, node.y + y - frame.y]]);
    }

    // -- for the host, see hostOf() -------------------------------------------

    /** The tasks on the cards of each canvas that is here whole. */
    tasksShown() {
        const parts = this._parts().filter((part) => part.live?.getState().ready && !part.closed);
        const of = ({ content, away }) => [...new Set(content.nodes.filter((node) => isRecord(node) && node[RECORD].model === TASK && !away.has(node.id)).map((node) => node[RECORD].id))];
        return Object.fromEntries(parts.map((part) => [part.key ?? this.host.plan, of(part)]));
    }

    /** The canvases on the screen, the plan first. */
    canvases() {
        return this._parts().filter(({ live, denied }) => live && !denied).map(({ key }) => key ?? this.host.plan);
    }

    /** A comment where it shows on the plan, also when its canvas moves or its card changes file. */
    commentShown(comment) {
        const part = this.boards.get(comment.canvas) || this.own;
        const { card, x, y } = comment;
        return {
            ...comment,
            get card() {
                return card && (part.away.get(card) || part.shown(card));
            },
            get x() {
                return card ? x : x + part.offset[0];
            },
            get y() {
                return card ? y : y + part.offset[1];
            },
        };
    }

    /** The canvas that keeps a comment, and where on it. */
    commentPlace({ card, x, y }) {
        if (card) {
            const { key, id } = this._endOf(card);
            return { canvas: key === undefined || key === TASKS ? this.host.plan : key, card: id, x, y };
        }
        const under = this._under(({ frame, key }) => key !== TASKS && contains(frame, at({ x, y })));
        // Without a plan, on the first canvas.
        const part = under || (this.host.plan ? this.own : [...this.boards.values()].find(({ live }) => live)) || this.own;
        const [left, top] = minus([x, y], part.offset);
        return { canvas: part.key ?? this.host.plan, card, x: left, y: top };
    }
}

/** What App.jsx and its hooks ask, with the ids and the places of the page. */
export function hostOf(live, host) {
    return {
        ...host,
        readRecords: (refs, complete) => host.readCards(refs, complete ? live.tasksShown() : false),
        readComments: async () => {
            // Somebody may open the project and none of its canvases: Odoo then refuses to look.
            const canvases = live.canvases();
            const comments = canvases.length ? await host.readComments(canvases) : [];
            return comments.map((comment) => live.commentShown(comment));
        },
        addComment: ({ name, ...where }) => host.addComment({ name, ...live.commentPlace(where) }),
        setField: (ask) => host.setField({ ...ask, canvas: live.canvases()[0] }),
    };
}
