// A table drawn from its source. Each piece of text knows where it comes from,
// so a click puts the cursor at the same place in the source.
import { WidgetType } from "@codemirror/view";

import { picture } from "./image.js";
import { alignments, cells } from "./links.js";
import { drawRecord, dropRecord, forRecord, isRecord } from "./record.js";
import { context, linkAt } from "./state.js";

const WRAPS = { Emphasis: "em", StrongEmphasis: "strong", Strikethrough: "s", Highlight: "mark", InlineCode: "code" };
const HIDDEN = new Set(["EmphasisMark", "StrikethroughMark", "HighlightMark", "CodeMark"]);
const LINKS = new Set(["WikiLink", "Link", "Image", "Autolink", "URL"]);

const places = new WeakMap();

/** The formatted text of [from, to], which the editor does not draw itself. */
function inline(tree, text, from, to, known) {
    const root = document.createDocumentFragment();
    const open = [{ element: root }];
    const read = (a, b) => text.slice(a, b);
    let at = from;
    const flush = (end) => {
        if (end <= at) return;
        const node = document.createTextNode(text.slice(at, end));
        places.set(node, at);
        open.at(-1).element.append(node);
        at = end;
    };
    const start = (node, tag, end) => {
        flush(node.from);
        const element = open.at(-1).element.appendChild(document.createElement(tag));
        open.push({ element, name: node.name, from: node.from, end, after: node.to });
        return element;
    };
    tree.iterate({
        from, to,
        enter(node) {
            if (node.from < from || node.to > to) return true;
            if (WRAPS[node.name]) return !!start(node, WRAPS[node.name], node.to);
            if (HIDDEN.has(node.name)) { flush(node.from); at = node.to; return false; }
            if (node.name === "Escape") { flush(node.from); at = node.from + 1; return false; }
            if (!LINKS.has(node.name) || open.some(({ name }) => LINKS.has(name))) return true;
            const image = picture(node, read, known);
            if (image === false) return false;
            if (image?.url) { flush(node.from); open.at(-1).element.append(image.draw(known.lookups)); at = node.to; return false; }
            const link = linkAt(node, read, known);
            if (!link) return true;
            if (isRecord(known.host, link.attributes.href)) {
                flush(node.from);
                open.at(-1).element.append(drawRecord({ url: link.attributes.href, name: node.name === "Link" ? read(link.from, link.to) : "", inline: true }, known.host));
                at = node.to;
                return false;
            }
            const element = start(node, "a", link.to);
            element.className = link.class;
            for (const [name, value] of Object.entries(link.attributes)) element.setAttribute(name, value);
            at = link.from;
            if (link.words) { element.append(link.words); at = link.to; }
            return true;
        },
        leave(node) {
            const { name, from: start, end, after } = open.at(-1);
            if (name !== node.name || start !== node.from) return;
            flush(end);
            open.pop();
            at = after;
        },
    });
    flush(to);
    return root;
}

export class TableWidget extends WidgetType {
    constructor(tree, text, quoted) {
        super();
        Object.assign(this, { tree, text, quoted });
    }
    eq(other) {
        // `drawn` changes with what the host answered, see blocks.js.
        return other.text === this.text && other.quoted === this.quoted && other.drawn === this.drawn;
    }
    get estimatedHeight() { return 39 * (this.text.split("\n").length - 1); }
    toDOM(view) {
        const known = view.state.facet(context);
        const box = document.createElement("div");
        box.className = `un-table ${this.quoted}`;
        const table = box.appendChild(document.createElement("table"));
        const rows = this.tree.topNode.getChildren("TableRow");
        const header = this.tree.topNode.getChild("TableHeader");
        const line = this.tree.topNode.getChild("TableDelimiter");
        const align = alignments(this.text.slice(line.from, line.to));
        for (const row of [header, ...rows]) {
            const group = table.appendChild(document.createElement(row === header ? "thead" : "tbody"));
            const tr = group.appendChild(document.createElement("tr"));
            const found = cells(this.text.slice(row.from, row.to));
            align.forEach((side, index) => {
                const cell = tr.appendChild(document.createElement(row === header ? "th" : "td"));
                const { from, to } = found[index] || { from: row.to - row.from, to: row.to - row.from };
                if (side) cell.style.textAlign = side;
                cell.dataset.at = row.from + to;
                cell.append(inline(this.tree, this.text, row.from + from, row.from + to, known));
            });
        }
        return box;
    }
    destroy(box) { for (const record of box.querySelectorAll(".un-record")) dropRecord(record); }
    ignoreEvent(event) { return forRecord(event); }
}

/** The position in the source under the pointer, or null outside a table. */
export function placeInTable(view, event) {
    const box = event.target.closest?.(".un-table");
    if (!box) return null;
    const start = view.posAtDOM(box);
    const caret = document.caretPositionFromPoint?.(event.clientX, event.clientY);
    const [node, offset] = caret ? [caret.offsetNode, caret.offset] : pointed(event);
    if (places.has(node) && event.target.contains(node)) return start + places.get(node) + offset;
    const cell = event.target.closest("th, td");
    return cell ? start + Number(cell.dataset.at) : start;
}

function pointed(event) {
    const range = document.caretRangeFromPoint?.(event.clientX, event.clientY);
    return range ? [range.startContainer, range.startOffset] : [];
}
