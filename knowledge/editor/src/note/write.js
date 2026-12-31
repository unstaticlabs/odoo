// The keys: what a person types, and nothing around it.
import { autocompletion, completionKeymap } from "@codemirror/autocomplete";
import { syntaxTree } from "@codemirror/language";
import { EditorView } from "@codemirror/view";

import { blocks } from "./blocks.js";
import { isAddress } from "./links.js";
import { act, context } from "./state.js";

const ITEM = /^((?:[ \t]*>[ \t]?)*)([ \t]*)(?:([-*+])|(\d{1,9})([.)]))([ \t]+)(\[[ xX]\](?:[ \t]+|$))?/;
const QUOTE = /^(?:[ \t]*>[ \t]?)+/;

/** How a line of a list or a quote goes on, or null for any other line. */
export function continuation(text) {
    const item = ITEM.exec(text);
    if (item) {
        const [all, quote, indent, bullet, number, sign, gap, task] = item;
        return {
            quote, indent,
            start: all.length,
            empty: !text.slice(all.length).trim(),
            next: `${quote}${indent}${bullet || Number(number) + 1 + sign}${gap}${task ? "[ ] " : ""}`,
            width: all.length - quote.length - indent.length - (task ? task.length : 0),
        };
    }
    const quote = QUOTE.exec(text)?.[0];
    return quote ? { quote, start: quote.length, empty: !text.slice(quote.length).trim(), next: quote } : null;
}

const VERBATIM = new Set(["FencedCode", "CodeBlock", "InlineCode", "HTMLBlock", "CommentBlock", "Verbatim", "Remark"]);

/** Whether what is written here is no Markdown: code, HTML, the properties. */
export function verbatim(state, at) {
    const { front } = state.field(blocks);
    if (front && at <= front.to) return true;
    for (let node = syntaxTree(state).resolveInner(at, -1); node; node = node.parent) if (VERBATIM.has(node.name)) return true;
    return false;
}

/** The closest item above, up to `limit` lines, that `wanted` accepts; a line that is not in the list ends the search. */
function above(state, line, wanted) {
    for (let number = line.number - 1; number > 0 && number > line.number - 500; number--) {
        const { text } = state.doc.line(number);
        const item = continuation(text);
        if (item?.indent !== undefined && wanted(item)) return item;
        if (item?.indent === undefined && !/^(?:[ \t>]*$|[ \t])/.test(text)) return null;
    }
    return null;
}

function enter({ state, dispatch }) {
    if (state.readOnly) return false;
    const { from, to, empty } = state.selection.main;
    const line = state.doc.lineAt(from);
    const item = verbatim(state, from) ? null : continuation(line.text);
    const write = (a, b, insert) => {
        dispatch(state.update({ changes: { from: a, to: b, insert }, selection: { anchor: a + insert.length }, scrollIntoView: true, userEvent: "input" }));
        return true;
    };
    if (item && from - line.from >= item.start) {
        if (!item.empty || !empty) return write(from, to, `\n${item.next}`);
        // Enter on an empty item leaves it: for the list around it, else for the text.
        if (item.indent === undefined) return write(line.from, line.to, item.quote.replace(/>[ \t]?$/, ""));
        const outer = item.indent && above(state, line, (other) => other.indent.length < item.indent.length);
        return write(line.from, line.to, outer ? outer.next : item.quote);
    }
    const start = item ? "" : /^(?:[ \t]*>[ \t]?)*[ \t]*/.exec(line.text)[0];
    return write(from, to, `\n${start.slice(0, from - line.from)}`);
}

