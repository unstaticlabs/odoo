import assert from "node:assert/strict";
import test from "node:test";

import { RECORD, ZONE, valueOf, zonesUnder } from "../src/model.js";
import { zoneMoves } from "../src/moves.js";

const say = (text, value) => text.replace("%s", value);
const zone = (field, value, x, y, width, height) => ({ id: `${field} ${value}`, type: "group", x, y, width, height, [ZONE]: { model: "project.task", field, value } });
/** Two columns of stages over the rows of milestones 7, 8, 9 and of no milestone. */
const board = [zone("stage_id", 1, 0, 0, 400, 1200), zone("stage_id", 2, 400, 0, 400, 1200), ...[7, 8, 9, false].map((id, row) => zone("milestone_id", id, -100, row * 300, 1000, 300))];
const spot = (stage, milestone) => [100 + (stage - 1) * 400, 100 + [7, 8, 9, false].indexOf(milestone) * 300];

let canvases = 0;
/** An Odoo that gives milestones to subtasks as the native one does, and a device that keeps moves. */
function setup(t, tasks) {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const device = new Map();
    const key = `canvas ${++canvases}`;
    const odoo = { tasks: structuredClone(tasks), away: false, refuses: () => false, losesAnswer: () => false, calls: [], followed: () => {}, dropped: () => {} };
    const above = ({ parent }) => (parent ? [parent, ...above(odoo.tasks[parent])] : []);
    const card = (id) => {
        const task = odoo.tasks[id];
        return { model: "project.task", id, stage: { id: task.stage, name: `Stage ${task.stage}` }, milestone: task.milestone && { id: task.milestone, name: `Milestone ${task.milestone}` }, above: above(task) };
    };
    const milestone = (id, value) => {
        const old = odoo.tasks[id].milestone;
        odoo.tasks[id].milestone = value;
        for (const [child, task] of Object.entries(odoo.tasks)) {
            if (task.parent === id && (!task.milestone || task.milestone === old)) {
                milestone(Number(child), value);
                odoo.followed(Number(child), value);
            }
        }
    };
    /** A page that shows these tasks where they stand in Odoo, or where they were left. */
    const open = (places = {}) => {
        const nodes = [...board, ...Object.keys(tasks).map(Number).map((id) => {
            const [x, y] = places[id] || spot(tasks[id].stage, tasks[id].milestone);
            return { id: `t${id}`, type: "text", x, y, width: 100, height: 50, [RECORD]: { model: "project.task", id } };
        })];
        const live = { getState: () => ({ nodes: page.nodes }), move: (moved) => (page.nodes = page.nodes.map((node) => (moved[node.id] ? { ...node, x: moved[node.id][0], y: moved[node.id][1] } : node))) };
        const answer = (action) => async (...args) => {
            await null;
            if (odoo.away) {
                throw new Error("away");
            }
            await odoo.wait?.(args);
            return action(...args);
        };
        const host = {
            key,
            notify: (text) => page.told.push(text),
            readRecords: answer((refs) => refs.map(({ id }) => card(id))),
            setField: answer(({ id, field, value }) => {
                odoo.calls.push([id, field, value]);
                if (odoo.refuses(id, field, value)) {
                    throw Object.assign(new Error("no"), { refused: true });
                }
                field === "stage_id" ? (odoo.tasks[id].stage = value) : milestone(id, value);
                odoo.dropped(id, field);
                if (odoo.losesAnswer()) {
                    throw new Error("away");
                }
                return card(id);
            }),
        };
        const store = {
            all: async (prefix) => [...device].filter(([key]) => key.startsWith(prefix)).map(([key, value]) => [key.slice(prefix.length), structuredClone(value)]),
            set: (key, value) => (value ? device.set(key, structuredClone(value)) : device.delete(key)),
        };
        const page = { nodes, told: [], errors: [], records: {}, turn: 0 };
        const keep = (cards) => cards.forEach((one) => (page.records[`project.task,${one.id}`] = one));
        keep(Object.keys(tasks).map(Number).map(card));
        const moves = zoneMoves({ live, host, t: say, fail: (error) => page.errors.push(error.message), keep, nextTurn: () => ++page.turn, store });
        return Object.assign(page, {
            stop: moves.start(),
            /** Dropped by hand. */
            drop: (id, stage, value) => page.dropAll([[id, stage, value]]),
            /** Several cards at once: [task, stage, milestone]. */
            dropAll: (cards) => {
                const start = Object.fromEntries(cards.map(([id]) => [`t${id}`, page.places()[id]]));
                moves.settle(Object.fromEntries(cards.map(([id, stage, value]) => [`t${id}`, spot(stage, value)])), start, page.records);
            },
            /** Moved without a drop, as an undo does. */
            undo: (id, stage, value) => moves.choosing(() => page.put(id, stage, value)),
            /** The stage and the milestone of the zones the card is in. */
            at: (id) => {
                const found = zonesUnder(page.nodes, page.nodes.find((node) => node.id === `t${id}`));
                return ["stage_id", "milestone_id"].map((field) => found.find((one) => one[ZONE].field === field)?.[ZONE].value);
            },
            undoTo: (id, place) => moves.choosing(() => live.move({ [`t${id}`]: place })),
            put: (id, stage, value) => live.move({ [`t${id}`]: spot(stage, value) }),
            places: () => Object.fromEntries(page.nodes.filter((node) => node[RECORD]).map((node) => [node[RECORD].id, [node.x, node.y]])),
        });
    };
    /** The live service: it tells the page what subtasks inherit, `wait` later, unless they were dropped since. */
    const serve = (getPage, wait) => {
        let clock = 0;
        const last = {};
        odoo.dropped = (id, field) => field === "milestone_id" && (last[id] = ++clock);
        odoo.followed = async (id, value) => {
            const at = ++clock;
            await wait();
            if (at >= (last[id] || 0)) {
                const page = getPage();
                last[id] = at;
                page.put(id, page.at(id)[0], value);
                page.records[`project.task,${id}`] = card(id);
            }
        };
    };
    const has = (id) => ["stage_id", "milestone_id"].map((field) => valueOf(card(id), field));
    return { odoo, device, key, open, has, serve };
}
const settled = async () => {
    for (let turn = 0; turn < 30; turn++) {
        await new Promise(setImmediate);
    }
};
const later = async (t) => {
    t.mock.timers.tick(10000);
    await settled();
};

