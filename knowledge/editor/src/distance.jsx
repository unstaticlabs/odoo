// A board holds hundreds of cards, and all of them stay on the page: one that comes
// back shows at once. The browser only draws those around the screen.
import { Background, ViewportPortal, useViewportStore } from "@xyflow/react";
import { useLayoutEffect, useMemo, useRef } from "react";

import { MANY, areaOf, awayFrom, meets } from "./area.js";
import { unreadable } from "./fit.js";
import { Safe } from "./nodes.jsx";
import { AFAR, FEW, sketch } from "./sketch.js";

/** Says on the canvas which texts are too far to read and which cards are too far to draw. No card renders again. */
export function Distance({ element, items, pointer }) {
    const steps = useViewportStore((view) => unreadable(view.transform[2]));
    const last = useRef();
    const area = useViewportStore((view) => (last.current = areaOf(view, last.current)));
    const afar = useViewportStore((view) => view.transform[2] < AFAR);
    const crowded = useMemo(() => afar && items.filter((item) => meets(item, area)).length > MANY, [afar, area, items]);
    useLayoutEffect(() => {
        const canvas = element.querySelector(".uk-canvas");
        canvas.dataset.far = steps;
        return () => delete canvas.dataset.far;
    }, [steps]);
    useLayoutEffect(() => {
        const focused = element.getRootNode().activeElement?.closest(".react-flow__node");
        const away = awayFrom(items, area, focused?.dataset.id);
        for (const card of element.querySelectorAll(".react-flow__node")) {
            card.toggleAttribute("data-away", away.has(card.dataset.id));
        }
    }, [area, items]);
    useLayoutEffect(() => () => element.querySelectorAll("[data-away]").forEach((card) => card.removeAttribute("data-away")), []);
    // Without the drawing, the browser paints the cards.
    return crowded && <Safe of={items}><Sketch element={element} pointer={pointer} all={items.filter((item) => item.selected).length > FEW} /></Safe>;
}

/** One drawing for all the cards of a crowded screen. */
function Sketch({ element, pointer, all }) {
    const canvas = useRef();
    const drawing = useRef();
    // Obsidian moves a canvas from one window to another.
    const page = element.ownerDocument;
    const [transform, width, height] = [useViewportStore((view) => view.transform), useViewportStore((view) => view.width), useViewportStore((view) => view.height)];
    useLayoutEffect(() => {
        const root = element.querySelector(".uk-canvas");
        root.dataset.sketched = all ? "all" : "";
        return () => delete root.dataset.sketched;
    }, [all]);
    useLayoutEffect(() => {
        drawing.current = sketch(element.querySelector(".uk-canvas"), canvas.current, pointer.current);
        return () => drawing.current.stop();
    }, [page]);
    // In the same frame as the cards that the browser still paints.
    useLayoutEffect(() => drawing.current.show({ transform, width, height }), [page, transform, width, height]);
    return <ViewportPortal><canvas ref={canvas} className="uk-sketch" /></ViewportPortal>;
}

/** From afar its points would be a gray veil, made of thousands of them. */
export function Grid() {
    const near = useViewportStore((view) => view.transform[2] >= 0.25);
    return near && <Background gap={24} size={1.5} />;
}
