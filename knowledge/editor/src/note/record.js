// An Odoo record in the place of its link. The host draws it; the text of the note stays the link.
import { syntaxTree } from "@codemirror/language";
import { WidgetType } from "@codemirror/view";

import { context, linkAt } from "./state.js";

// The room a record took the last time, kept for it while it loads.
const heights = new Map();
const drawn = new WeakMap();

export const isRecord = (host, href) => !!href && !!host.record && !!host.isRecord?.(href);

/** Whether the link is all its line says. */
export function alone(doc, { from, to }) {
    const line = doc.lineAt(from);
    return line.to >= to && !doc.sliceString(line.from, from).trim() && !doc.sliceString(to, line.to).trim();
}

/** A link to a record, as Markdown. */
export const recordLink = (name, url) => `[${name.replace(/\s+/g, " ").trim().replace(/[\\[\]]/g, "\\$&")}](${url.replace(/[() ]/g, (sign) => ({ "(": "%28", ")": "%29", " ": "%20" })[sign])})`;

export function drawRecord({ url, name, inline }, host, resized = () => {}) {
    const element = document.createElement(inline ? "span" : "div");
    element.className = inline ? "un-record un-chip" : "un-record";
    const place = element.appendChild(document.createElement(inline ? "span" : "div"));
    const known = !inline && heights.get(url);
    if (known) element.style.minHeight = `${known}px`;
    const timer = known && setTimeout(() => { element.style.minHeight = ""; resized(); }, 3000);
    const watch = new ResizeObserver(() => {
        const height = place.offsetHeight;
        if (!inline && height && (!element.style.minHeight || height >= known)) {
            heights.set(url, height);
            element.style.minHeight = "";
        }
        resized();
    });
    // What is drawn in a sentence has no size of its own to watch.
    const words = new MutationObserver(resized);
    inline ? words.observe(place, { childList: true, characterData: true, subtree: true }) : watch.observe(place);
    const end = host.record(place, url, { inline, name });
    drawn.set(element, () => { clearTimeout(timer); watch.disconnect(); words.disconnect(); end?.(); });
    return element;
}

export function dropRecord(element) {
    drawn.get(element)?.();
    drawn.delete(element);
}

/** What a person clicks in a record is for the record. */
export function forRecord({ target }) {
    const record = target.closest?.(".un-record");
    const control = target.closest?.("a, button, input, select, textarea, label, [role=button], [role=link], [tabindex]");
    return !!record && !!control && control !== record && record.contains(control);
}

export class RecordWidget extends WidgetType {
    constructor(record) {
        super();
        this.record = record;
    }
    // The name in the link does not draw the record again: the host knows the real one.
    eq({ record }) { return record.url === this.record.url && record.inline === this.record.inline; }
    get estimatedHeight() { return this.record.inline ? -1 : heights.get(this.record.url) ?? 64; }
    toDOM(view) { return drawRecord(this.record, view.state.facet(context).host, () => view.requestMeasure()); }
    destroy(element) { dropRecord(element); }
    ignoreEvent(event) { return forRecord(event); }
}

/** Backspace and Delete beside a record take all of it: it shows as one thing. */
const erase = (side) => ({ state, dispatch }) => {
    const { head, empty } = state.selection.main;
    const known = state.facet(context);
    if (state.readOnly || !empty) return false;
    for (let node = syntaxTree(state).resolveInner(head, side); node; node = node.parent) {
        if (!/^(?:Link|Autolink|URL)$/.test(node.name) || (side < 0 ? node.to : node.from) !== head) continue;
        const link = linkAt(node, (from, to) => state.sliceDoc(from, to), known);
        if (!link || !isRecord(known.host, link.attributes.href) || alone(state.doc, node)) continue;
        dispatch(state.update({ changes: { from: node.from, to: node.to }, scrollIntoView: true, userEvent: "delete" }));
        return true;
    }
    return false;
};
export const recordKeys = [{ key: "Backspace", run: erase(-1) }, { key: "Delete", run: erase(1) }];
