import { useEffect, useRef, useState } from "react";

import { draft, openTitle } from "./keep.js";
import { recordKey } from "./model.js";
import { Button } from "./nodes.jsx";

/** To choose a record of Odoo, or make a task. */
export function TaskPicker({ host, t, fail, onPick, onClose }) {
    const [query, setQuery] = useState("");
    const title = useRef(null);
    const typed = useRef("");
    const type = (text) => {
        setQuery(text);
        typed.current = text;
        title.current && draft.set(title.current.key, text);
    };
    useEffect(() => {
        let gone = false;
        openTitle(host.key, () => typed.current).then((mine) => {
            typed.current && draft.set(mine.key, typed.current);
            if (gone) {
                return mine.letGo();
            }
            title.current = mine;
            typed.current || setQuery(mine.text);
        });
        return () => {
            gone = true;
            title.current?.letGo();
        };
    }, [host.key]);
    const [found, setFound] = useState([]);
    const [busy, setBusy] = useState(false);
    useEffect(() => {
        let stale = false;
        const timer = setTimeout(async () => {
            try {
                const answer = await host.searchRecords(query.trim());
                stale || setFound(answer);
            } catch (error) {
                stale || fail(error);
            }
        }, 180);
        return () => {
            stale = true;
            clearTimeout(timer);
        };
    }, [query]);
    /** What was typed led to this task: the next search starts empty. */
    const pick = (record) => {
        typed.current = "";
        title.current && draft.set(title.current.key, "");
        onPick(record);
    };
    const create = async () => {
        if (busy || !query.trim()) {
            return;
        }
        setBusy(true);
        try {
            pick(await host.createRecord({ title: query.trim() }));
        } catch (error) {
            setBusy(false);
            fail(error);
        }
    };
    return (
        <div className="uk-picker" onKeyDown={(event) => event.key === "Escape" && onClose()}>
            <input autoFocus value={query} placeholder={t("Search Odoo or type a new task")} aria-label={t("Search Odoo or type a new task")} onChange={(event) => type(event.target.value)} />
            <div className="uk-picker-list">
                {found.map((record) => (
                    <Button key={recordKey(record)} onClick={() => pick(record)}>
                        <span>{record.name}</span>
                        <small>{record.stage?.name || record.hint}</small>
                    </Button>
                ))}
                {!found.length && <p>{t("Nothing found")}</p>}
            </div>
            {query.trim() && <Button className="uk-create" disabled={busy} onClick={create}>＋ {t("Create the task “%s”", query.trim())}</Button>}
        </div>
    );
}
