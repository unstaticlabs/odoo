// What changed on cards and arrows, as plain data: { id: { was, now } }, where
// null means "not there". It decides what to do when the server lost its
// history or when somebody deleted what somebody else was changing.

const CONTENT = ["text", "label", "url", "file"];
export const content = (item) => JSON.stringify(CONTENT.map((key) => item?.[key] || null));
const same = (a, b) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

const digest = (text) => ([...text].reduce((sum, letter) => (Math.imul(sum, 31) + letter.codePointAt(0)) | 0, 7) >>> 0).toString(16);

/** Several changes in a row, as one. `seen` is what a card said when it was deleted. */
export function combine(changes, name) {
    const all = new Map();
    for (const change of changes) {
        for (const [id, { was, now }] of Object.entries(change[name])) {
            const first = all.get(id);
            all.set(id, { was: first ? first.was : was, now, seen: now ? undefined : was || first?.seen });
        }
    }
    return all;
}

/**
 * Bring changes to a document that does not know them. Returns the items to
 * write and to delete; what both sides wrote differently is kept twice.
 */
export function carry(changes, theirs) {
    const nodes = new Map(theirs.nodes.map((node) => [node.id, node]));
    const edges = new Map(theirs.edges.map((edge) => [edge.id, edge]));
    const result = { nodes: [], edges: [], gone: [] };
    const renamed = new Map();
    const merge = (current, was, now) => {
        const next = { ...current };
        for (const key of new Set([...Object.keys(was || {}), ...Object.keys(now)])) {
            if (!same(was?.[key], now[key])) {
                next[key] = now[key];
            }
        }
        return next;
    };
    for (const [id, { was, now, seen }] of combine(changes, "nodes")) {
        const current = nodes.get(id);
        if (!now) {
            if (current && [was, seen].some((version) => version && content(version) === content(current))) {
                result.gone.push(id);
                nodes.delete(id);
            }
            continue;
        }
        // Gone from there, it may come back from two people at once: only the
        // one who created it uses its name again, so neither erases the other.
        const own = current || !was ? id : `${id}-${digest(now.text || "")}`;
        own === id || renamed.set(id, own);
        let next = current ? merge(current, was, now) : { ...now, id: own };
        const text = current?.text || "";
        const mine = !same(was?.text, now.text) && now.text;
        if (current && mine && text !== (was?.text || "") && !mine.includes(text)) {
            next = { ...next, text };
            // Named after its text: the same change brought twice adds one note.
            const copy = { ...now, id: `${id}-${digest(mine)}`, x: now.x + 30, y: now.y + now.height + 20 };
            text.includes(mine) || nodes.has(copy.id) || result.nodes.push(copy);
        }
        nodes.set(own, next);
        same(next, current) || result.nodes.push(next);
    }
    for (const [id, { was, now: then }] of combine(changes, "edges")) {
        const current = edges.get(id);
        const end = (node) => (nodes.has(node) ? node : renamed.get(node));
        const now = then && { ...then, fromNode: end(then.fromNode), toNode: end(then.toNode) };
        if (!now) {
            current && result.gone.push(id);
        } else if (nodes.has(now.fromNode) && nodes.has(now.toNode)) {
            const next = current ? merge(current, was, now) : now;
            same(next, current) || result.edges.push(next);
        }
    }
    return result;
}

/** The waiting cards as a canvas file, for someone who may no longer send them. */
export function asCanvas(changes) {
    const [nodes, edges] = ["nodes", "edges"].map((name) =>
        [...combine(changes, name).values()].filter(({ now }) => now).map(({ now: { ord, ...item } }) => item)
    );
    const ids = new Set(nodes.map((node) => node.id));
    return JSON.stringify({ nodes, edges: edges.filter((edge) => ids.has(edge.fromNode) && ids.has(edge.toNode)) }, null, "\t");
}