const indent = (deeper) => ({ state, dispatch }) => {
    if (state.readOnly) return false;
    const { from, to } = state.selection.main;
    const lines = [];
    for (let at = from; at <= to; at = lines.at(-1).to + 1) lines.push(state.doc.lineAt(at));
    const items = lines.map((line) => ({ line, item: continuation(line.text) })).filter(({ line, item }) => item?.indent !== undefined && !verbatim(state, line.from));
    if (!items.length) return false;
    const { line, item } = items[0];
    let changes = [];
    if (deeper) {
        const parent = above(state, line, (other) => other.indent.length <= item.indent.length);
        if (parent?.indent !== item.indent) return true;
        const spaces = /^[ >]* {2}(?:[-*+]|\d+[.)]) /m.test(state.sliceDoc(Math.max(0, line.from - 5000), line.from + 5000));
        changes = items.map(({ line, item }) => ({ from: line.from + item.quote.length, insert: spaces ? " ".repeat(parent.width) : "\t" }));
    } else {
        const parent = above(state, line, (other) => other.indent.length < item.indent.length);
        const less = item.indent.length - (parent?.indent.length || 0);
        changes = items.map(({ line, item }) => ({ from: line.from + item.quote.length, to: line.from + item.quote.length + Math.min(less, item.indent.length) }));
    }
    dispatch(state.update({ changes, scrollIntoView: true, userEvent: "input.indent" }));
    return true;
};

