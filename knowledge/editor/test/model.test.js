import assert from "node:assert/strict";
import test from "node:test";

import { arrange, beside, readingOrder, sameZones, smooth, snap, tidied } from "../src/arrange.js";
import { starts } from "../src/starts.js";
import {
    COLUMN, FRAME, HOME, TASKS, besideLink, carried, copies, edgeSides, freeSlot, headHalf, homeOf, imageName, inkOn, insideGroup, loosePoints, named, nextItem, onlyLink, packFree, pictured, react, reactions, resized, textChange, textSize, touch, whyRefused, zonesUnder,
} from "../src/model.js";
import { pictureScale } from "../src/picture.js";

const zone = (id, x, y, width, height, field, value) => ({
    id, type: "group", x, y, width, height, "x-odoo-zone": { model: "project.task", field, value },
});
const card = { id: "c", type: "text", x: 40, y: 40, width: 200, height: 80, "x-odoo": { model: "project.task", id: 7 } };

test("a stage column and a priority row both apply to one card", () => {
    const nodes = [zone("s", 0, 0, 400, 900, "stage_id", 1), zone("p", 0, 0, 900, 300, "priority", "1"), card];
    assert.deepEqual(zonesUnder(nodes, card).map((z) => z.id).sort(), ["p", "s"]);
});

test("the smallest zone of a field wins", () => {
    const nodes = [zone("big", 0, 0, 900, 900, "stage_id", 1), zone("small", 0, 0, 300, 300, "stage_id", 2), card];
    assert.deepEqual(zonesUnder(nodes, card).map((z) => z.id), ["small"]);
});

test("a group carries what it contains, never a larger group", () => {
    const small = zone("small", 0, 0, 300, 300, "stage_id", 1);
    const big = zone("big", -100, -100, 600, 600, "stage_id", 2);
    assert.deepEqual(insideGroup([small, big, card], small).map((n) => n.id), ["c"]);
    assert.deepEqual(insideGroup([small, big, card], big).map((n) => n.id), ["small", "c"]);
    assert.deepEqual(carried([small, big, { ...card, "x-lock": true }], big).map((n) => n.id), ["small"]);
    // A task stays in its column when the column is locked.
    assert.deepEqual(carried([{ ...small, "x-lock": true }, big, card], big), []);
});

test("a free place avoids the cards already there", () => {
    const target = zone("z", 0, 0, 500, 500, "stage_id", 1);
    assert.deepEqual(freeSlot([target, { ...card, id: "other", x: 20, y: 20 }], target, card), [240, 20]);
});

test("a card that changes stage goes to the part of the zone where it keeps its milestone", () => {
    // Two stages side by side, two milestones across them.
    const all = [
        zone("ideas", 0, 0, 400, 900, "stage_id", 1), zone("doing", 500, 0, 400, 900, "stage_id", 2),
        zone("first", 0, 0, 900, 400, "milestone_id", 8), zone("second", 0, 500, 900, 400, "milestone_id", 9),
    ];
    const low = { ...card, y: 540 };
    assert.deepEqual(homeOf([...all, low], low, { field: "stage_id", value: 2 }), { x: 500, y: 500, width: 400, height: 400 });
    assert.deepEqual(homeOf([...all, low], low, { field: "milestone_id", value: 8 }), { x: 0, y: 0, width: 400, height: 400 });
    // Where they do not cross, the change decides.
    const apart = zone("waiting", 2000, 0, 400, 400, "stage_id", 4);
    assert.equal(homeOf([...all, apart, low], low, { field: "stage_id", value: 4 }), apart);
    assert.equal(homeOf([...all, low], low, { field: "stage_id", value: 3 }), undefined);
});

test("edges without sides face each other", () => {
    const right = { ...card, id: "r", x: 900 };
    assert.deepEqual(edgeSides({}, card, right), ["right", "left"]);
    assert.deepEqual(edgeSides({}, right, card), ["left", "right"]);
    assert.deepEqual(edgeSides({ fromSide: "top" }, card, right), ["top", "left"]);
});

