// Where cards go when they are lined up, tidied, drawn or put next to another.
// Plain geometry: no React, no network.

import { LOCK, carried, center, contains, insideGroup, isRecord, zonesUnder } from "./model.js";

export function bounds(nodes) {
    const [x, y] = [Math.min(...nodes.map((n) => n.x)), Math.min(...nodes.map((n) => n.y))];
    return { x, y, width: Math.max(...nodes.map((n) => n.x + n.width)) - x, height: Math.max(...nodes.map((n) => n.y + n.height)) - y };
}

/** Without the chosen cards that lie in a chosen zone: they follow it. */
export function leaders(nodes, chosen) {
    const following = new Set(chosen.filter((n) => n.type === "group").flatMap((group) => carried(nodes, group).map(({ id }) => id)));
    return chosen.filter(({ id }) => !following.has(id));
}

/**
 * A row starts with the highest card left, and takes those that begin before its middle.
 * A card that covers one of them goes below: it was in the same column.
 */
function rows(nodes) {
    const found = [];
    const under = (node, other) => Math.abs(center(node).x - center(other).x) < Math.max(node.width, other.width) / 2;
    for (const node of [...nodes].sort((a, b) => a.y - b.y)) {
        const row = found.at(-1);
        row && node.y < row[0].y + row[0].height / 2 && !row.some((other) => under(node, other)) ? row.push(node) : found.push([node]);
    }
    return found.map((row) => row.sort((a, b) => a.x - b.x));
}

const near = (a, b, by) => a.x < b.x + b.width + by && b.x < a.x + a.width + by && a.y < b.y + b.height + by && b.y < a.y + a.height + by;

/** Rows from a corner, no wider than `room`, clear of what is `fixed`: [id, [x, y]]. */
function inRows(nodes, { x: left, y }, room = Infinity, fixed = []) {
    const places = [];
    for (const row of rows(nodes)) {
        let [x, tallest] = [left, 0];
        for (const node of row) {
            for (;;) {
                // A card wider than the room is alone, and goes out as much on both sides.
                const at = { ...node, y, x: x === left ? x + Math.min(0, (room - node.width) / 2) : x };
                const taken = fixed.find((one) => near(at, one, GAP / 2));
                if ((x > left && x + node.width > left + room) || (taken && node.width > room)) {
                    [x, y, tallest] = [left, y + tallest + GAP, 0];
                } else if (taken) {
                    x = taken.x + taken.width + GAP;
                } else {
                    places.push([node.id, [at.x, y]]);
                    x = at.x + node.width + GAP;
                    tallest = Math.max(tallest, node.height);
                    break;
                }
            }
        }
        y += tallest + GAP;
    }
    return places;
}

function spread(nodes, at, size, box) {
    const sorted = [...nodes].sort((a, b) => a[at] - b[at]);
    const gap = (box[size] - sorted.reduce((sum, node) => sum + node[size], 0)) / (sorted.length - 1);
    let next = box[at];
    return sorted.map((node) => {
        const place = next;
        next += node[size] + gap;
        return [node, place];
    });
}

const WAYS = {
    left: (nodes, box) => nodes.map((n) => [n.id, [box.x, n.y]]),
    center: (nodes, box) => nodes.map((n) => [n.id, [box.x + (box.width - n.width) / 2, n.y]]),
    right: (nodes, box) => nodes.map((n) => [n.id, [box.x + box.width - n.width, n.y]]),
    top: (nodes, box) => nodes.map((n) => [n.id, [n.x, box.y]]),
    middle: (nodes, box) => nodes.map((n) => [n.id, [n.x, box.y + (box.height - n.height) / 2]]),
    bottom: (nodes, box) => nodes.map((n) => [n.id, [n.x, box.y + box.height - n.height]]),
    across: (nodes, box) => spread(nodes, "x", "width", box).map(([n, x]) => [n.id, [x, n.y]]),
    down: (nodes, box) => spread(nodes, "y", "height", box).map(([n, y]) => [n.id, [n.x, y]]),
    tidy: (nodes, box) => inRows(nodes, box),
};
export const GAP = 20;
export const ways = Object.keys(WAYS);

