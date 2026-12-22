import assert from "node:assert/strict";
import test from "node:test";

import { asCanvas, carry, combine } from "../src/pending.js";

const note = (id, text, more) => ({ id, type: "text", text, x: 0, y: 0, width: 100, height: 50, ...more });
const change = (id, was, now) => ({ nodes: { [id]: { was, now } }, edges: {} });
const theirs = (...nodes) => ({ nodes, edges: [] });

test("several changes of a card count as one", () => {
    const [first, second] = [note("a", "1"), note("a", "2")];
    assert.deepEqual(combine([change("a", null, first), change("a", first, second)], "nodes").get("a"), { was: null, now: second, seen: undefined });
    assert.equal(combine([change("a", first, second), change("a", second, null)], "nodes").get("a").seen, second);
});

test("a change goes on the card as the others left it", () => {
    const [was, now] = [note("a", "text"), note("a", "text", { color: "3" })];
    const { nodes } = carry([change("a", was, now)], theirs(note("a", "text, longer", { x: 40 })));
    assert.deepEqual(nodes, [note("a", "text, longer", { x: 40, color: "3" })]);
});

test("a text written on both sides is kept twice", () => {
    const { nodes } = carry([change("a", note("a", "one"), note("a", "mine"))], theirs(note("a", "theirs")));
    assert.deepEqual(nodes.map((node) => [node.id, node.text]), [[nodes[0].id, "mine"]]);
    assert.match(nodes[0].id, /^a-[0-9a-f]+$/);
    const again = carry([change("a", note("a", "one"), note("a", "mine"))], theirs(note("a", "theirs"), ...nodes));
    assert.deepEqual(again, { nodes: [], edges: [], gone: [] });
});

test("a deletion never takes what the person did not see", () => {
    const deletion = [change("a", note("a", "one"), null)];
    assert.deepEqual(carry(deletion, theirs(note("a", "one", { x: 9 }))).gone, ["a"]);
    assert.deepEqual(carry(deletion, theirs(note("a", "one, and more"))).gone, []);
});

test("what cannot be sent becomes a canvas file", () => {
    const file = JSON.parse(asCanvas([change("a", null, note("a", "mine", { ord: 3 })), change("b", note("b", "gone"), null)]));
    assert.deepEqual(file, { nodes: [note("a", "mine")], edges: [] });
});
