// Same editor, two hosts: an Odoo action and an Obsidian tab.
// `host` gives it a pass to the live service and access to Odoo records. It may
// also say whether this canvas has the focus, and open a note of the vault.
import { createRoot } from "react-dom/client";

import { App } from "./App.jsx";
import { MapView } from "./Map.jsx";
import { LiveCanvas, seed } from "./live.js";
import { outbox } from "./outbox.js";
import { translator } from "./words.js";
import "@xyflow/react/dist/style.css";
import "./styles.css";

export { waiting } from "./keep.js";
export { seed };

const boxes = {};
/** What this person chose on the cards of tasks: one queue for all that this page shows. */
export const choices = (host) => (boxes[host.key] ??= outbox(host));

/** One canvas, also across a new history on the server: nothing waiting is lost. */
function follow(host, show) {
    let live;
    let left = false;
    const start = (carried) => {
        const before = live;
        live = new LiveCanvas({ ...host, onReset: start }, carried);
        before?.end();
        left ? live.close() : show(live);
    };
    start();
    return {
        get live() {
            return live;
        },
        leave() {
            left = true;
            live.close();
        },
    };
}

export function mount(element, host) {
    const root = createRoot(element);
    const t = translator(host.lang);
    let generation = 0;
    const canvas = follow(host, (live) => root.render(<App key={generation++} live={live} host={host} element={element} t={t} />));
    return {
        get live() {
            return canvas.live;
        },
        unmount() {
            canvas.leave();
            root.unmount();
        },
    };
}

/** Send what an earlier visit left on this device, without showing the canvas. */
export const flush = (host) => follow(host, () => {}).leave();

/** The "Canvas" view of projects and tasks: see Map.jsx. */
export function mountMap(element, host) {
    const root = createRoot(element);
    const handle = {};
    root.render(<MapView host={host} element={element} t={translator(host.lang)} handle={handle} />);
    return { refresh: () => handle.refresh?.(), unmount: () => root.unmount() };
}
