// The Odoo records that notes link to, for a host that has its own editor: Obsidian.
import { useLayoutEffect } from "react";
import { flushSync } from "react-dom";
import { createRoot } from "react-dom/client";

import { useNoteRecords } from "./noteRecords.jsx";
import { translator } from "./words.js";

/** What is on the screen is asked again after this long. */
const AGAIN = 60000;
const quiet = () => {};

function Records({ live, host, state, t, onHooks }) {
    // Without an answer the links stay links: nobody has to be told.
    const { hooks, drawn } = useNoteRecords(live, host, null, state, host.canWrite, t, quiet);
    useLayoutEffect(() => {
        onHooks(hooks);
    }, [hooks]);
    return drawn;
}

/** One place that asks and draws for all the notes of a window. `record()` is what drawRecord() needs of a host. */
export function linkedRecords(host) {
    const root = createRoot(document.createElement("div"));
    const t = translator(host.lang);
    const live = { left: false, recordListeners: new Set(), getState: () => ({ link: host.isLinked() ? "live" : "offline" }) };
    let hooks;
    let visits = 0;
    const draw = () => root.render(<Records {...{ live, host, t }} state={{ ...live.getState(), visits }} onHooks={(made) => (hooks = made)} />);
    flushSync(draw);
    const look = () => {
        if (document.visibilityState === "visible") {
            visits++;
            draw();
        }
    };
    const timer = setInterval(look, AGAIN);
    window.addEventListener("focus", look);
    return {
        isRecord: hooks.isRecord,
        record: hooks.record,
        close() {
            live.left = true;
            clearInterval(timer);
            window.removeEventListener("focus", look);
            root.unmount();
        },
    };
}
