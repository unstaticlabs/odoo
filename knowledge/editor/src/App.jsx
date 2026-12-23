import {
    Background, BaseEdge, ConnectionMode, EdgeLabelRenderer, MarkerType, MiniMap, Panel,
    ReactFlow, ReactFlowProvider, SelectionMode, ViewportPortal, getBezierPath, getSmoothStepPath, getStraightPath, useReactFlow,
} from "@xyflow/react";
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";

import {
    COLORS, LOOK, PREVIEW, RECORD, ZONE, colorOf, edgeSides, freeSlot, headHalf, insideGroup, isRecord, isZone, newId, onlyLink, pictured,
    recordKey, textSize, touch, zonesOf, zonesUnder,
} from "./model.js";
import { draft, openTitle } from "./keep.js";
import { Button, CanvasContext, kindOf, nodeTypes, useZoom } from "./nodes.jsx";
import { picture } from "./picture.js";

// Leaves room for the status, the people and the tools drawn over the canvas.
const ROOM = { top: "70px", bottom: "90px", left: "24px", right: "24px" };
const TOUCH = window.matchMedia?.("(pointer: coarse)").matches;
const COPY_KEYS = /Mac|iPhone|iPad/.test(navigator.platform) ? "⇧⌘C" : "Ctrl+Shift+C";

function CanvasEdge({ id, sourceX: x1, sourceY: y1, targetX: x2, targetY: y2, sourcePosition, targetPosition, markerStart, markerEnd, style, data, selected }) {
    const { path: way, offset, dashed } = data.edge[LOOK] || {};
    const [[dx1, dy1], [dx2, dy2]] = data.touches;
    const [sourceX, sourceY, targetX, targetY] = [x1 + dx1, y1 + dy1, x2 + dx2, y2 + dy2];
    const route = { straight: getStraightPath, elbow: getSmoothStepPath }[way] || getBezierPath;
    const [path, middleX, middleY] = route({ sourceX, sourceY, sourcePosition, targetX, targetY, targetPosition, ...(way === "elbow" && { borderRadius: 24, offset: offset > 0 ? offset : 20 }) });
    const drawn = { ...style, strokeDasharray: dashed ? "16 10" : undefined };
    // Two arrows drawn over each other, one each way: each is picked near its head.
    const [half, x, y] = data.shared && route === getBezierPath ? headHalf(path, markerStart && !markerEnd) : [null, middleX, middleY];
    const { live, canWrite, t } = data.context;
    const [editing, setEditing] = useState(false);
    const label = data.edge.label;
    // Readable from further away, up to a point: a label must not hide its arrow.
    const zoom = useZoom((zoom) => Math.min(1.5, Math.max(1, 1 / zoom)));
    return (
        <>
            <BaseEdge id={id} path={path} markerStart={markerStart} markerEnd={markerEnd} style={half ? { ...drawn, pointerEvents: "none" } : drawn} interactionWidth={half ? 0 : 20} />
            {half && <path className="react-flow__edge-interaction" d={half} fill="none" strokeOpacity={0} strokeWidth={20} />}
            {(label || selected) && (
                <EdgeLabelRenderer>
                    <div
                        data-edge={id}
                        className={`uk-edge-label nodrag nopan ${label ? "" : "is-empty"}`}
                        style={{ transform: `translate(-50%, -50%) translate(${x}px, ${y}px) scale(${zoom})` }}
                        onDoubleClick={() => canWrite && setEditing(true)}
                    >
                        {editing ? (
                            <input
                                autoFocus
                                defaultValue={label || ""}
                                onKeyDown={(event) => {
                                    event.stopPropagation();
                                    event.key === "Enter" && event.target.blur();
                                }}
                                onChange={(event) => live.patch(live.edges, id, { label: event.target.value || undefined })}
                                onBlur={() => setEditing(false)}
                            />
                        ) : (
                            label || (canWrite && t("Label"))
                        )}
                    </div>
                </EdgeLabelRenderer>
            )}
        </>
    );
}
const edgeTypes = { canvas: CanvasEdge };

const loads = (source) =>
    new Promise((answer) => {
        const image = new Image();
        image.referrerPolicy = "no-referrer";
        image.onload = () => answer(true);
        image.onerror = () => answer(false);
        image.src = source;
    });

function usePeople(live) {
    const [people, setPeople] = useState([]);
    useEffect(() => {
        let frame;
        const update = () => {
            cancelAnimationFrame(frame);
            frame = requestAnimationFrame(() =>
                setPeople([...live.awareness.getStates()].filter(([id, state]) => id !== live.doc.clientID && state?.user).map(([id, state]) => ({ id, ...state })))
            );
        };
        live.awareness.on("change", update);
        update();
        return () => {
            cancelAnimationFrame(frame);
            live.awareness.off("change", update);
        };
    }, [live]);
    return people;
}

