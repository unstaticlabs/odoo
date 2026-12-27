// Same editors, two hosts: Odoo and Obsidian.
// `host` gives it a pass to the live service and access to Odoo records. It may
// also say whether this canvas has the focus, and open a note of the vault.
import { createRoot } from "react-dom/client";

import { App } from "./App.jsx";
import { MapView } from "./Map.jsx";
import { device } from "./keep.js";
import { LiveCanvas } from "./live.js";
import { LiveNote } from "./note.js";
import { goTo } from "./note/editor.js";
import { outbox } from "./outbox.js";
import { LivePlan, hostOf } from "./plan.js";
import { NotePage } from "./page.jsx";
import { translator } from "./words.js";
import "@xyflow/react/dist/style.css";
import "./styles.css";
import "./page.css";

export { waiting } from "./keep.js";

const boxes = {};
/** What this person chose on the cards of tasks: one queue for all that this page shows. */
export const choices = (host) => (boxes[host.key] ??= outbox(host));

/** One file, also across a new history on the server: nothing waiting is lost. */
function follow(Kind, host, show) {
    let live;
    let left = false;
    const start = (carried) => {
        const before = live;
        live = new Kind({ ...host, onReset: start }, carried);
        // Shown before the last one ends: what it says stays on the screen meanwhile.
        left ? live.close() : show(live, before);
        before?.end();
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
    const canvas = follow(LiveCanvas, host, (live) => root.render(<App key={generation++} live={live} host={host} element={element} t={t} />));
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

/** The page of a note. `host.text` is what Odoo knows of it: it shows until the live service answers. */
export function mountNote(element, host) {
    const root = createRoot(element);
    const t = translator(host.lang);
    let said = host.text;
    // Its editor, once the live service has given the text, and the heading to show then.
    const page = { editor: null, heading: null };
    const note = follow(LiveNote, host, (live, before) => {
        said = before?.state.ready ? before.text.toString() : said;
        root.render(<NotePage live={live} before={said} host={host} page={page} t={t} />);
    });
    return {
        get live() {
            return note.live;
        },
        goTo(heading) {
            page.heading = page.editor && goTo(page.editor.view, heading) ? null : heading;
        },
        unmount() {
            note.leave();
            root.unmount();
        },
    };
}

/** Send what an earlier visit left on this device, without showing the file. */
export async function flush(host) {
    const { changes, images } = await device.read(host.key);
    const isNote = [...changes, ...images].some(({ kind }) => kind === "note");
    follow(isNote ? LiveNote : LiveCanvas, host, () => {}).leave();
}

/** The "Canvas" view of one project: its canvases, open side by side, and its tasks. See plan.js. */
export function mountPlan(element, host) {
    const root = createRoot(element);
    const t = translator(host.lang);
    const live = new LivePlan(host, t);
    // Made, renamed or gone since. Without an answer, the next time.
    const readBoards = () => host.readBoards().then((boards) => live.setBoards(boards), () => {});
    const changed = (refs) => refs.some(([model]) => model === "project.project") && readBoards();
    const back = () => document.visibilityState === "visible" && readBoards();
    live.recordListeners.add(changed);
    document.addEventListener("visibilitychange", back);
    const createBoard = host.createBoard && (async () => {
        const id = await host.createBoard();
        await readBoards();
        return `board-${id}`;
    });
    const renameBoard = host.renameBoard && (async (id, name) => {
        await host.renameBoard(id, name);
        await readBoards();
    });
    root.render(<App live={live} host={{ ...hostOf(live, host), createBoard, renameBoard }} element={element} t={t} />);
    return {
        live,
        refresh: () => live.tasks.refresh(),
        unmount() {
            document.removeEventListener("visibilitychange", back);
            live.close();
            root.unmount();
        },
    };
}

/** The "Canvas" view of projects and tasks: see Map.jsx. */
export function mountMap(element, host) {
    const root = createRoot(element);
    const handle = {};
    root.render(<MapView host={host} element={element} t={translator(host.lang)} handle={handle} />);
    return { refresh: () => handle.refresh?.(), unmount: () => root.unmount() };
}
