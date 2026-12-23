// The editor against the real service: whatever breaks, nothing written is lost.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test, { after, before } from "node:test";
import { fileURLToPath } from "node:url";

const here = fileURLToPath(new URL(".", import.meta.url));
const python = process.env.USL_KNOWLEDGE_PYTHON || join(here, "../../../services/usl-knowledge-live/.venv/bin/python");
const skip = !existsSync(python) && "no Python environment for the live service";
const PORT = Number(process.env.PORT || 8197);
const wait = (ms) => new Promise((done) => setTimeout(done, ms));

globalThis.window = new EventTarget();
globalThis.createImageBitmap = async () => ({ width: 100, height: 50 });
const { LiveCanvas, seed } = await import("../src/live.js");
LiveCanvas.patience = 1500;

/** What a device keeps, without a browser. A closed tab leaves it as it is. */
class Device {
    rows = { changes: new Map(), images: new Map() };
    next = 1;
    claims = new Map();
    /** One page at a time, like the locks of a browser. */
    claim(canvas, tab, { now, signal } = {}) {
        const name = `${canvas}/${tab}`;
        const before = this.claims.get(name);
        if (now && before) {
            return Promise.resolve(null);
        }
        return new Promise((answer) => {
            const mine = Promise.resolve(before).then(
                () => new Promise((release) => (signal?.aborted ? release() : answer(release)))
            );
            this.claims.set(name, mine);
            mine.then(() => this.claims.get(name) === mine && this.claims.delete(name));
        });
    }
    async read(canvas) {
        const of = (store) => [...this.rows[store].values()].filter((row) => row.canvas === canvas).map((row) => structuredClone(row));
        return { changes: of("changes"), images: of("images") };
    }
    async add(store, row) {
        const n = this.next++;
        this.rows[store].set(n, structuredClone({ ...row, n }));
        return n;
    }
    async remove(store, ids) {
        ids.forEach((id) => this.rows[store].delete(id));
    }
    get empty() {
        return !this.rows.changes.size && !this.rows.images.size;
    }
}

let folder;
let server;
async function up() {
    const environment = {
        ...process.env, USL_KNOWLEDGE_ROOT: join(folder, "files"), USL_KNOWLEDGE_STATE: join(folder, "state"),
        GIT_COMMITTER_NAME: "Test", GIT_COMMITTER_EMAIL: "test@example.com",
    };
    server = spawn(python, [join(here, "service.py"), String(PORT)], { env: environment, stdio: ["ignore", "ignore", "inherit"] });
    for (let i = 0; i < 200; i++) {
        try {
            return await fetch(`http://127.0.0.1:${PORT}/healthz`);
        } catch {
            await wait(50);
        }
    }
    throw new Error("The service did not start");
}
/** Not a clean stop: what the service only had in memory is gone. */
async function crash() {
    const gone = new Promise((done) => server.once("exit", done));
    server.kill("SIGKILL");
    await gone;
}

class Tab {
    constructor(person, canvas, device = new Device()) {
        Object.assign(this, { person, canvas, device, offline: false });
        this.host = {
            key: `${person}/${canvas}`,
            keep: device,
            user: { name: person },
            openSession: async () => {
                if (this.offline) {
                    throw new Error("offline");
                }
                const token = `${person}.${canvas}`;
                return { url: `ws://127.0.0.1:${PORT}/live`, http: `http://127.0.0.1:${PORT}/`, token };
            },
            onReset: (carried) => this.open(carried),
        };
        this.open();
    }
    open(carried) {
        const old = this.live;
        this.live = new LiveCanvas(this.host, carried);
        old?.end();
    }
    cut() {
        this.offline = true;
        this.live.socket?.close();
    }
    /** Cut, and known to be: images are not sent either. */
    async away() {
        this.cut();
        await this.until((state) => state.link === "offline", "still online");
    }
    back() {
        this.offline = false;
        this.live.retry = 0;
        this.live._connect();
    }
    /** The browser is killed: only the device remains. */
    async kill() {
        await wait(5);
        this.live.onEnd = null;
        this.live.end();
    }
    get nodes() {
        return Object.fromEntries(this.live.getState().nodes.map((node) => [node.id, node]));
    }
    async until(done, why) {
        for (let i = 0; i < 400; i++) {
            if (done(this.live.getState(), this)) {
                return this;
            }
            await wait(25);
        }
        const { nodes, edges, ...state } = this.live.getState();
        const held = this.live.pending.map(({ epoch, at, stored }) => ({ epoch, at, stored }));
        const { sent, answered, epoch, closed, opening, socket } = this.live;
        assert.fail(`${this.person}: ${why} ${JSON.stringify({ state, held, sent, answered, epoch, closed, opening, socket: socket?.readyState })}`);
    }
    ready() {
        return this.until((state) => state.ready && state.canWrite && state.link === "live", "never ready");
    }
    saved() {
        return this.until((state) => state.ready && state.saved && state.link === "live", "never saved");
    }
    note(id, text) {
        this.live.addNode({ id, type: "text", text, x: 0, y: 0, width: 100, height: 50 });
    }
}
const png = (name) => new File([name], name, { type: "image/png" });
const warned = () => {
    const leaving = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(leaving);
    return leaving.defaultPrevented;
};
const written = async (canvas) => {
    const { nodes, edges } = JSON.parse(await readFile(join(folder, "files", `${canvas}.canvas`), "utf8"));
    return { nodes: Object.fromEntries(nodes.map((node) => [node.id, node])), edges };
};

before(async () => {
    if (!skip) {
        folder = await mkdtemp(join(tmpdir(), "usl-canvas-"));
        await up();
    }
});
after(async () => {
    if (!skip) {
        await crash();
        await rm(folder, { recursive: true, force: true });
    }
});

