// A project with its canvases and its tasks, and pages that show its plan, for plan*.test.js.
import assert from "node:assert/strict";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";

import { Device, files, PORT, Tab, wait } from "./tabs.js";

const { LivePlan, hostOf } = await import("../src/plan.js");
const { LiveCanvas } = await import("../src/live.js");
const { outbox } = await import("../src/outbox.js");
LiveCanvas.patience = 1500;
LivePlan.patience = 1200;
Tab.Live = LiveCanvas;

export const PLAN = 100;
export const card = (id, x, y, text = id, more = {}) => ({ id, type: "text", text, x, y, width: 260, height: 90, ...more });
export const ZONE_OF = (field, value) => ({ "x-odoo-zone": { model: "project.task", field, value } });
export const TASK = (id) => ({ "x-odoo": { model: "project.task", id } });

/** What a browser keeps of the choices about tasks. */
function memory() {
    const rows = new Map();
    return {
        change: async (key, action) => {
            const now = action(rows.get(key));
            now === undefined ? rows.delete(key) : rows.set(key, now);
            return now;
        },
        all: async (start) => [...rows].filter(([key]) => key.startsWith(start)).map(([key, value]) => [key.slice(start.length), value]),
        set: async (key, value) => (value === undefined ? rows.delete(key) : rows.set(key, value)),
    };
}

export class Project {
    /** `boards`: { number: { nodes, edges } | nodes }. */
    constructor(name, boards = {}, { plan, tasks = {} } = {}) {
        Object.assign(this, { name, contents: boards, planned: plan });
        this.boards = Object.keys(boards).map((id) => ({ id: Number(id), name: `Board ${id}`, path: `${name}/${id}.canvas` }));
        this.columns = [["todo", 1], ["doing", 2], ["done", 3]].map(([title, value]) => ({ key: String(value), value, title }));
        // { task: column }.
        this.stages = new Map(Object.entries(tasks).map(([id, value]) => [Number(id), value]));
        this.moves = [];
        this.comments = [];
        this.refuse = false;
        // When each task last changed, and each change of its stage: { id, field, who, at }.
        [this.dates, this.history] = [new Map(), []];
        // What Odoo was asked, by the block of tasks and by the zones of a stage.
        [this.asked, this.wrote] = [[], []];
    }
    async make() {
        await mkdir(join(files(), this.name), { recursive: true });
        const all = Object.entries({ ...this.contents, ...(this.planned && { [PLAN]: this.planned }) });
        await Promise.all(all.map(([id, content]) => this.write(id, content)));
        return this;
    }
    write(id, content) {
        const { nodes, edges = [] } = Array.isArray(content) ? { nodes: content } : content;
        return writeFile(join(files(), this.name, `${id}.canvas`), JSON.stringify({ nodes, edges }));
    }
    /** What is in a file now, without what the service adds. */
    async file(id = PLAN) {
        const { nodes = [], edges = [] } = JSON.parse(await readFile(join(files(), this.name, `${id}.canvas`), "utf8").catch(() => "{}"));
        return { nodes: Object.fromEntries(nodes.map((node) => [node.id, node])), edges: Object.fromEntries(edges.map((edge) => [edge.id, edge])) };
    }
    record(id) {
        const value = this.stages.get(id);
        const { title } = this.columns.find((column) => column.value === value);
        return { model: "project.task", id, name: `Task ${id}`, label: `#${id}`, url: `/odoo/project.task/${id}`, since: this.dates.get(id) || "2030-01-01 00:00:00", users: [], stage: { id: value, name: title } };
    }
    /** Somebody gives a task another stage. */
    change(id, value, who) {
        const at = `2030-01-01 00:00:${String(this.history.length + 1).padStart(2, "0")}`;
        this.stages.set(id, value);
        this.dates.set(id, at);
        this.history.push({ id, field: "stage_id", who, at });
    }
    /** As change_tasks() in knowledge_canvas.py. */
    choose({ id, field, value, known, since, times }, who) {
        const later = this.history.filter((one) => one.id === id && one.field === field && one.at > since);
        const now = this.stages.get(id);
        if (now !== value && (later.length > times || later.some((one) => one.who !== who) || !known.includes(now))) {
            return "changed";
        }
        now === value || this.change(id, value, who);
        return "done";
    }
    async load() {
        await wait(1);
        const ids = (value) => [...this.stages].filter(([, stage]) => stage === value).map(([id]) => id);
        return { columns: this.columns.map((column) => ({ ...column, ids: ids(column.value), count: ids(column.value).length })), movable: true, count: this.stages.size, since: false };
    }
}

