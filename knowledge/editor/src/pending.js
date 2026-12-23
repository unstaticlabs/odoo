// What changed on cards and arrows, as plain data: { id: { was, now } }, where
// null means "not there". It decides what to do when the server lost its
// history or when somebody deleted what somebody else was changing. An arrow also
// carries its two cards, `ends`: its label means nothing without them.

/** What a person wrote or put there. An arrow also says which cards it ties. */
export const CONTENT = ["text", "label", "url", "file", "fromNode", "toNode"];
export const content = (item) => JSON.stringify(CONTENT.map((key) => item?.[key] || null));
const same = (a, b) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

const digest = (text) => ([...text].reduce((sum, letter) => (Math.imul(sum, 31) + letter.codePointAt(0)) | 0, 7) >>> 0).toString(16);

/**
 * One list for each tab: what one tab wrote after another did not see it, so
 * two tabs on the same card never count as one change.
 */
export const byTab = (changes) => [...Map.groupBy(changes, ({ tab }) => tab).values()];

/** Several changes of a tab, as one. `seen` is what a card said when it was deleted. */
export function combine(changes, name) {
    const all = new Map();
    for (const change of changes) {
        for (const [id, { was, now, ends, hidden }] of Object.entries(change[name])) {
            const first = all.get(id);
            all.set(id, { was: first ? first.was : was, now, seen: now ? undefined : hidden || was || first?.seen, ...(ends && { ends }) });
        }
    }
    return all;
}

/**
 * Bring changes to a document that does not know them. Returns the items to
 * write and to delete; what both sides wrote differently is kept twice. `left`
 * holds all that these changes leave in place, also what the document has already.
 */
export function carry(changes, theirs) {
    const nodes = new Map(theirs.nodes.map((node) => [node.id, node]));
    const edges = new Map(theirs.edges.map((edge) => [edge.id, edge]));
    const result = { nodes: new Map(), edges: new Map(), gone: new Set() };
    const left = { nodes: new Set(), edges: new Set() };
    const renamed = new Map();
    const place = (id) => [id, renamed.get(id)].find((one) => nodes.has(one));
    const unchanged = (current, { was, seen }) => [was, seen].some((version) => version && content(version) === content(current));
    const put = (name, all, item) => {
        same(item, all.get(item.id)) || result[name].set(item.id, item);
        all.set(item.id, item);
        left[name].add(item.id);
    };
    /** A copy that is there already stays as it is now. */
    const add = (card) => put("nodes", nodes, nodes.get(card.id) || card);
    const drop = (name, all, id) => {
        result.gone.add(id);
        result[name].delete(id);
        left[name].delete(id);
        all.delete(id);
    };
    for (const tab of byTab(changes)) {
        // Named after its text and its tab: the same change brought twice adds one
        // note, and two people never replace what the other wrote.
        const copyOf = (id, text = "") => `${id}-${digest(`${text}${tab[0].tab || ""}`)}`;
        const arrows = combine(tab, "edges");
        for (const [id, change] of arrows) {
            if (!change.now && edges.has(id) && unchanged(edges.get(id), change)) {
                drop("edges", edges, id);
            }
        }
        for (const [id, change] of combine(tab, "nodes")) {
            const { was, now } = change;
            const there = place(id);
            const current = nodes.get(there);
            if (!now) {
                // An arrow this person did not delete keeps its card.
                const held = [...edges.values()].some(({ fromNode, toNode }) => there === fromNode || there === toNode);
                current && !held && unchanged(current, change) && drop("nodes", nodes, there);
                continue;
            }
            if (!current) {
                // Gone from there: only the one who created it uses its name again.
                const own = was ? copyOf(id, now.text) : id;
                own === id || renamed.set(id, own);
                add({ ...now, id: own });
                continue;
            }
            const text = current.text || "";
            const mine = now.text || "";
            let next = { ...merge(current, was, now), id: there };
            if (!same(was?.text, now.text) && text !== (was?.text || "") && !mine.includes(text)) {
                next = { ...next, text };
                const copy = { ...now, id: copyOf(id, mine), x: now.x + 30, y: now.y + now.height + 20 };
                text.includes(mine) || add(copy);
            }
            put("nodes", nodes, next);
        }
        for (const [id, { was, now: then, ends = [] }] of arrows) {
            if (!then) {
                continue;
            }
            for (const card of ends.filter((node) => !place(node.id))) {
                // Deleted there: it comes back with the arrow.
                const back = { ...card, id: copyOf(card.id, card.text) };
                renamed.set(card.id, back.id);
                add(back);
            }
            const current = edges.get(id);
            const now = { ...then, fromNode: place(then.fromNode), toNode: place(then.toNode) };
            if (now.fromNode && now.toNode) {
                put("edges", edges, current ? merge(current, was, now) : now);
            }
        }
    }
    // An arrow left in place keeps its two cards.
    const arrows = [...edges.values()].filter(({ id }) => left.edges.has(id));
    arrows.forEach(({ fromNode, toNode }) => left.nodes.add(fromNode).add(toNode));
    const cards = [...nodes.values()].filter(({ id }) => left.nodes.has(id));
    return { nodes: [...result.nodes.values()], edges: [...result.edges.values()], gone: [...result.gone], left: { nodes: cards, edges: arrows } };
}

/** Put on a card or an arrow what changed between `was` and `now`. */
function merge(current, was, now) {
    const next = { ...current };
    for (const key of new Set([...Object.keys(was || {}), ...Object.keys(now)])) {
        if (!same(was?.[key], now[key])) {
            next[key] = now[key];
        }
    }
    if (next.label !== current.label) {
        next.label = bothNames(current.label, was?.label, now.label);
    }
    return next;
}

/** Two people wrote a name instead of `was`: a zone or an arrow shows both. */
export function bothNames(theirs = "", was = "", mine) {
    if (theirs === was || (mine || "").includes(theirs)) {
        return mine;
    }
    return theirs.includes(mine || "") ? theirs : `${theirs} / ${mine}`;
}

/**
 * The waiting cards and arrows as a canvas file, for someone who may no longer
 * send them. `moved` says where the images are now.
 */
export function asCanvas(changes, moved = new Map(), images = []) {
    // As if these changes came to the canvas these people had in front of them.
    const seen = { nodes: new Map(), edges: new Map() };
    const see = (name, item) => item && !seen[name].has(item.id) && seen[name].set(item.id, item);
    for (const change of changes) {
        for (const name of ["nodes", "edges"]) {
            Object.values(change[name]).forEach(({ was, ends = [] }) => [was, ...ends].forEach((item) => see(item === was ? name : "nodes", item)));
        }
    }
    const { nodes, edges } = carry(changes, { nodes: [...seen.nodes.values()], edges: [...seen.edges.values()] }).left;
    nodes.push(...images.filter((image) => image && !nodes.some(({ file }) => file === image.file)));
    const plain = ({ ord, ...item }) => (moved.has(item.file) ? { ...item, file: moved.get(item.file) } : item);
    return JSON.stringify({ nodes: nodes.map(plain), edges: edges.map(plain) }, null, "\t");
}
