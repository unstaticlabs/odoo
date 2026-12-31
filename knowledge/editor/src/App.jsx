import { ConnectionMode, MarkerType, MiniMap, Panel, ReactFlow, ReactFlowProvider, SelectionMode, ViewportPortal, useReactFlow } from "@xyflow/react";
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";

import { FACING, arrange, beside, bounds, sameZones, tidied } from "./arrange.js";
import { BoardBar, Finder, Help, SelectionBar, Toolbar, ZoomBar, toolOf } from "./bars.jsx";
import { COMMENT, CommentList, Pins, placeOf, useComments } from "./comments.jsx";
import { useDrag } from "./drag.js";
import { History, PastBar } from "./history.jsx";
import { SlideBar, useSlides } from "./slides.jsx";
import { starts } from "./starts.js";
import { Distance, Grid } from "./distance.jsx";
import { Draft, INKS, drawn, isDrawing, useDrawing } from "./draw.jsx";
import { CanvasEdge } from "./edges.jsx";
import { useEdits } from "./edits.js";
import {
    COLUMN, FRAME, HOME, LINKS, LOCK, LOOK, PREVIEW, RECORD, TASKS, ZONE, carried, colorOf, copies, dress, edgeSides, freeSlot, homeOf, isFixed, isRecord, linkedTo, loosePoints, named, newId,
    onlyLink, pack, packFree, pictured, recordKey, resized, textSize, touch, valueOf, whyRefused, zonesUnder,
} from "./model.js";
import { Icon } from "./icons.jsx";
import { Button, CanvasContext, Safe, kindOf, nodeTypes } from "./nodes.jsx";
import { TaskPicker } from "./picker.jsx";
import { copyPicture, picture, pictureScale } from "./picture.js";
import { usePeople, useStatus } from "./people.js";
import { usePinch } from "./pinch.js";
import { refsOf, useRecords } from "./records.js";
import { useStages } from "./stages.js";

// Leaves room for the status, the people and the tools drawn over the canvas.
const ROOM = { top: "96px", bottom: "90px", left: "24px", right: "24px" };
const TOUCH = window.matchMedia?.("(pointer: coarse)").matches;
/** Cards on the clipboard, as Obsidian's own canvas writes and reads them. */
const CLIPBOARD = "obsidian/canvas";
// What this page put there last, and the images: another project cannot read them.
let copied = {};
const isImage = (node) => node.type === "file" && /\.(png|jpe?g|gif|webp)$/i.test(node.file || "");
const TASK_SIZE = [260, 90];
const STEPS = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
const edgeTypes = { canvas: (props) => <Safe of={props.data.edge}><CanvasEdge {...props} /></Safe> };

const loads = (source) =>
    new Promise((answer) => {
        const image = new Image();
        image.referrerPolicy = "no-referrer";
        image.onload = () => answer(true);
        image.onerror = () => answer(false);
        image.src = source;
    });

/** A card without the canvas it is kept in: where it goes says which one takes it. */
const loose = ({ [HOME]: _home, ...card }) => card;

/** The same object while it says the same: what every card reads would draw all of them again. */
function useSame(value) {
    const last = useRef(value);
    if (last.current !== value && JSON.stringify(last.current) !== JSON.stringify(value)) {
        last.current = value;
    }
    return last.current;
}

