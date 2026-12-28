// Where the canvases of a project lie on its plan.
import assert from "node:assert/strict";
import test from "node:test";

import { around, below, block, leading, takes } from "../src/frames.js";
import { boxOf } from "../src/map.js";

const card = (id, x, y, width = 260, height = 90) => ({ id, type: "text", x, y, width, height });
const zone = (id, x, y, width, height) => ({ id, type: "group", x, y, width, height });
let state = 7;
const random = (from, to) => ((state = (state * 1103515245 + 12345) % 2147483648), from + Math.floor((state / 2147483648) * (to - from)));

test("a frame holds its cards, and one larger than them does not follow a card moved inside", () => {
    assert.deepEqual(around([card("a", 100, 50), card("b", 900, 700)], [20, -30]), { x: 20, y: -30, width: 1220, height: 900 });
    assert.deepEqual(around([]), { x: 0, y: 0, width: 600, height: 400 });
    assert.deepEqual(around([card("a", 50, 50)], [-80, -80]), { x: -80, y: -80, width: 600, height: 400 });
    // Further than the frame goes: it follows.
    assert.deepEqual(around([card("a", 1000, -500)], [-80, -80]), { x: 740, y: -580, width: 600, height: 400 });
});

test("frames take most of a screen, 200 apart, at the same places for everybody", () => {
    for (let round = 0; round < 200; round++) {
        const sizes = Array.from({ length: random(1, 14) }, () => ({ width: random(600, 5000), height: random(400, 5000) }));
        const places = below([], sizes);
        assert.deepEqual(below([], structuredClone(sizes)), places);
        const frames = sizes.map((size, at) => ({ ...size, x: places[at][0], y: places[at][1] }));
        const near = (a, b) => a.x < b.x + b.width + 200 && b.x < a.x + a.width + 200 && a.y < b.y + b.height + 200 && b.y < a.y + a.height + 200;
        frames.forEach((one, at) => assert.ok(frames.slice(at + 1).every((other) => !near(one, other)), `round ${round}`));
        assert.deepEqual(places[0], [0, 0], "the tasks come first");
    }
    // One tall, then short ones: they fill what is beside it.
    const sizes = [{ width: 1000, height: 3000 }, ...Array(6).fill({ width: 1400, height: 800 })];
    const places = below([], sizes);
    const { width, height } = boxOf(sizes.map((size, at) => ({ ...size, x: places[at][0], y: places[at][1] })));
    assert.ok(height <= 3000 && width / height > 1.3 && width / height < 2.4, `${width} x ${height}`);
    const [[x, y]] = below([{ x: -300, y: 100, width: 50, height: 50 }], [sizes[0]]);
    assert.deepEqual([x, y], [-300, 350]);
});

test("a zone goes in a frame only whole, and takes what it holds", () => {
    const frame = { x: 0, y: 0, width: 600, height: 400 };
    assert.ok(takes(frame, card("a", 450, 340)) && !takes(frame, card("a", 480, 0)));
    assert.ok(takes(frame, zone("z", 0, 0, 600, 400)) && !takes(frame, zone("z", 10, 0, 600, 400)));
    const [large, small, inside, beside] = [zone("l", 0, 0, 900, 900), zone("s", 100, 100, 400, 400), card("i", 150, 150), card("b", 2000, 0)];
    assert.deepEqual([...leading([inside, small, beside, large]).values()], [large, large, beside, large]);
});

test("a long column of tasks says how many it does not show", () => {
    const columns = [[1, 25], [2, 20], [3, 0]].map(([key, count]) => ({ key: String(key), value: key, title: `Column ${key}`, count, ids: Array.from({ length: count }, (_, at) => key * 100 + at) }));
    const shown = block(columns, new Set(), [1000, 500]);
    assert.deepEqual(shown.columns.map(({ cards, count, more }) => [cards.length, count, more]), [[19, 25, 6], [20, 20, 0], [0, 0, 0]]);
    assert.deepEqual(block(columns, new Set(["1"]), [1000, 500]).columns[0].more, 0);
    const { frame } = shown;
    assert.deepEqual([frame.x, frame.y], [1000, 500]);
    for (const one of shown.columns.flatMap((column) => [column, ...column.cards])) {
        assert.ok(one.x >= frame.x + 80 && one.y >= frame.y + 80 && one.x + one.width <= frame.x + frame.width - 80 && one.y + one.height <= frame.y + frame.height - 80);
    }
});
