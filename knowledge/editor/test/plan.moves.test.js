// Cards that change canvas on the plan of a project: whatever breaks, no word is lost.
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { rm } from "node:fs/promises";
import { join } from "node:path";
import test, { after, before } from "node:test";

import { HOME } from "../src/model.js";
import { alone, card, Page, PLAN, Project } from "./project.js";
import { crash, Device, files, python, start, stop, up, wait } from "./tabs.js";

const skip = !existsSync(python) && "no Python environment for the live service";
before(() => skip || start());
after(() => skip || stop());

const two = (name) => new Project(name, { 1: [card("a", 0, 0, "one"), card("b", 400, 0, "stays")], 2: [card("a", 0, 0, "other")] }).make();
/** What says each of these canvases, in their files. */
const texts = async (project, ...ids) => {
    const said = await Promise.all((ids.length ? ids : [1, 2, PLAN]).map(async (id) => Object.values((await project.file(id)).nodes).map(({ text }) => text).filter((text) => text && !text.startsWith("[Project]")).sort()));
    return said;
};
const answers = () => {
    let go;
    const answer = new Promise((done) => (go = done));
    return { answer, go };
};

test("the page is killed at any step of a move: the card is there again", { skip }, async () => {
    // Offline: nothing was sent.
    let project = await two("killed-offline");
    let page = await new Page("anna", project).ready();
    await page.away();
    page.dropIn("1/a", "board-2", 0, 120);
    page.live.writeText("1/a", "one, offline");
    assert.equal(page.all("one, offline").length, 1);
    await page.kill();
    page = await new Page("anna", project, { device: page.device }).ready();
    await page.saved();
    assert.deepEqual(await texts(project), [["one", "stays"], ["one, offline", "other"], []]);
    await page.kill();
    // The other file has it, the first one still too.
    project = await two("killed-between");
    page = await new Page("anna", project).ready();
    page.host.moveComments = () => new Promise(() => {});
    page.dropIn("1/a", "board-2", 0, 120);
    await page.until(() => page.live.getState().saved, "never sent");
    await wait(300);
    assert.deepEqual(await texts(project), [["one", "stays"], ["one", "other"], []]);
    assert.equal(page.all("one").length, 1, "this page shows it twice");
    await page.kill();
    page = await new Page("anna", project, { device: page.device }).ready();
    assert.equal(page.all("one").length, 2);
    await page.kill();
    // It was deleted from the first one here, and the server does not know yet.
    project = await two("killed-after");
    page = await new Page("anna", project).ready();
    page.host.moveComments = async () => page.cut(1);
    page.dropIn("1/a", "board-2", 0, 120);
    await page.until(() => !page.live.waiting.size, "never done");
    await page.kill();
    assert.deepEqual(await texts(project), [["one", "stays"], ["one", "other"], []]);
    page = await new Page("anna", project, { device: page.device }).ready();
    await page.saved();
    await wait(300);
    assert.deepEqual(await texts(project), [["stays"], ["one", "other"], []]);
    await page.kill();
});

test("a canvas gives up a card only once the other one has it", { skip }, async () => {
    const project = await two("order");
    const page = await new Page("anna", project).ready();
    page.cut(2);
    page.dropIn("1/a", "board-2", 0, 120);
    await wait(700);
    assert.deepEqual(await texts(project), [["one", "stays"], ["other"], []]);
    assert.equal(page.all("one").length, 1);
    // The page is left: it goes on unseen.
    page.leave();
    page.live.close();
    page.offline.clear();
    window.dispatchEvent(new Event("focus"));
    for (let i = 0; i < 100 && (await texts(project))[0].length > 1; i++) {
        await wait(50);
    }
    assert.deepEqual(await texts(project), [["stays"], ["one", "other"], []]);
    assert.ok(page.live._parts().every(({ live }) => !live), "a connection stays open");
});

