// What a line of Markdown shows. Only the marks are hidden, and only where the
// person does not write: the text itself is never touched.
import { ensureSyntaxTree, syntaxTree } from "@codemirror/language";
import { Decoration, ViewPlugin, WidgetType } from "@codemirror/view";

import { blocks } from "./blocks.js";
import { picture } from "./image.js";
import { callout } from "./links.js";
import { alone, isRecord, RecordWidget } from "./record.js";
import { context, linkAt, revealed, shown } from "./state.js";

const mark = (tagName, name = `un-${tagName}`) => Decoration.mark({ tagName, class: name });
const WRAPS = { Emphasis: mark("em"), StrongEmphasis: mark("strong"), Strikethrough: mark("s"), Highlight: mark("mark"), InlineCode: mark("code") };
const HIDDEN = Decoration.replace({});
const QUIET = Decoration.mark({ class: "un-quiet" });
const BULLET = Decoration.mark({ class: "un-bullet" });
const TOGETHER = Decoration.mark({ class: "un-together" });
const PLAIN = Decoration.mark({ attributes: { spellcheck: "false" } });

class Words extends WidgetType {
    constructor(text, name) {
        super();
        Object.assign(this, { text, name });
    }
    eq(other) { return other.text === this.text && other.name === this.name; }
    toDOM() {
        const span = document.createElement("span");
        span.className = this.name;
        span.textContent = this.text;
        return span;
    }
    ignoreEvent() { return false; }
}
const DOT = Decoration.replace({ widget: new Words("•", "un-bullet") });

class Checkbox extends WidgetType {
    constructor(done, still) {
        super();
        Object.assign(this, { done, still });
    }
    eq(other) { return other.done === this.done && other.still === this.still; }
    toDOM(view) {
        const box = document.createElement("input");
        box.type = "checkbox";
        box.className = "un-check";
        box.setAttribute("aria-label", view.state.facet(context).t("Done"));
        this.updateDOM(box);
        // The cursor stays where the person was writing.
        box.addEventListener("mousedown", (event) => event.preventDefault());
        box.addEventListener("click", (event) => {
            event.preventDefault();
            check(view, view.posAtDOM(box));
        });
        return box;
    }
    updateDOM(box) {
        box.checked = this.done;
        box.disabled = this.still;
        return true;
    }
}

function check(view, at) {
    const { state } = view;
    const line = state.doc.lineAt(at);
    const found = /\[([ xX])\]/.exec(line.text.slice(at - line.from));
    if (state.readOnly || !found) return;
    const from = at + found.index + 1;
    view.state.facet(context).undo?.stopCapturing();
    view.dispatch({ changes: { from, to: from + 1, insert: found[1] === " " ? "x" : " " }, userEvent: "input" });
}

