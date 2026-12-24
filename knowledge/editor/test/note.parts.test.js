import assert from "node:assert/strict";
import { test } from "node:test";

import { ensureSyntaxTree } from "@codemirror/language";
import { EditorState } from "@codemirror/state";

import { blocks } from "../src/note/blocks.js";
import { matching } from "../src/note/commands.js";
import { markdown } from "../src/note/language.js";
import { added, duplicated, moved, partAt, removal, step, turned } from "../src/note/parts.js";
import { context, shown } from "../src/note/state.js";

const lookups = { note: () => null, image: () => null, load() {}, size() {} };
/** `‸` is the cursor. */
function note(source) {
    const at = source.indexOf("‸");
    const doc = source.replace("‸", "");
    const state = EditorState.create({ doc, selection: { anchor: Math.max(0, at) }, extensions: [context.of({ t: (words) => words, host: {}, lookups }), markdown, shown, blocks] });
    ensureSyntaxTree(state, state.doc.length, 5000);
    return state.update({}).state;
}
const written = (state, spec) => {
    if (!spec) return null;
    const after = state.update(spec).state;
    const { head } = after.selection.main;
    return `${after.sliceDoc(0, head)}‸${after.sliceDoc(head)}`;
};
const part = (state) => partAt(state, state.selection.main.head);
const words = (source) => { const state = note(source); const one = part(state); return one && state.sliceDoc(one.from, one.to); };
const up = (source) => { const state = note(source); return written(state, step(state, part(state), true)); };
const down = (source) => { const state = note(source); return written(state, step(state, part(state), false)); };
const turn = (source, kind) => { const state = note(source); return written(state, turned(state, kind)); };

test("a part is a paragraph, an item with what is under it, a whole table, callout or code", () => {
    assert.equal(words("un\nde‸ux\n\ntrois"), "un\ndeux");
    assert.equal(words("- u‸n\n  - deux\n- trois"), "- un\n  - deux");
    assert.equal(words("- un\n  - de‸ux\n- trois"), "  - deux");
    assert.equal(words("- un\n\n  la su‸ite\n- trois"), "- un\n\n  la suite");
    assert.equal(words("a\n\n| a | b |\n| - | - |\n| ‸1 | 2 |\n\nb"), "| a | b |\n| - | - |\n| 1 | 2 |");
    assert.equal(words("> [!note]\n> - ‸a\n> - b\n\nfin"), "> [!note]\n> - a\n> - b");
    assert.equal(words("```\na\n\n‸b\n```"), "```\na\n\nb\n```");
    assert.equal(words("a\n‸\nb"), null);
    assert.equal(words("---\nti‸tre: a\n---\nb"), null);
});

test("moving by one part keeps parts apart, and the cursor on its words", () => {
    assert.equal(down("u‸n\n\ndeux\n\ntrois"), "deux\n\nu‸n\n\ntrois");
    assert.equal(up("un\n\ndeux\n\ntr‸ois"), "un\n\ntr‸ois\n\ndeux");
    assert.equal(down("# Ti‸tre\ntexte\n\nfin"), "texte\n\n# Ti‸tre\n\nfin");
    assert.equal(up("u‸n\n\ndeux"), null);
    assert.equal(down("un\n\nde‸ux"), null);
    assert.equal(up("---\na: b\n---\nu‸n"), null);
});

test("an item moves with what is under it, then out of its list", () => {
    assert.equal(down("- u‸n\n  - a\n- deux"), "- deux\n- u‸n\n  - a");
    assert.equal(up("- un\n  - a\n- de‸ux\n\nfin"), "- de‸ux\n- un\n  - a\n\nfin");
    assert.equal(down("- un\n  - ‸a\n- deux"), "- un\n- ‸a\n- deux");
    assert.equal(down("- ‸un\n\ntexte"), "texte\n\n- ‸un");
});

