// How long the plan takes to follow one change, with 1100 cards on 7 canvases.
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import test, { after, before } from "node:test";

import { card, Page, Project } from "./project.js";
import { python, start, stop } from "./tabs.js";

const skip = !existsSync(python) && "no Python environment for the live service";
before(() => skip || start());
after(() => skip || stop());

const grid = (count) => ({
    nodes: Array.from({ length: count }, (_, at) => card(`c${at}`, (at % 25) * 300, Math.floor(at / 25) * 130, `Card number ${at}, with a few words`)),
    edges: Array.from({ length: Math.floor(count / 3) }, (_, at) => ({ id: `e${at}`, fromNode: `c${at}`, toNode: `c${at * 2 + 1}` })),
});
/** The median: another program may take the processor for a moment. */
const median = (times) => times.sort((a, b) => a - b)[Math.floor(times.length / 2)];
function timed(count, action) {
    const times = Array.from({ length: count }, (_, at) => {
        const from = performance.now();
        action(at);
        return performance.now() - from;
    });
    return median(times);
}

test("one letter, or one frame, makes nothing again for the other cards", { skip }, async (t) => {
    const project = await new Project("speed", Object.fromEntries([1, 2, 3, 4, 5, 6, 7].map((id) => [id, grid(id === 7 ? 800 : 50)])), { tasks: Object.fromEntries(Array.from({ length: 60 }, (_, at) => [at + 1, (at % 3) + 1])) }).make();
    const page = await new Page("anna", project).ready();
    page.live.setClosed(7, false);
    await page.until(() => page.nodes["7/c799"], "never open");
    const before = page.nodes;
    // What the plan adds to what the canvas alone takes for the same change.
    const { _show } = page.live;
    let spent = 0;
    page.live._show = function () {
        const from = performance.now();
        _show.call(this);
        spent += performance.now() - from;
    };
    const only = (action) => (at) => {
        const from = spent;
        action(at);
        return spent - from;
    };
    const show = (count, action) => median(Array.from({ length: count }, (_, at) => only(action)(at)));
    const letter = (id) => show(60, (at) => page.live.writeText(id, `Card ${"x".repeat(at + 1)}`));
    const small = letter("1/c3");
    const large = letter("7/c3");
    const whole = timed(60, (at) => page.live.writeText("7/c4", `Card ${"x".repeat(at + 1)}`));
    const changed = page.live.getState().nodes.filter((node) => node !== before[node.id]).map(({ id }) => id);
    assert.deepEqual(changed.sort(), ["1/c3", "7/c3", "7/c4"]);
    const { x, y } = page.nodes["board-7"];
    const frame = show(40, (at) => page.live.move({ "board-7": [x + at + 1, y] }));
    const people = timed(200, (at) => page.live.share({ cursor: { x: x + at, y: y + 100 } }));
    // Somebody else drags that canvas: one place comes, 800 cards move.
    const theirs = timed(60, (at) => page.live._says(page.live.own, { drag: { "board-7": [x + at, y] } }));
    const over = timed(200, (at) => page.live.over({ "7/c3": [x + at, y] }));
    const rounded = Object.entries({ small, large, whole, frame, people, theirs, over }).map(([name, time]) => `${name} ${time.toFixed(2)} ms`).join(", ");
    t.diagnostic(`letter on a canvas of 50 cards, of 800, the same with the canvas itself, a frame of 800 cards, a pointer, that frame dragged by somebody else, over(): ${rounded}`);
    await page.saved();
    await page.kill();
});