test("what is written on a canvas just made reaches the server", { skip }, async () => {
    const device = new Device();
    const nodes = [1, 2].map((at) => ({ id: `n${at}`, type: "text", text: `card ${at}`, x: at * 300, y: 0, width: 260, height: 90 }));
    await (await seed({ nodes }, device))("anna/seeded");
    // The live service is away at first, and the page is closed meanwhile.
    const early = new Tab("anna", "seeded", device);
    await early.away();
    await early.kill();
    const tab = await new Tab("anna", "seeded", device).ready();
    await tab.saved();
    assert.deepEqual(Object.values(tab.nodes).map(({ text, x, width }) => [text, x, width]), [["card 1", 300, 260], ["card 2", 600, 260]]);
    const reader = await new Tab("bob", "seeded").ready();
    assert.deepEqual(Object.keys(reader.nodes).sort(), ["n1", "n2"]);
    assert.ok(device.empty);
    [tab, reader].forEach(({ live }) => live.end());
});

test("a cut too short to be seen still counts as a new visit", { skip }, async () => {
    const tab = await new Tab("Anna", "short").ready();
    const { visits } = tab.live.getState();
    const seen = new Set();
    tab.live.subscribe(() => seen.add(tab.live.getState().link));
    tab.live.socket.close();
    await tab.until((state) => state.visits > visits, "no new visit");
    assert.ok(!seen.has("offline"), "the page showed the cut");
    await tab.kill();
});

test("a tab closed offline sends everything at the next visit, once", { skip }, async () => {
    let tab = await new Tab("anna", "closed").ready();
    tab.note("a", "before");
    await tab.saved();
    tab.cut();
    tab.live.writeText("a", "before, and offline");
    tab.note("b", "new");
    tab.live.addEdge({ id: "e", fromNode: "a", toNode: "b" });
    await tab.live.addImage(new File(["png"], "Été à la mer.png", { type: "image/png" }), 5, 5);
    assert.equal(tab.live.getState().saved, false);
    await tab.kill();
    assert.equal((await written("closed")).nodes.a.text, "before");

    tab = await new Tab("anna", "closed", tab.device).ready();
    await tab.saved();
    const { nodes, edges } = await written("closed");
    assert.deepEqual([nodes.a.text, nodes.b.text, edges.length, Object.keys(nodes).length], ["before, and offline", "new", 1, 3]);
    const image = Object.values(nodes).find((node) => node.type === "file").file;
    assert.match(image, /^images\/Été-à-la-mer-[0-9a-f]{16}\.png$/);
    assert.equal(await readFile(join(folder, "files", image), "utf8"), "png");
    assert.ok(tab.device.empty);
    tab.live.end();
});

test("leaving the canvas offline still sends it when the network is back", { skip }, async () => {
    const tab = await new Tab("anna", "left").ready();
    tab.cut();
    tab.note("a", "typed, then gone elsewhere");
    tab.live.close();
    assert.equal(tab.live.closed, false);
    tab.back();
    for (let i = 0; i < 200 && !tab.live.closed; i++) {
        await wait(25);
    }
    assert.ok(tab.live.closed && tab.device.empty);
    assert.equal((await written("left")).nodes.a.text, "typed, then gone elsewhere");
});

test("the server loses its history: waiting changes are written on the new one", { skip }, async () => {
    const [anna, bob] = await Promise.all([new Tab("anna", "lost").ready(), new Tab("bob", "lost").ready()]);
    anna.note("shared", "one");
    anna.note("deleted", "old");
    anna.note("kept", "old");
    await anna.saved();
    await bob.until(() => bob.nodes.kept, "missing");
    anna.cut();
    bob.cut();
    anna.live.writeText("shared", "one, by Anna");
    anna.note("new", "Anna");
    anna.live.remove(["deleted", "kept"], []);
    const closed = anna.device;
    await anna.kill();
    bob.live.writeText("shared", "one, by Bob");
    bob.live.writeText("kept", "old, and changed");
    await crash();
    await rm(join(folder, "state"), { recursive: true });
    await up();
    bob.back();
    await bob.saved();
    const again = await new Tab("anna", "lost", closed).ready();
    await again.saved();
    const { nodes } = await written("lost");
    assert.deepEqual(Object.values(nodes).map((node) => node.text).sort(), ["Anna", "old, and changed", "one, by Anna", "one, by Bob"]);
    [again, bob].forEach((tab) => tab.live.end());
});

test("a connection that died without a word is replaced", { skip }, async () => {
    const tab = await new Tab("anna", "silent").ready();
    // Like a laptop that slept: it still looks open, and nothing goes through.
    tab.live.socket.send = () => {};
    tab.note("a", "sent into the void");
    await tab.saved();
    assert.equal((await written("silent")).nodes.a.text, "sent into the void");
    tab.live.end();
});

test("a note deleted by one and written by another stays, in any order", { skip }, async () => {
    for (const [canvas, first] of [["race1", "deleter"], ["race2", "writer"]]) {
        const [deleter, writer] = await Promise.all([new Tab("anna", canvas).ready(), new Tab("bob", canvas).ready()]);
        deleter.note("n", "idea");
        deleter.note("m", "other");
        deleter.live.addEdge({ id: "e", fromNode: "n", toNode: "m" });
        await deleter.saved();
        await writer.until((state) => state.edges.length, "missing");
        deleter.cut();
        writer.cut();
        deleter.live.remove(["n"], []);
        writer.live.writeText("n", "idea, finished");
        const order = first === "deleter" ? [deleter, writer] : [writer, deleter];
        for (const tab of order) {
            tab.back();
            await tab.saved();
        }
        await deleter.until(() => deleter.nodes.n?.text === "idea, finished", "lost what was written");
        await writer.saved();
        const { nodes, edges } = await written(canvas);
        assert.deepEqual([nodes.n.text, edges.length], ["idea, finished", 1], first);
        // Seen by the person who deletes: it does go, and Undo brings it back whole.
        deleter.live.undo.stopCapturing();
        deleter.live.remove(["n"], []);
        await writer.until(() => !writer.nodes.n, "came back");
        await deleter.saved();
        assert.ok(!(await written(canvas)).nodes.n);
        deleter.live.undo.undo();
        await writer.until((state) => writer.nodes.n?.text === "idea, finished" && state.edges.length, "not brought back");
        [deleter, writer].forEach((tab) => tab.live.end());
    }
});

