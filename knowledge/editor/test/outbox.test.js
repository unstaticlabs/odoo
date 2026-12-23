import assert from "node:assert/strict";
import test from "node:test";

import { edited, editor } from "../src/edits.js";
import { asks } from "../src/map.js";
import { outbox } from "../src/outbox.js";

const [ANNA, BOB] = [{ id: 5, name: "Anna" }, { id: 6, name: "Bob" }];
const [ME, OTHER] = [5, 6];
const say = (text, value) => (value === undefined ? text : text.replace("%s", value));

/** What this device keeps, and an Odoo that decides as change_tasks() does. */
function setup(t, tasks) {
    t.mock.timers.enable({ apis: ["setTimeout", "Date"], now: 1000000 });
    const device = new Map();
    const [calls, told] = [[], []];
    const odoo = { tasks: structuredClone(tasks), clock: 1, fail: null, gate: null, answers: true };
    // `others` says when somebody else last changed each field.
    for (const task of Object.values(odoo.tasks)) {
        Object.assign(task, { deadline: false, priority: 0, users: [], since: 1, others: {}, mine: {}, ...task });
    }
    const write = (task, by, values) => {
        Object.assign(task, values, { since: ++odoo.clock });
        for (const field of Object.keys(values)) {
            by === OTHER ? (task.others[field] = task.since) : (task.mine[field] ??= []).push(task.since);
        }
    };
    const card = (id) => (odoo.tasks[id] ? { model: "project.task", id, name: `Task ${id}`, ...structuredClone(odoo.tasks[id]) } : { model: "project.task", id, hidden: true });
    const apply = (task, { field, user, value, known, since, times }) => {
        const [now, name] = { user_ids: [task.users.some(({ id }) => id === user), "users"], date_deadline: [task.deadline, "deadline"], priority: [String(task.priority), "priority"] }[field];
        if (now === value) {
            return { result: "done" };
        }
        if (task.others[name] > since || (task.mine[name] || []).filter((date) => date > since).length > times || !known.includes(now)) {
            return { result: "changed" };
        }
        if (task.locked) {
            return { result: "refused", message: "You cannot change this task." };
        }
        const users = task.users.filter(({ id }) => id !== user);
        const [person] = [ANNA, BOB].filter(({ id }) => id === user);
        write(task, ME, { user_ids: { users: value ? [...users, person] : users }, date_deadline: { deadline: value }, priority: { priority: Number(value) } }[field]);
        return { result: "done" };
    };
    const host = {
        key: "demo/5",
        async changeTasks(choices) {
            calls.push(choices);
            await odoo.gate;
            if (odoo.fail) {
                throw odoo.fail;
            }
            if (choices.some(({ id }) => odoo.tasks[id]?.broken)) {
                throw Object.assign(new Error("Division by zero"), { refused: true });
            }
            const results = choices.map((choice) => (odoo.tasks[choice.id] ? apply(odoo.tasks[choice.id], choice) : { result: "missing" }));
            if (!odoo.answers) {
                throw new Error("The answer is lost");
            }
            return results.map((result, index) => ({ ...result, card: card(choices[index].id) }));
        },
        notify: (message, stays) => told.push(stays ? `${message} (stays)` : message),
    };
    const store = {
        async all(prefix) {
            await null;
            return [...device].filter(([key]) => key.startsWith(prefix)).map(([key, value]) => [key.slice(prefix.length), structuredClone(value)]);
        },
        async change(key, action) {
            await null;
            const value = action(structuredClone(device.get(key)));
            value ? device.set(key, structuredClone(value)) : device.delete(key);
        },
    };
    /** A page, with the cards as it shows them. */
    const open = (kept = store) => {
        const box = outbox(host, kept);
        const known = {};
        const keep = (cards) => cards.forEach((one) => (known[one.id] = one));
        const load = () => keep(Object.keys(odoo.tasks).map((id) => card(Number(id))));
        load();
        const edits = editor(box, say, "en");
        const see = (id) => box.getState().filter((choice) => choice.id === id).reduce(edited, known[id]);
        const page = { box, edits, see, load, change: (id, ...rest) => edits.change([see(id)], ...rest), stop: null };
        page.stop = box.follow(() => keep);
        return page;
    };
    /** Somebody else, in Odoo. */
    const other = (id, values) => write(odoo.tasks[id], OTHER, values);
    /** The same person, on another device. */
    const elsewhere = (id, values) => write(odoo.tasks[id], ME, values);
    return { odoo, device, calls, told, store, open, other, elsewhere };
}
const settled = async () => {
    for (let turn = 0; turn < 5; turn++) {
        await new Promise(setImmediate);
    }
};
const fields = ({ deadline, priority, users }) => ({ deadline, priority, users });

