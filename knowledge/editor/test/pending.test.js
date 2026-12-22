import assert from "node:assert/strict";
import test from "node:test";

import { asCanvas, carry, combine } from "../src/pending.js";

const note = (id, text, more) => ({ id, type: "text", text, x: 0, y: 0, width: 100, height: 50, ...more });
const change = (id, was, now) => ({ nodes: { [id]: { was, now } }, edges: {} });
const theirs = (...nodes) => ({ nodes, edges: [] });
const arrow = (label) => ({ id: "e", fromNode: "a", toNode: "b", ...(label && { label }) });
const [a, b] = [note("a", "A"), note("b", "B")];
const labelled = { nodes: {}, edges: { e: { was: arrow(), now: arrow("why"), ends: [a, b] } } };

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

test("clearing a note does not clear what somebody else wrote on it", () => {
    const { nodes } = carry([change("a", note("a", "old"), note("a", "", { color: "3" }))], theirs(note("a", "old, and three hours of work")));
    assert.deepEqual(nodes, [note("a", "old, and three hours of work", { color: "3" })]);
});

test("an arrow written on comes back with its card", () => {
    const { nodes, edges } = carry([labelled], theirs(a));
    assert.deepEqual([nodes.map((node) => node.text), edges.map((edge) => [edge.label, edge.fromNode, edge.toNode])], [["B"], [["why", "a", nodes[0].id]]]);
    const again = carry([labelled], { nodes: [a, ...nodes], edges });
    assert.deepEqual(again, { nodes: [], edges: [], gone: [] });
});

test("a deletion takes neither a label nor an arrow the person did not see", () => {
    const deletion = [{ nodes: { a: { was: a, now: null } }, edges: { e: { was: arrow(), now: null } } }];
    assert.deepEqual(carry(deletion, { nodes: [a, b], edges: [arrow()] }).gone, ["e", "a"]);
    assert.deepEqual(carry(deletion, { nodes: [a, b], edges: [arrow("why")] }).gone, []);
    assert.deepEqual(carry(deletion, { nodes: [a, b], edges: [arrow(), { ...arrow(), id: "new" }] }).gone, ["e"]);
});

test("a label that cannot be sent keeps its two cards, and an image its new place", () => {
    const image = { id: "i", type: "file", file: "P/images/x.png", x: 0, y: 0, width: 1, height: 1 };
    const file = JSON.parse(asCanvas([labelled, change("i", null, image)], new Map([["P/images/x.png", "Kept/x.png"]])));
    assert.deepEqual(file, { nodes: [a, b, { ...image, file: "Kept/x.png" }], edges: [arrow("why")] });
});

test("what cannot be sent becomes a canvas file", () => {
    const file = JSON.parse(asCanvas([change("a", null, note("a", "mine", { ord: 3 })), change("b", note("b", "gone"), null)]));
    assert.deepEqual(file, { nodes: [note("a", "mine")], edges: [] });
});
