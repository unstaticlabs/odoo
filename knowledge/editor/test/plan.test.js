// The plan of a project against the real service: several canvases that look like one.
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import test, { after, before } from "node:test";

import { alone, card, Page, PLAN, Project, TASK, ZONE_OF } from "./project.js";
import { python, start, stop, wait } from "./tabs.js";

const skip = !existsSync(python) && "no Python environment for the live service";
before(() => skip || start());
after(() => skip || stop());

const frames = ({ nodes }) => Object.fromEntries(Object.values(nodes).filter(({ id }) => id === "tasks" || /^board-/.test(id)).map(({ id, x, y, width, height }) => [id, [x, y, width, height]]));
const apart = (all) => all.every(([x, y, width, height], at) => all.slice(at + 1).every(([a, b, c, d]) => x + width <= a || a + c <= x || y + height <= b || b + d <= y));

test("two people see each canvas and the tasks at the same places, written once", { skip }, async () => {
    const project = await new Project("places", { 1: [card("a", 0, 0), card("b", 900, 700)], 2: [card("a", -5000, 40)], 3: [] }, { tasks: { 7: 1, 8: 2 } }).make();
    const [anna, bob] = await Promise.all([new Page("anna", project).ready(), new Page("bob", project).ready()]);
    const places = frames(anna);
    assert.deepEqual(Object.keys(places), ["tasks", "board-1", "board-2", "board-3"]);
    assert.deepEqual(frames(bob), places);
    assert.ok(apart(Object.values(places)));
    assert.deepEqual(places["board-1"].slice(2), [1320, 950]);
    assert.deepEqual(places["board-2"].slice(2), [600, 400]);
    assert.deepEqual((await project.file()).nodes, {}, "looking at a plan wrote in it");
    // Both put a note at the same time.
    anna.live.addNode(card("n1", -900, -900, "from Anna"));
    bob.live.addNode(card("n2", -900, -700, "from Bob"));
    await Promise.all([anna.saved(), bob.saved()]);
    await anna.until(() => bob.say("from Anna") && anna.say("from Bob"), "no notes");
    assert.deepEqual([frames(anna), frames(bob)], [places, places]);
    const { nodes } = await project.file();
    assert.deepEqual(Object.keys(nodes).sort(), ["board-1", "board-2", "board-3", "n1", "n2", "tasks"]);
    assert.deepEqual(nodes["board-1"].file, "places/1.canvas");
    assert.deepEqual([nodes["board-2"].x, nodes["board-2"].y], places["board-2"].slice(0, 2));
    // Undo takes the note back, not the places.
    anna.live.undo.undo();
    await anna.saved();
    assert.deepEqual(Object.keys((await project.file()).nodes).sort(), ["board-1", "board-2", "board-3", "n2", "tasks"]);
    await Promise.all([anna.kill(), bob.kill()]);
});

test("the places that somebody chose stay when another page writes the first ones too", { skip }, async () => {
    // Which page the document prefers is chance: several projects, to have both.
    await Promise.all(Array.from({ length: 6 }, async (_, at) => {
        const project = await new Project(`chosen${at}`, { 1: [card("a", 0, 0)], 2: [card("b", 0, 0)], 3: [card("c", 0, 0)] }).make();
        const all = project.boards;
        const open = async (boards) => Promise.all(["anna", "bob"].map((person) => new Page(person, project, { boards }).ready()));
        const [anna, bob] = await open(all.slice(0, 2));
        const meanwhile = async (choose) => {
            await anna.away();
            anna.dropBy(["tasks"], 0, -40);
            await choose();
            await bob.saved();
            const [mine, tasks] = [frames(bob), frames(anna).tasks];
            anna.back();
            await anna.saved();
            await bob.until(() => String(frames(bob).tasks) === String(tasks), "not moved by Anna");
            assert.deepEqual([frames(anna), frames(bob)], [{ ...mine, tasks }, { ...mine, tasks }]);
        };
        // A plan that nobody changed yet.
        await meanwhile(async () => {
            bob.dropBy(["board-1"], 1500, 0);
            await bob.saved();
            bob.dropBy(["board-1"], 200, 300);
            bob.dropBy(["board-2"], 1500, 900);
            bob.live.patch(bob.live.nodes, "board-2", { "x-lock": true });
        });
        assert.equal(anna.nodes["board-2"]["x-lock"], true);
        // Then one more canvas.
        [anna, bob].forEach((page) => page.live.setBoards(all));
        await Promise.all([anna.ready(), bob.ready()]);
        await meanwhile(async () => {
            bob.dropBy(["board-3"], -2000, 900);
            await bob.saved();
            bob.live.setClosed(3, true);
        });
        assert.equal(anna.live.boards.get(3).closed, true);
        // Another app moves it: that is where it is.
        await Promise.all([anna.kill(), bob.kill()]);
        const { nodes } = await project.file();
        await project.write(PLAN, Object.values(nodes).map((node) => (node.id === "board-1" ? { ...node, x: 7000 } : node)));
        const later = await new Page("anna", project).ready();
        await later.until(() => later.nodes["board-1"].x === 7000, "not where the other app put it");
        await later.kill();
    }));
});

