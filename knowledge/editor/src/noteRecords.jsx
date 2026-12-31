// The Odoo records of a note. The file holds an ordinary link; the page shows what Odoo says of it now.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { TaskFields } from "./bars.jsx";
import { useEdits } from "./edits.js";
import { recordKey } from "./model.js";
import { Standing, TaskBody } from "./nodes.jsx";
import { TaskPicker } from "./picker.jsx";
import { useRecords } from "./records.js";

const PATHS = /^\/(?:odoo\/(?:[^?#]*\/)?\d+\/?(?:[?#]|$)|(?:web|mail\/view)\b.*[?&#](?:res_id|id)=\d+)/;
/** Whether an address leads to a record of this Odoo, as far as its text says. */
export const leadsToRecord = (sites, url) => sites.some((site) => url.startsWith(`${site}/`) && PATHS.test(url.slice(site.length)));

/** In a sentence: its name, and where it stands. Not a <button>, which never goes on the next line as text does. */
export function Inline({ record, t, onOpen }) {
    const onKeyDown = (event) => ["Enter", " "].includes(event.key) && (event.preventDefault(), onOpen());
    return (
        <span className="uk-chip" role="button" tabIndex={0} title={record.kind || t("Open")} onClick={onOpen} onKeyDown={onKeyDown}>
            <span className="uk-link">{record.name}</span>
            <Standing record={record} gap=" " />
        </span>
    );
}

/** Alone on its line: what its card on a canvas shows, and for a task what one can change there. */
function Whole({ record, t, onOpen, doing }) {
    return (
        <div className={`uk-live ${record.closed ? "is-closed" : ""}`}>
            <TaskBody {...{ record, t, onOpen }} />
            {record.fields?.length > 0 && (
                <dl className="uk-fields">
                    {record.fields.map(({ label, value }) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
                </dl>
            )}
            {doing && record.users && <div className="uk-live-edits"><TaskFields {...{ t, doing }} tasks={[record]} /></div>}
        </div>
    );
}

/** `spot` is a link of the text: { element, url, inline, name }. */
function Spot({ spot: { url, inline, name }, record, known, t, open, doing }) {
    if (known && !record) {
        // It has the address of a record, and leads somewhere else.
        return <a className="un-link" href={url} target="_blank" rel="noopener noreferrer">{name || url}</a>;
    }
    if (!record || record.hidden) {
        const Room = inline ? "span" : "div";
        return (
            <Room className={inline ? "uk-chip" : "uk-live"} title={record ? t("Not available to you") : undefined}>
                {record ? <span className="uk-quiet">{name || url}</span> : <a className="un-link" href={url} target="_blank" rel="noopener noreferrer">{name || url}</a>}
            </Room>
        );
    }
    const Shown = inline ? Inline : Whole;
    return <Shown {...{ record, t, doing }} onOpen={() => open(record)} />;
}

/** The hooks of the editor for records, and what the page draws for them. */
export function useNoteRecords(live, host, page, state, canWrite, t, fail) {
    const [spots, setSpots] = useState([]);
    // The record each address leads to; null when there is none.
    const [refs, setRefs] = useState({});
    const [picking, setPicking] = useState(null);
    const shown = useMemo(() => [...new Map(spots.map(({ url }) => refs[url]).filter(Boolean).map((ref) => [recordKey(ref), ref])).values()], [spots, refs]);
    const known = useRecords(live, host, shown, state, false, fail);
    const { records, edits } = useEdits(host, t, known);
    const online = state.link === "live";
    const unknown = [...new Set(spots.map(({ url }) => url))].filter((url) => !(url in refs)).sort().join("\n");
    useEffect(() => {
        if (!unknown || !online) {
            return;
        }
        const urls = unknown.split("\n");
        const turn = known.nextTurn();
        let timer;
        let left = false;
        const ask = async () => {
            try {
                const found = await host.readLinks(urls);
                known.keep(found.filter(Boolean), turn);
                setRefs((now) => ({ ...now, ...Object.fromEntries(urls.map((url, at) => [url, found[at] && { model: found[at].model, id: found[at].id }])) }));
            } catch {
                // The links of the text show meanwhile.
                timer = left ? undefined : setTimeout(ask, 15000);
            }
        };
        ask();
        return () => {
            left = true;
            clearTimeout(timer);
        };
    }, [unknown, online, state.visits]);
    const open = useCallback(async (record) => {
        await host.openRecord(record);
        known.reload([record]);
    }, [host]);
    const latest = useRef();
    latest.current = picking;
    const hooks = useMemo(() => ({
        isRecord: (url) => leadsToRecord(host.sites, url),
        record: (element, url, { inline, name }) => {
            const spot = { id: `r${Math.random()}`, element, url, inline, name };
            setSpots((now) => [...now, spot]);
            return () => setSpots((now) => now.filter((one) => one !== spot));
        },
        // The file goes to everyone and to Git: it has the name that all its readers may know.
        nameOf: async (url) => (await host.readLinks([url]))[0]?.label || null,
        pickRecord: () => new Promise((resolve) => {
            latest.current?.resolve(null);
            const { view } = page.editor;
            const [caret, sheet] = [view.coordsAtPos(view.state.selection.main.head), view.dom.closest(".uk-sheet").getBoundingClientRect()];
            setPicking({ resolve, top: caret.bottom - sheet.top + 4, left: Math.max(0, Math.min(caret.left - sheet.left, sheet.width - 360)) });
        }),
    }), [host]);
    const pick = (record) => {
        picking.resolve(record && { name: record.label, url: record.url });
        setPicking(null);
    };
    const doing = canWrite && { edits, findPeople: (query) => host.searchPeople(query).catch((error) => (fail(error), [])) };
    const drawn = spots.map((spot) => createPortal(
        <Spot {...{ spot, t, open, doing }} known={spot.url in refs} record={refs[spot.url] && (records[recordKey(refs[spot.url])] || { hidden: true })} />,
        spot.element, spot.id
    ));
    return { hooks, drawn, picker: picking && <div className="uk-asking" style={{ top: picking.top, left: picking.left }}><TaskPicker {...{ host, t, fail }} onPick={pick} onClose={() => pick(null)} /></div> };
}
