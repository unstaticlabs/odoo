import assert from "node:assert/strict";
import { test } from "node:test";

import { areaOf, awayFrom, meets } from "../src/area.js";

const seen = (left, top, zoom) => ({ transform: [left, top, zoom], width: 1000, height: 600 });
const card = (x, y, width = 100, height = 100) => ({ position: { x, y }, width, height });

test("the cards of the screen and of one more on each side are drawn", () => {
    const area = areaOf(seen(0, 0, 1));
    assert.deepEqual([card(500, 300), card(1900, 0), card(-1050, 0), card(0, 1100), card(0, -650)].map((one) => meets(one, area)), [true, true, true, true, true]);
    assert.deepEqual([card(2000, 0), card(-1100, 0), card(0, 1200), card(0, -700)].map((one) => meets(one, area)), [false, false, false, false]);
    // A zone around all of it.
    assert.ok(meets(card(-9000, -9000, 20000, 20000), area));
});

test("whatever the move, no card of the screen is left out", () => {
    let area;
    let changes = 0;
    let [left, top, zoom] = [0, 0, 1];
    for (let step = 0; step < 2000; step++) {
        left += Math.sin(step) * 400;
        top += Math.cos(step * 1.7) * 300;
        zoom = 0.02 + 2 * Math.abs(Math.sin(step / 40));
        const now = areaOf(seen(left, top, zoom), area);
        changes += now !== area;
        area = now;
        for (const [x, y] of [[0, 0], [999, 0], [0, 599], [999, 599], [500, 300]]) {
            assert.ok(meets(card((x - left) / zoom, (y - top) / zoom, 1, 1), area), `step ${step}`);
        }
    }
    assert.ok(changes < 1500);
});

test("a small move keeps the same part, a closer look gets a smaller one", () => {
    const area = areaOf(seen(0, 0, 0.1));
    assert.equal(areaOf(seen(500, -300, 0.1), area), area);
    assert.equal(areaOf(seen(0, 0, 0.2), area), area);
    assert.equal(areaOf(seen(0, 0, 1), area).width, 3000);
});

test("the card somebody writes in stays drawn however far it is", () => {
    const cards = (many) => Array.from({ length: many }, (_, index) => ({ id: `${index}`, ...card(index * 5000, 0) }));
    const area = areaOf(seen(0, 0, 1));
    const away = awayFrom(cards(200), area, "120");
    assert.equal(away.size, 198);
    assert.ok(!away.has("0") && !away.has("120") && away.has("121"));
    // Tab reaches every card of a board this small.
    assert.equal(awayFrom(cards(150), area).size, 0);
});