test("a text change rebuilds the new text and never splits an emoji", () => {
    const samples = ["", "a", "abc", "👋", "👍", "a👋b", "a👍b", "👋👋", "été", "aaa", "aabaa"];
    for (const before of samples) {
        for (const after of samples) {
            const { at, remove, insert } = textChange(before, after);
            assert.equal(before.slice(0, at) + insert + before.slice(at + remove), after, `${before} -> ${after}`);
            assert.ok((before.slice(at, at + remove) + insert).isWellFormed(), `${before} -> ${after}`);
        }
    }
});

test("a word typed before a similar one stays whole", () => {
    assert.deepEqual(textChange("a water", "a wine water"), { at: 2, remove: 0, insert: "wine " });
    assert.deepEqual(textChange("🐋a", "🐋🐋a"), { at: 2, remove: 0, insert: "🐋" });
});

test("each of two opposite arrows is picked near its own head", () => {
    const there = headHalf("M0,0 C100,0 200,0 300,0");
    const back = headHalf("M300,0 C200,0 100,0 0,0");
    assert.equal(there[0], "M150,0 C200,0 250,0 300,0");
    assert.equal(back[0], "M150,0 C100,0 50,0 0,0");
    assert.deepEqual([there[1], back[1]], [225, 75]);
    // An arrow drawn backwards has its head at its start.
    assert.equal(headHalf("M0,0 C100,0 200,0 300,0", true)[0], back[0]);
});

test("only a link on its own becomes a link card", () => {
    assert.equal(onlyLink("https://site.example/a?b=1"), "https://site.example/a?b=1");
    for (const text of ["see https://site.example", "https://a.example\nhttps://b.example", "javascript:alert(1)", "https://", "note"]) {
        assert.equal(onlyLink(text), null);
    }
});

test("a pasted text gets room for its lines", () => {
    assert.deepEqual(textSize("short"), [280, 60]);
    assert.ok(textSize("line\n".repeat(20))[1] > 400);
    assert.deepEqual(textSize("x".repeat(100000)), [440, 900]);
});

test("a picture of a zone shows its cards and the arrows between them", () => {
    const zone = { id: "zone", type: "group", x: 0, y: 0, width: 400, height: 400 };
    const card = (id, x) => ({ id, type: "text", x, y: 50, width: 100, height: 60 });
    const nodes = [zone, card("a", 20), card("b", 200), card("out", 900)];
    const edges = [["ab", "a", "b"], ["leaves", "b", "out"]].map(([id, fromNode, toNode]) => ({ id, fromNode, toNode }));
    const shown = pictured(nodes, edges, [zone]);
    assert.deepEqual([[...shown.nodes], [...shown.edges]], [["zone", "a", "b"], ["ab"]]);
    assert.deepEqual([...pictured(nodes, edges, [nodes[1]]).nodes], ["a"]);
});

test("a picture is sharp, and never larger than a browser can draw", () => {
    assert.equal(pictureScale(1000, 800), 4);
    for (const [width, height] of [[6000, 3000], [40000, 200], [300, 60000], [20000, 20000]]) {
        const scale = pictureScale(width, height);
        assert.ok(Math.max(width, height) * scale <= 12000.5 && width * height * scale ** 2 <= 40.1e6 && scale >= 0.2);
    }
});

test("the ink stays readable on a color given in full", () => {
    assert.deepEqual(["#ffe299", "#fff", "#1b1f3b", "#c2e5ffb3"].map(inkOn), ["#1e1e1e", "#1e1e1e", "#ffffff", "#1e1e1e"]);
});

test("several arrows between two cards touch a side at different places", () => {
    const card = { width: 200, height: 100 };
    assert.deepEqual([touch(card, "right", 0.25), touch(card, "top", 1), touch(card, "left"), touch(card, "left", 7)], [[0, -25], [100, 0], [0, 0], [0, 0]]);
});

const plain = (id, x, y, width, height) => ({ id, type: "text", x, y, width, height });
const row = [plain("a", 0, 0, 100, 100), plain("b", 130, 30, 100, 50), plain("c", 500, 10, 100, 80)];

