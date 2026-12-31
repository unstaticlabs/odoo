// What the page of a plan shows and does besides moving cards between canvases: people, tasks, closed canvases, versions.
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { rm } from "node:fs/promises";
import { join } from "node:path";
import test, { after, before } from "node:test";

import { COLUMN, FRAME, HOME, copies, packFree } from "../src/model.js";
import { alone, card, Page, PLAN, Project, TASK, ZONE_OF } from "./project.js";
import { crash, files, python, start, stop, up, wait } from "./tabs.js";

const skip = !existsSync(python) && "no Python environment for the live service";
before(() => skip || start());
after(() => skip || stop());

const people = (page) => Object.fromEntries([...page.live.awareness.getStates().values()].map(({ user, cursor, drag, editing }) => [user.name, { cursor, drag, editing }]));
const box = ({ x, y, width, height }) => [x, y, width, height];

test("everybody is seen once, where they are", { skip }, async () => {
    const project = await new Project("people", { 1: [card("a", 1000, 1000, "one")], 2: [card("a", 0, 0, "two")] }).make();
    const [anna, bob] = await Promise.all([new Page("anna", project).ready(), new Page("bob", project).ready()]);
    const carl = await alone("carl", project, 1).ready();
    await anna.until(() => Object.keys(people(anna)).length === 3 && anna.live.awareness.getStates().size === 3, "not three people");
    const { x, y } = anna.nodes["1/a"];
    // Over a canvas: seen there too, by who has that canvas alone.
    bob.live.share({ cursor: { x: x + 10, y: y + 20 }, view: { x, y, width: 100, height: 100 } });
    bob.live.share({ editing: "1/a", drag: { "2/a": [bob.nodes["2/a"].x + 5, bob.nodes["2/a"].y] } });
    carl.live.share({ cursor: { x: 1000, y: 1000 }, drag: { a: [1100, 1000] } });
    await anna.until(() => people(anna).carl.drag && people(anna).bob.editing, "nobody moves");
    assert.deepEqual(people(anna).bob, { cursor: { x: x + 10, y: y + 20 }, editing: "1/a", drag: { "2/a": [anna.nodes["2/a"].x + 5, anna.nodes["2/a"].y] } });
    assert.deepEqual(people(anna).carl, { cursor: { x, y }, editing: null, drag: { "1/a": [x + 100, y] } });
    assert.ok(anna.live.isWrittenOn("1/a") && !anna.live.isWrittenOn("2/a") && carl.live.isWrittenOn("a"));
    const seen = () => [...carl.live.awareness.getStates().values()].find(({ user }) => user.name === "bob");
    await carl.until(() => seen()?.editing === "a", "not seen on the canvas");
    assert.deepEqual([seen().cursor, seen().drag], [{ x: 1010, y: 1020 }, null]);
    // Out of the canvas, that pointer goes from it.
    bob.live.share({ cursor: { x: -5000, y: 0 }, editing: null });
    await carl.until(() => seen().cursor === null, "still there");
    // A whole canvas is dragged: one place is sent, and all that it holds moves for the others.
    const frame = bob.nodes["board-1"];
    bob.live.share({ drag: { "board-1": [frame.x + 40, frame.y], "1/a": [x + 40, y] } });
    // Each room says its own part.
    await anna.until(() => people(anna).bob.drag?.["board-1"] && !people(anna).bob.drag["2/a"], "no frame");
    assert.deepEqual(people(anna).bob.drag, { "board-1": [frame.x + 40, frame.y], "1/a": [x + 40, y] });
    assert.deepEqual([bob.live.own.live.awareness.getLocalState().drag, seen().drag], [{ "board-1": [frame.x + 40, frame.y] }, null]);
    bob.live.share({ drag: null });
    const told = [];
    anna.live.awareness.on("change", (change) => told.push(change));
    await bob.kill();
    await anna.until(() => !people(anna).bob, "still here");
    assert.ok(told.length);
    await Promise.all([anna.kill(), carl.kill()]);
});

