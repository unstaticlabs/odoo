// A small, safe Markdown view: it only builds elements, never HTML strings.
const INLINE = /(`[^`]+`)|(!?\[\[[^\]]+\]\])|(\[[^\]]+\]\([^)\s]+\))|(\*\*[^*]+\*\*)|(~~[^~]+~~)|(==[^=]+==)|((?:\*[^*\s][^*]*\*)|(?:(?<![\p{L}\p{N}_])_[^_\s][^_]*_(?![\p{L}\p{N}_])))|(https?:\/\/[^\s)]+)/gu;

export const safeUrl = (url) => (/^(https?:|mailto:|obsidian:)/i.test(url) ? url : null);

function link(label, url, key) {
    const href = safeUrl(url);
    return href ? <a key={key} className="nodrag" href={href} target="_blank" rel="noopener noreferrer">{label}</a> : label;
}

/** A line may also end after a slash, as in "Teasers/Trailers". */
const words = (text, key) => text.split(/(?<=[^\s/]{3}\/)(?=[^\s/]{3})/).flatMap((part, index) => (index ? [<wbr key={`${key}/${index}`} />, part] : [part]));

export function inline(text) {
    const parts = [];
    let last = 0;
    for (const match of text.matchAll(INLINE)) {
        const [token] = match;
        const key = match.index;
        parts.push(...words(text.slice(last, match.index), last));
        last = match.index + token.length;
        if (match[1]) {
            parts.push(<code key={key}>{token.slice(1, -1)}</code>);
        } else if (match[2]) {
            const [target, alias] = token.replace(/^!?\[\[|\]\]$/g, "").split("|");
            parts.push(<span key={key} className="uk-wikilink nodrag" data-note={target} title={target}>{alias || target.split("/").pop()}</span>);
        } else if (match[3]) {
            const [, label, url] = token.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
            parts.push(link(label, url, key));
        } else if (match[4]) {
            parts.push(<strong key={key}>{words(token.slice(2, -2), key)}</strong>);
        } else if (match[5]) {
            parts.push(<del key={key}>{words(token.slice(2, -2), key)}</del>);
        } else if (match[6]) {
            parts.push(<mark key={key}>{words(token.slice(2, -2), key)}</mark>);
        } else if (match[7]) {
            parts.push(<em key={key}>{words(token.slice(1, -1), key)}</em>);
        } else {
            parts.push(link(token.replace(/^https?:\/\/(www\.)?/, "").slice(0, 60), token, key));
        }
    }
    parts.push(...words(text.slice(last), last));
    return parts;
}

export function Markdown({ text }) {
    return text.split("\n").map((line, index) => {
        const heading = line.match(/^(#{1,6})\s+(.*)/);
        const item = line.match(/^(\s*)([-*+]|\d+\.)\s+(?:\[([ xX])\]\s+)?(.*)/);
        if (heading) {
            return <div key={index} className={`uk-h uk-h${Math.min(heading[1].length, 4)}`}>{inline(heading[2])}</div>;
        }
        if (item) {
            const box = item[3] !== undefined ? (item[3] === " " ? "☐" : "☑") : /\d/.test(item[2]) ? item[2] : "•";
            return (
                <div key={index} className="uk-li" style={{ paddingLeft: item[1].length * 6 }}>
                    <span>{box}</span>
                    <div>{inline(item[4])}</div>
                </div>
            );
        }
        if (line.startsWith("> ")) {
            return <blockquote key={index}>{inline(line.slice(2))}</blockquote>;
        }
        return <div key={index} className="uk-p">{line ? inline(line) : "\u00a0"}</div>;
    });
}