/** These places, with what the zones among them hold: { id: [x, y] }. */
function together(nodes, moved, found) {
    const places = {};
    for (const [id, [x, y]] of found) {
        const node = moved.find((one) => one.id === id);
        places[id] = [x, y];
        for (const inside of node.type === "group" ? carried(nodes, node) : []) {
            places[inside.id] = [inside.x + x - node.x, inside.y + y - node.y];
        }
    }
    return places;
}

/** Where everything goes, zones with what they hold. */
export function arrange(how, nodes, chosen) {
    const moved = leaders(nodes, chosen);
    return together(nodes, moved, WAYS[how](moved, bounds(moved)));
}

/** Whether each record stays in the zones it is in: another one means another stage. */
export function sameZones(nodes, places, sizes = {}) {
    const after = nodes.map((node) => {
        const [[x, y], [width, height]] = [places[node.id] || [node.x, node.y], sizes[node.id] || [node.width, node.height]];
        return { ...node, x, y, width, height };
    });
    const zones = (all, card) => zonesUnder(all, card).map(({ id }) => id).join();
    return nodes.every((node, index) => !isRecord(node) || zones(nodes, node) === zones(after, after[index]));
}

/**
 * What a zone holds goes in rows as wide as the zone, clear of its locked cards.
 * The zone only gets longer. When something is in the way, all that lies below
 * goes down by as much, and the zones around get longer too. Null when that would
 * put a card in another zone, or change a locked one.
 */
export function tidied(nodes, zone) {
    const moved = leaders(nodes, carried(nodes, zone));
    const bottom = zone.y + zone.height;
    const around = nodes.filter((node) => node.type === "group" && insideGroup(nodes, node).includes(zone));
    const inside = new Set([zone, ...around, ...moved, ...moved.flatMap((node) => (node.type === "group" ? carried(nodes, node) : []))]);
    const others = nodes.filter((node) => !inside.has(node));
    const fixed = others.filter((node) => (node.type !== "group" || contains(zone, node)) && near(node, zone, 0));
    const found = inRows(moved, { x: zone.x + GAP / 2, y: zone.y + GAP / 2 }, zone.width - GAP, fixed);
    const more = Math.max(0, ...found.map(([id, [, y]]) => y + moved.find((node) => node.id === id).height + GAP / 2 - bottom));

    const held = new Set(others.flatMap((node) => (node.type === "group" ? insideGroup(others, node) : [])));
    const below = others.filter((node) => !held.has(node) && node.y >= bottom - GAP);
    // The title of a zone is above it.
    const grown = { x: zone.x, y: bottom, width: zone.width, height: more };
    const blocked = more > 0 && (below.some((node) => near(node, grown, 2 * GAP)) || around.some((node) => node.y + node.height < bottom + more));
    const pushed = blocked ? new Set(below.flatMap((node) => (node.type === "group" ? [node, ...insideGroup(others, node)] : [node]))) : [];

    const places = together(nodes, moved, found);
    pushed.forEach(({ id, x, y }) => (places[id] = [x, y + more]));
    const longer = blocked ? [zone, ...around] : [zone];
    const sizes = Object.fromEntries(longer.map(({ id, width, height }) => [id, [width, height + more]]));
    return [...pushed, ...(more > 0 ? longer : [])].some((node) => node[LOCK]) || !sameZones(nodes, places, sizes) ? null : { places, sizes };
}

/**
 * How far to push a box so that it lines up with another one within `reach`, and
 * the lines that show why.
 */