test("a closed canvas joins no room, for everybody, and undo opens it again", { skip }, async () => {
    const many = Array.from({ length: 401 }, (_, at) => card(`c${at}`, (at % 20) * 300, Math.floor(at / 20) * 100));
    const project = await new Project("closed", { 1: [card("a", 0, 0, "one")], 2: many }).make();
    const [anna, bob] = await Promise.all([new Page("anna", project).ready(), new Page("bob", project).ready()]);
    const joined = (page) => [1, 2].filter((id) => page.live.boards.get(id).live);
    for (const page of [anna, bob]) {
        assert.deepEqual([joined(page), page.nodes["board-2"].type, box(page.nodes["board-2"]).slice(2), page.nodes["board-2"][FRAME].closed], [[1], "file", [600, 240], true]);
        assert.ok(page.live.getState().saved && page.live.getState().link === "live");
    }
    anna.live.setClosed(2, false);
    await Promise.all([anna, bob].map((page) => page.until(() => page.nodes["2/c400"], "not opened")));
    await anna.saved();
    const { nodes } = await project.file();
    assert.deepEqual([nodes["board-2"]["x-closed"], nodes["board-1"]["x-base"]], [false, [-80, -80]]);
    // It opens where it was, and a page knows how large it is before its cards come.
    assert.deepEqual([nodes["board-2"].x, nodes["board-2"].y, nodes["board-2"].width, nodes["board-2"].height], box(anna.nodes["board-2"]));
    anna.live.setClosed(1, true);
    await bob.until(() => joined(bob).join() === "2" && !bob.nodes["1/a"], "still open");
    assert.equal((await new Page("carl", project).ready()).nodes["1/a"], undefined);
    anna.live.undo.undo();
    await bob.until(() => bob.nodes["1/a"], "not open again");
    await Promise.all([anna.kill(), bob.kill()]);
});

test("a canvas that Odoo refuses holds back nothing else", { skip }, async () => {
    const project = await new Project("denied", { 1: [card("a", 0, 0, "one")], 2: [card("a", 0, 0, "two")] }).make();
    const page = new Page("anna", project);
    page.denied = new Set([2]);
    await page.until(({ ready }) => ready, "never ready");
    assert.deepEqual([page.live.getState().link, page.nodes["board-2"][FRAME].closed, page.nodes["2/a"]], ["live", true, undefined]);
    page.live.addNode(card("n", -900, -900, "note"));
    page.live.writeText("1/a", "one more");
    await page.saved();
    // Nobody knows its place yet: who may read it gives it one.
    assert.deepEqual(Object.keys((await project.file()).nodes).sort(), ["board-1", "n", "tasks"]);
    const bob = await new Page("bob", project).ready();
    bob.live.addNode(card("n2", -900, -700, "note 2"));
    await bob.saved();
    assert.deepEqual((await project.file()).nodes["board-2"]["x-base"], [-80, -80]);
    await Promise.all([page.kill(), bob.kill()]);
});

test("a canvas that does not answer does not hold the plan back", { skip }, async () => {
    const project = await new Project("late", { 1: [card("a", 0, 0, "one")], 2: [card("a", 0, 0, "two"), card("b", 2000, 0, "far")] }).make();
    const page = new Page("anna", project);
    page.offline.add(2);
    await page.until(({ ready }) => ready, "never ready");
    assert.deepEqual([page.nodes["board-1"][FRAME].ready, page.nodes["board-2"][FRAME].ready], [true, false]);
    assert.deepEqual([page.live.frameOf({ x: page.nodes["1/a"].x, y: page.nodes["1/a"].y }), page.live.frameOf({ x: -9000, y: 0 })], [page.nodes["board-1"][FRAME], undefined]);
    page.live.addNode(card("n", -900, -900, "note"));
    await wait(200);
    assert.equal((await project.file()).nodes["board-2"], undefined);
    page.back();
    await page.until(() => page.nodes["2/b"], "never there");
    page.live.move({ n: [-950, -900] });
    await page.saved();
    assert.ok((await project.file()).nodes["board-2"]);
    await page.kill();
});

