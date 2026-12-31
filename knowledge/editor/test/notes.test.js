// Notes against the real service: whatever breaks, no word is lost.
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { mkdir, readFile, rm, writeFile } from "node:fs/promises";
import { join } from "node:path";
import test, { after, before } from "node:test";

import { crash, Device, files, PORT, python, start, stop, Tab, up, wait } from "./tabs.js";

const skip = !existsSync(python) && "no Python environment for the live service";
const { LiveNote } = await import("../src/note.js");
const { lookups } = await import("../src/note/lookups.js");
LiveNote.patience = 1500;

class NoteTab extends Tab {
    static Live = LiveNote;
    get text() {
        return this.live.text.toString();
    }
    /** Type at the end of what is there, or right after some words. */
    type(words, after) {
        const at = after ? this.text.indexOf(after) + after.length : this.live.text.length;
        this.live.change(() => this.live.text.insert(at, words));
    }
    says(text) {
        return this.until(() => this.text === text, `does not say ${JSON.stringify(text)}`);
    }
}
const onDisk = (name) => readFile(join(files(), name), "utf8");
const until = async (done, why) => {
    for (let i = 0; i < 200; i++) {
        if (await done()) {
            return;
        }
        await wait(25);
    }
    assert.fail(why);
};
/** Odoo gives a note another path. */
const moved = async (from, to) => assert.equal((await fetch(`http://127.0.0.1:${PORT}/move`, { method: "POST", body: `move.${from}>${to}` })).status, 200);
const open = (...tabs) => Promise.all(tabs.map(([person, note, device]) => new NoteTab(person, note, device).ready()));

before(() => skip || start());
after(() => skip || stop());

test("two people write in one paragraph, and one of them is cut", { skip }, async () => {
    const [anna, bob] = await open(["anna", "two.md"], ["bob", "two.md"]);
    anna.type("The kiln is hot.");
    await bob.says("The kiln is hot.");
    await anna.away();
    anna.type(" Anna adds this.");
    bob.type("very ", "is ");
    await bob.saved();
    assert.deepEqual([anna.live.getState().saved, anna.live.getState().kept], [false, true]);
    anna.back();
    await anna.saved();
    await bob.says("The kiln is very hot. Anna adds this.");
    assert.equal(await onDisk("two.md"), "The kiln is very hot. Anna adds this.");
    assert.ok(anna.device.empty && bob.device.empty);
    [anna, bob].forEach((tab) => tab.live.end());
});

test("a tab killed while offline: the text comes back at the next visit, once", { skip }, async () => {
    let [anna] = await open(["anna", "killed.md"]);
    anna.type("Before.");
    await anna.saved();
    await anna.away();
    for (const word of " Typed without network.".split(/(?= )/)) {
        anna.type(word);
    }
    await until(() => anna.live.getState().kept, "not kept");
    assert.equal(anna.device.rows.changes.size, 1, "one row, however much is typed");
    await anna.kill();
    assert.equal(await onDisk("killed.md"), "Before.");
    [anna] = await open(["anna", "killed.md", anna.device]);
    await anna.saved();
    assert.equal(anna.text, "Before. Typed without network.");
    assert.equal(await onDisk("killed.md"), "Before. Typed without network.");
    assert.ok(anna.device.empty);
    anna.live.end();
});