test("cards line up, with the same space between them, and a zone takes what it holds", () => {
    assert.deepEqual(arrange("bottom", row, row), { a: [0, 0], b: [130, 50], c: [500, 20] });
    assert.deepEqual(arrange("across", row, row), { a: [0, 0], b: [250, 30], c: [500, 10] });
    assert.deepEqual(arrange("tidy", row, row), { a: [0, 0], b: [120, 0], c: [240, 0] });
    const zone = { ...plain("z", 400, 300, 300, 200), type: "group" };
    const inside = plain("i", 420, 320, 50, 50);
    // The card inside is chosen too: it moves once, with its zone.
    assert.deepEqual(arrange("top", [...row, zone, inside], [row[0], zone, inside]), { a: [0, 0], z: [400, 0], i: [420, 20] });
});

const area = (id, x, y, width, height, value) => ({ ...plain(id, x, y, width, height), type: "group", "x-odoo-zone": { model: "project.task", field: "stage_id", value } });
const task = (id, x, y, width = 240, height = 90) => ({ ...plain(id, x, y, width, height), "x-odoo": { model: "project.task", id } });

test("tidying a zone frees the cards that cover each other, and the zone gets longer to hold them", () => {
    const zone = area("z", 0, 0, 200, 240);
    const [tall, covered, other] = [plain("a", 10, 40, 160, 180), plain("b", 14, 100, 160, 60), plain("c", 400, 40, 160, 60)];
    assert.deepEqual(tidied([zone, tall, covered, other], zone), { places: { a: [10, 10], b: [10, 210] }, sizes: { z: [200, 280] } });
    // Cards that already fit: the zone keeps its size.
    assert.deepEqual(tidied([zone, plain("d", 30, 30, 100, 50)], zone), { places: { d: [10, 10] }, sizes: { z: [200, 240] } });
});

test("tidying a zone moves what lies below it, and nothing beside it", () => {
    const [zone, right, below, under] = [area("z", 0, 0, 340, 200, 1), area("r", 380, 0, 340, 600, 2), area("b", 0, 240, 340, 200, 3), area("u", 380, 660, 340, 200, 4)];
    // Two cards side by side in a zone too narrow for both: one goes below the other.
    const cards = [task(1, 10, 60), task(2, 150, 70), task(3, 400, 300), task(4, 20, 260), task(5, 400, 680)];
    const nodes = [zone, right, below, under, ...cards];
    assert.deepEqual(tidied(nodes, zone), { places: { 1: [10, 10], 2: [10, 120], b: [0, 260], 4: [20, 280], u: [380, 680], 5: [400, 700] }, sizes: { z: [340, 220] } });
    // A zone around them gets as much longer.
    const all = { ...area("all", -20, -20, 800, 900), "x-odoo-zone": undefined };
    assert.deepEqual(tidied([all, ...nodes], zone).sizes, { z: [340, 220], all: [800, 920] });
    // Locked, it keeps its size, and so does the zone itself.
    assert.equal(tidied([{ ...all, "x-lock": true }, ...nodes], zone), null);
    const own = { ...zone, "x-lock": true };
    assert.equal(tidied([own, ...nodes.slice(1)], own), null);
    // With room enough, nothing of them changes: what is inside may be tidied.
    const [wide, held] = [{ ...area("w", 0, 0, 340, 400, 1), "x-lock": true }, task(9, 40, 80)];
    assert.deepEqual(tidied([{ ...all, "x-lock": true }, wide, held], wide).places, { 9: [10, 10] });
    // A locked card stays: nothing moves when it would have to.
    const lock = (id) => nodes.map((node) => (node.id === id ? { ...node, "x-lock": true } : node));
    assert.equal(tidied(lock(4), zone), null);
    assert.deepEqual(tidied(lock(1), zone).places, { 2: [10, 170], b: [0, 310], 4: [20, 330], u: [380, 730], 5: [400, 750] });
});

