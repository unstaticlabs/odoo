// Who else is on a canvas or a note, and what a person must know about what they write there.
import { useEffect, useState } from "react";

export function usePeople(live) {
    const [people, setPeople] = useState([]);
    useEffect(() => {
        let frame;
        const update = ({ added = [], updated = [], removed = [] } = {}) => {
            // One's own pointer moves all the time, and is not one of the others.
            if ([...added, ...updated, ...removed].join() === String(live.doc.clientID)) {
                return;
            }
            cancelAnimationFrame(frame);
            frame = requestAnimationFrame(() =>
                setPeople([...live.awareness.getStates()].filter(([id, state]) => id !== live.doc.clientID && state?.user).map(([id, state]) => ({ id, ...state })))
            );
        };
        live.awareness.on("change", update);
        update();
        return () => {
            cancelAnimationFrame(frame);
            live.awareness.off("change", update);
        };
    }, [live]);
    return people;
}

/** What is wrong or waits, in words; nothing when all is well. */
export function useStatus(state, saved, t) {
    // A moment without a word: most devices take a few milliseconds.
    const loose = !state.kept && !state.saved && state.link !== "live";
    const [unkept, setUnkept] = useState(false);
    useEffect(() => {
        const timer = setTimeout(() => setUnkept(loose), loose ? 1000 : 0);
        return () => clearTimeout(timer);
    }, [loose]);
    if (state.problem) {
        return state.problem === "deleted" ? t("This note was deleted. It comes back if you write in it.") : t("The file cannot be read. Your changes are kept, and written once it is repaired.");
    }
    if (loose && unkept) {
        return t("Not sent yet. Keep this tab open: this browser cannot keep your changes.");
    }
    if (state.expired) {
        return t("Your Odoo session has expired. Your changes are kept on this device.");
    }
    return { offline: t("Offline. Your changes are kept on this device and will be sent."), denied: t("You no longer have access to this file.") }[state.link] || "";
}
