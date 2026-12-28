import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

import { covers, LINED, movedTo, paint, partOf, placed, written } from "../src/sketch.js";

/** A page where each letter is 10 wide and a line holds `most` letters. A line only breaks at a space, or in a longer word. */
function text(data, most) {
    const lines = data.split(" ").reduce((rows, word) => {
        for (const part of word.match(new RegExp(`.{1,${most}}`, "gu")) || [""]) {
            rows.at(-1).length + part.length + 1 > most ? rows.push(part) : (rows[rows.length - 1] += ` ${part}`);
        }
        return rows;
    }, [""]).map((row) => row.trim()).filter(Boolean);
    const places = [];
    let [row, column] = [0, 0];
    for (const letter of data) {
        if (letter !== " " && column >= lines[row].length) {
            [row, column] = [row + 1, 0];
        }
        for (let unit = 0; unit < letter.length; unit++) {
            places.push([row, column]);
        }
        column += letter === " " && column === 0 ? 0 : letter.length;
    }
    let [from, to] = [0, 0];
    const range = {
        setStart: (_, at) => (from = at),
        setEnd: (_, at) => (to = at),
        getClientRects: () => Object.values(Object.groupBy(places.slice(from, to), ([line]) => line)).map((part) => ({ left: part[0][1] * 10, top: part[0][0] * 20 })),
    };
    return { data, ownerDocument: { createRange: () => range } };
}
const linesOf = (data, most) => written(text(data, most), ({ left, top }) => [left, top]).map(({ said, x, y }) => [said, x, y]);

test("a text is drawn on the lines it has on the page", () => {
    assert.deepEqual(linesOf("Une idée pour la saison", 9), [["Une idée", 0, 0], ["pour la", 0, 20], ["saison", 0, 40]]);
});

test("a word on several lines is cut where the page cuts it, never inside an emoji", () => {
    assert.deepEqual(linesOf("abcdefgh", 3), [["abc", 0, 0], ["def", 0, 20], ["gh", 0, 40]]);
    assert.deepEqual(linesOf("🌿🌿🌿", 2).map(([said]) => said), ["🌿🌿", "🌿"]);
});

test("words further apart than one space keep their place", () => {
    const wide = { data: "a   b", ownerDocument: { createRange: () => { let at; return { setStart: (_, from) => (at = from), setEnd() {}, getClientRects: () => [{ left: at * 10, top: 0 }] }; } } };
    assert.deepEqual(written(wide, ({ left, top }) => [left, top]).map(({ said, x }) => [said, x]), [["a", 0], ["b", 40]]);
});

test("an image shows whole in its card, or fills its room without being stretched", () => {
    // From an image of 400 x 200, in a room of 100 x 100 at 10, 20.
    assert.deepEqual(placed([10, 20, 100, 100], "contain", 400, 200), [0, 0, 400, 200, 10, 45, 100, 50]);
    assert.deepEqual(placed([10, 20, 100, 100], "cover", 400, 200), [100, 0, 200, 200, 10, 20, 100, 100]);
});

test("a drawing does for the screen while it shows all of it, close to its own size", () => {
    const view = (left, top, zoom) => ({ transform: [left, top, zoom], width: 1000, height: 600 });
    const part = partOf(view(300, 200, 0.1));
    // A quarter of the screen more on each side.
    assert.deepEqual(part, { x: -5500, y: -3500, zoom: 0.1, width: 1500, height: 900 });
    assert.deepEqual([view(300, 200, 0.1), view(549, 200, 0.1), view(51, 200, 0.1), view(300, 349, 0.1)].map((one) => covers(part, one)), [true, true, true, true]);
    assert.deepEqual([view(551, 200, 0.1), view(49, 200, 0.1), view(300, 351, 0.1), view(300, 49, 0.1)].map((one) => covers(part, one)), [false, false, false, false]);
    // Closer it blurs, further it leaves the sides of the screen empty.
    const around = (zoom) => view(500 - (200 / 0.1) * zoom, 300 - (100 / 0.1) * zoom, zoom);
    assert.deepEqual([0.12, 0.14, 0.16, 0.08, 0.06].map((zoom) => covers(part, around(zoom))), [true, true, false, true, false]);
});

test("a text becomes a line in the drawing when it does on its card, so a heading stays readable", async () => {
    const styles = await readFile(new URL("../src/styles.css", import.meta.url), "utf8");
    const [, lined] = styles.match(/\[data-step="200"\]\) :is\(([^)]*)\) \{[^}]*line-through/);
    assert.equal(LINED, lined);
    assert.doesNotMatch(LINED, /uk-h/);
});

