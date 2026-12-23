// What the person chose on the cards of tasks, such as a deadline, on its way to Odoo.
// This device keeps each choice until Odoo answers, and all pages go by what it
// keeps: without a network, or when the page closes, it is sent later, from this page
// or from another one. Odoo decides: what somebody else chose meanwhile stays.
import { draft } from "./keep.js";
import { newId } from "./model.js";
import { translator } from "./words.js";

/** Another page may have left something, and Odoo may answer again. */
const PAUSE = 15000;

const hidden = () => globalThis.document?.hidden;
/** One page at a time: Odoo gets the choices in the order they were made. */
const alone = (name, action) => (globalThis.navigator?.locks ? navigator.locks.request(`usl-canvas/${name}`, action) : action());

/** `host` has the `key` of the person, `changeTasks` and `notify`, which may keep a message until it is closed. */
export function outbox(host, store = draft) {
    const t = translator(host.lang);
    const kept = `${host.key}/tasks/`;
    // On their way to the device, and those that it refuses to keep: this page still has them.
    const [coming, here] = [new Map(), new Map()];
    const [watchers, readers] = [new Set(), new Set()];
    let waiting = [];
    // Choices that made Odoo fail, told once.
    const failed = new Set();
    let [again, typing, told] = [0, 0, false];
    let [stored, last] = [Promise.resolve(), Promise.resolve()];

    const show = (choices) => {
        if (choices.length || waiting.length) {
            waiting = choices;
            watchers.forEach((tell) => tell());
        }
    };
    const change = async (key, action) => {
        if (!here.has(key)) {
            try {
                return await store.change(kept + key, action);
            } catch {
                // It goes on without the device.
            }
        }
        const now = here.get(key);
        const choice = action(now);
        if (choice) {
            here.set(key, choice);
        } else {
            here.delete(key);
            // Without what the device kept before it refused, but with what another page left since.
            await store.change(kept + key, (old) => (old?.at > now?.at ? old : undefined)).catch(() => {});
        }
    };
    /** All that waits, in the order it was chosen. */
    const read = async () => {
        const all = new Map([...(await store.all(kept)), ...here]);
        show([...new Map([...all, ...coming]).values()]);
        return [...all.values()].sort((one, other) => one.at - other.at);
    };
    /** What Odoo answers to each choice. One that makes it fail stays, and does not hold back the others. */
    const ask = async (choices) => {
        try {
            return await host.changeTasks(choices.map(({ id, field, user, value, known, since, times }) => ({ id, field, user: user?.id, value, known, since, times })));
        } catch (error) {
            if (!error.refused) {
                throw error;
            }
            if (choices.length > 1) {
                const answers = [];
                for (const choice of choices) {
                    answers.push(...(await ask([choice])));
                }
                return answers;
            }
            const [{ n, name }] = choices;
            if (!failed.has(n) && !hidden()) {
                failed.add(n);
                host.notify(t("Odoo could not save “%s”. Your change is kept on this device and will be sent again.", name), true);
            }
            return [{ result: "failed" }];
        }
    };
    /** Sends all that waits. False when Odoo does not answer: it goes later. */
    const pass = async () => {
        clearTimeout(again);
        await stored;
        const choices = await read();
        const heard = [...readers].map((listen) => listen());
        let answers = [];
        try {
            answers = choices.length ? await ask(choices) : [];
        } catch (error) {
            if (!told) {
                const kept = error.expired || error.unlinked
                    ? "Your change is kept on this device. Sign in to Odoo again to send it."
                    : "Odoo does not answer. Your change is kept on this device and will be sent.";
                host.notify(t(here.size ? "Not sent yet. Keep this tab open: this browser cannot keep your changes." : kept));
                told = true;
            }
            return false;
        }
        told = false;
        const [lost, cards] = [new Map(), []];
        for (const [index, { key, n, id, name, label }] of choices.entries()) {
            const { result, message, card } = answers[index];
            if (result === "failed" || (result !== "done" && hidden())) {
                // What Odoo does not take waits for a page that the person sees, to tell them.
                continue;
            }
            cards.push(card);
            // Chosen again meanwhile, that one follows; sent by another page, that page tells the person.
            let mine = false;
            await change(key, (now) => {
                mine = now?.n === n;
                return mine ? undefined : now;
            });
            if (mine && result !== "done") {
                const why = `${id} ${result} ${message}`;
                lost.set(why, { result, message, name, labels: new Set(lost.get(why)?.labels).add(label) });
            }
        }
        heard.forEach((keep) => keep(cards));
        await read();
        for (const { result, message, name, labels } of lost.values()) {
            const why = {
                changed: t("“%s” was changed in Odoo since.", name),
                missing: t("“%s” was deleted, or you no longer have access to it.", name),
                refused: `${t("“%s” cannot be changed.", name)} ${message}`,
            }[result];
            host.notify(`${why} ${t("Your choice was not applied: %s", [...labels].join(", "))}`, true);
        }
        return true;
    };
    const box = {
        /** The choices that Odoo does not have, for useSyncExternalStore(). */
        getState: () => waiting,
        subscribe(tell) {
            watchers.add(tell);
            return () => watchers.delete(tell);
        },
        /** Gives `listen()` before each sending: what it returns gets the cards that this changed. */
        follow(listen) {
            readers.add(listen);
            box.send();
            return () => readers.delete(listen);
        },
        /**
         * Keeps choices: { id, name, field, user, value, label, seen, since }. `user` is the
         * person to add, or to take off. `seen` and `since` are the value and the date of the
         * last change on the card. The cards show them from now on.
         */
        keep(choices) {
            const writes = choices.map(({ seen, ...rest }) => {
                const key = [rest.field, rest.id, rest.user?.id].filter(Boolean).join("/");
                const shown = waiting.find((one) => one.key === key);
                const choice = { ...rest, key, n: newId(), at: Date.now() };
                // Without an answer from the device, it goes on from the one that shows.
                const after = (was = shown) => ({
                    ...choice,
                    known: [...new Set([...(was ? [...was.known, was.value] : []), seen])],
                    since: was?.since > choice.since ? was.since : choice.since,
                    times: (was?.times || 0) + 1,
                });
                coming.set(key, after());
                return change(key, after).then(() => coming.get(key)?.n === choice.n && coming.delete(key));
            });
            stored = Promise.all([stored, ...writes]);
            show([...new Map([...waiting.map((choice) => [choice.key, choice]), ...coming]).values()]);
        },
        send() {
            clearTimeout(typing);
            typing = 0;
            const done = last.then(() => alone(kept, pass)).finally(() => {
                clearTimeout(again);
                again = readers.size || waiting.length ? setTimeout(later, PAUSE) : 0;
            });
            last = done.catch(() => {});
            return done;
        },
        /** One more second: the person is still typing. */
        wait() {
            clearTimeout(typing);
            typing = setTimeout(box.send, 1000);
        },
    };
    /** While the person types a date, it goes once that stops. */
    const later = () => typing || box.send();
    globalThis.addEventListener?.("online", later);
    globalThis.document?.addEventListener("visibilitychange", () => hidden() || later());
    return box;
}
