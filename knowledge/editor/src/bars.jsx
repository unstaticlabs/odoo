// What surrounds the canvas: tools, zoom, search, and the actions on what is chosen.
import { useViewportStore } from "@xyflow/react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import { bounds, ways } from "./arrange.js";

import { Icon } from "./icons.jsx";
import { PRIORITIES } from "./edits.js";
import { COLORS, EMOJIS, FRAME, LOCK, LOOK, PREVIEW, RECORD, ZONE, dress, gave, isRecord, linkedTo, react, recordKey } from "./model.js";
import { Button, kindOf } from "./nodes.jsx";
import { copyPicture, savePicture } from "./picture.js";

const APPLE = /Mac|iPhone|iPad/.test(navigator.platform);
const keys = (text) => (APPLE ? text : text.replace("⌘", "Ctrl+").replace("⇧", "Shift+").replace("⌥", "Alt+"));

/** [tool, name, key]; the first key found here picks the tool. */
export const TOOLS = [
    ["select", "Select", "V"], ["hand", "Move the view", "H"], null,
    ["note", "Sticky note", "S"], ["text", "Text", "T"], ["box", "Card", "R"], ["ellipse", "Ellipse", "O"], ["diamond", "Diamond", "D"],
    ["arrow", "Arrow", "L"], ["pen", "Pen", "P"], ["zone", "Zone", "Z"], null,
    ["task", "Task", "K"], ["image", "Image", "I"], ["comment", "Comment", "C"],
];
export const toolOf = (key) => TOOLS.find((tool) => tool?.[2] === key.toUpperCase())?.[0];

const OTHER_KEYS = [
    ["Write in the card", "⏎"], ["Another one next to it", "⌘⏎"], ["Duplicate", "⌘D"], ["Copy as PNG", "⇧⌘C"], ["Undo", "⌘Z"], ["Redo", "⇧⌘Z"],
    ["Select all", "⌘A"], ["Move", "← ↑ → ↓"], ["To the front", "]"], ["To the back", "["], ["Lock", "⇧⌘L"],
    ["Find", "⌘F"], ["Fit", "⇧1"], ["Zoom to selection", "⇧2"], ["Zoom", "+ −"], ["Move a copy", "⌥ + drag"], ["Without lining up", "⌘ + drag"],
];

const Tool = ({ icon, label, hint, ...props }) => (
    <Button aria-label={label} title={hint ? `${label} (${keys(hint)})` : label} {...props}><Icon name={icon} /></Button>
);

/** A button that opens a few choices; picking one closes it. */
export function Menu({ face, label, children, keep, busy }) {
    const [open, setOpen] = useState(false);
    // Above its button, unless the top of the canvas would cut it.
    const [below, setBelow] = useState(false);
    const box = useRef();
    useLayoutEffect(() => {
        const top = (element) => element.getBoundingClientRect().top;
        open && setBelow(top(box.current) - top(box.current.closest(".uk-canvas")) < box.current.lastChild.offsetHeight + 10);
    }, [open]);
    useEffect(() => {
        if (!open) {
            return;
        }
        const page = box.current.ownerDocument;
        const close = (event) => box.current?.contains(event.target) || setOpen(false);
        page.addEventListener("pointerdown", close, true);
        return () => page.removeEventListener("pointerdown", close, true);
    }, [open]);
    return (
        <div className="uk-menu" ref={box} onKeyDown={(event) => open && event.key === "Escape" && (event.preventDefault(), setOpen(false))}>
            <Button aria-label={label} title={label} aria-expanded={open} aria-busy={busy} disabled={busy} onClick={() => setOpen(!open)}>{face}</Button>
            {open && <div className={`uk-menu-list ${below ? "is-below" : ""}`} onClick={() => keep || setOpen(false)}>{children}</div>}
        </div>
    );
}

