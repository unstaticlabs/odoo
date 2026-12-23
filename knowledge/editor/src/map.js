// The "Canvas" view of projects and tasks: where each thing goes, and how much of
// it shows. No React, no network. A zone is a project (or all tasks), its columns
// are the values of one field, and the sizes come from the counts alone, so that
// nothing moves when the cards arrive.
import { newId } from "./model.js";

export const CARD = [260, 90];
export const BOARD = [260, 56];
const GAP = 10;
const PAD = 20;
export const HEAD = 90;
export const COLUMN_HEAD = 50;
const COLUMN = CARD[0] + 2 * GAP;
const ROW = CARD[1] + GAP;
const SPACE = 60;
/** Wide enough for a title to read when the whole zone is small on the screen. */
const NARROWEST = 2 * COLUMN + 2 * PAD;
const SHORTEST = 360;

/** Below these zooms, columns, then cards, are too small to read. */
export const NEAR = 0.4;
export const MIDDLE = 0.18;
export const level = (zoom) => (zoom >= NEAR ? "near" : zoom >= MIDDLE ? "middle" : "far");

/** A long column goes on in the next one, so that a zone stays about as wide as high. */
export const rowsFor = (count) => (count <= 20 ? Math.max(1, count) : Math.max(20, Math.ceil(Math.sqrt(count * 4))));
function columnSize(count) {
    const rows = rowsFor(count);
    return { rows, width: Math.max(1, Math.ceil(count / rows)) * COLUMN, height: COLUMN_HEAD + rows * ROW + GAP };
}

function zoneLayout(zone) {
    const head = zone.title ? HEAD : 0;
    const pad = zone.title ? PAD : 0;
    const columns = zone.columns.map((column) => ({ ...column, ...columnSize(column.count) }));
    const row = columns.reduce((sum, column) => sum + column.width + GAP, -GAP);
    const width = Math.max(zone.title ? NARROWEST : COLUMN, row + 2 * pad);
    const perLine = Math.max(1, Math.floor((width - 2 * pad + GAP) / (BOARD[0] + GAP)));
    const boards = zone.boards.map((board, at) => ({
        ...board,
        x: pad + (at % perLine) * (BOARD[0] + GAP),
        y: head + Math.floor(at / perLine) * (BOARD[1] + GAP),
        width: BOARD[0],
        height: BOARD[1],
    }));
    const below = head + Math.ceil(boards.length / perLine) * (BOARD[1] + GAP);
    let x = pad;
    for (const column of columns) {
        [column.x, column.y] = [x, below];
        x += column.width + GAP;
    }
    const height = Math.max(zone.title ? SHORTEST : 0, below + Math.max(COLUMN_HEAD + ROW + GAP, ...columns.map((column) => column.height)) + pad);
    return { ...zone, width, height, columns, boards };
}

/** Zones in rows, in their order, for a map about as wide as a screen. */
export function layout(zones) {
    const sized = zones.map(zoneLayout);
    const area = sized.reduce((sum, zone) => sum + (zone.width + SPACE) * (zone.height + SPACE), 0);
    const line = Math.max(0, ...sized.map((zone) => zone.width), Math.sqrt(area * 1.6));
    let [x, y, tallest] = [0, 0, 0];
    const placed = sized.map((zone) => {
        if (x && x + zone.width > line) {
            [x, y, tallest] = [0, y + tallest + SPACE, 0];
        }
        const at = { x, y };
        x += zone.width + SPACE;
        tallest = Math.max(tallest, zone.height);
        const move = (thing) => ({ ...thing, x: thing.x + at.x, y: thing.y + at.y });
        return { ...zone, ...at, columns: zone.columns.map(move), boards: zone.boards.map(move) };
    });
    return { zones: placed, ...boxOf(placed) };
}

export function boxOf(rects) {
    if (!rects.length) {
        return { x: 0, y: 0, width: 0, height: 0 };
    }
    const x = Math.min(...rects.map((rect) => rect.x));
    const y = Math.min(...rects.map((rect) => rect.y));
    return { x, y, width: Math.max(...rects.map((rect) => rect.x + rect.width)) - x, height: Math.max(...rects.map((rect) => rect.y + rect.height)) - y };
}

