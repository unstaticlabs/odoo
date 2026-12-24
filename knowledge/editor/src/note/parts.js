// The parts of a note a person moves as one: a paragraph, a title, an item with
// what is under it, a whole table, callout or code. Each change is plain text,
// and touches no line outside the part, but for an empty one that keeps two parts apart.
import { syntaxTree } from "@codemirror/language";
import { ChangeSet } from "@codemirror/state";

import { blocks } from "./blocks.js";
import { callout } from "./links.js";

const LISTS = new Set(["BulletList", "OrderedList"]);
const ITEM = /^[ \t]*(?:[-*+]|\d{1,9}[.)])(?:[ \t]|$)/;
const TITLE = /^#{1,6}(?:[ \t]|$)/;

function described(state, node, top) {
    const from = state.doc.lineAt(node.from).from;
    return {
        node, name: node.name, from, to: state.doc.lineAt(node.to).to,
        item: node.name === "ListItem",
        indent: /^[ \t]*/.exec(state.doc.lineAt(from).text)[0],
        top: top && described(state, top),
    };
}

/** The part this position is in, or null: an empty line, the properties. */
export function partAt(state, at) {
    const line = state.doc.lineAt(at);
    const { front } = state.field(blocks);
    if (front && line.from <= front.to) return null;
    const covers = (node) => node.from <= line.to && node.to >= line.from;
    const top = syntaxTree(state).topNode.childAfter(line.from);
    if (!top || !covers(top)) return null;
    let node = top, list = top;
    while (list && LISTS.has(list.name)) {
        const item = list.getChildren("ListItem").find(covers);
        if (!item) return node === top ? null : described(state, node, top);
        node = item;
        list = null;
        for (let child = item.firstChild; child; child = child.nextSibling) if (LISTS.has(child.name) && covers(child)) list = child;
    }
    return described(state, node, top);
}

const lineEndBefore = (doc, at) => {
    for (let { number } = doc.lineAt(at); --number > 0;) if (doc.line(number).text.trim()) return doc.line(number).to;
    return null;
};
const lineStartAfter = (doc, at) => {
    for (let { number } = doc.lineAt(at); ++number <= doc.lines;) if (doc.line(number).text.trim()) return doc.line(number).from;
    return null;
};

const listed = (above, below) => ITEM.test(below) && (ITEM.test(above) || /^[ \t]/.test(above));

/** Whether the line `below` would become part of what `above` writes without an empty line between them. */
function sticks(above, below) {
    if (TITLE.test(above) || TITLE.test(below) && !/^[ \t]*</.test(above)) return false;
    return !listed(above, below);
}

const airy = (gap) => gap.split("\n").length > 2;
/** The empty line missing in `gap`, when the lines around it need one. */
const missing = (gap, above, below) => (!airy(gap) && sticks(above, below) ? "\n" : "");
/** The end of a line, and an empty one when the lines need it or when there was one at this place. */
const between = (gap, above, below) => (sticks(above, below) || airy(gap) && !listed(above, below) ? "\n\n" : "\n");

export function removal({ doc }, part) {
    const before = lineEndBefore(doc, part.from), after = lineStartAfter(doc, part.to);
    if (before === null) return [{ from: part.from, to: after ?? part.to }];
    if (after === null) return [{ from: before, to: part.to }];
    const [above, below] = [doc.sliceString(before, part.from), doc.sliceString(part.to, after)];
    const kept = above.length >= below.length ? above : below;
    const insert = missing(kept, doc.lineAt(before).text, doc.lineAt(after).text);
    return [above.length >= below.length ? { from: part.from, to: after, insert } : { from: before, to: part.to, insert }];
}

/** Write `text` before or after the lines of `target`. `at` is where it starts in the insert. */
function insertion(doc, target, after, text) {
    const first = text.split("\n", 1)[0], last = text.slice(text.lastIndexOf("\n") + 1);
    if (after) {
        const next = lineStartAfter(doc, target.to);
        const gap = next === null ? "" : doc.sliceString(target.to, next);
        const start = between(gap, doc.lineAt(target.to).text, first);
        const end = next === null ? "" : missing(gap, last, doc.lineAt(next).text);
        return { from: target.to, insert: start + text + end, at: start.length };
    }
    const previous = lineEndBefore(doc, target.from);
    const gap = previous === null ? "" : doc.sliceString(previous, target.from);
    const start = previous === null ? "" : missing(gap, doc.lineAt(previous).text, first);
    return { from: target.from, insert: start + text + between(gap, last, doc.lineAt(target.from).text), at: start.length };
}