test("a drop where two zones cross changes both, one after the other", async (t) => {
    const { odoo, device, open, has } = setup(t, { 1: { stage: 1, milestone: 7 } });
    const page = open();
    page.drop(1, 2, 8);
    await settled();
    assert.deepEqual([odoo.calls, has(1), page.at(1), device.size], [[[1, "milestone_id", 8], [1, "stage_id", 2]], [2, 8], [2, 8], 0]);
    // The last answer is also the last that was asked.
    assert.deepEqual(page.records["project.task,1"].milestone.id, 8);
});

test("a card moved inside its zone chooses nothing", async (t) => {
    const { odoo, open } = setup(t, { 1: { stage: 1, milestone: false } });
    // It was left in a zone that Odoo does not agree with.
    const page = open({ 1: spot(1, 8) });
    page.drop(1, 2, 8);
    await settled();
    assert.deepEqual(odoo.calls, [[1, "stage_id", 2]]);
});

test("both halves of a drop wait for Odoo, also in another page", async (t) => {
    const { odoo, device, open, has } = setup(t, { 1: { stage: 1, milestone: 7 } });
    odoo.away = true;
    const page = open();
    page.drop(1, 2, 8);
    await settled();
    assert.deepEqual([page.told.length, page.at(1), device.size], [1, [2, 8], 2]);
    page.stop();
    odoo.away = false;
    const again = open(page.places());
    await settled();
    assert.deepEqual([has(1), again.at(1), device.size, again.errors], [[2, 8], [2, 8], 0, []]);
});

