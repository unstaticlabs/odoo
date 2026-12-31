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

/**
 * Asks for one version of a picture and gives it to `show`: `source` is its address, false when the file does
 * not exist, null until it arrives. `shown()` is what the card has now. Returns what stops it.
 */
export function follow(live, { file, version, size, wait = 0 }, shown, show) {
    let gone = false;
    let ready = false;
    let timer;
    const load = async () => {
        clearTimeout(timer);
        // Its turn may come after its card has gone, or wants another size.
        const blob = await inTurn(() => (gone || ready ? undefined : live.image(file, version, size)));
        if (gone || ready) {
            return;
        }
        if (!blob) {
            // Without an answer the card keeps what it shows, and asks again.
            const now = shown();
            const kept = blob === undefined && now.file === file && now.version === version ? now : NONE;
            show({ ...kept, file, version, ...(blob === null ? { size, source: false } : { failed: size }) });
            timer = blob === null ? undefined : setTimeout(load, 10000);
            return;
        }
        ready = true;
        const source = URL.createObjectURL(blob);
        // Shown once the browser has it ready: no frame without a picture.
        const image = new Image();
        image.src = source;
        await image.decode().catch(() => {});
        gone ? URL.revokeObjectURL(source) : show({ file, version, size, source });
    };
    // Added offline by someone, it arrives after its card.
    const arrived = (path = file) => path === file && load();
    live.imageListeners.add(arrived);
    timer = setTimeout(load, wait);
    return () => {
        gone = true;
        clearTimeout(timer);
        live.imageListeners.delete(arrived);
    };
}

/** What a card shows of one version of its picture. */
function useVersion(live, file, version, size, wait) {
    const [found, setFound] = useState(NONE);
    const last = useRef(NONE);
    const show = (next) => {
        const { source } = last.current;
        last.current = next;
        setFound(next);
        // An address stays good while a card shows it: a copy as PNG reads it again.
        source && source !== next.source && setTimeout(() => URL.revokeObjectURL(source), 1000);
    };
    useEffect(() => (size === undefined ? show(NONE) : follow(live, { file, version, size, wait }, () => last.current, show)), [file, version, size]);
    useEffect(() => () => show(NONE), []);
    // In another version of the canvas it is most often the same picture; another file is another one.
    return found.file === file ? found : NONE;
}

/** The addresses to show for a card: a small version, always there, and a sharper one when there is room for it. */
export function usePicture({ live, version, picture }, file, card) {
    const longest = Math.max(card.width, card.height);
    // The picture that is being made holds this card.
    const copied = picture?.nodes.has(card.id);
    const size = useViewportStore((view) => {
        const wanted = sizeFor(longest * (copied ? picture.scale : view.transform[2] * window.devicePixelRatio));
        // One that is far from the screen keeps what it has, and asks for nothing.
        return wanted === SIZES[0] || copied || isNear(card, view) ? wanted : undefined;
    });
    const last = useRef(SIZES[0]);
    last.current = size ?? last.current;
    const larger = last.current === SIZES[0] ? undefined : last.current;
    const small = useVersion(live, file, version, SIZES[0]);
    // While the zoom changes, nothing larger is asked for.
    const sharp = useVersion(live, file, version, small.source === false ? undefined : larger, copied ? 0 : 150);
    const late = copied && small.source && larger !== undefined && sharp.size !== larger;
    return {
        small: small.source,
        sharp: larger !== undefined && sharp.source,
        busy: small.source === null || Boolean(late),
        failed: small.source === null ? small.failed !== undefined : Boolean(late && sharp.failed === larger),
    };
}