test("a date typed goes once it stays a second, and shows meanwhile", async (t) => {
    const { odoo, device, calls, open } = setup(t, { 1: { deadline: "2030-01-10" } });
    const page = open();
    await settled();
    assert.deepEqual(calls, []);
    page.edits.type([page.see(1)], "date_deadline", "2030-01-01");
    t.mock.timers.tick(900);
    page.edits.type([page.see(1)], "date_deadline", "2030-01-15");
    // The year is being typed: 0002, 0020, 0203.
    t.mock.timers.tick(900);
    page.edits.wait();
    t.mock.timers.tick(900);
    await settled();
    assert.deepEqual([calls.length, page.see(1).deadline, device.size], [0, "2030-01-15", 1]);
    page.edits.type([page.see(1)], "date_deadline", "2031-01-15");
    t.mock.timers.tick(1000);
    await settled();
    assert.deepEqual([calls.length, odoo.tasks[1].deadline, page.see(1).deadline, device.size, page.box.getState()], [1, "2031-01-15", "2031-01-15", 0, []]);
    // Typed, then removed: removed it stays.
    page.edits.type([page.see(1)], "date_deadline", "2031-02-01");
    await page.change(1, "date_deadline", false);
    t.mock.timers.tick(5000);
    await settled();
    assert.deepEqual([odoo.tasks[1].deadline, calls.length], [false, 2]);
});

test("what is chosen after goes to Odoo after, however slow it is", async (t) => {
    const { odoo, calls, open } = setup(t, { 1: {}, 2: {} });
    const page = open();
    let release;
    odoo.gate = new Promise((go) => (release = go));
    page.edits.change([page.see(1), page.see(2)], "date_deadline", "2030-01-10");
    await settled();
    page.change(1, "date_deadline", "2030-01-20");
    const last = page.edits.change([page.see(1), page.see(2)], "user_ids", true, BOB);
    assert.deepEqual([page.see(1).deadline, page.see(1).users, page.see(2).deadline], ["2030-01-20", [BOB], "2030-01-10"]);
    release();
    await last;
    assert.deepEqual([calls[0].length, page.box.getState()], [2, []]);
    assert.deepEqual([fields(odoo.tasks[1]), fields(page.see(1))], Array(2).fill({ deadline: "2030-01-20", priority: 0, users: [BOB] }));
    assert.deepEqual(fields(odoo.tasks[2]), { deadline: "2030-01-10", priority: 0, users: [BOB] });
});

test("without an answer from Odoo, every choice stays on the cards and follows later", async (t) => {
    const { odoo, device, told, open } = setup(t, { 1: { deadline: "2030-01-10", users: [ANNA] } });
    const page = open();
    odoo.fail = new Error("Away");
    await page.change(1, "date_deadline", "2031-05-06");
    await page.change(1, "priority", "2");
    await page.change(1, "user_ids", true, BOB);
    assert.equal(await page.change(1, "user_ids", false, ANNA), false);
    const wanted = { deadline: "2031-05-06", priority: 2, users: [BOB] };
    assert.deepEqual([fields(page.see(1)), device.size], [wanted, 4]);
    assert.deepEqual(told, ["Odoo does not answer. Your change is kept on this device and will be sent."]);
    odoo.fail = null;
    assert.equal(await page.box.send(), true);
    assert.deepEqual([fields(odoo.tasks[1]), fields(page.see(1)), page.box.getState(), device.size, told.length], [wanted, wanted, [], 0, 1]);
});

