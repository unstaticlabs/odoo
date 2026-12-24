import { Handle, NodeResizer, Position, useViewportStore } from "@xyflow/react";
import { Component, createContext, memo, useContext, useEffect, useLayoutEffect, useRef, useState } from "react";

import { Stroke } from "./draw.jsx";
import { useFit } from "./fit.js";
import { Markdown, safeUrl } from "./markdown.jsx";
import { LOCK, LOOK, PREVIEW, RECORD, ZONE, besideLink, colorOf, gave, inkOn, isRecord, linkedTo, react, reactions, recordKey, nextItem } from "./model.js";
import { nameOf } from "./moves.js";

export const CanvasContext = createContext(null);
/** What the zoom is, or was meant to be for the picture that is being made. */
export function useZoom(read) {
    const { pictureZoom } = useContext(CanvasContext);
    return useViewportStore((view) => read(pictureZoom || view.transform[2]));
}
/** Odoo disables every other button of the page while it cannot be reached. */
export const Button = (props) => <button type="button" data-available-offline="" {...props} />;
const SIDES = { top: Position.Top, right: Position.Right, bottom: Position.Bottom, left: Position.Left };

const Reactions = ({ id, node }) => {
    const { live, host, canWrite } = useContext(CanvasContext);
    const given = reactions(node);
    return given.length > 0 && (
        <div className="uk-reactions nodrag">
            {given.map(([emoji, names]) => (
                <Button key={emoji} title={names.join("\n")} disabled={!canWrite} aria-pressed={gave(node, host.user, emoji)} onClick={() => live.patch(live.nodes, id, react(node, host.user, emoji))}>{emoji} {names.length}</Button>
            ))}
        </div>
    );
};

function Frame({ id, node, selected, className, children, minHeight = 40 }) {
    const { live, t, canWrite, editors, addBeside } = useContext(CanvasContext);
    const editor = editors[id];
    const frame = useRef();
    const color = colorOf(node.color);
    const { shape, border, center } = node[LOOK] || {};
    // The handles of a card that is small on the screen would leave no room to choose it or move it.
    const roomy = useZoom((zoom) => shape === "point" || Math.max(node.width, node.height) * zoom >= 30);
    // One of the six colors tints the card; a color given in full is the color of the card.
    const solid = color && node.type !== "group" && color === node.color;
    const looks = [className, selected && "is-selected", color && "has-color", solid && "is-solid", colorOf(border) && "has-border", center && "is-center", /^(ellipse|diamond|text|point|pen)$/.test(shape) && `is-${shape}`];
    return (
        <div
            ref={frame}
            className={`uk-node ${looks.filter(Boolean).join(" ")}`}
            style={{ "--uk-color": color || undefined, "--uk-ink": solid ? inkOn(color) : undefined, "--uk-border": colorOf(border) || undefined, "--uk-editor": editor?.color, outline: editor ? "2px solid var(--uk-editor)" : undefined }}
        >
            {shape === "diamond" && <svg className="uk-diamond" viewBox="0 0 100 100" preserveAspectRatio="none"><path d="M50 0.5L99.5 50 50 99.5 0.5 50z" /></svg>}
            {canWrite && shape !== "point" && !node[LOCK] && (
                <NodeResizer
                    isVisible={selected && roomy}
                    keepAspectRatio={shape === "pen"}
                    minWidth={80}
                    minHeight={minHeight}
                    onResizeEnd={(_, size) => {
                        live.patch(live.nodes, id, {
                            pos: [Math.round(size.x), Math.round(size.y)],
                            size: [Math.round(size.width), Math.round(size.height)],
                        });
                        node[LOOK]?.size && requestAnimationFrame(() => grow(live, id, frame.current?.querySelector(".uk-body")));
                    }}
                />
            )}
            {editor && <span className="uk-editor">{editor.name}</span>}
            {children}
            <Reactions id={id} node={node} />
            {Object.entries(SIDES).map(([side, position]) => (
                <Handle key={side} id={side} type="source" position={position} isConnectable={canWrite} style={roomy ? undefined : { visibility: "hidden" }} className="uk-handle" title={t("Drag for an arrow, click for another card")} onClick={() => canWrite && addBeside(id, side, true)} />
            ))}
        </div>
    );
}

/** A text with a size of its own never shrinks: its card takes the height of what it says. */
function grow(live, id, box) {
    if (!box) {
        return;
    }
    const { height } = box.style;
    box.style.height = "auto";
    const needed = box.scrollHeight + 2;
    box.style.height = height;
    const [width, now] = live.nodes.get(id)?.get("size") || [];
    if (width && Math.abs(now - needed) > 1) {
        live.patch(live.nodes, id, { size: [width, needed] });
    }
}

