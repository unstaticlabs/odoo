// One note on the page: its name, who is here, what it says, and what leads to it.
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import * as Y from "yjs";

import { Menu } from "./bars.jsx";
import { History, PastBar } from "./history.jsx";
import { Icon } from "./icons.jsx";
import { draft } from "./keep.js";
import { whyRefused } from "./model.js";
import { Button } from "./nodes.jsx";
import { goTo, noteEditor } from "./note/editor.js";
import { useNoteRecords } from "./noteRecords.jsx";
import { usePeople, useStatus } from "./people.js";

/** The text, in the editor. It lives as long as `text`. */
function Text({ text, live, hooks, canWrite, t, onEditor }) {
    const box = useRef();
    const editor = useRef();
    useEffect(() => {
        const { awareness, undo } = live || {};
        editor.current = noteEditor({ parent: box.current, text, awareness, undo, canWrite, host: hooks, t });
        onEditor?.(editor.current);
        return () => editor.current.destroy();
    }, [text]);
    useEffect(() => editor.current.setCanWrite(canWrite), [canWrite, text]);
    return <div className="uk-text" ref={box} />;
}

/** What only shows: an earlier version, or what Odoo knew before the live service answers. */
function Still({ value, hooks, t }) {
    const text = useMemo(() => {
        const made = new Y.Doc().getText("text");
        made.insert(0, value);
        return made;
    }, [value]);
    return <Text {...{ text, hooks, t }} canWrite={false} />;
}

/** The name of the note, which is the one of its file. What is typed stays on this device until Odoo has it. */
function Name({ host, canWrite, visits, t, onDone }) {
    const { name } = host;
    const [typed, setTyped] = useState(null);
    const [error, setError] = useState("");
    const field = useRef();
    const sending = useRef(false);
    const key = `${host.key}/name`;
    // Typed on an earlier visit, or while Odoo did not answer: it goes with the next connection.
    const waits = useRef(false);
    const [found, setFound] = useState(false);
    useEffect(() => {
        draft.get(key).then((kept) => {
            if (kept) {
                waits.current = true;
                setTyped((now) => now ?? kept);
                setFound(true);
            }
        });
        host.isNew && canWrite && field.current.select();
    }, []);
    const type = (value) => {
        setTyped(value);
        setError("");
        draft.set(key, value);
    };
    const send = async () => {
        const wanted = typed?.trim();
        if (sending.current || typed === null) {
            return;
        }
        if (!wanted || wanted === name) {
            type(null);
            return;
        }
        sending.current = true;
        try {
            await host.rename(wanted);
            // Typed again meanwhile: that one goes with the next Enter.
            setTyped((now) => (now === typed ? null : now));
            draft.change(key, (kept) => (kept === typed ? "" : kept)).catch(() => {});
        } catch (reason) {
            waits.current = !reason.refused;
            setError(reason.refused ? reason.message : t("Odoo does not answer. This name is kept on this device and will be sent."));
        }
        sending.current = false;
    };
    useEffect(() => {
        if (waits.current && canWrite) {
            waits.current = false;
            setError("");
            send();
        }
    }, [found, canWrite, visits]);
    const onKeyDown = (event) => {
        if (event.key === "Enter" || (event.key === "ArrowDown" && !event.shiftKey)) {
            event.preventDefault();
            send();
            onDone();
        } else if (event.key === "Escape") {
            type(null);
        }
    };
    return (
        <div className="uk-name">
            <textarea
                ref={field} rows={1} aria-label={t("Name")} value={typed ?? name} readOnly={!canWrite} aria-invalid={Boolean(error)}
                onChange={(event) => type(event.target.value.replace(/\s*\n\s*/g, " "))} onBlur={send} onKeyDown={onKeyDown}
            />
            {error && <p role="alert">{error}</p>}
        </div>
    );
}

/** Where the note goes in the folders of its project. */
function Places({ host, t, onClose }) {
    const [query, setQuery] = useState("");
    const [places, setPlaces] = useState([]);
    const [error, setError] = useState("");
    useEffect(() => {
        host.places().then(setPlaces, (reason) => setError(reason.message));
    }, []);
    const wanted = query.trim().replace(/^\/+|\/+$/g, "");
    const found = places.filter((place) => place.toLowerCase().includes(wanted.toLowerCase()));
    const move = (place) => host.move(place).then(onClose, (reason) => setError(reason.message));
    return (
        <div className="uk-picker uk-comments" onKeyDown={(event) => event.key === "Escape" && (event.preventDefault(), onClose())}>
            <input autoFocus value={query} placeholder={t("Folder")} aria-label={t("Folder")} onChange={(event) => (setQuery(event.target.value), setError(""))} onKeyDown={(event) => event.key === "Enter" && wanted && move(wanted)} />
            {error && <p role="alert">{error}</p>}
            <div className="uk-picker-list">
                {!wanted && <Button aria-pressed={!host.place} onClick={() => move("")}>{host.project}</Button>}
                {found.map((place) => <Button key={place} aria-pressed={place === host.place} onClick={() => move(place)}>{place}</Button>)}
                {wanted && !places.includes(wanted) && <Button className="uk-create" onClick={() => move(wanted)}>{t("Create the folder “%s”", wanted)}</Button>}
            </div>
        </div>
    );
}

