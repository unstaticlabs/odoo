// Earlier versions of the canvas. The live service finds them in Git.
import { useEffect, useMemo, useState } from "react";

import { Icon } from "./icons.jsx";
import { Button } from "./nodes.jsx";

/** `past` is the version on the screen, null for the canvas as it is now. */
export function History({ t, lang, live, past, show, onClose, fail, onPlan }) {
    const [versions, setVersions] = useState(null);
    const [more, setMore] = useState(false);
    const load = async (before) => {
        try {
            const answer = await live.versions(before.length);
            // One more may have been kept since: the numbers moved.
            const known = new Set(before.map(({ id }) => id));
            setVersions([...before, ...answer.versions.filter(({ id }) => !known.has(id))]);
            setMore(answer.more);
        } catch {
            fail(new Error(t("Earlier versions cannot be read now.")));
            before.length || onClose();
        }
    };
    useEffect(() => {
        load([]);
    }, [live]);
    const days = useMemo(() => {
        const [day, time] = [{ dateStyle: "long" }, { timeStyle: "short" }].map((style) => new Intl.DateTimeFormat(lang, style));
        return Map.groupBy((versions || []).map((version) => ({ ...version, time: time.format(version.at * 1000) })), ({ at }) => day.format(at * 1000));
    }, [versions, lang]);
    return versions && (
        <div className="uk-picker uk-comments" onKeyDown={(event) => event.key === "Escape" && (event.preventDefault(), onClose())}>
            <div className="uk-picker-list">
                {onPlan && <p>{t("Only what is on the plan itself. Each canvas has its own versions on its page.")}</p>}
                <Button autoFocus aria-pressed={!past} onClick={() => show(null)}>{t("Now")}</Button>
                {[...days].map(([day, list]) => (
                    <section key={day}>
                        <h4>{day}</h4>
                        {list.map((version) => (
                            <Button key={version.id} aria-pressed={past?.id === version.id} onClick={() => show(version, `${day}, ${version.time}`)}>
                                <b>{version.time}</b><span>{version.by.join(", ") || t("Another application")}</span>
                            </Button>
                        ))}
                    </section>
                ))}
                {more && <Button onClick={() => load(versions)}>{t("Show more")}</Button>}
                {!versions.length && <p>{t("No earlier version")}</p>}
            </div>
        </div>
    );
}

export function PastBar({ t, past, restore, close }) {
    return (
        <div className="uk-tools">
            <span className="uk-when">{past.when}</span>
            {restore && <Button className="uk-restore" onClick={restore}>{t("Restore this version")}</Button>}
            <Button aria-label={t("Back to now")} title={t("Back to now")} onClick={close}><Icon name="close" /></Button>
        </div>
    );
}