test("words written on a card while it changes canvas go along, or stay beside", { skip }, async () => {
    const project = await two("written");
    const page = await new Page("anna", project).ready();
    const bob = await alone("bob", project, 1).ready();
    const { answer, go } = answers();
    page.host.moveComments = () => answer;
    page.dropIn("1/a", "board-2", 0, 120);
    await page.until(() => page.live.getState().saved, "never sent");
    bob.live.share({ editing: "a" });
    bob.live.writeText("a", "one, says Bob");
    await page.until(() => page.say("one, says Bob"), "not carried over");
    go();
    await bob.saved();
    await wait(300);
    assert.deepEqual(await texts(project), [["one, says Bob", "stays"], ["one, says Bob", "other"], []], "taken from under his hands");
    bob.live.writeText("a", "one, says Bob again");
    await bob.saved();
    bob.live.share({ editing: null });
    await page.saved();
    await wait(200);
    assert.deepEqual(await texts(project), [["stays"], ["one, says Bob again", "other"], []]);
    await Promise.all([page.kill(), bob.kill()]);
});

test("both files say something else about a card on its way: it stays in both", { skip }, async () => {
    const project = await two("both-changed");
    const page = await new Page("anna", project).ready();
    const [bob, carl] = await Promise.all([alone("bob", project, 1).ready(), alone("carl", project, 2).ready()]);
    page.cut(1);
    page.dropIn("1/a", "board-2", 0, 120);
    await carl.until(() => Object.values(carl.nodes).some(({ text }) => text === "one"), "not there");
    const { id } = Object.values(carl.nodes).find(({ text }) => text === "one");
    carl.live.writeText(id, "one, says Carl");
    bob.live.writeText("a", "one, says Bob");
    await Promise.all([bob.saved(), carl.saved()]);
    page.back();
    await page.saved();
    await wait(300);
    assert.deepEqual(await texts(project), [["one, says Bob", "stays"], ["one, says Carl", "other"], []]);
    assert.deepEqual([page.all("one, says Bob").length, page.all("one, says Carl").length], [1, 1]);
    await Promise.all([page.kill(), bob.kill(), carl.kill()]);
});

test("an arrow that somebody draws to a card on its way keeps it there", { skip }, async () => {
    const project = await two("arrow");
    const page = await new Page("anna", project).ready();
    const bob = await alone("bob", project, 1).ready();
    page.cut(1);
    page.dropIn("1/a", "board-2", 0, 120);
    bob.live.addEdge({ id: "new", fromNode: "b", toNode: "a", label: "see" });
    await bob.saved();
    page.back();
    await page.saved();
    await wait(300);
    assert.deepEqual(Object.keys((await project.file(1)).edges), ["new"]);
    assert.deepEqual(await texts(project), [["one", "stays"], ["one", "other"], []]);
    await Promise.all([page.kill(), bob.kill()]);
});

test("two people move the same card at once", { skip }, async () => {
    const project = await new Project("same", { 1: [card("a", 0, 0, "one"), card("z", 900, 600, "stays")], 2: [card("a", 0, 0, "other")], 3: [] }).make();
    const [anna, bob] = await Promise.all([new Page("anna", project).ready(), new Page("bob", project).ready()]);
    await Promise.all([anna.away(), bob.away()]);
    anna.dropIn("1/a", "board-2", 0, 120);
    anna.live.writeText("1/a", "one, says Anna");
    bob.dropIn("1/a", "board-3");
    bob.live.writeText("1/a", "one, says Bob");
    [anna, bob].forEach((page) => page.back());
    await Promise.all([anna.saved(), bob.saved()]);
    await wait(300);
    assert.deepEqual(await texts(project, 1, 2, 3), [["stays"], ["one, says Anna", "other"], ["one, says Bob"]]);
    // To the same canvas: twice there.
    await Promise.all([anna.away(), bob.away()]);
    [anna, bob].forEach((page) => page.dropIn("1/z", "board-3", 0, 100));
    anna.live.writeText("1/z", "stays, says Anna");
    bob.live.writeText("1/z", "stays, says Bob");
    [anna, bob].forEach((page) => page.back());
    await Promise.all([anna.saved(), bob.saved()]);
    await wait(300);
    assert.deepEqual(await texts(project, 1, 3), [[], ["one, says Bob", "stays, says Anna", "stays, says Bob"]]);
    await Promise.all([anna.kill(), bob.kill()]);
});