test("a plan with its places shows at once, and its cards when they come", { skip }, async () => {
    const project = await new Project("opening", { 1: [card("a", 0, 0, "one"), card("b", 1200, 900)], 2: [card("a", 0, 0, "two")] }, { tasks: Object.fromEntries(Array.from({ length: 40 }, (_, at) => [at + 1, 1])) }).make();
    const first = await new Page("anna", project).ready();
    first.live.addNode(card("n", -900, -900, "note"));
    await first.saved();
    const { load } = project;
    let go;
    project.load = () => new Promise((done) => (go = done)).then(() => load.call(project));
    const page = new Page("bob", project);
    page.offline.add(1);
    const from = Date.now();
    await page.until(({ ready }) => ready, "never ready");
    assert.ok(Date.now() - from < 1000, "it waited");
    const frames = (one) => ["tasks", "board-1", "board-2"].map((id) => box(one.nodes[id]));
    assert.deepEqual([frames(page), page.nodes["board-1"][FRAME].ready, page.nodes.tasks[FRAME].ready], [frames(first), false, false]);
    page.back();
    go();
    await page.until(() => page.nodes["1/b"] && page.nodes["2/a"] && page.nodes["task-1"], "no cards");
    assert.deepEqual([frames(page), page.nodes["1/b"]], [frames(first), { ...first.nodes["1/b"] }]);
    await Promise.all([first.kill(), page.kill()]);
});

test("who only reads sees the canvases of a project without a plan", { skip }, async () => {
    const project = await new Project("reader", { 1: [card("a", 0, 0, "one")], 2: [] }, { tasks: { 5: 1 } }).make();
    const page = await new Page("reader", project, { plan: null }).until(({ ready }) => ready, "never ready");
    assert.deepEqual([page.nodes["1/a"].text, page.nodes["task-5"].x > 0, page.live.getState().canWrite, page.live.getState().link], ["one", true, false, "live"]);
    page.live.addNode(card("n", 0, -900));
    page.live.patch(page.live.nodes, "board-1", { pos: [0, 0] });
    page.live.share({ cursor: { x: 0, y: 0 } });
    assert.equal(page.live.getState().saved, true);
    await page.kill();
    // Of the project, but of none of its canvases.
    const other = await new Page("reader", project, { plan: null, boards: [] }).until(({ ready }) => ready, "never ready");
    assert.deepEqual([other.nodes["task-5"].x > 0, await other.app.readComments()], [true, []]);
    await other.kill();
});

