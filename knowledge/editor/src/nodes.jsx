import { Handle, NodeResizer, Position } from "@xyflow/react";
import { createContext, memo, useContext, useEffect, useLayoutEffect, useRef, useState } from "react";

import { Markdown, safeUrl } from "./markdown.jsx";
import { PREVIEW, RECORD, ZONE, colorOf, isRecord, recordKey } from "./model.js";

export const CanvasContext = createContext(null);
/** Odoo disables every other button of the page while it cannot be reached. */
export const Button = (props) => <button type="button" data-available-offline="" {...props} />;
const SIDES = { top: Position.Top, right: Position.Right, bottom: Position.Bottom, left: Position.Left };

function Frame({ id, node, selected, className, children, minHeight = 40 }) {
    const { live, canWrite, editors } = useContext(CanvasContext);
    const editor = editors[id];
    const color = colorOf(node.color);
    return (
        <div
            className={`uk-node ${className} ${selected ? "is-selected" : ""} ${color ? "has-color" : ""}`}
            style={{ "--uk-color": color || undefined, "--uk-editor": editor?.color, outline: editor ? "2px solid var(--uk-editor)" : undefined }}
        >
            {canWrite && (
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

const TextNode = memo(function TextNode({ id, data, selected }) {
    const { t, canWrite, editing, setEditing } = useContext(CanvasContext);
    const isEditing = editing === id && canWrite;
    return (
        <Frame id={id} node={data.node} selected={selected} className="uk-text">
            {isEditing ? (
                <TextEditor id={id} onDone={() => setEditing((current) => (current === id ? null : current))} />
            ) : (
                <div className="uk-body" onDoubleClick={() => canWrite && setEditing(id)}>
                    {data.node.text ? <Markdown text={data.node.text} /> : canWrite && !data.node.color && <span className="uk-hint">{t("Double-click to write")}</span>}
                </div>
            )}
        </Frame>
    );
});

const RecordNode = memo(function RecordNode({ id, data, selected }) {
    const { t, records, host, mismatches, applyZone, putAway, canWrite } = useContext(CanvasContext);
    const ref = data.node[RECORD];
    const record = records[recordKey(ref)];
    const mismatch = mismatches[id];
    if (!record || record.hidden) {
        return (
            <Frame id={id} node={{}} selected={selected} className="uk-record is-hidden">
                <div className="uk-body">{record ? t("Not available to you") : "…"}</div>
            </Frame>
        );
    }
    return (
        <Frame id={id} node={data.node} selected={selected} className={`uk-record ${record.closed ? "is-closed" : ""}`}>
            <div className="uk-body">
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
            <div className="uk-group-label" onDoubleClick={() => canWrite && edit(true)}>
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
                        <span>{node.label || t("Untitled")}</span>
                        {zone && <span className="uk-count">{zoneCounts[id] || 0}</span>}
                    </>
                )}
            </div>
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
    const image = preview.image !== lost && /^https?:/i.test(preview.image || "") && preview.image;
    return (
        <Frame id={id} node={data.node} selected={selected} className="uk-link">
            {image && <img src={image} alt="" draggable={false} loading="lazy" referrerPolicy="no-referrer" onError={() => setLost(image)} />}
            <div className="uk-body">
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