test("a card stays in its canvas when the other one does not take it", { skip }, async () => {
    const project = await two("refused");
    const page = await new Page("anna", project).ready();
    page.denied = new Set([2]);
    page.live.boards.get(2).live.socket.close();
    page.dropIn("1/a", "board-2", 0, 120);
    await page.until(() => page.nodes["board-2"] && page.live.getState().nodes.some(({ id, text }) => text === "one" && page.nodes[id]), "nothing");
    await page.until(() => !page.live.waiting.size, "still waits");
    assert.ok(page.all("one").some((node) => page.live._find(node.id).key === 1), "not back in its canvas");
    assert.deepEqual((await texts(project))[0], ["one", "stays"]);
    // The canvas it goes to is deleted meanwhile.
    page.denied = null;
    page.offline.clear();
    window.dispatchEvent(new Event("focus"));
    await page.saved();
    page.cut(2);
    const { id } = page.say("stays");
    page.dropIn(id, "board-2", 0, 120);
    page.live.setBoards(project.boards.slice(0, 1));
    await page.until(() => !page.live.waiting.size, "still waits");
    assert.equal(page.all("stays").length, 1);
    assert.deepEqual((await texts(project))[0].includes("stays"), true);
    page.live.undo.undo();
    await page.kill();
});

test("what somebody writes on a card stays when its move is undone before it arrives", { skip }, async () => {
    const project = await two("meanwhile");
    const [anna, bob] = await Promise.all([new Page("anna", project).ready(), new Page("bob", project).ready()]);
    const saved = () => Promise.all([anna.saved(), bob.saved()]);
    await anna.away(2);
    anna.dropIn("1/a", "board-2", 0, 120);
    bob.live.writeText("1/a", "one from Bob");
    await anna.until(() => anna.live.boards.get(1).content.nodes.some(({ text }) => text === "one from Bob"), "nothing from Bob");
    anna.live.undo.undo();
    assert.ok(anna.say("one from Bob") && !anna.say("one"), "not what Bob wrote");
    anna.back();
    await saved();
    assert.deepEqual(await texts(project), [["one from Bob", "stays"], ["other"], []]);
    // And there again, with it.
    anna.live.undo.redo();
    await saved();
    assert.deepEqual(await texts(project), [["stays"], ["one from Bob", "other"], []]);
    await Promise.all([anna.kill(), bob.kill()]);
});

test("undo and redo of a move that did not arrive yet", { skip }, async () => {
    const project = await two("undone");
    const page = await new Page("anna", project).ready();
    const home = [page.nodes["1/a"].x, page.nodes["1/a"].y];
    await page.away();
    page.dropIn("1/a", "board-2", 0, 120);
    const there = [page.nodes["1/a"].x, page.nodes["1/a"].y];
    page.live.undo.undo();
    assert.deepEqual([page.nodes["1/a"].x, page.nodes["1/a"].y], home);
    page.live.undo.redo();
    page.live.writeText("1/a", "one more");
    page.live.undo.undo();
    page.live.undo.undo();
    assert.deepEqual([page.say("one").x, page.say("one").y], home);
    page.live.undo.redo();
    assert.deepEqual([page.say("one").x, page.say("one").y], there);
    page.back();
    await page.saved();
    await wait(200);
    assert.deepEqual(await texts(project), [["stays"], ["one", "other"], []]);
    // Deleted there offline: it does not come back in the first canvas.
    await page.away();
    page.live.undo.undo();
    page.live.remove(["1/a"], []);
    page.back();
    await page.saved();
    await wait(200);
    assert.deepEqual(await texts(project), [["stays"], ["other"], []]);
    page.live.undo.undo();
    await page.saved();
    assert.equal(page.all("one").length, 1);
    await page.kill();
});

test("a card that goes on to a third canvas before it reached the second is there once", { skip }, async () => {
    const project = await new Project("twice", { 1: [card("a", 0, 0, "one")], 2: [], 3: [] }).make();
    const page = await new Page("anna", project).ready();
    // The last one answers first, then the others.
    for (const last of [2, 3, 1]) {
        await page.away();
        const step = (action, count) => Array.from({ length: count }, () => page.live.undo[action]());
        if (last === 2) {
            page.dropIn("1/a", "board-2");
            page.dropIn("1/a", "board-3");
        } else {
            step(last === 3 ? "undo" : "redo", 2);
        }
        page.back();
        page.cut(last);
        await wait(500);
        assert.equal(page.all("one").length, 1);
        page.back();
        await page.saved();
        await wait(200);
        assert.deepEqual(await texts(project, 1, 2, 3), last === 3 ? [["one"], [], []] : [[], [], ["one"]]);
        assert.equal(page.all("one").length, 1);
    }
    await page.kill();
});

