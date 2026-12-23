import assert from "node:assert/strict";
import test from "node:test";

import { edgeSides, freeSlot, headHalf, inkOn, insideGroup, onlyLink, pictured, textChange, textSize, touch, zonesUnder } from "../src/model.js";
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
});

test("a free place avoids the cards already there", () => {
    const target = zone("z", 0, 0, 500, 500, "stage_id", 1);
    assert.deepEqual(freeSlot([target, { ...card, id: "other", x: 20, y: 20 }], target, card), [240, 20]);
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
