// The handle beside the part under the pointer: drag it to move the part, click it for more.
import { StateEffect, StateField } from "@codemirror/state";
import { EditorView, showTooltip, ViewPlugin } from "@codemirror/view";

import { KINDS } from "./commands.js";
import { menu } from "./menu.js";
import { duplicated, kindOf, moved, partAt, removal, step, turned, turns } from "./parts.js";
import { act, context } from "./state.js";

const DOTS = '<svg viewBox="0 0 10 16" width="10" height="16" fill="currentColor" aria-hidden="true"><path d="M1 2h2v2H1zM7 2h2v2H7zM1 7h2v2H1zM7 7h2v2H7zM1 12h2v2H1zM7 12h2v2H7z"/></svg>';

const opened = StateEffect.define();

function create(view) {
    const { t } = view.state.facet(context);
    const part = partAt(view.state, view.state.field(more).pos);
    const close = () => { view.dispatch({ effects: opened.of(null) }); view.focus(); };
    const does = (make) => () => { const spec = make(view.state); close(); act(view, spec); };
    const now = kindOf(view.state, part);
    const kinds = turns(part) ? KINDS.filter(({ kind }) => kind !== now) : [];
    const dom = menu(t("Change this part"), [
        { name: t("Duplicate"), run: does((state) => duplicated(state, part)) },
        { name: t("Delete"), run: does((state) => ({ changes: removal(state, part), userEvent: "delete" })) },
        ...(kinds.length ? [t("Turn into")] : []),
        ...kinds.map(({ kind, name }) => ({ name: t(name), run: does((state) => turned(state, kind, part.from, part.item ? state.doc.lineAt(part.from).to : part.to)) })),
    ], close);
    const away = (event) => { if (!dom.contains(event.target) && !event.target.closest?.(".un-grip")) view.dispatch({ effects: opened.of(null) }); };
    return {
        dom,
        mount() { document.addEventListener("mousedown", away, true); dom.querySelector("button").focus({ preventScroll: true }); },
        destroy() { document.removeEventListener("mousedown", away, true); },
    };
}

const more = StateField.define({
    create: () => null,
    update(tip, tr) {
        for (const effect of tr.effects) if (effect.is(opened)) return effect.value === null ? null : { pos: effect.value, create };
        // What the menu speaks about has changed.
        return tr.docChanged ? null : tip;
    },
    provide: (field) => showTooltip.from(field),
});