test("dropping a part beside another one", () => {
    const drop = (source, needle, target, after) => {
        const state = note(source);
        const at = (one) => partAt(state, source.indexOf(one));
        const spec = moved(state, at(needle), at(target), after);
        return spec && state.update(spec).state.doc.toString();
    };
    assert.equal(drop("- un\n  - a\n- deux\n  - b", "a", "b", true), "- un\n- deux\n  - b\n  - a");
    assert.equal(drop("- un\n  - a\n- deux", "un", "a", true), null, "not inside itself");
    assert.equal(drop("- un\n- deux\n\nmilieu\n\ntexte", "texte", "un", true), "- un\n- deux\n\ntexte\n\nmilieu", "a paragraph does not enter a list");
    assert.equal(drop("titre\n\n| a |\n| - |\n| 1 |\n\nfin", "| a", "fin", true), "titre\n\nfin\n\n| a |\n| - |\n| 1 |");
    assert.equal(drop("un\n\ndeux", "un", "un", false), null);
});

test("duplicating and removing", () => {
    const twice = (source) => { const state = note(source); return written(state, duplicated(state, part(state))); };
    assert.equal(twice("- u‸n\n- deux"), "- un\n- u‸n\n- deux");
    assert.equal(twice("u‸n\n\ndeux"), "un\n\nu‸n\n\ndeux");
    const without = (source) => { const state = note(source); return state.update({ changes: removal(state, part(state)) }).state.doc.toString(); };
    assert.equal(without("un\n\nde‸ux\n\ntrois"), "un\n\ntrois");
    assert.equal(without("un\n\nde‸ux"), "un");
    assert.equal(without("u‸n"), "");
    assert.equal(without("a\n# T‸\nb"), "a\n\nb", "two paragraphs stay two");
    assert.equal(without("- un\n- de‸ux\n- trois"), "- un\n- trois");
});

test("turning a part into another kind changes only the starts of its lines", () => {
    assert.equal(turn("a\n\nmon ti‸tre\n\nb", "title2"), "a\n\n## mon ti‸tre\n\nb");
    assert.equal(turn("## mon ti‸tre", "text"), "mon ti‸tre");
    assert.equal(turn("un\nde‸ux\ntrois", "title1"), "un\n# de‸ux\ntrois", "each line of a paragraph shows on its own");
    assert.equal(turn("- [x] u‸n\n  - a", "text"), "u‸n\n- a");
    assert.equal(turn("- u‸n\n  - a", "number"), "1. u‸n\n   - a");
    assert.equal(turn("- u‸n\n  - a", "task"), "- [ ] u‸n\n  - a");
    assert.equal(turn("- a\n- u‸n\n- b", "title1"), "- a\n# u‸n\n- b");
    assert.equal(turn("un\nde‸ux", "quote"), "un\n\n> de‸ux");
    assert.equal(turn("de‸ux", "callout"), "> [!note]\n> de‸ux");
    assert.equal(turn("| ‸a |\n| - |\n| 1 |", "text"), null);
    assert.equal(turn("> [!tip]+ Ti‸tre\n> texte", "text"), "Ti‸tre\ntexte");
    assert.equal(turn("> [!tip]\n> te‸xte", "text"), "te‸xte");
    assert.equal(turn("un‸", "code"), "```\nun‸\n```");
    assert.equal(turn("```js\nu‸n\n\ndeux\n```", "text"), "u‸n\n\ndeux");
    assert.equal(turn("a\n\nTi‸tre\n---\nb", "text"), "a\n\nTi‸tre\n\nb");
});

test("turning several parts at once", () => {
    const all = (source, kind) => { const state = note(source); const spec = turned(state, kind, 0, source.length); return state.update(spec).state.doc.toString(); };
    assert.equal(all("un\ndeux\n\ntrois", "bullet"), "- un\n- deux\n\n- trois");
    assert.equal(all("un\ndeux\n\ntrois", "number"), "1. un\n2. deux\n\n3. trois");
    assert.equal(all("- un\n  - deux\n- trois", "task"), "- [ ] un\n  - [ ] deux\n- [ ] trois");
    assert.equal(all("- un\n  - deux\n- trois", "number"), "1. un\n   2. deux\n3. trois");
    assert.equal(all("- un\n  - deux\n- trois", "text"), "un\n\ndeux\n\ntrois");
    assert.equal(all("- un\n  - deux\n- trois", "code"), "```\n- un\n  - deux\n- trois\n```");
    assert.equal(all("- un\n  - deux\n\ntrois", "quote"), "> - un\n>   - deux\n> \n> trois");
    assert.equal(all("un\ndeux", "quote"), "> un\n> deux");
    assert.equal(all("un\ndeux", "code"), "```\nun\ndeux\n```");
});

