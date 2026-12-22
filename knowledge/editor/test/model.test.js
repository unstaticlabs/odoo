import assert from "node:assert/strict";
import test from "node:test";

import { edgeSides, freeSlot, insideGroup, textChange, zonesUnder } from "../src/model.js";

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