test("a new note deleted before the server confirmed it keeps what somebody else wrote", { skip }, async () => {
    const [anna, bob] = await Promise.all([new Tab("anna", "fresh").ready(), new Tab("bob", "fresh").ready()]);
    anna.note("n", "idea");
    await bob.until(() => bob.nodes.n, "missing");
    anna.cut();
    assert.ok(anna.live.pending.length, "already confirmed, the test proves nothing");
    anna.live.remove(["n"], []);
    bob.live.writeText("n", "idea, by Bob");
    await bob.saved();
    anna.back();
    await anna.saved();
    await anna.until(() => anna.nodes.n?.text === "idea, by Bob", "lost what Bob wrote");
    [anna, bob].forEach((tab) => tab.live.end());
});

test("what somebody adds offline to a note stays outside the link of its task", { skip }, async () => {
    for (const [before, after] of [["[Client] Plan", "[Client ABC] Plan"], ["Call (Anna)", "Call (Anna ABC)"], ["[ ] ABC", "[x] ABC, today"]]) {
        const canvas = `task${after.length}`;
        const [anna, bob] = await Promise.all([new Tab("anna", canvas).ready(), new Tab("bob", canvas).ready()]);
        anna.note("n", before);
        await anna.saved();
        await bob.until(() => bob.nodes.n, "missing");
        bob.cut();
        bob.live.writeText("n", after);
        const link = "[Client Plan](https://odoo.test/odoo/project.task/9)";
        anna.live.replaceText("n", link);
        await anna.saved();
        bob.back();
        await bob.saved();
        await anna.until(() => anna.nodes.n.text !== link, "lost what Bob wrote");
        assert.ok(anna.nodes.n.text.includes(link), anna.nodes.n.text);
        [anna, bob].forEach((tab) => tab.live.end());
    }
});

test("nothing is written on a canvas received in part", { skip }, async () => {
    const [anna, bob] = await Promise.all([new Tab("anna", "part").ready(), new Tab("bob", "part").ready()]);
    anna.note("n", "one");
    await anna.saved();
    await bob.until(() => bob.nodes.n, "missing");
    bob.live.writeText("n", "one, two");
    await anna.until(() => anna.nodes.n.text === "one, two", "missing");
    anna.cut();
    anna.live.writeText("n", "one, two, three");
    await anna.kill();
    const again = new Tab("anna", "part", anna.device);
    const partial = [];
    again.live.subscribe(() => again.live.getState().canWrite && partial.push(again.nodes.n?.text));
    await again.saved();
    await again.until(() => again.nodes.n?.text === "one, two, three", "lost");
    assert.deepEqual([...new Set(partial)], ["one, two, three"]);
    [again, bob].forEach((tab) => tab.live.end());
});

test("undoing one's own note keeps what somebody else wrote on it", { skip }, async () => {
    const [anna, bob] = await Promise.all([new Tab("anna", "undo").ready(), new Tab("bob", "undo").ready()]);
    anna.note("n", "idea");
    await anna.saved();
    await bob.until(() => bob.nodes.n, "missing");
    anna.live.undo.undo();
    await bob.until(() => !bob.nodes.n, "still there");
    anna.live.undo.redo();
    await bob.until(() => bob.nodes.n?.text === "idea", "not back");
    anna.cut();
    bob.live.writeText("n", "idea, by Bob");
    await bob.saved();
    anna.live.undo.undo();
    anna.back();
    await anna.until(() => anna.nodes.n?.text === "idea, by Bob", "lost what Bob wrote");
    [anna, bob].forEach((tab) => tab.live.end());
});

test("undoing one's own note never hides what somebody else added to it", { skip }, async () => {
    for (const add of [(bob) => bob.live.writeText("n", "idea, a page by Bob"), (bob) => bob.live.addEdge({ id: "e", fromNode: "n", toNode: "m" })]) {
        const canvas = `undo${add.length}${String(add).length}`;
        const [anna, bob] = await Promise.all([new Tab("anna", canvas).ready(), new Tab("bob", canvas).ready()]);
        bob.note("m", "other");
        await anna.until(() => anna.nodes.m, "missing");
        anna.note("n", "idea");
        // At once, so that Undo takes the words and the note together.
        anna.live.writeText("n", "idea and more");
        await bob.until(() => bob.nodes.n?.text === "idea and more", "missing");
        anna.live.undo.undo();
        assert.ok(!anna.nodes.n, "Undo no longer works");
        anna.live.undo.redo();
        await anna.saved();
        await bob.until(() => bob.nodes.n?.text === "idea and more", "not back");
        add(bob);
        const seen = JSON.stringify(bob.live.getState().edges) + bob.nodes.n.text;
        await anna.until((state) => JSON.stringify(state.edges) + anna.nodes.n.text === seen, "missing");
        anna.live.undo.undo();
        assert.ok(anna.nodes.n, "hidden");
        await anna.saved();
        await wait(200);
        assert.ok((await written(canvas)).nodes.n && bob.nodes.n);
        [anna, bob].forEach((tab) => tab.live.end());
    }
});