test("a page closed while a date is typed, or by a session that expired, leaves it to the next one", async (t) => {
    const { odoo, device, calls, told, open } = setup(t, { 1: { deadline: "2030-01-10" }, 2: {} });
    const closed = open();
    await settled();
    closed.edits.type([closed.see(1)], "date_deadline", "2031-05-06");
    closed.stop();
    await settled();
    assert.equal(calls.length, 0);
    odoo.fail = Object.assign(new Error("Session expired"), { expired: true });
    const page = open();
    await page.change(2, "date_deadline", "2031-05-07");
    assert.deepEqual([told, device.size], [["Your change is kept on this device. Sign in to Odoo again to send it."], 2]);
    // What the closed page left shows here too.
    assert.equal(page.see(1).deadline, "2031-05-06");
    odoo.fail = null;
    await open().box.send();
    assert.deepEqual([odoo.tasks[1].deadline, odoo.tasks[2].deadline, device.size], ["2031-05-06", "2031-05-07", 0]);
});

test("a slow page never applies an older choice after a newer one of another page", async (t) => {
    const { odoo, device, open } = setup(t, { 1: {} });
    // As the browser does: one page after the other.
    let turn = Promise.resolve();
    const request = (_name, action) => (turn = turn.then(action, action));
    Object.defineProperty(navigator, "locks", { value: { request }, configurable: true });
    t.after(() => delete navigator.locks);
    const [slow, quick] = [open(), open()];
    await settled();
    let answer;
    odoo.gate = new Promise((ok) => (answer = ok));
    slow.change(1, "priority", "1");
    slow.box.send();
    await settled();
    odoo.gate = null;
    quick.change(1, "priority", "0");
    quick.box.send();
    await settled();
    answer();
    await settled();
    t.mock.timers.tick(15000);
    await settled();
    assert.deepEqual([odoo.tasks[1].priority, device.size], [0, 0]);
});

test("an open page sends what another page left meanwhile", async (t) => {
    const { odoo, device, open } = setup(t, { 1: {} });
    const page = open();
    const other = open();
    odoo.fail = new Error("Away");
    await other.change(1, "priority", "3");
    other.stop();
    odoo.fail = null;
    t.mock.timers.tick(15000);
    await settled();
    assert.deepEqual([odoo.tasks[1].priority, page.see(1).priority, device.size], [3, 3, 0]);
});

test("the last choice of the person wins, whatever the tab", async (t) => {
    const { odoo, device, told, open } = setup(t, { 1: { deadline: "2030-01-10" } });
    const [one, two] = [open(), open()];
    odoo.fail = new Error("Away");
    await one.change(1, "date_deadline", "2030-02-02");
    await two.change(1, "date_deadline", "2030-03-03");
    two.stop();
    odoo.fail = null;
    await one.box.send();
    assert.deepEqual([odoo.tasks[1].deadline, one.see(1).deadline, device.size, told.length], ["2030-03-03", "2030-03-03", 0, 2]);
    // Both at once: the task ends the same, and nobody is told.
    odoo.fail = new Error("Away");
    await one.change(1, "date_deadline", "2030-04-04");
    odoo.fail = null;
    two.load();
    await Promise.all([one.box.send(), two.box.send()]);
    assert.deepEqual([odoo.tasks[1].deadline, device.size, told.length], ["2030-04-04", 0, 3]);
});

test("what somebody else chose since stays, and the person is told once, with the name of the task", async (t) => {
    const { odoo, device, told, open, other } = setup(t, { 1: { deadline: "2030-01-10", priority: 1 }, 2: { deadline: "2030-01-10" } });
    const page = open();
    odoo.fail = new Error("Away");
    await page.edits.change([page.see(1), page.see(2)], "date_deadline", "2031-05-06");
    await page.change(1, "priority", "0");
    odoo.fail = null;
    other(1, { deadline: "2030-03-03", priority: 3 });
    other(2, { deadline: "2031-05-06" });
    const second = open();
    await Promise.all([page.box.send(), second.box.send()]);
    await page.box.send();
    assert.deepEqual([page.see(1).deadline, page.see(1).priority, page.see(2).deadline, device.size], ["2030-03-03", 3, "2031-05-06", 0]);
    assert.deepEqual(told.slice(1), ["“Task 1” was changed in Odoo since. Your choice was not applied: May 6, 2031, Low (stays)"]);
});

