import assert from "node:assert/strict";
import { test } from "node:test";

import { fitAll, stepOf, unreadable } from "../src/fit.js";

/** A card of 200 x 100 whose letters are half as wide as they are tall. */
function card(text, sizes) {
    const classes = new Set();
    const size = () => parseFloat(box.style.fontSize);
    const perLine = () => Math.max(1, Math.floor(200 / (size() / 2)));
    const box = {
        dataset: { sizes }, style: {}, clientWidth: 200, clientHeight: 100,
        classList: { add: (name) => classes.add(name), remove: (name) => classes.delete(name), toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)), contains: (name) => classes.has(name) },
        get scrollHeight() {
            return Math.max(100, Math.ceil(text.length / perLine()) * size() * 1.3);
        },
        get scrollWidth() {
            const longest = Math.max(...text.split(" ").map((word) => word.length)) * (size() / 2);
            return Math.max(200, classes.has("is-whole") ? longest : 0);
        },
    };
    return box;
}
const sizeOf = (box) => parseFloat(box.style.fontSize);

test("a text is as large as its card allows, and all of it shows", () => {
    const [short, long, endless] = [card("Oui"), card("mot ".repeat(25)), card("mot ".repeat(4000))];
    fitAll([short, long, endless]);
    assert.ok(sizeOf(short) > 60 && sizeOf(short) <= 76);
    assert.ok(sizeOf(long) >= 14 && sizeOf(long) < 24);
    assert.equal(sizeOf(endless), 6);
    assert.ok([short, long].every((box) => box.scrollHeight <= box.clientHeight && !box.classList.contains("is-fitting")));
});

test("a word stays whole, but a long address does not make the note tiny", () => {
    const [word, address] = [card("anticonstitutionnellement"), card("a".repeat(80))];
    fitAll([word, address]);
    assert.equal(sizeOf(word), 16);
    assert.ok(word.classList.contains("is-whole"));
    assert.equal(sizeOf(address), 14);
    assert.ok(!address.classList.contains("is-whole"));
});

test("a linked card keeps to its own sizes", () => {
    const [name, long] = [card("Oui", "12 34"), card("mot ".repeat(4000), "12 34")];
    fitAll([name, long]);
    assert.deepEqual([sizeOf(name), sizeOf(long)], [34, 12]);
});

test("only a text that nobody can read becomes lines", () => {
    const hidden = (size, zoom) => unreadable(zoom).split(" ").includes(String(stepOf(size)));
    assert.equal(unreadable(1), "");
    assert.deepEqual([14, 60, 200].map((size) => hidden(size, 0.04)), [true, true, false]);
    // Whatever its size, no text of 3 pixels or more is taken away.
    for (let size = 6; size <= 200; size++) {
        for (const zoom of [0.01, 0.04, 0.1, 0.2, 0.5]) {
            assert.ok(size * zoom < 3 || !hidden(size, zoom), `${size} at ${zoom}`);
        }
    }
    const box = card("Oui");
    fitAll([box]);
    assert.equal(box.dataset.step, stepOf(sizeOf(box)));
});
