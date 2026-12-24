import assert from "node:assert/strict";
import { test } from "node:test";

import { WHOLE, inTurn, isNear, sizeFor } from "../src/pictures.js";

test("a picture is asked for no larger than its room on the screen", () => {
    assert.deepEqual([4, 256, 320, 321, 1280, 1281].map(sizeFor), [256, 256, 256, 1024, 1024, WHOLE]);
});

test("only the pictures around the screen are asked for in a larger size", () => {
    const view = (left, top, zoom) => ({ transform: [left, top, zoom], width: 1000, height: 600 });
    const card = { x: 0, y: 0, width: 400, height: 200 };
    assert.ok(isNear(card, view(0, 0, 1)));
    // Half a screen away on each side, then further.
    assert.deepEqual([[1400, 0], [-800, 0], [0, 800], [0, -400]].map(([x, y]) => isNear(card, view(x, y, 1))), [true, true, true, true]);
    assert.deepEqual([[1600, 0], [-1000, 0], [0, 1000], [0, -600]].map(([x, y]) => isNear(card, view(x, y, 1))), [false, false, false, false]);
    // The same place, seen from further away.
    assert.ok(isNear({ ...card, x: 5000 }, view(0, 0, 0.1)));
});

test("a thousand pictures are asked for a few at a time, and one that fails holds nobody back", async () => {
    let [now, most] = [0, 0];
    const asked = Array.from({ length: 1000 }, (_, index) => inTurn(async () => {
        most = Math.max(most, ++now);
        await new Promise((resolve) => setTimeout(resolve, index % 3));
        now--;
        if (index % 7 === 0) {
            throw new Error("away");
        }
        return index;
    }));
    const answers = await Promise.allSettled(asked);
    assert.equal(answers.filter(({ status }) => status === "fulfilled").length, 857);
    assert.equal(most, 64);
});
