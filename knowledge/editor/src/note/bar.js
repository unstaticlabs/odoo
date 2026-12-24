// The small toolbar over selected words. A touch screen has its own menu there.
import { syntaxTree } from "@codemirror/language";
import { StateEffect, StateField } from "@codemirror/state";
import { showTooltip } from "@codemirror/view";

import { KINDS } from "./commands.js";
import { menu } from "./menu.js";
import { kindOf, partAt, turned, turns } from "./parts.js";
import { act, context, shown } from "./state.js";
import { addLink, verbatim, wrap } from "./write.js";

const closed = StateEffect.define();
const touch = () => globalThis.matchMedia?.("(pointer: coarse)").matches;
const mac = typeof navigator !== "undefined" && /Mac|iP(?:hone|ad)/.test(navigator.platform);
const keys = (key) => (mac ? key.replace("Mod-", "⌘").replace("Shift-", "⇧") : key.replace("Mod-", "Ctrl+").replace("Shift-", "Shift+"));

const LINK = '<svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="M8 12l4-4M9 6.500l1.700-1.700a3.200 3.200 0 0 1 4.500 4.500L13.500 11M11 13.500l-1.700 1.700a3.200 3.200 0 0 1-4.500-4.500L6.500 9"/></svg>';
const MARKS = [
    { name: "Bold", key: "Mod-B", node: "StrongEmphasis", draw: "<strong>B</strong>", run: wrap("StrongEmphasis", "**") },
    { name: "Italic", key: "Mod-I", node: "Emphasis", draw: "<em>I</em>", run: wrap("Emphasis", "*") },
    { name: "Strikethrough", key: "Mod-Shift-S", node: "Strikethrough", draw: "<s>S</s>", run: wrap("Strikethrough", "~~") },
    { name: "Highlight", key: "Mod-Shift-H", node: "Highlight", draw: "<mark>A</mark>", run: wrap("Highlight", "==") },
    { name: "Code", key: "Mod-E", node: "InlineCode", draw: "<span>&lt;/&gt;</span>", run: wrap("InlineCode", "`") },
    { name: "Link", key: "Mod-K", node: "Link", draw: LINK, run: addLink },
];

/** The marks and the kind of what is selected. */
function said(state) {
    const { from, to } = state.selection.main;
    const names = new Set();
    for (const side of [1, -1]) {
        for (let node = syntaxTree(state).resolveInner(side > 0 ? from : to, side); node; node = node.parent) if (node.from <= from && node.to >= to) names.add(node.name);
    }
    const part = partAt(state, from);
    return { names, kind: part && turns(part) ? kindOf(state, part) : null };
}

function create(view) {
    const { t } = view.state.facet(context);
    const dom = document.createElement("div");
    dom.className = "un-bar";
    dom.setAttribute("role", "toolbar");
    dom.setAttribute("aria-label", t("Format"));
    dom.addEventListener("mousedown", (event) => event.preventDefault());

    let list = null;
    const fold = () => { list?.remove(); list = null; kind.setAttribute("aria-expanded", "false"); };
    const kind = document.createElement("button");
    kind.className = "un-kind";
    kind.title = t("Turn into");
    kind.setAttribute("aria-haspopup", "menu");
    kind.addEventListener("click", () => {
        if (list) return fold();
        const now = said(view.state).kind;
        const rows = KINDS.filter((one) => one.kind !== now).map((one) => ({ name: t(one.name), run: () => { fold(); act(view, turned(view.state, one.kind)); view.focus(); } }));
        list = menu(t("Turn into"), rows, () => { fold(); kind.focus(); });
        kind.after(list);
        kind.setAttribute("aria-expanded", "true");
        list.classList.toggle("un-up", list.getBoundingClientRect().bottom > window.innerHeight);
        if (dom.contains(view.root.activeElement)) list.querySelector("button").focus();
    });
    const buttons = MARKS.map(({ name, key, draw, run }) => {
        const button = document.createElement("button");
        button.innerHTML = draw;
        button.title = `${t(name)} (${keys(key)})`;
        button.setAttribute("aria-label", t(name));
        button.addEventListener("click", () => { run(view); view.focus(); });
        return button;
    });
    for (const button of [kind, ...buttons]) button.type = "button";
    dom.append(kind, ...buttons);
    dom.addEventListener("keydown", (event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        view.dispatch({ effects: closed.of(null) });
        view.focus();
    });

    const update = () => {
        const { names, kind: now } = said(view.state);
        kind.hidden = !now;
        kind.textContent = now ? t(KINDS.find((one) => one.kind === now).name) : "";
        MARKS.forEach(({ node }, at) => buttons[at].setAttribute("aria-pressed", String(names.has(node))));
    };
    update();
    return { dom, offset: { x: 0, y: 6 }, update: ({ docChanged, selectionSet }) => { if (docChanged || selectionSet) { fold(); update(); } } };
}

export const bar = StateField.define({
    create: () => ({ off: false, tip: null }),
    update({ off, tip }, tr) {
        const { state } = tr;
        const { main } = state.selection;
        if (tr.selection || tr.docChanged) off = tr.isUserEvent("select.search");
        for (const effect of tr.effects) if (effect.is(closed)) off = true;
        const { focus, hold } = state.field(shown);
        if (off || !focus || hold || state.readOnly || main.empty || touch() || !state.sliceDoc(main.from, main.to).trim() || verbatim(state, main.from + 1)) return { off, tip: null };
        return tip?.pos === main.from ? { off, tip } : { off, tip: { pos: main.from, above: true, create } };
    },
    provide: (field) => showTooltip.from(field, ({ tip }) => tip),
});
export const closeBar = { key: "Escape", run: (view) => !!view.state.field(bar).tip && (view.dispatch({ effects: closed.of(null) }), true) };