const strips = (column) => Math.round(column.width / COLUMN);
/** Where the card number `at` of a column goes: past the last one, further down. */
export function slot(column, at) {
    const strip = Math.min(Math.floor(at / column.rows), strips(column) - 1);
    return { x: column.x + GAP + strip * COLUMN, y: column.y + COLUMN_HEAD + (at - strip * column.rows) * ROW };
}
/** The number of the card whose place is under a point, told from the corner of its column. */
export function numberAt(column, { x, y }) {
    const last = strips(column) - 1;
    const strip = Math.max(0, Math.min(Math.floor(x / COLUMN), last));
    const row = Math.max(0, Math.floor((y - COLUMN_HEAD) / ROW));
    return strip * column.rows + (strip < last ? Math.min(row, column.rows - 1) : row);
}

/** Once its cards are read, a zone holds these: the counts came a moment before. */
export const counted = (zones, columns, loaded) =>
    zones.map((zone) => {
        const ids = (column) => columns[`${zone.id}:${column.key}`] || [];
        return loaded.includes(zone.id)
            ? { ...zone, count: new Set(zone.columns.flatMap(ids)).size, columns: zone.columns.map((column) => ({ ...column, count: ids(column).length })) }
            : zone;
    });

const holds = (rect, { x, y }) => x >= rect.x && x <= rect.x + rect.width && y >= rect.y && y <= rect.y + rect.height;

/** The column of this zone where a card let go at this point lands. */
export function columnAt(zone, point) {
    // Below a short column is still that column.
    return zone.columns.find((column) => holds({ ...column, height: zone.y + zone.height - column.y }, point));
}

export const overlaps = (a, b) => a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;

/** The part of the map a viewport of this size shows. */
export const shown = ({ x, y, zoom }, { width, height }) => ({ x: -x / zoom, y: -y / zoom, width: width / zoom, height: height / zoom });

/**
 * The zone and the column a person is in: the one under the middle of the screen,
 * once it takes much of it, and is not only one among all those in view.
 */
export function whereAmI(map, view, size) {
    const seen = shown(view, size);
    const middle = { x: seen.x + seen.width / 2, y: seen.y + seen.height / 2 };
    const fills = (rect, part) => rect.width >= seen.width * part || rect.height >= seen.height * part;
    const all = holds(seen, map) && holds(seen, { x: map.x + map.width, y: map.y + map.height });
    const centred = (rect) => Math.abs(rect.x + rect.width / 2 - middle.x) < seen.width / 20 && Math.abs(rect.y + rect.height / 2 - middle.y) < seen.height / 20;
    const zone = map.zones.length === 1 ? map.zones[0] : map.zones.find((one) => holds(one, middle) && fills(one, 0.4) && (!all || centred(one)));
    const column = zone?.columns.find((one) => holds(one, middle) && one.width >= seen.width * 0.55);
    return { zone, column };
}

/** Thousands of projects still fit on a screen. */
export const FURTHEST = 0.005;
const ROOM = 24;
/** Below the path and the buttons at the top, above the zoom buttons. */
const BOTTOM = 64;
/** On a narrow screen the buttons sit under the path (styles.css). */
const top = (size) => (size.width < 640 ? 112 : 64);

/**
 * The viewport that shows a rectangle, no closer than `most` and no further than
 * `least`: what does not fit then starts at its top left corner.
 */
export function frame(rect, size, { least = FURTHEST, most = 1 } = {}) {
    const room = { width: Math.max(1, size.width - 2 * ROOM), height: Math.max(1, size.height - top(size) - BOTTOM) };
    const zoom = Math.min(most, Math.max(least, Math.min(room.width / rect.width, room.height / rect.height)));
    const place = (start, length, space, before) => (length * zoom > space ? before - start * zoom : before + (space - length * zoom) / 2 - start * zoom);
    return { zoom, x: place(rect.x, rect.width, room.width, ROOM), y: place(rect.y, rect.height, room.height, top(size)) };
}