test("tasks are in columns, and change column when they are let go there", { skip }, async () => {
    const tasks = Object.fromEntries([[1, 1], [2, 1], [3, 2], ...Array.from({ length: 30 }, (_, at) => [100 + at, 3])]);
    const project = await new Project("tasks", { 1: [card("a", 0, 0, "one"), { id: "z", type: "group", label: "doing", x: 0, y: 200, width: 400, height: 400, ...ZONE_OF("stage_id", 2) }] }, { tasks }).make();
    const page = await new Page("anna", project).ready();
    const held = (id) => page.nodes[id][COLUMN];
    assert.equal(page.live.tasks.groupBy, "stage_id");
    assert.deepEqual([held("tasks/1").count, held("tasks/3").count, held("tasks/3").more, page.live.getState().nodes.filter(({ id }) => id.startsWith("task-")).length], [2, 30, 11, 22]);
    assert.ok(page.nodes["task-1"].y < page.nodes["task-2"].y && page.nodes["task-1"][HOME] === "tasks");
    page.live.tasks.more("3");
    assert.deepEqual([held("tasks/3").more, page.live.getState().nodes.filter(({ id }) => id.startsWith("task-")).length], [0, 33]);
    const other = page.nodes["task-100"];
    // To another column.
    const { x, y } = page.nodes["tasks/2"];
    const over = { "task-1": [x + 20, y + 300] };
    assert.equal(page.live.over(over), "tasks/2");
    page.drop(over);
    assert.deepEqual([held("tasks/1").count, held("tasks/2").count, Math.abs(page.nodes["task-1"].x - x) < 50], [1, 2, true]);
    await page.until(() => project.stages.get(1) === 2 && !page.choices.getState().length, "never sent");
    page.live.undo.undo();
    assert.equal(held("tasks/1").count, 2);
    await page.until(() => project.stages.get(1) === 1, "not undone");
    page.live.undo.redo();
    await page.until(() => project.stages.get(1) === 2 && !page.choices.getState().length, "not done again");
    // One more column, then back over both.
    page.drop({ "task-1": [page.nodes["tasks/3"].x + 20, y + 100] });
    await page.until(() => project.stages.get(1) === 3 && !page.choices.getState().length, "never sent");
    for (const stage of [2, 1]) {
        page.live.undo.undo();
        await page.until(() => project.stages.get(1) === stage && !page.choices.getState().length, `not back in ${stage}`);
    }
    page.live.undo.redo();
    await page.until(() => project.stages.get(1) === 2 && !page.choices.getState().length, "not done again");
    assert.deepEqual(page.said, []);
    // In other columns since: the task goes back all the same, and nothing else does.
    const left = page.nodes["1/a"].x;
    page.dropBy(["1/a"], 40, 0);
    page.drop({ "task-1": [page.nodes["tasks/3"].x + 20, y + 100] });
    page.groupBy = "priority";
    await page.live.tasks.refresh();
    page.live.undo.undo();
    await page.until(() => project.stages.get(1) === 2 && !page.choices.getState().length, "not undone in other columns");
    assert.equal(page.nodes["1/a"].x, left + 40);
    page.live.undo.undo();
    assert.equal(page.nodes["1/a"].x, left);
    page.groupBy = "stage_id";
    await page.live.tasks.refresh();
    // A small move goes back, and the page looks again.
    const before = page.live.getState().nodes;
    page.dropBy(["task-2"], 5, 5);
    assert.ok(page.live.getState().nodes !== before && page.nodes["task-2"] === before.find(({ id }) => id === "task-2"));
    // Odoo refuses: it goes back, and the person knows.
    project.refuse = true;
    page.drop({ "task-2": [x + 20, y + 100] });
    assert.equal(held("tasks/2").count, 3);
    await page.until(() => held("tasks/2").count === 2 && page.said.length === 1, "not put back");
    project.refuse = false;
    // Out of the block: a card of the task, there. In a zone of a stage, the task gets it.
    const place = [page.nodes["task-2"].x, page.nodes["task-2"].y];
    const zone = page.nodes["1/z"];
    page.drop({ "task-2": [zone.x + 20, zone.y + 20] });
    assert.deepEqual([page.nodes["task-2"].x, page.nodes["task-2"].y], place);
    await page.until(() => project.stages.get(2) === 2, "no stage");
    assert.deepEqual(project.wrote, [[1, 2, 2]]);
    page.drop({ "task-3": [-900, -900] });
    await page.saved();
    const there = async (id) => Object.values((await project.file(id)).nodes).filter((node) => node["x-odoo"]).map(({ text, x, y, ...node }) => [text, node["x-odoo"].id]);
    assert.deepEqual([await there(1), await there(PLAN)], [[["[#2](/odoo/project.task/2)", 2]], [["[#3](/odoo/project.task/3)", 3]]]);
    assert.deepEqual(page.live.tasksShown(), { [PLAN]: [3], 1: [2] });
    assert.ok(page.nodes["task-100"].x >= other.x);
    // An arrow to a task, from a card of a canvas.
    page.live.addEdge({ id: "arrow", fromNode: "1/a", toNode: "task-3" });
    page.live.addEdge({ id: "block", fromNode: "board-1", toNode: "tasks" });
    await page.saved();
    const { edges } = await project.file();
    assert.deepEqual([edges.arrow["x-ends"], edges.arrow.toNode, edges.block["x-ends"]], [{ from: "a", to: "task-3" }, "tasks", undefined]);
    assert.equal(page.edges.arrow.toNode, "task-3");
    project.stages.delete(3);
    page.live._told([["project.task", 3]]);
    await page.until(() => !page.nodes["task-3"], "still there");
    assert.equal(page.edges.arrow, undefined);
    await page.kill();
});