/** Put `sign` around the selection or the word, or take it away. `name` is what the tree calls it. */
export const wrap = (name, sign) => ({ state, dispatch }) => {
    if (state.readOnly) return false;
    const { main } = state.selection;
    const word = main.empty && state.wordAt(main.head);
    let { from, to } = word || main;
    for (const side of [1, -1]) {
        for (let node = syntaxTree(state).resolveInner(side > 0 ? from : to, side); node; node = node.parent) {
            if (node.name !== name || node.from > from || node.to < to) continue;
            const marks = [node.firstChild, node.lastChild].map(({ from: a, to: b }) => ({ from: a, to: b }));
            dispatch(state.update({ changes: marks, userEvent: "input" }));
            return true;
        }
    }
    const changes = [];
    for (let line = state.doc.lineAt(from); ; line = state.doc.line(line.number + 1)) {
        const start = Math.max(from, line.from + /^[ \t>]*(?:(?:[-*+]|\d+[.)])[ \t]+(?:\[.\][ \t]+)?)?(?:#+[ \t]+)?/.exec(line.text)[0].length);
        const text = state.sliceDoc(start, Math.max(start, Math.min(to, line.to)));
        if (text.trim()) {
            const a = start + text.search(/\S/);
            changes.push({ from: a, insert: sign }, { from: a + text.trim().length, insert: sign });
        }
        if (line.to >= to) break;
    }
    if (!changes.length) dispatch(state.update({ changes: { from, insert: sign + sign }, selection: { anchor: from + sign.length }, userEvent: "input" }));
    else {
        const set = state.changes(changes);
        dispatch(state.update({ changes: set, selection: main.empty ? { anchor: set.mapPos(main.head, -1) } : { anchor: set.mapPos(main.from, 1), head: set.mapPos(main.to, -1) }, userEvent: "input" }));
    }
    return true;
};

export function addLink({ state, dispatch }) {
    if (state.readOnly) return false;
    const { from, to } = state.selection.main;
    const text = state.sliceDoc(from, to);
    const [label, url] = isAddress(text) ? ["", text] : [text, ""];
    dispatch(state.update({
        changes: { from, to, insert: `[${label}](${url})` },
        // The cursor goes where something is missing: the words, else the address.
        selection: { anchor: from + (label ? label.length + 3 : 1) },
        userEvent: "input",
    }));
    return true;
}

/** `[] ` starts a to-do. One undo gives back what was typed. */
export const shorthand = EditorView.inputHandler.of((view, from, to, text) => {
    const { state } = view;
    const line = state.doc.lineAt(from);
    const typed = text === " " && from === to && !view.composing && /^((?:[ \t]*>[ \t]?)*[ \t]*)(?:[-*+][ \t]+)?\[\]$/.exec(state.sliceDoc(line.from, from));
    if (!typed || state.readOnly || verbatim(state, from)) return false;
    view.dispatch({ changes: { from, insert: " " }, selection: { anchor: from + 1 }, userEvent: "input.type" });
    const start = line.from + typed[1].length;
    return act(view, { changes: { from: start, to: from + 1, insert: "- [ ] " }, selection: { anchor: start + 6 }, userEvent: "input.type" });
});

/** `[[` closes itself, and its end is typed over. */
export const brackets = EditorView.inputHandler.of((view, from, to, text) => {
    const { state } = view;
    if (state.readOnly || view.composing || from !== to || !/^[[\]]$/.test(text) || verbatim(state, from)) return false;
    const [before, after] = [state.sliceDoc(Math.max(0, from - 2), from), state.sliceDoc(from, from + 2)];
    if (text === "[" && /(?:^|[^[])\[$/.test(before) && !after.startsWith("]")) {
        view.dispatch({ changes: { from, insert: "[]]" }, selection: { anchor: from + 1 }, userEvent: "input.type" });
        return true;
    }
    if (text === "]" && after[0] === "]" && /\[\[[^[\]\n]*\]?$/.test(state.doc.lineAt(from).text.slice(0, from - state.doc.lineAt(from).from))) {
        view.dispatch({ selection: { anchor: from + 1 }, userEvent: "input.type" });
        return true;
    }
    return false;
});

function emptyBrackets({ state, dispatch }) {
    const { head, empty } = state.selection.main;
    if (state.readOnly || !empty || state.sliceDoc(Math.max(0, head - 2), head + 2) !== "[[]]") return false;
    dispatch(state.update({ changes: { from: head - 1, to: head + 2 }, userEvent: "delete.backward" }));
    return true;
}

/** The notes the host proposes after `[[`. */
async function notes(completion) {
    const typed = completion.matchBefore(/\[\[[^[\]\n|#]*$/);
    const { host } = completion.state.facet(context);
    if (!typed || !host.suggest || verbatim(completion.state, completion.pos)) return null;
    const found = await Promise.resolve(host.suggest(typed.text.slice(2))).catch(() => null);
    if (completion.aborted || !found?.length) return null;
    return {
        from: typed.from + 2,
        filter: false,
        options: found.map(({ name, link }) => ({
            label: name,
            // The folders tell two files of the same name apart.
            detail: link.includes("/") ? link : undefined,
            apply(view, option, from, to) {
                const end = to + (view.state.sliceDoc(to, to + 2) === "]]" ? 2 : 0);
                view.dispatch({ changes: { from, to: end, insert: `${link}]]` }, selection: { anchor: from + link.length + 2 }, userEvent: "input.complete" });
            },
        })),
    };
}

export const completion = (...sources) => autocompletion({ override: [notes, ...sources], icons: false, defaultKeymap: false, activateOnTypingDelay: 60, maxRenderedOptions: 30 });

export const writingKeys = [
    ...completionKeymap,
    { key: "Enter", run: enter, shift: ({ state, dispatch }) => !state.readOnly && (dispatch(state.update(state.replaceSelection("\n"), { scrollIntoView: true, userEvent: "input" })), true) },
    { key: "Tab", run: indent(true), shift: indent(false) },
    { key: "Backspace", run: emptyBrackets },
    { key: "Mod-b", run: wrap("StrongEmphasis", "**"), preventDefault: true, stopPropagation: true },
    { key: "Mod-i", run: wrap("Emphasis", "*"), preventDefault: true, stopPropagation: true },
    { key: "Mod-e", run: wrap("InlineCode", "`"), preventDefault: true, stopPropagation: true },
    { key: "Mod-Shift-s", run: wrap("Strikethrough", "~~"), preventDefault: true, stopPropagation: true },
    { key: "Mod-Shift-h", run: wrap("Highlight", "=="), preventDefault: true, stopPropagation: true },
    { key: "Mod-k", run: addLink, preventDefault: true, stopPropagation: true },
];
