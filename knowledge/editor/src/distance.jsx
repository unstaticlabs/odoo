// A board holds hundreds of cards, and all of them stay on the page: one that comes
// back shows at once. The browser only draws those around the screen.
import { Background, ViewportPortal, useViewportStore } from "@xyflow/react";
import { useLayoutEffect, useMemo, useRef } from "react";

import { MANY, areaOf, awayFrom, meets } from "./area.js";
import { unreadable } from "./fit.js";
import { AFAR, FEW, sketch } from "./sketch.js";

/** Says on the canvas which texts are too far to read and which cards are too far to draw. No card renders again. */
export function Distance({ element, items }) {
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
    return crowded && <Sketch element={element} all={items.filter((item) => item.selected).length > FEW} />;
}

/** One drawing for all the cards of a crowded screen. */
function Sketch({ element, all }) {
    const canvas = useRef();
    const drawing = useRef();
    const [transform, width, height] = [useViewportStore((view) => view.transform), useViewportStore((view) => view.width), useViewportStore((view) => view.height)];
    useLayoutEffect(() => {
        const root = element.querySelector(".uk-canvas");
        root.dataset.sketched = all ? "all" : "";
        return () => delete root.dataset.sketched;
    }, [all]);
    useLayoutEffect(() => {
        drawing.current = sketch(element.querySelector(".uk-canvas"), canvas.current);
        return () => drawing.current.stop();
    }, []);
    // In the same frame as the cards that the browser still paints.
    useLayoutEffect(() => drawing.current.show({ transform, width, height }), [transform, width, height]);
    return <ViewportPortal><canvas ref={canvas} className="uk-sketch" /></ViewportPortal>;
}

/** From afar its points would be a gray veil, made of thousands of them. */
export function Grid() {
    const near = useViewportStore((view) => view.transform[2] >= 0.25);
    return near && <Background gap={24} size={1.5} />;
}