const indented = (text, from, to) => (from === to ? text : text.split("\n").map((line) => (line.startsWith(from) ? to + line.slice(from.length) : line)).join("\n"));

/** The transaction that takes `part` before or after `target`, or null when it is there already. */
export function moved(state, part, target, after) {
    const { doc, selection: { main } } = state;
    if (target.from >= part.from && target.to <= part.to) return null;
    // Only an item goes into a list. Anything else goes before or after the whole list.
    const place = part.item || !target.item ? target : target.top;
    const indent = part.item && place.item ? place.indent : "";
    if (indent === part.indent && (after ? lineStartAfter(doc, place.to) === part.from : lineEndBefore(doc, place.from) === part.to)) return null;
    const text = indented(doc.sliceString(part.from, part.to), part.indent, indent);
    const taken = state.changes(removal(state, part));
    const rest = taken.apply(doc);
    // The part may be the last one inside its place.
    const to = place.to === part.to ? lineEndBefore(rest, taken.mapPos(part.from, -1) + 1) ?? 0 : taken.mapPos(place.to, -1);
    const { at, ...insert } = insertion(rest, { from: taken.mapPos(place.from, 1), to }, after, text);
    const start = insert.from + at;
    const follow = (one) => start + indented(doc.sliceString(part.from, one), part.indent, indent).length;
    const inside = [main.anchor, main.head].every((one) => one >= part.from && one <= part.to);
    return {
        changes: taken.compose(ChangeSet.of(insert, rest.length)),
        selection: inside ? { anchor: follow(main.anchor), head: follow(main.head) } : undefined,
        scrollIntoView: true,
        userEvent: "move",
    };
}

/** Up or down by one part; the first and last item of a list leave it. */
export function step(state, part, up) {
    const sibling = up ? "prevSibling" : "nextSibling";
    const next = (node) => { let one = node[sibling]; while (one && part.item && node.name === "ListItem" && one.name !== "ListItem") one = one[sibling]; return one; };
    const { node } = part;
    const beside = next(node);
    if (beside) return within(state, part, described(state, beside, part.top.node), !up);
    if (!part.item) return null;
    const outer = node.parent.parent;
    if (outer?.name === "ListItem") return within(state, part, described(state, outer, part.top.node), !up);
    const block = next(part.top.node);
    return block && within(state, part, described(state, block), !up);
}

function within(state, part, target, after) {
    const { front } = state.field(blocks);
    return front && target.from <= front.to ? null : moved(state, part, target, after);
}

export function duplicated(state, part) {
    const text = state.sliceDoc(part.from, part.to);
    const { at, from, insert } = insertion(state.doc, part, true, text);
    const inside = Math.max(0, Math.min(text.length, state.selection.main.head - part.from));
    return { changes: { from, insert }, selection: { anchor: from + at + inside }, scrollIntoView: true, userEvent: "input" };
}