test("an arrow deleted by one and changed by another stays, in any order", { skip }, async () => {
    for (const [canvas, what, first] of [["l1", "arrow", 0], ["l2", "arrow", 1], ["l3", "card", 0], ["l4", "card", 1], ["l5", "new", 0], ["l6", "new", 1], ["l7", "end", 0], ["l8", "end", 1]]) {
        const changed = (edge) => (what === "end" ? edge.toNode === "c" : edge.label === "why");
        const [anna, bob] = await Promise.all([new Tab("anna", canvas).ready(), new Tab("bob", canvas).ready()]);
        anna.note("a", "A");
        anna.note("b", "B");
        anna.note("c", "C");
        anna.live.addEdge({ id: "e", fromNode: "a", toNode: "b" });
        await anna.saved();
        await bob.until((state) => state.edges.length, "missing");
        anna.cut();
        bob.cut();
        const change = what === "end" ? { toNode: "c" } : { label: "why" };
        what === "new" ? bob.live.addEdge({ id: "new", fromNode: "b", toNode: "a", label: "why" }) : bob.live.patch(bob.live.edges, "e", change);
        ["arrow", "end"].includes(what) ? anna.live.remove([], ["e"]) : anna.live.remove(["b"], []);
        for (const tab of first ? [bob, anna] : [anna, bob]) {
            tab.back();
            await tab.saved();
        }
        await anna.until((state) => anna.nodes.b && state.edges.some(changed), `lost the change: ${what} ${first}`);
        await bob.saved();
        assert.ok((await written(canvas)).edges.some(changed), `${what} ${first}`);
        [anna, bob].forEach((tab) => tab.live.end());
    }
});

test("images added together are all sent, also behind one that is refused", { skip }, async () => {
    const tab = await new Tab("anna", "images").ready();
    const http = tab.live._http.bind(tab.live);
    tab.live._http = (path, options) => (path.includes("bad") ? Promise.reject(new Error("413")) : http(path, options));
    await Promise.all(["bad.png", "one.png", "two.png"].map((name) => tab.live.addImage(png(name), 0, 0)));
    await tab.until(() => tab.live.images.size === 1 && !tab.live.sending, "not sent");
    assert.equal(tab.live.getState().saved, false);
    // The timer that tries again outlives an upload that takes longer.
    tab.live._http = http;
    await tab.saved();
    for (const { file } of Object.values((await written("images")).nodes)) {
        assert.ok(existsSync(join(folder, "files", file)), file);
    }
    tab.live.end();
});

test("it says so while the device refuses one thing, whatever else it keeps", { skip }, async () => {
    const device = new Device();
    const add = device.add.bind(device);
    const full = { images: true, changes: false };
    device.add = async (store, row) => (full[store] ? Promise.reject(new Error("full")) : add(store, row));
    const tab = await new Tab("anna", "refused", device).ready();
    await tab.away();
    await tab.live.addImage(png("a.png"), 0, 0);
    await wait(20);
    assert.ok(!tab.live.getState().kept && warned());
    tab.back();
    await tab.saved();
    assert.ok(tab.live.getState().kept && !warned());
    // A change refused is kept again with the next one, which builds on it.
    tab.cut();
    full.changes = true;
    tab.note("n", "one");
    await tab.until((state) => !state.kept, "says it is kept");
    full.changes = false;
    tab.live.writeText("n", "one, two");
    await tab.until((state) => state.kept, "not kept");
    await tab.kill();
    const again = await new Tab("anna", "refused", device).ready();
    await again.saved();
    assert.equal((await written("refused")).nodes.n.text, "one, two");
    again.live.end();
});

test("it does not say kept before the device has it", { skip }, async () => {
    const device = new Device();
    const tab = await new Tab("anna", "writing", device).ready();
    await tab.away();
    const add = device.add.bind(device);
    const waiting = [];
    device.add = (store, row) => new Promise((done) => waiting.push(() => done(add(store, row))));
    for (const change of [() => tab.note("n", "an hour of work"), () => tab.live.addImage(png("a.png"), 0, 0)]) {
        await change();
        await wait(50);
        while (waiting.length) {
            assert.ok(!tab.live.getState().kept && warned());
            waiting.shift()();
            await wait(5);
        }
        assert.ok(tab.live.getState().kept && !warned());
    }
    tab.live.end();
});

test("one person writes on a note in two tabs: both texts stay", { skip }, async () => {
    const two = async (canvas) => {
        const one = await new Tab("anna", canvas).ready();
        one.note("n", "start");
        await one.saved();
        const other = await new Tab("anna", canvas, one.device).ready();
        await other.until(() => other.nodes.n, "missing");
        await Promise.all([one.away(), other.away()]);
        one.live.writeText("n", "start, first tab");
        other.live.writeText("n", "start, second tab");
        await Promise.all([one.kill(), other.kill()]);
        return one;
    };
    const texts = (nodes) => Object.values(nodes).map(({ text }) => text).sort();
    // The server lost its history.
    const lost = await two("tabs");
    await crash();
    await rm(join(folder, "state"), { recursive: true });
    await up();
    const again = await new Tab("anna", "tabs", lost.device).ready();
    await again.saved();
    assert.deepEqual(texts((await written("tabs")).nodes), ["start, first tab", "start, second tab"]);
    assert.ok(lost.device.empty);
    again.live.end();
    // The person lost access.
    const { host, device } = await two("tabs-denied");
    const [[, canvas]] = await new Promise((done) => {
        const openSession = async () => Promise.reject(Object.assign(new Error("no"), { denied: true }));
        new LiveCanvas({ ...host, openSession, onEnd: async (live) => (await live.forgetWaiting(), done(live.waitingFiles("mine"))) }).close();
    });
    assert.deepEqual(texts(JSON.parse(canvas).nodes), ["start, first tab", "start, second tab"]);
    assert.ok(device.empty);
});