test("whatever the canvas, tidying a zone changes no stage, covers no card and moves no locked one", () => {
    let seed = 7;
    const any = (from, to) => from + ((seed = (seed * 48271) % 2147483647) % (to - from + 1));
    const meet = (a, b) => a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
    let tidy = 0;
    for (let round = 0; round < 500; round++) {
        // Stages in two lines, sometimes a little over each other, in a frame or not.
        const zones = [0, 1, 2, 3, 4, 5].map((n) => area(`z${n}`, (n % 3) * 340 + any(-15, 15), Math.floor(n / 3) * 460 + any(-15, 15), any(280, 340), any(200, 440), n));
        const frame = round % 2 ? [{ ...plain("f", -60, -60, 1200, 1100), type: "group", ...(round % 4 === 3 && { "x-lock": true }) }] : [];
        const cards = Array.from({ length: 14 }, (_, n) => ({ ...task(n, any(-40, 1000), any(-40, 860), any(60, 300), any(40, 160)), ...(any(0, 9) ? {} : { "x-lock": true }) }));
        const nodes = [...frame, ...zones, ...cards];
        const zone = zones[any(0, 5)];
        const found = tidied(nodes, zone);
        if (!found) {
            continue;
        }
        tidy++;
        assert.ok(sameZones(nodes, found.places, found.sizes), `round ${round}`);
        assert.ok(Object.keys(found.places).every((id) => !nodes.find((node) => String(node.id) === id)["x-lock"]));
        assert.ok(Object.entries(found.sizes).every(([id, [width, height]]) => {
            const node = nodes.find((one) => String(one.id) === id);
            return !node["x-lock"] || (width === node.width && height === node.height);
        }), `round ${round}`);
        assert.ok(!(zone.id in found.places) && found.sizes[zone.id][0] === zone.width);
        const after = nodes.map((node) => ({ ...node, x: found.places[node.id]?.[0] ?? node.x, y: found.places[node.id]?.[1] ?? node.y }));
        const ours = after.filter((node) => node["x-odoo"] && zonesUnder(nodes, cards.find(({ id }) => id === node.id)).includes(zone) && found.places[node.id]);
        for (const card of ours.filter(({ width }) => width <= zone.width - 20)) {
            assert.ok(!after.some((other) => other !== card && other.type !== "group" && meet(card, other) && (ours.includes(other) ? other.width <= zone.width - 20 : other["x-lock"])), `round ${round}: ${card.id}`);
        }
    }
    assert.ok(tidy > 300, `${tidy} of 500`);
});

test("a card that comes near another one lines up with it, and only then", () => {
    const box = { x: 700, y: 3, width: 100, height: 60 };
    assert.deepEqual(snap(box, row, 6), { dx: 0, dy: -3, lines: [[0, 0, 800, 0]] });
    assert.deepEqual(snap({ ...box, y: 200 }, row, 6), { dx: 0, dy: 0, lines: [] });
});

test("another card next to one never covers a third", () => {
    assert.deepEqual(beside(row, row[0], "right", 30), { x: 130, y: 120, width: 100, height: 100 });
    assert.deepEqual(beside(row, row[2], "right", 30), { x: 630, y: 10, width: 100, height: 80 });
});

test("copies are tied to each other, and never make a second zone for a stage", () => {
    const zone = { ...plain("z", 0, 0, 300, 300), type: "group", "x-odoo-zone": { value: 7 } };
    const edges = [{ id: "e", fromNode: "z", toNode: "a" }, { id: "out", fromNode: "a", toNode: "b" }];
    const made = copies({ nodes: [zone, row[0]], edges }, 10, 20);
    assert.deepEqual(made.nodes.map(({ x, y }) => [x, y]), [[10, 20], [10, 20]]);
    assert.ok(!("x-odoo-zone" in made.nodes[0]) && !["z", "a"].includes(made.nodes[0].id));
    assert.deepEqual(made.edges.map(({ fromNode, toNode }) => [fromNode, toNode]), [made.nodes.map(({ id }) => id)]);
    assert.deepEqual(copies({ nodes: [zone] }, 0, 0, () => false).nodes[0]["x-odoo-zone"], { value: 7 });
    copies({ nodes: [zone] }, 10, 20, (link, copy) => assert.deepEqual([link, copy.x, copy.y], [{ value: 7 }, 10, 20]));
});

