// The plan of a project (plan.js): where each canvas lies, and what lies in it.
// Plain geometry: no React, no network.
import { bounds } from "./arrange.js";
import { CARD, boxOf, layout, slot } from "./map.js";
import { HOME, contains } from "./model.js";

/** Between a frame and what it holds. */
const ROOM = 80;
const LEAST = [600, 400];
const APART = 200;
/** How much wider than high the page is. */
const SCREEN = 1.9;
/** Of a canvas that hides its cards: its name still reads from afar. */
export const CLOSED = { width: 600, height: 240 };
/** How many cards a column of tasks shows at first. The last place is for the button that shows the others. */
const FIRST = 20;

/** The frame around these cards. One larger than them stays as near as it can to `corner`, or it would follow a card moved inside. */
export function around(nodes, corner) {
    const [left, top] = corner || (nodes.length ? [bounds(nodes).x - ROOM, bounds(nodes).y - ROOM] : [0, 0]);
    const held = nodes.length ? bounds(nodes) : { x: left + ROOM, y: top + ROOM, width: 0, height: 0 };
    const side = (start, length, least, near) => {
        const [from, size] = [start - ROOM, length + 2 * ROOM];
        return size >= least ? [Math.floor(from), Math.ceil(size)] : [Math.floor(Math.min(from, Math.max(near, from + size - least))), least];
    };
    const [[x, width], [y, height]] = [side(held.x, held.width, LEAST[0], left), side(held.y, held.height, LEAST[1], top)];
    return { x, y, width, height };
}

/** Each in its turn at the highest place that is free in this width, so that a short one leaves no hole under it. */
function packed(sizes, line) {
    const placed = [];
    for (const { width, height } of sizes) {
        const under = (x) => Math.max(0, ...placed.filter((one) => x < one.x + one.width + APART && one.x < x + width + APART).map((one) => one.y + one.height + APART));
        const places = [0, ...placed.map((one) => one.x + one.width + APART)].filter((x) => !x || x + width <= line).map((x) => ({ x, y: under(x), width, height }));
        placed.push(places.reduce((best, one) => (one.y < best.y || (one.y === best.y && one.x < best.x) ? one : best)));
    }
    return placed;
}

/**
 * Places for frames of these sizes, in their order, below what is there already: those that a
 * screen shows largest. Everybody who has the same sizes finds the same places.
 */
export function below(there, sizes) {
    const taken = boxOf(there);
    const top = there.length ? Math.ceil(taken.y + taken.height) + APART : 0;
    const wide = Math.sqrt(sizes.reduce((sum, { width, height }) => sum + (width + APART) * (height + APART), 0) * SCREEN);
    const ways = [0.7, 0.8, 0.9, 1, 1.1, 1.2, 1.4].map((part) => packed(sizes, wide * part));
    const fits = (places) => Math.max(boxOf(places).width / SCREEN, boxOf(places).height);
    const best = ways.reduce((one, other) => (fits(other) < fits(one) ? other : one));
    return best.map(({ x, y }) => [Math.floor(taken.x) + x, y + top]);
}

const area = ({ width, height }) => width * height;
export const smallest = (boxes) => boxes.sort((a, b) => area(a.frame) - area(b.frame))[0];
/** Whether a frame would take this card. A zone goes in only when it fits whole: it would cover what is around. */
export const takes = (frame, node) =>
    contains(frame, node) &&
    (node.type !== "group" || (node.x >= frame.x && node.y >= frame.y && node.x + node.width <= frame.x + frame.width && node.y + node.height <= frame.y + frame.height));

/** For each of these cards, the one that decides where it goes: the largest zone among them that holds it, or itself. */
export function leading(nodes) {
    const zones = nodes.filter(({ type }) => type === "group").sort((a, b) => area(b) - area(a));
    return new Map(nodes.map((node) => [node, zones.find((zone) => zone !== node && zone[HOME] === node[HOME] && area(zone) > (node.type === "group" ? area(node) : 0) && contains(zone, node)) || node]));
}

/** How many tasks of a column show, and how many do not. */
const cut = (ids, whole) => (whole || ids.length <= FIRST ? [ids, 0] : [ids.slice(0, FIRST - 1), ids.length - FIRST + 1]);

/** The block of tasks with its corner at a point: `columns` as Odoo gives them, `whole` the keys of those that show everything. */
export function block(columns, whole, [left, top]) {
    const shown = columns.map(({ ids, ...column }) => ({ ...column, cut: cut(ids, whole.has(column.key)) }));
    const [zone] = layout([{ title: false, boards: [], columns: shown.map((column) => ({ ...column, total: column.count, count: column.cut[0].length + (column.cut[1] ? 1 : 0) })) }]).zones;
    const [dx, dy] = [left + ROOM, top + ROOM];
    const placed = zone.columns.map(({ cut: [ids, more], total, ...column }) => {
        const at = { ...column, count: total, more, x: column.x + dx, y: column.y + dy };
        return { ...at, cards: ids.map((id, number) => ({ id, ...slot(at, number), width: CARD[0], height: CARD[1] })) };
    });
    const frame = { x: left, y: top, width: Math.max(LEAST[0], zone.width + 2 * ROOM), height: Math.max(LEAST[1], zone.height + 2 * ROOM) };
    return { frame, columns: placed };
}