/** A plain text field over the shared text; the caret follows remote edits. */
function TextEditor({ id, node, onDone }) {
    const { live, addBeside } = useContext(CanvasContext);
    const size = node[LOOK]?.size;
    const field = useRef();
    const [value, setValue] = useState(() => live.text(id)?.toString() ?? "");
    const caret = useRef(null);
    useFit(field, !size && `${value}\n`);
    useLayoutEffect(() => {
        size && grow(live, id, field.current);
    }, [value, size]);
    useEffect(() => {
        const text = live.text(id);
        if (!text) {
            return onDone();
        }
        const follow = (event, transaction) => {
            if (!transaction.local || transaction.origin === live.undo) {
                let { selectionStart: start, selectionEnd: end } = field.current;
                let index = 0;
                for (const part of event.delta) {
                    if (part.retain) {
                        index += part.retain;
                    } else if (part.insert) {
                        start += index <= start ? part.insert.length : 0;
                        end += index < end ? part.insert.length : 0;
                        index += part.insert.length;
                    } else {
                        start -= Math.max(0, Math.min(start - index, part.delete));
                        end -= Math.max(0, Math.min(end - index, part.delete));
                    }
                }
                caret.current = [start, end];
            }
            setValue(text.toString());
        };
        text.observe(follow);
        live.share({ editing: id });
        field.current.focus();
        field.current.setSelectionRange(value.length, value.length);
        return () => {
            text.unobserve(follow);
            live.share({ editing: null });
        };
    }, [id]);
    useLayoutEffect(() => {
        if (caret.current) {
            field.current.setSelectionRange(...caret.current);
            caret.current = null;
        }
    }, [value]);
    /** Replaces what is chosen, or `remove` characters before the caret. */
    const put = (insert, { remove = 0, around } = {}) => {
        const { selectionStart, selectionEnd: end } = field.current;
        const start = selectionStart - remove;
        const text = around ? `${around}${value.slice(start, end)}${around}` : insert;
        caret.current = around ? [start + around.length, end + around.length] : [start + text.length, start + text.length];
        live.writeText(id, value.slice(0, start) + text + value.slice(end));
    };
    return (
        <textarea
            ref={field}
            style={size ? { fontSize: size } : undefined}
            className="uk-textarea nodrag nowheel nopan nokey"
            value={value}
            onChange={(event) => live.writeText(id, event.target.value)}
            onBlur={onDone}
            onKeyDown={(event) => {
                event.stopPropagation();
                const { selectionStart, selectionEnd } = field.current;
                const [command, key] = [event.metaKey || event.ctrlKey, event.key.toLowerCase()];
                const item = key === "enter" && !command && !event.shiftKey && !event.nativeEvent.isComposing && selectionStart === selectionEnd && nextItem(value.slice(0, selectionStart));
                if (key === "escape") {
                    onDone();
                } else if (command && key === "enter") {
                    event.preventDefault();
                    onDone();
                    addBeside(id, "right");
                } else if (command && (key === "b" || key === "i")) {
                    event.preventDefault();
                    put("", { around: key === "b" ? "**" : "*" });
                } else if (item) {
                    event.preventDefault();
                    put(item.insert, item);
                }
            }}
        />
    );
}

function Note({ node, onEdit, onShown }) {
    const { t, canWrite } = useContext(CanvasContext);
    const { author, size } = node[LOOK] || {};
    const body = useRef();
    useFit(body, !size && (node.text || " "));
    useLayoutEffect(() => onShown(body.current), []);
    return (
        <>
            <div ref={body} className={`uk-body ${author ? "has-author" : ""}`} style={size ? { fontSize: size } : undefined} onDoubleClick={onEdit}>
                {node.text ? <Markdown text={node.text} /> : canWrite && !node.color && <span className="uk-hint">{t("Double-click to write")}</span>}
            </div>
            {author && <small className="uk-author">{author}</small>}
        </>
    );
}

const TextNode = memo(function TextNode({ id, data, selected }) {
    const { live, canWrite, editing, setEditing } = useContext(CanvasContext);
    const { shape, line, box, width, size } = data.node[LOOK] || {};
    // Somebody may lock the card meanwhile: who writes on it finishes.
    const isEditing = editing === id && canWrite;
    const written = useRef(false);
    if (shape === "point" || shape === "pen") {
        // The free end of a line, or what somebody drew by hand.
        return <Frame id={id} node={data.node} selected={selected} className="uk-text" minHeight={10}>{shape === "pen" && <Stroke {...{ line, box, width }} />}</Frame>;
    }
    return (
        <Frame id={id} node={data.node} selected={selected} className="uk-text">
            {isEditing ? (
                <TextEditor id={id} node={data.node} onDone={() => {
                    written.current = true;
                    setEditing((current) => (current === id ? null : current));
                }} />
            ) : (
                <Note
                    node={data.node}
                    onEdit={() => canWrite && !data.node[LOCK] && setEditing(id)}
                    onShown={(body) => {
                        // A heading is taller than the line it was written on.
                        written.current && size && grow(live, id, body);
                        written.current = false;
                    }}
                />
            )}
        </Frame>
    );
});