test("a task with two assignees is in two columns, and changes one of them", { skip }, async () => {
    const project = await new Project("assignees", {}, { tasks: { 5: 1, 6: 1 } }).make();
    const people = [["11", 11, "Anna", [5]], ["12", 12, "Bob", [5, 6]], ["13", 13, "Carl", []]];
    project.load = async () => ({ columns: people.map(([key, value, title, ids]) => ({ key, value, title, ids, count: ids.length })), movable: true, count: 2, since: false });
    const record = project.record.bind(project);
    project.record = (id) => ({ ...record(id), users: people.filter(([, , , ids]) => ids.includes(id)).map(([, value, name]) => ({ id: value, name })) });
    const page = await new Page("anna", project, { groupBy: "user_ids" }).ready();
    assert.deepEqual(page.live.getState().nodes.filter(({ id }) => id.startsWith("task-")).map(({ id }) => id), ["task-5", "task-5/12", "task-6"]);
    const { x, y } = page.nodes["tasks/13"];
    page.drop({ "task-5/12": [x + 10, y + 60] });
    await page.until(() => project.asked.length === 2, "not asked");
    assert.deepEqual(project.asked.map(({ id, user, value }) => [id, user, value]), [[5, 13, true], [5, 12, false]]);
    page.live.undo.undo();
    await page.until(() => project.asked.length === 4, "not undone");
    assert.deepEqual(project.asked.slice(2).map(({ user, value, known }) => [user, value, known]), [[13, false, [true]], [12, true, [false]]]);
    await page.kill();
});

test("undo leaves a task where somebody else put it", { skip }, async () => {
    const project = await new Project("others", {}, { tasks: { 5: 1 } }).make();
    const page = await new Page("anna", project).ready();
    const { x, y } = page.nodes["tasks/2"];
    page.drop({ "task-5": [x + 20, y + 100] });
    await page.until(() => project.stages.get(5) === 2 && !page.choices.getState().length, "never sent");
    project.change(5, 3, "bob");
    page.live.undo.undo();
    await page.until(() => page.said.length === 1 && page.nodes["tasks/3"][COLUMN].count === 1, "not told");
    assert.equal(project.stages.get(5), 3);
    await page.kill();
});

test("many tasks changed at once: all the cards are read again", { skip }, async () => {
    const project = await new Project("told", { 1: [card("a", 0, 0, "one", TASK(7))] }, { tasks: { 5: 1, 7: 2 } }).make();
    const page = await new Page("anna", project).ready();
    const told = [];
    page.live.recordListeners.add((refs) => told.push(refs));
    page.live.boards.get(1).live._receiveJson({ type: "records", refs: [["project.task", 7]] });
    page.live.own.live._receiveJson({ type: "records", refs: [["project.project", 1]] });
    assert.deepEqual(told, [[["project.task", 7]], [["project.project", 1], ["project.task", 5], ["project.task", 7], ["project.task", 7]]]);
    await page.kill();
});

test("a card that changes canvas goes in a zone of a stage there", { skip }, async () => {
    const zone = { id: "z", type: "group", label: "done", x: 0, y: 0, width: 400, height: 400, ...ZONE_OF("stage_id", 3) };
    const project = await new Project("stage", { 1: [card("a", 0, 0, "[#7](/odoo/project.task/7)", TASK(7))], 2: [zone] }, { tasks: { 7: 1 } }).make();
    const page = await new Page("anna", project).ready();
    const { x, y } = page.nodes["2/z"];
    assert.equal(page.live.over({ "1/a": [x + 50, y + 50] }), "board-2");
    page.drop({ "1/a": [x + 50, y + 50] });
    await page.until(() => project.stages.get(7) === 3, "no stage");
    assert.deepEqual(project.wrote, [[2, 7, 3]]);
    await page.saved();
    assert.deepEqual(Object.keys((await project.file(1)).nodes), []);
    // In its own canvas, a zone goes on as on the canvas alone.
    await page.kill();
});