test("the server crashes and loses its history: each person's words are still there, once", { skip }, async () => {
    const [anna, bob] = await open(["anna", "crash.md"], ["bob", "crash.md"]);
    anna.type("# Plan\n\nFirst line.\n\nLast line.\n");
    await anna.saved();
    await bob.says(anna.text);
    anna.cut();
    bob.cut();
    anna.type(" By Anna.", "First line.");
    bob.type(" By Bob.", "Last line.");
    const { device } = anna;
    await until(() => anna.live.getState().kept && bob.live.getState().kept, "not kept");
    await anna.kill();
    await crash();
    await rm(join(files(), "../state"), { recursive: true });
    await up();
    bob.back();
    await bob.saved();
    const [again] = await open(["anna", "crash.md", device]);
    await again.saved();
    const all = "# Plan\n\nFirst line. By Anna.\n\nLast line. By Bob.\n";
    await bob.says(all);
    assert.equal(again.text, all);
    assert.equal(await onDisk("crash.md"), all);
    // Whatever comes twice counts once.
    again.type("End.");
    await again.saved();
    await bob.says(`${all}End.`);
    assert.ok(device.empty);
    [again, bob].forEach((tab) => tab.live.end());
});

test("typing goes on while the page changes to the new history", { skip }, async () => {
    const [anna] = await open(["anna", "going.md"]);
    anna.type("One.");
    await anna.saved();
    await crash();
    await rm(join(files(), "../state"), { recursive: true });
    anna.type(" Two.");
    await until(() => anna.live.getState().kept, "not kept");
    await up();
    await anna.until((state) => state.ready && state.canWrite && state.link === "live", "not back");
    anna.type(" Three.");
    await anna.saved();
    await until(() => /Two\./.test(anna.text), "lost the second sentence");
    await anna.saved();
    const words = (await onDisk("going.md")).split(" ").sort();
    assert.deepEqual(words, ["One.", "Three.", "Two."]);
    anna.live.end();
});

test("two tabs of one person, both closed offline", { skip }, async () => {
    const device = new Device();
    const [one, two] = await open(["anna", "tabs.md", device], ["anna", "tabs.md", device]);
    one.type("Start.\n");
    await two.says("Start.\n");
    await one.saved();
    one.cut();
    two.cut();
    one.type("From one.\n");
    two.type("From two.\n");
    await until(() => one.live.getState().kept && two.live.getState().kept, "not kept");
    await one.kill();
    await two.kill();
    const [again] = await open(["anna", "tabs.md", device]);
    await again.saved();
    assert.deepEqual(again.text.split("\n").sort(), ["", "From one.", "From two.", "Start."]);
    assert.ok(device.empty);
    again.live.end();
});

test("a device that is slow or full: the page says so, and keeps the last text", { skip }, async () => {
    const device = new Device();
    const [anna] = await open(["anna", "slow.md", device]);
    const put = device.put.bind(device);
    const waiting = [];
    device.put = (store, row) => new Promise((done) => waiting.push(() => done(put(store, row))));
    await anna.away();
    anna.type("a");
    await until(() => waiting.length, "nothing written");
    anna.type("b");
    anna.type("c");
    assert.equal(anna.live.getState().kept, false);
    waiting.shift()();
    await until(() => waiting.length, "the last text is not written");
    assert.equal(anna.live.getState().kept, false);
    waiting.shift()();
    await until(() => anna.live.getState().kept, "never kept");
    assert.deepEqual([waiting.length, [...device.rows.changes.values()].map(({ now }) => now)], [0, ["abc"]]);
    device.put = () => Promise.reject(new Error("full"));
    anna.type("d");
    await until(() => anna.live.pending[0].refused, "not refused");
    assert.equal(anna.live.getState().kept, false);
    device.put = put;
    anna.type("e");
    await until(() => anna.live.getState().kept, "never kept again");
    assert.equal([...device.rows.changes.values()][0].now, "abcde");
    anna.back();
    await anna.saved();
    assert.equal(await onDisk("slow.md"), "abcde");
    assert.ok(device.empty);
    anna.live.end();
});