function Canvas({ live, host, element, t }) {
    usePinch(element, TOUCH);
    const flow = useReactFlow();
    const now = useSyncExternalStore(live.subscribe, live.getState);
    // An earlier version on the screen: { id, when, nodes, edges }. It only shows.
    const [past, setPast] = useState(null);
    const { nodes, edges } = past || now;
    const slides = useSlides(nodes, element);
    const presenting = slides.at !== null && slides.slides.length > 0;
    const state = past || presenting ? { ...now, nodes, edges, canWrite: false } : now;
    const { canWrite } = state;
    const people = usePeople(live);
    const fail = useCallback((error) => host.notify(error.expired ? t("Your Odoo session has expired. Sign in, then try again.") : error.message), [host, t]);
    const known = useRecords(live, host, useMemo(() => refsOf(nodes), [nodes]), state, !past, fail);
    const { keep } = known;
    const { records, edits, unsent } = useEdits(host, t, known);
    const [items, setItems] = useState([]);
    const [selectedEdges, setSelectedEdges] = useState(new Set());
    const [writing, setEditing] = useState(null);
    const [chosenTool, setTool] = useState("select");
    // Without the right to write, only looking around is left.
    const tool = canWrite || chosenTool === "hand" ? chosenTool : "select";
    const [inks, setInks] = useState(INKS);
    const [finding, setFinding] = useState(false);
    const { comments, load: loadComments } = useComments(live, host, state, fail);
    // The list that is open: "comments" or "history".
    const [listing, setListing] = useState(null);
    const [helping, setHelping] = useState(false);
    // While a picture is made: every card is drawn, nothing looks selected, and
    // titles have the size they have when all of the picture is on the screen.
    const [taken, setTaken] = useState(null);
    const copying = taken !== null;
    const movable = canWrite && tool !== "hand";
    const held = useRef(null);
    // Cards about to be added that will be the chosen ones.
    const picked = useRef(new Set());
    const byId = useMemo(() => new Map(nodes.map((node) => [node.id, node])), [nodes]);
    // Somebody else may delete the card, or turn it into a task.
    const editing = byId.has(writing) && (kindOf(byId.get(writing)) === "text" || byId.get(writing)[FRAME]) ? writing : null;
    const { links, applyZone, putAway, choosing, settle, ...stages } = useStages(live, host, t, fail, state, known, held);
    const { mismatches, zoneCounts } = useSame(stages);

    // -- what React Flow draws ----------------------------------------------
    const remoteDrag = useMemo(() => Object.assign({}, ...(past ? [] : people).map((person) => person.drag || {})), [people, past]);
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
                const zIndex = depth.get(node.id) ?? index + 1;
                const draggable = movable && !node[LOCK] && type !== "column";
                if (old && old.data.node === node && old.zIndex === zIndex && old.position.x === x && old.position.y === y && old.type === type && old.draggable === draggable) {
                    return old;
                }
                // Below the cards, and only its name takes the pointer.
                const isArea = ["area", "frame", "column"].includes(type);
                return {
                    ...old,
                    id: node.id,
                    type,
                    position: { x, y },
                    width: node.width,
                    height: node.height,
                    data: { node },
                    zIndex,
                    draggable,
                    ...(type === "column" && { selectable: false }),
                    ...(!old && { selected: picked.current.has(node.id) }),
                    dragHandle: isArea ? ".uk-group-label" : undefined,
                    className: isArea ? "uk-shell-group" : node[LOOK]?.shape === "pen" ? "uk-shell-pen" : undefined,
                };
            });
        });
    }, [nodes, remoteDrag, movable]);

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
                reconnectable: selected && canWrite,
                zIndex: selected ? 1 : 0,
                data: { edge, touches, context: edgeContext, shared: routes.get(route).length > 1 },
            };
        });
    }, [edges, byId, selectedEdges, copying, canWrite, edgeContext]);

    /** The part of the canvas on the screen. */
    const seen = () => {
        const { x, y, width, height } = element.getBoundingClientRect();
        const [from, to] = [flow.screenToFlowPosition({ x, y }), flow.screenToFlowPosition({ x: x + width, y: y + height })];
        return { x: from.x, y: from.y, width: to.x - from.x, height: to.y - from.y };
    };
    const inView = (node) => {
        const { x, y, width, height } = seen();
        return node.x < x + width && node.x + node.width > x && node.y < y + height && node.y + node.height > y;
    };

    // -- choosing and changing -----------------------------------------------
    const chosen = items.filter((item) => item.selected && byId.has(item.id)).map((item) => byId.get(item.id));
    const cut = edges.filter((edge) => selectedEdges.has(edge.id));
    const dragging = items.some((item) => item.dragging);
    const choose = (ids) => {
        picked.current = new Set(ids);
        setSelectedEdges(new Set());
        setItems((current) => current.map((item) => (item.selected === picked.current.has(item.id) ? item : { ...item, selected: picked.current.has(item.id) })));
    };
    /** Adds cards and arrows as one step to undo, and chooses the cards. */
    const add = ({ nodes: cards = [], edges: arrows = [] }) => {
        live.undo.stopCapturing();
        choose(cards.map(({ id }) => id));
        live.add({ nodes: cards, edges: arrows });
    };
    // The new card that somebody writes in before its field is there: among hundreds of cards, that takes a moment.
    const opening = useRef(null);
    const write = (id) => {
        opening.current = id;
        // Unless the next new card already waits for its own field.
        setTimeout(() => (opening.current ?? id) === id && setEditing(id));
    };
    const writeEarly = (event) => {
        const id = opening.current;
        const text = live.text(id)?.toString();
        const letter = event.key.length === 1 ? event.key : { Enter: "\n", Backspace: "" }[event.key];
        if (event.key === "Escape" || text === undefined || !picked.current.has(id)) {
            opening.current = null;
            return false;
        }
        if (letter === undefined || event.metaKey || event.ctrlKey) {
            return false;
        }
        event.preventDefault();
        live.writeText(id, letter ? text + letter : [...text].slice(0, -1).join(""));
        return true;
    };
    const undo = () => {
        opening.current = null;
        choosing(() => live.undo.undo());
    };
    const remove = (cards, arrows) => {
        opening.current = null;
        const gone = new Set([...cards.filter((node) => !node[LOCK] && !isFixed(node)).map(({ id }) => id), ...arrows.map(({ id }) => id)]);
        const cutOff = edges.filter(({ id, fromNode, toNode }) => gone.has(id) || gone.has(fromNode) || gone.has(toNode)).map(({ id }) => id);
        live.undo.stopCapturing();
        live.remove([...cards.filter(({ id }) => gone.has(id)).map(({ id }) => id), ...loosePoints(nodes, edges, new Set(cutOff))], cutOff);
    };
    const lineUp = (how) => {
        const places = arrange(how, nodes, chosen.filter((node) => !node[LOCK] && node[HOME] !== TASKS));
        if (how === "tidy") {
            return tidy(sameZones(nodes, places) && { places, sizes: {} });
        }
        live.undo.stopCapturing();
        settle(places, Object.fromEntries(Object.keys(places).map((id) => [id, [byId.get(id).x, byId.get(id).y]])));
    };
    /** Each card stays in its zone: nothing changes in Odoo. */
    const tidy = (found) => {
        if (!found) {
            host.notify(t("Not tidied: a card would change zone, or a locked one would change."));
            return;
        }
        live.undo.stopCapturing();
        live.change(() => {
            Object.entries(found.sizes).forEach(([id, size]) => live.patch(live.nodes, id, { size: size.map(Math.round) }));
            live.move(found.places);
        });
    };
    const nudge = ([dx, dy], far) => {
        const step = far ? 50 : 10;
        const all = new Set(chosen.filter((node) => !node[LOCK] && node[HOME] !== TASKS).flatMap((node) => [node, ...(node.type === "group" ? carried(nodes, node) : [])]));
        settle(Object.fromEntries([...all].map((n) => [n.id, [n.x + dx * step, n.y + dy * step]])), Object.fromEntries([...all].map((n) => [n.id, [n.x, n.y]])));
    };
    /** Copies keep the link of a zone only for a stage or a milestone without a zone in the canvas they go to. */
    const place = (content, dx, dy) => {
        const all = live.getState().nodes;
        const there = (zone, copy) => all.some((node) => linkedTo(node[ZONE], zone) && node[HOME] === live.homeFor?.(copy));
        const made = copies(content, dx, dy, (zone, copy) => !links.some((link) => linkedTo(zone, link)) || there(zone, copy));
        add(made);
        return made.nodes;
    };
    // Cards of another canvas wait here for the name Odoo gives them on this one.
    const unnamed = useRef(new Set());
    useEffect(() => {
        for (const node of [...unnamed.current].map((id) => byId.get(id)).filter(Boolean)) {
            const record = records[recordKey(node[RECORD])];
            if (record) {
                unnamed.current.delete(node.id);
                record.label && live.complete(node.id, { text: named(node, record) });
            }
        }
    }, [records, byId]);
    /** Its readers may not know the tasks and the images of the canvas these come from. */
    const placeStrangers = async (content, dx, dy, images) => {
        const cards = place({ ...content, nodes: content.nodes.map((node) => (isRecord(node) ? { ...node, text: named(node) } : node)) }, dx, dy);
        cards.filter(isRecord).forEach(({ id }) => unnamed.current.add(id));
        const project = live.imageFolder?.split("/")[0];
        const brought = await Promise.all(
            cards.filter((node) => isImage(node) && node.file.split("/")[0] !== project).map(async (node) => {
                // From another tab, the browser may still have it.
                const file = (await images?.get(node.file)) || (await live.image(node.file));
                return Boolean(file) && live.copyImage(node, file);
            })
        );
        brought.includes(false) && fail(new Error(t("An image of another project does not show here. Copy the image itself, then paste it.")));
    };
    const duplicate = () => {
        // A task that Odoo lists shows once in its column.
        const content = packFree(nodes.filter((node) => node[HOME] !== TASKS), edges, chosen);
        content.nodes.length && place(content, 30, 30);
    };
    const { guides, target, onDragStart, onDrag, onDragStop } = useDrag({
        live, flow, nodes, held, setItems, inView,
        drop({ own, start, positions, copy }) {
            const [id] = Object.keys(start);
            if (!copy) {
                live.undo.stopCapturing();
                settle(positions, start);
            } else if (id) {
                const content = packFree(nodes, edges, own);
                content.nodes.length && place({ ...content, nodes: content.nodes.map(loose) }, positions[id][0] - start[id][0], positions[id][1] - start[id][1]);
            }
        },
    });
    /** In the canvas of that card, on a plan: also when it goes a little out of it. */
    const homeAs = (node) => (node[HOME] === undefined || node[HOME] === TASKS ? {} : { [HOME]: node[HOME] });
    /** Another card like this one, on one side of it. */
    const addBeside = (id, side, tied) => {
        const node = byId.get(id);
        const shape = node[LOOK]?.shape;
        const like = kindOf(node) === "text" && !/^(pen|point|text)$/.test(shape) ? { color: node.color, [LOOK]: dress(node, { author: undefined }) } : { [LOOK]: { center: true } };
        const size = kindOf(node) === "text" && shape !== "point" ? node : { ...node, width: 200, height: 120 };
        const next = { id: newId(), type: "text", text: "", ...beside(nodes, size, side, tied ? 80 : 20), ...like, ...homeAs(node) };
        add({ nodes: [next], edges: tied ? [{ id: newId(), fromNode: id, fromSide: side, toNode: next.id, toSide: FACING[side] }] : [] });
        write(next.id);
    };

    // -- comments -----------------------------------------------------------
    const cards = useMemo(() => new Map(items.map((item) => [item.id, item])), [items]);
    const discuss = async (thread) => {
        setListing(null);
        try {
            await host.discuss(thread);
        } catch (error) {
            fail(error);
        }
        loadComments();
    };
    const openComment = (comment) => {
        const place = placeOf(comment, cards);
        const room = seen();
        if (place && (place.x < room.x || place.y < room.y || place.x > room.x + room.width * 0.7 || place.y > room.y + room.height * 0.9)) {
            flow.setCenter(place.x, place.y, { zoom: Math.max(flow.getZoom(), 0.6), duration: 300 });
        }
        discuss({ model: COMMENT, ...comment });
    };
    /** On a record, the discussion is the one Odoo already has. */
    const comment = async (node, place = { x: node.width, y: 0 }) => {
        const record = node && isRecord(node) && records[recordKey(node[RECORD])];
        if (record?.discuss) {
            return discuss(record);
        }
        const already = node && comments.find((one) => one.card === node.id && !one.done);
        if (already) {
            return openComment(already);
        }
        try {
            const name = (record?.label || record?.name || node?.text || node?.label || node?.[PREVIEW]?.title || "").replace(/^[#>\-*\s]+/, "").split("\n")[0];
            const made = await host.addComment({ name, card: node?.id || false, x: Math.round(place.x), y: Math.round(place.y) });
            loadComments();
            discuss({ model: COMMENT, ...made, isNew: true });
        } catch (error) {
            fail(error);
        }
    };
    // A notification of Odoo leads to one of them.
    const wanted = useRef(host.comment);
    const shown = state.ready && (items.length > 0 || !nodes.length);
    useEffect(() => {
        const found = shown && comments.find(({ id }) => id === wanted.current);
        if (found) {
            wanted.current = null;
            setTimeout(() => openComment(found), 400);
        }
    }, [comments, shown]);

    // -- adding -------------------------------------------------------------
    const pointer = useRef(null);
    const middle = () => {
        const box = element.getBoundingClientRect();
        return flow.screenToFlowPosition({ x: box.left + box.width / 2, y: box.top + box.height / 2 });
    };
    const underPointer = () => (pointer.current ? flow.screenToFlowPosition(pointer.current) : middle());
    const { draft, drawing } = useDrawing({
        tool, flow,
        finish(name, points) {
            if (name === "comment") {
                const [x, y] = points.at(-1);
                const under = nodes.findLast((n) => n.type !== "group" && x >= n.x && x <= n.x + n.width && y >= n.y && y <= n.y + n.height);
                setTool("select");
                return comment(under, under ? { x: x - under.x, y: y - under.y } : { x, y });
            }
            const made = drawn(name, points, inks[name], { nodes: live.getState().nodes, zoom: flow.getZoom(), t });
            if (!made) {
                return;
            }
            if (name === "pen") {
                live.undo.stopCapturing();
                return live.add(made);
            }
            add(made);
            setTool("select");
            name === "arrow" ? choose([]) || setSelectedEdges(new Set(made.edges.map(({ id }) => id))) : name === "zone" || write(made.nodes[0].id);
        },
    });
    const cardOf = (record) => ({ text: `[${record.label.replace(/[[\]]/g, "")}](${record.url})`, [RECORD]: { model: record.model, id: record.id } });
    const addRecord = (record) => {
        const all = live.getState().nodes;
        const point = middle();
        const [width, height] = TASK_SIZE;
        const card = { id: newId(), type: "text", width, height, x: point.x - width / 2, y: point.y - height / 2, ...cardOf(record) };
        const under = live.frameOf?.(point);
        under && Object.assign(card, homeAs({ [HOME]: under.part }));
        const [stage, milestone] = Object.keys(LINKS).map((field) => ({ field, value: valueOf(record, field) }));
        // A task without a milestone has a zone too, where there is one.
        const inMilestone = homeOf(all, card, milestone, []);
        const home = homeOf(all, card, stage, inMilestone ? [inMilestone] : []) || inMilestone;
        if (home) {
            [card.x, card.y] = freeSlot(all, home, card);
        }
        add({ nodes: [card] });
        keep([record]);
        setTool("select");
    };
    const converting = useRef(new Set());
    const convertOne = async (node) => {
        if (converting.current.has(node.id)) {
            // A second click, before Odoo answers the first one.
            return;
        }
        converting.current.add(node.id);
        try {
            const title = (node.text || "").split("\n")[0].replace(/^[#>\-*\s]+/, "").trim();
            const under = zonesUnder(nodes, { ...node, [RECORD]: { model: "project.task" } }).map((zone) => zone[ZONE]);
            const [stage, milestone] = Object.keys(LINKS).map((field) => under.find((zone) => zone.field === field)?.value);
            const record = await host.createRecord({ title, notes: node.text, stage, milestone });
            const card = cardOf(record);
            keep([record]);
            const size = TASK_SIZE;
            if (live.text(node.id)?.toString() === node.text && !live.isWrittenOn(node.id)) {
                live.change(() => {
                    live.replaceText(node.id, card.text);
                    live.patch(live.nodes, node.id, { [RECORD]: card[RECORD], [LOOK]: undefined, color: undefined, size });
                });
            } else {
                // Changed while Odoo answered, or about to: the note stays, next to its task.
                live.addNode({ id: newId(), type: "text", x: node.x + node.width + 20, y: node.y, width: size[0], height: size[1], ...card, ...homeAs(node) });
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
                fail(whyRefused(error, file, t));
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

    const convert = async () => {
        for (const node of chosen.filter((one) => kindOf(one) === "text" && one.text)) {
            await convertOne(node);
        }
    };

    /** `take` is what becomes of the picture of the chosen cards: copyPicture or savePicture. */
    const takePicture = async (take) => {
        const content = pictured(nodes, edges, chosen);
        const { width, height } = bounds(nodes.filter(({ id }) => content.nodes.has(id)));
        setTaken({ nodes: content.nodes, zoom: Math.min(1, 1200 / width), scale: pictureScale(width, height) });
        await take(picture(element.querySelector(".uk-canvas"), content), { host, t, element, name: (zone && zone.label) || host.name });
        setTaken(null);
    };

    // -- keyboard and clipboard ---------------------------------------------
    const fileInput = useRef();
    const fit = () => flow.fitView({ duration: 300, padding: ROOM });
    const goTo = (cards) => cards.length && flow.fitView({ nodes: cards.map(({ id }) => ({ id })), duration: 300, padding: ROOM, maxZoom: 1 });
    const pick = (name) => (name === "image" ? fileInput.current.click() : setTool(name));
    const order = (way) => {
        const levels = nodes.map((node) => node.ord || 0);
        const edge = way > 0 ? Math.max(...levels) + 1 : Math.min(...levels) - chosen.length;
        live.change(() => chosen.forEach((node, index) => live.patch(live.nodes, node.id, { ord: edge + index })));
    };
    const lock = () => {
        const on = !chosen.every((node) => node[LOCK]);
        live.change(() => chosen.forEach((node) => live.patch(live.nodes, node.id, { [LOCK]: on || undefined })));
    };
    const zone = chosen.length === 1 && chosen[0].type === "group" && !isFixed(chosen[0]) ? chosen[0] : null;
    const board = chosen.length === 1 && !cut.length && chosen[0][FRAME] ? chosen[0] : null;
    // On a plan, the other canvases are not concerned.
    const sameCanvas = zone && nodes.filter((node) => node[HOME] === zone[HOME]);
    const doing = {
        findPeople: (query) => host.searchPeople(query).catch((error) => (fail(error), [])),
        edits, convert, takePicture, duplicate, lock, order, comment: host.discuss && comment,
        arrange: lineUp,
        tidy: zone && carried(nodes, zone).length > 0 && (() => tidy(tidied(sameCanvas, zone))),
        remove: () => remove(chosen, cut),
        resizeText: (cards, size) => live.change(() => cards.forEach((node) => live.patch(live.nodes, node.id, resized(node, size)))),
    };
    /** With Ctrl or Cmd; the key alone says what it does. */
    const commands = {
        z: (event) => (event.shiftKey ? choosing(() => live.undo.redo()) : undo()),
        y: () => choosing(() => live.undo.redo()),
        d: duplicate,
        a: () => choose(live.together?.(chosen.map(({ id }) => id)) || nodes.map(({ id }) => id)),
        l: (event) => event.shiftKey && chosen.length && lock(),
        Enter: () => chosen.length === 1 && addBeside(chosen[0].id, "right"),
    };
    useEffect(() => {
        // Several canvases, a dialog or a note may be open around this one: only
        // take what is typed here, or nowhere in particular while it is active.
        const page = element.ownerDocument;
        const ours = ({ target }) =>
            (target === page.body || element.contains(target)) &&
            !target.closest("input, textarea, select, [contenteditable=true]") &&
            (host.isActive?.() ?? true);
        const onKey = (event) => {
            if (event.defaultPrevented || !ours(event) || (opening.current && writeEarly(event))) {
                return;
            }
            // On many keyboards, [ and ] need the Option key.
            if (event.altKey && !/^[[\]]$/.test(event.key)) {
                return;
            }
            if (presenting) {
                return slides.onKey(event);
            }
            if (event.key === "Enter" && !event.metaKey && !event.ctrlKey && event.target.closest("button, a")) {
                return;
            }
            const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
            const [only] = chosen.length === 1 ? chosen : [];
            const run = (action) => (event.preventDefault(), action(event));
            if (event.metaKey || event.ctrlKey) {
                if (key === "f") {
                    return run(() => setFinding(true));
                }
                if (key === "c" && event.shiftKey && chosen.length) {
                    return run(() => copying || takePicture(copyPicture));
                }
                return canWrite && commands[key] && !(key === "l" && !event.shiftKey) && run(commands[key]);
            }
            const focused = key === "Enter" && event.target.closest(".react-flow__node, .react-flow__edge")?.dataset.id;
            if (focused && focused !== only?.id) {
                return run(() => (choose([focused]), setSelectedEdges(new Set([focused]))));
            }
            const view = {
                Escape: () => (setTool("select"), setFinding(false), setHelping(false), setListing(null), setPast(null), choose([])),
                "?": () => setHelping(!helping), "+": () => flow.zoomIn({ duration: 150 }), "=": () => flow.zoomIn({ duration: 150 }), "-": () => flow.zoomOut({ duration: 150 }),
                "!": fit, "@": () => goTo(chosen),
            }[key] || (event.shiftKey && { Digit1: fit, Digit2: () => goTo(chosen), Digit0: () => flow.zoomTo(1, { duration: 150 }) }[event.code]);
            if (view) {
                return run(view);
            }
            if (!canWrite) {
                return;
            }
            if (STEPS[key] && chosen.length) {
                run(() => nudge(STEPS[key], event.shiftKey));
            } else if (key === "Backspace" || key === "Delete") {
                run(() => remove(chosen, cut));
            } else if (key === "Enter" && only && kindOf(only) === "text" && !only[LOCK]) {
                run(() => setEditing(only.id));
            } else if ((key === "[" || key === "]") && chosen.length) {
                run(() => order(key === "]" ? 1 : -1));
            } else if (!event.shiftKey && toolOf(key) && !(key === "c" && !host.discuss)) {
                run(() => pick(toolOf(key)));
            }
        };
        const onCopy = (event) => {
            // Text chosen on the page is what the person wants to copy.
            if (!ours(event) || !chosen.length || String(page.getSelection())) {
                return;
            }
            event.preventDefault();
            // What is locked stays where it is, also in a zone that goes.
            const cutting = event.type === "cut" && canWrite;
            const free = (node) => !node[FRAME] && !node[COLUMN] && !(cutting && (node[LOCK] || isFixed(node)));
            const content = pack(nodes.filter(free), edges, chosen.filter(free));
            if (!content.nodes.length) {
                return;
            }
            const cards = JSON.stringify(content);
            copied = { cards, canvas: host.key, images: new Map(content.nodes.filter(isImage).map(({ file }) => [file, live.image(file, past?.id)])) };
            event.clipboardData.setData(CLIPBOARD, cards);
            event.clipboardData.setData("text/plain", content.nodes.map((node) => node.text || node.label || node.url).filter(Boolean).join("\n\n"));
            cutting && remove(content.nodes, cut);
        };
        const onPaste = (event) => {
            if (!canWrite || !ours(event)) {
                return;
            }
            const cards = event.clipboardData.getData(CLIPBOARD);
            const files = [...event.clipboardData.files];
            const text = event.clipboardData.getData("text/plain").trim();
            // A copied file comes with its name; a copied table, with its picture.
            const isFile = files.length && (!text || files.some((file) => text.normalize().includes(file.name.normalize())));
            if (cards) {
                event.preventDefault();
                const content = JSON.parse(cards);
                if (content.nodes?.length) {
                    const [box, point] = [bounds(content.nodes), underPointer()];
                    const [dx, dy] = [Math.round(point.x - box.x - box.width / 2), Math.round(point.y - box.y - box.height / 2)];
                    const known = cards === copied.cards;
                    known && copied.canvas === host.key ? place(content, dx, dy) : placeStrangers(content, dx, dy, known ? copied.images : undefined);
                }
            } else if (isFile || text) {
                event.preventDefault();
                isFile ? addFiles(files, underPointer()) : addText(text);
            }
        };
        const listeners = { keydown: onKey, copy: onCopy, cut: onCopy, paste: onPaste };
        Object.entries(listeners).forEach(([name, listener]) => page.addEventListener(name, listener));
        return () => Object.entries(listeners).forEach(([name, listener]) => page.removeEventListener(name, listener));
    });

    // -- who else is here ---------------------------------------------------
    const reconnecting = useRef(false);
    const [followed, setFollowed] = useState(null);
    const leader = people.find(({ id }) => id === followed);
    useEffect(() => {
        leader?.view && flow.fitBounds(leader.view, { padding: 0, duration: 200 });
    }, [leader?.view]);
    const lastShare = useRef({ cursor: 0, view: 0 });
    const lateShare = useRef();
    useEffect(() => () => clearTimeout(lateShare.current), []);
    const share = (what, value) => {
        const wait = 40 - performance.now() + lastShare.current[what];
        clearTimeout(lateShare.current);
        if (wait > 0) {
            // Where it stops counts too.
            lateShare.current = setTimeout(share, wait, what, value);
            return;
        }
        lastShare.current[what] = performance.now();
        live.share({ [what]: value() });
    };

    const editors = useSame(useMemo(() => Object.fromEntries((past ? [] : people).filter((p) => p.editing).map((p) => [p.editing, p.user])), [people, past]));
    const latestBeside = useRef(addBeside);
    latestBeside.current = addBeside;
    const quick = useCallback((...args) => latestBeside.current(...args), []);
    // What opens elsewhere would stay behind the full screen.
    const outside = (open) => (...args) => {
        presenting && slides.stop();
        return open(...args);
    };
    const context = useMemo(
        // The stages of now say nothing about a card in an earlier version.
        () => ({ live, host, openRecord: outside(host.openRecord), t, canWrite, records, links, editors, editing, setEditing, fail, opening, mismatches: past ? {} : mismatches, zoneCounts, applyZone, putAway, picture: taken, addBeside: quick, version: past?.id }),
        [live, host, t, canWrite, records, links, editors, editing, mismatches, zoneCounts, applyZone, putAway, taken, quick, past, presenting]
    );
    const [making, setMaking] = useState(false);
    const createBoard = async () => {
        setMaking(true);
        try {
            const made = await host.createBoard();
            // Once it is among the cards.
            setTimeout(() => (choose([made]), goTo([{ id: made }]), setEditing(made)), 300);
        } catch (error) {
            fail(error);
        }
        setMaking(false);
    };
    const list = (which) => {
        setListing(listing === which ? null : which);
        // Comments are about the canvas of now.
        which === "comments" && setPast(null);
    };
    // The last version asked for shows, unless the person went on with something else.
    const asked = useRef(0);
    useEffect(() => {
        asked.current++;
    }, [listing, writing]);
    const showVersion = async (version, when) => {
        const turn = ++asked.current;
        try {
            const then = version && { ...(await live.version(version.id)), id: version.id, when };
            if (turn === asked.current) {
                choose([]);
                setEditing(null);
                setPast(then);
            }
        } catch {
            turn === asked.current && fail(new Error(t("Earlier versions cannot be read now.")));
        }
    };
    const restore = () => {
        choosing(() => live.restore(past));
        setPast(null);
        setListing(null);
    };
    const stuck = !state.saved && live.refused;
    const saved = state.saved && !unsent;
    const download = () => live.download(host.project || "canvas");
    const status = useStatus(state, saved, t) || (state.link === "connecting" ? t("Connecting…") : !now.canWrite ? t("Read only") : saved ? t("Saved") : t("Saving…"));

    return (
        <CanvasContext.Provider value={context}>
            <ReactFlow
                className={`uk-canvas ${isDrawing(tool) ? "is-drawing" : ""} ${tool === "hand" ? "is-hand" : ""} ${presenting ? "is-presenting" : ""}`}
                {...drawing}
                onPointerDownCapture={(event) => {
                    opening.current = null;
                    event.target.closest(".react-flow__panel") || asked.current++;
                    drawing?.onPointerDownCapture(event);
                }}
                nodes={copying ? items.map((item) => (item.selected ? { ...item, selected: false } : item)) : items}
                edges={lines}
                nodeTypes={nodeTypes}
                edgeTypes={edgeTypes}
                onNodesChange={(changes) => setItems((current) => changes.applyTo(current))}
                onEdgesChange={(changes) => {
                    const chosenEdges = changes.getByType("select");
                    chosenEdges.length &&
                        setSelectedEdges((current) => {
                            const next = new Set(current);
                            chosenEdges.forEach(({ id, selected }) => (selected ? next.add(id) : next.delete(id)));
                            return next;
                        });
                }}
                onNodeDragStart={onDragStart}
                onNodeDrag={onDrag}
                onNodeDragStop={onDragStop}
                onSelectionDragStart={(event, dragged) => onDragStart(event, dragged[0], dragged)}
                onSelectionDrag={(event, dragged) => onDrag(event, dragged[0])}
                onSelectionDragStop={onDragStop}
                onConnect={({ source, target, sourceHandle, targetHandle }) =>
                    source !== target && live.addEdge({ id: newId(), fromNode: source, fromSide: sourceHandle, toNode: target, toSide: targetHandle })
                }
                onConnectEnd={(_, { fromNode, fromHandle, toNode, to }) => {
                    // Let go over nothing: a new card, at the end of the arrow.
                    if (fromNode && !toNode && !reconnecting.current) {
                        const side = fromHandle.id;
                        const { width, height } = byId.get(fromNode.id);
                        const [w, h] = kindOf(byId.get(fromNode.id)) === "text" && width > 40 ? [width, height] : [200, 120];
                        const card = { id: newId(), type: "text", text: "", width: w, height: h, x: to.x - (side === "left" ? w : side === "right" ? 0 : w / 2), y: to.y - (side === "top" ? h : side === "bottom" ? 0 : h / 2), [LOOK]: { center: true } };
                        add({ nodes: [card], edges: [{ id: newId(), fromNode: fromNode.id, fromSide: side, toNode: card.id, toSide: FACING[side] }] });
                        write(card.id);
                    }
                }}
                onReconnectStart={() => (reconnecting.current = true)}
                onReconnectEnd={() => (reconnecting.current = false)}
                onReconnect={({ id, data }, { source, sourceHandle, target, targetHandle }) =>
                    source !== target && live.patch(live.edges, id, { fromNode: source, fromSide: sourceHandle, toNode: target, toSide: targetHandle, [LOOK]: dress(data.edge, { start: undefined, end: undefined }) })
                }
                onFocus={({ target }) => {
                    // With Tab, a card outside the screen comes into it.
                    const node = target.matches(".react-flow__node:focus-visible") && byId.get(target.dataset.id);
                    node && !inView(node) && flow.setCenter(node.x + node.width / 2, node.y + node.height / 2, { zoom: flow.getZoom(), duration: 200 });
                }}
                onPointerDown={() => followed && setFollowed(null)}
                onPointerMove={(event) => {
                    pointer.current = { x: event.clientX, y: event.clientY };
                    share("cursor", () => flow.screenToFlowPosition(pointer.current));
                }}
                onPointerLeave={() => {
                    clearTimeout(lateShare.current);
                    pointer.current = null;
                    live.share({ cursor: null });
                }}
                // Not while following somebody: two people who follow each other would never stop.
                onMove={() => people.length && !leader && share("view", seen)}
                onMoveEnd={() => {
                    shown && host.place?.set(flow.getViewport());
                    people.length && !leader && live.share({ view: seen() });
                }}
                onClick={(event) => {
                    const note = host.openNote && event.target.closest("[data-note]");
                    note && outside(host.openNote)(note.dataset.note, event);
                }}
                onDoubleClick={(event) => {
                    if (canWrite && event.target.classList.contains("react-flow__pane")) {
                        const { x, y } = flow.screenToFlowPosition({ x: event.clientX, y: event.clientY });
                        const note = drawn("note", [[x, y]], inks.note, { nodes, zoom: 1, t });
                        add(note);
                        write(note.nodes[0].id);
                    }
                }}
                onDragOver={(event) => event.preventDefault()}
                onDrop={(event) => {
                    event.preventDefault();
                    canWrite && addFiles(event.dataTransfer.files, flow.screenToFlowPosition({ x: event.clientX, y: event.clientY }));
                }}
                connectionMode={ConnectionMode.Loose}
                connectionRadius={30}
                connectOnClick={false}
                deleteKeyCode={null}
                multiSelectionKeyCode={["Shift", "Meta", "Control"]}
                selectionKeyCode={null}
                // Its arrow keys move a card on this screen only.
                disableKeyboardA11y
                zIndexMode="manual"
                elevateNodesOnSelect={false}
                // An imported board can be 26,000 wide: a phone shows all of it.
                minZoom={0.01}
                maxZoom={4}
                panOnScroll={!TOUCH}
                selectionOnDrag={!TOUCH && tool !== "hand"}
                panOnDrag={TOUCH || tool === "hand" ? true : [1, 2]}
                selectionMode={SelectionMode.Partial}
                zoomOnDoubleClick={false}
                nodesConnectable={canWrite}
                nodesDraggable={!presenting}
                elementsSelectable={!presenting}
                nodesFocusable={!presenting}
                proOptions={{ hideAttribution: false }}
            >
                <FirstView ready={shown} empty={!nodes.length} place={host.place} />
                {!copying && <Distance element={element} items={items} pointer={pointer} />}
                <Grid />
                <MiniMap pannable zoomable nodeColor={(item) => colorOf(item.data.node.color) || "var(--uk-minimap)"} />
                <ViewportPortal>
                    <Draft draft={draft} ink={inks[tool]} />
                    {!past && <Pins {...{ t, comments, cards }} onOpen={openComment} />}
                    {byId.has(target) && <Target {...byId.get(target)} />}
                    {guides.length > 0 && <svg className="uk-draft">{guides.map(([x1, y1, x2, y2]) => <line key={`${x1},${y1},${x2}`} {...{ x1, y1, x2, y2 }} />)}</svg>}
                    {!past && people.filter((person) => person.cursor).map((person) => (
                        <div key={person.id} className="uk-cursor" style={{ transform: `translate(${person.cursor.x}px, ${person.cursor.y}px)`, "--uk-editor": person.user.color }}>
                            <svg width="18" height="18" viewBox="0 0 18 18"><path d="M1 1l6 15 2.4-6.2L16 7z" /></svg>
                            <span>{person.user.name}</span>
                        </div>
                    ))}
                </ViewportPortal>
                {state.ready && canWrite && !nodes.length && !draft && (
                    <Panel position="top-center" className="uk-hint">
                        <p>{t("Double-click to write a note, paste a link or an Odoo task, or pick a tool below.")}</p>
                        <p className="uk-starts">
                            {starts(t, links).map(([name, content]) => (
                                <Button key={name} onClick={() => (live.add(content()), requestAnimationFrame(() => requestAnimationFrame(fit)))}>{t(name)}</Button>
                            ))}
                        </p>
                    </Panel>
                )}
                <Panel position="top-left" className="uk-status" role="status">
                    <span className={`uk-dot is-${state.problem || state.expired ? "offline" : state.link} ${saved ? "" : "is-busy"}`} />
                    <span title={status === t("Saved") && typeof state.inGit === "boolean" ? t(state.inGit ? "Also in Git" : "Not in Git yet") : undefined}>{status}</span>
                    {/* The page of a plan has its name already. */}
                    {host.project && !live.tasks && <span className="uk-project" title={t("Zones and new tasks use this Odoo project")}>📁 {host.project}</span>}
                    {host.up && <Button className="uk-up" onClick={host.up}>{t("All projects")}</Button>}
                    {stuck && <Button onClick={download}>{t("Download my changes")}</Button>}
                    {state.expired && !state.problem && <Button onClick={host.signIn}>{t("Sign in")}</Button>}
                </Panel>
                <Panel position="top-right" className="uk-top">
                    {now.canWrite && host.createBoard && <Button className="uk-list" disabled={making || state.link !== "live"} title={t("New canvas")} onClick={createBoard}><Icon name="zone" /> <span>{t("New canvas")}</span></Button>}
                    <Button className="uk-list" disabled={state.link !== "live"} aria-expanded={listing === "history"} aria-label={t("Earlier versions")} title={t("Earlier versions")} onClick={() => list("history")}><Icon name="history" /></Button>
                    {comments.length > 0 && (
                        <Button className="uk-list" aria-expanded={listing === "comments"} aria-label={t("Comments")} title={t("Comments")} onClick={() => list("comments")}>
                            <Icon name="comment" /> {comments.filter(({ done }) => !done).length}
                        </Button>
                    )}
                    {listing === "history" && <History {...{ t, live, past, fail }} onPlan={Boolean(live.tasks)} lang={host.lang} show={showVersion} onClose={() => list("history")} />}
                    {listing === "comments" && <CommentList {...{ t, comments }} onPick={openComment} onClose={() => list("comments")} />}
                    <div className="uk-people">
                        {[{ id: 0, user: host.user }, ...people].map(({ id, user }) => (
                            <Button key={id} disabled={!id} aria-pressed={id !== 0 && id === followed} title={id ? t("Follow %s", user.name) : user.name} style={{ background: user.color }} onClick={() => setFollowed(id === followed ? null : id)}>{user.name.slice(0, 1).toUpperCase()}</Button>
                        ))}
                    </div>
                </Panel>
                <Panel position="bottom-left" className="uk-corner">
                    {helping && <Help t={t} />}
                    {finding && <Finder t={t} nodes={nodes} records={records} onClose={() => setFinding(false)} onPick={(node) => (choose([node.id]), goTo([node]))} />}
                    <ZoomBar {...{ t, flow, fit, finding, setFinding, helping, setHelping }} present={slides.slides.length > 0 && (() => (choose([]), slides.start()))} />
                </Panel>
                {presenting && <Panel position="bottom-center" className="uk-slides"><SlideBar {...{ t, ...slides }} /></Panel>}
                {past && !presenting && <Panel position="bottom-center" className="uk-bottom"><PastBar {...{ t, past }} restore={now.canWrite && restore} close={() => showVersion(null)} /></Panel>}
                {canWrite && board && !dragging && tool === "select" && <BoardBar {...{ t, live, host, lock }} node={board} />}
                {canWrite && !board && (chosen.length > 0 || cut.length > 0) && !editing && !dragging && tool === "select" && (
                    <SelectionBar
                        {...{ t, chosen, cut, live, links, doing, copying }} me={host.user} fixed={chosen.some(isFixed)}
                        tasks={chosen.map((node) => records[recordKey(node[RECORD] || {})]).filter((record) => record?.users)}
                        project={host.project}
                    />
                )}
                {canWrite && (
                    <Panel position="bottom-center" className="uk-bottom">
                        {tool === "task" && <TaskPicker host={host} t={t} fail={fail} onPick={addRecord} onClose={() => setTool("select")} />}
                        <Toolbar {...{ t, tool, setTool, inks }} without={host.discuss ? null : "comment"} setInk={(name, ink) => setInks((all) => ({ ...all, [name]: { ...all[name], ...ink } }))} onImage={() => pick("image")} undo={undo} redo={() => choosing(() => live.undo.redo())} />
                        <input ref={fileInput} type="file" accept="image/png,image/jpeg,image/gif,image/webp" multiple hidden onChange={({ target }) => (addFiles([...target.files]), (target.value = ""))} />
                    </Panel>
                )}
            </ReactFlow>
        </CanvasContext.Provider>
    );
}

/** The canvas of a plan where a card would go. */
const Target = ({ x, y, width, height }) => <svg className="uk-draft"><rect {...{ x, y, width, height }} rx={14} fill="none" stroke="var(--uk-accent)" strokeWidth={3} vectorEffect="non-scaling-stroke" /></svg>;

/** Shows everything once, or what this person last saw. A canvas that opens empty stays still when its first card comes. */
function FirstView({ ready, empty, place }) {
    const flow = useReactFlow();
    const done = useRef(false);
    useEffect(() => {
        if (ready && !done.current) {
            done.current = true;
            const before = place?.get();
            before ? flow.setViewport(before) : empty || requestAnimationFrame(() => flow.fitView({ padding: ROOM, maxZoom: 1 }));
        }
    }, [ready]);
    return null;
}

export const App = (props) => (
    <ReactFlowProvider>
        <Canvas {...props} />
    </ReactFlowProvider>
);
