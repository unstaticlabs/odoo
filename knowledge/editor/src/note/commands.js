// The kinds a part can be, and what "/" offers at the start of a line or after a space.
import { startCompletion } from "@codemirror/autocomplete";
import { syntaxTree } from "@codemirror/language";

import { addImages, holding } from "./paste.js";
import { added, turned } from "./parts.js";
import { recordLink } from "./record.js";
import { act, context } from "./state.js";
import { verbatim } from "./write.js";

/** `sign` is what a person can type instead, `also` other words to find it by. */
export const KINDS = [
    { kind: "text", name: "Text" },
    { kind: "title1", name: "Heading 1", sign: "#", also: "h1" },
    { kind: "title2", name: "Heading 2", sign: "##", also: "h2" },
    { kind: "title3", name: "Heading 3", sign: "###", also: "h3" },
    { kind: "bullet", name: "Bulleted list", sign: "-" },
    { kind: "number", name: "Numbered list", sign: "1." },
    { kind: "task", name: "To-do list", sign: "[]", also: "todo" },
    { kind: "quote", name: "Quote", sign: ">" },
    { kind: "callout", name: "Callout" },
    { kind: "code", name: "Code", sign: "```" },
];

/** Take away what was typed after "/", and do what it says in the same change. */
function instead(view, from, to, make) {
    const cleared = view.state.update({ changes: { from, to }, selection: { anchor: from } });
    const { changes, ...spec } = make(cleared.state);
    return act(view, { ...spec, changes: cleared.changes.compose(cleared.state.changes(changes)) });
}

const own = (text, cursor, end) => (view, from, to) => instead(view, from, to, (state) => added(state, from, text, cursor, end));

function chooseImage(view, from, to) {
    act(view, { changes: { from, to }, userEvent: "input" });
    const input = document.createElement("input");
    Object.assign(input, { type: "file", accept: "image/*", multiple: true });
    input.addEventListener("change", () => input.files.length && addImages(view, [...input.files], view.state.selection.main.head));
    input.click();
}

function chooseNote(view, from, to) {
    act(view, { changes: { from, to, insert: "[[]]" }, selection: { anchor: from + 2 }, userEvent: "input" });
    startCompletion(view);
}

async function chooseRecord(view, from, to) {
    act(view, { changes: { from, to }, userEvent: "input" });
    const { value: record, at } = await holding(view, from, view.state.facet(context).host.pickRecord());
    if (at === null) return;
    // Alone on its line it shows in full; what comes next is written below.
    if (record) act(view, added(view.state, at, `${recordLink(record.name, record.url)}\n`));
    view.focus();
}

/** What this host offers. */
function commands({ t, host }) {
    const column = t("Column");
    return [
        ...KINDS.slice(1).map(({ kind, ...one }) => ({ ...one, run: (view, from, to) => instead(view, from, to, (state) => turned(state, kind) ?? {}) })),
        { name: "Table", run: own(`| ${column} | ${column} |\n| --- | --- |\n|  |  |`, 2, 2 + column.length) },
        { name: "Divider", sign: "---", run: own("---\n") },
        { name: "Link to a note", sign: "[[", run: chooseNote },
        host.pickRecord && { name: "Odoo record", run: chooseRecord },
        host.addImage && { name: "Image", run: chooseImage },
    ].filter(Boolean).map((one) => ({ ...one, name: t(one.name) })).concat(host.commands || []);
}

const plain = (words) => words.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();

/** Names with a word that starts as typed come first, then those that hold it. */
export function matching(list, typed) {
    const query = plain(typed);
    const rank = ({ name, also = "" }) => {
        const words = `${plain(name)} ${also}`;
        return words.split(/[\s'’-]+/).some((word) => word.startsWith(query)) || words.startsWith(query) ? 0 : words.replace(/[\s-]/g, "").includes(query) ? 1 : 2;
    };
    return [0, 1].flatMap((wanted) => list.filter((one) => rank(one) === wanted));
}

export function slash(completion) {
    const { state, pos } = completion;
    const typed = completion.matchBefore(/(?:^|[ \t])\/[^\s/]*$/);
    if (!typed || state.readOnly || verbatim(state, pos)) return null;
    for (let node = syntaxTree(state).resolveInner(pos, -1); node; node = node.parent) if (/^(?:Table|Link|WikiLink|Image)$/.test(node.name)) return null;
    const from = typed.from + typed.text.indexOf("/");
    const found = matching(commands(state.facet(context)), typed.text.slice(typed.text.indexOf("/") + 1));
    return found.length ? {
        from,
        filter: false,
        options: found.map(({ name, sign, run }) => ({ label: name, detail: sign, apply: (view, option, a, b) => run(view, a, b) })),
    } : null;
}