for (const [order, first, second] of [["the parent first", [1, 9], [2, 8]], ["the subtask first", [2, 8], [1, 9]]]) {
    for (const old of [7, false]) {
        test(`without Odoo, ${order}: a subtask keeps the milestone chosen for it (from ${old})`, async (t) => {
            const { odoo, device, open, has } = setup(t, { 1: { stage: 1, milestone: old }, 2: { stage: 1, milestone: old, parent: 1 } });
            odoo.away = true;
            const page = open();
            page.drop(first[0], 1, first[1]);
            page.drop(second[0], 1, second[1]);
            await settled();
            // The live service moves the card of a subtask that follows its parent.
            odoo.followed = (id, value) => page.put(id, 1, value);
            odoo.away = false;
            await later(t);
            assert.deepEqual([has(1), has(2), page.at(1), page.at(2), device.size], [[1, 9], [1, 8], [1, 9], [1, 8], 0]);
        });
    }
}

test("a subtask keeps its milestone when its own move fails after the one of its parent", async (t) => {
    const { odoo, device, open, has } = setup(t, { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 7, parent: 1 }, 3: { stage: 1, milestone: 7, parent: 2 } });
    odoo.away = true;
    const page = open();
    page.drop(1, 1, 9);
    page.drop(3, 1, false);
    await settled();
    odoo.away = false;
    odoo.followed = (id, value) => {
        page.put(id, 1, value);
        odoo.away = true;
    };
    await later(t);
    page.stop();
    assert.deepEqual([has(1), has(3), device.size], [[1, 9], [1, 9], 1]);
    odoo.away = false;
    const again = open(page.places());
    await settled();
    assert.deepEqual([has(2), has(3), again.at(3), device.size], [[1, 9], [1, false], [1, false], 0]);
});

test("a subtask put where its parent was stays there", async (t) => {
    const { odoo, open, has } = setup(t, { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 8, parent: 1 } });
    odoo.away = true;
    const page = open();
    page.drop(2, 1, 7);
    page.drop(1, 1, 9);
    await settled();
    odoo.away = false;
    await later(t);
    assert.deepEqual([has(1), has(2)], [[1, 9], [1, 7]]);
});

test("a late move gives way to the choice of somebody else", async (t) => {
    const { odoo, device, open, has } = setup(t, { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 7 } });
    odoo.away = true;
    const page = open();
    page.drop(1, 1, 9);
    page.drop(2, 1, 8);
    await settled();
    odoo.tasks[2].milestone = 9;
    odoo.away = false;
    await later(t);
    assert.deepEqual([has(1), has(2), device.size], [[1, 9], [1, 9], 0]);
});

test("a refused move goes back where it was", async (t) => {
    const { odoo, device, open } = setup(t, { 1: { stage: 1, milestone: 7 } });
    odoo.refuses = () => true;
    const page = open();
    page.drop(1, 2, 8);
    await settled();
    assert.deepEqual([page.at(1), page.nodes.at(-1).x, page.errors.length, device.size], [[1, 7], spot(1, 7)[0], 2, 0]);
});

for (const [half, refused, expected] of [["stage", "stage_id", [1, 8]], ["milestone", "milestone_id", [2, 7]]]) {
    test(`when Odoo refuses the ${half} only, the card goes where Odoo has the task`, async (t) => {
        const { odoo, open, has } = setup(t, { 1: { stage: 1, milestone: 7 } });
        odoo.refuses = (id, field) => field === refused;
        const page = open();
        page.drop(1, 2, 8);
        await settled();
        assert.deepEqual([has(1), page.at(1), page.errors], [expected, expected, ["no"]]);
    });
}

