import assert from "node:assert/strict";
import test from "node:test";

import { asCanvas, carry, combine } from "../src/pending.js";

const note = (id, text, more) => ({ id, type: "text", text, x: 0, y: 0, width: 100, height: 50, ...more });
const change = (id, was, now) => ({ nodes: { [id]: { was, now } }, edges: {} });
/** What a second time writes. */
const written = ({ nodes, edges, gone }) => ({ nodes, edges, gone });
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
    assert.deepEqual(written(again), { nodes: [], edges: [], gone: [] });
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
    assert.deepEqual(written(again), { nodes: [], edges: [], gone: [] });
});

test("a deletion takes neither a label nor an arrow the person did not see", () => {
    const deletion = [{ nodes: { a: { was: a, now: null } }, edges: { e: { was: arrow(), now: null } } }];
    assert.deepEqual(carry(deletion, { nodes: [a, b], edges: [arrow()] }).gone, ["e", "a"]);
    assert.deepEqual(carry(deletion, { nodes: [a, b], edges: [arrow("why")] }).gone, []);
    const moved = [{ nodes: {}, edges: deletion[0].edges }];
    assert.deepEqual(carry(moved, { nodes: [a, b, note("c", "C")], edges: [{ ...arrow(), toNode: "c" }] }).gone, []);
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

test("a card back to its first state is still in the file", () => {
    const [plain, blue] = [note("a", "three hours of work"), note("a", "three hours of work", { color: "5" })];
    const file = (...changes) => JSON.parse(asCanvas(changes));
    assert.deepEqual(file(change("a", null, plain), change("a", plain, blue), change("a", blue, plain)).nodes, [plain]);
    // Tied to a card, then no more.
    const tie = (was, now) => ({ nodes: {}, edges: { e: { was, now, ends: now ? [a, b] : [] } } });
    assert.deepEqual(file(change("a", null, a), tie(null, arrow()), tie(arrow(), null)), { nodes: [a], edges: [] });
});

test("an arrow never points to a card another tab deleted", () => {
    const of = (tab, one) => ({ ...one, tab });
    const [longer, copy] = [note("a", "A, longer"), (nodes) => nodes.find(({ text }) => text === "A, longer")];
    // The first tab brings a deleted card back under a new name.
    const [renamed] = carry([of(1, change("a", a, longer))], theirs(b)).nodes;
    const { nodes, edges, left } = carry(
        [of(1, change("a", a, longer)), of(2, change(renamed.id, renamed, null)), of(3, labelled)],
        theirs(b)
    );
    const there = new Set([b, ...nodes].map(({ id }) => id));
    assert.deepEqual(edges.map((edge) => [edge.label, there.has(edge.fromNode), there.has(edge.toNode)]), [["why", true, true]]);
    assert.equal(copy(nodes), undefined);
    assert.equal(left.edges.length, 1);
});

test("two tabs are not one after the other", () => {
    const of = (tab, was, now) => ({ ...change("a", was, now), tab });
    const base = note("a", "start");
    const both = [of(1, base, note("a", "start, one")), of(2, base, note("a", "start, two"))];
    const texts = (nodes) => nodes.map(({ text }) => text).sort();
    assert.deepEqual(texts(carry(both, theirs(base)).nodes), ["start, one", "start, two"]);
    assert.deepEqual(texts(JSON.parse(asCanvas(both)).nodes), ["start, one", "start, two"]);
    // The second one began with what the first one left: one note.
    const after = [both[0], of(2, note("a", "start, one"), note("a", "start, one, two"))];
    assert.deepEqual(texts(carry(after, theirs(base)).nodes), ["start, one, two"]);
    assert.deepEqual(texts(carry(after, theirs()).nodes), ["start, one, two"]);
    // It deleted the card the first one had written, or did not know about it.
    assert.deepEqual(written(carry([both[0], of(2, note("a", "start, one"), null)], theirs(base))), { nodes: [], edges: [], gone: ["a"] });
    assert.deepEqual(texts(carry([both[0], of(2, base, null)], theirs(base)).nodes), ["start, one"]);
    assert.deepEqual(texts(carry([of(2, base, null), both[0]], theirs(base)).nodes), ["start, one"]);
});

test("a zone or an arrow two people named shows both names", () => {
    const zone = (label) => ({ id: "z", type: "group", label, x: 0, y: 0, width: 9, height: 9 });
    const named = [{ nodes: { z: { was: zone("Zone"), now: zone("Mine") } }, edges: { e: { was: arrow(), now: arrow("mine") } } }];
    const there = (label, name) => ({ nodes: [a, b, zone(label)], edges: [arrow(name)] });
    const names = ({ nodes, edges }) => [...nodes, ...edges].map(({ label }) => label);
    assert.deepEqual(names(carry(named, there("Theirs", "theirs"))), ["Theirs / Mine", "theirs / mine"]);
    assert.deepEqual(names(carry(named, there("Zone"))), ["Mine", "mine"]);
    // Brought twice, or cleared.
    assert.deepEqual(names(carry(named, there("Theirs / Mine", "theirs / mine"))), []);
    const cleared = [{ nodes: {}, edges: { e: { was: arrow("old"), now: arrow() } } }];
    assert.deepEqual(names(carry(cleared, there("Zone", "theirs"))), []);
});
