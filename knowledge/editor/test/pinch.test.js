import assert from "node:assert/strict";
import { test } from "node:test";

import { turnFor } from "../src/pinch.js";

test("two fingers apart zoom the board as much as they would the page", () => {
    // What React Flow makes of a wheel with Ctrl on a Mac, the only place where Safari has a trackpad.
    const zoomed = (deltaY) => 2 ** (-deltaY * 0.002 * 10);
    for (const ratio of [0.5, 0.97, 1, 1.2, 3]) {
        assert.ok(Math.abs(zoomed(turnFor(ratio)) - ratio) < 1e-9);
    }
});
