import { Handle, NodeResizer, Position, useViewportStore } from "@xyflow/react";
import { createContext, memo, useContext, useEffect, useLayoutEffect, useRef, useState } from "react";

import { useFit } from "./fit.js";
import { Markdown, safeUrl } from "./markdown.jsx";
import { LOOK, PREVIEW, RECORD, ZONE, colorOf, inkOn, isRecord, recordKey } from "./model.js";

export const CanvasContext = createContext(null);
/** What the zoom is, or was meant to be for the picture that is being made. */
export function useZoom(read) {
    const { pictureZoom } = useContext(CanvasContext);
    return useViewportStore((view) => read(pictureZoom || view.transform[2]));
}
/** Odoo disables every other button of the page while it cannot be reached. */
export const Button = (props) => <button type="button" data-available-offline="" {...props} />;
const SIDES = { top: Position.Top, right: Position.Right, bottom: Position.Bottom, left: Position.Left };

function Frame({ id, node, selected, className, children, minHeight = 40 }) {
    const { live, canWrite, editors } = useContext(CanvasContext);
    const editor = editors[id];
    const color = colorOf(node.color);
    const { shape, border, center } = node[LOOK] || {};
    // One of the six colors tints the card; a color given in full is the color of the card.
    const solid = color && node.type !== "group" && color === node.color;
    const looks = [className, selected && "is-selected", color && "has-color", solid && "is-solid", colorOf(border) && "has-border", center && "is-center", /^(ellipse|text|point)$/.test(shape) && `is-${shape}`];
    return (
        <div
            className={`uk-node ${looks.filter(Boolean).join(" ")}`}
            style={{ "--uk-color": color || undefined, "--uk-ink": solid ? inkOn(color) : undefined, "--uk-border": colorOf(border) || undefined, "--uk-editor": editor?.color, outline: editor ? "2px solid var(--uk-editor)" : undefined }}
        >
            {canWrite && shape !== "point" && (
                <NodeResizer
                    isVisible={selected}
                    minWidth={80}
                    minHeight={minHeight}
                    onResizeEnd={(_, size) =>
                        live.patch(live.nodes, id, {
                            pos: [Math.round(size.x), Math.round(size.y)],
                            size: [Math.round(size.width), Math.round(size.height)],
                        })
                    }
                />
            )}
            {editor && <span className="uk-editor">{editor.name}</span>}
            {children}
            {Object.entries(SIDES).map(([side, position]) => (
                <Handle key={side} id={side} type="source" position={position} isConnectable={canWrite} className="uk-handle" />
            ))}
        </div>
    );
}

/** A plain text field over the shared text; the caret follows remote edits. */
function TextEditor({ id, onDone }) {
    const { live } = useContext(CanvasContext);
    const field = useRef();
    const [value, setValue] = useState(() => live.text(id)?.toString() ?? "");
    const caret = useRef(null);
    useFit(field, `${value}\n`);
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
    return (
        <textarea
            ref={field}
            className="uk-textarea nodrag nowheel nopan nokey"
            value={value}
            onChange={(event) => live.writeText(id, event.target.value)}
            onBlur={onDone}
            onKeyDown={(event) => {
                event.stopPropagation();
                if (event.key === "Escape") {
                    onDone();
                }
            }}
        />
    );
}

function Note({ node, onEdit }) {
    const { t, canWrite } = useContext(CanvasContext);
    const { author } = node[LOOK] || {};
    const body = useRef();
    useFit(body, node.text || " ");
    return (
        <>
            <div ref={body} className={`uk-body ${author ? "has-author" : ""}`} onDoubleClick={onEdit}>
                {node.text ? <Markdown text={node.text} /> : canWrite && !node.color && <span className="uk-hint">{t("Double-click to write")}</span>}
            </div>
            {author && <small className="uk-author">{author}</small>}
        </>
    );
}

const TextNode = memo(function TextNode({ id, data, selected }) {
    const { canWrite, editing, setEditing } = useContext(CanvasContext);
    const isEditing = editing === id && canWrite;
    if (data.node[LOOK]?.shape === "point") {
        // The free end of a line.
        return <Frame id={id} node={data.node} selected={selected} className="uk-text" />;
    }
    return (
        <Frame id={id} node={data.node} selected={selected} className="uk-text">
            {isEditing ? (
                <TextEditor id={id} onDone={() => setEditing((current) => (current === id ? null : current))} />
            ) : (
                <Note node={data.node} onEdit={() => canWrite && setEditing(id)} />
            )}
        </Frame>
    );
});

