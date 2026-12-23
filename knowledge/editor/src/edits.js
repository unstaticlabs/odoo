// Deadlines, assignees and priorities changed from the cards.
import { useEffect, useMemo, useSyncExternalStore } from "react";

import { recordKey } from "./model.js";

export const PRIORITIES = ["Low", "Medium", "High", "Urgent"];

/** What a task says of what is chosen. `user` is the person to add, or to take off. */
const said = (task, field, user) =>
    user ? task.users.some(({ id }) => id === user.id) : field === "priority" ? String(task.priority) : task.deadline || false;

/** A task as the person wants it. What the view of projects changes, such as a stage, shows once Odoo has it. */
export function edited(task, { field, value, user }) {
    if (user) {
        const others = task.users.filter(({ id }) => id !== user.id);
        return { ...task, users: value ? [...others, user] : others };
    }
    if (field === "priority") {
        return { ...task, priority: Number(value) };
    }
    return field === "date_deadline" ? { ...task, deadline: value, late: false } : task;
}

/** What the cards do with the outbox. `t` writes the choice for when Odoo does not take it. */
export function editor(box, t, lang) {
    const label = (field, value, user) => {
        if (user) {
            return user.name;
        }
        if (field === "priority") {
            return t(PRIORITIES[value]);
        }
        return value ? new Intl.DateTimeFormat(lang, { dateStyle: "long", timeZone: "UTC" }).format(new Date(value)) : t("No deadline");
    };
    const keep = (tasks, field, value, user) =>
        box.keep(tasks.map((task) => ({ id: task.id, name: task.name, field, user, value, label: label(field, value, user), seen: said(task, field, user), since: task.since })));
    return {
        send: box.send,
        wait: box.wait,
        change: (...edit) => (keep(...edit), box.send()),
        type: (...edit) => (keep(...edit), box.wait()),
    };
}

/** The records with what this person changed on them, how to change them, and whether some of it waits. */
export function useEdits({ choices, lang }, t, { records, keep, nextTurn }) {
    const waiting = useSyncExternalStore(choices.subscribe, choices.getState);
    useEffect(() => choices.follow(() => {
        const turn = nextTurn();
        return (cards) => keep(cards, turn);
    }), [choices, keep, nextTurn]);
    const edits = useMemo(() => editor(choices, t, lang), [choices, t, lang]);
    const shown = useMemo(() => {
        const all = { ...records };
        for (const choice of waiting) {
            const key = recordKey({ model: "project.task", id: choice.id });
            all[key] = all[key]?.users ? edited(all[key], choice) : all[key];
        }
        return all;
    }, [records, waiting]);
    return { records: shown, edits, unsent: waiting.length > 0 };
}