test("a task copied to another canvas keeps its note and not its name", () => {
    const [ref, url] = [{ "x-odoo": { model: "project.task", id: 9 } }, "https://odoo.test/odoo/project.task/9"];
    assert.equal(named({ ...ref, text: `[A (secret) plan](${url})\nask Anna` }), `[#9](${url})\nask Anna`);
    assert.equal(named({ ...ref, text: "What somebody wrote" }), "[#9]()\nWhat somebody wrote");
    assert.equal(named({ ...ref, text: `Ask [Anna](https://a.test/2) about [A secret plan](${url}), and (Bob) too` }), `Ask [Anna](https://a.test/2) about [#9](${url}), and (Bob) too`);
    assert.equal(besideLink({ ...ref, text: `[Plan](${url}), and the plan of Bob\nask Anna` }), ", and the plan of Bob\nask Anna");
    assert.equal(besideLink({ ...ref, text: "What somebody wrote" }), "What somebody wrote");
    assert.equal(besideLink({ "x-odoo": { model: "website", id: 9 }, text: "[Site](https://odoo.example.com/odoo/m-website/9)" }), "");
    assert.equal(named({ ...ref, text: `[#9](${url})\nask Anna` }, { label: "Plan [v2]", url }), `[Plan v2](${url})\nask Anna`);
});

test("a card grows as much as its letters", () => {
    assert.deepEqual(resized({ width: 100, height: 31, "x-look": { shape: "text", size: 16 } }, 24), { "x-look": { shape: "text", size: 24 }, size: [150, 47] });
});

test("the free ends of an arrow go with it, unless another arrow uses them", () => {
    const point = (id) => ({ ...plain(id, 0, 0, 12, 12), "x-look": { shape: "point" } });
    const edges = [{ id: "e", fromNode: "p", toNode: "q" }, { id: "f", fromNode: "q", toNode: "a" }];
    assert.deepEqual(loosePoints([point("p"), point("q"), row[0]], edges, new Set(["e"])), ["p"]);
});

test("a line drawn by hand keeps its shape with few points", () => {
    const wave = Array.from({ length: 200 }, (_, x) => [x, 10 * Math.sin(x / 20)]);
    assert.deepEqual(smooth([[0, 0], [200, 0], [100, 0]], 0.8), [[0, 0], [200, 0], [100, 0]], "drawn beyond its end");
    const few = smooth(wave, 0.8);
    assert.ok(few.length < 30);
    for (const [x, y] of wave) {
        const next = few.findIndex((point) => point[0] >= x);
        const [[ax, ay], [bx, by]] = [few[Math.max(next - 1, 0)], few[next]];
        assert.ok(Math.abs(y - (ay + ((by - ay) * (x - ax)) / (bx - ax || 1))) < 1);
    }
});

test("Enter continues a list, and ends it on an empty line", () => {
    assert.deepEqual(nextItem("- one"), { remove: 0, insert: "\n- " });
    assert.deepEqual(nextItem("text\n  9. nine"), { remove: 0, insert: "\n  10. " });
    assert.deepEqual(nextItem("- [x] done"), { remove: 0, insert: "\n- [ ] " });
    assert.deepEqual(nextItem("- one\n- "), { remove: 2, insert: "" });
    assert.equal(nextItem("just text"), null);
});

test("an image keeps its name, in letters that an address takes", () => {
    assert.match(imageName({ name: "Vue d'été (2).PNG", type: "image/png" }), /^Vue-d-été-2-[0-9a-f]{16}\.png$/);
    // The cut of a long name never leaves half of a letter.
    assert.match(encodeURIComponent(imageName({ name: `a${"𠮷".repeat(40)}`, type: "image/webp" })), /^a(%F0%A0%AE%B7){29}-[0-9a-f]{16}\.webp$/);
    assert.equal(imageName({ name: "a.svg", type: "image/svg+xml" }), undefined);
    const why = (reason) => whyRefused(new Error(reason), { name: "a.svg" }, (text, name) => text.replace("%s", name)).message;
    assert.deepEqual(["type", "size", "away"].map(why), ["“a.svg” is not a PNG, JPEG, GIF or WebP image.", "“a.svg” is larger than 20 MB.", "away"]);
});