test("the same paragraph changed in a file, as Obsidian does, while someone writes in it", { skip }, async () => {
    await mkdir(join(files(), "Shop"), { recursive: true });
    await writeFile(join(files(), "Shop/Kiln.md"), "The kiln takes two hours.\r\nNext line.\r\n");
    const [anna] = await open(["anna", "Shop~Kiln.md"]);
    assert.equal(anna.text, "The kiln takes two hours.\nNext line.\n");
    await anna.away();
    anna.type(" at night", "hours");
    await writeFile(join(files(), "Shop/Kiln.md"), "The kiln takes three hours.\r\nNext line.\r\n");
    anna.back();
    await anna.says("The kiln takes three hours at night.\nNext line.\n");
    await anna.saved();
    await until(async () => (await onDisk("Shop/Kiln.md")).includes("night"), "not written");
    assert.equal(await onDisk("Shop/Kiln.md"), "The kiln takes three hours at night.\r\nNext line.\r\n");
    anna.live.end();
});

test("access is taken away: the text that waits is given back", { skip }, async () => {
    const [anna] = await open(["anna", "away.md"]);
    anna.type("Kept words.");
    await anna.saved();
    await anna.away();
    anna.type(" And new ones.");
    const image = anna.live.addImage(new File(["png"], "Four à bois.png", { type: "image/png" }));
    await anna.kill();
    const given = await new Promise((done) => {
        const openSession = async () => {
            throw Object.assign(new Error("denied"), { denied: true });
        };
        new LiveNote({ ...anna.host, openSession, onEnd: (live) => done(live.waitingFiles("away", "Kept/")) }).close();
    });
    assert.deepEqual(given.map(([path]) => path), ["Kept/away.md", `Kept/${image.split("/").at(-1)}`]);
    assert.equal(given[0][1], "Kept words. And new ones.");
});

test("an image shows before it is sent, and arrives in the folder of the note", { skip }, async () => {
    const [anna, bob] = await open(["anna", "Shop~Photos.md"], ["bob", "Shop~Photos.md"]);
    await anna.away();
    const path = anna.live.addImage(new File(["png"], "kiln.png", { type: "image/png" }));
    assert.match(path, /^Shop\/images\/kiln-[0-9a-f]{16}\.png$/);
    assert.equal(await (await anna.live.image(path)).text(), "png");
    assert.equal(await (await anna.live.image(path.split("/").at(-1))).text(), "png", "as the note writes it");
    anna.type(`![[${path.split("/").at(-1)}]]`);
    anna.back();
    await anna.saved();
    await bob.says(anna.text);
    assert.equal(await (await bob.live.image(path.split("/").at(-1))).text(), "png");
    assert.equal(await onDisk(path), "png");
    [anna, bob].forEach((tab) => tab.live.end());
});

test("an image waits while its note goes to another folder", { skip }, async () => {
    const [anna, bob] = await open(["anna", "Shop~Trip.md"], ["bob", "Shop~Trip.md"]);
    bob.type("Hello ");
    await bob.saved();
    await anna.says("Hello ");
    await anna.away();
    const name = anna.live.addImage(new File(["png"], "boat.png", { type: "image/png" })).split("/").at(-1);
    anna.type(`![[${name}]]`);
    await wait(50);
    bob.live.end();
    await moved("Shop/Trip.md", "Attic/Trip.md");
    await anna.kill();
    // Another visit finds it on this device.
    const later = new NoteTab("anna", "Attic~Trip.md", anna.device);
    later.host.key = anna.host.key;
    later.live.end();
    later.open();
    await later.says(`Hello ![[${name}]]`);
    await later.saved();
    assert.equal(await onDisk(`Attic/images/${name}`), "png");
    assert.ok(anna.device.empty);
    later.live.end();
});

