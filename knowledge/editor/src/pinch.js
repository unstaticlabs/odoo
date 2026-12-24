import { useEffect } from "react";

/** The turn of the wheel that zooms the board by `ratio`. */
export const turnFor = (ratio) => -50 * Math.log2(ratio);

/**
 * Safari tells of two fingers on a trackpad with events of its own, and zooms the whole page.
 * The board gets what the other browsers tell: a wheel, with Ctrl.
 */
export function usePinch(element, touch) {
    useEffect(() => {
        // On a touch screen, the board follows the fingers itself.
        if (touch) {
            return;
        }
        let last = 1;
        const follow = (event) => {
            event.preventDefault();
            const { target, scale, clientX, clientY } = event;
            if (event.type === "gesturechange") {
                target.dispatchEvent(new WheelEvent("wheel", { deltaY: turnFor(scale / last), ctrlKey: true, clientX, clientY, bubbles: true, cancelable: true }));
            }
            last = scale;
        };
        const kinds = ["gesturestart", "gesturechange", "gestureend"];
        kinds.forEach((kind) => element.addEventListener(kind, follow));
        return () => kinds.forEach((kind) => element.removeEventListener(kind, follow));
    }, [element]);
}
