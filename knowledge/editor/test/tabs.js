// Tabs of a browser and the real live service, for the tests of canvases and notes.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const here = fileURLToPath(new URL(".", import.meta.url));
export const python = process.env.USL_KNOWLEDGE_PYTHON || join(here, "../../../services/usl-knowledge-live/.venv/bin/python");
// Each file of tests has its own service.
export const PORT = Number(process.env.PORT || 0) || 20000 + (process.pid % 20000);
export const wait = (ms) => new Promise((done) => setTimeout(done, ms));

globalThis.window = new EventTarget();
globalThis.createImageBitmap = async () => ({ width: 100, height: 50 });

/** What a device keeps, without a browser. A closed tab leaves it as it is. */
export class Device {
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
    async put(store, row) {
        const n = row.n ?? this.next++;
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
export const files = () => join(folder, "files");
export async function up() {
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
export async function crash() {
    const gone = new Promise((done) => server.once("exit", done));
    server.kill("SIGKILL");
    await gone;
}

export class Tab {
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
        this.live = new this.constructor.Live(this.host, carried);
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

export async function start() {
    folder = await mkdtemp(join(tmpdir(), "usl-canvas-"));
    await up();
}
export async function stop() {
    await crash();
    await rm(folder, { recursive: true, force: true });
}
