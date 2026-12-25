// What decides how a note shows, besides its text: where the person writes, and what the host answered.
import { Facet, StateEffect, StateField } from "@codemirror/state";

import { destination, wikilink } from "./links.js";

/** { t, host, lookups, undo }, the same for the whole life of an editor. */
export const context = Facet.define({ combine: (values) => values[0] });

export const focused = StateEffect.define();
/** While the mouse button is down nothing is revealed: the text would move under the pointer. */
export const held = StateEffect.define();
/** The host answered: a link, an image. */
export const answered = StateEffect.define();

/** Make one change that one undo takes back, alone. */
export function act(view, spec) {
    const { undo } = view.state.facet(context);
    if (!spec || view.state.readOnly) return false;
    undo?.stopCapturing();
    view.dispatch(spec);
    undo?.stopCapturing();
    return true;
}

const same = (a, b) => a.length === b.length && a.every((line, i) => line.from === b[i].from && line.to === b[i].to);

/** The lines that show their source. */
export const shown = StateField.define({
    create: () => ({ focus: false, hold: false, lines: [] }),
    update(value, tr) {
        let { focus, hold, lines } = value;
        for (const effect of tr.effects) {
            if (effect.is(focused)) focus = effect.value;
            if (effect.is(held)) hold = effect.value;
        }
        const { doc, selection, readOnly } = tr.state;
        if (!focus || readOnly) lines = [];
        else if (hold) lines = tr.docChanged ? lines.map(({ from, to }) => ({ from: tr.changes.mapPos(from), to: tr.changes.mapPos(to) })) : lines;
        else lines = selection.ranges.map(({ from, to }) => ({ from: doc.lineAt(from).from, to: doc.lineAt(to).to }));
        if (same(lines, value.lines)) lines = value.lines;
        return focus === value.focus && hold === value.hold && lines === value.lines ? value : { focus, hold, lines };
    },
});

export const revealed = (state, from, to) => state.field(shown).lines.some((line) => line.from <= to && line.to >= from);

/** The link a node of the tree writes, or null: what shows of it, and where it leads. */
export function linkAt(node, read, { t, lookups }) {
    if (node.name === "WikiLink") {
        const link = wikilink(read(node.from, node.to));
        const missing = link.note && lookups.note(link.note) === null;
        return {
            from: node.from + link.from,
            to: node.from + link.to,
            words: link.words,
            class: missing ? "un-link un-missing" : "un-link",
            attributes: { "data-target": link.target, ...(missing && { title: t("This note does not exist yet") }) },
        };
    }
    const url = node.name === "URL" ? node.node : node.node.getChild("URL");
    const leads = url && destination(read(url.from, url.to));
    if (!leads) return null;
    const marks = node.node.getChildren("LinkMark");
    const written = node.name === "Link" || node.name === "Image";
    const [from, to] = written ? [marks[0].to, marks[1].from] : [url.from, url.to];
    // Without words there is nothing to show but the source.
    if (from === to) return null;
    const note = leads.target?.split("#")[0];
    const missing = note && lookups.note(note) === null;
    return {
        from,
        to,
        class: missing ? "un-link un-missing" : "un-link",
        attributes: leads.href
            ? { href: leads.href, target: "_blank", rel: "noopener noreferrer" }
            : { "data-target": leads.target, ...(missing && { title: t("This note does not exist yet") }) },
    };
}