test("a zone takes what it holds, and goes in a canvas only when it fits", { skip }, async () => {
    const zone = { id: "z", type: "group", label: "Zone", x: 100, y: 100, width: 400, height: 300 };
    const project = await new Project("zones", { 1: { nodes: [zone, card("in", 150, 150, "inside"), card("out", 1000, 0, "outside")], edges: [{ id: "e", fromNode: "in", toNode: "z" }] }, 2: [card("a", 0, 0, "small")] }).make();
    const page = await new Page("anna", project).ready();
    page.dropBy(["1/z", "1/in"], -3000, -3000);
    await page.saved();
    assert.deepEqual([await texts(project), Object.values((await project.file()).edges).length], [[["outside"], ["small"], ["inside"]], 1]);
    // Its middle is over the small canvas, and it is larger.
    const { x, y } = page.nodes["board-2"];
    const zoned = page.live.getState().nodes.find(({ label }) => label === "Zone");
    const inner = page.say("inside");
    const over = (left, top) => page.drop({ [zoned.id]: [left, top], [inner.id]: [left + 50, top + 50] });
    // Where a copy of it would go.
    const copied = (left, top, home) => page.live.homeFor({ type: "group", x: left, y: top, width: 400, height: 300, ...(home && { [HOME]: home }) });
    assert.deepEqual([copied(x + 100, y + 50), copied(x + 250, y + 150), copied(x + 100, y + 50, 1)], [2, undefined, 1]);
    over(x + 250, y + 150);
    await page.saved();
    assert.deepEqual((await texts(project))[2], ["inside"]);
    over(x + 100, y + 50);
    await page.saved();
    assert.deepEqual([await texts(project), Object.values((await project.file(2)).edges).length], [[["outside"], ["inside", "small"], []], 1]);
    await page.kill();
});

test("one canvas gets a new history while the others go on", { skip }, async () => {
    const project = await two("history");
    const page = await new Page("anna", project).ready();
    page.live.writeText("1/a", "one 1");
    page.live.writeText("2/a", "other 2");
    await page.saved();
    const { epoch } = page.live.boards.get(2).live;
    page.live.share({ editing: "2/a" });
    page.cut(2);
    page.live.writeText("2/a", "other 2, waiting");
    page.dropIn("1/a", "board-2", 0, 120);
    await crash();
    await rm(join(files(), `../state/history%2F2.canvas.state`));
    await up();
    page.back();
    await page.saved();
    await wait(300);
    assert.deepEqual(await texts(project), [["stays"], ["one 1", "other 2, waiting"], []]);
    assert.notEqual(page.live.boards.get(2).live.epoch, epoch);
    assert.deepEqual([page.all("one 1").length, page.all("other 2, waiting").length], [1, 1]);
    assert.equal(page.nodes["2/a"], undefined, "the field on the page would go on with the text of before");
    // What can still be undone is: the first words, in the other canvas.
    page.live.writeText(page.say("stays").id, "stays there");
    page.live.undo.undo();
    assert.ok(page.say("stays"));
    await page.kill();
});

