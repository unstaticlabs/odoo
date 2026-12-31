// How large a text can be in its card: the largest size that shows all of it,
// as on Miro and FigJam.
import { useEffect, useLayoutEffect, useRef } from "react";

const SIZES = [6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 18, 20, 22, 24, 27, 30, 34, 38, 43, 48, 54, 60, 68, 76, 86, 96, 110, 128, 150, 175, 200];
// A text only grows past this size with its words whole; below, a long address may break.
const WHOLE = 14;

// A text too small to read is drawn as lines: letters cost the most when the view moves.
const STEPS = [14, 20, 30, 43, 60, 86, 128, 200];
const READABLE = 3;
/** The step of a text of this size, for the style of what is too far to read. */
export const stepOf = (size) => STEPS.find((most) => size <= most);
export const readable = (step, zoom) => step * zoom >= READABLE;
/** The steps that nobody can read at this zoom. */
export const unreadable = (zoom) => STEPS.filter((step) => !readable(step, zoom)).join(" ");

const show = (box, size) => {
    box.style.fontSize = `${size}px`;
    box.dataset.step = stepOf(size);
    box.classList.toggle("is-whole", size > WHOLE);
};

/** Every card is written, then every card is read: the page is laid out once per round. */
export function fitAll(boxes) {
    const jobs = boxes.map((box) => {
        const [least, most] = (box.dataset.sizes || "6 200").split(" ").map(Number);
        return { box, low: SIZES.indexOf(least), high: SIZES.indexOf(most) };
    });
    boxes.forEach((box) => box.classList.add("is-fitting"));
    for (let open = jobs; (open = open.filter((job) => job.low < job.high)).length; ) {
        for (const job of open) {
            job.middle = (job.low + job.high + 1) >> 1;
            show(job.box, SIZES[job.middle]);
        }
        for (const job of open) {
            const fits = job.box.scrollHeight <= job.box.clientHeight && job.box.scrollWidth <= job.box.clientWidth;
            fits ? (job.low = job.middle) : (job.high = job.middle - 1);
        }
    }
    for (const { box, low } of jobs) {
        show(box, SIZES[low]);
        box.classList.remove("is-fitting");
    }
}

// Called before the page is painted, first for a new card, then when its size changes.
let resized;
const changed = new Set();

/** Keeps the text of `field` as large as its card allows; `content` is what it shows. */
export function useFit(field, content) {
    const shown = useRef(content);
    useEffect(() => {
        const box = field.current;
        if (!box || !content) {
            return;
        }
        resized ??= new ResizeObserver((entries) => fitAll(entries.map((entry) => entry.target)));
        resized.observe(box);
        return () => {
            resized.unobserve(box);
            box.style.fontSize = "";
        };
    }, [Boolean(content)]);
    useLayoutEffect(() => {
        if (!content || shown.current === content) {
            return;
        }
        shown.current = content;
        changed.size || queueMicrotask(() => {
            const boxes = [...changed].filter((box) => box.isConnected);
            changed.clear();
            fitAll(boxes);
        });
        changed.add(field.current);
    }, [content]);
}