export function snap(box, others, reach) {
    const pull = (at, size) => {
        const own = [box[at], box[at] + box[size] / 2, box[at] + box[size]];
        let best = { away: reach };
        for (const other of others) {
            for (const line of [other[at], other[at] + other[size] / 2, other[at] + other[size]]) {
                for (const edge of own) {
                    if (Math.abs(line - edge) < Math.abs(best.away)) {
                        best = { away: line - edge, line, other };
                    }
                }
            }
        }
        return best.other ? best : { away: 0 };
    };
    const [x, y] = [pull("x", "width"), pull("y", "height")];
    const [left, top] = [box.x + x.away, box.y + y.away];
    const lines = [];
    if (x.other) {
        const ends = [top, top + box.height, x.other.y, x.other.y + x.other.height];
        lines.push([x.line, Math.min(...ends), x.line, Math.max(...ends)]);
    }
    if (y.other) {
        const ends = [left, left + box.width, y.other.x, y.other.x + y.other.width];
        lines.push([Math.min(...ends), y.line, Math.max(...ends), y.line]);
    }
    return { dx: x.away, dy: y.away, lines };
}

const NEXT = { right: [1, 0], left: [-1, 0], bottom: [0, 1], top: [0, -1] };
export const FACING = { right: "left", left: "right", bottom: "top", top: "bottom" };

/** A free place of the same size on one side of a card, further along when it is taken. */
export function beside(nodes, node, side, gap = 80) {
    const [dx, dy] = NEXT[side];
    const { width, height } = node;
    const [x, y] = [node.x + dx * (width + gap), node.y + dy * (height + gap)];
    const taken = (px, py) => nodes.some((n) => n.type !== "group" && px < n.x + n.width && n.x < px + width && py < n.y + n.height && n.y < py + height);
    for (let step = 0; ; step++) {
        // 0, then one place after, one before, two after…
        const away = Math.ceil(step / 2) * (step % 2 ? 1 : -1);
        const [px, py] = [x + (dy ? away * (width + GAP) : 0), y + (dx ? away * (height + GAP) : 0)];
        if (!taken(px, py) || step > 200) {
            return { x: px, y: py, width, height };
        }
    }
}

/** The fewest points that stay within `reach` of a line drawn by hand. */
export function smooth(points, reach) {
    if (points.length < 3) {
        return points;
    }
    const [[ax, ay], [bx, by]] = [points[0], points.at(-1)];
    const square = (bx - ax) ** 2 + (by - ay) ** 2;
    let [far, at] = [0, 0];
    points.forEach(([x, y], index) => {
        // The nearest point between both ends: a line may go further than its end, and come back.
        const along = square && Math.max(0, Math.min(1, ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / square));
        const away = Math.hypot(x - ax - along * (bx - ax), y - ay - along * (by - ay));
        if (away > far) {
            [far, at] = [away, index];
        }
    });
    return far > reach ? [...smooth(points.slice(0, at + 1), reach).slice(0, -1), ...smooth(points.slice(at), reach)] : [points[0], points.at(-1)];
}

/** A soft line through points: each one bends the curve between the middles of its neighbours. */
export function stroke(points) {
    if (points.length < 2) {
        return points.length ? `M${points[0]} l0.1,0` : "";
    }
    const middles = points.slice(1, -1).map(([x, y], index) => {
        const [nx, ny] = points[index + 2];
        return `Q${x},${y} ${index + 3 === points.length ? [nx, ny] : [(x + nx) / 2, (y + ny) / 2]}`;
    });
    return `M${points[0]} ${middles.join(" ") || `L${points[1]}`}`;
}

/** The zones as one reads a page: a row, then the one below. Zones inside another one are part of it. */
export function readingOrder(nodes) {
    const zones = nodes.filter(({ type }) => type === "group");
    const within = (a, b) => a !== b && a.x >= b.x && a.y >= b.y && a.x + a.width <= b.x + b.width && a.y + a.height <= b.y + b.height;
    const left = zones.filter((zone) => !zones.some((other) => within(zone, other) && !(within(other, zone) && zones.indexOf(other) > zones.indexOf(zone)))).sort((a, b) => a.y - b.y);
    const read = [];
    while (left.length) {
        const middle = left[0].y + left[0].height / 2;
        // The first one is always in its own row, also a zone without a height.
        const below = left.findIndex(({ y }, index) => index > 0 && !(y < middle));
        read.push(...left.splice(0, below < 0 ? left.length : below).sort((a, b) => a.x - b.x));
    }
    return read;
}
