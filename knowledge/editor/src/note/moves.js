// Following links, and moving the cursor over what the lines hide.
import { syntaxTree } from "@codemirror/language";
import { EditorView } from "@codemirror/view";

import { blocks } from "./blocks.js";
import { context, focused, held, linkAt } from "./state.js";
import { placeInTable } from "./table.js";

const mac = typeof navigator !== "undefined" && /Mac|iP(?:hone|ad)/.test(navigator.platform);
const command = (event) => (mac ? event.metaKey : event.ctrlKey);

function follow(view, attributes, newTab) {
    const href = attributes.href ?? attributes["data-href"];
    const target = attributes["data-target"];
    if (href) window.open(href, "_blank", "noopener,noreferrer");
    else if (target.startsWith("#")) goTo(view, target);
    else view.state.facet(context).host.openLink?.(target, { newTab });
    return true;
}

/** Show `#Heading` or `#^block` of this note at the top of the screen. False when it has neither. */
export function goTo(view, place) {
    const name = place.split("#").at(-1).trim();
    const plain = (words) => words.normalize().toLowerCase().replace(/[*_`~=[\]]/g, "").trim();
    const { doc } = view.state;
    for (let number = 1, code = false; number <= doc.lines; number++) {
        const { from, text } = doc.line(number);
        if (/^\s*(?:```|~~~)/.test(text)) code = !code;
        const heading = !code && /^#{1,6}[ \t]+(.*?)[ \t#]*$/.exec(text);
        if (name.startsWith("^") ? !text.trimEnd().endsWith(` ${name}`) && text.trim() !== name : !heading || plain(heading[1]) !== plain(name)) continue;
        view.dispatch({ selection: { anchor: from }, effects: EditorView.scrollIntoView(from, { y: "start", yMargin: 16 }) });
        return true;
    }
    return false;
}

/** Open the link under the cursor. */
export function openHere(view) {
    const { state } = view;
    const { head } = state.selection.main;
    for (const side of [-1, 1]) {
        for (let node = syntaxTree(state).resolveInner(head, side); node; node = node.parent) {
            if (!["WikiLink", "Link", "Image", "Autolink", "URL"].includes(node.name) || node.name === "URL" && node.parent.name === "Link") continue;
            const link = linkAt(node, (from, to) => state.sliceDoc(from, to), state.facet(context));
            if (link) return follow(view, link.attributes, false);
        }
    }
    return false;
}

const linkUnder = (event) => event.target.closest?.(".un-link");
// A drawn link opens with a click. Under the cursor its source is being written: Cmd or Ctrl opens it.
const opens = (event, link) => event.button === 1 || event.button === 0 && (link.tagName === "A" || command(event));

function open(event, view) {
    const link = linkUnder(event);
    if (!link || !opens(event, link)) return false;
    event.preventDefault();
    return follow(view, Object.fromEntries([...link.attributes].map(({ name, value }) => [name, value])), event.button === 1 || command(event));
}

export const pointer = EditorView.domEventHandlers({
    mousedown(event, view) {
        const link = linkUnder(event);
        if (link && opens(event, link)) { event.preventDefault(); return true; }
        if (event.button !== 0 || view.state.readOnly) return false;
        const place = placeInTable(view, event);
        if (place !== null) {
            event.preventDefault();
            view.focus();
            // The source shows at once: the next key must find the cursor in it.
            view.dispatch({ selection: { anchor: Math.min(place, view.state.doc.length) }, effects: focused.of(true), userEvent: "select.pointer" });
            return true;
        }
        const release = () => {
            for (const name of ["mouseup", "dragend"]) window.removeEventListener(name, release);
            if (view.dom.isConnected) view.dispatch({ effects: held.of(false) });
        };
        view.dispatch({ effects: held.of(true) });
        for (const name of ["mouseup", "dragend"]) window.addEventListener(name, release);
        return false;
    },
    click: open,
    auxclick: open,
    keydown(event, view) {
        const link = view.state.readOnly && event.key === "Enter" && linkUnder(event);
        return link ? follow(view, Object.fromEntries([...link.attributes].map(({ name, value }) => [name, value])), command(event)) : false;
    },
});

/** Up and Down stop at a table or at the folded properties, which then show their source. */
const cross = (forward) => (view) => {
    const { main } = view.state.selection;
    if (!main.empty) return false;
    const { head } = view.moveVertically(main, forward);
    const over = view.state.field(blocks).covered.filter((block) => forward ? block.from > main.head && block.to <= head : block.to < main.head && block.from >= head);
    const block = forward ? over[0] : over.at(-1);
    if (!block) return false;
    view.dispatch({ selection: { anchor: forward ? block.from : view.state.doc.lineAt(block.to).from }, scrollIntoView: true, userEvent: "select" });
    return true;
};
export const crossing = [{ key: "ArrowDown", run: cross(true) }, { key: "ArrowUp", run: cross(false) }];