test("a tab that stops leaves what it did not send to one still open", { skip }, async () => {
    const one = await new Tab("anna", "heir").ready();
    await one.away();
    one.note("n", "written in the tab that stops");
    await wait(5);
    // While that tab lives, its changes are its own: two would write them twice.
    const other = await new Tab("anna", "heir", one.device).ready();
    await wait(50);
    assert.ok(!other.nodes.n && !other.live.pending.length);
    await one.kill();
    await other.until(() => other.nodes.n, "nobody sent it");
    await other.saved();
    assert.equal((await written("heir")).nodes.n.text, "written in the tab that stops");
    assert.ok(one.device.empty);
    other.live.end();
});

test("a note deleted before the waiting text comes in stays", { skip }, async (t) => {
    const bob = await new Tab("bob", "late").ready();
    bob.note("n", "start");
    await bob.saved();
    const one = await new Tab("anna", "late").ready();
    await one.until(() => one.nodes.n, "missing");
    await one.away();
    one.live.writeText("n", "start, and an hour of work");
    await wait(5);
    const other = await new Tab("anna", "late", one.device).ready();
    await other.until(() => other.nodes.n, "missing");
    bob.live.remove(["n"], []);
    await bob.saved();
    await other.until(() => !other.nodes.n, "still there");
    // The tab that stops leaves its text to one that saw the note go.
    await one.kill();
    await other.until(() => other.nodes.n, "the text is lost");
    await other.saved();
    assert.equal((await written("late")).nodes.n.text, "start, and an hour of work");
    // A slow device answers after the canvas came.
    await other.away();
    other.live.writeText("n", "start, and two hours of work");
    await other.kill();
    bob.live.remove(["n"], []);
    await bob.saved();
    const read = one.device.read.bind(one.device);
    one.device.read = async (canvas) => (await wait(400), read(canvas));
    t.after(() => (LiveCanvas.reading = reading));
    const { reading } = LiveCanvas;
    LiveCanvas.reading = 50;
    const again = await new Tab("anna", "late", one.device).ready();
    await again.until(() => again.nodes.n, "the text is lost");
    await again.saved();
    assert.equal((await written("late")).nodes.n.text, "start, and two hours of work");
    [bob, again].forEach((tab) => tab.live.end());
});

test("a device that never answers costs one write for each change", { skip }, async () => {
    const device = new Device();
    let asked = 0;
    device.add = () => (asked++, new Promise(() => {}));
    const tab = await new Tab("anna", "silent", device).ready();
    await tab.away();
    tab.note("n", "");
    for (let i = 1; i <= 300; i++) {
        tab.live.writeText("n", "a".repeat(i));
        await null;
    }
    await wait(5);
    assert.equal(asked, tab.live.pending.length);
    assert.ok(!tab.live.getState().kept && warned());
    tab.back();
    await tab.saved();
    assert.equal((await written("silent")).nodes.n.text.length, 300);
    tab.live.end();
});

test("coming back to a canvas shows at once what was still being sent", { skip }, async () => {
    const tab = await new Tab("anna", "back").ready();
    await tab.away();
    tab.note("n", "typed, then gone elsewhere");
    tab.live.retry = 10;
    clearTimeout(tab.live.timer);
    tab.live.close();
    const again = await new Tab("anna", "back", tab.device);
    tab.offline = false;
    await again.until(() => again.nodes.n, "not there");
    again.live.end();
});

test("one tab deletes the note another tab of this person writes on: it stays", { skip }, async () => {
    const one = await new Tab("anna", "tab-deletes").ready();
    one.note("n", "start");
    await one.saved();
    const other = await new Tab("anna", "tab-deletes", one.device).ready();
    await other.until(() => other.nodes.n, "missing");
    await Promise.all([one.away(), other.away()]);
    one.live.remove(["n"], []);
    await wait(5);
    other.live.writeText("n", "start, and an hour of work");
    await Promise.all([one.kill(), other.kill()]);
    // Both changes leave this device in one message.
    const again = await new Tab("anna", "tab-deletes", one.device).ready();
    await again.saved();
    assert.equal((await written("tab-deletes")).nodes.n?.text, "start, and an hour of work");
    again.live.end();
});

test("sending unseen says nothing when the server starts a new history", { skip }, async () => {
    const tab = await new Tab("anna", "quiet").ready();
    await tab.away();
    tab.note("n", "kept");
    await tab.kill();
    await crash();
    await rm(join(folder, "state"), { recursive: true });
    await up();
    tab.offline = false;
    const ended = [];
    await new Promise((done) => {
        const onEnd = (live) => (ended.push(live.getState().saved), done());
        const start = (carried) => {
            const before = tab.live;
            tab.live = new LiveCanvas({ ...tab.host, onReset: start, onEnd }, carried);
            before.end();
            tab.live.close();
        };
        start();
    });
    assert.deepEqual(ended, [true]);
    assert.equal((await written("quiet")).nodes.n.text, "kept");
});

test("a slow device does not hide what it kept", { skip }, async (t) => {
    t.after(() => (LiveCanvas.reading = 3000));
    LiveCanvas.reading = 50;
    const tab = await new Tab("anna", "slow").ready();
    tab.cut();
    tab.note("a", "kept");
    await tab.kill();
    const read = tab.device.read.bind(tab.device);
    tab.device.read = async (canvas) => (await wait(400), read(canvas));
    const again = await new Tab("anna", "slow", tab.device).ready();
    assert.ok(!again.nodes.a, "already there, the test proves nothing");
    again.note("b", "new");
    await again.until(() => again.nodes.a, "still hidden");
    await again.saved();
    assert.deepEqual(Object.keys((await written("slow")).nodes).sort(), ["a", "b"]);
    assert.ok(tab.device.empty);
    again.live.end();
});

