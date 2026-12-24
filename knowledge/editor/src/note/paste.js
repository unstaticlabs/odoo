// What is pasted or dropped: formatted text becomes Markdown, an image goes to the host.
import * as gfm from "@joplin/turndown-plugin-gfm";
import { syntaxTree } from "@codemirror/language";
import { StateEffect, StateField } from "@codemirror/state";
import { Decoration, EditorView, WidgetType } from "@codemirror/view";
import TurndownService from "turndown";

import { isAddress } from "./links.js";
import { context } from "./state.js";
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

const begun = StateEffect.define({ map: ({ id, at }, changes) => ({ id, at: changes.mapPos(at) }) });
const ended = StateEffect.define();

class Waiting extends WidgetType {
    toDOM(view) {
        const span = document.createElement("span");
        span.className = "un-quiet";
        span.setAttribute("role", "status");
        span.textContent = view.state.facet(context).t("Adding the image…");
        return span;
    }
}

/** The images on their way to the host: each keeps its place while the text changes around it. */
export const arriving = StateField.define({
    create: () => Decoration.none,
    update(places, tr) {
        let next = places.map(tr.changes);
        for (const effect of tr.effects) {
            if (effect.is(begun)) next = next.update({ add: [Decoration.widget({ widget: new Waiting(), side: 1, id: effect.value.id }).range(effect.value.at)] });
            if (effect.is(ended)) next = next.update({ filter: (from, to, { spec }) => spec.id !== effect.value });
        }
        return next;
    },
    provide: (field) => EditorView.decorations.from(field),
});

/** Give images to the host and write their embeds. The host says itself why it refuses one. */
export async function addImages(view, files, at) {
    const { host } = view.state.facet(context);
    const id = {};
    view.dispatch({ effects: begun.of({ id, at }) });
    const paths = await Promise.all(files.map((file) => Promise.resolve(file).then((one) => host.addImage(one)).catch(() => null)));
    if (!view.dom.isConnected) return;
    const { state } = view;
    let place = at;
    state.field(arriving).between(0, state.doc.length, (from, to, { spec }) => { if (spec.id === id) place = from; });
    const insert = state.readOnly ? "" : paths.filter(Boolean).map((path) => `![[${path}]]`).join("\n");
    view.dispatch({
        changes: { from: place, insert },
        selection: insert && state.selection.main.empty && state.selection.main.head === place ? { anchor: place + insert.length } : undefined,
        effects: ended.of(id),
        userEvent: "input.paste",
    });
}

const images = (data) => [...(data?.files || [])].filter(({ type }) => type.startsWith("image/"));
const write = (view, from, to, insert) => {
    view.dispatch({ changes: { from, to, insert }, selection: { anchor: from + insert.length }, scrollIntoView: true, userEvent: "input.paste" });
    return true;
};

function inTable(state, at) {
    for (let node = syntaxTree(state).resolveInner(at, -1); node; node = node.parent) if (node.name === "Table") return true;
    return false;
}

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