const RecordNode = memo(function RecordNode({ id, data, selected }) {
    const { t, records, host, mismatches, applyZone, putAway, canWrite } = useContext(CanvasContext);
    const ref = data.node[RECORD];
    const record = records[recordKey(ref)];
    const mismatch = mismatches[id];
    // The first line is the link, for apps without Odoo. What someone wrote below it is theirs.
    const note = (data.node.text || "").split("\n").slice(1).join("\n").trim();
    const body = useRef();
    useFit(body, record && !record.hidden && JSON.stringify([record, note]));
    if (!record || record.hidden) {
        return (
            <Frame id={id} node={{}} selected={selected} className="uk-record is-hidden">
                <div className="uk-body">{record ? t("Not available to you") : "…"}</div>
            </Frame>
        );
    }
    return (
        <Frame id={id} node={data.node} selected={selected} className={`uk-record ${record.closed ? "is-closed" : ""}`}>
            <div ref={body} className="uk-body" data-sizes="12 34">
                <Button className="uk-title nodrag" onClick={() => host.openRecord(record)} title={t("Open")}>
                    {record.closed ? "✓ " : record.waiting ? "⏸ " : ""}
                    {record.priority > 0 && <span className="uk-star">{"★".repeat(record.priority)} </span>}
                    {record.name}
                </Button>
                {record.kind ? (
                    <div className="uk-meta"><span className="uk-stage">{record.kind}</span></div>
                ) : (
                    <div className="uk-meta">
                        <span className="uk-stage">{record.stage?.name}</span>
                        {record.deadline && <span className={record.late ? "is-late" : ""}>{record.deadline}</span>}
                        <span className="uk-users">{record.users.map((user) => user.name.split(" ")[0]).join(", ") || t("Unassigned")}</span>
                    </div>
                )}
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
                    <span>{t("Odoo says “%s”", record.stage?.name)}</span>
                    <Button onClick={() => applyZone(id, mismatch.zone, record.stage.id)}>{t("Apply here", mismatch.zone.label || "?")}</Button>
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
    const { t, live, host, canWrite, stages, zoneCounts } = useContext(CanvasContext);
    const { node } = data;
    const [editing, setEditing] = useState(false);
    const zone = node[ZONE];
    const stage = zone?.field === "stage_id" && stages.find((item) => item.id === zone.value);
    const edit = (on) => {
        setEditing(on);
        live.share({ editing: on ? id : null });
    };
    return (
        <Frame id={id} node={node} selected={selected} className={`uk-group ${zone ? "is-zone" : ""}`} minHeight={80}>
            <GroupLabel width={node.width} onDoubleClick={() => canWrite && edit(true)}>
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
                        {zone && <span className={`uk-zone-mark ${stage ? "" : "is-lost"}`} title={stage ? `${stage.name} · ${t("Project: %s", host.project)}` : t("Stage linked to this zone was not found")}>{stage ? "⇄" : "⚠"}</span>}
                        <span className="uk-group-name">{node.label || t("Untitled")}</span>
                        {zone && <span className="uk-count">{zoneCounts[id] || 0}</span>}
                    </>
                )}
            </GroupLabel>
        </Frame>
    );
});

const FileNode = memo(function FileNode({ id, data, selected }) {
    const { live } = useContext(CanvasContext);
    const { file } = data.node;
    const [source, setSource] = useState(null);
    const isImage = /\.(png|jpe?g|gif|webp)$/i.test(file || "");
    useEffect(() => {
        setSource(null);
        if (!isImage) {
            return;
        }
        let url;
        let gone = false;
        let timer;
        const load = async () => {
            const blob = url ? null : await live.image(file);
            if (gone || url) {
                return;
            }
            if (blob) {
                url = URL.createObjectURL(blob);
                setSource(url);
            } else if (blob === null) {
                setSource(false);
            } else {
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
    }, [file]);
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

// "area", not "group": React Flow draws its own frame around that name.
export const nodeTypes = { text: TextNode, record: RecordNode, area: GroupNode, file: FileNode, link: LinkNode };
export const kindOf = (node) => (isRecord(node) ? "record" : node.type === "group" ? "area" : nodeTypes[node.type] ? node.type : "text");
