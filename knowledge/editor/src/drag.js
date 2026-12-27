// Moving cards by hand: a zone takes what it holds, a card lines up with those
// around it, and with Alt a copy goes instead of the card.
import { useRef, useState } from "react";

import { bounds, leaders, snap } from "./arrange.js";
import { FRAME, HOME, carried, insideGroup } from "./model.js";

const REACH = 6;

/** `held` tells the rest of the page what is being dragged. */
export function useDrag({ live, flow, nodes, held, setItems, inView, drop }) {
    const [guides, setGuides] = useState([]);
    // On a plan: the canvas that takes these cards when they are let go.
    const [target, setTarget] = useState(null);
    const lastShare = useRef(0);
    const onDragStart = (event, lead, dragged = [lead]) => {
        const start = {};
        const own = dragged.map(({ id }) => nodes.find((node) => node.id === id)).filter(Boolean);
        for (const node of own) {
            start[node.id] = [node.x, node.y];
            if (node.type === "group") {
                // A copy takes the locked cards too: they stay where they are.
                (event.altKey ? insideGroup : carried)(nodes, node).forEach((n) => (start[n.id] = [n.x, n.y]));
            }
        }
        held.current = {
            own, start, positions: { ...start }, copy: event.altKey,
            box: own.length && bounds(leaders(nodes, own)),
            // Lined up with what is on the same canvas; a whole one, with the others.
            others: nodes.filter((n) => !start[n.id] && n.width > 20 && n[HOME] === own[0]?.[HOME] && inView(n)),
        };
    };
    const onDrag = (event, lead) => {
        const drag = held.current;
        if (!drag?.box) {
            return;
        }
        const { start, positions, box, others, own } = drag;
        let [dx, dy] = [lead.position.x - start[lead.id][0], lead.position.y - start[lead.id][1]];
        // Ctrl or Cmd lets a card go anywhere.
        const pull = event.ctrlKey || event.metaKey ? { dx: 0, dy: 0, lines: [] } : snap({ ...box, x: box.x + dx, y: box.y + dy }, others, REACH / flow.getZoom());
        [dx, dy] = [dx + pull.dx, dy + pull.dy];
        for (const id of Object.keys(start)) {
            positions[id] = [start[id][0] + dx, start[id][1] + dy];
        }
        setGuides((shown) => (shown.length || pull.lines.length ? pull.lines : shown));
        place(positions);
        live.over && setTarget(own.some((node) => node[FRAME]) ? null : live.over(positions));
        if (performance.now() - lastShare.current > 50) {
            lastShare.current = performance.now();
            // The place of a whole canvas says where all its cards are.
            const said = own.every((node) => node[FRAME]) ? Object.fromEntries(own.map(({ id }) => [id, positions[id]])) : { ...positions };
            live.share({ drag: drag.copy ? null : said });
        }
    };
    const place = (positions) =>
        setItems((current) => current.map((item) => (positions[item.id] ? { ...item, position: { x: positions[item.id][0], y: positions[item.id][1] } } : item)));
    const onDragStop = () => {
        const drag = held.current;
        held.current = null;
        live.share({ drag: null });
        setGuides([]);
        setTarget(null);
        if (drag) {
            place(drag.copy ? drag.start : drag.positions);
            drop(drag);
        }
    };
    return { guides, target, onDragStart, onDrag, onDragStop };
}
