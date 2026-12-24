// The editor of one note: its Markdown is the text of the page, always, and only
// the way it shows changes. Two people write the same Y.Text.
import { standardKeymap } from "@codemirror/commands";
import { search, searchKeymap } from "@codemirror/search";
import { Compartment, EditorState, Prec, Text } from "@codemirror/state";
import { EditorView, keymap, placeholder } from "@codemirror/view";
import { yCollab, yUndoManagerKeymap } from "y-codemirror.next";

import { bar, closeBar } from "./bar.js";
import { blocks } from "./blocks.js";
import { slash } from "./commands.js";
import { grip, partKeys } from "./grip.js";
import { markdown, properties } from "./language.js";
import { lookups } from "./lookups.js";
import { crossing, openHere, pointer } from "./moves.js";
import { arriving, pasting } from "./paste.js";
import { preview } from "./preview.js";
import { recordKeys } from "./record.js";
import { answered, context, focused, shown } from "./state.js";
import { brackets, completion, shorthand, writingKeys } from "./write.js";
import "./note.css";

export { goTo } from "./moves.js";

export function noteEditor({ parent, text, awareness, undo, canWrite, host = {}, t = (words) => words }) {
    const known = lookups(host, () => view.dispatch({ effects: answered.of(null) }));
    const access = new Compartment();
    const writing = (can) => can
        ? [keymap.of([...writingKeys, ...recordKeys, ...partKeys, ...yUndoManagerKeymap]), brackets, shorthand, pasting, grip, placeholder(t("Write here"))]
        // The browser's own undo would still reach the shared text.
        : [EditorState.readOnly.of(true), EditorView.editable.of(false), EditorView.contentAttributes.of({ tabindex: "0" }), Prec.high(EditorView.domEventHandlers({ beforeinput: () => true }))];

    const doc = Text.of(text.toString().split("\n"));
    const front = properties(doc);
    const view = new EditorView({
        parent,
        state: EditorState.create({
            doc,
            // After the properties: what is typed first must not go into them.
            selection: { anchor: front ? Math.min(front.to + 1, doc.length) : 0 },
            extensions: [
                context.of({ t, host, lookups: known, undo }),
                // Whatever the file holds, its characters and those of the shared text count the same.
                EditorState.lineSeparator.of("\n"),
                yCollab(text, awareness, { undoManager: undo }),
                access.of(writing(canWrite)),
                keymap.of([
                    { key: "Mod-Enter", run: openHere, stopPropagation: true },
                    closeBar,
                    ...crossing,
                    ...searchKeymap.filter(({ key }) => ["Mod-f", "F3", "Mod-g", "Escape"].includes(key)).map((one) => ({ ...one, stopPropagation: true })),
                    ...standardKeymap,
                ]),
                completion(slash),
                markdown,
                shown,
                blocks,
                preview,
                bar,
                arriving,
                pointer,
                search({ top: true }),
                EditorState.phrases.of({ Find: t("Find"), Replace: t("Replace with"), next: t("Next"), previous: t("Previous"), "match case": t("Match case"), replace: t("Replace"), "replace all": t("Replace all"), close: t("Close") }),
                EditorView.lineWrapping,
                EditorView.editorAttributes.of({ class: "un-note" }),
                EditorView.contentAttributes.of({ "aria-label": t("Text of the note"), spellcheck: "true", autocorrect: "on", autocapitalize: "sentences" }),
            ],
        }),
    });

    // Focus on the search or on a menu counts as writing here: what it finds shows in its line.
    // Another window in front does not: nothing moves while the person is away.
    let timer;
    const attend = () => {
        clearTimeout(timer);
        timer = setTimeout(() => {
            const active = view.root.activeElement;
            const focus = active === view.contentDOM || !!active?.closest(".cm-panels, .cm-tooltip") && view.dom.contains(active);
            const { state } = view;
            if (focus === state.field(shown).focus) return;
            const { front } = state.field(blocks);
            const folded = front && state.field(blocks).covered.some((block) => block.from === 0);
            // The cursor starts under the folded properties: what is typed must not go into them.
            const under = focus && folded && state.selection.main.head <= front.to && front.to < state.doc.length;
            if (focus) known.again();
            view.dispatch({ effects: focused.of(focus), selection: under ? { anchor: front.to + 1 } : undefined });
        });
    };
    view.dom.addEventListener("focusin", attend);
    view.dom.addEventListener("focusout", attend);

    return {
        view,
        setCanWrite(can) { view.dispatch({ effects: access.reconfigure(writing(can)) }); },
        focus() { view.focus(); },
        destroy() {
            clearTimeout(timer);
            known.close();
            if (awareness?.getLocalState()?.cursor) awareness.setLocalStateField("cursor", null);
            view.destroy();
        },
    };
}