/** What a task card says: its title, then where it stands. Without `onOpen` the title is not a button. */
export function TaskBody({ record, t, onOpen }) {
    const Title = onOpen ? Button : "div";
    return (
        <>
            <Title className={`uk-title ${onOpen ? "nodrag" : ""}`} onClick={onOpen} title={onOpen ? t("Open") : record.name}>
                {record.closed ? "✓ " : record.waiting ? "⏸ " : ""}
                {record.priority > 0 && <span className="uk-star">{"★".repeat(record.priority)} </span>}
                {record.name}
            </Title>
            {record.kind ? (
                <div className="uk-meta"><span className="uk-stage">{record.kind}</span></div>
            ) : (
                <div className="uk-meta">
                    {record.stage && <span className="uk-stage">{record.stage.name}</span>}
                    {record.deadline && <span className={record.late ? "is-late" : ""}>{new Date(record.deadline).toLocaleDateString(undefined, { dateStyle: "medium", timeZone: "UTC" })}</span>}
                    <span className="uk-users">{record.users.map((user) => user.name.split(" ")[0]).join(", ") || t("Unassigned")}</span>
                </div>
            )}
        </>
    );
}

const RecordNode = memo(function RecordNode({ id, data, selected, width, height }) {
    const { t, records, openRecord, mismatches, applyZone, putAway, canWrite } = useContext(CanvasContext);
    const ref = data.node[RECORD];
    const record = records[recordKey(ref)];
    const mismatch = mismatches[id];
    const note = besideLink(data.node);
    const body = useRef();
    useFit(body, record && !record.hidden && JSON.stringify([record, note]));
    if (!record || record.hidden) {
        return (
            <Frame id={id} node={{ width, height }} selected={selected} className="uk-record is-hidden">
                <div className="uk-body">{record ? t("Not available to you") : "…"}</div>
            </Frame>
        );
    }
    return (
        <Frame id={id} node={data.node} selected={selected} className={`uk-record ${record.closed ? "is-closed" : ""}`}>
            <div ref={body} className="uk-body" data-sizes="12 34">
                <TaskBody record={record} t={t} onOpen={() => openRecord(record)} />
                {note && <div className="uk-note"><Markdown text={note} /></div>}
                {record.fields?.length > 0 && (
                    <dl className="uk-fields">
                        {record.fields.map(({ label, value }) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
                    </dl>
                )}
                {record.excerpt && <div className="uk-excerpt">{record.excerpt}</div>}
            </div>
            {mismatch && canWrite && (
                <div className="uk-mismatch nodrag">
                    <span>{t("Odoo says “%s”", nameOf(record, mismatch.zone[ZONE].field, t))}</span>
                    <Button onClick={() => applyZone(id, mismatch.zone, record)}>{t("Apply here", mismatch.zone.label || "?")}</Button>
                    {mismatch.home && <Button onClick={() => putAway(id, mismatch.home)}>{t("Put away")}</Button>}
                </div>
            )}
        </Frame>
    );
});

/** As large on the screen at every zoom, and never wider than the zone. */
function GroupLabel({ width, ...props }) {
    const zoom = useZoom((zoom) => zoom);
    // From very far, a small zone has no room for its name.
    return width * zoom > 45 && <div className="uk-group-label" style={{ transform: `scale(${1 / zoom})`, maxWidth: `${zoom * 100}%` }} {...props} />;
}

const GroupNode = memo(function GroupNode({ id, data, selected }) {
    const { t, live, host, canWrite, links, zoneCounts } = useContext(CanvasContext);
    const { node } = data;
    const [editing, setEditing] = useState(false);
    const zone = node[ZONE];
    const link = links.find((one) => linkedTo(zone, one));
    const edit = (on) => {
        setEditing(on);
        live.share({ editing: on ? id : null });
    };
    return (
        <Frame id={id} node={node} selected={selected} className={`uk-group ${zone ? "is-zone" : ""}`} minHeight={80}>
            <GroupLabel width={node.width} onDoubleClick={() => canWrite && !node[LOCK] && edit(true)}>
                {editing ? (
                    <input
                        className="nodrag"
                        autoFocus
                        defaultValue={node.label || ""}
                        onChange={(event) => live.patch(live.nodes, id, { label: event.target.value })}
                        onBlur={() => edit(false)}
                        onKeyDown={(event) => {
                            event.stopPropagation();
                            if (event.key === "Enter") {
                                event.target.blur();
                            }
                        }}
                    />
                ) : (
                    <>
                        {zone && <span className={`uk-zone-mark ${link ? "" : "is-lost"}`} title={link ? t(link.field === "stage_id" ? "Stage “%s” of %s" : "Milestone “%s” of %s", link.name, host.project) : t("The stage or milestone of this zone was not found")}>{link ? "⇄" : "⚠"}</span>}
                        <span className="uk-group-name">{node.label || t("Untitled")}</span>
                        {zone && <span className="uk-count">{zoneCounts[id] || 0}</span>}
                    </>
                )}
            </GroupLabel>
        </Frame>
    );
});

const FileNode = memo(function FileNode({ id, data, selected }) {
    const { live, version } = useContext(CanvasContext);
    const { file } = data.node;
    const [source, setSource] = useState(null);
    const isImage = /\.(png|jpe?g|gif|webp)$/i.test(file || "");
    const last = useRef();
    useEffect(() => {
        // In another version it is most often the same image: the one on the screen stays until the answer.
        last.current === file || setSource(null);
        last.current = file;
        if (!isImage) {
            return;
        }
        let url;
        let gone = false;
        let timer;
        const load = async () => {
            const blob = url ? null : await live.image(file, version);
            if (gone || url) {
                return;
            }
            if (blob) {
                url = URL.createObjectURL(blob);
                setSource(url);
            } else if (blob === null) {
                setSource(false);
            } else {
                setSource(null);
                clearTimeout(timer);
                timer = setTimeout(load, 10000);
            }
        };
        // Added offline by someone, it arrives after its card.
        const arrived = (path = file) => path === file && load();
        live.imageListeners.add(arrived);
        load();
        return () => {
            gone = true;
            clearTimeout(timer);
            live.imageListeners.delete(arrived);
            url && URL.revokeObjectURL(url);
        };
    }, [file, version]);
    return (
        <Frame id={id} node={data.node} selected={selected} className={source ? "uk-image" : "uk-file"}>
            {source ? <img src={source} alt={file.split("/").pop()} draggable={false} /> : <div className="uk-body" aria-busy={isImage && source === null}>📄 <span className="uk-wikilink nodrag" data-note={file}>{(file || "").split("/").pop().replace(/\.md$/, "")}</span></div>}
        </Frame>
    );
});

const LinkNode = memo(function LinkNode({ id, data, selected }) {
    const { url = "", [PREVIEW]: preview = {} } = data.node;
    const [lost, setLost] = useState(null);
    const address = url.replace(/^https?:\/\/(www\.)?/i, "");
    const body = useRef();
    const image = preview.image !== lost && /^https?:/i.test(preview.image || "") && preview.image;
    useFit(body, !image && data.node);
    return (
        <Frame id={id} node={data.node} selected={selected} className={`uk-link ${image ? "" : "is-plain"}`}>
            {image && <img src={image} alt="" draggable={false} loading="lazy" referrerPolicy="no-referrer" onError={() => setLost(image)} />}
            <div ref={body} className="uk-body" data-sizes="12 24">
                <a className="uk-title nodrag" href={safeUrl(url) || undefined} target="_blank" rel="noopener noreferrer" title={url}>{preview.title || address.slice(0, 80)}</a>
                {preview.text && <div className="uk-excerpt">{preview.text}</div>}
                <small>🔗 {preview.text ? preview.site || address.split(/[/?#]/)[0] : address.slice(0, 80)}</small>
            </div>
        </Frame>
    );
});

/** Any app may have written the file: what cannot be drawn does not take the rest of the canvas away. */
export class Safe extends Component {
    state = {};
    static getDerivedStateFromError() {
        return { broken: true };
    }
    componentDidUpdate({ of }) {
        this.state.broken && of !== this.props.of && this.setState({ broken: false });
    }
    render() {
        return this.state.broken ? this.props.otherwise : this.props.children;
    }
}

const safe = (Card) =>
    memo(function SafeCard(props) {
        const { t } = useContext(CanvasContext);
        const plain = <Frame id={props.id} node={{ width: props.width, height: props.height }} selected={props.selected} className="uk-text"><div className="uk-body">{t("This card cannot be shown.")}</div></Frame>;
        return <Safe of={props.data.node} otherwise={plain}><Card {...props} /></Safe>;
    });

// "area", not "group": React Flow draws its own frame around that name.
export const nodeTypes = { text: safe(TextNode), record: safe(RecordNode), area: safe(GroupNode), file: safe(FileNode), link: safe(LinkNode) };
export const kindOf = (node) => (isRecord(node) ? "record" : node.type === "group" ? "area" : nodeTypes[node.type] ? node.type : "text");
