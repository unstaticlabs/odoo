// The Markdown of a note: CommonMark, GitHub's tables, tasks and strikethrough,
// and what Obsidian adds. @codemirror/lang-markdown is left out: it brings the
// HTML, CSS and JavaScript parsers, and no HTML is ever read here.
import { Language, defineLanguageFacet, languageDataProp } from "@codemirror/language";
import { Autolink, Strikethrough, Table, TaskList, parser } from "@lezer/markdown";

const marks = { resolve: "Highlight", mark: "HighlightMark" };
const near = (cx, pos, length = 4000) => cx.slice(pos, Math.min(cx.end, pos + length));

const Highlight = {
    defineNodes: ["Highlight", "HighlightMark"],
    parseInline: [{
        name: "Highlight",
        parse(cx, next, pos) {
            if (next !== 61 /* = */ || cx.char(pos + 1) !== 61 || cx.char(pos + 2) === 61 || cx.char(pos - 1) === 61) return -1;
            const before = /\S/.test(cx.slice(pos - 1, pos)), after = /\S/.test(cx.slice(pos + 2, pos + 3));
            return cx.addDelimiter(marks, pos, pos + 2, after, before);
        },
        after: "Emphasis",
    }],
};

const WikiLink = {
    defineNodes: ["WikiLink"],
    parseInline: [{
        name: "WikiLink",
        parse(cx, next, pos) {
            if (next !== 91 /* [ */ && next !== 33 /* ! */) return -1;
            const found = /^!?\[\[[^[\]\n]+\]\]/.exec(near(cx, pos));
            return found ? cx.addElement(cx.elt("WikiLink", pos, pos + found[0].length)) : -1;
        },
        before: "Link",
    }],
};

// Templater, comments and mathematics: their own signs are not Markdown marks.
const Verbatim = {
    defineNodes: ["Verbatim", "Remark", "BlockId"],
    parseInline: [{
        name: "Verbatim",
        parse(cx, next, pos) {
            if (next === 94 /* ^ */) {
                const id = /^\^[\w-]+(?=[ \t]*(?:\n|$))/.exec(near(cx, pos));
                return id && !/\S/.test(cx.slice(pos - 1, pos)) ? cx.addElement(cx.elt("BlockId", pos, pos + id[0].length)) : -1;
            }
            if (next !== 60 /* < */ && next !== 37 /* % */ && next !== 36 /* $ */) return -1;
            const found = /^(?:<%[\s\S]*?%>|%%[\s\S]*?%%|\$\$[\s\S]+?\$\$|\$(?!\s)[^$\n]*[^$\s]\$(?!\d))/.exec(near(cx, pos));
            return found ? cx.addElement(cx.elt(next === 37 ? "Remark" : "Verbatim", pos, pos + found[0].length)) : -1;
        },
        before: "Escape",
    }],
};

const data = defineLanguageFacet();
export const markdown = new Language(
    data,
    parser.configure([Table, TaskList, Strikethrough, Autolink, Highlight, WikiLink, Verbatim, { props: [languageDataProp.add({ Document: data })] }]),
    [],
    "markdown"
);

/** The properties at the very start of a note, or null. Without their last `---` they are ordinary text. */
export function properties(doc) {
    if (doc.line(1).text.trimEnd() !== "---") return null;
    for (let number = 2; number <= Math.min(doc.lines, 2000); number++) {
        const line = doc.line(number);
        if (line.text.trimEnd() === "---") return { from: 0, to: line.to };
    }
    return null;
}
