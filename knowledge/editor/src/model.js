// Plain helpers over JSON Canvas data. No React, no network.

export const COLORS = { 1: "#fb464c", 2: "#e9973f", 3: "#e0de71", 4: "#44cf6e", 5: "#53dfdd", 6: "#a882ff" };
export const RECORD = "x-odoo";
export const ZONE = "x-odoo-zone";
export const PREVIEW = "x-preview";
export const LOCK = "x-lock";
// What JSON Canvas has no word for. Other apps keep both and draw a plain card or arrow.
// A card: { shape: "ellipse" | "diamond" | "text" | "point" | "pen", border: color, center: true, author: name,
//   size: how large its text is, for a card that grows with it,
//   line: [x, y, x, y…] drawn by hand in a box of [width, height], width: how thick }
// An arrow: { path: "elbow" | "straight", offset: how far an elbow goes around, dashed: true, width: number,
//   start, end: where it touches the side of each card, from 0 to 1 }
export const LOOK = "x-look";
// On the plan of a project (plan.js), never in a file. HOME is where a card is kept: the number of a
// canvas, "tasks" for what Odoo lists, nothing on the plan itself. FRAME is on the frame around one of
// these: { part: its HOME, canvas: its number, name, closed }.
export const HOME = Symbol("home");
export const FRAME = Symbol("frame");
export const TASKS = "tasks";
/** On a column of the block of tasks: { key, value, title, count, more }. */
export const COLUMN = Symbol("column");
/** What the plan draws around cards, or from Odoo: nobody deletes it, colors it or copies it. */
export const isFixed = (node) => Boolean(node[FRAME]) || node[HOME] === TASKS;

/** The look of a card or an arrow with these values changed; undefined takes one away. */
export function dress(one, values) {
    const look = Object.fromEntries(Object.entries({ ...one[LOOK], ...values }).filter(([, value]) => value !== undefined));
    return Object.keys(look).length ? look : undefined;
}

/** The size and the text of a card with `size` for its letters: both grow alike. */
export const resized = (node, size) => {
    const by = size / node[LOOK].size;
    return { [LOOK]: { ...node[LOOK], size }, size: [Math.round(node.width * by), Math.round(node.height * by)] };
};