function useRecords(live, host, nodes, { link, visits }, fail) {
    const [records, setRecords] = useState({});
    // Answers may come back in another order: one asked earlier never replaces
    // what a later one said.
    const asked = useRef(0);
    const shown = useRef(new Map());
    const keep = useCallback((answer, turn = ++asked.current) => {
        const fresh = answer.map((record) => [recordKey(record), record]).filter(([key]) => !(shown.current.get(key) > turn));
        fresh.forEach(([key]) => shown.current.set(key, turn));
        setRecords((current) => ({ ...current, ...Object.fromEntries(fresh) }));
    }, []);
    const refs = useMemo(() => {
        const found = new Map(nodes.filter(isRecord).map((node) => [recordKey(node[RECORD]), node[RECORD]]));
        return [...found.keys()].sort().map((key) => found.get(key));
    }, [nodes]);
    const signature = refs.map(recordKey).join(" ");
    const latest = useRef(refs);
    latest.current = refs;
    const again = useRef();
    const load = useCallback(
        async (wanted, complete = false, quiet = false) => {
            if (!wanted.length && !complete) {
                return;
            }
            const turn = ++asked.current;
            try {
                keep(await host.readRecords(wanted, complete), turn);
            } catch (error) {
                // Nobody asked for this one, and the status already says to sign in.
                error.expired || quiet || fail(error);
                clearTimeout(again.current);
                if (!error.expired && !live.left && live.getState().link === "live") {
                    again.current = setTimeout(() => load(latest.current, true, true), 15000);
                }
            }
        },
        [live, host]
    );
    // Also after each connection: what changed before it was not said here.
    const online = link === "live";
    useEffect(() => {
        online && load(latest.current, true);
        return () => clearTimeout(again.current);
    }, [signature, online, visits]);
    useEffect(() => {
        const changed = (pairs) => {
            const keys = new Set(pairs.map(([model, id]) => `${model},${id}`));
            load(latest.current.filter((ref) => keys.has(recordKey(ref))));
        };
        const back = () => document.visibilityState === "visible" && load(latest.current);
        live.recordListeners.add(changed);
        document.addEventListener("visibilitychange", back);
        return () => {
            live.recordListeners.delete(changed);
            document.removeEventListener("visibilitychange", back);
        };
    }, [live, load]);
    return { records, keep, nextTurn: useCallback(() => ++asked.current, []) };
}

function TaskPicker({ host, t, fail, onPick, onClose }) {
    const [query, setQuery] = useState("");
    const title = useRef(null);
    const type = (text) => {
        setQuery(text);
        title.current && draft.set(title.current.key, text);
    };
    useEffect(() => {
        let gone = false;
        openTitle(host.key).then((mine) => {
            if (gone) {
                return mine.letGo();
            }
            title.current = mine;
            setQuery((typed) => typed || mine.text);
        });
        return () => {
            gone = true;
            title.current?.letGo();
        };
    }, [host.key]);
    const [found, setFound] = useState([]);
    const [busy, setBusy] = useState(false);
    useEffect(() => {
        let stale = false;
        const timer = setTimeout(async () => {
            try {
                const answer = await host.searchRecords(query.trim());
                stale || setFound(answer);
            } catch (error) {
                stale || fail(error);
            }
        }, 180);
        return () => {
            stale = true;
            clearTimeout(timer);
        };
    }, [query]);
    const create = async () => {
        if (busy || !query.trim()) {
            return;
        }
        setBusy(true);
        try {
            const record = await host.createRecord({ title: query.trim() });
            title.current && draft.set(title.current.key, "");
            onPick(record);
        } catch (error) {
            setBusy(false);
            fail(error);
        }
    };
    return (
        <div className="uk-picker" onKeyDown={(event) => event.key === "Escape" && onClose()}>
            <input autoFocus value={query} placeholder={t("Search a task or type a new title")} onChange={(event) => type(event.target.value)} />
            <div className="uk-picker-list">
                {found.map((record) => (
                    <Button key={record.id} onClick={() => onPick(record)}>
                        <span>{record.name}</span>
                        <small>{record.stage?.name}</small>
                    </Button>
                ))}
                {!found.length && <p>{t("No task found")}</p>}
            </div>
            {query.trim() && <Button className="uk-create" disabled={busy} onClick={create}>＋ {t("Create the task “%s”", query.trim())}</Button>}
        </div>
    );
}