/** The first view: all of the map, unless its titles would then be unreadable. */
export const firstView = (map, size) => frame(map, size, { least: size.width < 700 ? 0.25 : 0.12 });
/** The upper part of a tall zone or column, rather than all of it too small to read. */
const upper = (rect, ratio) => ({ ...rect, height: Math.min(rect.height, rect.width * ratio) });
/** A zone at least near enough for its columns; a column, for its cards. */
export const zoneView = (zone, size) => frame(upper(zone, Math.max(0.6, size.height / size.width)), size, { least: MIDDLE });
export const columnView = (column, size) => frame(upper(column, 1.5), size, { least: NEAR + 0.05 });

/** A card at the place number `at` of its column, or after the last one. */
const insert = (ids, id, at) => [...ids.slice(0, at), id, ...ids.slice(at)];
/** The columns Odoo gives, with the cards just moved, as [id, column], where they are in those on the screen. */
export const putBack = (columns, before, cards) =>
    cards.reduce((now, [id, key]) => {
        const at = before[key]?.indexOf(id) ?? -1;
        return at >= 0 && now[key]?.includes(id) ? { ...now, [key]: insert(now[key].filter((one) => one !== id), id, at) } : now;
    }, columns);

/** The cards, with the date of the last change of those that Odoo just changed. */
export const dated = (cards, changed) =>
    changed.reduce((now, { id, since }) => (since > now[id]?.since ? { ...now, [id]: { ...now[id], since } } : now), cards);

/** What a card let go in another column asks of Odoo, for outbox.js. A task leaves only the assignee of the column it was in. */
export function asks(card, field, from, to) {
    const choice = { id: card.id, name: card.name, since: card.since, field, label: to.title };
    if (field !== "user_ids") {
        return [{ ...choice, seen: from.value, value: to.value }];
    }
    return [[to, true], [from, false]].filter(([{ value }]) => value).map(([{ value: id, title: name }, value]) => (
        { ...choice, user: { id, name }, seen: card.users.some((user) => user.id === id), value }
    ));
}

/**
 * The counts and the cards after one card went from a column of a zone to another,
 * let go at a point of it.
 */
export function moved({ zones, columns }, zoneId, id, from, to, point) {
    const [left, reached] = [`${zoneId}:${from}`, `${zoneId}:${to}`];
    const there = columns[reached] || [];
    const added = there.includes(id) ? 0 : 1;
    const at = numberAt(columnSize(there.length + added), point);
    return {
        columns: { ...columns, [left]: (columns[left] || []).filter((one) => one !== id), [reached]: added ? insert(there, id, at) : there },
        zones: zones.map((zone) =>
            zone.id === zoneId
                ? { ...zone, columns: zone.columns.map((column) => ({ ...column, count: column.count + (column.key === to ? added : 0) - (column.key === from ? 1 : 0) })) }
                : zone
        ),
    };
}

/**
 * A JSON Canvas of what a zone shows: a zone a column, linked to its stage or its
 * milestone as the zones of a shared canvas are, and its tasks in it. Everyone on the canvas
 * reads the file: a task has there the label they may all see, not its name, and
 * Odoo offers this only for columns whose titles they may all see (`can_create`).
 */
export function board(zone, columns, cards, groupBy, url) {
    const [read] = counted([zone], columns, [zone.id]);
    const placed = layout([{ ...read, title: false, boards: [] }]).zones[0];
    const nodes = [];
    for (const column of placed.columns) {
        // In a project with milestones, the tasks without one have a zone too.
        const linked = column.value ? ["stage_id", "milestone_id"].includes(groupBy) : groupBy === "milestone_id" && placed.columns.some(({ value }) => value);
        nodes.push({
            id: newId(), type: "group", label: column.title, x: column.x, y: column.y, width: column.width, height: column.height,
            ...(linked && { "x-odoo-zone": { model: "project.task", field: groupBy, value: column.value } }),
        });
        (columns[`${zone.id}:${column.key}`] || []).forEach((id, at) => {
            const card = cards[id];
            if (card) {
                nodes.push({
                    id: newId(), type: "text", text: `[${card.label.replace(/[[\]]/g, "")}](${url(id)})`,
                    ...slot(column, at), width: CARD[0], height: CARD[1], "x-odoo": { model: "project.task", id },
                });
            }
        });
    }
    return { nodes };
}