test("a crossing arrow comes back with the card it reached", { skip }, async () => {
    const project = await new Project("crossing", { 1: [card("a", 0, 0, "one")], 2: [card("a", 0, 0, "two"), card("b", 300, 0, "three")] }).make();
    const page = await new Page("anna", project).ready();
    const tab = await alone("bob", project, 2).ready();
    page.live.addEdge({ id: "e", fromNode: "1/a", toNode: "2/a", label: "leads to" });
    await page.saved();
    tab.live.remove(["a"], []);
    await page.until(() => !page.edges.e, "still there");
    tab.live.undo.undo();
    await page.until(() => page.edges.e, "not back");
    assert.deepEqual([page.edges.e.fromNode, page.edges.e.toNode, page.edges.e.label], ["1/a", "2/a", "leads to"]);
    // Deleted here, it goes with its card and comes back with it.
    page.live.undo.stopCapturing();
    page.live.remove(["2/a"], []);
    await page.saved();
    assert.deepEqual((await project.file()).edges, {});
    page.live.undo.undo();
    await page.saved();
    assert.deepEqual([page.edges.e.toNode, Object.keys((await project.file()).edges)], ["2/a", ["e"]]);
    // Its end goes to a card of the same canvas as the other one: it stays in the plan. One of a canvas goes there.
    page.live.patch(page.live.edges, "e", { fromNode: "2/b" });
    assert.deepEqual([page.edges.e.fromNode, page.edges.e.toNode], ["2/b", "2/a"]);
    page.live.addEdge({ id: "own", fromNode: "2/a", toNode: "2/b", label: "own" });
    page.live.undo.stopCapturing();
    page.live.patch(page.live.edges, "own", { toNode: "1/a", toSide: "left" });
    await page.saved();
    assert.deepEqual([Object.keys((await project.file(2)).edges), page.edges.own.toNode, page.edges.own.label, page.edges.own.toSide], [[], "1/a", "own", "left"]);
    page.live.undo.undo();
    await page.saved();
    assert.deepEqual([Object.keys((await project.file(2)).edges), page.edges.own.toNode, page.edges.own.toSide], [["own"], "2/b", undefined]);
    await Promise.all([page.kill(), tab.kill()]);
});

test("an earlier plan shows around the canvases of now, and comes back", { skip }, async () => {
    const project = await new Project("versions", { 1: [card("a", 0, 0, "one")], 2: [card("a", 0, 0, "two")] }).make();
    const page = await new Page("anna", project).ready();
    page.live.addNode(card("n", -900, -900, "note"));
    page.live.addEdge({ id: "e", fromNode: "n", toNode: "1/a" });
    await page.saved();
    await page.live.versions();
    const [frame, one] = [page.nodes["board-1"], page.nodes["1/a"]];
    page.drop({ "board-1": [frame.x + 3000, frame.y], "1/a": [0, 0] });
    page.live.remove(["n"], []);
    page.live.writeText("1/a", "one now");
    await page.saved();
    const { versions: [version] } = await page.live.versions();
    const then = await page.live.version(version.id);
    const at = (nodes, id) => nodes.find((node) => node.id === id);
    assert.deepEqual([at(then.nodes, "1/a").x, at(then.nodes, "1/a").text, at(then.nodes, "n").text, then.edges.length], [one.x, "one now", "note", 1]);
    assert.equal(page.nodes["1/a"].x, one.x + 3000, "looking at it changed the page");
    page.live.restore({ ...then, id: version.id, when: "" });
    assert.deepEqual([page.nodes["1/a"].x, page.nodes["1/a"].text, page.nodes.n.text, page.edges.e.toNode], [one.x, "one now", "note", "1/a"]);
    await page.saved();
    page.live.undo.undo();
    assert.deepEqual([page.nodes["1/a"].x, page.nodes.n], [one.x + 3000, undefined]);
    await page.saved();
    await page.kill();
});