/** `take` makes the picture, then gives it to one of these. */
export const PictureChoices = ({ t, take }) => (
    <>
        <Button title={keys("⇧⌘C")} onClick={() => take(copyPicture)}><Icon name="camera" /> {t("Copy as PNG")}</Button>
        <Button onClick={() => take(savePicture)}><Icon name="download" /> {t("Download as PNG")}</Button>
    </>
);

const Swatches = ({ t, value, onPick, none = true }) => (
    <>
        {Object.entries(COLORS).map(([key, color]) => (
            <Button key={key} className="uk-swatch" style={{ background: color }} aria-label={`${t("Color")} ${key}`} aria-pressed={value === key} onClick={() => onPick(key)} />
        ))}
        {none && <Button className="uk-swatch is-none" aria-label={t("No color")} aria-pressed={!value} onClick={() => onPick(undefined)} />}
    </>
);

export function Toolbar({ t, tool, setTool, inks, setInk, onImage, undo, redo, without }) {
    return (
        <>
            {inks[tool] && (
                <div className="uk-actions">
                    <Swatches t={t} value={inks[tool].color} onPick={(color) => setInk(tool, { color })} />
                    {tool === "pen" && [["thin", 4], ["thick", 14]].map(([icon, width]) => (
                        <Tool key={icon} icon={icon} label={t(icon === "thin" ? "Thin" : "Thick")} aria-pressed={inks.pen.width === width} onClick={() => setInk("pen", { width })} />
                    ))}
                </div>
            )}
            <div className="uk-tools" role="toolbar">
                {TOOLS.map((entry, index) => {
                    if (!entry) {
                        return <i key={index} />;
                    }
                    const [name, label, key] = entry;
                    return name !== without && <Tool key={name} icon={name} label={t(label)} hint={key} aria-pressed={tool === name} onClick={() => (name === "image" ? onImage() : setTool(tool === name ? "select" : name))} />;
                })}
                <i />
                <Tool icon="undo" label={t("Undo")} hint="⌘Z" onClick={undo} />
                <Tool icon="redo" label={t("Redo")} hint="⇧⌘Z" onClick={redo} />
            </div>
        </>
    );
}

export function ZoomBar({ t, flow, fit, finding, setFinding, helping, setHelping, present }) {
    const zoom = useViewportStore((view) => view.transform[2]);
    return (
        <div className="uk-tools uk-zoom">
            <Tool icon="minus" label={t("Zoom out")} hint="−" onClick={() => flow.zoomOut({ duration: 150 })} />
            <Button className="uk-percent" title={t("Actual size")} onClick={() => flow.zoomTo(1, { duration: 150 })}>{Math.round(zoom * 100)} %</Button>
            <Tool icon="plus" label={t("Zoom in")} hint="+" onClick={() => flow.zoomIn({ duration: 150 })} />
            <Tool icon="fit" label={t("Fit")} hint="⇧1" onClick={fit} />
            {setFinding && <Tool icon="search" label={t("Find")} hint="⌘F" aria-expanded={finding} onClick={() => setFinding(!finding)} />}
            {present && <Tool icon="present" label={t("Present the zones")} onClick={present} />}
            {setHelping && <Tool icon="help" label={t("Shortcuts")} hint="?" aria-expanded={helping} onClick={() => setHelping(!helping)} />}
        </div>
    );
}

export const Help = ({ t }) => (
    <dl className="uk-help">
        {[...TOOLS.filter(Boolean).map(([, label, key]) => [label, key]), ...OTHER_KEYS].map(([label, key]) => (
            <div key={label}><dt>{t(label)}</dt><dd>{keys(key)}</dd></div>
        ))}
    </dl>
);

const plain = (text) => text.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();