export const colorOf = (value) => COLORS[value] || (/^#[0-9a-f]{3,8}$/i.test(value || "") ? value : null);
/** Black or white, whichever reads best on a color given in full. */
export function inkOn(color) {
    const hex = /^#[0-9a-f]{3,4}$/i.test(color) ? color.replace(/[0-9a-f]/gi, "$&$&") : color;
    const [r, g, b] = [1, 3, 5].map((at) => parseInt(hex.slice(at, at + 2), 16));
    return r * 0.299 + g * 0.587 + b * 0.114 > 140 ? "#1e1e1e" : "#ffffff";
}
/** One key a person, so that two people who react at once both count. */
const REACT = "x-react:";
export const EMOJIS = ["👍", "❤️", "🎉", "⭐", "🔥", "❓", "👎", "✅"];
/** Map each emoji on a card to the names of those who put it there. */
export function reactions(node) {
    const given = new Map();
    for (const [key, chosen] of Object.entries(node)) {
        if (key.startsWith(REACT) && Array.isArray(chosen)) {
            const name = key.slice(REACT.length).replace(/^\d+ /, "");
            chosen.filter((emoji) => EMOJIS.includes(emoji)).forEach((emoji) => given.set(emoji, [...(given.get(emoji) || []), name]));
        }
    }
    return [...given];
}
/** Where the card has the emojis of a person: `x-react:5 Anna`. The number says who, also under another name. */
const keyOf = (node, { id, name }) => Object.keys(node).find((key) => key.startsWith(`${REACT}${id} `)) || `${REACT}${id} ${name}`;
export const gave = (node, user, emoji) => Boolean(node[keyOf(node, user)]?.includes(emoji));
/** What changes on a card when somebody gives an emoji, or takes it back. */
export function react(node, user, emoji) {
    const key = keyOf(node, user);
    const now = gave(node, user, emoji) ? node[key].filter((one) => one !== emoji) : [...(node[key] || []), emoji];
    return { [key]: now.length ? now : undefined };
}
const unvoted = (node) => Object.fromEntries(Object.entries(node).filter(([key]) => !key.startsWith(REACT)));

export const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(8)), (b) => b.toString(16).padStart(2, "0")).join("");
/** A name no other image has, in letters every file system and address takes. */
export function imageName({ name = "", type }) {
    const suffix = { "image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp" }[type];
    const stem = name.normalize("NFC").replace(/\.[^.]*$/, "").replace(/[^\p{L}\p{N}_-]+/gu, "-").replace(/^-+|-+$/g, "").slice(0, 60).replace(/\p{Cs}$/u, "");
    return suffix && `${stem || "image"}-${newId()}.${suffix}`;
}
/** Why an image is refused, for the person who gave it. */
export function whyRefused(error, { name }, t) {
    const words = { size: t("“%s” is larger than 20 MB.", name), type: t("“%s” is not a PNG, JPEG, GIF or WebP image.", name) }[error.message];
    return words ? new Error(words) : error;
}
export const recordKey = (ref) => `${ref.model},${ref.id}`;
export const isRecord = (node) => Boolean(node?.[RECORD]?.model && node[RECORD].id);
/** The link of a record card in its text, for apps without Odoo: [link, name, address]. */
function linkOf({ text = "", [RECORD]: { model, id } }) {
    const links = [...text.matchAll(/\[([^[\]]*)\]\(([^\s()]*)\)/g)];
    // Odoo writes "m-" before the name of a model that has no dot.
    const ends = [`/${model}/${id}`, `/m-${model}/${id}`];
    return links.find(([, name, address]) => name === `#${id}` || ends.some((end) => address.split(/[?#]/)[0].endsWith(end)));
}
/** What somebody wrote on a record card, around its link. */
export const besideLink = (node) => (node.text || "").replace(linkOf(node)?.[0] ?? "", "").trim();
/**
 * The text of a record card with another name in its link, and nothing else
 * changed. That name is in the file, for everyone who opens the canvas.
 */
export function named(node, { label, url } = {}) {
    const old = linkOf(node);
    const link = `[${(label ?? `#${node[RECORD].id}`).replace(/[[\]]/g, "")}](${url ?? old?.[2] ?? ""})`;
    return old ? node.text.replace(old[0], () => link) : [link, node.text].filter(Boolean).join("\n");
}
/** What a zone can change on a task, and the name of it on a card from Odoo. */
export const LINKS = { stage_id: "stage", milestone_id: "milestone" };
/** What Odoo has there: the number of a stage or of a milestone, or false. */
export const valueOf = (record, field) => record?.[LINKS[field]]?.id ?? false;
export const linkedTo = (zone, { field, value }) => zone?.field === field && zone.value === value;
export const isZone = (node) => node?.type === "group" && Boolean(node[ZONE]?.model && node[ZONE].field);

export const center = (node) => ({ x: node.x + node.width / 2, y: node.y + node.height / 2 });

export function contains(group, node) {
    if (group[FRAME]) {
        return node[HOME] === group[FRAME].part;
    }
    if (group[HOME] !== undefined && group[HOME] !== node[HOME]) {
        // Two canvases may lie one over the other on a plan.
        return false;
    }
    const point = center(node);
    return point.x >= group.x && point.x <= group.x + group.width && point.y >= group.y && point.y <= group.y + group.height;
}

/** The zones of a model, smallest first: the smallest one a card sits in wins. */
export function zonesOf(nodes, model) {
    return nodes.filter((n) => isZone(n) && n[ZONE].model === model).sort((a, b) => a.width * a.height - b.width * b.height);
}

/** One zone per field, because a stage zone and a milestone zone may overlap. */
export function zonesUnder(nodes, card) {
    const found = new Map();
    for (const zone of zonesOf(nodes, card[RECORD].model)) {
        if (!found.has(zone[ZONE].field) && zone[HOME] === card[HOME] && contains(zone, card)) {
            found.set(zone[ZONE].field, zone);
        }
    }
    return [...found.values()];
}

/**
 * The zone a card goes to for this value, or the part of it that is also in the
 * zones it stays in: a card that changes stage keeps its milestone. The live
 * service does the same (`home` in canvas_doc.py).
 */
export function homeOf(nodes, card, link, others = zonesUnder(nodes, card).filter((zone) => zone[ZONE].field !== link.field)) {
    const targets = zonesOf(nodes, card[RECORD].model).filter((zone) => zone[HOME] === card[HOME] && linkedTo(zone[ZONE], link));
    for (const zone of targets) {
        const all = [zone, ...others];
        const [x, y] = ["x", "y"].map((side) => Math.max(...all.map((one) => one[side])));
        const [width, height] = [Math.min(...all.map((one) => one.x + one.width)) - x, Math.min(...all.map((one) => one.y + one.height)) - y];
        if (width >= card.width && height >= card.height) {
            return { x, y, width, height };
        }
    }
    return targets[0];
}

export const insideGroup = (nodes, group) =>
    nodes.filter(
        (n) =>
            n.id !== group.id &&
            contains(group, n) &&
            (n.type !== "group" || n.width * n.height < group.width * group.height)
    );
/** What goes along when a group is moved: a locked zone stays, with what it holds. */
export function carried(nodes, group) {
    const inside = insideGroup(nodes, group);
    const stays = new Set(inside.filter((n) => n[LOCK] && n[HOME] === group[HOME]).flatMap((n) => (n.type === "group" ? [n, ...insideGroup(nodes, n)] : [n])));
    return inside.filter((n) => !stays.has(n));
}

/** What a picture of the chosen cards shows: those in a chosen zone too, and the arrows between them. */
export function pictured(nodes, edges, chosen) {
    const all = chosen.flatMap((node) => (node.type === "group" ? [node, ...insideGroup(nodes, node)] : [node]));
    const cards = new Set(all.map(({ id }) => id));
    return { nodes: cards, edges: new Set(edges.filter((edge) => cards.has(edge.fromNode) && cards.has(edge.toNode)).map(({ id }) => id)) };
}

/** The chosen cards as a JSON Canvas of their own, with what a picture of them shows. */
export function pack(nodes, edges, chosen) {
    const { nodes: cards, edges: arrows } = pictured(nodes, edges, chosen);
    const plain = ({ ord, ...rest }) => rest;
    return { nodes: nodes.filter(({ id }) => cards.has(id)).map(plain), edges: edges.filter(({ id }) => arrows.has(id)).map(plain) };
}

/**
 * The same to make a copy on this page. A canvas on a plan and the block of its tasks are there
 * once: a group around one leaves it, with all it holds. A rectangle drawn inside one chooses it
 * with some of its cards: these alone are copied.
 */
export function packFree(nodes, edges, chosen) {
    const own = chosen.filter((node) => !node[FRAME]);
    const { nodes: cards } = pictured(nodes, edges, own);
    const once = new Set(nodes.filter((node) => node[FRAME] && cards.has(node.id)).map((node) => node[FRAME].part));
    const free = (node) => !node[FRAME] && !node[COLUMN] && !once.has(node[HOME]);
    return pack(nodes.filter(free), edges, own);
}

/**
 * Copies to add, moved by `dx` and `dy`. A stage or a milestone has one zone on a
 * canvas: the copy of a zone keeps its link only where there is none. Nobody
 * voted for a copy yet.
 */
export function copies({ nodes = [], edges = [] }, dx, dy, taken = () => true) {
    const ids = new Map(nodes.map(({ id }) => [id, newId()]));
    return {
        nodes: nodes.map(({ [ZONE]: zone, ...node }) => {
            const copy = { ...unvoted(node), id: ids.get(node.id), x: node.x + dx, y: node.y + dy };
            return zone && !taken(zone, copy) ? { ...copy, [ZONE]: zone } : copy;
        }),
        edges: edges
            .filter((edge) => ids.has(edge.fromNode) && ids.has(edge.toNode))
            .map((edge) => ({ ...edge, id: newId(), fromNode: ids.get(edge.fromNode), toNode: ids.get(edge.toNode) })),
    };
}

/** Free ends of arrows that go: nothing shows once their arrow is deleted. */
export function loosePoints(nodes, edges, gone) {
    const kept = new Set(edges.filter(({ id }) => !gone.has(id)).flatMap((edge) => [edge.fromNode, edge.toNode]));
    return nodes.filter((node) => node[LOOK]?.shape === "point" && !kept.has(node.id)).map(({ id }) => id);
}

export function freeSlot(nodes, zone, card, gap = 20) {
    const others = nodes.filter((n) => n.id !== card.id && n.type !== "group");
    for (let y = zone.y + gap; y + card.height <= zone.y + zone.height; y += 20) {
        let x = zone.x + gap;
        while (x + card.width <= zone.x + zone.width) {
            const blocker = others.find(
                (o) => x < o.x + o.width && o.x < x + card.width && y < o.y + o.height && o.y < y + card.height
            );
            if (!blocker) {
                return [Math.round(x), Math.round(y)];
            }
            x = blocker.x + blocker.width + gap;
        }
    }
    return [Math.round(zone.x + gap), Math.round(Math.max(zone.y + zone.height - card.height - gap, zone.y))];
}

const OPPOSITE = { x: ["right", "left"], y: ["bottom", "top"] };

/** Sides are optional in JSON Canvas; pick the ones that face each other. */
export function edgeSides(edge, from, to) {
    if (edge.fromSide && edge.toSide) {
        return [edge.fromSide, edge.toSide];
    }
    const a = center(from);
    const b = center(to);
    const axis = Math.abs(b.x - a.x) > Math.abs(b.y - a.y) ? "x" : "y";
    const facing = b[axis] >= a[axis] ? OPPOSITE[axis] : [...OPPOSITE[axis]].reverse();
    return [edge.fromSide || facing[0], edge.toSide || facing[1]];
}

/** How far from the middle of a side an arrow touches it. */
export function touch({ width, height }, side, at) {
    const away = at >= 0 && at <= 1 ? at - 0.5 : 0;
    return side === "left" || side === "right" ? [0, away * height] : [away * width, 0];
}

/** The half of a curve next to its arrowhead, and the middle of that half. */
export function headHalf(path, atStart) {
    const n = path.match(/-?\d+(?:\.\d+)?(?:e-?\d+)?/g).map(Number);
    const points = [0, 2, 4, 6].map((i) => [n[i], n[i + 1]]);
    const [a, b, c, end] = atStart ? points.reverse() : points;
    const mid = (p, q) => [(p[0] + q[0]) / 2, (p[1] + q[1]) / 2];
    const near = mid(c, end);
    const far = mid(mid(a, b), mid(b, c));
    const inner = mid(mid(b, c), near);
    const start = mid(far, inner);
    const label = [0, 1].map((i) => (start[i] + 3 * inner[i] + 3 * near[i] + end[i]) / 8);
    return [`M${start} C${inner} ${near} ${end}`, ...label];
}

/** The address, when a pasted text is nothing but a link. */
export const onlyLink = (text) => (/^https?:\/\/[^\s/]+\S*$/i.test(text) ? text : null);

/** Room for a pasted text; longer ones get a wider card. */
export function textSize(text) {
    const width = text.length > 400 ? 440 : 280;
    const perLine = (width - 24) / 7;
    const lines = text.split("\n").reduce((sum, line) => sum + Math.max(1, Math.ceil(line.length / perLine)), 0);
    return [width, Math.min(900, Math.max(60, lines * 20 + 24))];
}

/** Smallest single replacement that turns `before` into `after`. */
export function textChange(before, after) {
    let start = 0;
    const shortest = Math.min(before.length, after.length);
    while (start < shortest && before[start] === after[start]) {
        start++;
    }
    let end = 0;
    while (end < shortest - start && before[before.length - 1 - end] === after[after.length - 1 - end]) {
        end++;
    }
    // Never cut an emoji in half: the shared text stores whole characters.
    const isLow = (code) => code >= 0xdc00 && code <= 0xdfff;
    if (start > 0 && (isLow(before.charCodeAt(start)) || isLow(after.charCodeAt(start)))) {
        start--;
    }
    if (end > 0 && isLow(before.charCodeAt(before.length - end))) {
        end--;
    }
    const change = { at: start, remove: before.length - end - start, insert: after.slice(start, after.length - end) };
    // "wine " typed before "water" also reads as "ine w" typed after its "w".
    // Take the whole word: someone deleting "water" now would leave "ine w".
    while (!change.remove && change.at && /[^\s\ud800-\udfff]/.test(before[change.at - 1]) && change.insert.endsWith(before[change.at - 1])) {
        change.at--;
        change.insert = before[change.at] + change.insert.slice(0, -1);
    }
    return change;
}

const LIST = /^(\s*)([-*+]|\d+\.)(\s+)(\[[ xX]\]\s+)?/;

/** What Enter writes at the end of a line of a list: the next item, or nothing when this one is empty. */
export function nextItem(before) {
    const line = before.slice(before.lastIndexOf("\n") + 1);
    const [mark, indent, bullet, space, box] = line.match(LIST) || [];
    if (!mark) {
        return null;
    }
    const next = /\d/.test(bullet) ? `${parseInt(bullet) + 1}.` : bullet;
    return line === mark ? { remove: mark.length, insert: "" } : { remove: 0, insert: `\n${indent}${next}${space}${box ? "[ ] " : ""}` };
}