test("an image that comes late shows in a note that is open", { skip }, async () => {
    const [anna, bob] = await open(["anna", "Shop~Late.md"], ["bob", "Shop~Late.md"]);
    await anna.away();
    const path = anna.live.addImage(new File(["png"], "lamp.png", { type: "image/png" }));
    const name = path.split("/").at(-1);
    let known;
    const drawn = () => (known.load(name), known.load("none.png"));
    known = lookups({ image: (file) => bob.live.image(file), onImages: (arrived) => (bob.live.imageListeners.add(arrived), () => bob.live.imageListeners.delete(arrived)) }, drawn);
    drawn();
    await until(() => known.image(name) === null && known.image("none.png") === null);
    anna.back();
    await until(() => known.image(name)?.url);
    assert.equal(known.image("none.png"), null);
    known.close();
    assert.equal(bob.live.imageListeners.size, 0);
    // Without an answer, nobody says that the image does not exist.
    const alone = lookups({ image: async () => undefined }, () => assert.fail("nothing to draw again"));
    alone.load(name);
    await wait(20);
    assert.equal(alone.image(name), undefined);
    alone.close();
    [anna, bob].forEach((tab) => tab.live.end());
});

test("two notes may give one name to two images", () => {
    const [here, there, then] = ["1", "2", "1/a0"].map((shows) => lookups({ shows }, () => {}));
    here.measured("images/kiln.png", 300, 200);
    assert.deepEqual(here.size("images/kiln.png"), { width: 300, height: 200 });
    assert.deepEqual([there, then].map((known) => known.size("images/kiln.png")), [undefined, undefined]);
    [here, there, then].forEach((known) => known.close());
});

test("an earlier version comes back, one undo leaves it, and nobody loses a word", { skip }, async () => {
    const [anna, bob] = await open(["anna", "versions.md"], ["bob", "versions.md"]);
    anna.type("First words.");
    await anna.saved();
    await bob.says("First words.");
    const old = anna.text;
    anna.type(" More.");
    await anna.saved();
    await bob.says("First words. More.");
    anna.live.restore(old);
    await bob.says("First words.");
    bob.type(" By Bob.");
    await anna.says("First words. By Bob.");
    anna.live.undo.undo();
    await until(() => ["More.", "By Bob."].every((words) => bob.text.includes(words)), "a word is lost");
    await anna.saved();
    const { versions } = await anna.live.versions();
    assert.ok(versions.length);
    assert.equal(typeof (await anna.live.version(versions[0].id)), "string");
    [anna, bob].forEach((tab) => tab.live.end());
});

test("anything can break at any time: every word is still there", { skip }, async () => {
    const random = (count) => Math.floor(Math.random() * count);
    const devices = [new Device(), new Device()];
    let tabs = await open(["anna", "storm.md", devices[0]], ["bob", "storm.md", devices[1]]);
    const said = [];
    let wiped = false;
    for (let step = 0; step < 60; step++) {
        const at = random(2);
        const word = `w${step}`;
        if (tabs[at].live.getState().canWrite && tabs[at].live.getState().ready) {
            tabs[at].type(`${word}\n`);
            said.push(word);
        }
        const luck = random(12);
        if (luck === 0) {
            tabs[at].cut();
        } else if (luck < 3) {
            tabs[at].back();
        } else if (luck === 3) {
            await until(() => tabs[at].live.getState().kept, "not kept");
            await tabs[at].kill();
            tabs[at] = new NoteTab(tabs[at].person, "storm.md", devices[at]);
        } else if (luck === 4) {
            await crash();
            if (step % 2) {
                await rm(join(files(), "../state"), { recursive: true, force: true });
                wiped = true;
            }
            await up();
        }
        await wait(random(30));
    }
    tabs.forEach((tab) => tab.back());
    await Promise.all(tabs.map((tab) => tab.saved()));
    await until(() => tabs[0].text === tabs[1].text, "not the same text");
    await Promise.all(tabs.map((tab) => tab.saved()));
    const kept = (await onDisk("storm.md")).split("\n").filter(Boolean);
    // A service that lost its whole history may get the same words from two people. It keeps both.
    assert.deepEqual((wiped ? [...new Set(kept)] : kept).sort(), said.sort());
    assert.ok(devices.every((device) => device.empty));
    tabs.forEach((tab) => tab.live.end());
});
