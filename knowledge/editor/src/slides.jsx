// Presents a canvas: its zones one after the other, on the whole screen.
import { useReactFlow, useViewportStore } from "@xyflow/react";
import { useEffect, useRef, useState } from "react";

import { readingOrder } from "./arrange.js";
import { Button } from "./nodes.jsx";
import { Icon } from "./icons.jsx";

const NEXT = { ArrowRight: 1, ArrowDown: 1, PageDown: 1, " ": 1, Enter: 1, ArrowLeft: -1, ArrowUp: -1, PageUp: -1 };

export function useSlides(nodes, element) {
    const flow = useReactFlow();
    const [at, setAt] = useState(null);
    const before = useRef(null);
    const page = element.ownerDocument;
    const slides = readingOrder(nodes);
    const [width, height] = [useViewportStore((view) => view.width), useViewportStore((view) => view.height)];
    const slide = at !== null && slides[Math.min(at, slides.length - 1)];
    const show = (index) => setAt(Math.max(0, Math.min(index, slides.length - 1)));
    const start = () => {
        before.current = flow.getViewport();
        show(0);
        // Some browsers have no full screen: the zones still follow each other.
        element.requestFullscreen?.().catch(() => {});
    };
    const stop = () => {
        setAt(null);
        page.fullscreenElement && page.exitFullscreen();
        before.current && flow.setViewport(before.current);
        before.current = null;
    };
    const onKey = (event) => {
        if (event.target.closest?.("button") && ["Enter", " "].includes(event.key)) {
            return; // It presses the button.
        }
        // The others stay with the browser, such as those that print or load the page again.
        if (!event.metaKey && !event.ctrlKey && (event.key === "Escape" || NEXT[event.key])) {
            event.preventDefault();
            event.key === "Escape" ? stop() : show(at + NEXT[event.key]);
        }
    };
    // Again when the window changes, as it does when the full screen opens.
    useEffect(() => {
        // The name of a zone is above it.
        slide && flow.fitBounds(slide, { padding: { top: "64px", bottom: "24px", x: "24px" }, duration: 400 });
    }, [slide?.id, width, height]);
    useEffect(() => {
        // The browser takes Escape for itself to leave the full screen.
        const left = () => page.fullscreenElement || at === null || stop();
        page.addEventListener("fullscreenchange", left);
        return () => page.removeEventListener("fullscreenchange", left);
    }, [at]);
    return { at, slides, show, start, stop, onKey };
}

export function SlideBar({ t, at, slides, show, stop }) {
    return (
        <div className="uk-tools">
            <Button aria-label={t("Previous")} title={t("Previous")} disabled={!at} onClick={() => show(at - 1)}><Icon name="previous" /></Button>
            <Button className="uk-percent" disabled>{at + 1} / {slides.length}</Button>
            <Button aria-label={t("Next")} title={t("Next")} disabled={at >= slides.length - 1} onClick={() => show(at + 1)}><Icon name="next" /></Button>
            <Button aria-label={t("Stop presenting")} title={t("Stop presenting")} onClick={stop}><Icon name="close" /></Button>
        </div>
    );
}
