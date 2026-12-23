import assert from "node:assert/strict";
import test from "node:test";

import { CARD, asks, board, columnAt, columnView, counted, dated, firstView, frame, layout, level, moved, numberAt, overlaps, putBack, rowsFor, shown, slot, whereAmI, zoneView } from "../src/map.js";

const column = (key, count) => ({ key: String(key), value: key, title: `Column ${key}`, count });
const zone = (id, counts, extra = {}) => ({ id, title: `Zone ${id}`, boards: [], columns: counts.map((count, at) => column(at + 1, count)), ...extra });

test("cards appear only where they can be read", () => {
    assert.deepEqual([0.05, 0.17, 0.18, 0.39, 0.4, 2].map(level), ["far", "far", "middle", "middle", "near", "near"]);
});

test("zones never cover each other, whatever they hold", () => {
    const map = layout(Array.from({ length: 40 }, (_, at) => zone(at, [at, 0, 200 - at * 4])));
    for (const [at, one] of map.zones.entries()) {
        assert.ok(map.zones.slice(at + 1).every((other) => !overlaps(one, other)), `zone ${at}`);
    }
});

test("every card has its place, inside its column and its zone", () => {
    const [placed] = layout([zone(1, [200, 3, 0], { boards: [{ id: 7, name: "Board" }] })]).zones;
    for (const one of placed.columns) {
        const places = Array.from({ length: one.count }, (_, at) => ({ ...slot(one, at), width: CARD[0], height: CARD[1] }));
        for (const [at, card] of places.entries()) {
            assert.ok(card.x >= one.x && card.x + card.width <= one.x + one.width && card.y + card.height <= one.y + one.height);
            assert.ok(places.slice(at + 1).every((other) => !overlaps(card, other)));
        }
        assert.ok(one.x + one.width <= placed.x + placed.width && one.y + one.height <= placed.y + placed.height);
        assert.ok(placed.boards[0].y + placed.boards[0].height <= one.y);
    }
});

test("cards read after the counts make room for themselves", () => {
    const columns = { "1:1": Array.from({ length: 90 }, (_, at) => at), "1:2": [3, 200] };
    const zones = [zone(1, [2, 9]), zone(2, [4])];
    const [read, waiting] = counted(zones, columns, [1]);
    assert.deepEqual([read.count, read.columns.map(({ count }) => count), waiting], [91, [90, 2], zones[1]]);
    const [first, second] = layout([read, waiting]).zones[0].columns;
    assert.ok(columns["1:1"].every((_, at) => overlaps(first, { ...slot(first, at), width: CARD[0], height: CARD[1] }) && slot(first, at).x + CARD[0] <= second.x));
    // Also on the canvas made from it.
    const cards = Object.fromEntries(columns["1:1"].map((id) => [id, { label: `Task ${id}` }]));
    const { nodes: [zone1, ...made] } = board(zones[0], { "1:1": columns["1:1"] }, cards, "stage_id", String);
    assert.ok(made.slice(0, 90).every((card) => card.x + card.width <= zone1.x + zone1.width && card.y + card.height <= zone1.y + zone1.height));
});

test("a long column goes on beside itself", () => {
    assert.deepEqual([0, 1, 20, 21, 200].map(rowsFor), [1, 1, 20, 20, 29]);
    const [placed] = layout([zone(1, [200])]).zones;
    assert.ok(placed.columns[0].width > placed.columns[0].height / 3);
});

test("a card let go lands in the column under it, also below its end", () => {
    const [placed] = layout([zone(1, [12, 1])]).zones;
    const [long, short] = placed.columns;
    assert.equal(columnAt(placed, { x: short.x + 10, y: long.y + long.height - 5 }), short);
    assert.equal(columnAt(placed, { x: placed.x - 50, y: placed.y }), undefined);
});

test("the path says the zone and the column that fill the screen", () => {
    const map = layout([zone(1, [3, 4]), zone(2, [2])]);
    const size = { width: 1400, height: 800 };
    assert.equal(whereAmI(map, firstView(layout(Array.from({ length: 30 }, (_, at) => zone(at, [30]))), size), size).zone, undefined);
    assert.equal(whereAmI(map, zoneView(map.zones[1], size), size).zone.id, 2);
    const narrow = { width: 390, height: 700 };
    assert.equal(whereAmI(map, columnView(map.zones[0].columns[1], narrow), narrow).column.key, "2");
});

