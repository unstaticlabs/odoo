// What Odoo says of the records on a canvas, asked again when something changed.
import { useCallback, useEffect, useRef, useState } from "react";

import { RECORD, isRecord, recordKey } from "./model.js";

/** The records on these cards, once each. */
export function refsOf(nodes) {
    const found = new Map(nodes.filter(isRecord).map((node) => [recordKey(node[RECORD]), node[RECORD]]));
    return [...found.keys()].sort().map((key) => found.get(key));
}

/** `complete` when `refs` is all that this canvas shows now: Odoo keeps that list, and one more is asked at once. */
export function useRecords(live, host, refs, { link, visits }, complete, fail) {
    const [records, setRecords] = useState({});
    // Answers may come back in another order: one asked earlier never replaces
    // what a later one said.
    const asked = useRef(0);
    const shown = useRef(new Map());
    const keep = useCallback((answer, turn = ++asked.current) => {
        const fresh = answer.map((record) => [recordKey(record), record]).filter(([key]) => !(shown.current.get(key) > turn));
        fresh.forEach(([key]) => shown.current.set(key, turn));
        // An answer to a choice does not say how the file names the record.
        setRecords((current) => ({ ...current, ...Object.fromEntries(fresh.map(([key, record]) => [key, { label: current[key]?.label, ...record }])) }));
    }, []);
    const signature = complete && refs.map(recordKey).join(" ");
    const latest = useRef(refs);
    latest.current = refs;
    const again = useRef();
    const load = useCallback(
        async (wanted, complete = false, quiet = false) => {
            if (!wanted.length && !complete) {
                return;
            }
            const turn = ++asked.current;
            try {
                keep(await host.readRecords(wanted, complete), turn);
            } catch (error) {
                // Nobody asked for this one, and the status already says to sign in.
                error.expired || quiet || fail(error);
                clearTimeout(again.current);
                if (!error.expired && !live.left && live.getState().link === "live") {
                    again.current = setTimeout(() => load(latest.current, complete, true), 15000);
                }
            }
        },
        [live, host]
    );
    // Also after each connection: what changed before it was not said here.
    const online = link === "live";
    useEffect(() => {
        online && load(latest.current, complete);
        return () => clearTimeout(again.current);
    }, [signature, online, visits, complete]);
    useEffect(() => {
        const changed = (pairs) => {
            const keys = new Set(pairs.map(([model, id]) => `${model},${id}`));
            load(latest.current.filter((ref) => keys.has(recordKey(ref))));
        };
        const back = () => document.visibilityState === "visible" && load(latest.current);
        live.recordListeners.add(changed);
        document.addEventListener("visibilitychange", back);
        return () => {
            live.recordListeners.delete(changed);
            document.removeEventListener("visibilitychange", back);
        };
    }, [live, load]);
    return { records, keep, reload: load, nextTurn: useCallback(() => ++asked.current, []) };
}
