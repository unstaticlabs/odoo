// What is pasted or dropped: formatted text becomes Markdown, an image goes to the host.
import * as gfm from "@joplin/turndown-plugin-gfm";
import { syntaxTree } from "@codemirror/language";
import { StateEffect, StateField } from "@codemirror/state";
import { Decoration, EditorView, WidgetType } from "@codemirror/view";
import TurndownService from "turndown";

import { isAddress } from "./links.js";
import { recordLink } from "./record.js";
import { act, context } from "./state.js";
import { verbatim } from "./write.js";

const converter = new TurndownService({ headingStyle: "atx", hr: "---", bulletListMarker: "-", codeBlockStyle: "fenced", emDelimiter: "*" });
converter.use([gfm.tables, gfm.strikethrough, gfm.taskListItems]);
converter.remove(["script", "style", "title", "template"]);
const weight = (node) => /font-weight:\s*([\w]+)/i.exec(node.getAttribute("style") || "")?.[1];
const RULES = {
    // One space after the marker, as people type it.
    item: ["li", (content, node, { bulletListMarker }) => {
        const { parentNode: list } = node;
        const number = (Number(list.getAttribute("start")) || 1) + Array.prototype.indexOf.call(list.children, node);
        const mark = list.nodeName === "OL" ? `${number}. ` : `${bulletListMarker} `;
        const text = content.replace(/^\n+|\n+$/g, "").replace(/^(\[[ x]\]) +/, "$1 ").replace(/\n{2,}(?=[ \t]*(?:[-*+]|\d+\.) )/g, "\n");
        return `${mark}${text.replace(/\n(?!\n|$)/g, `\n${" ".repeat(mark.length)}`)}${node.nextSibling ? "\n" : ""}`;
    }],
    highlight: ["mark", (content) => (content.trim() ? `==${content}==` : content)],
    // Google Docs puts everything in a <b> that is not bold, and its bold in styles.
    unbold: [(node) => /^(?:B|STRONG)$/.test(node.nodeName) && /^(?:normal|[1-5]00)$/.test(weight(node)), (content) => content],
    bold: [(node) => node.nodeName === "SPAN" && /^(?:bold|[6-9]00)$/.test(weight(node)) && !node.closest?.("h1,h2,h3,h4,h5,h6,th"), (content) => (content.trim() ? `**${content.trim()}**${/\s$/.test(content) ? " " : ""}` : content)],
    nowhere: [(node) => node.nodeName === "A" && !/^(?:https?|mailto|obsidian):/i.test(node.getAttribute("href") || ""), (content) => content],
    // The bytes of an image are no text.
    picture: [(node) => node.nodeName === "IMG" && !/^https?:/i.test(node.getAttribute("src") || ""), () => ""],
};
for (const [name, [filter, replacement]] of Object.entries(RULES)) converter.addRule(name, { filter, replacement });

/** The Markdown of some HTML, or null when it has no more to say than its plain text. */
export function fromHtml(html) {
    const said = html.replace(/<b\b[^>]*font-weight:\s*normal[^>]*>/gi, "");
    if (!/<(?:a\s[^>]*href|h[1-6]|[uo]l|table|blockquote|pre|code|strong|b|em|i|del|s|mark|hr|img)\b|font-weight:\s*(?:bold|[6-9]00)/i.test(said)) return null;
    return converter.turndown(html).replace(/\u00a0/g, " ").replace(/[ \t]+$/gm, "").replace(/\n{3,}/g, "\n\n").trim() || null;
}

const BLOCK = /^(?:#{1,6} |[-*+] |\d+[.)] |>|```|\|)/;

/** Where some Markdown goes when it is pasted over [from, to]: blocks start on their own line, and stay in the quote around them. */
export function fitted(before, after, markdown) {
    const quote = /^(?:[ \t]*>[ \t]?)*/.exec(before)[0];
    const own = before.slice(quote.length);
    const block = BLOCK.test(markdown) || markdown.includes("\n");
    // A list pasted on a new item goes on with that list.
    const back = /^[ \t]*(?:[-*+]|\d+[.)])[ \t]+(?:\[.\][ \t]+)?$/.test(own) && /^(?:[-*+]|\d+[.)]) /.test(markdown) ? own.length : 0;
    const start = block && !back && own.trim() && !/^[ \t]*(?:[-*+]|\d+[.)])[ \t]+$/.test(own) ? "\n\n" : "";
    const text = start + markdown + (block && after.trim() ? "\n\n" : "");
    return { back, text: quote ? text.replace(/\n/g, `\n${quote}`) : text };
}

const begun = StateEffect.define({ map: (one, changes) => ({ ...one, from: changes.mapPos(one.from, 1), to: changes.mapPos(one.to, -1) }) });
const ended = StateEffect.define();

class Waiting extends WidgetType {
    constructor(words) {
        super();
        this.words = words;
    }
    toDOM(view) {
        const span = document.createElement("span");
        span.className = "un-quiet";
        span.setAttribute("role", "status");
        span.textContent = this.words && view.state.facet(context).t(this.words);
        return span;
    }
}

