import assert from "node:assert/strict";
import test from "node:test";

import { RECORD, ZONE, valueOf, zonesUnder } from "../src/model.js";
import { zoneMoves } from "../src/moves.js";

const say = (text, value) => text.replace("%s", value);
const zone = (field, value, x, y, width, height) => ({ id: `${field} ${value}`, type: "group", x, y, width, height, [ZONE]: { model: "project.task", field, value } });
/** Two columns of stages over the rows of milestones 7, 8, 9 and of no milestone. */
const board = [zone("stage_id", 1, 0, 0, 400, 1200), zone("stage_id", 2, 400, 0, 400, 1200), ...[7, 8, 9, false].map((id, row) => zone("milestone_id", id, -100, row * 300, 1000, 300))];
const spot = (stage, milestone) => [100 + (stage - 1) * 400, 100 + [7, 8, 9, false].indexOf(milestone) * 300];

/** An Odoo that gives milestones to subtasks as the native one does, and a device that keeps moves. */
function setup(t, tasks) {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const device = new Map();
    const odoo = { tasks: structuredClone(tasks), away: false, refuses: () => false, calls: [], followed: () => {} };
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
            return action(...args);
        };
        const host = {
            key: "demo",
            notify: (text) => page.told.push(text),
            readRecords: answer((refs) => refs.map(({ id }) => card(id))),
            setField: answer(({ id, field, value }) => {
                odoo.calls.push([id, field, value]);
                if (odoo.refuses(id, field, value)) {
                    throw Object.assign(new Error("no"), { refused: true });
                }
                field === "stage_id" ? (odoo.tasks[id].stage = value) : milestone(id, value);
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
            drop: (id, stage, value) => {
                const { x, y } = page.nodes.find((node) => node.id === `t${id}`);
                moves.settle({ [`t${id}`]: spot(stage, value) }, { [`t${id}`]: [x, y] }, page.records);
            },
            /** The stage and the milestone of the zones the card is in. */
            at: (id) => {
                const found = zonesUnder(page.nodes, page.nodes.find((node) => node.id === `t${id}`));
                return ["stage_id", "milestone_id"].map((field) => found.find((one) => one[ZONE].field === field)?.[ZONE].value);
            },
            put: (id, stage, value) => live.move({ [`t${id}`]: spot(stage, value) }),
            places: () => Object.fromEntries(page.nodes.filter((node) => node[RECORD]).map((node) => [node[RECORD].id, [node.x, node.y]])),
        });
    };
    const has = (id) => ["stage_id", "milestone_id"].map((field) => valueOf(card(id), field));
    return { odoo, device, open, has };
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
    const { odoo, device, open, has } = setup(t, { 1: { stage: 1, milestone: 7 } });
    device.set("demo/stages/t1", { known: [1, 2] });
    const page = open({ 1: spot(2, 7) });
    await settled();
    assert.deepEqual([has(1), page.at(1), odoo.calls.length, device.size], [[2, 7], [2, 7], 1, 0]);
});
