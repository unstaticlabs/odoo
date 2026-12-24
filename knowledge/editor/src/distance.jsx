// A board holds hundreds of cards, and all of them stay on the page: one that comes
// back shows at once. The browser only draws those around the screen.
import { useViewportStore } from "@xyflow/react";
import { useLayoutEffect, useMemo, useRef } from "react";

import { areaOf, meets } from "./area.js";
import { unreadable } from "./fit.js";

/** Says on the canvas which texts are too far to read and which cards are too far to draw. No card renders again. */
export function Distance({ element, items }) {
    const steps = useViewportStore((view) => unreadable(view.transform[2]));
    const last = useRef();
    const area = useViewportStore((view) => (last.current = areaOf(view, last.current)));
    const cards = useMemo(() => new Map(items.map((item) => [item.id, item])), [items]);
    useLayoutEffect(() => {
        const canvas = element.querySelector(".uk-canvas");
        canvas.dataset.far = steps;
        return () => delete canvas.dataset.far;
    }, [steps]);
    useLayoutEffect(() => {
        for (const card of element.querySelectorAll(".react-flow__node")) {
            const item = cards.get(card.dataset.id);
            card.toggleAttribute("data-away", Boolean(item) && !meets(item, area));
        }
    }, [area, cards]);
    useLayoutEffect(() => () => element.querySelectorAll("[data-away]").forEach((card) => card.removeAttribute("data-away")), []);
    return null;
}
