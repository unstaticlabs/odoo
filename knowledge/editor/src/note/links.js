// What a link says: read from its source, without the editor.
const IMAGE = /\.(?:png|jpe?g|gif|svg|webp|avif|bmp)$/i;

export const isImage = (path) => IMAGE.test(path);

/** `[[Target#Heading|Alias]]`, or `![[...]]`. `from` and `to` bound the words that show. */
export function wikilink(source) {
    const embed = source[0] === "!";
    const start = embed ? 3 : 2;
    const inner = source.slice(start, -2);
    // Inside a table, the bar is written `\|`.
    const bar = /\\?\|/.exec(inner);
    const target = (bar ? inner.slice(0, bar.index) : inner).trim();
    const alias = bar ? inner.slice(bar.index + bar[0].length) : "";
    const named = !!alias.trim();
    return {
        embed,
        target,
        note: target.split("#")[0].trim(),
        alias,
        from: named ? start + bar.index + bar[0].length : start,
        to: named ? source.length - 2 : start + (bar ? bar.index : inner.length),
        words: named ? null : words(target),
    };
}

/** What shows for a target that points inside a note, as in Obsidian; null when it shows as written. */
function words(target) {
    if (!target.includes("#")) return null;
    const [note, ...parts] = target.split("#").map((part) => part.trim());
    const headings = parts.filter((part) => part && !part.startsWith("^"));
    return [note, ...headings].filter(Boolean).join(" > ") || target;
}

/** `300`, `300x200` or `alt|300` after the bar of an image. */
export function dimensions(alias) {
    const [, alt, width, height] = /^(?:(.*?)\\?\|)?\s*(\d+)(?:x(\d+))?\s*$/.exec(alias) || [, alias, 0, 0];
    return { alt: alt || "", width: Number(width) || 0, height: Number(height) || 0 };
}

/** Where a Markdown link leads: a web address, a file of the space, a heading of this note, or nowhere (null). */
export function destination(url) {
    const plain = url.replace(/^<(.*)>$/, "$1").trim();
    const href = /^www\./i.test(plain) ? `https://${plain}` : /^[\w.+-]+@[\w.-]+$/.test(plain) ? `mailto:${plain}` : plain;
    if (/^(?:https?|mailto|obsidian):/i.test(href)) return URL.canParse(href) ? { href } : null;
    if (/^(?:[a-z][a-z\d+.-]*:|\/)/i.test(plain)) return null;
    const path = decoded(plain);
    if (path.startsWith("#")) return path.length > 1 ? { target: path } : null;
    return /\.(?:md|canvas)(?:#.*)?$/i.test(path) ? { target: path } : null;
}

export function decoded(path) {
    try { return decodeURIComponent(path); } catch { return path; }
}

/** `> [!type]- Title`, from the first `>`. `folded` is null when the callout does not fold. */
export function callout(line) {
    const found = /^>[ \t]?\[!([^\]\s][^\]]*)\]([+-]?)[ \t]*/.exec(line);
    if (!found) return null;
    const type = found[1].trim();
    return {
        type: type[0].toUpperCase() + type.slice(1).toLowerCase(),
        folded: found[2] ? found[2] === "-" : null,
        from: found[0].indexOf("["),
        to: found[0].length,
        title: line.slice(found[0].length).trim(),
    };
}

/** The cells of one table row, empty ones included, without the spaces around their text. */
export function cells(row) {
    const bars = [];
    for (let at = 0; at < row.length; at++) {
        if (row[at] === "\\") at++;
        else if (row[at] === "|") bars.push(at);
    }
    const edges = [-1, ...bars, row.length];
    const all = edges.slice(1).map((to, index) => {
        const from = edges[index] + 1;
        const text = row.slice(from, to);
        const start = text.trim() ? from + text.search(/\S/) : Math.min(from + 1, to);
        return { from: start, to: start + text.trim().length };
    });
    // The bars at both ends of a row close it: nothing is written outside them.
    if (bars.length && !row.slice(0, bars[0]).trim()) all.shift();
    if (bars.length && !row.slice(bars.at(-1) + 1).trim()) all.pop();
    return all;
}

export const alignments = (row) => cells(row).map(({ from, to }) => {
    const text = row.slice(from, to);
    return text.endsWith(":") ? (text.startsWith(":") ? "center" : "right") : text.startsWith(":") ? "left" : "";
});

export const isAddress = (text) => /^https?:\/\/\S+$/i.test(text) && URL.canParse(text);