test("a choice whose answer was lost is not made again over somebody who went back", async (t) => {
    const { odoo, told, open, other } = setup(t, { 1: { deadline: "2030-01-10" } });
    const page = open();
    odoo.answers = false;
    await page.change(1, "date_deadline", "2031-05-06");
    assert.equal(odoo.tasks[1].deadline, "2031-05-06");
    odoo.answers = true;
    other(1, { deadline: "2030-01-10" });
    await page.box.send();
    assert.deepEqual([odoo.tasks[1].deadline, page.see(1).deadline, told.length], ["2030-01-10", "2030-01-10", 2]);
});

test("a choice whose answer was lost is not made again over the last one of the same person elsewhere", async (t) => {
    const { odoo, told, open, elsewhere } = setup(t, { 1: { priority: 0 } });
    const page = open();
    odoo.answers = false;
    await page.change(1, "priority", "1");
    odoo.answers = true;
    elsewhere(1, { priority: 0 });
    await page.box.send();
    assert.deepEqual([odoo.tasks[1].priority, page.see(1).priority, told.length], [0, 0, 2]);
});

test("what somebody else changed in another field does not matter", async (t) => {
    const { odoo, told, open, other } = setup(t, { 1: { deadline: "2030-01-10" } });
    const page = open();
    other(1, { priority: 1 });
    await page.change(1, "date_deadline", "2030-02-02");
    assert.deepEqual([odoo.tasks[1].deadline, page.see(1).priority, told], ["2030-02-02", 1, []]);
});

test("only a page that the person sees takes the answer to a choice that Odoo does not apply", async (t) => {
    const { odoo, device, told, open, other } = setup(t, { 1: { priority: 1 }, 2: {} });
    globalThis.document = Object.assign(new EventTarget(), { hidden: true });
    t.after(() => delete globalThis.document);
    const page = open();
    const cards = [];
    page.box.follow(() => (some) => some.length && cards.push(some.map(({ id }) => id)));
    await settled();
    other(1, { priority: 3 });
    await page.edits.change([page.see(1), page.see(2)], "priority", "2");
    assert.deepEqual([odoo.tasks[1].priority, odoo.tasks[2].priority, page.see(1).priority, device.size, told], [3, 2, 2, 1, []]);
    // Shown again, it tells.
    document.hidden = false;
    document.dispatchEvent(new Event("visibilitychange"));
    await settled();
    assert.deepEqual([page.see(1).priority, device.size, cards, told], [3, 0, [[2], [1]], ["“Task 1” was changed in Odoo since. Your choice was not applied: High (stays)"]]);
});

test("a task that makes Odoo fail keeps its choice and does not hold back the others", async (t) => {
    const { odoo, told, open } = setup(t, { 1: { broken: true }, 2: {} });
    const page = open();
    assert.equal(await page.edits.change([page.see(1), page.see(2)], "priority", "2"), true);
    await page.box.send();
    assert.deepEqual([odoo.tasks[1].priority, page.see(1).priority, odoo.tasks[2].priority, page.box.getState().length], [0, 2, 2, 1]);
    assert.deepEqual(told, ["Odoo could not save “Task 1”. Your change is kept on this device and will be sent again. (stays)"]);
    odoo.tasks[1].broken = false;
    await page.box.send();
    assert.deepEqual([odoo.tasks[1].priority, page.box.getState()], [2, []]);
});

test("nothing is sent by itself while a date is typed", async (t) => {
    const { odoo, calls, open } = setup(t, { 1: {} });
    const page = open();
    await settled();
    t.mock.timers.tick(14500);
    page.edits.type([page.see(1)], "date_deadline", "2031-01-15");
    // The timer of the page falls between two keys.
    t.mock.timers.tick(900);
    await settled();
    assert.equal(calls.length, 0);
    page.edits.type([page.see(1)], "date_deadline", "2031-12-15");
    t.mock.timers.tick(1000);
    await settled();
    assert.deepEqual([calls.length, odoo.tasks[1].deadline], [1, "2031-12-15"]);
});