const START = /^([ \t]*)(?:#{1,6}[ \t]+|[-*+][ \t]+(?:\[[ xX]\][ \t]+)?|\d{1,9}[.)][ \t]+)?/;
const MARKS = { text: "", title1: "# ", title2: "## ", title3: "### ", bullet: "- ", number: "1. ", task: "- [ ] ", quote: "> ", callout: "> ", code: "" };
const IN_LIST = new Set(["bullet", "number", "task"]);
const WRAPS = new Set(["quote", "callout", "code"]);
/** What can become another kind: tables, HTML and rules only move. */
export const turns = (part) => !["Table", "HTMLBlock", "CommentBlock", "HorizontalRule", "LinkReference"].includes(part.name);

/** What is under an item follows it: in its place in a list, one level up elsewhere. */
function restartedItem(lines, kind, first) {
    const [all, indent] = START.exec(lines[0]);
    const list = IN_LIST.has(kind);
    const width = all.replace(/\[.\][ \t]+$/, "").length - indent.length;
    const wider = MARKS[kind].replace("[ ] ", "").length - width;
    return lines.map((line, at) => {
        if (!at) return { skip: list ? indent.length : 0, cut: all.length, add: kind === "number" ? `${first}. ` : MARKS[kind] };
        const rest = /^[ \t]*/.exec(line)[0].slice(indent.length);
        if (!rest || !line.trim()) return { cut: 0, add: "" };
        const tab = rest[0] === "\t";
        if (!list) return { cut: indent.length + (tab ? 1 : Math.min(rest.length, width)), add: "" };
        if (tab || !wider) return { cut: 0, add: "" };
        return wider > 0 ? { cut: 0, add: " ".repeat(wider) } : { cut: Math.min(-wider, rest.length), add: "" };
    });
}

/** For each line of a part: how much of its start goes, and what comes instead. Null for a line that goes. */
function restarted(part, lines, kind, first) {
    if (part.item) return restartedItem(lines, kind, first);
    const mark = MARKS[kind];
    let number = first - 1;
    const start = (cut, line) => {
        const filled = line.slice(cut).trim();
        return { cut, add: kind === "number" && filled ? `${++number}. ` : filled || mark[0] === ">" ? mark : "" };
    };
    return lines.map((line, at) => {
        const last = at === lines.length - 1;
        if (part.name === "FencedCode" && (!at || last && /^[ \t]*(?:```|~~~)/.test(line))) return null;
        if (/^SetextHeading/.test(part.name) && last) return null;
        if (part.name === "Blockquote") {
            const cut = /^[ \t]*>[ \t]?(?:\[![^\]]+\][+-]?[ \t]*)?/.exec(line)?.[0].length ?? 0;
            return !at && !last && !line.slice(cut).trim() ? null : start(cut, line);
        }
        return start(kind === "code" || part.name === "Several" ? 0 : START.exec(line)[0].length, line);
    });
}

const both = (value, map) => (value ? { anchor: map(value.anchor), head: map(value.head) } : undefined);

/**
 * The same words as another kind of part. Only the starts of its lines change.
 * `said` keeps what the lines of the parts before this one say by now, and
 * `next` whether a part turns as well.
 */
function turnedPart(state, part, kind, first, said, next) {
    const { doc } = state;
    const lines = doc.sliceString(part.from, part.to).split("\n");
    const starts = restarted(part, lines, kind, first);
    const kept = lines.map((line, at) => starts[at] && line.slice(0, starts[at].skip ?? 0) + starts[at].add + line.slice(starts[at].cut)).filter((line) => line !== null);
    const [open, close] = kind === "code" ? ["```\n", "\n```"] : [kind === "callout" ? "> [!note]\n" : "", ""];
    const before = lineEndBefore(doc, part.from), after = lineStartAfter(doc, part.to);
    const apart = !(part.item && IN_LIST.has(kind));
    const above = !apart || before === null ? "" : missing(doc.sliceString(before, part.from), said.get(doc.lineAt(before).from) ?? doc.lineAt(before).text, open || kept[0]);
    const below = !apart || after === null || next(after) ? "" : missing(doc.sliceString(part.to, after), close || kept.at(-1), doc.lineAt(after).text);
    const { number } = doc.lineAt(part.from);
    lines.forEach((line, at) => said.set(doc.line(number + at).from, at === lines.length - 1 && close ? close : (starts[at]?.add ?? "") + line.slice(starts[at]?.cut ?? 0)));
    const changes = state.changes([
        { from: part.from, insert: above + open },
        ...lines.map((_, at) => {
            const { from, to } = doc.line(number + at);
            if (starts[at]) return { from: from + (starts[at].skip ?? 0), to: from + starts[at].cut, insert: starts[at].add };
            return at < lines.length - 1 ? { from, to: to + 1 } : { from: from - 1, to };
        }),
        { from: part.to, insert: close + below },
    ]);
    // At the very end, the cursor stays before what is added after the part.
    return { changes, follow: (at) => changes.mapPos(at, 1) - (at === part.to ? (close + below).length : 0), count: kept.filter((line) => line.trim()).length };
}

/** The parts of [from, to], a paragraph cut to the lines that are in it: here each line shows on its own. */
function partsIn(state, from, to) {
    const { doc } = state;
    const parts = [];
    for (let line = doc.lineAt(from); ; line = doc.line(line.number + 1)) {
        const part = partAt(state, line.from);
        if (part && turns(part) && !parts.some((other) => (part.name === "Paragraph" ? line.from <= other.to : part.from === other.from))) {
            parts.push(part.name === "Paragraph" ? { ...part, from: line.from, to: Math.min(part.to, doc.lineAt(to).to) } : part);
        }
        if (line.to >= to || line.number === doc.lines) return parts;
    }
}

/** The transaction that turns the parts of [from, to] into `kind`, or null. An empty line starts one. */
export function turned(state, kind, from = state.selection.main.from, to = state.selection.main.to) {
    const { doc, selection: { main } } = state;
    let parts = partsIn(state, from, to);
    // Several parts go into one quote or one code, as they are.
    if (parts.length > 1 && WRAPS.has(kind)) parts = [{ name: "Several", from: parts[0].from, to: Math.max(...parts.map((part) => part.to)) }];
    if (!parts.length) {
        if (from !== to || doc.lineAt(from).text.trim()) return null;
        return kind === "code" ? placed(state, from, "```\n\n```", 4) : placed(state, from, kind === "callout" ? "> [!note]\n> " : MARKS[kind]);
    }
    const said = new Map();
    let changes = null, first = 1, selection = { anchor: main.anchor, head: main.head };
    for (const part of parts) {
        const one = turnedPart(state, part, kind, first, said, (at) => parts.some((other) => other.from === at));
        first += part.item ? 1 : one.count;
        if (parts.length === 1) selection = both(selection, one.follow);
        changes = changes ? changes.compose(one.changes.map(changes)) : one.changes;
    }
    if (parts.length > 1) selection = { anchor: changes.mapPos(main.anchor, main.anchor > main.head ? -1 : 1), head: changes.mapPos(main.head, main.head > main.anchor ? -1 : 1) };
    return { changes, selection, scrollIntoView: true, userEvent: "input" };
}

/** Write `text` in place of an empty line, apart from what is around it, with the cursor at `cursor`. */
export function placed({ doc }, at, text, cursor = text.length, end = cursor) {
    const line = doc.lineAt(at);
    const lines = text.trimEnd().split("\n");
    const before = lineEndBefore(doc, line.from), after = lineStartAfter(doc, line.to);
    const above = before === null ? "" : missing(doc.sliceString(before, line.from), doc.lineAt(before).text, lines[0]);
    const below = after === null ? "" : missing(text.slice(text.trimEnd().length) + doc.sliceString(line.to, after), lines.at(-1), doc.lineAt(after).text);
    const start = line.from + above.length;
    return { changes: { from: line.from, to: line.to, insert: above + text + below }, selection: { anchor: start + cursor, head: start + end }, scrollIntoView: true, userEvent: "input" };
}

/** The same after the part of this place, when its line says something already. */
export function added(state, at, text, cursor = text.length, end = cursor) {
    const part = partAt(state, at);
    if (!part || !state.doc.lineAt(at).text.trim()) return placed(state, at, text, cursor, end);
    const { from, insert, at: start } = insertion(state.doc, part.top || part, true, text);
    return { changes: { from, insert }, selection: { anchor: from + start + cursor, head: from + start + end }, scrollIntoView: true, userEvent: "input" };
}

/** What a part is, in the words of `turned`. */
export function kindOf(state, part) {
    if (part.item) return part.node.getChild("Task") ? "task" : part.node.parent.name === "OrderedList" ? "number" : "bullet";
    if (part.name === "Blockquote") return callout(state.sliceDoc(part.node.from, state.doc.lineAt(part.from).to)) ? "callout" : "quote";
    if (part.name === "FencedCode") return "code";
    const level = /^(?:ATX|Setext)Heading([1-3])$/.exec(part.name)?.[1];
    return level ? `title${level}` : part.name === "Paragraph" ? "text" : null;
}