test("an image goes in the canvas under it, and shows from there", { skip }, async () => {
    const project = await new Project("images", { 1: [card("a", 0, 0, "one")] }).make();
    const page = await new Page("anna", project).ready();
    const { x, y } = page.nodes["1/a"];
    await page.away();
    await page.live.addImage(new File(["photo"], "photo.png", { type: "image/png" }), x + 20, y + 100);
    await page.live.addImage(new File(["other"], "other.png", { type: "image/png" }), -900, -900);
    const files = () => page.live.getState().nodes.filter(({ type, id }) => type === "file" && !id.startsWith("board-"));
    assert.deepEqual(files().map((node) => node[HOME]), [1, undefined]);
    assert.equal(await (await page.live.image(files()[0].file)).text(), "photo");
    assert.equal(page.live.waitingFiles("plan").length, 4);
    assert.equal(page.live.imageFolder, "images/images");
    await page.kill();
});

test("comments are kept by the canvas they are on, and follow it", { skip }, async () => {
    const project = await new Project("comments", { 1: [card("a", 0, 0, "one")], 2: [card("a", 0, 0, "two")] }).make();
    const page = await new Page("anna", project).ready();
    const one = page.nodes["1/a"];
    await page.app.addComment({ name: "on a card", card: "1/a", x: 5, y: 6 });
    await page.app.addComment({ name: "on a canvas", card: false, x: one.x + 7, y: one.y + 8 });
    await page.app.addComment({ name: "between", card: false, x: -900, y: -900 });
    assert.deepEqual(project.comments, [
        { name: "on a card", canvas: 1, card: "a", x: 5, y: 6 },
        { name: "on a canvas", canvas: 1, card: false, x: 7, y: 8 },
        { name: "between", canvas: PLAN, card: false, x: -900, y: -900 },
    ]);
    const shown = await page.app.readComments();
    const places = () => shown.map(({ card, x, y }) => [card, x, y]);
    assert.deepEqual(places(), [["1/a", 5, 6], [false, one.x + 7, one.y + 8], [false, -900, -900]]);
    const { x, y } = page.nodes["board-1"];
    page.drop({ "board-1": [x + 100, y] });
    assert.deepEqual(places()[1], [false, one.x + 107, one.y + 8]);
    await page.kill();
});

test("canvases made, renamed or gone while the plan is open", { skip }, async () => {
    const project = await new Project("boards", { 1: [card("a", 0, 0, "one")], 2: [card("a", 0, 0, "two")] }).make();
    const page = await new Page("anna", project).ready();
    page.live.addNode(card("n", -900, -900, "note"));
    page.live.addEdge({ id: "e", fromNode: "n", toNode: "2/a" });
    const [one, two] = project.boards;
    const place = box(page.nodes["board-1"]);
    await project.write(3, [card("a", 0, 0, "three")]);
    page.live.setBoards([{ ...one, name: "Renamed" }, { id: 3, name: "New", path: "boards/3.canvas" }]);
    await page.until(() => page.nodes["3/a"], "no new canvas");
    assert.deepEqual([page.nodes["board-1"].label, box(page.nodes["board-1"]), page.nodes["2/a"], page.edges.e], ["Renamed", place, undefined, undefined]);
    assert.ok(page.nodes["board-3"].y >= place[1] + place[3], "over the others");
    await page.saved();
    assert.ok((await project.file()).nodes["board-2"], "the place of a canvas that may come back is lost");
    page.live.setBoards([one, two]);
    await page.until(() => page.edges.e, "not back");
    // What the plan draws itself is no card.
    for (const id of ["board-1", "tasks", "tasks/1", "task-5"]) {
        assert.deepEqual([page.live.text(id), page.live.isWrittenOn(id), page.live.nodes.get(id)], [null, false, undefined]);
        page.live.patch(page.live.nodes, id, { "x-lock": true });
        page.live.writeText(id, "no");
        page.live.remove([id], []);
    }
    assert.deepEqual([page.nodes["board-1"]["x-lock"], page.nodes.tasks["x-lock"]], [true, true]);
    assert.deepEqual(page.live.together(["1/a"]), ["1/a"]);
    await page.kill();
});