test("a card narrower than its border does not stop the drawing", () => {
    const pen = { beginPath() {}, stroke() {}, ellipse: (x, y, wide, high) => assert.ok(wide >= 0 && high >= 0, `${wide} x ${high}`) };
    paint(pen, { x: 0, y: 0, width: 0, height: 60, round: true, fill: "rgba(0, 0, 0, 0)", stroke: "#000", thick: 3, opacity: 1, paths: [], images: [], texts: [] }, 0.1);
});

test("a line drawn by hand is thicker when its card is larger, and a long title is cut as on the card", () => {
    const calls = [];
    const pen = new Proxy({}, { get: (_, name) => (...args) => (calls.push([name, ...args]), {}), set: () => true });
    const shape = {};
    paint(pen, {
        x: 10, y: 20, width: 300, height: 200, fill: "rgba(0, 0, 0, 0)", stroke: "rgba(0, 0, 0, 0)", thick: 0, opacity: 1, images: [], chips: [],
        paths: [{ shape, scale: [10, 10], fill: "none", stroke: "#000", thick: 2 }],
        texts: [{ color: "#000", font: "14px serif", opacity: 1, step: 14, bars: [[0, 0, 100, 5]], room: [0, 0, 300, 40] }],
    }, 0.1);
    const names = calls.map(([name]) => name);
    assert.ok(names.indexOf("scale") < names.indexOf("stroke"));
    assert.deepEqual(calls.filter(([name]) => name === "rect"), [["rect", 10, 20, 300, 200], ["rect", 0, 0, 300, 40]]);
    assert.equal(names.filter((name) => name === "save").length, names.filter((name) => name === "restore").length);
});

test("a text crossed out on its card is crossed out in the drawing while it can be read", () => {
    const drawn = (zoom) => {
        const calls = [];
        const pen = new Proxy({}, { get: (_, name) => (...args) => (calls.push([name, ...args]), { fontBoundingBoxAscent: 100, width: 300 }), set: () => true });
        const line = { font: "120px serif", color: "#000", opacity: 1, step: 200, bars: [], lines: () => [{ said: "Fait", x: 5, y: 10 }] };
        paint(pen, { x: 0, y: 0, width: 900, height: 200, fill: "rgba(0, 0, 0, 0)", stroke: "rgba(0, 0, 0, 0)", thick: 0, opacity: 1, images: [], chips: [], paths: [], texts: [line, { ...line, struck: true }] }, zoom);
        return calls.filter(([name]) => name === "fillText" || name === "fillRect").map(([name, ...args]) => [name, ...args.map((one) => (typeof one === "number" ? Math.round(one) : one))]);
    };
    assert.deepEqual(drawn(0.1), [["fillText", "Fait", 5, 110], ["fillText", "Fait", 5, 110], ["fillRect", 5, 80, 300, 8]]);
    assert.deepEqual(drawn(0.001), []);
});

test("a stage keeps its colour in the drawing, under its name", () => {
    const calls = [];
    const pen = new Proxy({}, { get: (_, name) => (...args) => calls.push([name, ...args]), set: (_, name, value) => calls.push([name, value]) });
    paint(pen, {
        x: 10, y: 20, width: 300, height: 200, fill: "rgba(0, 0, 0, 0)", stroke: "rgba(0, 0, 0, 0)", thick: 0, opacity: 1, images: [], paths: [],
        chips: [{ box: [8, 40, 90, 18], fill: "violet", opacity: 0.8 }],
        texts: [{ color: "#000", font: "14px serif", opacity: 1, step: 14, bars: [[12, 44, 60, 5]] }],
    }, 0.1);
    const seen = calls.filter(([name]) => name === "fillStyle" || name === "fillRect");
    assert.deepEqual(seen, [["fillStyle", "violet"], ["fillRect", 8, 40, 90, 18], ["fillStyle", "#000"], ["fillRect", 12, 44, 60, 5]]);
});

test("a card that only moved is not read again", () => {
    const before = globalThis.DOMMatrix;
    globalThis.DOMMatrix = class {
        constructor(said) {
            [this.e, this.f] = said.match(/-?[\d.]+/g).map(Number);
        }
    };
    try {
        const card = { x: 0, y: 0, width: 260, height: 90, level: 1, fill: "red" };
        const style = { transform: "translate(40px,-12.5px)", width: "260px", height: "90px", zIndex: "7" };
        assert.deepEqual(movedTo(card, { style }), { ...card, x: 40, y: -12.5, level: 7 });
        assert.equal(movedTo(card, { style: { ...style, height: "120px" } }), null);
    } finally {
        globalThis.DOMMatrix = before;
    }
});