test("a slow device does not hold back what is sent without opening the canvas", { skip }, async (t) => {
    t.after(() => (LiveCanvas.reading = 3000));
    LiveCanvas.reading = 50;
    const tab = await new Tab("anna", "unseen").ready();
    tab.cut();
    tab.note("a", "kept");
    await tab.kill();
    const read = tab.device.read.bind(tab.device);
    tab.device.read = async (canvas) => (await wait(400), read(canvas));
    tab.offline = false;
    await new Promise((onEnd) => new LiveCanvas({ ...tab.host, onEnd }).close());
    await wait(20);
    assert.ok(tab.device.empty);
    assert.equal((await written("unseen")).nodes.a.text, "kept");
});

test("cards and arrows added together are one step to undo", { skip }, async () => {
    const tab = await new Tab("anna", "together").ready();
    tab.note("a", "A");
    tab.live.undo.stopCapturing();
    const cards = ["b", "c"].map((id) => ({ id, type: "text", text: id, x: 0, y: 0, width: 10, height: 10 }));
    tab.live.add({ nodes: cards, edges: [{ id: "e", fromNode: "b", toNode: "c" }] });
    const shown = () => [Object.keys(tab.nodes), tab.live.getState().edges.map(({ id }) => id)];
    assert.deepEqual(shown(), [["a", "b", "c"], ["e"]]);
    tab.live.undo.undo();
    assert.deepEqual(shown(), [["a"], []]);
    tab.live.undo.redo();
    assert.deepEqual(shown(), [["a", "b", "c"], ["e"]]);
    await tab.saved();
    const { nodes, edges } = await written("together");
    assert.deepEqual([Object.keys(nodes), edges.length], [["a", "b", "c"], 1]);
    tab.live.end();
});

test("an earlier version comes back whole, and one undo leaves it again", { skip }, async () => {
    const anna = await new Tab("anna", "history").ready();
    const bob = await new Tab("bob", "history").ready();
    assert.deepEqual(await anna.live.versions(), { versions: [], more: false });
    anna.note("a", "first words");
    anna.note("b", "B");
    anna.live.addEdge({ id: "e", fromNode: "a", toNode: "b", label: "why" });
    await anna.saved();
    await anna.live.versions();
    const before = anna.live.getState();
    anna.live.writeText("a", "other words");
    anna.live.patch(anna.live.nodes, "a", { color: "3", pos: [500, 500] });
    anna.live.remove(["b"], []);
    anna.note("c", "C");
    await anna.saved();
    const { versions: [version, ...older] } = await anna.live.versions();
    assert.deepEqual([version.by, older.length], [["anna"], 0]);
    const then = await anna.live.version(version.id);
    const plain = ({ nodes, edges }) => [nodes, edges].map((items) => items.map(({ ord, ...item }) => item).sort((a, b) => (a.id < b.id ? -1 : 1)));
    assert.deepEqual(plain(then), plain(before));
    const after = anna.live.getState();
    // Bob writes on a card at the same time: his words stay.
    bob.live.writeText("a", "other words, and mine");
    anna.live.restore(then);
    assert.deepEqual(plain(anna.live.getState()), plain(before));
    await Promise.all([anna.saved(), bob.saved()]);
    await bob.until(() => bob.nodes.b && !bob.nodes.c, "not restored for others");
    assert.match(bob.nodes.a.text, /first words.*and mine/);
    anna.live.undo.undo();
    await Promise.all([anna.saved(), bob.saved()]);
    const names = ({ nodes, edges }) => [nodes, edges].map((items) => items.map(({ id }) => id).sort());
    assert.deepEqual(names(anna.live.getState()), names(after));
    assert.deepEqual([anna.nodes.a.color, anna.nodes.a.x], ["3", 500]);
    anna.live.end();
    bob.live.end();
});

test("restoring takes nothing from others", { skip }, async () => {
    const anna = await new Tab("anna", "restored").ready();
    const bob = await new Tab("bob", "restored").ready();
    ["a", "b"].forEach((id) => anna.note(id, `first ${id}`));
    await anna.saved();
    await anna.live.versions();
    bob.live.writeText("b", "changed, then deleted");
    bob.live.remove(["b"], []);
    ["new", "busy"].forEach((id) => bob.note(id, `${id} from bob`));
    await Promise.all([anna.saved(), bob.saved()]);
    await anna.until(() => anna.nodes.busy, "never came");
    const { versions: [first] } = await anna.live.versions();
    const then = await anna.live.version(first.id);
    // Written just before, seen by anna, and in no version yet.
    bob.live.writeText("a", "first a, and bob's idea");
    await anna.until(() => anna.nodes.a.text.includes("idea"), "never came");
    bob.live.awareness.setLocalState({ ...bob.live.awareness.getLocalState(), editing: "busy" });
    bob.live.writeText("busy", "busy from bob, still typing");
    anna.live.restore(then);
    await Promise.all([anna.saved(), bob.saved()]);
    await bob.until(() => bob.nodes.b && !bob.nodes.new, "not restored for others");
    await anna.until(() => anna.nodes.busy?.text.includes("still typing"), "lost what bob writes");
    assert.ok(!anna.nodes.new, "all the newer cards came back with the busy one");
    const texts = await Promise.all((await anna.live.versions()).versions.map(async ({ id }) => (await anna.live.version(id)).nodes.map(({ text }) => text).join()));
    assert.ok(texts.some((text) => text.includes("bob's idea") && text.includes("new from bob")), `no version has it: ${texts.join(" | ")}`);
    anna.live.undo.undo();
    await Promise.all([anna.saved(), bob.saved()]);
    await bob.until(() => bob.nodes.new && !bob.nodes.b, "undo did not hide the deleted card again");
    assert.ok(!anna.nodes.b);
    [anna, bob].forEach(({ live }) => live.end());
});