test("moves kept by the previous version still go", async (t) => {
    const { odoo, device, key, open, has } = setup(t, { 1: { stage: 1, milestone: 7 } });
    device.set(`${key}/stages/t1`, { known: [1, 2] });
    const page = open({ 1: spot(2, 7) });
    await settled();
    assert.deepEqual([has(1), page.at(1), odoo.calls.length, device.size], [[2, 7], [2, 7], 1, 0]);
});

const FAMILY = { 1: { stage: 1, milestone: false }, 2: { stage: 1, milestone: 8, parent: 1 } };

for (const away of [false, true]) {
    test(`a subtask put back where it was sends nothing else (${away ? "Odoo away from the start" : "Odoo away for a while"})`, async (t) => {
        const { odoo, device, open, has, serve } = setup(t, away ? FAMILY : { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 7, parent: 1 } });
        const page = open();
        serve(() => page, () => null);
        odoo.away = away;
        const [there, other] = away ? [8, 9] : [9, 8];
        page.drop(1, 1, there);
        await settled();
        odoo.away = true;
        page.drop(2, 1, other);
        await settled();
        page.drop(2, 1, there);
        await settled();
        odoo.away = false;
        await later(t);
        assert.deepEqual([has(1)[1], has(2)[1], page.at(2)[1], device.size], [there, there, there, 0]);
        assert.ok(!odoo.calls.some(([, , value]) => value === other));
    });
}

for (const lost of [false, true]) {
    test(`a subtask stays where it was put when its card follows the parent late (${lost ? "the answer is lost" : "answered"})`, async (t) => {
        const { odoo, device, open, has, serve } = setup(t, { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 7, parent: 1 } });
        odoo.away = true;
        const page = open();
        page.drop(1, 1, 9);
        page.drop(2, 1, 8);
        await settled();
        odoo.away = false;
        // The card moves while the change of the subtask is on its way.
        serve(() => page, () => null);
        const { dropped } = odoo;
        odoo.dropped = (id, field) => (id === 2 ? page.put(2, 1, 9) : dropped(id, field));
        odoo.losesAnswer = () => lost && odoo.calls.length === 2;
        await later(t);
        await later(t);
        assert.deepEqual([has(1)[1], has(2)[1], page.at(2)[1], device.size], [9, 8, 8, 0]);
    });
}

test("a milestone given to the parent before does not hide the choice of somebody else", async (t) => {
    const { odoo, device, open, has } = setup(t, { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 7, parent: 1 } });
    const page = open();
    page.drop(1, 1, 9);
    await settled();
    page.drop(2, 1, 8);
    await settled();
    odoo.away = true;
    page.drop(2, 1, 7);
    await settled();
    odoo.tasks[2].milestone = 9;
    odoo.away = false;
    await later(t);
    assert.deepEqual([has(2)[1], device.size], [9, 0]);
});

test("the move of a parent that still waits goes before a new one of its subtask", async (t) => {
    const { odoo, device, open, has } = setup(t, { 1: { stage: 1, milestone: 9 }, 2: { stage: 1, milestone: false, parent: 1 } });
    odoo.away = true;
    const page = open();
    page.drop(1, 1, 7);
    await settled();
    odoo.away = false;
    page.drop(2, 1, 9);
    await settled();
    assert.deepEqual([has(1)[1], has(2)[1], page.at(2)[1], device.size], [7, 9, 9, 0]);
});

test("a subtask and its parent dropped together keep the milestones chosen for them", async (t) => {
    const { odoo, device, open, has, serve } = setup(t, { 1: { stage: 1, milestone: 8, parent: 2 }, 2: { stage: 1, milestone: 7 } });
    odoo.tasks[1].milestone = 7;
    odoo.tasks[2].milestone = 8;
    const page = open({ 1: spot(1, 7), 2: spot(1, 8) });
    page.records["project.task,1"].milestone = { id: 7, name: "Milestone 7" };
    page.records["project.task,2"].milestone = { id: 8, name: "Milestone 8" };
    await settled();
    serve(() => page, () => null);
    // The card of the subtask comes first.
    page.dropAll([[1, 1, 8], [2, 1, 9]]);
    await settled();
    assert.deepEqual([odoo.calls.map(([id]) => id), has(1)[1], has(2)[1], page.at(1)[1], device.size], [[2, 1], 8, 9, 8, 0]);
});

