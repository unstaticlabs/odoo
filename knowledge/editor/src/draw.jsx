// The tools that put something on the canvas: pick one, then click or drag.
import { useEffect, useRef, useState } from "react";

import { smooth, stroke } from "./arrange.js";
import { LOOK, colorOf, newId } from "./model.js";

/** Size of what a click puts down; a drag gives its own. */
const SIZE = { note: [200, 200], box: [200, 120], ellipse: [200, 140], diamond: [200, 160], text: [300, 40], zone: [480, 400] };
const POINT = 12;
export const isDrawing = (tool) => tool in SIZE || ["arrow", "pen", "comment"].includes(tool);
/** What each tool draws with, until another color is picked. */
export const INKS = { note: { color: "3" }, box: {}, ellipse: {}, diamond: {}, zone: {}, pen: { width: 4 } };

const cardOf = (tool, ink, t) =>
    ({
        note: { type: "text", text: "" },
        box: { type: "text", text: "", [LOOK]: { center: true } },
        ellipse: { type: "text", text: "", [LOOK]: { shape: "ellipse", center: true } },
        diamond: { type: "text", text: "", [LOOK]: { shape: "diamond", center: true } },
        text: { type: "text", text: "", [LOOK]: { shape: "text", size: 24 } },
        zone: { type: "group", label: t("Zone") },
    })[tool];

function boxOf([[ax, ay], [bx, by]]) {
    return { x: Math.min(ax, bx), y: Math.min(ay, by), width: Math.abs(ax - bx), height: Math.abs(ay - by) };
}

/** What a card or an arrow drawn by hand becomes, as cards and arrows to add. */
export function drawn(tool, points, ink, { nodes, zoom, t }) {
    const id = newId();
    const [from, to] = [points[0], points.at(-1)];
    const far = Math.hypot(to[0] - from[0], to[1] - from[1]) * zoom > 8;
    if (tool === "pen") {
        const line = smooth(points, 0.8 / zoom);
        const half = ink.width / 2;
        const [x, y] = [0, 1].map((at) => Math.min(...line.map((point) => point[at])) - half);
        const [width, height] = [0, 1].map((at) => Math.max(...line.map((point) => point[at])) + half - [x, y][at]);
        const flat = line.flatMap(([px, py]) => [px - x, py - y]).map((value) => Math.round(value * 10) / 10);
        return { nodes: [{ id, type: "text", text: "", x, y, width, height, color: ink.color, [LOOK]: { shape: "pen", line: flat, box: [width, height].map(Math.round), width: ink.width } }] };
    }
    if (tool === "arrow") {
        const added = [];
        const [a, b] = [from, to].map(([x, y]) => {
            const under = nodes.findLast((n) => n.type !== "group" && n[LOOK]?.shape !== "pen" && x >= n.x && x <= n.x + n.width && y >= n.y && y <= n.y + n.height);
            if (under) {
                return under.id;
            }
            added.push({ id: newId(), type: "text", text: "", x: x - POINT / 2, y: y - POINT / 2, width: POINT, height: POINT, [LOOK]: { shape: "point" } });
            return added.at(-1).id;
        });
        return far && a !== b ? { nodes: added, edges: [{ id, fromNode: a, toNode: b, ...(ink?.color && { color: ink.color }) }] } : null;
    }
    const [width, height] = SIZE[tool];
    const box = boxOf([from, to]);
    const size = far && box.width > 20
        ? { ...box, height: tool === "text" ? height : Math.max(box.height, 40), width: Math.max(box.width, 60) }
        : { x: from[0] - (tool === "text" ? 0 : width / 2), y: from[1] - height / 2, width, height };
    return { nodes: [{ id, ...size, ...cardOf(tool, ink, t), ...(ink?.color && { color: ink.color }) }] };
}

/** Takes the pointer before the canvas does, while a tool is picked. */
export function useDrawing({ tool, flow, finish }) {
    const [draft, setDraft] = useState(null);
    const stop = useRef(null);
    const latest = useRef(finish);
    latest.current = finish;
    useEffect(() => () => stop.current?.(), [tool]);
    if (!isDrawing(tool)) {
        return { draft: null };
    }
    const outside = (event) => event.target.closest(".react-flow__panel, .uk-floating");
    const onPointerDownCapture = (event) => {
        if (event.button || !event.isPrimary || outside(event)) {
            return;
        }
        event.stopPropagation();
        const page = event.currentTarget.ownerDocument;
        // Ends the text being written, as a click elsewhere does.
        page.activeElement?.blur?.();
        const at = ({ clientX: x, clientY: y }) => {
            const point = flow.screenToFlowPosition({ x, y });
            return [point.x, point.y];
        };
        const points = [at(event)];
        setDraft({ tool, points });
        const move = (next) => {
            if (next.pointerId === event.pointerId) {
                const steps = next.getCoalescedEvents?.() ?? [];
                points.push(...(steps.length ? steps : [next]).map(at));
                setDraft({ tool, points: [...points] });
            }
        };
        const up = (last) => {
            if (last.pointerId === event.pointerId) {
                stop.current();
                last.type === "pointerup" && latest.current(tool, points);
            }
        };
        const view = page.defaultView;
        stop.current = () => {
            view.removeEventListener("pointermove", move);
            view.removeEventListener("pointerup", up);
            view.removeEventListener("pointercancel", up);
            stop.current = null;
            setDraft(null);
        };
        view.addEventListener("pointermove", move);
        view.addEventListener("pointerup", up);
        view.addEventListener("pointercancel", up);
    };
    // The canvas also listens to these, on its own elements.
    const onMouseDownCapture = (event) => event.button || outside(event) || event.stopPropagation();
    const onTouchStartCapture = (event) => event.touches.length > 1 || outside(event) || event.stopPropagation();
    return { draft, drawing: { onPointerDownCapture, onMouseDownCapture, onTouchStartCapture } };
}

export function Draft({ draft, ink }) {
    if (!draft || draft.points.length < 2 || draft.tool === "comment") {
        return null;
    }
    const { tool, points } = draft;
    const [from, to] = [points[0], points.at(-1)];
    const color = colorOf(ink?.color) || (tool === "pen" ? "var(--uk-ink)" : "var(--uk-accent)");
    const { x, y, width, height } = boxOf([from, to]);
    return (
        <svg className="uk-draft">
            {tool === "pen" ? <path d={stroke(points)} fill="none" stroke={color} strokeWidth={ink.width} strokeLinecap="round" strokeLinejoin="round" />
                : tool === "arrow" ? <path d={`M${from}L${to}`} fill="none" stroke={color} strokeWidth={3} />
                : <rect x={x} y={y} width={width} height={height} rx={8} fill={color} fillOpacity={0.15} stroke={color} />}
        </svg>
    );
}

/** The line of a card drawn by hand; it follows the size of its card. */
export function Stroke({ line, box, width }) {
    const points = Array.from({ length: line.length / 2 }, (_, index) => [line[2 * index], line[2 * index + 1]]);
    const path = stroke(points);
    return (
        <svg className="uk-stroke" viewBox={`0 0 ${box[0]} ${box[1]}`} preserveAspectRatio="none">
            <path className="uk-stroke-grip" d={path} />
            <path d={path} style={{ strokeWidth: width }} />
        </svg>
    );
}