test("starting a part on an empty line, apart from the ones around it", () => {
    assert.equal(turn("‸", "title1"), "# ‸");
    assert.equal(turn("un\n‸", "bullet"), "un\n\n- ‸");
    assert.equal(turn("- un\n‸", "bullet"), "- un\n- ‸");
    assert.equal(turn("un\n\n‸\ndeux", "quote"), "un\n\n> ‸\n\ndeux");
    assert.equal(turn("‸", "code"), "```\n‸\n```");
    assert.equal(turn("‸", "callout"), "> [!note]\n> ‸");
    const put = (source, ...what) => { const state = note(source); return written(state, added(state, state.selection.main.head, ...what)); };
    assert.equal(put("un\n‸", "---\n"), "un\n\n---\n‸");
    assert.equal(put("un‸\n\ndeux", "---\n"), "un\n\n---\n‸\n\ndeux");
    assert.equal(put("- un\n- de‸ux\n- trois", "| a |\n| - |", 2), "- un\n- deux\n- trois\n\n| ‸a |\n| - |");
});

const MANY = `---
a: b
---
# Titre
un
deux
- a
  - b

    suite de b
  - [ ] c
- d
\t- e

1. f
2. g

| a | b |
| - | - |
| 1 | 2 |
> [!note] Vu
> - h
fin
<div>
html
</div>

\`\`\`js
x

y
\`\`\`
Souligné
---
***
dernier`;

test("whatever is moved, duplicated or turned, no word is lost and the part stays whole", () => {
    const lines = (doc) => doc.toString().split("\n").map((line) => line.trim()).filter(Boolean).sort();
    const all = lines(MANY);
    let count = 0;
    for (let at = 0; at <= MANY.length; at++) {
        const state = note(`${MANY.slice(0, at)}‸${MANY.slice(at)}`);
        const one = part(state);
        if (!one) continue;
        const words = lines(state.sliceDoc(one.from, one.to));
        for (const spec of [step(state, one, true), step(state, one, false)]) {
            if (!spec) continue;
            const after = state.update(spec).state;
            ensureSyntaxTree(after, after.doc.length, 5000);
            assert.deepEqual(lines(after.doc), all);
            const now = part(after.update({}).state);
            assert.deepEqual(lines(after.sliceDoc(now.from, now.to)), words, `${JSON.stringify(words)} moved from ${at}: ${JSON.stringify(after.doc.toString())}`);
            count++;
        }
        const twice = state.update(duplicated(state, one)).state;
        assert.deepEqual(lines(twice.doc), [...all, ...words].sort());
        assert.equal(lines(state.update({ changes: removal(state, one) }).state.doc).length, all.length - words.length);
    }
    assert.ok(count > 300);
});

test("the menu finds a command by the start of a word, without its accents", () => {
    const list = [{ name: "Titre 1", also: "h1" }, { name: "Liste numérotée" }, { name: "Liste à cocher", also: "todo" }, { name: "Tableau" }];
    const found = (typed) => matching(list, typed).map(({ name }) => name);
    assert.deepEqual(found(""), list.map(({ name }) => name));
    assert.deepEqual(found("NUMERO"), ["Liste numérotée"]);
    assert.deepEqual(found("todo"), ["Liste à cocher"]);
    assert.deepEqual(found("h1"), ["Titre 1"]);
    assert.deepEqual(found("ta"), ["Tableau"]);
    assert.deepEqual(found("titre1"), ["Titre 1"]);
    assert.deepEqual(found("bleau"), ["Tableau"]);
    assert.deepEqual(found("zz"), []);
});