for (const how of ["undo", "drop"]) {
    test(`a move taken back before Odoo answers is not written (${how})`, async (t) => {
        const { odoo, device, open, has, serve } = setup(t, { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 7, parent: 1 } });
        odoo.away = true;
        const page = open();
        page.drop(1, 1, 9);
        page.drop(2, 1, 8);
        await settled();
        page[how](2, 1, 7);
        await settled();
        odoo.away = false;
        serve(() => page, () => null);
        await later(t);
        assert.deepEqual([has(1)[1], has(2)[1], page.at(2)[1], device.size], [9, 7, 7, 0]);
        assert.ok(!odoo.calls.some(([, , value]) => value === 8));
    });
}

test("undoing a late move leaves the choice of somebody else", async (t) => {
    const { odoo, device, open, has } = setup(t, { 1: { stage: 1, milestone: 7 } });
    odoo.away = true;
    const page = open();
    page.drop(1, 1, 8);
    await settled();
    odoo.tasks[1].milestone = 9;
    page.undo(1, 1, 7);
    odoo.away = false;
    await later(t);
    assert.deepEqual([has(1)[1], odoo.calls, device.size], [9, [], 0]);
});

test("a drop counts also when the page does not know yet what somebody else changed", async (t) => {
    const { odoo, device, open, has } = setup(t, { 1: { stage: 1, milestone: 9 }, 2: { stage: 1, milestone: 9 } });
    const page = open();
    // The cards follow, but the page could not read the tasks.
    for (const [id, stage, value] of [[1, 2, 9], [2, 1, false]]) {
        Object.assign(odoo.tasks[id], { stage, milestone: value });
        page.put(id, stage, value);
    }
    odoo.away = true;
    page.drop(1, 1, 9);
    page.drop(2, 1, 8);
    await settled();
    odoo.away = false;
    await later(t);
    assert.deepEqual([has(1), has(2), device.size], [[1, 9], [1, 8], 0]);
});

test("a request without an answer does not hold the others", async (t) => {
    const { odoo, device, open, has } = setup(t, { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 7 } });
    const page = open();
    odoo.wait = () => new Promise(() => {});
    page.drop(1, 1, 8);
    await settled();
    odoo.wait = null;
    page.drop(2, 1, 9);
    await settled();
    assert.deepEqual([has(2)[1], device.size], [7, 2]);
    for (let turn = 0; turn < 4; turn++) {
        await later(t);
    }
    assert.deepEqual([has(1)[1], has(2)[1], page.told.at(0), device.size], [8, 9, "Odoo does not answer. The card stays here, Odoo will follow.", 0]);
});

test("a page that was left does not write over what is chosen when the canvas is open again", async (t) => {
    const { odoo, device, open, has } = setup(t, { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 7 } });
    const page = open();
    await settled();
    let answer;
    odoo.wait = () => new Promise((go) => (answer = go));
    page.dropAll([[1, 1, 8], [2, 1, 8]]);
    await settled();
    page.stop();
    // The first one is on its way, the second one still waits.
    odoo.wait = null;
    const again = open(page.places());
    await settled();
    again.drop(2, 1, 9);
    await settled();
    answer();
    await settled();
    await later(t);
    assert.deepEqual([has(1)[1], has(2)[1], again.at(2)[1], device.size], [8, 9, 9, 0]);
});

