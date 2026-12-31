// What takes the place of whole lines: tables, the properties, a folded callout.
// CodeMirror wants these from the state, for the whole note. The parser keeps the
// nodes it did not have to read again, and so does the drawing of each table.
import { syntaxTree } from "@codemirror/language";
import { StateEffect, StateField } from "@codemirror/state";
import { Decoration, EditorView, WidgetType } from "@codemirror/view";

import { properties } from "./language.js";
import { callout } from "./links.js";
import { answered, context, revealed } from "./state.js";
import { TableWidget } from "./table.js";

const flip = StateEffect.define({ map: (at, changes) => changes.mapPos(at, 1) });

class FoldButton extends WidgetType {
    constructor(open, label) {
        super();
        Object.assign(this, { open, label });
    }
    eq(other) { return other.open === this.open && other.label === this.label; }
    toDOM(view) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = this.label ? "un-properties" : "un-fold";
        button.textContent = this.label;
        if (!this.label) button.setAttribute("aria-label", view.state.facet(context).t("Callout text"));
        this.updateDOM(button);
        button.addEventListener("mousedown", (event) => event.preventDefault());
        button.addEventListener("click", () => turn(view, view.posAtDOM(button)));
        return button;
    }
    updateDOM(button) {
        if (button.textContent !== this.label) return false;
        button.setAttribute("aria-expanded", String(this.open));
        return true;
    }
}

// The properties fold as a whole, a callout below its title: `head` is where the rest starts.
const chosen = (block, flipped) => block.fold !== flipped.has(block.from);
const inside = (block) => block.head + (block.head > block.from);
const folded = (state, block, flipped) => chosen(block, flipped) && !revealed(state, inside(block), block.to);

/** Open or close the block of this place, and leave it when the cursor is inside. */
function turn(view, at) {
    const { state } = view;
    const { list, flipped } = state.field(blocks);
    const block = list.find((one) => one.fold !== undefined && one.from <= at && at <= one.head);
    if (!block) return;
    const { head } = state.selection.main;
    const opened = !folded(state, block, flipped);
    view.dispatch({
        effects: opened && chosen(block, flipped) ? [] : flip.of(block.from),
        selection: opened && head >= inside(block) && head <= block.to ? { anchor: block.head > block.from ? block.head : Math.min(block.to + 1, state.doc.length) } : undefined,
    });
}

const drawings = new WeakMap();

/** The tables and folding callouts of the note, in order. */
function scan(tree, doc, list = [], quoted = "", base = 0) {
    const cursor = tree.cursor();
    if (!cursor.firstChild()) return list;
    do {
        const from = base + cursor.from, to = base + cursor.to;
        if (cursor.name === "Table" && cursor.tree) list.push({ from, to, tree: cursor.tree, quoted: quoted && (cursor.to === tree.length ? "un-quote un-last" : "un-quote") });
        if (cursor.name !== "Blockquote" || quoted) continue;
        const head = doc.lineAt(from);
        const fold = callout(head.text.slice(from - head.from))?.folded ?? null;
        if (fold !== null && head.to < to) list.push({ from, to, head: head.to, fold });
        if (cursor.tree) scan(cursor.tree, doc, list, "un-quote", from);
    } while (cursor.nextSibling());
    return list;
}

function draw(state, list, flipped, version) {
    const { t } = state.facet(context);
    const out = [];
    const covered = [];
    for (const block of list) {
        if (covered.length && block.from < covered.at(-1).to) continue;
        if (block.tree) {
            const from = state.doc.lineAt(block.from).from;
            if (revealed(state, from, block.to)) continue;
            let widget = drawings.get(block.tree);
            if (!widget || widget.drawn !== version) {
                widget = new TableWidget(block.tree, state.sliceDoc(block.from, block.to), block.quoted);
                widget.drawn = version;
                drawings.set(block.tree, widget);
            }
            out.push(Decoration.replace({ widget, block: true }).range(from, block.to));
            covered.push({ from, to: block.to });
            continue;
        }
        const close = folded(state, block, flipped);
        const front = block.head === block.from;
        out.push(Decoration.widget({ widget: new FoldButton(!close, front ? t("Properties") : ""), block: front, side: front ? -1 : 1 }).range(block.head));
        if (!close) continue;
        out.push(Decoration.replace({ block: front }).range(block.head, block.to));
        covered.push({ from: inside(block), to: block.to, joined: !front });
    }
    return { deco: Decoration.set(out, true), covered };
}

export const blocks = StateField.define({
    create(state) { return next(state, { list: [], flipped: new Set(), version: 0 }, null); },
    update(value, tr) {
        const told = tr.effects.some((effect) => effect.is(answered));
        const turned = tr.effects.filter((effect) => effect.is(flip)).map((effect) => effect.value);
        const tree = syntaxTree(tr.state);
        if (!tr.docChanged && !told && !turned.length && tree === value.tree && !tr.selection && !tr.effects.length && !tr.reconfigured) return value;
        const flipped = tr.docChanged ? new Set([...value.flipped].map((at) => tr.changes.mapPos(at, 1))) : new Set(value.flipped);
        for (const at of turned) if (!flipped.delete(at)) flipped.add(at);
        return next(tr.state, { ...value, flipped, version: value.version + told }, tr);
    },
    provide: (field) => EditorView.decorations.from(field, (value) => value.deco),
});

function next(state, value, tr) {
    const tree = syntaxTree(state);
    let { list, front } = value;
    if (!tr || tr.docChanged || tree !== value.tree) {
        const found = properties(state.doc);
        front = found && { ...found, head: 0, fold: true };
        // Past what is parsed so far, the tables stay as they were.
        const rest = list.filter((block) => block.from).map((block) => {
            if (!tr?.docChanged) return block;
            const [from, to] = [tr.changes.mapPos(block.from, 1), tr.changes.mapPos(block.to, -1)];
            return { ...block, from, to, ...(block.head && { head: tr.changes.mapPos(block.head, -1) }) };
        }).filter((block) => block.from >= tree.length && block.to > block.from);
        list = [...(front ? [front] : []), ...scan(tree, state.doc).filter((block) => !front || block.from > front.to), ...rest];
    }
    return { ...value, tree, list, front, ...draw(state, list, value.flipped, value.version) };
}