test("each person gives an emoji once, and takes it back", () => {
    let node = { id: "n", type: "text", text: "idea", x: 0, y: 0, width: 10, height: 10 };
    const give = (user, emoji) => (node = Object.fromEntries(Object.entries({ ...node, ...react(node, user, emoji) }).filter(([, value]) => value !== undefined)));
    const [anna, bob] = [{ id: 5, name: "Anna" }, { id: 51, name: "Bob" }];
    give(anna, "👍");
    give(bob, "👍");
    give(anna, "⭐");
    assert.deepEqual(reactions(node), [["👍", ["Anna", "Bob"]], ["⭐", ["Anna"]]]);
    assert.deepEqual(reactions(copies({ nodes: [node] }, 0, 0).nodes[0]), [], "a copy has votes");
    // Another Anna, and the first one under her new name.
    give({ id: 7, name: "Anna" }, "👍");
    assert.deepEqual(reactions(node)[0], ["👍", ["Anna", "Bob", "Anna"]]);
    ["👍", "⭐"].forEach((emoji) => give({ id: 5, name: "Anna B" }, emoji));
    assert.deepEqual(reactions(node), [["👍", ["Bob", "Anna"]]]);
    assert.deepEqual(reactions({ "x-react:Eve": "👍", "x-react:Mallory": ["<b>"] }), []);
});

test("zones are presented as one reads a page", () => {
    const zone = (id, x, y, width = 100, height = 100) => ({ id, type: "group", x, y, width, height });
    const zones = [zone("d", 0, 200), zone("b", 150, 20), zone("inside", 10, 10, 50, 50), zone("a", 0, 0), zone("c", 300, -10)];
    assert.deepEqual(readingOrder([...zones, { id: "note", type: "text", x: 0, y: 0, width: 10, height: 10 }]).map(({ id }) => id), ["a", "b", "c", "d"]);
    assert.deepEqual(readingOrder([zone("one", 0, 0), zone("same", 0, 0)]).length, 1);
    assert.deepEqual(readingOrder([]), []);
    // A file may hold anything: such a zone is in a row of its own.
    for (const height of [0, -40, undefined, NaN]) {
        const odd = (id, x, y) => ({ ...zone(id, x, y), height });
        assert.deepEqual(readingOrder([odd("b", 50, 100), odd("a", 0, 0), zone("c", 0, 200), odd("d", 400, undefined)]).length, 4);
        assert.deepEqual(readingOrder([odd("b", 50, 100), odd("a", 0, 0), zone("c", 0, 200)]).map(({ id }) => id), ["a", "b", "c"]);
    }
});

test("what a canvas can start from is made of cards that stand apart", () => {
    const made = starts((text) => text, [
        { field: "stage_id", value: 3, name: "Ideas" }, { field: "stage_id", value: 4, name: "Doing" },
        { field: "milestone_id", value: 4, name: "Launch" }, { field: "milestone_id", value: 5, name: "Done", reached: true }, { field: "milestone_id", value: false, name: "No milestone" },
    ]);
    assert.equal(starts((text) => text, []).length, made.length - 2);
    // Nothing to plan when every milestone is reached.
    const reached = [{ field: "milestone_id", value: 7, name: "Launch", reached: true }, { field: "milestone_id", value: false, name: "No milestone" }];
    assert.equal(starts((text) => text, reached).length, made.length - 2);
    for (const [name, content] of made) {
        const { nodes, edges = [] } = content();
        const ids = new Set(nodes.map(({ id }) => id));
        assert.equal(ids.size, nodes.length, name);
        assert.ok(edges.every(({ fromNode, toNode }) => ids.has(fromNode) && ids.has(toNode)), name);
        for (const [index, a] of nodes.entries()) {
            for (const b of nodes.slice(index + 1)) {
                assert.ok(a.x + a.width <= b.x || b.x + b.width <= a.x || a.y + a.height <= b.y || b.y + b.height <= a.y, `${name}: ${a.label || a.text} is on ${b.label || b.text}`);
            }
        }
    }
    const links = (at) => made[at][1]().nodes.map(({ "x-odoo-zone": { field, value } }) => [field, value]);
    assert.deepEqual(links(0), [["stage_id", 3], ["stage_id", 4]]);
    assert.deepEqual(links(1), [["milestone_id", 4], ["milestone_id", false]], "a reached milestone is over");
});

