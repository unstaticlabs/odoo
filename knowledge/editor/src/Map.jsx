// The "Canvas" view of projects and tasks: the look of the shared canvas, over
// what Odoo answers. Nothing here is stored but where a person was, and the moves
// Odoo has not received yet.
import { Background, Panel, ReactFlow, ReactFlowProvider, useReactFlow, useViewportStore } from "@xyflow/react";
import { memo, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import { ZoomBar } from "./bars.jsx";
import { Icon } from "./icons.jsx";
import { CARD, FURTHEST, asks, board, columnAt, columnView, counted, dated, firstView, frame, layout, level, moved, overlaps, putBack, shown, slot, whereAmI, zoneView } from "./map.js";
import { Button, CanvasContext, TaskBody } from "./nodes.jsx";
import { picture } from "./picture.js";

const TOUCH = window.matchMedia?.("(pointer: coarse)").matches;
const STILL = window.matchMedia?.("(prefers-reduced-motion: reduce)");
const glide = () => (STILL?.matches ? 0 : 350);
/** After this long, cards that Odoo did not give are asked for again. */
const PAUSE = 15000;
const EMPTY = { zones: [], cards: {}, columns: {}, loaded: [] };

const ZoneNode = memo(function ZoneNode({ data: { zone } }) {
    const { t } = useContext(CanvasContext);
    return (
        <div className={`uk-node uk-group uk-map-zone ${zone.color ? "has-color" : ""}`} style={{ "--uk-color": zone.color || undefined, "--uk-cap": `${zone.width / 6}px` }} title={zone.title}>
            <div className="uk-map-head">
                <span className="uk-group-name">{zone.title}</span>
                <span className="uk-count" aria-label={t("Open tasks: %s", zone.count)}>{zone.count}</span>
            </div>
        </div>
    );
});

const ColumnNode = memo(function ColumnNode({ data: { column } }) {
    return (
        <div className="uk-node uk-group uk-map-column" style={{ "--uk-cap": `${Math.min(column.width, 290) / 5}px` }} title={column.title}>
            <div className="uk-map-head">
                <span className="uk-group-name">{column.title}</span>
                <span className="uk-count">{column.count}</span>
            </div>
        </div>
    );
});

const BoardNode = memo(function BoardNode({ data: { board } }) {
    return (
        <div className="uk-node uk-map-board" title={board.name}>
            <Icon name="zone" />
            <span>{board.name}</span>
        </div>
    );
});

const CardNode = memo(function CardNode({ data: { card }, selected }) {
    const { t } = useContext(CanvasContext);
    return (
        <div className={`uk-node uk-record ${card.closed ? "is-closed" : ""} ${selected ? "is-selected" : ""}`}>
            <div className="uk-body">
                <TaskBody record={card} t={t} />
            </div>
        </div>
    );
});

const nodeTypes = { zone: ZoneNode, column: ColumnNode, board: BoardNode, task: CardNode };

/** Sizes that follow the zoom are written in CSS from this, without drawing anything again. */
function ZoomValue({ element }) {
    const zoom = useViewportStore((view) => view.transform[2]);
    useLayoutEffect(() => element.style.setProperty("--uk-z", zoom), [zoom]);
    return null;
}

function TheMap({ host, element, t, handle }) {
    const flow = useReactFlow();
    const [data, setData] = useState(EMPTY);
    const [status, setStatus] = useState("loading");
    const [lens, setLens] = useState(() => host.shown?.columns || host.place.get()?.lens || "stage_id");
    const [focus, setFocus] = useState({});
    const [placed, setPlaced] = useState(false);
    const [items, setItems] = useState([]);
    const [again, setAgain] = useState(0);
    const [busy, setBusy] = useState(false);
    const detail = useViewportStore((view) => level(view.transform[2]));
    const byProject = host.model === "project.project";
    const groupBy = () => (byProject ? lensNow.current : host.groupBy());
    const lensNow = useRef(lens);
    lensNow.current = lens;
    const latest = useRef(data);
    latest.current = data;
    const turn = useRef(0);
    const asked = useRef(0);
    const later = useRef(null);
    const pending = useRef(new Set());
    // Cards just let go: they stay under the pointer when Odoo answers.
    const dropped = useRef([]);
    const { choices } = host;

    const zones = useMemo(() => counted(data.zones, data.columns, data.loaded), [data.zones, data.columns, data.loaded]);
    const map = useMemo(() => layout(zones), [zones]);
    const mapNow = useRef(map);
    const size = () => ({ width: element.clientWidth, height: element.clientHeight });

    const fail = useCallback((error) => host.notify(error.data?.message || t("Odoo does not answer.")), [host]);

    /** The counts again, then the cards already on the screen, shown together. */
    const refresh = useCallback(async () => {
        const mine = ++turn.current;
        asked.current = Date.now();
        const grouped = groupBy();
        // Odoo has a card that waits where it was: first it gets the move, then all of it is read again.
        const answered = await choices.send();
        if (!answered || mine !== turn.current) {
            answered || setStatus((now) => (now === "loading" ? "failed" : now));
            return;
        }
        try {
            const scene = await host.loadScene(grouped);
            const wanted = latest.current.loaded.filter((id) => scene.zones.some((zone) => zone.id === id));
            const found = wanted.length ? await host.loadCards(wanted, grouped) : { cards: [], columns: {} };
            if (mine === turn.current) {
                pending.current.clear();
                const cards = Object.fromEntries(found.cards.map((card) => [card.id, card]));
                setData({ ...scene, groupBy: grouped, cards, columns: putBack(found.columns, latest.current.columns, dropped.current), loaded: wanted });
                dropped.current = [];
                setStatus("ready");
            }
        } catch (error) {
            if (mine === turn.current) {
                setStatus((now) => (now === "loading" ? "failed" : now));
                latest.current.zones.length && fail(error);
            }
        }
    }, [host, choices]);
    handle.refresh = refresh;
    useEffect(() => {
        refresh();
    }, [refresh, lens]);
    useEffect(() => {
        // Coming back to the page gives both events.
        const back = () => element.ownerDocument.visibilityState === "visible" && Date.now() - asked.current > 1000 && refresh();
        element.ownerDocument.addEventListener("visibilitychange", back);
        window.addEventListener("focus", back);
        // Refused, a card goes back where Odoo has it.
        const leave = choices.follow(() => (cards) => {
            if (cards.length) {
                // Moved again before all is read again, a card goes on from this change.
                setData((now) => ({ ...now, cards: dated(now.cards, cards) }));
                refresh();
            }
        });
        return () => {
            leave();
            element.ownerDocument.removeEventListener("visibilitychange", back);
            window.removeEventListener("focus", back);
            clearTimeout(later.current);
        };
    }, [refresh]);

    /** Cards of the zones on the screen, once near enough to read them: one call for all. */
    const load = useCallback(async () => {
        const { zoom } = flow.getViewport();
        if (level(zoom) !== "near" || later.current) {
            return;
        }
        const seen = shown(flow.getViewport(), size());
        const wanted = mapNow.current.zones
            .filter((zone) => overlaps(zone, seen) && !latest.current.loaded.includes(zone.id) && !pending.current.has(zone.id))
            .map((zone) => zone.id);
        if (!wanted.length) {
            return;
        }
        const mine = turn.current;
        const grouped = latest.current.groupBy;
        wanted.forEach((id) => pending.current.add(id));
        try {
            const found = await host.loadCards(wanted, grouped);
            if (grouped !== latest.current.groupBy) {
                // The columns are others now: their cards are asked for with them.
                return;
            }
            const known = new Set(latest.current.zones.flatMap((zone) => zone.columns.map((column) => `${zone.id}:${column.key}`)));
            if (Object.entries(found.columns).some(([key, ids]) => ids.length && !known.has(key))) {
                // A task went to a column that was not there when the zones were read.
                setData((now) => ({ ...now, loaded: [...now.loaded, ...wanted] }));
                return refresh();
            }
            if (mine === turn.current) {
                setData((now) => grouped !== now.groupBy ? now : {
                    ...now,
                    cards: { ...now.cards, ...Object.fromEntries(found.cards.map((card) => [card.id, card])) },
                    columns: { ...now.columns, ...found.columns },
                    loaded: [...new Set([...now.loaded, ...wanted])],
                });
            }
        } catch (error) {
            fail(error);
            later.current = setTimeout(() => {
                later.current = null;
                load();
            }, PAUSE);
        }
        wanted.forEach((id) => pending.current.delete(id));
    }, [host, flow, refresh]);

    // -- where one is -------------------------------------------------------
    /** The view a click asked for: arriving there keeps the place it named. */
    const aimed = useRef(null);
    const go = useCallback(
        (view, to, duration = glide()) => {
            aimed.current = view;
            setFocus(to);
            flow.setViewport(view, { duration }).then(load);
        },
        [flow, load]
    );
    const whole = (duration, view = firstView(mapNow.current, size())) => go(view, mapNow.current.zones.length === 1 ? { zone: mapNow.current.zones[0].id } : {}, duration);
    /** All of it, however small that is. */
    const fit = () => whole(glide(), frame(mapNow.current, size()));
    const toZone = (zone, duration) => go(zoneView(zone, size()), { zone: zone.id }, duration);
    /** One zone opens on its cards; several, on all of them. */
    const start = () => (mapNow.current.zones.length === 1 ? toZone(mapNow.current.zones[0], 0) : whole(0));
    const lost = (view) => map.zones.length > 0 && !map.zones.some((zone) => overlaps(zone, shown(view, size())));
    const toColumn = (zone, column) => go(columnView(column, size()), { zone: zone.id, column: column.key });

    useLayoutEffect(() => {
        const before = mapNow.current;
        mapNow.current = map;
        if (status !== "ready") {
            return;
        }
        if (!placed) {
            const saved = host.place.get();
            const arrive = map.zones.find((zone) => zone.id === host.shown?.project);
            if (saved?.view && !lost(saved.view) && (!arrive || saved.focus?.zone === arrive.id)) {
                flow.setViewport(saved.view);
                setFocus(saved.focus || {});
            } else if (arrive) {
                toZone(arrive, 0);
            } else {
                start();
            }
            setPlaced(true);
            return;
        }
        const view = flow.getViewport();
        if (lost(view)) {
            // A search found other projects.
            whole();
            return;
        }
        // What one looks at stays where it is when the map around it changes.
        const seen = shown(view, size());
        const middle = { x: seen.x + seen.width / 2, y: seen.y + seen.height / 2 };
        const old = before.zones.find((zone) => middle.x >= zone.x && middle.x <= zone.x + zone.width && middle.y >= zone.y && middle.y <= zone.y + zone.height);
        const now = old && map.zones.find((zone) => zone.id === old.id);
        if (now && (now.x !== old.x || now.y !== old.y)) {
            flow.setViewport({ ...view, x: view.x - (now.x - old.x) * view.zoom, y: view.y - (now.y - old.y) * view.zoom });
        }
    }, [map, status]);
    useEffect(() => {
        placed && load();
    }, [placed, detail, data.zones]);
    useEffect(() => {
        placed && host.show?.({ columns: lens, project: focus.zone });
    }, [placed, lens, focus.zone, data.zones]);

    // -- what React Flow draws ----------------------------------------------
    const nodes = useMemo(() => {
        const still = { draggable: false, selectable: false };
        const made = [];
        for (const zone of map.zones) {
            zone.title && made.push({ ...still, id: `z${zone.id}`, type: "zone", position: { x: zone.x, y: zone.y }, width: zone.width, height: zone.height, zIndex: 0, data: { zone, open: () => toZone(zone) } });
            if (detail === "far" && zone.title) {
                continue;
            }
            for (const column of zone.columns) {
                made.push({ ...still, id: `c${zone.id}:${column.key}`, type: "column", position: { x: column.x, y: column.y }, width: column.width, height: column.height, zIndex: 1, data: { column, zone, open: () => toColumn(zone, column) } });
                if (detail !== "near") {
                    continue;
                }
                (data.columns[`${zone.id}:${column.key}`] || []).forEach((id, at) => {
                    const card = data.cards[id];
                    card && made.push({
                        id: `k${zone.id}:${column.key}:${id}`, type: "task", position: slot(column, at), width: CARD[0], height: CARD[1], zIndex: 3,
                        draggable: Boolean(data.movable), data: { card, zone, column, open: () => host.openRecord(id, card.name).then(refresh) },
                    });
                });
            }
            for (const one of zone.boards) {
                made.push({ ...still, id: `b${one.id}`, type: "board", position: { x: one.x, y: one.y }, width: one.width, height: one.height, zIndex: 2, data: { board: one, open: () => host.openBoard(one.id) } });
            }
        }
        return made;
    }, [map, data, detail]);
    useEffect(() => {
        setItems((current) => {
            const chosen = new Set(current.filter((item) => item.selected).map((item) => item.id));
            return nodes.map((node) => (chosen.has(node.id) ? { ...node, selected: true } : node));
        });
    }, [nodes, again]);

    /** A card let go over another column of its zone: Odoo changes the field grouped by. */
    const drop = (event, node) => {
        const { card, zone, column } = node.data || {};
        if (!card) {
            return;
        }
        // Under the pointer, as in Kanban: after a quick gesture the card is behind it.
        const { clientX: x, clientY: y } = event.changedTouches?.[0] || event;
        const point = flow.screenToFlowPosition({ x, y });
        const target = columnAt(zone, point);
        if (!target || target.key === column.key) {
            setAgain((count) => count + 1);
            return;
        }
        // A later answer must not put the card back where it was.
        turn.current++;
        setData((now) => ({ ...now, ...moved(now, zone.id, card.id, column.key, target.key, { x: point.x - target.x, y: point.y - target.y }) }));
        dropped.current.push([card.id, `${zone.id}:${target.key}`]);
        choices.keep(asks(card, latest.current.groupBy, column, target));
        choices.send();
    };

    // -- actions --------------------------------------------------------------
    const copy = async () => {
        const root = element.querySelector(".uk-canvas");
        const seen = shown(flow.getViewport(), size());
        const wanted = new Set(
            items.filter((item) => overlaps({ ...item.position, width: item.width, height: item.height }, seen)).map((item) => item.id)
        );
        setItems((current) => current.map((item) => (item.selected ? { ...item, selected: false } : item)));
        const { ClipboardItem, navigator } = element.ownerDocument.defaultView;
        try {
            // The browser allows this only at once after the click or the key.
            await navigator.clipboard.write([new ClipboardItem({ "image/png": picture(root, { nodes: wanted, edges: new Set() }) })]);
            host.notify(t("Copied as PNG"), "success");
        } catch (error) {
            console.error(error);
            host.notify(t("The picture could not be copied."));
        }
    };
    const only = data.zones.length === 1 && data.zones[0].title ? data.zones[0] : null;
    const create = async () => {
        setBusy(true);
        try {
            // As Odoo has them now: a task may have gone to a column that is not on the screen.
            await choices.send();
            const { zones } = await host.loadScene(data.groupBy);
            const found = await host.loadCards([only.id], data.groupBy);
            const cards = Object.fromEntries(found.cards.map((card) => [card.id, card]));
            await host.createCanvas(only.id, board(zones.find(({ id }) => id === only.id) || only, found.columns, cards, data.groupBy, host.taskUrl));
        } catch (error) {
            fail(error);
        }
        setBusy(false);
    };

    // -- the path -------------------------------------------------------------
    const zone = map.zones.find((one) => one.id === focus.zone) || (map.zones.length === 1 ? map.zones[0] : null);
    const column = zone?.columns.find((one) => one.key === focus.column);
    const steps = [
        { label: host.root, go: host.up ? () => host.up(only?.id) : () => whole() },
        zone?.title && { label: zone.title, go: () => toZone(zone) },
        column && { label: column.title, go: () => toColumn(zone, column) },
    ].filter(Boolean);
    const up = () => {
        if (column) {
            toZone(zone);
        } else if (map.zones.length > 1 && zone) {
            whole();
        } else {
            host.up?.(only?.id);
        }
    };

    useEffect(() => {
        const page = element.ownerDocument;
        const onKey = (event) => {
            const { target } = event;
            const ours = (target === page.body || element.contains(target)) && !target.closest("input, textarea, select, [contenteditable=true]");
            // A record opened over the map takes the keys.
            if (!ours || event.defaultPrevented || event.altKey || page.querySelector(".modal")) {
                return;
            }
            const run = (action) => (event.preventDefault(), action());
            if (event.metaKey || event.ctrlKey) {
                return event.shiftKey && event.key.toLowerCase() === "c" && run(copy);
            }
            if (event.key === "Enter" && !target.closest("button")) {
                const found = items.find((item) => item.id === target.closest(".react-flow__node")?.dataset.id);
                return found && run(found.data.open);
            }
            const action = {
                Escape: up, "+": () => flow.zoomIn({ duration: 150 }), "=": () => flow.zoomIn({ duration: 150 }), "-": () => flow.zoomOut({ duration: 150 }), "!": fit,
            }[event.key] || (event.shiftKey && event.code === "Digit1" && fit);
            action && run(action);
        };
        // Before Odoo's own Escape, which would leave the page.
        page.addEventListener("keydown", onKey);
        return () => page.removeEventListener("keydown", onKey);
    });

    const context = useMemo(() => ({ t }), [t]);
    const nothing = status === "ready" && !data.zones.some((one) => one.title || one.columns.length);

    return (
        <CanvasContext.Provider value={context}>
            <ReactFlow
                className={`uk-canvas uk-map is-${detail} ${placed ? "" : "is-placing"}`}
                // A finger on a draggable card moves the card: on touch, one taps it first, so that a swipe or a pinch moves the map.
                nodes={TOUCH ? items.map((node) => (node.draggable && !node.selected ? { ...node, draggable: false } : node)) : items}
                edges={[]}
                nodeTypes={nodeTypes}
                onNodesChange={(changes) => setItems((current) => changes.applyTo(current))}
                onNodeClick={(_, node) => node.type !== "task" && node.data.open()}
                onNodeDoubleClick={(_, node) => node.type === "task" && node.data.open()}
                onNodeDragStop={drop}
                onMove={load}
                onMoveEnd={() => {
                    const view = flow.getViewport();
                    let now = focus;
                    const target = aimed.current;
                    if (!target || Math.abs(view.zoom - target.zoom) > 0.001 || Math.hypot(view.x - target.x, view.y - target.y) > 2) {
                        const { zone, column } = whereAmI(mapNow.current, view, size());
                        now = { zone: zone?.id, column: column?.key };
                        setFocus(now);
                    }
                    placed && host.place.set({ view, focus: now, lens: lensNow.current });
                    load();
                }}
                nodesConnectable={false}
                deleteKeyCode={null}
                selectionKeyCode={null}
                multiSelectionKeyCode={null}
                disableKeyboardA11y
                zIndexMode="manual"
                elevateNodesOnSelect={false}
                onlyRenderVisibleElements
                minZoom={FURTHEST}
                maxZoom={2}
                panOnScroll={!TOUCH}
                zoomOnDoubleClick={false}
                nodeDragThreshold={4}
                proOptions={{ hideAttribution: false }}
            >
                <ZoomValue element={element} />
                <Background gap={24} size={1.5} />
                {/* Alone, the first step only says the title of the page again. */}
                {steps.length > 1 && (
                    <Panel position="top-left" className="uk-status uk-path">
                        <nav aria-label={t("Where you are")}>
                            {steps.map((step, at) => (
                                <Button key={at} title={step.label} aria-current={at === steps.length - 1 ? "location" : undefined} onClick={step.go}>{step.label}</Button>
                            ))}
                        </nav>
                    </Panel>
                )}
                <Panel position="top-right" className="uk-map-actions">
                    {byProject && (
                        <div className="uk-tools" role="group" aria-label={t("Inside each project")}>
                            {[["stage_id", t("Stages")], ["milestone_id", t("Milestones")]].map(([key, label]) => (
                                <Button key={key} aria-pressed={lens === key} onClick={() => setLens(key)}>{label}</Button>
                            ))}
                        </div>
                    )}
                    <div className="uk-tools">
                        {data.can_create && only && <Button aria-label={t("Create a canvas")} title={t("Create a canvas")} disabled={busy} onClick={create}><Icon name="zone" /> <span>{t("Create a canvas")}</span></Button>}
                        <Button aria-label={t("Copy as PNG")} title={t("Copy as PNG")} onClick={copy}><Icon name="image" /></Button>
                    </div>
                </Panel>
                <Panel position="bottom-left" className="uk-corner">
                    <ZoomBar t={t} flow={flow} fit={fit} />
                </Panel>
                {nothing && <Panel position="top-center" className="uk-hint">{byProject ? t("No project found") : t("No task found")}</Panel>}
                {status === "failed" && (
                    <Panel position="top-center" className="uk-status uk-failed" role="alert">
                        {t("Odoo does not answer.")}
                        <Button onClick={() => (setStatus("loading"), refresh())}>{t("Try again")}</Button>
                    </Panel>
                )}
            </ReactFlow>
        </CanvasContext.Provider>
    );
}

export const MapView = (props) => (
    <ReactFlowProvider>
        <TheMap {...props} />
    </ReactFlowProvider>
);