test("anything can break at any time: every word is still on the plan", { skip, timeout: 300000 }, async (t) => {
    const seed = Number(process.env.SEED || Date.now() % 1e9);
    let state = seed;
    const random = (n) => ((state = (state * 1103515245 + 12345) % 2147483648), Math.floor((state / 2147483648) * n));
    const project = await new Project(`chaos-${seed}`, { 1: [card("a", 0, 0, " start1 ")], 2: [card("a", 0, 0, " start2 ")], 3: [] }).make();
    // Anna has the plan open twice, in one browser.
    const people = ["anna", "bob", "anna"];
    const devices = { anna: new Device(), bob: new Device() };
    const pages = await Promise.all(people.map((person) => new Page(person, project, { device: devices[person] }).ready()));
    t.after(() => pages.forEach((page) => page.live.end()));
    const words = new Set(["start1", "start2"]);
    const story = [];
    let [count, wiped] = [0, 0];
    const cards = (page) => page.live.getState().nodes.filter(({ type, text }) => type === "text" && text && !text.startsWith("[Project]"));
    for (let step = 0; step < Number(process.env.STEPS || 100); step++) {
        const who = random(pages.length);
        const page = pages[who];
        const say = (what) => story.push(`${step} ${people[who]}${who} ${[...page.offline]}: ${what}`);
        const action = random(100);
        const all = cards(page);
        const node = all[random(all.length)];
        const { ready, canWrite } = page.live.getState();
        if (action < 45 && ready && canWrite) {
            const word = `w${who}x${count++}`;
            if (!node || random(3) === 0) {
                page.live.addNode(card(`n${count}`, random(3000) - 800, random(2000) - 800, ` ${word} `));
                say(`${word} on n${count}`);
                words.add(word);
            } else if (page.live.text(node.id)) {
                const at = node.text.lastIndexOf(" ", random(node.text.length + 1)) + 1;
                page.live.writeText(node.id, `${node.text.slice(0, at)} ${word} ${node.text.slice(at)}`);
                say(`${word} on ${node.id}`);
                words.add(word);
            }
        } else if (action < 65 && node && ready && canWrite) {
            const frame = ["board-1", "board-2", "board-3"][random(3)];
            page.nodes[frame] && !page.nodes[frame][Object.getOwnPropertySymbols(page.nodes[frame])[0]].closed && page.dropIn(node.id, frame, random(200) - 100, random(200) - 100);
            say(`${node.id} (${node.text}) to ${frame}`);
        } else if (action < 70 && node && ready && canWrite) {
            page.drop({ [node.id]: [-1000 - random(500), -1000 - random(500)] });
            say(`${node.id} (${node.text}) out`);
        } else if (action < 78 && ready && canWrite) {
            const wordsIn = ({ text = "" }) => text.split(/\s+/).filter(Boolean);
            const shown = () => new Set(cards(page).flatMap(wordsIn));
            // Their own words, also in a file that a card is leaving: undo takes them from there, then from the other one.
            const own = () => new Set(page.live._parts().flatMap(({ key, content }) => content.nodes.flatMap((node) => wordsIn(node).filter((word) => word.startsWith(`w${who}x`)).map((word) => `${key} ${node.id} ${word}`))));
            const [old, held] = [shown(), own()];
            const what = random(3) ? "undo" : "redo";
            page.live.undo[what]();
            // It takes back the words that this person sees go.
            const [now, holds] = [shown(), own()];
            const taken = [...held].filter((one) => !holds.has(one)).map((one) => one.split(" ")[2]);
            const [gone, back] = [[...[...old].filter((word) => !now.has(word)), ...taken], [...now].filter((word) => !old.has(word))];
            gone.forEach((word) => words.delete(word));
            back.forEach((word) => words.add(word));
            say(`${what}: without ${gone}, with ${back}`);
        } else if (action < 88) {
            const ids = random(2) ? ["all"] : [[1, 2, 3, PLAN][random(4)]];
            page.offline.size ? page.back() : page.cut(...ids.filter((id) => id !== "all"));
            say(page.offline.size ? "cut" : "back");
        } else if (action < 95) {
            await page.kill();
            pages[who] = new Page(people[who], project, { device: page.device, store: page.store });
            say("killed");
        } else if (action < 97) {
            await crash();
            if (random(3) === 0 && wiped < 2) {
                wiped++;
                await rm(join(files(), "../state"), { recursive: true, force: true });
                story.push("wiped");
            }
            story.push("crash");
            await up();
        }
        await wait(random(40));
    }
    pages.forEach((page) => page.back());
    await Promise.all(pages.map((page) => page.saved()));
    await wait(500);
    await Promise.all(pages.map((page) => page.saved()));
    const said = (await texts(project, 1, 2, 3, PLAN)).flat().join(" ");
    const lost = [...words].filter((word) => !new RegExp(`\\b${word}\\b`).test(said));
    assert.deepEqual(lost, [], `seed ${seed}: ${lost.length} of ${words.size} words lost\n${story.join("\n")}\n${said}`);
    // All three pages show the same.
    const seen = pages.map((page) => cards(page).map(({ text }) => text).sort());
    assert.deepEqual([seen[1], seen[2]], [seen[0], seen[0]], `seed ${seed}`);
});