function Canvas({ live, host, element, t }) {
    const flow = useReactFlow();
    const state = useSyncExternalStore(live.subscribe, live.getState);
    const { nodes, edges, canWrite } = state;
    const people = usePeople(live);
    const fail = useCallback((error) => host.notify(error.expired ? t("Your Odoo session has expired. Sign in, then try again.") : error.message), [host, t]);
    const { records, keep, nextTurn } = useRecords(live, host, nodes, state, fail);
    const [items, setItems] = useState([]);
    const [selectedEdges, setSelectedEdges] = useState(new Set());
    const [editing, setEditing] = useState(null);
    const [picking, setPicking] = useState(false);
    const [stages, setStages] = useState([]);
    // While a picture is made: every card is drawn, nothing looks selected, and
    // titles have the size they have when all of the picture is on the screen.
    const [pictureZoom, setPictureZoom] = useState(null);
    const copying = pictureZoom !== null;
    const held = useRef(null);
    const byId = useMemo(() => new Map(nodes.map((node) => [node.id, node])), [nodes]);

    useEffect(() => {
        host.readStages().then(setStages, fail);
    }, [host]);

    // -- what React Flow draws ----------------------------------------------
    const remoteDrag = useMemo(() => Object.assign({}, ...people.map((person) => person.drag || {})), [people]);
    useEffect(() => {
        setItems((current) => {
            const previous = new Map(current.map((item) => [item.id, item]));
            const areas = nodes.filter((n) => n.type === "group").sort((a, b) => b.width * b.height - a.width * a.height);
            const depth = new Map(areas.map((node, index) => [node.id, index - areas.length]));
            return nodes.map((node, index) => {
                const old = previous.get(node.id);
                const mine = held.current?.positions[node.id];
                const [x, y] = mine || remoteDrag[node.id] || [node.x, node.y];
                const type = kindOf(node);
                if (old && old.data.node === node && old.position.x === x && old.position.y === y && old.type === type && old.draggable === canWrite) {
                    return old;
                }
                return {
                    ...old,
                    id: node.id,
                    type,
                    position: { x, y },
                    width: node.width,
                    height: node.height,
                    data: { node },
                    zIndex: depth.has(node.id) ? depth.get(node.id) : index + 1,
                    draggable: canWrite,
                    dragHandle: type === "area" ? ".uk-group-label" : undefined,
                    className: type === "area" ? "uk-shell-group" : undefined,
                };
            });
        });
    }, [nodes, remoteDrag, canWrite]);

    const edgeContext = useMemo(() => ({ live, canWrite, t }), [live, canWrite, t]);
    const lines = useMemo(() => {
        const drawn = edges
            .filter((edge) => byId.has(edge.fromNode) && byId.has(edge.toNode))
            .map((edge) => {
                const [from, to] = [byId.get(edge.fromNode), byId.get(edge.toNode)];
                const sides = edgeSides(edge, from, to);
                const touches = [touch(from, sides[0], edge[LOOK]?.start), touch(to, sides[1], edge[LOOK]?.end)];
                return { edge, sides, touches, route: [edge.fromNode + sides[0] + touches[0], edge.toNode + sides[1] + touches[1]].sort().join() };
            });
        const routes = Map.groupBy(drawn, ({ route }) => route);
        return drawn.map(({ edge, sides: [fromSide, toSide], touches, route }) => {
            const selected = selectedEdges.has(edge.id) && !copying;
            const color = selected ? "var(--uk-accent)" : colorOf(edge.color) || "var(--uk-line)";
            const width = edge[LOOK]?.width > 0 ? Math.min(edge[LOOK].width, 20) : 3;
            // As large on a thin line as on a thick one.
            const arrow = { type: MarkerType.ArrowClosed, color, width: 26 / width + 5, height: 26 / width + 5 };
            return {
                id: edge.id, type: "canvas", source: edge.fromNode, target: edge.toNode, sourceHandle: fromSide, targetHandle: toSide,
                markerStart: edge.fromEnd === "arrow" ? arrow : undefined,
                markerEnd: edge.toEnd === "none" ? undefined : arrow,
                style: { stroke: color, strokeWidth: selected ? width + 2 : width },
                selected,
                zIndex: selected ? 1 : 0,
                data: { edge, touches, context: edgeContext, shared: routes.get(route).length > 1 },
            };
        });
    }, [edges, byId, selectedEdges, copying, edgeContext]);

    // -- zones --------------------------------------------------------------
    // The cards whose move is on its way to Odoo, with the move to send after it.
    const moving = useRef(new Map());
    const [mismatches, zoneCounts] = useMemo(() => {
        const wrong = {};
        const counts = {};
        for (const card of nodes.filter(isRecord)) {
            const record = records[recordKey(card[RECORD])];
            const zone = zonesUnder(nodes, card).find((z) => z[ZONE].field === "stage_id");
            const known = zone && stages.some((stage) => stage.id === zone[ZONE].value);
            if (zone) {
                counts[zone.id] = (counts[zone.id] || 0) + 1;
            }
            if (known && record?.stage && record.stage.id !== zone[ZONE].value && !held.current && !moving.current.has(card.id)) {
                const home = zonesOf(nodes, card[RECORD].model).find((z) => z[ZONE].value === record.stage.id);
                wrong[card.id] = { zone, home };
            }
        }
        return [wrong, counts];
    }, [nodes, records, stages]);

    // Moves Odoo has not received. This device keeps them: they also follow after
    // the page was closed, the next time the canvas is open here.
    const late = useRef(new Map());
    const setLate = useCallback(
        (id, known) => {
            known ? late.current.set(id, known) : late.current.delete(id);
            // One by one: another tab keeps its own moves of this canvas.
            draft.set(`${host.key}/stages/${id}`, known && { known });
        },
        [host]
    );
    /**
     * `known` is the stage this person saw when they moved the card. Those sent since
     * join it: any other one that Odoo has is the choice of somebody else.
     */
    const applyZone = useCallback(
        async (id, zone, known, back) => {
            const ref = live.getState().nodes.find((node) => node.id === id)?.[RECORD];
            if (!ref) {
                return;
            }
            if (moving.current.has(id)) {
                // One at a time, or Odoo could receive them in another order.
                moving.current.set(id, { zone, back: moving.current.get(id)?.back || back });
                return;
            }
            const told = late.current.has(id);
            for (let move = { zone, back }, next; move; move = next) {
                moving.current.set(id, null);
                // Before the answer: the page may be closed until then.
                known = [known, move.zone[ZONE].value].flat();
                setLate(id, known);
                const turn = nextTurn();
                let record;
                let error;
                try {
                    record = await host.setField({ ...ref, field: move.zone[ZONE].field, value: move.zone[ZONE].value });
                } catch (reason) {
                    error = reason;
                }
                keep(record ? [record] : [], turn);
                next = moving.current.get(id);
                if (next) {
                    // Refused, the card goes back to where Odoo has it.
                    next.back = record ? next.back : move.back;
                    continue;
                }
                moving.current.delete(id);
                if (record) {
                    setLate(id);
                    host.notify(t("Moved to “%s”", record.stage?.name), "success");
                } else if (error.refused) {
                    setLate(id);
                    move.back && live.move({ [id]: move.back });
                    fail(error);
                } else if (!told) {
                    // Odoo is away: the card stays where the person put it.
                    host.notify(t("Odoo does not answer. The card stays here, its stage will follow."));
                }
            }
        },
        [live, host, setLate, keep, nextTurn]
    );
    useEffect(() => {
        if (!state.ready) {
            return;
        }
        let [timer, gone] = [0, false];
        const follow = async () => {
            for (const id of [...late.current.keys()]) {
                const cards = () => live.getState().nodes;
                const ref = cards().find((node) => node.id === id)?.[RECORD];
                const turn = nextTurn();
                const [record] = ref && !moving.current.has(id) ? await host.readRecords([ref]).catch(() => []) : [];
                // Only now: the person may have moved the card meanwhile.
                if ((ref && !record) || moving.current.has(id) || !late.current.has(id)) {
                    continue;
                }
                const card = cards().find((node) => node.id === id);
                const zone = card?.[RECORD] && zonesUnder(cards(), card).find((z) => z[ZONE].field === "stage_id");
                const known = late.current.get(id);
                const now = record?.stage?.id ?? null;
                if (zone && record && now !== zone[ZONE].value && known.includes(now)) {
                    await applyZone(id, zone, known);
                } else {
                    // Odoo has it, or somebody chose a stage since: that one stays,
                    // and the card shows both.
                    setLate(id);
                    keep(record ? [record] : [], turn);
                }
            }
            timer = gone ? 0 : setTimeout(follow, 10000);
        };
        draft.all(`${host.key}/stages/`).then((moves) => {
            moves.forEach(([id, { known = [] }]) => late.current.has(id) || late.current.set(id, known));
            follow();
        });
        return () => {
            gone = true;
            clearTimeout(timer);
        };
    }, [live, host, applyZone, setLate, keep, nextTurn, state.ready]);
    const putAway = useCallback(
        (id, home) => {
            const all = live.getState().nodes;
            live.move({ [id]: freeSlot(all, home, all.find((node) => node.id === id)) });
        },
        [live]
    );

    // -- moving -------------------------------------------------------------
    const lastShare = useRef(0);
    const lastCursor = useRef(0);
    const pointer = useRef(null);
    const onDragStart = (_, __, dragged) => {
        const start = {};
        for (const { id } of dragged) {
            const node = byId.get(id);
            start[id] = [node.x, node.y];
            if (node.type === "group") {
                insideGroup(nodes, node).forEach((n) => (start[n.id] = [n.x, n.y]));
            }
        }
        held.current = { start, positions: { ...start } };
    };
    const onDrag = (_, lead, dragged) => {
        if (!held.current) {
            return;
        }
        const { start, positions } = held.current;
        const dx = lead.position.x - start[lead.id][0];
        const dy = lead.position.y - start[lead.id][1];
        for (const id of Object.keys(start)) {
            positions[id] = [start[id][0] + dx, start[id][1] + dy];
        }
        const direct = new Set(dragged.map((node) => node.id));
        setItems((current) =>
            current.map((item) => (positions[item.id] && !direct.has(item.id) ? { ...item, position: { x: positions[item.id][0], y: positions[item.id][1] } } : item))
        );
        if (performance.now() - lastShare.current > 50) {
            lastShare.current = performance.now();
            live.share({ drag: { ...positions } });
        }
    };
    const onDragStop = () => {
        const drag = held.current;
        held.current = null;
        live.share({ drag: null });
        if (!drag) {
            return;
        }
        const moved = Object.fromEntries(Object.entries(drag.positions).filter(([id, [x, y]]) => x !== drag.start[id][0] || y !== drag.start[id][1]));
        if (!Object.keys(moved).length) {
            return;
        }
        live.move(moved);
        const all = live.getState().nodes;
        // Moving a zone with its cards changes nothing in Odoo.
        const groups = Object.keys(moved).some((id) => byId.get(id)?.type === "group");
        for (const id of groups ? [] : Object.keys(moved)) {
            const card = all.find((node) => node.id === id);
            const record = isRecord(card) && records[recordKey(card[RECORD])];
            const zone = record && !record.hidden && zonesUnder(all, card).find((z) => z[ZONE].field === "stage_id");
            if (zone && (moving.current.has(id) || record.stage?.id !== zone[ZONE].value)) {
                applyZone(id, zone, record.stage?.id ?? null, drag.start[id]);
            }
        }
    };

    // -- adding -------------------------------------------------------------
    const middle = () => {
        const box = element.getBoundingClientRect();
        return flow.screenToFlowPosition({ x: box.left + box.width / 2, y: box.top + box.height / 2 });
    };
    const underPointer = () => (pointer.current ? flow.screenToFlowPosition(pointer.current) : middle());
    const addSticky = (point = middle()) => {
        const id = newId();
        live.addNode({ id, type: "text", text: "", color: "3", x: point.x - 100, y: point.y - 60, width: 200, height: 120 });
        setTimeout(() => setEditing(id));
    };
    const addGroup = () => {
        const point = middle();
        live.addNode({ id: newId(), type: "group", label: t("Group"), x: point.x - 200, y: point.y - 200, width: 400, height: 400 });
    };
    const cardOf = (record) => ({ text: `[${record.label.replace(/[[\]]/g, "")}](${record.url})`, [RECORD]: { model: record.model, id: record.id } });
    const addRecord = (record) => {
        const all = live.getState().nodes;
        const home = zonesOf(all, record.model).find((zone) => zone[ZONE].value === record.stage?.id);
        const point = middle();
        const card = { id: newId(), type: "text", width: 260, height: 90, x: point.x - 130, y: point.y - 45, ...cardOf(record) };
        if (home) {
            [card.x, card.y] = freeSlot(all, home, card);
        }
        live.addNode(card);
        keep([record]);
        setPicking(false);
    };
    const converting = useRef(new Set());
    const convert = async (node) => {
        if (converting.current.has(node.id)) {
            // A second click, before Odoo answers the first one.
            return;
        }
        converting.current.add(node.id);
        try {
            const title = (node.text || "").split("\n")[0].replace(/^[#>\-*\s]+/, "").trim();
            const under = nodes.filter((n) => isZone(n)).length ? zonesUnder(nodes, { ...node, [RECORD]: { model: "project.task" } }) : [];
            const record = await host.createRecord({ title, notes: node.text, stage: under[0]?.[ZONE].value });
            const card = cardOf(record);
            keep([record]);
            const size = [Math.max(node.width, 240), Math.max(node.height, 90)];
            if (live.text(node.id)?.toString() === node.text) {
                live.change(() => {
                    live.writeText(node.id, card.text);
                    live.patch(live.nodes, node.id, { [RECORD]: card[RECORD], color: undefined, size });
                });
            } else {
                // Changed while Odoo answered: the note stays, next to its task.
                live.addNode({ id: newId(), type: "text", x: node.x + node.width + 20, y: node.y, width: size[0], height: size[1], ...card });
            }
        } catch (error) {
            fail(error);
        } finally {
            converting.current.delete(node.id);
        }
    };
    const addFiles = async (files, point = middle()) => {
        for (const file of [...files].filter((f) => f.type.startsWith("image/"))) {
            try {
                await live.addImage(file, point.x, point.y);
                point = { x: point.x + 30, y: point.y + 30 };
            } catch (error) {
                const known = { size: t("“%s” is larger than 20 MB.", file.name), type: t("“%s” is not a PNG, JPEG, GIF or WebP image.", file.name) };
                fail(known[error.message] ? new Error(known[error.message]) : error);
            }
        }
    };

    const addText = async (text) => {
        const url = onlyLink(text);
        const [width, height] = url ? [320, 90] : textSize(text);
        const id = newId();
        const point = underPointer();
        let [x, y] = [Math.round(point.x - width / 2), Math.round(point.y - 30)];
        while (live.getState().nodes.some((node) => node.x === x && node.y === y)) {
            [x, y] = [x + 30, y + 30];
        }
        live.addNode({ id, x, y, width, height, ...(url ? { type: "link", url } : { type: "text", text }) });
        if (!url) {
            return;
        }
        try {
            const { record, site } = await host.previewLink(url);
            if (record?.hidden) {
                host.notify(t("You do not have access to this Odoo record. The link is kept."));
            } else if (record) {
                keep([record]);
                const content = (record.fields?.length || 0) * 19 + (record.excerpt ? textSize(record.excerpt)[1] - 10 : 0);
                live.complete(id, { ...cardOf(record), type: "text", url: undefined, size: [320, Math.min(260, 80 + content)] });
            } else if (site) {
                const { image, ...words } = site;
                const height = words.text ? 140 : 90;
                Object.keys(words).length && live.complete(id, { [PREVIEW]: words, size: [320, height] });
                // Some sites keep their pictures to themselves: no room for those.
                if (image && (await loads(image))) {
                    live.complete(id, { [PREVIEW]: site, size: [320, height + 170] });
                }
            }
        } catch (error) {
            fail(error);
        }
    };

    const chosen = items.filter((item) => item.selected && byId.has(item.id)).map((item) => byId.get(item.id));
    const copyPicture = async () => {
        const content = pictured(nodes, edges, chosen);
        setPictureZoom(Math.min(1, 1200 / content.width));
        const { ClipboardItem, navigator } = element.ownerDocument.defaultView;
        try {
            // The browser allows this only at once after the click or the key.
            await navigator.clipboard.write([new ClipboardItem({ "image/png": picture(element.querySelector(".uk-canvas"), content) })]);
            host.notify(t("Copied as PNG"), "success");
        } catch (error) {
            console.error(error);
            fail(new Error(t("The picture could not be copied.")));
        } finally {
            setPictureZoom(null);
        }
    };

    // -- keyboard and clipboard ---------------------------------------------
    useEffect(() => {
        // Several canvases, a dialog or a note may be open around this one: only
        // take what is typed here, or nowhere in particular while it is active.
        const page = element.ownerDocument;
        const ours = ({ target }) =>
            (target === page.body || element.contains(target)) &&
            !target.closest("input, textarea, [contenteditable=true]") &&
            (host.isActive?.() ?? true);
        const onKey = (event) => {
            if (!ours(event)) {
                return;
            }
            const focused = event.key === "Enter" && event.target.closest(".react-flow__node, .react-flow__edge")?.dataset.id;
            if (focused) {
                setItems((current) => current.map((item) => ({ ...item, selected: item.id === focused })));
                setSelectedEdges(new Set([focused]));
            }
            if ((event.metaKey || event.ctrlKey) && event.shiftKey && event.key.toLowerCase() === "c" && chosen.length) {
                event.preventDefault();
                copying || copyPicture();
            }
            if (!canWrite) {
                return;
            }
            if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "z") {
                event.preventDefault();
                event.shiftKey ? live.undo.redo() : live.undo.undo();
            } else if (event.key === "Backspace" || event.key === "Delete") {
                const picked = (item) => item.selected;
                flow.deleteElements({ nodes: items.filter(picked), edges: lines.filter(picked) });
            }
        };
        const onPaste = (event) => {
            if (!canWrite || !ours(event)) {
                return;
            }
            const files = [...event.clipboardData.files];
            const text = event.clipboardData.getData("text/plain").trim();
            // A copied file comes with its name; a copied table, with its picture.
            const isFile = files.length && (!text || files.some((file) => text.normalize().includes(file.name.normalize())));
            if (isFile || text) {
                event.preventDefault();
                isFile ? addFiles(files, underPointer()) : addText(text);
            }
        };
        page.addEventListener("keydown", onKey);
        page.addEventListener("paste", onPaste);
        return () => {
            page.removeEventListener("keydown", onKey);
            page.removeEventListener("paste", onPaste);
        };
    });

    const editors = useMemo(() => Object.fromEntries(people.filter((p) => p.editing).map((p) => [p.editing, p.user])), [people]);
    const context = useMemo(
        () => ({ live, host, t, canWrite, records, stages, editors, editing, setEditing, mismatches, zoneCounts, applyZone, putAway, pictureZoom }),
        [live, host, t, canWrite, records, stages, editors, editing, mismatches, zoneCounts, applyZone, putAway, pictureZoom]
    );
    const cut = lines.filter((line) => line.selected).map((line) => line.id);
    const fileInput = useRef();
    const stuck = !state.saved && live.refused;
    const download = () => live.download(host.project || "canvas");
    // A moment without a word: most devices take a few milliseconds.
    const loose = !state.kept && !state.saved && state.link !== "live";
    const [unkept, setUnkept] = useState(false);
    useEffect(() => {
        const timer = setTimeout(() => setUnkept(loose), loose ? 1000 : 0);
        return () => clearTimeout(timer);
    }, [loose]);
    const status = state.problem
        ? t("The file cannot be read. Your changes are kept, and written once it is repaired.")
        : loose && unkept
          ? t("Not sent yet. Keep this tab open: this browser cannot keep your changes.")
          : state.expired
            ? t("Your Odoo session has expired. Your changes are kept on this device.")
            : state.link === "offline"
              ? t("Offline. Your changes are kept on this device and will be sent.")
              : state.link === "denied"
                ? t("You no longer have access to this canvas.")
                : state.link === "connecting"
                  ? t("Connecting…")
                  : !canWrite
                    ? t("Read only")
                    : state.saved
                      ? t("Saved")
                      : t("Saving…");

    return (
        <CanvasContext.Provider value={context}>
            <ReactFlow
                className="uk-canvas"
                nodes={copying ? items.map((item) => (item.selected ? { ...item, selected: false } : item)) : items}
                edges={lines}
                nodeTypes={nodeTypes}
                edgeTypes={edgeTypes}
                onNodesChange={(changes) => setItems((current) => changes.applyTo(current))}
                onEdgesChange={(changes) => {
                    const picked = changes.getByType("select");
                    picked.length &&
                        setSelectedEdges((current) => {
                            const next = new Set(current);
                            picked.forEach(({ id, selected }) => (selected ? next.add(id) : next.delete(id)));
                            return next;
                        });
                }}
                onNodeDragStart={onDragStart}
                onNodeDrag={onDrag}
                onNodeDragStop={onDragStop}
                onSelectionDragStart={(event, dragged) => onDragStart(event, dragged[0], dragged)}
                onSelectionDrag={(event, dragged) => onDrag(event, dragged[0], dragged)}
                onSelectionDragStop={onDragStop}
                onDelete={({ nodes: gone, edges: cut }) => live.remove(gone.map((n) => n.id), cut.map((e) => e.id))}
                onConnect={({ source, target, sourceHandle, targetHandle }) =>
                    source !== target && live.addEdge({ id: newId(), fromNode: source, fromSide: sourceHandle, toNode: target, toSide: targetHandle })
                }
                onPointerMove={(event) => {
                    pointer.current = { x: event.clientX, y: event.clientY };
                    if (performance.now() - lastCursor.current > 40) {
                        lastCursor.current = performance.now();
                        live.share({ cursor: flow.screenToFlowPosition(pointer.current) });
                    }
                }}
                onPointerLeave={() => {
                    pointer.current = null;
                    live.share({ cursor: null });
                }}
                onClick={(event) => {
                    const note = host.openNote && event.target.closest("[data-note]");
                    note && host.openNote(note.dataset.note, event);
                }}
                onDoubleClick={(event) =>
                    canWrite && event.target.classList.contains("react-flow__pane") && addSticky(flow.screenToFlowPosition({ x: event.clientX, y: event.clientY }))
                }
                onDragOver={(event) => event.preventDefault()}
                onDrop={(event) => {
                    event.preventDefault();
                    canWrite && addFiles(event.dataTransfer.files, flow.screenToFlowPosition({ x: event.clientX, y: event.clientY }));
                }}
                connectionMode={ConnectionMode.Loose}
                connectionRadius={30}
                deleteKeyCode={null}
                // Its arrow keys move a card on this screen only.
                disableKeyboardA11y
                zIndexMode="manual"
                elevateNodesOnSelect={false}
                onlyRenderVisibleElements={nodes.length > 150 && !copying}
                minZoom={0.05}
                maxZoom={3}
                panOnScroll={!TOUCH}
                selectionOnDrag={!TOUCH}
                panOnDrag={TOUCH ? true : [1, 2]}
                selectionMode={SelectionMode.Partial}
                zoomOnDoubleClick={false}
                nodesConnectable={canWrite}
                proOptions={{ hideAttribution: false }}
            >
                <FirstView ready={state.ready && items.length > 0} />
                <Background gap={24} size={1.5} />
                <MiniMap pannable zoomable nodeColor={(item) => colorOf(item.data.node.color) || "var(--uk-minimap)"} />
                <ViewportPortal>
                    {people.filter((person) => person.cursor).map((person) => (
                        <div key={person.id} className="uk-cursor" style={{ transform: `translate(${person.cursor.x}px, ${person.cursor.y}px)`, "--uk-editor": person.user.color }}>
                            <svg width="18" height="18" viewBox="0 0 18 18"><path d="M1 1l6 15 2.4-6.2L16 7z" /></svg>
                            <span>{person.user.name}</span>
                        </div>
                    ))}
                </ViewportPortal>
                <Panel position="top-left" className="uk-status" role="status">
                    <span className={`uk-dot is-${state.problem || state.expired ? "offline" : state.link} ${state.saved ? "" : "is-busy"}`} />
                    {status}
                    {host.project && <span className="uk-project" title={t("Zones and new tasks use this Odoo project")}>📁 {host.project}</span>}
                    {stuck && <Button onClick={download}>{t("Download my changes")}</Button>}
                    {state.expired && !state.problem && <Button onClick={host.signIn}>{t("Sign in")}</Button>}
                </Panel>
                <Panel position="top-right" className="uk-people">
                    {[{ id: 0, user: host.user }, ...people].map((person) => (
                        <span key={person.id} title={person.user.name} style={{ background: person.user.color }}>{person.user.name.slice(0, 1).toUpperCase()}</span>
                    ))}
                </Panel>
                {canWrite && (
                    <Panel position="bottom-center" className="uk-bottom">
                        {(chosen.length > 0 || cut.length > 0) && !editing && !picking && <Actions {...{ chosen, cut, live, t, stages, convert, copying, copyPicture, project: host.project }} />}
                        <div className="uk-tools">
                        {picking && <TaskPicker host={host} t={t} fail={fail} onPick={addRecord} onClose={() => setPicking(false)} />}
                        <Button onClick={() => addSticky()}>🟨<small>{t("Sticky note")}</small></Button>
                        <Button onClick={() => setPicking(!picking)} aria-expanded={picking}>☑️<small>{t("Task")}</small></Button>
                        <Button onClick={addGroup}>▢<small>{t("Group")}</small></Button>
                        <Button onClick={() => fileInput.current.click()}>🖼️<small>{t("Image")}</small></Button>
                        <input ref={fileInput} type="file" accept="image/png,image/jpeg,image/gif,image/webp" multiple hidden onChange={({ target }) => (addFiles([...target.files]), (target.value = ""))} />
                        <i />
                        <Button onClick={() => live.undo.undo()}>↩︎<small>{t("Undo")}</small></Button>
                        <Button onClick={() => live.undo.redo()}>↪︎<small>{t("Redo")}</small></Button>
                        <Button onClick={() => flow.fitView({ duration: 300, padding: ROOM })}>⛶<small>{t("Fit")}</small></Button>
                        </div>
                    </Panel>
                )}
            </ReactFlow>
        </CanvasContext.Provider>
    );
}

function FirstView({ ready }) {
    const flow = useReactFlow();
    const done = useRef(false);
    useEffect(() => {
        if (ready && !done.current) {
            done.current = true;
            requestAnimationFrame(() => flow.fitView({ padding: ROOM, maxZoom: 1 }));
        }
    }, [ready]);
    return null;
}

function Actions({ chosen, cut, live, t, stages, convert, copying, copyPicture, project }) {
    const [only] = chosen.length === 1 ? chosen : [];
    const all = (values) => live.change(() => chosen.forEach((node) => live.patch(live.nodes, node.id, values)));
    return (
        <div className="uk-actions">
            {chosen.length > 0 && (
                <>
                    {Object.entries(COLORS).map(([key, color]) => (
                        <Button key={key} className="uk-swatch" style={{ background: color }} aria-label={`${t("Color")} ${key}`} onClick={() => all({ color: key })} />
                    ))}
                    <Button className="uk-swatch is-none" aria-label={t("No color")} onClick={() => all({ color: undefined })} />
                </>
            )}
            {only?.type === "group" && (
                <select
                    value={only[ZONE]?.value ?? ""}
                    aria-label={t("Linked stage")}
                    onChange={(event) => {
                        const stage = stages.find((item) => item.id === Number(event.target.value));
                        live.patch(live.nodes, only.id, stage ? { [ZONE]: { model: "project.task", field: "stage_id", value: stage.id }, label: stage.name } : { [ZONE]: undefined });
                    }}
                >
                    <option value="">{t("Not linked to a stage")}</option>
                    <optgroup label={t("Project: %s", project)}>
                        {stages.map((stage) => <option key={stage.id} value={stage.id}>⇄ {stage.name}</option>)}
                    </optgroup>
                </select>
            )}
            {only && kindOf(only) === "text" && only.text && <Button onClick={() => convert(only)}>☑️ {t("Turn into a task")}</Button>}
            {chosen.length > 0 && <Button disabled={copying} aria-busy={copying} title={COPY_KEYS} onClick={copyPicture}>📷 {t("Copy as PNG")}</Button>}
            <Button onClick={() => live.remove(chosen.map((node) => node.id), cut)}>🗑 {t("Delete")}</Button>
        </div>
    );
}

export const App = (props) => (
    <ReactFlowProvider>
        <Canvas {...props} />
    </ReactFlowProvider>
);
