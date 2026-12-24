// The picture of a card, never larger than its room on the screen: a board holds
// hundreds, and at full size the browser spends seconds on them at every zoom.
import { useViewportStore } from "@xyflow/react";
import { useEffect, useRef, useState } from "react";

/** The longest side of the smaller versions, which the live service makes. */
export const SIZES = [256, 1024];
/** The picture as it is in its file. */
export const WHOLE = 0;

/** The smallest version that looks sharp on so many pixels; a little less does not show. */
export const sizeFor = (pixels) => SIZES.find((size) => pixels <= size * 1.25) ?? WHOLE;

/** Whether a card is on the screen, or half a screen away. */
export const isNear = ({ x, y, width, height }, { transform: [left, top, zoom], width: wide, height: high }) => {
    const [from, to] = [x * zoom + left, y * zoom + top];
    return from < wide * 1.5 && from + width * zoom > -wide / 2 && to < high * 1.5 && to + height * zoom > -high / 2;
};

let asking = 0;
const waiting = [];
/** A browser refuses more than about a thousand requests at once. */
export async function inTurn(ask) {
    while (asking >= 64) {
        await new Promise((go) => waiting.push(go));
    }
    asking++;
    try {
        return await ask();
    } finally {
        asking--;
        waiting.shift()?.();
    }
}

const NONE = { source: null };

/** One version of a picture: its address, false when there is none, null until it is known. */
function useVersion(live, file, version, size, wait = 0) {
    const [found, setFound] = useState(NONE);
    useEffect(() => {
        if (size === undefined) {
            setFound(NONE);
            return;
        }
        let url;
        let gone = false;
        let timer;
        const load = async () => {
            clearTimeout(timer);
            // Its turn may come after its card has gone, or wants another size.
            const blob = url ? null : await inTurn(() => (gone ? null : live.image(file, version, size)));
            if (gone || url) {
                return;
            }
            if (!blob) {
                setFound({ file, size, source: blob === null ? false : null });
                timer = blob === null ? undefined : setTimeout(load, 10000);
                return;
            }
            url = URL.createObjectURL(blob);
            // Shown once the browser has it ready: no frame without a picture.
            const image = new Image();
            image.src = url;
            await image.decode().catch(() => {});
            gone || setFound({ file, size, source: url });
        };
        // Added offline by someone, it arrives after its card.
        const arrived = (path = file) => path === file && load();
        live.imageListeners.add(arrived);
        timer = setTimeout(load, wait);
        return () => {
            gone = true;
            clearTimeout(timer);
            live.imageListeners.delete(arrived);
            // The one on the screen stays there until the next one is ready.
            url && setTimeout(() => URL.revokeObjectURL(url), 1000);
        };
    }, [file, version, size]);
    // In another version of the canvas it is most often the same picture; another file is another one.
    return found.file === file ? found : NONE;
}

/** The addresses to show for a card: a small version, always there, and a sharper one when there is room for it. */
export function usePicture({ live, version, picture }, file, card) {
    const longest = Math.max(card.width, card.height);
    const size = useViewportStore((view) => {
        const wanted = sizeFor(longest * (picture ? picture.scale : view.transform[2] * window.devicePixelRatio));
        // One that is far from the screen keeps what it has, and asks for nothing.
        return wanted === SIZES[0] || picture || isNear(card, view) ? wanted : undefined;
    });
    const last = useRef(SIZES[0]);
    last.current = size ?? last.current;
    const larger = last.current === SIZES[0] ? undefined : last.current;
    const small = useVersion(live, file, version, SIZES[0]);
    // While the zoom changes, nothing larger is asked for.
    const sharp = useVersion(live, file, version, small.source === false ? undefined : larger, picture ? 0 : 150);
    return {
        small: small.source,
        sharp: larger !== undefined && sharp.source,
        busy: small.source === null || Boolean(picture && small.source && larger !== undefined && sharp.size !== larger),
    };
}