test("a name written offline stays when somebody restores an earlier version", { skip }, async () => {
    // Which of two names Yjs keeps depends on the number each page draws.
    for (const [round, low] of ["anna", "bob", "anna", "bob"].entries()) {
        const [anna, bob] = ["anna", "bob"].map((person) => new Tab(person, `names${round}`));
        while (anna.live.doc.clientID < bob.live.doc.clientID !== (low === "anna")) {
            bob.open();
        }
        await Promise.all([anna.ready(), bob.ready()]);
        const names = ({ nodes, edges }) => [nodes.find(({ id }) => id === "z")?.label, edges[0]?.label];
        const rename = ({ live }, zone, arrow) => {
            live.patch(live.nodes, "z", { label: zone });
            live.patch(live.edges, "e", { label: arrow });
        };
        ["a", "b"].forEach((id) => anna.note(id, id));
        anna.live.addNode({ id: "z", type: "group", label: "First zone", x: 0, y: 200, width: 400, height: 300 });
        anna.live.addEdge({ id: "e", fromNode: "a", toNode: "b", label: "first arrow" });
        await anna.saved();
        await anna.live.versions();
        rename(anna, "Second zone", "second arrow");
        await anna.saved();
        await bob.until((state) => names(state)[0] === "Second zone" && names(state)[1] === "second arrow", "never came");
        await bob.away();
        rename(bob, "Zone of Bob", "arrow of Bob");
        const { versions: [first] } = await anna.live.versions();
        anna.live.restore(await anna.live.version(first.id));
        await anna.saved();
        // The same changes may come back several times.
        for (let visit = 0; visit < 3; visit++) {
            bob.back();
            await bob.ready();
            bob.cut();
        }
        bob.back();
        await bob.saved();
        const kept = [["Zone of Bob", "First zone / Zone of Bob"], ["arrow of Bob", "first arrow / arrow of Bob"]];
        const [zone, arrow] = names(bob.live.getState());
        assert.ok(kept[0].includes(zone) && kept[1].includes(arrow), `${low}: ${zone}, ${arrow}`);
        await anna.until((state) => names(state).join() === [zone, arrow].join(), "anna sees other names");
        const file = await written(`names${round}`);
        assert.deepEqual([file.nodes.z.label, file.edges[0].label], [zone, arrow]);
        [anna, bob].forEach(({ live }) => live.end());
    }
});

test("the file holds no value that is not there, and one that is not a number stops nobody", { skip }, async () => {
    const anna = await new Tab("anna", "values").ready();
    const bob = await new Tab("bob", "values").ready();
    anna.live.addNode({ id: "pen", type: "text", text: "", x: 0, y: 0, width: 10, height: 10, color: undefined });
    anna.note("b", "B");
    anna.live.addEdge({ id: "e", fromNode: "pen", toNode: "b", label: undefined });
    anna.live.patch(anna.live.nodes, "b", { size: [NaN, 80] });
    await wait(300);
    assert.deepEqual([bob.nodes.b.width, bob.nodes.b.height], [250, 80]);
    bob.note("c", "written after");
    await Promise.all([anna.saved(), bob.saved()]);
    const { nodes, edges } = await written("values");
    assert.deepEqual(["color" in nodes.pen, "label" in edges[0], nodes.b.width, nodes.c.text], [false, false, 250, "written after"]);
    anna.live.end();
    bob.live.end();
});

test("a card from another project gets its own copy of the image", { skip }, async () => {
    const tab = await new Tab("anna", "Here~copied").ready();
    const card = { id: "i", type: "file", file: "Other/images/plan-0123456789abcdef.png", x: 0, y: 0, width: 10, height: 10 };
    tab.live.addNode(card);
    assert.ok(tab.live.copyImage(card, new Blob(["picture"], { type: "image/png" })));
    const { file } = tab.nodes.i;
    assert.match(file, /^Here\/images\/plan-[0-9a-f]{16}\.png$/);
    await tab.saved();
    assert.equal(await (await tab.live.image(file)).text(), "picture");
    tab.live.undo.undo();
    assert.deepEqual(tab.nodes, {});
    tab.live.end();
});

test("without access any more, everything is given back", { skip }, async () => {
    const tab = await new Tab("anna", "denied").ready();
    tab.note("a", "A");
    tab.note("b", "B");
    tab.live.addEdge({ id: "e", fromNode: "a", toNode: "b" });
    await tab.saved();
    await tab.away();
    tab.live.patch(tab.live.edges, "e", { label: "why" });
    await tab.live.addImage(png("photo.png"), 0, 0);
    await tab.kill();
    const files = await new Promise((done) => {
        const openSession = async () => Promise.reject(Object.assign(new Error("no"), { denied: true }));
        new LiveCanvas({ ...tab.host, openSession, onEnd: (live) => done(live.waitingFiles("mine", "Kept/")) }).close();
    });
    const [[name, canvas], [path, image]] = files;
    const { nodes, edges } = JSON.parse(canvas);
    assert.deepEqual([name, edges[0].label, nodes.map((node) => node.text || node.file).sort()], ["Kept/mine.canvas", "why", ["A", "B", path]]);
    assert.equal(await image.text(), "photo.png");
    assert.match(path, /^Kept\/photo-[0-9a-f]{16}\.png$/);
});

test("with only the right to read left, everything is given back too", { skip }, async () => {
    for (const closed of [false, true]) {
        const name = `reading-${closed}`;
        const tab = await new Tab("anna", name).ready();
        // The canvas has the card of the image, and never the image.
        tab.live._http = () => Promise.reject(new Error("500"));
        await tab.live.addImage(png("photo.png"), 40, 50);
        await tab.until(() => !tab.live.pending.length, "the card not confirmed");
        await tab.away();
        tab.note("a", "A");
        const reader = async () => ({ url: `ws://127.0.0.1:${PORT}/live`, http: `http://127.0.0.1:${PORT}/`, token: `reader.${name}` });
        const files = await new Promise((done) => {
            const onEnd = (live) => done(live.waitingFiles("mine"));
            if (closed) {
                // Only what this device keeps is left.
                tab.kill().then(() => new LiveCanvas({ ...tab.host, openSession: reader, onEnd }).close());
            } else {
                Object.assign(tab.host, { openSession: reader, onEnd });
                tab.live.close();
                tab.back();
            }
        });
        const [[, canvas], [path]] = files;
        const { nodes } = JSON.parse(canvas);
        assert.deepEqual(nodes.map(({ text, file, x, y }) => [text || file, x, y]).sort(), [["A", 0, 0], [path, 40, 50]].sort());
        // Nothing is forgotten until the person has it.
        assert.ok(!tab.device.empty);
    }
});

