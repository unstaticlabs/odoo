import assert from "node:assert/strict";
import { test } from "node:test";

import { ensureSyntaxTree } from "@codemirror/language";
import { EditorState, Text } from "@codemirror/state";

import { blocks } from "../src/note/blocks.js";
import { markdown, properties } from "../src/note/language.js";
import { alignments, callout, cells, destination, dimensions, wikilink } from "../src/note/links.js";
import { decorate } from "../src/note/preview.js";
import { recordLink } from "../src/note/record.js";
import { context, focused, shown } from "../src/note/state.js";
import { continuation, wrap } from "../src/note/write.js";

const lookups = { note: (name) => (name === "Absente" ? null : { id: 1, name }), image: (path) => (path === "absente.png" ? null : undefined), load() {}, size() {} };
const note = (doc, more = [], host = {}) => {
    const state = EditorState.create({ doc, extensions: [context.of({ t: (words) => words, host, lookups }), markdown, shown, blocks, ...more] });
    ensureSyntaxTree(state, state.doc.length, 5000);
    return state.update({}).state;
};
const writing = (state, at, head = at) => state.update({ effects: focused.of(true), selection: { anchor: at, head } }).state;

/** What a person sees: hidden source left out, a drawn block or widget as ‹Name›. */
function seen(state) {
    const { doc } = state;
    const out = [];
    for (const set of [state.field(blocks).deco, decorate(state, 0, doc.length)]) {
        set.between(0, doc.length, (from, to, { spec, point }) => { if (point && to > from) out.push({ from, to, name: spec.widget ? spec.widget.text && spec.widget.constructor.name === "Words" ? spec.widget.text : `‹${spec.widget.constructor.name}›` : "" }); });
    }
    let text = "", at = 0;
    for (const { from, to, name } of out.sort((a, b) => a.from - b.from || b.to - a.to)) {
        if (from < at) continue;
        text += state.sliceDoc(at, from) + name;
        at = to;
    }
    return text + state.sliceDoc(at);
}

test("a wikilink says where it leads and what shows", () => {
    const words = (source) => { const link = wikilink(source); return [link.target, link.note, link.words ?? source.slice(link.from, link.to)]; };
    assert.deepEqual(words("[[Verre]]"), ["Verre", "Verre", "Verre"]);
    assert.deepEqual(words("[[Dossier/Verre|le verre]]"), ["Dossier/Verre", "Dossier/Verre", "le verre"]);
    assert.deepEqual(words("[[Verre#Prix]]"), ["Verre#Prix", "Verre", "Verre > Prix"]);
    assert.deepEqual(words("[[Verre#^bloc-1]]"), ["Verre#^bloc-1", "Verre", "Verre"]);
    assert.deepEqual(words("[[#Prix]]"), ["#Prix", "", "Prix"]);
    assert.deepEqual(words("[[Verre\\|dans un tableau]]"), ["Verre", "Verre", "dans un tableau"]);
    assert.deepEqual(words("[[Verre|]]"), ["Verre", "Verre", "Verre"]);
    assert.equal(wikilink("![[plan.png|300]]").embed, true);
    assert.deepEqual(dimensions("300x200"), { alt: "", width: 300, height: 200 });
    assert.deepEqual(dimensions("Le plan|300"), { alt: "Le plan", width: 300, height: 0 });
    assert.deepEqual(dimensions("Plan 2"), { alt: "Plan 2", width: 0, height: 0 });
});

test("a Markdown link leads to the web, to a file, or nowhere", () => {
    assert.deepEqual(destination("https://example.org/a"), { href: "https://example.org/a" });
    assert.deepEqual(destination("www.example.org"), { href: "https://www.example.org" });
    assert.deepEqual(destination("camille@example.org"), { href: "mailto:camille@example.org" });
    assert.deepEqual(destination("obsidian://open?file=a"), { href: "obsidian://open?file=a" });
    assert.deepEqual(destination("Dossier/Ma%20note.md#Fin"), { target: "Dossier/Ma note.md#Fin" });
    assert.deepEqual(destination("<../Ma frise.canvas>"), { target: "../Ma frise.canvas" });
    assert.deepEqual(destination("#Mise%20en%20route"), { target: "#Mise en route" });
    for (const url of ["#", "javascript:alert(1)", " JavaScript:alert(1)", "data:text/html,x", "file:///etc/hosts", "vbscript:x.md", "/absolu.md", "plan.pdf", "https://"]) assert.equal(destination(url), null, url);
});

