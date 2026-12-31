import assert from "node:assert/strict";
import { test } from "node:test";

import { settled } from "../src/picture.js";
import { WHOLE, follow, inTurn, isNear, sizeFor } from "../src/pictures.js";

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

/** A card that shows one version of its picture. `answers` is what the server says, one after the other. */
function shownBy(context, answers, start = { source: null }) {
    context.mock.timers.enable({ apis: ["setTimeout"] });
    globalThis.Image = class { decode = async () => {}; };
    const live = { imageListeners: new Set(), asked: 0, image: async () => (live.asked++, answers.shift()) };
    const card = { live, now: start };
    card.follow = (wanted) => (card.stop = follow(live, { file: "a.png", version: undefined, ...wanted }, () => card.now, (next) => (card.now = next)));
    card.after = async (ms) => {
        context.mock.timers.tick(ms);
        await new Promise(setImmediate);
    };
    return card;
}

test("without an answer a card keeps the picture it shows, and asks again", async (context) => {
    const before = { file: "a.png", version: undefined, size: 1024, source: "blob:sharp" };
    const card = shownBy(context, [undefined, new Blob(["whole"])], before);
    card.follow({ size: WHOLE });
    await card.after(0);
    assert.deepEqual(card.now, { ...before, failed: WHOLE });
    await card.after(10000);
    assert.equal(card.now.size, WHOLE);
    assert.equal(card.now.failed, undefined);
    assert.match(card.now.source, /^blob:nodedata/);
});

test("the picture of another card or of an earlier version is not kept", async (context) => {
    for (const other of [{ file: "b.png" }, { version: "then" }]) {
        const card = shownBy(context, [undefined], { file: "a.png", version: undefined, size: 256, source: "blob:other", ...other });
        card.follow({ size: 256 });
        await card.after(0);
        assert.equal(card.now.source, null);
        card.stop();
        context.mock.timers.reset();
    }
});

test("a file that does not exist is not asked for again, until it arrives", async (context) => {
    const card = shownBy(context, [null, new Blob(["late"])]);
    card.follow({ size: 256 });
    await card.after(0);
    assert.equal(card.now.source, false);
    await card.after(60000);
    assert.equal(card.live.asked, 1);
    card.live.imageListeners.forEach((arrived) => arrived("a.png"));
    await card.after(0);
    assert.match(card.now.source, /^blob:/);
});

test("a card that is gone asks for nothing and shows nothing", async (context) => {
    const card = shownBy(context, [new Blob(["late"])]);
    card.follow({ size: 256, wait: 150 });
    card.stop();
    await card.after(20000);
    assert.equal(card.live.asked, 0);
    assert.deepEqual([card.now.source, card.live.imageListeners.size], [null, 0]);
});

test("a copy waits as long as images arrive, and never does without one", async () => {
    // One every 40 ms: longer in all than the patience for a single one.
    const start = Date.now();
    assert.equal(await settled(() => Math.max(0, 8 - Math.floor((Date.now() - start) / 40)), () => false, 150), true);
    assert.equal(await settled(() => 1, () => false, 150), false);
    const now = Date.now();
    assert.equal(await settled(() => 1, () => true, 30000), false);
    assert.ok(Date.now() - now < 1000);
});