test("a canvas that grew since stays where somebody put it", { skip }, async () => {
    await Promise.all(Array.from({ length: 8 }, async (_, at) => {
        const project = await new Project(`grown${at}`, { 1: [card("a", 0, 0)], 2: [card("b", 0, 0)] }).make();
        const anna = await new Page("anna", project).ready();
        await anna.away();
        const tab = await alone("carl", project, 1).ready();
        tab.live.addNode(card("left", -1200, -900));
        await tab.saved();
        const bob = await new Page("bob", project).ready();
        bob.dropBy(["board-1"], 4000, 0);
        await bob.saved();
        const places = (page) => [frames(page)["board-1"], page.nodes["1/a"].x, page.nodes["1/a"].y];
        const mine = places(bob);
        anna.dropBy(["tasks"], 0, -40);
        const { tasks } = frames(anna);
        anna.back();
        await anna.saved();
        await bob.until(() => String(frames(bob).tasks) === String(tasks), "not moved by Anna");
        assert.deepEqual([places(anna), places(bob)], [mine, mine]);
        await Promise.all([anna.kill(), bob.kill(), tab.kill()]);
    }));
});

test("what is written on the plan is in the canvas, and the reverse", { skip }, async () => {
    const project = await new Project("both", { 1: { nodes: [card("a", 100, 100, "one"), card("b", 500, 100, "two")], edges: [{ id: "e", fromNode: "a", toNode: "b" }] }, 2: [card("a", 0, 0, "other")] }).make();
    const page = await new Page("anna", project).ready();
    const tab = await alone("bob", project, 1).ready();
    const other = page.say("other");
    page.live.writeText("1/a", "one more");
    await tab.until(() => tab.nodes.a.text === "one more", "not on the canvas alone");
    tab.live.writeText("b", "two more");
    await page.until(() => page.nodes["1/b"].text === "two more", "not on the plan");
    assert.equal(page.say("other"), other, "a card of another canvas was made again");
    // A new card and an arrow go in the file of the canvas under them, and keep the id that the page gave.
    const { x, y } = page.nodes["1/a"];
    page.live.add({ nodes: [card("new", x + 100, y + 200, "three")], edges: [{ id: "arrow", fromNode: "1/a", toNode: "new", label: "goes" }] });
    page.live.writeText("new", "three!");
    page.live.patch(page.live.nodes, "new", { color: "4", pos: [x + 120, y + 200], size: [300, 120] });
    assert.deepEqual([page.edges.arrow.fromNode, page.edges.arrow.toNode], ["1/a", "new"]);
    await tab.until(() => tab.nodes.new?.text === "three!" && tab.nodes.new.color === "4", "no new card");
    assert.deepEqual([tab.nodes.new.x, tab.nodes.new.y, tab.nodes.new.width], [220, 300, 300]);
    // Until it is on a disk, what Bob wrote keeps its card from being deleted.
    await tab.saved();
    page.live.move({ new: [x + 150, y + 250] });
    page.live.remove(["1/b"], []);
    await tab.until(() => tab.nodes.new.x === 250 && !tab.nodes.b, "not moved or not deleted");
    assert.deepEqual(tab.live.getState().edges.map(({ id }) => id), ["arrow"]);
    await page.saved();
    assert.deepEqual(Object.keys((await project.file(1)).nodes).sort(), ["a", "new"]);
    assert.deepEqual((await project.file()).nodes, {}, "the plan was written for nothing");
    await Promise.all([page.kill(), tab.kill()]);
});

test("a canvas that grows on the left stays where it is", { skip }, async () => {
    const project = await new Project("grows", { 1: [card("a", 0, 0), card("b", 1000, 800)], 2: [card("a", 0, 0)] }).make();
    const page = await new Page("anna", project).ready();
    page.live.addNode(card("note", -900, -900));
    const [a, before] = [page.nodes["1/a"], page.nodes["board-1"]];
    const tab = await alone("bob", project, 1).ready();
    tab.live.addNode(card("left", -600, -300));
    await page.until(() => page.nodes["1/left"], "no new card");
    const now = page.nodes["board-1"];
    assert.deepEqual([page.nodes["1/a"].x, page.nodes["1/a"].y], [a.x, a.y]);
    assert.deepEqual([now.x, now.y, now.width, now.height], [before.x - 600, before.y - 300, before.width + 600, before.height + 300]);
    // Moved, then read again by another page.
    page.drop({ "board-1": [now.x - 2000, now.y + 40], "1/a": [0, 0] });
    assert.deepEqual([page.nodes["1/a"].x, page.nodes["1/a"].y], [a.x - 2000, a.y + 40]);
    await page.saved();
    assert.equal(tab.nodes.a.x, 0, "the canvas itself changed");
    const other = await new Page("carl", project).ready();
    assert.deepEqual(other.live.getState().nodes.map(({ id, x, y }) => [id, x, y]).sort(), page.live.getState().nodes.map(({ id, x, y }) => [id, x, y]).sort());
    await Promise.all([page.kill(), tab.kill(), other.kill()]);
});