/** The places that wait for an answer of the host: each follows its text while others write around it. */
export const arriving = StateField.define({
    create: () => Decoration.none,
    update(places, tr) {
        let next = places.map(tr.changes);
        for (const effect of tr.effects) {
            if (effect.is(begun)) {
                const { id, from, to, words } = effect.value;
                next = next.update({ add: [(from < to ? Decoration.mark({ id }) : Decoration.widget({ widget: new Waiting(words), side: 1, id })).range(from, to)] });
            }
            if (effect.is(ended)) next = next.update({ filter: (from, to, { spec }) => spec.id !== effect.value });
        }
        return next;
    },
    provide: (field) => EditorView.decorations.from(field),
});

/**
 * Wait for `answer`, and say where [from, to] is by then. `at` is null when
 * nothing can be written there any more. `words` show at this place meanwhile.
 */
export async function holding(view, from, answer, { to = from, words = "" } = {}) {
    const id = {};
    view.dispatch({ effects: begun.of({ id, from, to, words }) });
    const value = await Promise.resolve(answer).catch(() => null);
    if (!view.dom.isConnected) return { value: null, at: null };
    let place = null;
    view.state.field(arriving).between(0, view.state.doc.length, (at, end, { spec }) => { if (spec.id === id) place = { at, end }; });
    view.dispatch({ effects: ended.of(id) });
    return place && !view.state.readOnly ? { value, ...place } : { value: null, at: null };
}

/** Write over [from, to]. A cursor at its end goes to the end of what is written. */
function fill(view, from, to, insert) {
    const { main } = view.state.selection;
    return act(view, { changes: { from, to, insert }, selection: main.empty && main.head === to ? { anchor: from + insert.length } : undefined, userEvent: "input.paste" });
}

/** Give images to the host and write their embeds. The host says itself why it refuses one. */
export async function addImages(view, files, from) {
    const { host } = view.state.facet(context);
    const sent = Promise.all(files.map((file) => Promise.resolve(file).then((one) => host.addImage(one)).catch(() => null)));
    const { value, at } = await holding(view, from, sent, { words: "Adding the image…" });
    const insert = value?.filter(Boolean).map((path) => `![[${path}]]`).join("\n");
    if (insert) fill(view, at, at, insert);
}

/** Put the name of a record around the address just pasted, once the host has it. */
async function nameRecord(view, from, url, host) {
    const { value: name, at, end } = await holding(view, from, host.nameOf(url), { to: from + url.length });
    if (name && view.state.sliceDoc(at, end) === url) fill(view, at, end, recordLink(name, url));
}

const images = (data) => [...(data?.files || [])].filter(({ type }) => type.startsWith("image/"));
const write = (view, from, to, insert) => {
    view.dispatch({ changes: { from, to, insert }, selection: { anchor: from + insert.length }, scrollIntoView: true, userEvent: "input.paste" });
    return true;
};

const inside = (names) => (state, at) => {
    for (let node = syntaxTree(state).resolveInner(at, -1); node; node = node.parent) if (names.test(node.name)) return true;
    return false;
};
const inTable = inside(/^Table$/);
const linked = inside(/^(?:Link|WikiLink|Image)$/);
const inLink = (state, at) => linked(state, at) || state.sliceDoc(Math.max(0, at - 2), at) === "](";

function paste(event, view) {
    const { state } = view;
    const { from, to } = state.selection.main;
    const { host } = state.facet(context);
    const data = event.clipboardData;
    if (state.readOnly || !data || verbatim(state, from)) return false;
    const plain = data.getData("text/plain").trim();
    const words = state.sliceDoc(from, to);
    // An address over some words makes them a link.
    if (isAddress(plain) && words.trim() && !/[\n[\]]/.test(words) && !isAddress(words)) {
        event.preventDefault();
        return write(view, from, to, `[${words}](${plain})`);
    }
    if (isAddress(plain) && host.nameOf && host.isRecord?.(plain) && !inLink(state, from)) {
        event.preventDefault();
        write(view, from, to, plain);
        nameRecord(view, from, plain, host);
        return true;
    }
    // Office gives a picture of the text it copies: the text comes first.
    const files = images(data);
    if (files.length && !plain && host.addImage) {
        event.preventDefault();
        addImages(view, files, to);
        return true;
    }
    const markdown = isAddress(plain) || inTable(state, from) ? null : fromHtml(data.getData("text/html"));
    if (!markdown) return false;
    event.preventDefault();
    const [first, last] = [state.doc.lineAt(from), state.doc.lineAt(to)];
    const { back, text } = fitted(state.sliceDoc(first.from, from), state.sliceDoc(to, last.to), markdown);
    return write(view, from - back, to, text);
}

export const pasting = [
    EditorView.clipboardInputFilter.of((text) => text.replace(/\r\n?/g, "\n")),
    EditorView.domEventHandlers({
        paste,
        drop(event, view) {
            const files = images(event.dataTransfer);
            if (!files.length || view.state.readOnly || !view.state.facet(context).host.addImage) return false;
            event.preventDefault();
            addImages(view, files, view.posAtCoords({ x: event.clientX, y: event.clientY }, false));
            return true;
        },
    }),
];