/** Cards by what they say; with nothing typed, the zones: a way around a large canvas. */
export function Finder({ t, nodes, records, onPick, onClose }) {
    const [query, setQuery] = useState("");
    const texts = useMemo(
        () => nodes.map((node) => {
            const record = isRecord(node) && records[recordKey(node[RECORD])];
            const text = node[FRAME] ? node[FRAME].name || node.label : isRecord(node) ? (record?.name ?? "") : node.label || node.text || node[PREVIEW]?.title || node.url || node.file?.split("/").pop() || "";
            return { node, text, plain: plain(text) };
        }),
        [nodes, records]
    );
    const words = plain(query).split(/\s+/).filter(Boolean);
    const found = texts.filter((one) => one.plain && (words.length ? words.every((word) => one.plain.includes(word)) : one.node.type === "group" || one.node[FRAME])).slice(0, 50);
    return (
        <div className="uk-picker uk-finder" onKeyDown={(event) => event.key === "Escape" && onClose()}>
            <input autoFocus value={query} placeholder={t("Find on this canvas")} onChange={(event) => setQuery(event.target.value)} onKeyDown={(event) => event.key === "Enter" && found[0] && onPick(found[0].node)} />
            <div className="uk-picker-list">
                {found.map(({ node, text }) => (
                    <Button key={node.id} onClick={() => onPick(node)}>
                        <span>{text.replace(/^[#>\-*\s]+/, "").split("\n")[0].slice(0, 80)}</span>
                        <Icon name={node.type === "group" || node[FRAME] ? "zone" : isRecord(node) ? "task" : "note"} />
                    </Button>
                ))}
                {!found.length && <p>{t("Nothing found")}</p>}
            </div>
        </div>
    );
}

/** Stays over what it acts on, and inside the canvas. */
function Floating({ box, children }) {
    const [x, y, zoom] = useViewportStore((view) => view.transform);
    const bar = useRef();
    useLayoutEffect(() => {
        const { offsetWidth: width, offsetHeight: height, parentElement: room } = bar.current;
        const left = Math.max(8, Math.min(x + (box.x + box.width / 2) * zoom - width / 2, room.clientWidth - width - 8));
        const above = y + box.y * zoom - height - 34;
        const below = Math.min(y + (box.y + box.height) * zoom + 14, room.clientHeight - height - 78);
        bar.current.style.transform = `translate(${left}px, ${above > 50 ? above : Math.max(50, below)}px)`;
    });
    return <div ref={bar} className="uk-actions uk-floating">{children}</div>;
}

const SHAPES = [["box", "Card", undefined], ["ellipse", "Ellipse", "ellipse"], ["diamond", "Diamond", "diamond"], ["text", "Text", "text"]];
const SIZES = [["S", 16], ["M", 24], ["L", 40], ["XL", 72]];
const HOW = { left: "Align left", center: "Align centers", right: "Align right", top: "Align top", middle: "Align middles", bottom: "Align bottom", across: "Space evenly across", down: "Space evenly down", tidy: "Tidy up" };
const PATHS = [["curve", "Curve", undefined], ["elbow", "Elbow", "elbow"], ["straight", "Straight", "straight"]];
const ENDS = [["toEnd", "Arrow", undefined, undefined], ["fromEnd", "Arrow back", "arrow", "none"], ["bothEnds", "Both ways", "arrow", undefined], ["noEnds", "Line", undefined, "none"]];

/**
 * The deadline of the tasks. Typing one goes through dates that are not whole yet,
 * such as the year 0002, or an empty value that the browser calls a bad input.
 */
function Deadline({ t, tasks, edits }) {
    const [typed, setTyped] = useState(null);
    useEffect(() => () => edits.send(), []);
    const read = ({ target: { value, validity } }) => {
        const whole = validity.valid && (!value || value > "2000");
        setTyped(whole ? null : value);
        whole ? edits.type(tasks, "date_deadline", value || false) : edits.wait();
    };
    return (
        <div className="uk-row">
            <input
                className="uk-field" type="date" max="9999-12-31" aria-label={t("Deadline")} value={typed ?? (tasks[0].deadline || "")}
                onChange={read}
                onKeyDown={({ key }) => key === "Enter" && edits.send()}
                // Emptying the last part of a date changes no value: the browser says nothing.
                onKeyUp={(event) => typed === "" && !event.target.value && event.target.validity.valid && read(event)}
            />
            {tasks.some(({ deadline }) => deadline) && <Button onClick={() => (setTyped(null), edits.change(tasks, "date_deadline", false))}>{t("Remove")}</Button>}
        </div>
    );
}

/** Who can do the chosen tasks. */
function People({ t, tasks, doing: { findPeople, edits } }) {
    const [query, setQuery] = useState("");
    const [found, setFound] = useState([]);
    useEffect(() => {
        let stale = false;
        const timer = setTimeout(() => findPeople(query.trim()).then((answer) => stale || setFound(answer)), query ? 180 : 0);
        return () => {
            stale = true;
            clearTimeout(timer);
        };
    }, [query]);
    const on = (id) => tasks.every(({ users }) => users.some((user) => user.id === id));
    // Those already there come first, so that they can be taken off.
    const there = query ? [] : [...new Map(tasks.flatMap(({ users }) => users).map((user) => [user.id, user])).values()];
    const people = [...there, ...found.filter(({ id }) => !there.some((user) => user.id === id))];
    return (
        <>
            <input className="uk-field" value={query} placeholder={t("Find a person")} onChange={(event) => setQuery(event.target.value)} />
            {people.map(({ id, name }) => (
                <Button key={id} role="menuitemcheckbox" aria-checked={on(id)} onClick={() => edits.change(tasks, "user_ids", !on(id), { id, name })}><span>{name}</span>{on(id) && <span>✓</span>}</Button>
            ))}
        </>
    );
}

/** What Odoo keeps of the chosen tasks: who does them, for when, how urgent. */
export const TaskFields = ({ t, tasks, doing }) => (
    <>
        <Menu label={t("Assignees")} face={<Icon name="person" />} keep><People {...{ t, tasks, doing }} /></Menu>
        <Menu label={t("Deadline")} face={<Icon name="calendar" />} keep><Deadline {...{ t, tasks }} edits={doing.edits} /></Menu>
        <Menu label={t("Priority")} face={<Icon name="star" />}>
            {PRIORITIES.map((label, level) => (
                <Button key={label} aria-pressed={tasks.every(({ priority }) => priority === level)} onClick={() => doing.edits.change(tasks, "priority", String(level))}><span>{t(label)}</span><span className="uk-star">{"★".repeat(level)}</span></Button>
            ))}
        </Menu>
    </>
);

/** The stage or the milestone of the tasks in this zone. */
function ZoneLink({ t, live, zone, links, project }) {
    const kinds = [["stage_id", "Stages of %s"], ["milestone_id", "Milestones of %s"]];
    const at = links.findIndex((link) => linkedTo(zone[ZONE], link));
    // Its stage or milestone left the project: one can still choose no link.
    const lost = zone[ZONE] && links.length > 0 && at < 0;
    return (
        <select
            value={lost ? "lost" : at}
            aria-label={t("Linked stage or milestone")}
            onChange={({ target }) => {
                const { field, value, name } = links[target.value] || {};
                live.patch(live.nodes, zone.id, field ? { [ZONE]: { model: "project.task", field, value }, label: name } : { [ZONE]: undefined });
            }}
        >
            {lost && <option value="lost">⚠ {zone.label}</option>}
            <option value={-1}>{t("Not linked to Odoo")}</option>
            {kinds.map(([field, title]) => links.some((link) => link.field === field) && (
                <optgroup key={field} label={t(title, project)}>
                    {links.map((link, index) => link.field === field && <option key={index} value={index}>⇄ {link.name}</option>)}
                </optgroup>
            ))}
        </select>
    );
}

/** What one does with a canvas on the plan of its project. */
export function BoardBar({ t, node, live, host, lock }) {
    const { canvas, closed } = node[FRAME];
    return (
        <Floating box={node}>
            {node[LOCK] ? (
                <Button onClick={lock}><Icon name="unlock" /> {t("Unlock")}</Button>
            ) : (
                <>
                    {canvas && <Button onClick={() => host.openBoard(canvas)}>{t("Open the canvas")}</Button>}
                    {canvas && <Button title={t("For everyone on this plan")} onClick={() => live.setClosed(canvas, !closed)}>{t(closed ? "Show its cards" : "Hide its cards")}</Button>}
                    <Tool icon="lock" label={t("Lock")} onClick={lock} />
                </>
            )}
        </Floating>
    );
}

/** `doing` holds what the page can do with the chosen cards and arrows; `fixed` when one of them is not a card of a canvas. */
export function SelectionBar({ t, chosen, cut, live, me, links, tasks, project, doing, copying, fixed }) {
    const [only] = chosen.length === 1 && !cut.length ? chosen : [];
    const first = chosen[0] || cut[0];
    const look = first[LOOK] || {};
    const kinds = new Set(chosen.map(kindOf));
    const locked = chosen.length > 0 && chosen.every((node) => node[LOCK]);
    const cards = (values) => live.change(() => chosen.forEach((node) => live.patch(live.nodes, node.id, typeof values === "function" ? values(node) : values)));
    const arrows = (values) => live.change(() => cut.forEach((edge) => live.patch(live.edges, edge.id, typeof values === "function" ? values(edge) : values)));
    const wear = (values) => (one) => ({ [LOOK]: dress(one, values) });
    const box = useMemo(() => (chosen.length ? bounds(chosen) : null), [chosen]);
    const between = cut.length > 0 && !box ? bounds(live.getState().nodes.filter(({ id }) => cut.some((edge) => edge.fromNode === id || edge.toNode === id))) : box;
    const sized = chosen.filter((node) => node[LOOK]?.size);
    const written = kinds.size === 1 && kinds.has("text") && !chosen.some((node) => /^(pen|point)$/.test(node[LOOK]?.shape));
    const now = SHAPES.find(([, , shape]) => shape === look.shape) || SHAPES[0];
    const path = PATHS.find(([, , way]) => way === look.path) || PATHS[0];
    const ends = ENDS.find(([, , from, to]) => from === (first.fromEnd === "arrow" ? "arrow" : undefined) && to === (first.toEnd === "none" ? "none" : undefined)) || ENDS[0];
    const toTasks = t(chosen.length > 1 ? "Turn into tasks" : "Turn into a task");
    if (locked) {
        return <Floating box={between}><Button onClick={doing.lock}><Icon name="unlock" /> {t("Unlock")}</Button></Floating>;
    }
    return (
        <Floating box={between}>
            {!fixed && <Menu label={t("Color")} face={<span className="uk-swatch is-face" style={{ background: COLORS[first.color] || first.color || "var(--uk-paper)" }} />}>
                <div className="uk-row"><Swatches t={t} value={first.color} onPick={(color) => live.change(() => (cards({ color }), arrows({ color })))} /></div>
            </Menu>}
            {written && (
                <Menu label={t("Shape")} face={<Icon name={now[0]} />}>
                    <div className="uk-row">
                        {SHAPES.map(([icon, label, shape]) => (
                            <Tool key={icon} icon={icon} label={t(label)} aria-pressed={now[0] === icon} onClick={() => cards(wear({ shape, size: shape === "text" ? look.size : undefined }))} />
                        ))}
                    </div>
                </Menu>
            )}
            {written && sized.length > 0 && (
                <Menu label={t("Text size")} face={SIZES.find(([, size]) => size === sized[0][LOOK].size)?.[0] || "M"}>
                    <div className="uk-row">
                        {SIZES.map(([label, size]) => <Button key={label} aria-pressed={sized[0][LOOK].size === size} onClick={() => doing.resizeText(sized, size)}>{label}</Button>)}
                    </div>
                </Menu>
            )}
            {cut.length > 0 && !chosen.length && (
                <>
                    <Menu label={t("Path")} face={<Icon name={path[0]} />}>
                        <div className="uk-row">{PATHS.map(([icon, label, way]) => <Tool key={icon} icon={icon} label={t(label)} aria-pressed={path[0] === icon} onClick={() => arrows(wear({ path: way }))} />)}</div>
                    </Menu>
                    <Menu label={t("Ends")} face={<Icon name={ends[0]} />}>
                        <div className="uk-row">{ENDS.map(([icon, label, fromEnd, toEnd]) => <Tool key={icon} icon={icon} label={t(label)} aria-pressed={ends[0] === icon} onClick={() => arrows({ fromEnd, toEnd })} />)}</div>
                    </Menu>
                    <Menu label={t("Line")} face={<Icon name={look.dashed ? "dashed" : "solid"} />}>
                        <div className="uk-row">
                            <Tool icon="solid" label={t("Solid")} aria-pressed={!look.dashed} onClick={() => arrows(wear({ dashed: undefined }))} />
                            <Tool icon="dashed" label={t("Dashed")} aria-pressed={Boolean(look.dashed)} onClick={() => arrows(wear({ dashed: true }))} />
                            <Tool icon="thin" label={t("Thin")} aria-pressed={!(look.width > 3)} onClick={() => arrows(wear({ width: undefined }))} />
                            <Tool icon="thick" label={t("Thick")} aria-pressed={look.width > 3} onClick={() => arrows(wear({ width: 7 }))} />
                        </div>
                    </Menu>
                </>
            )}
            {only?.type === "group" && <ZoneLink {...{ t, live, links, project }} zone={only} />}
            {doing.tidy && <Tool icon="tidy" label={t("Tidy up")} onClick={doing.tidy} />}
            {chosen.length > 1 && (
                <Menu label={t("Arrange")} face={<Icon name="tidy" />}>
                    <div className="uk-grid">{ways.map((how) => <Tool key={how} icon={how} label={t(HOW[how])} onClick={() => doing.arrange(how)} />)}</div>
                </Menu>
            )}
            {written && chosen.some((node) => node.text) && <Button onClick={doing.convert} title={toTasks}><Icon name="task" /> <span>{toTasks}</span></Button>}
            {tasks.length > 0 && tasks.length === chosen.length && !cut.length && <TaskFields {...{ t, tasks, doing }} />}
            {fixed && only && doing.comment && <Tool icon="comment" label={t("Comment")} onClick={() => doing.comment(only)} />}
            {chosen.length > 0 && !fixed && (
                <>
                    <Menu label={t("React")} face={<Icon name="smile" />}>
                        <div className="uk-row">
                            {EMOJIS.map((emoji) => {
                                const given = chosen.every((node) => gave(node, me, emoji));
                                return <Button key={emoji} aria-pressed={given} onClick={() => cards((node) => (given === gave(node, me, emoji) ? react(node, me, emoji) : {}))}>{emoji}</Button>;
                            })}
                        </div>
                    </Menu>
                    {only && doing.comment && <Tool icon="comment" label={t("Comment")} onClick={() => doing.comment(only)} />}
                    <Tool icon="copy" label={t("Duplicate")} hint="⌘D" onClick={doing.duplicate} />
                    <Menu label={t("More")} face="⋯" busy={copying}>
                        <PictureChoices t={t} take={doing.takePicture} />
                        <Button onClick={() => doing.order(1)}><Icon name="front" /> {t("To the front")}</Button>
                        <Button onClick={() => doing.order(-1)}><Icon name="back" /> {t("To the back")}</Button>
                        <Button onClick={doing.lock}><Icon name="lock" /> {t("Lock")}</Button>
                    </Menu>
                </>
            )}
            {!fixed && <Tool icon="trash" label={t("Delete")} hint="⌫" onClick={doing.remove} />}
        </Floating>
    );
}
