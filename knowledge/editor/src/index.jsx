// Same editor, two hosts: an Odoo action and an Obsidian tab.
// `host` gives it a pass to the live service and access to Odoo records. It may
// also say whether this canvas has the focus, and open a note of the vault.
import { createRoot } from "react-dom/client";

import { App } from "./App.jsx";
import { LiveCanvas } from "./live.js";
import { translator } from "./words.js";
import "@xyflow/react/dist/style.css";
import "./styles.css";

export function mount(element, host) {
    const root = createRoot(element);
    const t = translator(host.lang);
    let live;
    let generation = 0;
    const start = () => {
        live?.close();
        live = new LiveCanvas({ ...host, onReset: start });
        root.render(<App key={generation++} live={live} host={host} element={element} t={t} />);
    };
    start();
    return {
        get live() {
            return live;
        },
        unmount() {
            live.close();
            root.unmount();
        },
    };
}