test("what does not fit starts at its top left corner", () => {
    const view = frame({ x: 100, y: 200, width: 10000, height: 100 }, { width: 1000, height: 600 }, { least: 0.5 });
    assert.equal(view.zoom, 0.5);
    assert.equal(view.x, 24 - 50);
});

test("a moved card changes the counts of the two columns", () => {
    const state = { zones: [zone(1, [2, 1])], columns: { "1:1": [10, 11], "1:2": [12] } };
    const [first, second] = [{ x: 5, y: 0 }, { x: 5, y: slot({ ...layout(state.zones).zones[0].columns[1], x: 0, y: 0 }, 1).y }];
    const after = moved(state, 1, 10, "1", "2", second);
    assert.deepEqual(after.zones[0].columns.map((one) => one.count), [1, 2]);
    assert.deepEqual(after.columns, { "1:1": [11], "1:2": [12, 10] });
    assert.deepEqual(moved(after, 1, 10, "2", "1", first), { zones: state.zones, columns: { "1:1": [10, 11], "1:2": [12] } });
});

test("a moved card stays under the pointer", () => {
    const state = { zones: [zone(1, [45, 3])], columns: { "1:1": Array.from({ length: 45 }, (_, at) => at + 1), "1:2": [101, 102, 103] } };
    const [first, second] = layout(state.zones).zones[0].columns;
    for (const [from, to, id] of [[first, second, 5], [second, first, 101]]) {
        for (const at of [0, 2, 3]) {
            const place = slot(to, at);
            const point = { x: place.x - to.x + 130, y: place.y - to.y + 45 };
            assert.equal(numberAt(to, point), at);
            const after = moved(state, 1, id, from.key, to.key, point);
            assert.equal(after.columns[`1:${to.key}`][at], id);
            const zones = counted(after.zones, after.columns, [1]);
            assert.equal(zones[0].count, 48);
            const column = layout(zones).zones[0].columns.find((one) => one.key === to.key);
            assert.equal(column.count, to.count + 1);
            assert.deepEqual([slot(column, at).x - column.x, slot(column, at).y], [place.x - to.x, place.y]);
            // Odoo then gives the cards in its own order.
            const key = `1:${to.key}`;
            const sorted = { ...after.columns, [key]: after.columns[key].toSorted((a, b) => a - b) };
            const put = putBack(sorted, after.columns, [[id, key]]);
            assert.equal(put[key].indexOf(id), at);
            assert.deepEqual(put[key].toSorted((a, b) => a - b), sorted[key]);
            // Or it did not take the move.
            assert.equal(putBack(state.columns, after.columns, [[id, key]]), state.columns);
        }
    }
});

test("a card that changes column asks for that field, or for these assignees only", () => {
    const [lea, tom] = [{ id: 5, name: "Léa" }, { id: 6, name: "Tom" }];
    const card = { id: 7, name: "Sand it", since: "2030-01-01 10:00:00", users: [lea] };
    const [ideas, doing, nobody] = [{ value: 1, title: "Ideas" }, { value: 2, title: "Doing" }, { value: false, title: "Unassigned" }];
    const common = { id: 7, name: "Sand it", since: "2030-01-01 10:00:00" };
    assert.deepEqual(asks(card, "stage_id", ideas, doing), [{ ...common, field: "stage_id", label: "Doing", seen: 1, value: 2 }]);
    const [from, to] = [lea, tom].map(({ id, name }) => ({ value: id, title: name }));
    assert.deepEqual(asks(card, "user_ids", from, to), [
        { ...common, field: "user_ids", label: "Tom", user: tom, seen: false, value: true },
        { ...common, field: "user_ids", label: "Tom", user: lea, seen: true, value: false },
    ]);
    assert.deepEqual(asks(card, "user_ids", from, nobody), [{ ...common, field: "user_ids", label: "Unassigned", user: lea, seen: true, value: false }]);
    assert.deepEqual(asks(card, "user_ids", nobody, to), [{ ...common, field: "user_ids", label: "Tom", user: tom, seen: false, value: true }]);
});