test("a canvas open twice sends what is dropped in each, also after one is closed", async (t) => {
    const { odoo, device, open, has } = setup(t, { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 7 } });
    const [one, two] = [open(), open()];
    one.drop(1, 1, 8);
    await settled();
    two.drop(2, 1, 9);
    await settled();
    assert.deepEqual([has(1), has(2), device.size], [[1, 8], [1, 9], 0]);
    two.stop();
    one.drop(1, 1, 9);
    await settled();
    assert.deepEqual([has(1), odoo.calls.length, device.size], [[1, 9], 3, 0]);
});

test("a move that waited gives way to what somebody else chose meanwhile", async (t) => {
    const { odoo, open, has } = setup(t, { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 7 } });
    const page = open();
    odoo.wait = ([{ id }]) => id === 1 && new Promise(() => {});
    page.drop(1, 1, 8);
    await settled();
    page.drop(2, 1, 9);
    // A colleague removes the milestone, and the card follows.
    odoo.tasks[2].milestone = false;
    page.put(2, 1, false);
    t.mock.timers.tick(30000);
    await settled();
    assert.deepEqual([has(2), page.at(2)], [[1, false], [1, false]]);
});

test("a page that was left sends what waits, as long as nobody opens the canvas again", async (t) => {
    const { odoo, device, open, has } = setup(t, { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 7 } });
    const page = open();
    page.dropAll([[1, 1, 8], [2, 1, 9]]);
    page.stop();
    await settled();
    assert.deepEqual([has(1)[1], has(2)[1], device.size, odoo.calls.length], [8, 9, 0, 2]);
});

test("where the parent was does not hide the choice of somebody else", async (t) => {
    const { odoo, open, has } = setup(t, { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 8, parent: 1 } });
    odoo.away = true;
    const page = open();
    page.drop(1, 1, 9);
    page.drop(2, 1, false);
    await settled();
    odoo.tasks[2].milestone = 7;
    odoo.tasks[1].milestone = 8;
    odoo.away = false;
    await later(t);
    assert.equal(has(2)[1], 7);
});

test("a card whose requests never get an answer does not hold the others", async (t) => {
    const { odoo, open, has } = setup(t, { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 7 } });
    const page = open();
    odoo.wait = (args) => JSON.stringify(args).includes('"id":1') && new Promise(() => {});
    page.drop(1, 1, 8);
    page.drop(2, 1, 9);
    for (let turn = 0; turn < 8; turn++) {
        await later(t);
    }
    assert.deepEqual([has(1)[1], has(2)[1]], [7, 9]);
});

test("an undo out of the zones takes back a move that did not leave yet", async (t) => {
    const { odoo, device, open, has } = setup(t, { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 7 } });
    const outside = [5000, 5000];
    const page = open({ 2: outside });
    await settled();
    let answer;
    odoo.wait = () => new Promise((go) => (answer = go));
    page.drop(1, 1, 8);
    await settled();
    page.drop(2, 2, 7);
    page.undoTo(2, outside);
    odoo.wait = null;
    answer();
    await settled();
    await later(t);
    assert.deepEqual([has(1), has(2), page.places()[2], device.size, odoo.calls], [[1, 8], [1, 7], outside, 0, [[1, "milestone_id", 8]]]);
});

test("a request that Odoo does long after does not stay over a later choice", async (t) => {
    const { odoo, device, open, has } = setup(t, { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 9, parent: 1 } });
    const page = open();
    await settled();
    let answer;
    odoo.wait = () => new Promise((go) => (answer = go));
    page.drop(1, 1, 8);
    await settled();
    odoo.wait = null;
    for (let turn = 0; turn < 4; turn++) {
        await later(t);
    }
    assert.deepEqual(has(1), [1, 8]);
    page.drop(1, 1, 9);
    page.drop(2, 1, false);
    await settled();
    assert.deepEqual([has(1)[1], has(2)[1]], [9, false]);
    answer();
    await settled();
    assert.deepEqual([has(1)[1], has(2)[1], page.at(1)[1], page.at(2)[1], device.size], [9, false, 9, false, 0]);
});

