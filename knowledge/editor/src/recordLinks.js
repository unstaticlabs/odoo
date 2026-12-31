// The links to Odoo records in the lines that Obsidian shows, and the records in their place.
import { syntaxTree } from "@codemirror/language";
import { Prec } from "@codemirror/state";
import { Decoration, ViewPlugin, WidgetType } from "@codemirror/view";

import { drawRecord, dropRecord, forRecord } from "./note/record.js";

// Code first: what is in it is no link. Then a link with a name, and an address alone.
const PARTS = /(?<!`)(`+)(?!`).*?[^`]\1(?!`)|(!?)\[((?:\\.|[^[\]\\]|\[[^[\]]*\])*)\]\((?:<([^<>]*)>|((?:[^\s()]|\([^\s()]*\))*))(?:\s+(?:"[^"]*"|'[^']*'))?\s*\)|<(https?:\/\/[^\s<>]+)>|https?:\/\/[^\s<>|]+/g;

/** An address in a text does not end with the signs of its sentence. */
function bare(address) {
    let url = address.replace(/[.,;:!?'"*_~\]]+$/, "");
    while (url.endsWith(")") && url.split(")").length > url.split("(").length) {
        url = url.slice(0, -1).replace(/[.,;:!?'"*_~\]]+$/, "");
    }
    return url;
}

/** The links of one line that lead to a record. One that is all its line says is not `inline`. */
export function recordLinks(line, isRecord) {
    const found = [];
    for (const { 0: whole, 1: code, 2: image, 3: name, 4: closed, 5: open, 6: pointed, index: from } of line.matchAll(PARTS)) {
        if (code || image) {
            continue;
        }
        const alone = name === undefined && !pointed && bare(whole);
        const url = alone || pointed || closed || open;
        if (url && isRecord(url)) {
            const to = from + (alone || whole).length;
            found.push({ from, to, url, name: name && name.replace(/\\(.)/g, "$1"), inline: Boolean(line.slice(0, from).trim() || line.slice(to).trim()) });
        }
    }
    return found;
}

class RecordWidget extends WidgetType {
    constructor(link, draw) {
        super();
        this.link = link;
        this.draw = draw;
    }

    // Its name in the text is not what shows.
    eq({ link, draw }) {
        return link.url === this.link.url && link.inline === this.link.inline && draw === this.draw;
    }

    get estimatedHeight() {
        return this.link.inline ? -1 : 64;
    }

    toDOM(view) {
        return this.draw(this.link, () => view.requestMeasure());
    }

    destroy(element) {
        dropRecord(element);
    }

    ignoreEvent(event) {
        return forRecord(event);
    }
}

const NOT_TEXT = /code|frontmatter|comment|math/i;

/**
 * Shows records in the place of their links, except where the cursor is.
 * `source()` says who draws now: { isRecord, draw }, or nothing. `isPreview(state)`: whether links show as links.
 */
export function recordPreview(source, isPreview) {
    const build = (view) => {
        const { state } = view;
        const from = source();
        if (!from || !isPreview(state)) {
            return Decoration.none;
        }
        // Another window in front changes nothing here.
        const writing = view.root.activeElement === view.contentDOM ? state.selection.ranges : [];
        const shown = [];
        for (const range of view.visibleRanges) {
            for (let at = range.from; at <= range.to; ) {
                const line = state.doc.lineAt(at);
                at = line.to + 1;
                for (const link of line.text.includes("://") ? recordLinks(line.text, from.isRecord) : []) {
                    const [start, end] = [line.from + link.from, line.from + link.to];
                    if (!writing.some((one) => one.from <= end && one.to >= start) && !NOT_TEXT.test(syntaxTree(state).resolveInner(start, 1).name)) {
                        shown.push(Decoration.replace({ widget: new RecordWidget(link, from.draw) }).range(start, end));
                    }
                }
            }
        }
        return Decoration.set(shown, true);
    };
    return Prec.highest(ViewPlugin.fromClass(class {
        constructor(view) {
            this.decorations = build(view);
        }

        update(update) {
            const { docChanged, viewportChanged, selectionSet, focusChanged, transactions, startState, state, view } = update;
            if (docChanged || viewportChanged || selectionSet || focusChanged || transactions.some((one) => one.reconfigured) || isPreview(startState) !== isPreview(state) || syntaxTree(startState) !== syntaxTree(state)) {
                this.decorations = build(view);
            }
        }
    }, { decorations: (plugin) => plugin.decorations }));
}

export { drawRecord, dropRecord };

/** Questions asked at the same time go to Odoo as one. `ask` returns a Map with the answer to each address. */
export function together(ask, wait = 40) {
    let next = null;
    return async (urls) => {
        next ??= {
            urls: new Set(),
            answer: new Promise((resolve) => setTimeout(resolve, wait)).then(() => {
                const asked = [...next.urls];
                next = null;
                return ask(asked);
            }),
        };
        urls.forEach((url) => next.urls.add(url));
        const found = await next.answer;
        return urls.map((url) => found.get(url) ?? null);
    };
}