test("a device that stops keeping does not bring back an earlier choice", async (t) => {
    const { odoo, device, told, store, open } = setup(t, { 1: { deadline: "2030-01-10" } });
    let full = false;
    const page = open({ ...store, change: (key, action) => (full && action() ? Promise.reject(new Error("Full")) : store.change(key, action)) });
    odoo.fail = new Error("Away");
    await page.change(1, "date_deadline", "2031-05-06");
    full = true;
    t.mock.timers.setTime(1000000 + 60000);
    await page.change(1, "date_deadline", "2031-05-07");
    odoo.fail = null;
    // Odoo had the first one, and only its answer was lost.
    Object.assign(odoo.tasks[1], { deadline: "2031-05-06" });
    await page.box.send();
    await page.box.send();
    assert.deepEqual([odoo.tasks[1].deadline, page.see(1).deadline, device.size, told.length], ["2031-05-07", "2031-05-07", 0, 1]);
});

test("a task deleted or hidden meanwhile, or that Odoo refuses to change: the person is told", async (t) => {
    const { odoo, device, told, open } = setup(t, { 1: { deadline: "2030-01-10" }, 2: { locked: true } });
    const page = open();
    const [first, second] = [page.see(1), page.see(2)];
    delete odoo.tasks[1];
    await page.edits.change([first, second], "date_deadline", "2031-05-06");
    assert.deepEqual([told, device.size, page.box.getState()], [[
        "“Task 1” was deleted, or you no longer have access to it. Your choice was not applied: May 6, 2031 (stays)",
        "“Task 2” cannot be changed. You cannot change this task. Your choice was not applied: May 6, 2031 (stays)",
    ], 0, []]);
    assert.deepEqual([page.see(1).hidden, page.see(2).deadline], [true, false]);
});

test("a date chosen again while the first one waits is the one that goes", async (t) => {
    const { odoo, device, open } = setup(t, { 1: { deadline: "2030-01-10" } });
    const page = open();
    // Odoo gets the first one, and only its answer is lost.
    odoo.answers = false;
    await page.change(1, "date_deadline", "2031-05-06");
    odoo.answers = true;
    await page.change(1, "date_deadline", "2031-05-07");
    assert.deepEqual([odoo.tasks[1].deadline, device.size], ["2031-05-07", 0]);
    // Back to what it was, with an answer lost again.
    odoo.answers = false;
    await page.change(1, "date_deadline", "2031-05-08");
    await page.change(1, "date_deadline", "2031-05-07");
    odoo.answers = true;
    await page.box.send();
    assert.deepEqual([odoo.tasks[1].deadline, device.size], ["2031-05-07", 0]);
});

test("a browser that keeps nothing still sends what this page has", async (t) => {
    const { odoo, open } = setup(t, { 1: {} });
    const page = open({ all: async () => [], change: () => Promise.reject(new Error("Refused")) });
    odoo.fail = new Error("Away");
    await page.change(1, "priority", "2");
    assert.equal(page.see(1).priority, 2);
    odoo.fail = null;
    await page.box.send();
    assert.deepEqual([odoo.tasks[1].priority, page.box.getState()], [2, []]);
});

test("a task moved in the view of projects keeps its deadline on the cards meanwhile", async (t) => {
    const { odoo, open } = setup(t, { 1: { deadline: "2030-01-10", late: true } });
    const page = open();
    odoo.fail = new Error("Away");
    const [ideas, doing] = [{ value: 7, title: "Ideas" }, { value: 8, title: "Doing" }];
    page.box.keep(asks(page.see(1), "stage_id", ideas, doing));
    await page.box.send();
    assert.deepEqual([page.box.getState().length, page.see(1).deadline, page.see(1).late], [1, "2030-01-10", true]);
    // A date chosen then goes from the deadline of the task.
    await page.change(1, "date_deadline", "2030-02-10");
    assert.deepEqual([page.box.getState()[1].known, page.see(1).deadline, page.see(1).late], [["2030-01-10"], "2030-02-10", false]);
});