/** The decorations of [from, to]. */
export function decorate(state, from, to, tree = syntaxTree(state)) {
    const { doc } = state;
    const known = state.facet(context);
    const { front } = state.field(blocks);
    const covered = state.field(blocks).covered.filter((block) => block.from <= to && block.to >= from);
    const { focus, hold } = state.field(shown);
    const out = [];
    const lines = new Map();
    const read = (a, b) => state.sliceDoc(a, b);
    const add = (decoration, a, b) => { if (a < b) out.push(decoration.range(a, b)); };
    // A mark never takes a line break with it.
    const hide = (a, b) => {
        for (let line = doc.lineAt(a); line.from <= b; line = doc.line(line.number + 1)) {
            const [start, end] = [Math.max(a, line.from), Math.min(b, line.to)];
            if (!revealed(state, start, end)) add(HIDDEN, start, end);
            if (line.number === doc.lines) break;
        }
    };
    const pick = (at) => {
        const { from: start } = doc.lineAt(at);
        if (!lines.has(start)) lines.set(start, { names: new Set(), level: 0, marked: 0 });
        return lines.get(start);
    };
    const each = (a, b, visit) => {
        const last = doc.lineAt(Math.min(b, to)).number;
        for (let number = doc.lineAt(Math.max(a, from)).number; number <= last; number++) visit(pick(doc.line(number).from), doc.line(number));
    };
    const box = (node, name) => each(node.from, node.to, ({ names }, line) => {
        names.add(name);
        if (line.from <= node.from) names.add("un-first");
        if (line.to >= node.to || covered.some((block) => block.joined && block.from === line.to + 1 && block.to >= node.to)) names.add("un-last");
    });
    // The marker of a list shows its source only when the cursor is on it: a checkbox stays one click away.
    const touched = (a, b) => focus && !hold && !state.readOnly && state.selection.ranges.some((range) => range.from <= b && range.to >= a);

    // A record in a sentence shows its source when the cursor goes into it, and stays one thing beside it.
    const within = (a, b) => focus && !hold && !state.readOnly && state.selection.ranges.some((range) => [range.from, range.to].some((at) => at > a && at < b));

    let level = 0, quotes = 0, link = 0, fence = null;
    const enter = (node) => {
        const { name } = node;
        if (name === "Document") return true;
        if (front && node.to <= front.to) return false;
        if (covered.some((block) => block.from <= node.from && node.to <= block.to)) return false;
        if (WRAPS[name]) { add(WRAPS[name], node.from, node.to); return true; }
        if (/^(?:ATX|Setext)Heading/.test(name)) { each(node.from, node.to, ({ names }) => names.add(`un-h un-h${name.at(-1)}`)); return true; }
        switch (name) {
            case "HeaderMark": {
                const line = doc.lineAt(node.from);
                if (!node.node.prevSibling) hide(node.from, node.to + /^[ \t]*/.exec(read(node.to, line.to))[0].length);
                else hide(node.from - /[ \t]*$/.exec(read(line.from, node.from))[0].length, node.to);
                return false;
            }
            case "EmphasisMark": case "StrikethroughMark": case "HighlightMark":
                hide(node.from, node.to);
                return false;
            case "CodeMark": case "CodeInfo":
                if (!fence) { hide(node.from, node.to); return false; }
                if (name === "CodeMark") pick(node.from).names.add("un-fence");
                add(revealed(state, fence.from, fence.to) ? QUIET : HIDDEN, node.from, node.to);
                return false;
            case "FencedCode": case "CodeBlock":
                fence = { from: node.from, to: node.to };
                add(PLAIN, Math.max(node.from, from), Math.min(node.to, to));
                box(node, "un-codeblock");
                return true;
            case "Blockquote": {
                if (!quotes++) box(node, "un-quote");
                const line = doc.lineAt(node.from);
                const title = callout(line.text.slice(node.from - line.from));
                if (!title) return true;
                if (line.from >= from) pick(line.from).names.add("un-title");
                const [start, end] = [node.from + title.from, node.from + title.to];
                if (title.title) hide(start, end);
                else if (!revealed(state, start, end)) add(Decoration.replace({ widget: new Words(known.t(title.type), "un-type") }), start, end);
                return true;
            }
            case "QuoteMark":
                hide(node.from, node.to + (read(node.to, node.to + 1) === " "));
                return false;
            case "BulletList": case "OrderedList":
                level++;
                return true;
            case "ListItem":
                each(node.from, node.to, (line) => { line.level = level; });
                return true;
            case "ListMark": {
                pick(node.from).marked ||= level;
                const next = node.node.nextSibling;
                const task = next?.name === "Task" && next.firstChild;
                const bullet = node.to - node.from === 1;
                const drawn = task && !touched(node.from, task.to);
                if (drawn) add(Decoration.replace({ widget: new Checkbox(read(task.from + 1, task.from + 2) !== " ", state.readOnly) }), bullet ? node.from : task.from, task.to);
                if (!drawn || !bullet) add(bullet && !task && !revealed(state, node.from, node.to) ? DOT : BULLET, node.from, node.to);
                return false;
            }
            case "HorizontalRule":
                if (!revealed(state, node.from, node.to)) { pick(node.from).names.add("un-rule"); hide(node.from, node.to); }
                return false;
            case "Escape":
                hide(node.from, node.from + 1);
                return false;
            case "Remark": case "BlockId": case "CommentBlock": case "Comment":
                add(QUIET, node.from, node.to);
                return false;
            case "Table":
                each(node.from, node.to, ({ names }) => names.add("un-source"));
                return false;
            case "HTMLBlock": case "ProcessingInstructionBlock": case "HTMLTag": case "TaskMarker":
                return false;
            case "WikiLink": case "Image": {
                const image = picture(node, read, known);
                if (image === false) return false;
                const raw = revealed(state, node.from, node.to);
                // Next to its source, the image stays in place under the line being written.
                if (image && !raw) add(Decoration.replace({ widget: image }), node.from, node.to);
                if (image && raw) out.push(Decoration.widget({ widget: image, side: 1 }).range(node.to));
                if (image) return false;
                break;
            }
            case "Link": case "Autolink": case "URL":
                break;
            default:
                return true;
        }
        if (link) return false;
        const leads = linkAt(node, read, known);
        if (!leads) return name === "Link";
        const raw = revealed(state, node.from, node.to);
        const { href, ...rest } = leads.attributes;
        const line = doc.lineAt(node.from);
        if (name !== "Image" && isRecord(known.host, href) && line.to >= node.to) {
            const inline = !alone(doc, node);
            const widget = new RecordWidget({ url: href, name: name === "Link" ? read(leads.from, leads.to) : "", inline });
            if (inline && !within(node.from, node.to)) {
                add(Decoration.replace({ widget }), node.from, node.to);
                // No line breaks between the record and the signs around it.
                const [before] = /[(\[«“"'’]*$/.exec(read(line.from, node.from)), [after] = /^[\u00a0\u202f]?[.,;:!?…)\]»”"'’]*/.exec(read(node.to, line.to));
                add(TOGETHER, node.from - before.length, node.to + after.length);
                return false;
            }
            if (!inline && !raw) { add(Decoration.replace({ widget }), node.from, node.to); return false; }
            // Under its source, as an image does.
            if (!inline) out.push(Decoration.widget({ widget, side: 1 }).range(node.to));
        }
        // Only a drawn link is a real one: under the cursor it is text to edit.
        add(Decoration.mark(raw
            ? { class: leads.class, attributes: href ? { "data-href": href } : rest }
            : { tagName: "a", class: leads.class, attributes: { ...leads.attributes, ...(state.readOnly && { tabindex: "0", role: "link" }) } }), raw ? leads.from : node.from, raw ? leads.to : node.to);
        hide(node.from, leads.from);
        hide(leads.to, node.to);
        if (leads.words && !raw) add(Decoration.replace({ widget: new Words(leads.words, "") }), leads.from, leads.to);
        link++;
        return true;
    };
    const leave = ({ name }) => {
        if (name === "BulletList" || name === "OrderedList") level--;
        else if (name === "Blockquote") quotes--;
        else if (name === "FencedCode" || name === "CodeBlock") fence = null;
        else if (link && /^(?:Link|WikiLink|Image|Autolink|URL)$/.test(name)) link--;
    };
    tree.iterate({ from, to, enter, leave });

    if (front && !covered.some((block) => block.from === 0)) each(front.from, front.to, ({ names }) => names.add("un-source"));
    for (const [at, line] of lines) {
        const attributes = {};
        if (line.level && !line.names.has("un-codeblock")) {
            const text = doc.lineAt(at).text;
            const start = line.names.has("un-quote") ? /^(?:[ \t]*>[ \t]?)*/.exec(text)[0].length : 0;
            const space = /^[ \t]*/.exec(text.slice(start))[0].length;
            const depth = line.marked ? line.marked - 1 : line.level;
            if (line.marked || space) line.names.add("un-item");
            attributes.style = `--un-level: ${line.level}`;
            if (space) out.push(Decoration.mark({ class: "un-indent", attributes: { style: `width: ${depth * 1.6}em` } }).range(at + start, at + start + space));
        }
        if (line.names.size || attributes.style) out.push(Decoration.line({ class: [...line.names].join(" "), attributes }).range(at));
    }
    return Decoration.set(out, true);
}

export const preview = ViewPlugin.fromClass(class {
    constructor(view) { this.draw(view); }
    draw(view) {
        const { state, viewport } = view;
        // After a jump far into a long note, what shows is read at once rather than when the page is idle.
        const tree = ensureSyntaxTree(state, viewport.to, 50) || syntaxTree(state);
        if (tree !== syntaxTree(state)) queueMicrotask(() => view.dispatch({}));
        this.decorations = decorate(state, viewport.from, viewport.to, tree);
        this.late = false;
    }
    update({ view, state, startState, docChanged, viewportChanged, selectionSet, changes, transactions }) {
        // A composition ends when the nodes around it change: accents, Android, Japanese.
        if (view.composing) {
            this.decorations = this.decorations.map(changes);
            this.late = true;
        } else if (
            this.late || docChanged || viewportChanged || selectionSet
            || state.field(shown) !== startState.field(shown)
            || syntaxTree(state) !== syntaxTree(startState)
            || transactions.some((tr) => tr.reconfigured || tr.effects.length)
        ) this.draw(view);
    }
}, {
    decorations: (plugin) => plugin.decorations,
    eventHandlers: {
        compositionend(event, view) { setTimeout(() => view.dom.isConnected && view.dispatch({})); },
    },
});