const handle = ViewPlugin.fromClass(class {
    constructor(view) {
        const { t } = view.state.facet(context);
        this.view = view;
        this.at = this.dragged = null;
        // Firefox drags no <button>.
        this.button = document.createElement("div");
        this.button.setAttribute("role", "button");
        Object.assign(this.button, { className: "un-grip", draggable: true, tabIndex: -1, hidden: true, innerHTML: DOTS, title: t("Drag to move, click for more") });
        this.button.setAttribute("aria-label", t("Change this part"));
        this.line = document.createElement("div");
        this.line.className = "un-drop";
        this.line.hidden = true;
        view.dom.append(this.button, this.line);
        this.button.addEventListener("click", () => {
            const open = view.state.field(more);
            view.dispatch({ effects: opened.of(open ? null : this.at) });
        });
        this.button.addEventListener("dragstart", (event) => this.lift(event));
        this.button.addEventListener("dragend", () => this.end());
        this.on = { mousemove: (event) => this.follow(event), mouseleave: ({ target, buttons }) => target === view.dom && !buttons && this.hide(), dragover: (event) => this.over(event), drop: (event) => this.drop(event) };
        for (const [name, run] of Object.entries(this.on)) view.dom.addEventListener(name, run, true);
    }
    update({ docChanged, changes, geometryChanged }) {
        if (docChanged && this.dragged !== null) this.dragged = changes.mapPos(this.dragged, 1);
        if (docChanged || geometryChanged && this.dragged === null && !this.view.state.field(more)) this.hide();
    }
    hide() { if (!this.view.state.field(more, false)) { this.button.hidden = true; this.at = null; } }
    follow({ clientY, buttons }) {
        const { view } = this;
        if (buttons || this.dragged !== null || view.state.field(more)) return;
        cancelAnimationFrame(this.frame);
        this.frame = requestAnimationFrame(() => {
            const part = partAt(view.state, view.lineBlockAtHeight(clientY - view.documentTop).from);
            if (part?.from === this.at) return;
            this.hide();
            const place = part && view.coordsAtPos(part.from + part.indent.length, 1);
            if (!place) return;
            this.at = part.from;
            const box = view.dom.getBoundingClientRect();
            this.button.hidden = false;
            this.button.style.top = `${place.top - box.top + Math.min((place.bottom - place.top) / 2, 20) - 12}px`;
            this.button.style.left = `${(part.item ? place.left - box.left : 0) - 26}px`;
        });
    }
    lift(event) {
        this.dragged = this.at;
        const part = partAt(this.view.state, this.at);
        const { node } = this.view.domAtPos(part.from);
        event.dataTransfer.effectAllowed = "copyMove";
        event.dataTransfer.setData("text/plain", this.view.state.sliceDoc(part.from, part.to));
        const drawn = (node.nodeType === 1 ? node : node.parentElement).closest(".cm-line");
        if (drawn) event.dataTransfer.setDragImage(drawn, 0, 12);
    }
    /** Where the dragged part would go: a place, and before or after it. */
    aim({ clientY }) {
        const { view } = this;
        const { state } = view;
        const part = partAt(state, this.dragged);
        const line = view.lineBlockAtHeight(clientY - view.documentTop);
        let target = null, after = clientY - view.documentTop > (line.top + line.bottom) / 2;
        // An empty line goes with what is above it.
        for (let { number } = state.doc.lineAt(line.from); !target && number > 0; number--) {
            target = partAt(state, state.doc.line(number).from);
            if (!target) after = true;
        }
        if (!part || !target) return null;
        if (!part.item && target.item) target = target.top;
        const [top, bottom] = [view.lineBlockAt(target.from).top, view.lineBlockAt(target.to).bottom];
        const next = target.item && after && line.to < target.to && partAt(state, line.to + 1);
        // Under the first line of an item with others under it is before the first of them.
        if (next?.item && next.from !== target.from) return { part, target: next, after: false };
        if (!target.item || !next) after = clientY - view.documentTop > (target.item && line.to >= target.to ? (line.top + line.bottom) / 2 : target.item ? line.bottom : (top + bottom) / 2);
        return { part, target, after };
    }
    over(event) {
        if (this.dragged === null) return;
        event.preventDefault();
        event.stopPropagation();
        const { view, line } = this;
        const aim = this.aim(event);
        line.hidden = !aim || !moved(view.state, aim.part, aim.target, aim.after);
        event.dataTransfer.dropEffect = line.hidden ? "none" : "move";
        if (line.hidden) return;
        const block = view.lineBlockAt(aim.after ? aim.target.to : aim.target.from);
        const box = view.dom.getBoundingClientRect();
        const start = aim.target.item && view.coordsAtPos(aim.target.from + aim.target.indent.length, 1);
        line.style.top = `${view.documentTop - box.top + (aim.after ? block.bottom : block.top) - 1}px`;
        line.style.left = `${start ? start.left - box.left : 0}px`;
    }
    drop(event) {
        if (this.dragged === null) return;
        event.preventDefault();
        event.stopPropagation();
        const aim = this.aim(event);
        this.end();
        if (aim) act(this.view, { ...moved(this.view.state, aim.part, aim.target, aim.after), scrollIntoView: false });
    }
    end() {
        this.dragged = null;
        this.line.hidden = true;
        this.hide();
    }
    destroy() {
        cancelAnimationFrame(this.frame);
        for (const [name, run] of Object.entries(this.on)) this.view.dom.removeEventListener(name, run, true);
        this.button.remove();
        this.line.remove();
    }
});

export const grip = [more, handle];

const onPart = (make) => (view) => {
    const { state } = view;
    const { from, to } = state.selection.main;
    const part = partAt(state, from);
    if (part && to <= part.to) act(view, make(state, part));
    return true;
};
export const partKeys = [
    { key: "Alt-ArrowUp", run: onPart((state, part) => step(state, part, true)) },
    { key: "Alt-ArrowDown", run: onPart((state, part) => step(state, part, false)) },
    { key: "Mod-Shift-d", run: onPart(duplicated), preventDefault: true, stopPropagation: true },
];