test("a card moved again before all is read again goes on from its last change", () => {
    const cards = { 7: { id: 7, name: "Sand it", since: "2030-01-01 10:00:00" }, 8: { id: 8, since: "2030-01-01 10:00:00" } };
    const after = dated(cards, [{ id: 7, since: "2030-01-01 10:00:00.5" }, { id: 8, since: "2029-12-31 10:00:00" }, { id: 9, hidden: true }]);
    assert.deepEqual(after, { ...cards, 7: { id: 7, name: "Sand it", since: "2030-01-01 10:00:00.5" } });
});

test("a card let go far below a short column comes after its last card", () => {
    const state = { zones: [zone(1, [1, 3])], columns: { "1:1": [99], "1:2": [1, 2, 3] } };
    const after = moved(state, 1, 99, "1", "2", { x: 130, y: 50 + 12 * 100 });
    assert.deepEqual(after.columns["1:2"], [1, 2, 3, 99]);
    // The others left it meanwhile.
    assert.deepEqual(putBack({ "1:1": [], "1:2": [99, 1] }, after.columns, [[99, "1:2"]])["1:2"], [1, 99]);
});

test("a card let go under a full column stays in it", () => {
    // One more card, and the column goes on beside itself.
    const state = { zones: [zone(1, [1, 20])], columns: { "1:1": [99], "1:2": Array.from({ length: 20 }, (_, at) => at + 1) } };
    const after = moved(state, 1, 99, "1", "2", { x: 130, y: 50 + 24 * 100 });
    assert.equal(after.columns["1:2"].indexOf(99), 19);
    assert.deepEqual(after.columns["1:2"].length, 21);
});

test("fit shows everything, whatever the number", () => {
    const map = layout(Array.from({ length: 600 }, (_, at) => zone(at, [30, 60, 4])));
    const size = { width: 1400, height: 800 };
    const seen = shown(frame(map, size), size);
    assert.ok(seen.x <= 0 && seen.y <= 0 && seen.x + seen.width >= map.width && seen.y + seen.height >= map.height);
});

test("a canvas made from a zone links its columns to the stages or the milestones", () => {
    const cards = { 10: { name: "Draw [the] plan", label: "Draw [the] plan" }, 11: { name: "Not for everyone", label: "Task #11" } };
    const source = { id: 3, title: "Studio", boards: [{ id: 1 }], columns: [{ key: "5", value: 5, title: "Ideas", count: 2 }, { key: "false", value: false, title: "No stage", count: 0 }] };
    const { nodes } = board(source, { "3:5": [10, 11] }, cards, "stage_id", (id) => `/t/${id}`);
    const [ideas, first, second, none] = nodes;
    assert.deepEqual(ideas["x-odoo-zone"], { model: "project.task", field: "stage_id", value: 5 });
    assert.equal(none["x-odoo-zone"], undefined);
    assert.deepEqual([first.text, first["x-odoo"]], ["[Draw the plan](/t/10)", { model: "project.task", id: 10 }]);
    // Everyone on the canvas reads the file, not only who made it.
    assert.equal(second.text, "[Task #11](/t/11)");
    for (const card of [first, second]) {
        assert.ok(card.x >= ideas.x && card.y >= ideas.y && card.y + card.height <= ideas.y + ideas.height);
    }
    const links = (from, groupBy) => board(from, {}, cards, groupBy, String).nodes.map((node) => node["x-odoo-zone"]?.value);
    assert.equal(board(source, { "3:5": [10] }, cards, "milestone_id", String).nodes[0]["x-odoo-zone"].field, "milestone_id");
    assert.deepEqual(links(source, "milestone_id"), [5, false], "tasks without a milestone have a zone too");
    assert.deepEqual(links({ ...source, columns: source.columns.slice(1) }, "milestone_id"), [undefined], "a project without milestones");
    assert.deepEqual(links(source, "priority"), [undefined, undefined]);
});