test("a choice made after an undo counts, also when a colleague moved the parent meanwhile", async (t) => {
    const { odoo, open, has } = setup(t, { 1: { stage: 1, milestone: 7 }, 2: { stage: 1, milestone: 7, parent: 1 } });
    odoo.away = true;
    const page = open();
    page.drop(2, 1, 8);
    await settled();
    // A colleague gives 9 to the parent and to the subtask, and the card follows.
    odoo.tasks[1].milestone = 9;
    odoo.tasks[2].milestone = 9;
    page.put(2, 1, 9);
    page.undo(2, 1, 7);
    page.drop(2, 1, false);
    odoo.away = false;
    await later(t);
    assert.equal(has(2)[1], false);
});

test("whatever happens on the way, Odoo ends with what one person chose last", async (t) => {
    // `SEED=1000 RUNS=30000` looks further.
    const first = Number(process.env.SEED || 1);
    for (let seed = first; seed < first + Number(process.env.RUNS || 200); seed++) {
        let state = seed;
        const random = (below) => {
            state = (state * 48271) % 2147483647;
            return state % below;
        };
        const some = () => [7, 8, 9, false][random(4)];
        // Requests that stay on their way, sometimes for longer than the page waits. Not with
        // subtasks: what Odoo gives them that late looks like the choice of somebody else.
        const holds = random(3) === 0;
        const parents = holds ? {} : { 2: 1, 3: 2 };
        const { odoo, device, open, has, serve } = setup(t, Object.fromEntries([1, 2, 3].map((id) => [id, { stage: 1, milestone: some(), parent: parents[id] }])));
        let page = open();
        serve(() => page, async () => {
            for (let turn = random(40); turn > 0; turn--) {
                await null;
            }
        });
        const story = [];
        const chosen = {};
        const lose = random(2) ? () => random(4) === 0 : () => false;
        odoo.losesAnswer = lose;
        const held = [];
        odoo.wait = () => holds && random(5) === 0 && new Promise((go) => held.push(go));
        for (let step = 0; step < 12; step++) {
            const what = random(8);
            if (what < 4) {
                // One card, or several at once, in any order.
                const cards = [3, 1, 2].filter(() => random(2)).map((id) => [id, 1 + random(2), some()]);
                const from = Object.fromEntries(cards.map(([id]) => [id, page.at(id)[1]]));
                cards.length && page.dropAll(cards);
                story.push(cards.map(([id, , value]) => `${id} from ${from[id]} to ${value}`).join(" and "));
                // Nobody chooses the zone the card is in, and a parent that moves may take its subtasks along.
                const moved = cards.filter(([id, , value]) => from[id] !== value);
                moved.forEach(([id]) => Object.keys(parents).forEach((child) => (parents[child] === id || parents[parents[child]] === id) && delete chosen[child]));
                moved.forEach(([id, , value]) => (chosen[id] = value));
            } else if (what === 4) {
                odoo.away = !odoo.away;
                story.push(odoo.away ? "away" : "back");
            } else if (what === 5) {
                await later(t);
                story.push("ten seconds");
            } else if (what === 6) {
                await settled();
                page.stop();
                page = open(page.places());
                story.push("reopened");
            } else if (held.length) {
                held.splice(random(held.length), 1)[0]();
                story.push("late answer");
            }
            if (random(2)) {
                await settled();
                story.push("settled");
            }
        }
        odoo.away = false;
        odoo.losesAnswer = () => false;
        odoo.wait = null;
        for (let turn = 0; turn < 8; turn++) {
            turn === 4 && held.forEach((go) => go());
            await later(t);
        }
        page.stop();
        const says = `seed ${seed}: ${story.join(", ")}`;
        assert.equal(device.size, 0, says);
        for (const id of [1, 2, 3]) {
            assert.deepEqual(page.at(id), has(id), `card ${id}, ${says}`);
            id in chosen && assert.equal(has(id)[1], chosen[id], `task ${id}, ${says}`);
        }
        t.mock.timers.reset();
    }
});