/** The notes and canvases with a link to this one. */
function Mentions({ host, visits, t }) {
    const [mentions, setMentions] = useState([]);
    useEffect(() => {
        let stale = false;
        host.readMentions().then((found) => stale || setMentions(found), () => {});
        return () => {
            stale = true;
        };
    }, [visits]);
    return mentions.length > 0 && (
        <aside className="uk-mentions">
            <h2>{t("Mentioned in")}</h2>
            {mentions.map((file) => (
                <Button key={file.id} onClick={(event) => host.openFile(file, { newTab: event.metaKey || event.ctrlKey })}>
                    <span className="uk-link">{file.name}</span>
                    <span>{file.excerpt}</span>
                </Button>
            ))}
        </aside>
    );
}

/** A cut of a moment is not worth a word: what is written is kept meanwhile. */
function useLate(status) {
    const [shown, setShown] = useState("");
    useEffect(() => {
        const timer = setTimeout(() => setShown(status), status ? 1500 : 0);
        return () => clearTimeout(timer);
    }, [status]);
    return status && shown;
}

/** `before` is what the note said the last time this page had it. */
export function NotePage({ live, before, host, page, t }) {
    const state = useSyncExternalStore(live.subscribe, live.getState);
    const people = usePeople(live);
    // An earlier version on the screen: { id, when, text }. It only shows.
    const [past, setPast] = useState(null);
    // What is open under the menu: "history" or "places".
    const [listing, setListing] = useState(null);
    const fail = (error) => host.notify(error.message);
    const inOdoo = useNoteRecords(live, host, page, state, state.canWrite && !past, t, fail);
    const hooks = useMemo(() => ({
        ...host.links,
        ...inOdoo.hooks,
        resolve: async (names) => {
            const found = await host.resolve(names);
            return Object.fromEntries(names.map((name, at) => [name, found[at] || null]));
        },
        shows: host.key,
        image: (path) => live.image(path),
        onImages: (arrived) => {
            live.imageListeners.add(arrived);
            return () => live.imageListeners.delete(arrived);
        },
        addImage: async (file) => {
            try {
                return live.addImage(file).split("/").at(-1);
            } catch (error) {
                fail(whyRefused(error, file, t));
                throw error;
            }
        },
    }), [live]);
    const asked = useRef(0);
    const showVersion = async (version, when) => {
        const turn = ++asked.current;
        try {
            const then = version && { id: version.id, when, text: await live.version(version.id) };
            turn === asked.current && setPast(then);
        } catch {
            turn === asked.current && fail(new Error(t("Earlier versions cannot be read now.")));
        }
    };
    const close = () => {
        asked.current++;
        setListing(null);
    };
    const restore = () => {
        live.restore(past.text);
        setPast(null);
        close();
    };
    const onEditor = (made) => {
        page.editor = made;
        page.heading && goTo(made.view, page.heading);
        page.heading = null;
    };
    const status = useLate(useStatus(state, state.saved, t));
    const canWrite = state.canWrite && !past;
    return (
        <article className="uk-canvas uk-page"><div className="uk-spread">
            <div className="uk-sheet">
                <header>
                    <Name visits={state.visits} {...{ host, t }} canWrite={host.canWrite} onDone={() => page.editor?.focus()} />
                    <div className="uk-people">
                        {people.map(({ id, user }) => <span key={id} role="img" aria-label={user.name} title={user.name} style={{ background: user.color }}>{user.name.slice(0, 1).toUpperCase()}</span>)}
                    </div>
                    <div className="uk-page-menu">
                        <Menu label={t("Actions")} face={<Icon name="more" />}>
                            {host.canWrite && <Button onClick={() => setListing("places")}>{t("Move")}</Button>}
                            <Button disabled={state.link !== "live"} onClick={() => setListing("history")}>{t("Earlier versions")}</Button>
                            {host.actions.map(({ name, run }) => <Button key={name} onClick={run}>{name}</Button>)}
                        </Menu>
                        {listing === "places" && <Places {...{ host, t }} onClose={close} />}
                        {listing === "history" && <History {...{ t, live, past, fail }} lang={host.lang} show={showVersion} onClose={() => (close(), setPast(null))} />}
                    </div>
                    {host.close && <Button className="uk-close" aria-label={t("Close")} title={t("Close")} onClick={host.close}><Icon name="close" /></Button>}
                </header>
                {past ? <Still key={past.id} value={past.text} hooks={{ ...hooks, shows: `${host.key}/${past.id}`, image: (path) => live.image(path, past.id) }} t={t} />
                    : state.ready ? <Text key="live" text={live.text} {...{ live, hooks, canWrite, t }} onEditor={onEditor} />
                    : <Still key="before" value={before} {...{ hooks, t }} />}
                {inOdoo.drawn}
                {inOdoo.picker}
                {status && (
                    <p className="uk-status" role="status">
                        {status}
                        {!state.saved && live.refused && <Button onClick={() => live.download(host.name)}>{t("Download my changes")}</Button>}
                        {state.expired && !state.problem && <Button onClick={host.signIn}>{t("Sign in")}</Button>}
                    </p>
                )}
                {past && <PastBar {...{ t, past }} restore={state.canWrite && restore} close={() => showVersion(null)} />}
            </div>
            <Mentions {...{ host, t }} visits={state.visits} />
        </div></article>
    );
}