// -- the plan of a project: cards of several canvases --------------------------

const onPlan = [
    { id: "board-1", type: "group", x: 0, y: 0, width: 600, height: 400, [FRAME]: { part: 1, canvas: 1, name: "Bricks" } },
    { id: "board-2", type: "group", x: 500, y: 0, width: 600, height: 400, [FRAME]: { part: 2, canvas: 2, name: "Heat" } },
    { id: "1/zone", type: "group", x: 80, y: 80, width: 500, height: 200, [HOME]: 1, "x-odoo-zone": { model: "project.task", field: "stage_id", value: 5 } },
    { id: "1/a", type: "text", x: 480, y: 100, width: 60, height: 60, [HOME]: 1, "x-odoo": { model: "project.task", id: 7 } },
    { id: "2/a", type: "text", x: 510, y: 100, width: 60, height: 60, [HOME]: 2, "x-odoo": { model: "project.task", id: 7 } },
    { id: "note", type: "text", x: 500, y: 120, width: 60, height: 60 },
];
const named1 = (nodes) => nodes.map(({ id }) => id);

test("a canvas on a plan moves with all it holds, and with nothing that lies over it", () => {
    const [bricks, heat, zone] = onPlan;
    assert.deepEqual(named1(carried(onPlan, bricks)), ["1/zone", "1/a"]);
    assert.deepEqual(named1(carried(onPlan, heat)), ["2/a"]);
    assert.deepEqual(named1(carried(onPlan, zone)), ["1/a"]);
});

test("a zone of a canvas gives its stage to the tasks of that canvas alone", () => {
    const [, , zone, card, other] = onPlan;
    assert.deepEqual(zonesUnder(onPlan, card), [zone]);
    assert.deepEqual(zonesUnder(onPlan, other), []);
    assert.equal(homeOf(onPlan, other, { field: "stage_id", value: 5 }), undefined);
    assert.ok(homeOf(onPlan, card, { field: "stage_id", value: 5 }));
});

test("a zone drawn on the plan holds the canvases inside it, with their cards", () => {
    const around = { id: "around", type: "group", x: -100, y: -100, width: 1400, height: 700 };
    assert.deepEqual(named1(carried([around, ...onPlan], around)), named1(onPlan));
});

test("a copy leaves the canvases and the tasks of a plan, which are there once, with what they hold", () => {
    const around = { id: "around", type: "group", x: -100, y: -100, width: 2400, height: 700 };
    const over = { id: "over", type: "group", x: 470, y: 90, width: 120, height: 120 };
    const block = { id: "tasks", type: "group", x: 1400, y: 0, width: 600, height: 400, [FRAME]: { part: TASKS } };
    const column = { id: "tasks/1", type: "group", x: 1420, y: 60, width: 280, height: 300, [HOME]: TASKS, [COLUMN]: { key: "1" } };
    const task = { id: "task-7", type: "text", x: 1430, y: 100, width: 260, height: 90, [HOME]: TASKS, "x-odoo": { model: "project.task", id: 7 } };
    const all = [around, over, ...onPlan, block, column, task];
    const edges = [{ id: "in", fromNode: "over", toNode: "note" }, { id: "out", fromNode: "note", toNode: "1/a" }];
    const copied = (...chosen) => named1(packFree(all, edges, chosen).nodes);
    assert.deepEqual(copied(around), ["around", "over", "note"]);
    assert.deepEqual(packFree(all, edges, [around]).edges.map(({ id }) => id), ["in"]);
    assert.deepEqual(copied(onPlan[0], block), []);
    // As a rectangle drawn inside a canvas, or in the block, chooses them.
    assert.deepEqual([copied(onPlan[0], onPlan[3]), copied(block, task)], [["1/a"], ["task-7"]]);
    assert.deepEqual(copied(around, onPlan[0], onPlan[3], block, task), ["around", "over", "note"]);
    // Cards of a canvas that stays out of the group, and a task alone.
    assert.deepEqual(copied(over), ["over", "1/a", "2/a", "note"]);
    assert.deepEqual([copied(task), copied(column)], [["task-7"], ["task-7"]]);
});
