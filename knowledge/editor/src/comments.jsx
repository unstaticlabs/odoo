// Discussions pinned on the canvas. The host keeps them; here they only show.
import { useViewportStore } from "@xyflow/react";
import { useCallback, useEffect, useRef, useState } from "react";

import { Icon } from "./icons.jsx";
import { Button } from "./nodes.jsx";

export const COMMENT = "usl.knowledge.comment";

/** The comments of this canvas, asked again when the host says that one changed. */
export function useComments(live, host, { link, visits }, fail) {
    const [comments, setComments] = useState([]);
    const asked = useRef(0);
    const again = useRef();
    // The same refusal comes back at each try: one word is enough.
    const told = useRef(false);
    const load = useCallback(async () => {
        const turn = ++asked.current;
        clearTimeout(again.current);
        try {
            const answer = await host.readComments();
            turn === asked.current && setComments(answer);
            told.current = false;
        } catch (error) {
            // The status already says why nothing comes from Odoo.
            error.refused && !told.current && fail(error);
            told.current ||= Boolean(error.refused);
            if (!error.expired && !live.left && live.getState().link === "live") {
                again.current = setTimeout(load, 15000);
            }
        }
    }, [host, live]);
    useEffect(() => () => clearTimeout(again.current), []);
    const online = link === "live";
    useEffect(() => {
        online && host.readComments && load();
    }, [online, visits, load]);
    useEffect(() => {
        const changed = (pairs) => pairs.some(([model]) => model === COMMENT) && load();
        live.recordListeners.add(changed);
        return () => live.recordListeners.delete(changed);
    }, [live, load]);
    return { comments, load };
}

/** Where a comment shows: it follows its card, and goes away with it. */
export function placeOf({ card, x, y }, cards) {
    if (!card) {
        return { x, y };
    }
    const on = cards.get(card);
    return on && { x: on.position.x + Math.min(x, on.width), y: on.position.y + Math.min(y, on.height) };
}

/** They keep their size at every zoom. */
export function Pins({ t, comments, cards, onOpen }) {
    const zoom = useViewportStore((view) => view.transform[2]);
    return comments.map((comment) => {
        const place = !comment.done && placeOf(comment, cards);
        return place && (
            <Button
                key={comment.id} className="uk-pin" style={{ transform: `translate(${place.x}px, ${place.y}px) scale(${1 / zoom})` }}
                title={comment.count ? `${comment.author}\n${comment.text}` : t("Not sent yet")} aria-label={t("Comment on “%s”", comment.name)} onClick={() => onOpen(comment)}
            >
                <Icon name="comment" />{comment.count > 1 && comment.count}
            </Button>
        );
    });
}

export function CommentList({ t, comments, onPick, onClose }) {
    const [resolved, setResolved] = useState(false);
    const shown = comments.filter(({ done }) => done === resolved).reverse();
    return (
        <div className="uk-picker uk-comments" onKeyDown={(event) => event.key === "Escape" && onClose()}>
            {comments.some(({ done }) => done) && (
                <div className="uk-row" role="tablist">
                    {[["Unresolved", false], ["Resolved", true]].map(([label, which]) => (
                        <button key={label} type="button" role="tab" aria-selected={resolved === which} onClick={() => setResolved(which)}>{t(label)}</button>
                    ))}
                </div>
            )}
            <div className="uk-picker-list">
                {shown.map((comment) => (
                    <Button key={comment.id} onClick={() => onPick(comment)}>
                        <span><b>{comment.author || t("Not sent yet")}</b><span>{comment.text || comment.name}</span></span>
                    </Button>
                ))}
                {!shown.length && <p>{t("No comment")}</p>}
            </div>
        </div>
    );
}