test("a card goes to another canvas with its arrows, and comes back with undo", { skip }, async () => {
    const project = await new Project("moves", {
        1: { nodes: [card("a", 0, 0, "one"), card("b", 400, 0, "two"), card("c", 800, 0, "three")], edges: [{ id: "ab", fromNode: "a", toNode: "b", label: "with" }, { id: "bc", fromNode: "b", toNode: "c", label: "stays" }] },
        // The same ids are taken there.
        2: [card("a", 0, 0, "other"), card("b", 0, 1000, "far")],
    }).make();
    const page = await new Page("anna", project).ready();
    const bob = await new Page("bob", project).ready();
    project.comments = [{ id: 1, canvas: 1, card: "a", x: 0, y: 0 }];
    const { x, y } = page.nodes["board-2"];
    page.drop({ "1/a": [x + 100, y + 400], "1/b": [x + 200, y + 550] });
    assert.deepEqual([page.say("one").id, page.say("one").x, page.say("two").x], ["1/a", x + 100, x + 200]);
    const labels = (one) => Object.fromEntries(Object.values(one.edges).map(({ label, fromNode, toNode }) => [label, [one.nodes[fromNode].text, one.nodes[toNode].text]]));
    assert.deepEqual(labels(page), { with: ["one", "two"], stays: ["two", "three"] });
    await page.saved();
    const texts = async (id) => Object.values((await project.file(id)).nodes).map(({ text }) => text).sort();
    assert.deepEqual([await texts(1), await texts(2)], [["three"], ["far", "one", "other", "two"]]);
    const [plan, one, two] = [await project.file(), await project.file(1), await project.file(2)];
    assert.deepEqual([Object.values(one.edges).length, Object.values(two.edges).map(({ label }) => label)], [0, ["with"]]);
    const [crossing] = Object.values(plan.edges);
    const moved = Object.values(two.nodes).find(({ text }) => text === "two");
    assert.deepEqual([crossing.fromNode, crossing.toNode, crossing["x-ends"], crossing.label], ["board-2", "board-1", { from: moved.id, to: "c" }, "stays"]);
    assert.equal(project.comments[0].canvas, 2);
    await bob.until(() => bob.all("one").length === 1 && bob.all("two").length === 1 && Object.keys(bob.edges).length === 2, "Bob sees something else");
    assert.deepEqual(labels(bob), labels(page));
    // Bob writes on it there, and Anna takes the move back.
    bob.live.writeText(bob.say("one").id, "one, says Bob");
    await page.until(() => page.say("one, says Bob"), "no words of Bob");
    page.live.undo.undo();
    assert.deepEqual([page.say("one, says Bob").id, page.nodes["1/a"].x < x], ["1/a", true]);
    await page.saved();
    assert.deepEqual([await texts(1), await texts(2)], [["one, says Bob", "three", "two"], ["far", "other"]]);
    assert.deepEqual(Object.keys((await project.file(1)).edges).sort(), ["ab", "bc"]);
    assert.deepEqual(Object.keys((await project.file()).edges), []);
    assert.deepEqual([project.comments[0].canvas, project.comments[0].card], [1, "a"]);
    page.live.undo.redo();
    await page.saved();
    assert.deepEqual([await texts(1), await texts(2)], [["three"], ["far", "one, says Bob", "other", "two"]]);
    assert.deepEqual(labels(page), { with: ["one, says Bob", "two"], stays: ["two", "three"] });
    await Promise.all([page.kill(), bob.kill()]);
});

test("undo and redo go over all the files, in the order of what this person did", { skip }, async () => {
    const project = await new Project("steps", { 1: [card("a", 0, 0, "one")], 2: [card("a", 0, 0, "two")] }).make();
    const page = await new Page("anna", project).ready();
    page.live.writeText("1/a", "one 1");
    page.live.writeText("2/a", "two 2");
    page.live.addNode(card("n", -900, -900, "note"));
    page.live.writeText("1/a", "one 1 3");
    page.live.change(() => ["1/a", "2/a", "n"].forEach((id) => page.live.patch(page.live.nodes, id, { color: "1" })));
    const now = () => [page.nodes["1/a"].text, page.nodes["2/a"].text, page.nodes.n?.text, page.nodes["1/a"].color, page.nodes["2/a"].color, page.nodes.n?.color];
    const seen = [now()];
    for (let i = 0; i < 5; i++) {
        page.live.undo.undo();
        seen.push(now());
    }
    assert.deepEqual(seen, [
        ["one 1 3", "two 2", "note", "1", "1", "1"],
        ["one 1 3", "two 2", "note", undefined, undefined, undefined],
        ["one 1", "two 2", "note", undefined, undefined, undefined],
        ["one 1", "two 2", undefined, undefined, undefined, undefined],
        ["one 1", "two", undefined, undefined, undefined, undefined],
        ["one", "two", undefined, undefined, undefined, undefined],
    ]);
    page.live.undo.undo();
    for (const one of seen.toReversed().slice(1)) {
        page.live.undo.redo();
        assert.deepEqual(now(), one);
    }
    await page.saved();
    await page.kill();
});