test("callouts and table rows", () => {
    assert.deepEqual(callout("> [!WARNING]- Fragile"), { type: "Warning", folded: true, from: 2, to: 14, title: "Fragile" });
    assert.equal(callout("> [!note]+").folded, false);
    assert.equal(callout("> [!note]").folded, null);
    assert.equal(callout("> [lien](a.md)"), null);
    const texts = (row) => cells(row).map(({ from, to }) => row.slice(from, to));
    assert.deepEqual(texts("| a | b \\| c |  |"), ["a", "b \\| c", ""]);
    assert.deepEqual(texts("a | b"), ["a", "b"]);
    assert.deepEqual(texts("|é|  👍 |"), ["é", "👍"]);
    assert.deepEqual(alignments("| :-- | :-: | --: | --- |"), ["left", "center", "right", ""]);
});

test("properties need both of their lines", () => {
    const at = (source) => properties(Text.of(source.split("\n")));
    assert.deepEqual(at("---\na: [cassé\n---\ntexte"), { from: 0, to: 17 });
    assert.equal(at("---\na: b\ntexte"), null);
    assert.equal(at("\n---\na: b\n---"), null);
});

test("the marks hide, except on the line being written", () => {
    const state = note("# Titre\n\nDu **gras**, *penché*, ~~barré~~, ==vu== et `code`.\n\nVoir [[Verre|le verre]] et [site](https://example.org).");
    assert.equal(seen(state), "Titre\n\nDu gras, penché, barré, vu et code.\n\nVoir le verre et site.");
    assert.equal(seen(writing(state, 3)), "# Titre\n\nDu gras, penché, barré, vu et code.\n\nVoir le verre et site.");
    assert.match(seen(writing(state, 12)), /^Titre\n\nDu \*\*gras\*\*, \*penché\*, ~~barré~~, ==vu== et `code`\.\n\nVoir le verre/);
    assert.match(seen(writing(state, 0, state.doc.length)), /^# Titre[^]*\*\*gras\*\*[^]*\[\[Verre\|le verre\]\]/);
});

test("read only shows everything drawn, whatever the cursor does", () => {
    const state = note("# Titre\n- [ ] tâche", [EditorState.readOnly.of(true)]);
    assert.equal(seen(writing(state, 2)), "Titre\n‹Checkbox› tâche");
});

test("lists, quotes, callouts and code", () => {
    assert.equal(seen(note("- un\n  - deux\n1. trois\n- [x] fait")), "• un\n  • deux\n1. trois\n‹Checkbox› fait");
    assert.equal(seen(note("> cité\n> encore")), "cité\nencore");
    assert.equal(seen(note("> [!note]\n> texte")), "Note\ntexte");
    assert.equal(seen(note("> [!tip]- Astuce\n> caché\n\nfin")), "Astuce\n\nfin");
    assert.equal(seen(note("```js\n[[a]] **b**\n```")), "\n[[a]] **b**\n");
    assert.match(seen(writing(note("```js\n[[a]]\n```"), 8)), /^```js\n\[\[a\]\]\n```$/);
});

test("tables and properties are drawn as blocks, their source under the cursor", () => {
    const source = "---\na: b\n---\n\n| a | b |\n| - | - |\n| 1 | 2 |\n\nfin";
    assert.equal(seen(note(source)), "\n\n‹TableWidget›\n\nfin");
    assert.equal(seen(writing(note(source), 20)), "\n\n| a | b |\n| - | - |\n| 1 | 2 |\n\nfin");
    assert.equal(seen(writing(note(source), 5)), "---\na: b\n---\n\n‹TableWidget›\n\nfin");
});

test("what is not supported stays as it is written", () => {
    for (const source of [
        '<div onclick="x()">**a**</div>', "<b>a</b>", "<% tp.date.now(*a*) %>", "%% [[a]] %%", "$a*b*c$", "note[^1]", "[^1]: pied", "[x](javascript:alert(1))",
        "![[absente.png]]", "fin ^bloc-1", "[a][b]", "![](https://example.org/a.png)",
    ]) assert.equal(seen(note(source)), source);
    assert.equal(seen(note("`[[a]]`")), "[[a]]");
});

test("a record shows in place of its link, in full when the link is alone on its line", () => {
    const url = "https://odoo.example.org/odoo/sales/12";
    const host = { isRecord: (one) => one.startsWith("https://odoo.example.org/"), record() {} };
    const state = note(`# T\n\n[S12](${url})\n\n${url}\n\nVoir [S12](${url}), ${url} et [a](https://example.org).\n\n- [S12](${url})`, [], host);
    assert.equal(seen(state), "T\n\n‹RecordWidget›\n\n‹RecordWidget›\n\nVoir ‹RecordWidget›, ‹RecordWidget› et a.\n\n• ‹RecordWidget›");
    const at = state.doc.toString().indexOf("Voir") + 5;
    assert.match(seen(writing(state, at)), /Voir ‹RecordWidget›, ‹RecordWidget› et \[a\]/, "beside it, it stays one thing");
    assert.match(seen(writing(state, at + 3)), /Voir \[S12\]\(https:\/\/odoo.example.org\/odoo\/sales\/12\), ‹RecordWidget› et/);
    assert.match(seen(writing(state, 6)), /^T\n\n\[S12\]\(https/);
    assert.equal(seen(note(`[S12](${url})`)), "S12", "a plain link when the host draws no record");
    const parsed = note(recordLink("Devis [A]\nn° 3", `${url}?a=(b)`), [], host);
    assert.equal(seen(parsed), "‹RecordWidget›");
    assert.equal(parsed.doc.toString(), `[Devis \\[A\\] n° 3](${url}?a=%28b%29)`);
});

test("a table keeps its drawing while the text around it changes", () => {
    let state = note("avant\n\n| a | b |\n| - | - |\n| 1 | 2 |\n");
    const drawing = (one) => { let found; one.field(blocks).deco.between(0, one.doc.length, (from, to, { spec }) => { found = { from, widget: spec.widget }; }); return found; };
    const first = drawing(state);
    state = state.update({ changes: { from: 0, insert: "xx " } }).state;
    assert.equal(drawing(state).from, first.from + 3);
    assert.ok(drawing(state).widget.eq(first.widget));
    state = state.update({ changes: { from: state.doc.toString().indexOf("1"), insert: "9" } }).state;
    assert.equal(drawing(state).widget.eq(first.widget), false);
});

const CORPUS = `---
titre: Choix du verre
tags: [lampe, "é"]
---
# Choix

Nous **prenons** le ==verre== [[Verre#Prix|opalin]], ~~pas~~ *le* \`clair [[x]]\`. ^bloc

> [!warning]- Fragile
> - [ ] gants
> | a | b |
> | - | - |
> | [[c\\|d]] | \`e\` |

| x |  |
| :-: | - |
| **y** | z |

\`\`\`dataview
LIST FROM [[Verre]]
\`\`\`

- un
\t- deux
    - [x] trois
10. dix

<details><summary>**HTML**</summary></details>
<% tp.file.cursor() %> 👩‍👩‍👧 e\u0301te\u0301 \\*x\\* [a](b.md) ![[plan.png|30]] https://example.org/a
Souligné
---
***
`;

test("opening, moving the cursor everywhere and leaving never change a byte", () => {
    let state = note(CORPUS);
    const check = () => { assert.equal(state.doc.toString(), CORPUS); decorate(state, 0, state.doc.length); };
    check();
    for (let at = 0; at <= CORPUS.length; at++) {
        const tr = state.update({ effects: focused.of(true), selection: { anchor: at } });
        assert.equal(tr.docChanged, false);
        state = tr.state;
        check();
    }
    state = state.update({ effects: focused.of(false) }).state;
    check();
});

test("Enter goes on with a list, a task or a quote", () => {
    const next = (line) => continuation(line)?.next;
    assert.equal(next("- un"), "- ");
    assert.equal(next("\t9) neuf"), "\t10) ");
    assert.equal(next("> * [x] fait"), "> * [ ] ");
    assert.equal(next("> cité"), "> ");
    assert.equal(next("texte"), undefined);
    assert.equal(next("-pas une liste"), undefined);
    assert.equal(continuation("- ").empty, true);
    assert.equal(continuation("- [ ] ").empty, true);
    assert.equal(continuation("> ").empty, true);
});

test("bold is put on and taken off", () => {
    const run = (source, from, to) => {
        let state = writing(note(source), from, to);
        wrap("StrongEmphasis", "**")({ state, dispatch: (tr) => { state = tr.state; } });
        return state.doc.toString();
    };
    assert.equal(run("un mot ici", 3, 6), "un **mot** ici");
    assert.equal(run("un mot ici", 4, 4), "un **mot** ici");
    assert.equal(run("un **mot** ici", 6, 6), "un mot ici");
    assert.equal(run("- un\n- deux", 0, 11), "- **un**\n- **deux**");
    assert.equal(run("", 0, 0), "****");
});