/** A page that shows the plan of a project. */
export class Page {
    constructor(person, project, { device = new Device(), store = memory(), plan = PLAN, boards = project.boards, groupBy = "stage_id" } = {}) {
        Object.assign(this, { person, project, device, store, groupBy, offline: new Set(), said: [], failed: [] });
        const file = (id) => ({
            key: `${person}/${project.name}~${id}`,
            keep: device,
            user: { name: person },
            openSession: async () => {
                if (this.offline.has("all") || this.offline.has(id)) {
                    throw new Error("offline");
                }
                if (this.denied?.has(id)) {
                    throw Object.assign(new Error("denied"), { denied: true, refused: true });
                }
                return { url: `ws://127.0.0.1:${PORT}/live`, http: `http://127.0.0.1:${PORT}/`, token: `${person}.${project.name}~${id}` };
            },
        });
        this.choices = outbox({
            key: person,
            notify: (words) => this.said.push(words),
            changeTasks: async (all) => {
                await wait(1);
                project.asked.push(...all);
                return all.map((choice) => {
                    const { id, field } = choice;
                    if (field !== "stage_id") {
                        return { result: "done", card: { id, ...project.record(id) } };
                    }
                    if (project.refuse) {
                        return { result: "refused", message: "No.", card: { id, ...project.record(id) } };
                    }
                    const result = project.choose(choice, person);
                    return { result, card: { id, ...project.record(id) } };
                });
            },
        }, store);
        this.host = {
            ...file(plan),
            plan,
            boards,
            readBoards: async () => project.boards,
            boardHost: file,
            notify: (words) => this.said.push(words),
            readCards: async (refs) => refs.map(({ id }) => project.record(id)),
            readComments: async (ids) => {
                assert.ok(ids.length, "Odoo refuses");
                return project.comments.filter(({ canvas }) => ids.includes(canvas));
            },
            addComment: async (comment) => project.comments.push(comment),
            moveComments: async (from, to, cards) => {
                if (this.offline.has("all")) {
                    throw new Error("offline");
                }
                project.moves.push([from, to, cards]);
                for (const comment of project.comments.filter(({ canvas, card }) => canvas === from && cards[card])) {
                    Object.assign(comment, { canvas: to, card: cards[comment.card] });
                }
            },
            setField: async ({ id, value, canvas }) => {
                project.wrote.push([canvas, id, value]);
                project.stages.set(id, value);
                return project.record(id);
            },
            tasks: { title: "Tasks", text: "[Project](/odoo/project/1)", groupBy: () => this.groupBy, load: () => project.load(), choices: this.choices },
        };
        this.live = new LivePlan(this.host, (text) => text);
        const host = hostOf(this.live, this.host);
        this.app = host;
        this.moves = this.live.moves({ host, t: (text) => text, fail: (error) => this.failed.push(error), keep: () => {}, nextTurn: () => 0, store });
        this.leave = this.moves.start();
    }
    get nodes() {
        return Object.fromEntries(this.live.getState().nodes.map((node) => [node.id, node]));
    }
    get edges() {
        return Object.fromEntries(this.live.getState().edges.map((edge) => [edge.id, edge]));
    }
    get parts() {
        return this.live._parts().filter(({ live }) => live).map(({ live }) => live);
    }
    /** The card on the page that says this. */
    say(text) {
        const found = this.live.getState().nodes.filter((node) => node.text === text);
        assert.ok(found.length < 2, `${found.length} cards say ${text}`);
        return found[0];
    }
    all(text) {
        return this.live.getState().nodes.filter((node) => node.text === text);
    }
    async until(done, why) {
        for (let i = 0; i < 400; i++) {
            if (await done(this.live.getState(), this)) {
                return this;
            }
            await wait(25);
        }
        const { nodes, edges, ...state } = this.live.getState();
        assert.fail(`${this.person}: ${why} ${JSON.stringify({ state, nodes: nodes.map(({ id, text }) => [id, text]), waiting: [...this.live.waiting].map(({ told, copies }) => ({ told, copies })) })}`);
    }
    ready() {
        return this.until((state) => state.ready && state.link === "live" && this.parts.every((live) => live.getState().ready), "never ready");
    }
    /** All is on the disk, and no card is on its way. */
    saved() {
        return this.until((state) => state.saved && state.link === "live" && !this.live.waiting.size, "never saved");
    }
    cut(...ids) {
        (ids.length ? ids : ["all"]).forEach((id) => this.offline.add(id));
        this.parts.forEach((live) => (ids.length ? ids.some((id) => live.host.key.endsWith(`~${id}`)) : true) && live.socket?.close());
    }
    async away(...ids) {
        this.cut(...ids);
        await this.until((state) => state.link === "offline", "still online");
    }
    back() {
        this.offline.clear();
        this.parts.forEach((live) => live._hurry());
    }
    /** Lets go these cards at these places, as drag.js does: a zone and a frame give all they hold. */
    drop(places) {
        const start = Object.fromEntries(Object.keys(places).map((id) => [id, [this.nodes[id].x, this.nodes[id].y]]));
        const records = Object.fromEntries([...this.project.stages.keys()].map((id) => [`project.task,${id}`, this.project.record(id)]));
        this.live.undo.stopCapturing();
        this.moves.settle(places, start, records);
        return this;
    }
    dropBy(ids, dx, dy) {
        return this.drop(Object.fromEntries(ids.map((id) => [id, [this.nodes[id].x + dx, this.nodes[id].y + dy]])));
    }
    /** Over the middle of a frame. */
    dropIn(id, frame, dx = 0, dy = 0) {
        const { x, y, width, height } = this.nodes[frame];
        const node = this.nodes[id];
        return this.drop({ [id]: [Math.round(x + width / 2 - node.width / 2) + dx, Math.round(y + height / 2 - node.height / 2) + dy] });
    }
    /** The browser is killed: only the device remains. */
    async kill() {
        await wait(5);
        this.leave();
        this.live.end();
    }
}

/** A tab that shows one canvas of the project alone. */
export const alone = (person, project, id, device) => new Tab(person, `${project.name}~${id}`, device);