test("a list of canvases that comes once the page is left opens nothing", { skip }, async () => {
    const project = await new Project("late", { 1: [card("a", 0, 0)], 2: [card("b", 0, 0)] }).make();
    const [page, other] = await Promise.all(["anna", "bob"].map((person) => new Page(person, project, { boards: project.boards.slice(0, 1) }).ready()));
    page.live.close();
    page.live.setBoards(project.boards);
    other.live.setBoards(project.boards);
    await other.ready();
    // With a card still on its way.
    other.cut("1");
    other.live.addNode(card("n", -900, -900));
    other.dropIn("n", "board-2");
    other.live.close();
    const before = other.live.boards;
    other.live.setBoards([...project.boards, { id: 3, name: "Board 3", path: "late/3.canvas" }]);
    assert.equal(other.live.boards, before);
    await Promise.all([page.kill(), other.kill()]);
});

test("the canvases made, renamed or gone during a cut show once the connection is back", { skip }, async () => {
    const project = await new Project("meanwhile", { 1: [card("a", 0, 0, "one")], 2: [card("a", 0, 0, "two")] }).make();
    const page = await new Page("anna", project).ready();
    await page.away();
    await project.write(3, [card("a", 0, 0, "three")]);
    project.boards = [{ ...project.boards[0], name: "Renamed" }, { id: 3, name: "New", path: "meanwhile/3.canvas" }];
    page.back();
    await page.until(() => page.nodes["3/a"], "no new canvas");
    assert.deepEqual([page.nodes["board-1"].label, page.nodes["board-2"]], ["Renamed", undefined]);
    // The service comes back without what it knew of the plan.
    page.live.addNode(card("n", -900, -900, "note"));
    await page.saved();
    const before = page.live.own.live;
    await crash();
    await rm(join(files(), `../state/meanwhile%2F${PLAN}.canvas.state`));
    await project.write(4, [card("a", 0, 0, "four")]);
    project.boards = [...project.boards, { id: 4, name: "Last", path: "meanwhile/4.canvas" }];
    await up();
    page.back();
    await page.until(() => page.nodes["4/a"], "no last canvas");
    assert.ok(page.live.own.live !== before && page.say("note"), "the same history");
    await page.kill();
});

test("a copy of a group around a canvas and the tasks has only the cards of the plan", { skip }, async () => {
    const project = await new Project("around", { 1: [card("a", 0, 0, "one")] }, { tasks: { 7: 1, 8: 2 } }).make();
    const page = await new Page("anna", project).ready();
    await page.until(() => page.nodes["task-7"], "no tasks");
    const shown = Object.values(page.nodes);
    const [x, y] = ["x", "y"].map((side) => Math.min(...shown.map((node) => node[side])) - 200);
    const [width, height] = [["x", "width", x], ["y", "height", y]].map(([side, size, from]) => Math.max(...shown.map((node) => node[side] + node[size])) + 200 - from);
    page.live.add({ nodes: [{ id: "g", type: "group", label: "Around", x, y, width, height }, card("n", x + 10, y + 10, "note")], edges: [{ id: "e", fromNode: "n", toNode: "1/a" }] });
    await page.saved();
    const { nodes, edges } = page.live.getState();
    page.live.add(copies(packFree(nodes, edges, [page.nodes.g]), 30, 30));
    await page.saved();
    const said = async (id) => Object.values((await project.file(id)).nodes).map(({ label, text }) => label ?? text).filter((words) => words && !/^\[Project\]/.test(words)).sort();
    assert.deepEqual([await said(), await said(1)], [["Around", "Around", "note", "note"], ["one"]]);
    await page.kill();
});