test("without a place to keep them, changes stay in the tab and it says so", { skip }, async () => {
    const broken = { read: () => new Promise((_, fail) => fail(new Error("private"))), add: async () => { throw new Error("full"); }, remove: async () => {}, claim: async () => () => {} };
    const tab = await new Tab("anna", "nokeep", broken).ready();
    tab.cut();
    tab.note("a", "in the tab");
    await tab.until((state) => !state.kept && !state.saved, "says it is kept");
    assert.ok(warned());
    tab.back();
    await tab.saved();
    assert.equal((await written("nokeep")).nodes.a.text, "in the tab");
    tab.live.end();
});

test("anything can break at any time: every word is still there", { skip, timeout: 300000 }, async (t) => {
    const seed = Number(process.env.SEED || Date.now() % 1e9);
    let state = seed;
    const random = (n) => ((state = (state * 1103515245 + 12345) % 2147483648), Math.floor((state / 2147483648) * n));
    // Anna has the canvas open twice, in one browser.
    const people = ["anna", "bob", "chloe", "anna"];
    const devices = Object.fromEntries(people.map((person) => [person, new Device()]));
    const tabs = await Promise.all(people.map((person) => new Tab(person, "chaos", devices[person]).ready()));
    t.after(() => tabs.forEach((tab) => tab.live.end()));
    tabs[0].note("start", "start");
    await tabs[0].saved();
    const words = new Set();
    let count = 0;
    let wiped = 0;
    const story = [];
    for (let step = 0; step < Number(process.env.STEPS || 250); step++) {
        const who = random(tabs.length);
        const tab = tabs[who];
        const { nodes, canWrite } = tab.live.getState();
        const action = random(100);
        if (action < 70 && canWrite) {
            const word = `w${who}x${count++}`;
            const node = nodes[random(nodes.length)];
            if (!node || random(4) === 0) {
                tab.note(`n${count}`, ` ${word} `);
            } else {
                const at = random(node.text.length + 1);
                // Never inside a word: splitting one is a legitimate edit.
                const cut = node.text.lastIndexOf(" ", at) + 1;
                tab.live.writeText(node.id, `${node.text.slice(0, cut)} ${word} ${node.text.slice(cut)}`);
            }
            words.add(word);
            story.push(`${tab.person} ${tab.offline ? "(offline) " : ""}wrote ${word} on ${node && !tab.nodes[`n${count}`] ? node.id : `n${count}`}`);
        } else if (action < 73 && canWrite && nodes.length > 1) {
            const word = `w${who}x${count++}`;
            const [from, to] = [nodes[random(nodes.length)], nodes[random(nodes.length)]];
            tab.live.addEdge({ id: `e${count}`, fromNode: from.id, toNode: to.id });
            tab.live.patch(tab.live.edges, `e${count}`, { label: word });
            words.add(word);
            story.push(`${tab.person} ${tab.offline ? "(offline) " : ""}wrote ${word} on an arrow from ${from.id} to ${to.id}`);
        } else if (action < 78) {
            tab.offline ? tab.back() : tab.cut();
            story.push(`${tab.person} ${tab.offline ? "cut" : "back"}`);
        } else if (action < 86) {
            await tab.kill();
            tabs[who] = new Tab(tab.person, "chaos", tab.device);
            tabs[who].offline = random(2) === 0;
            story.push(`${tab.person} killed, reopened ${tabs[who].offline ? "offline" : "online"}`);
        } else if (action < 90) {
            await crash();
            story.push(`crash, ${wiped} wiped before`);
            if (random(3) === 0 && wiped < 3) {
                wiped++;
                await rm(join(folder, "state"), { recursive: true, force: true });
            }
            await up();
        } else if (action < 93 && canWrite && nodes.length) {
            const node = nodes[random(nodes.length)];
            tab.live.move({ [node.id]: [random(500), random(500)] });
        } else if (action < 95 && canWrite && nodes.length > 5) {
            // Deleting a note takes the words this person saw, and no other.
            const node = nodes[random(nodes.length)];
            const arrows = tab.live.getState().edges.filter((edge) => edge.fromNode === node.id || edge.toNode === node.id);
            [...node.text.split(/\s+/), ...arrows.map(({ label }) => label)].forEach((word) => words.delete(word));
            tab.live.remove([node.id], []);
            story.push(`${tab.person} deleted ${node.id} saying ${node.text}`);
        }
        await wait(random(30));
    }
    for (const tab of tabs) {
        tab.offline = false;
        tab.live.retry = 0;
        tab.live._connect();
    }
    await Promise.all(tabs.map((tab) => tab.saved()));
    await wait(500);
    await Promise.all(tabs.map((tab) => tab.saved()));
    const { nodes, edges } = await written("chaos");
    const all = [...Object.values(nodes).map((node) => node.text), ...edges.map(({ label }) => label)].join(" ");
    const lost = [...words].filter((word) => !new RegExp(`\\b${word}\\b`).test(all));
    assert.deepEqual(lost, [], `seed ${seed}: ${lost.length} of ${words.size} words lost\n${story.join("\n")}\n${JSON.stringify(nodes)}`);
    assert.ok(tabs.every((tab) => tab.device.empty), `seed ${seed}: something still waits`);
});
