// Cards moved between zones, on their way to Odoo: also when it answers late or not at all.
import { draft } from "./keep.js";
import { LINKS, RECORD, ZONE, freeSlot, homeOf, isRecord, recordKey, valueOf, zonesUnder } from "./model.js";

export const linkedZones = (nodes, card) => zonesUnder(nodes, card).filter((zone) => LINKS[zone[ZONE].field]);
/** The name of a move: one at a time for each field of a card. */
const moveOf = (id, field) => `${LINKS[field]}s/${id}`;
/** What Odoo has, as people read it. */
export const nameOf = (record, field, t) => record[LINKS[field]]?.name ?? t("No milestone");

/** A request that never gets an answer must not hold the others: after this time, Odoo is away. */
const LIMIT = 30000;
const answered = (call, late) => {
    let timer;
    const limit = new Promise((_, stop) => (timer = setTimeout(() => {
        stop(new Error("Odoo does not answer"));
        late && call.then(late, (error) => error.refused || late());
    }, LIMIT)));
    return Promise.race([call, limit]).finally(() => clearTimeout(timer));
};

/** The pages that send the moves of each canvas: one that was left still does, until the canvas is open again. */
const senders = new Map();
let writes = 0;

/** `store` is where this device keeps the moves that Odoo has not received. */
export function zoneMoves({ live, host, t, fail, keep, nextTurn, store = draft }) {
    // The moves that Odoo has not received, one for each field of a card. They also
    // follow after the page was closed, the next time the canvas is open here.
    //   known   what this person saw, then chose: any other value that Odoo has is
    //           the choice of somebody else
    //   chosen  what this person chose
    //   above   the parents of the task
    //   given   the milestones chosen for them since: Odoo may give them to the task too
    //   back    where the card was
    //   missed  Odoo did not answer
    //   due     to send now
    //   tried   when it was sent last
    //   number  which one it was: a later choice has a higher one
    const waiting = new Map();
    const count = (move) => {
        sender.sent.set(moveOf(move.id, move.field), move);
        return (move.number = ++writes);
    };
    // The cards whose person knows that Odoo will follow.
    const told = new Set();
    // Where a card was before a move that Odoo refused.
    const refused = new Map();
    let running = false;
    //   left      nobody looks at this page any more
    //   replaced  another page took over the moves of this canvas, with what the device keeps
    //   sent      the last move of each field of a card that Odoo was given, or had already
    const sender = { left: false, replaced: false, sent: new Map() };
    let tries = 0;
    // How many choices were made here.
    let choices = 0;
    // Whether the moves kept by this device were read: nothing goes before them.
    let read = false;
    const all = () => live.getState().nodes;
    const find = (id) => all().find((node) => node.id === id && node[RECORD]);
    const isMoving = (id, field) => waiting.get(moveOf(id, field))?.missed === false;

    // One by one: another tab keeps its own moves of this canvas.
    const put = ({ id, field }, value) => sender.replaced || store.set(`${host.key}/${moveOf(id, field)}`, value);
    const save = (move) => put(move, { known: move.known, chosen: move.chosen, above: move.above, given: move.given });
    const end = (move) => {
        const { id, field } = move;
        waiting.delete(moveOf(id, field));
        put(move);
        [...waiting.values()].some((move) => move.id === id) || told.delete(id);
    };
    const miss = (move) => {
        move.missed = true;
        if (!told.has(move.id)) {
            // Odoo is away: the card stays where the person put it.
            told.add(move.id);
            host.notify(t("Odoo does not answer. The card stays here, Odoo will follow."));
        }
    };
    const putAway = (id, home) => live.move({ [id]: freeSlot(all(), home, find(id)) });
    /** What the zone of the card says; undefined in none. */
    const placeOf = ({ id, field }) => {
        const card = find(id);
        return card && zonesUnder(all(), card).find((one) => one[ZONE].field === field)?.[ZONE].value;
    };
    /** What this person wants: what the zone of the card says, unless it went there along with its parent. */
    const wanted = (move) => {
        const { id, field, known, given } = move;
        const place = placeOf(move);
        const value = known.at(-1);
        if (place === undefined || place === value || !given.includes(place)) {
            return place;
        }
        const home = homeOf(all(), find(id), { field, value });
        home && putAway(id, home);
        return value;
    };
    /** The moves of the parents that Odoo has not received either. */
    const parentsOf = ({ field, above }) =>
        [...waiting.values()].filter((one) => field === "milestone_id" && one.field === field && above.includes(find(one.id)?.[RECORD].id));
    /** Odoo may give this milestone to the subtasks: that is not the choice of somebody else. */
    const giveBelow = (task, value) => {
        for (const move of waiting.values()) {
            if (move.field === "milestone_id" && move.above.includes(task) && !move.given.includes(value)) {
                move.given = [...move.given, value];
                save(move);
            }
        }
    };
    /** A refused card goes back, or where Odoo has it when it took the other half of the move. */
    const goBack = async (id) => {
        const [x, y] = refused.get(id);
        refused.delete(id);
        const card = find(id);
        const turn = nextTurn();
        const [record] = card ? await answered(host.readRecords([card[RECORD]])).catch(() => []) : [];
        const now = find(id);
        if (!record || now?.x !== card.x || now.y !== card.y) {
            return;
        }
        keep([record], turn);
        const right = (field) => waiting.get(moveOf(id, field))?.known.at(-1) ?? valueOf(record, field);
        const wrong = (at) => linkedZones(all(), at).map((zone) => zone[ZONE]).filter(({ field, value }) => value !== right(field));
        if (record.hidden || !wrong({ ...now, x, y }).length) {
            return live.move({ [id]: [x, y] });
        }
        for (const { field } of wrong(now)) {
            const home = homeOf(all(), find(id), { field, value: right(field) });
            home && putAway(id, home);
        }
    };
    /** Odoo may have done this request after the limit, over what was chosen since: that goes again. */
    sender.overtaken = (task, field, value, number) => {
        for (const [key, move] of new Map([...sender.sent, ...waiting])) {
            const last = move.known.at(-1);
            const reached = find(move.id)?.[RECORD].id === task || (field === "milestone_id" && move.above.includes(task));
            if (move.field === field && reached && last !== value && (waiting.has(key) || (move.number > number && placeOf(move) === last))) {
                Object.assign(move, { known: [value, ...move.known], missed: true });
                waiting.set(key, move);
                save(move);
            }
        }
        run();
    };
    const send = async (move) => {
        const { id, field } = move;
        const ref = find(id)?.[RECORD];
        if (!ref) {
            return end(move);
        }
        const place = placeOf(move);
        // Odoo did not answer, or the card followed somebody else while it waited: ask before writing.
        if (move.missed || (place !== undefined && place !== move.known.at(-1))) {
            const turn = nextTurn();
            const [record] = await answered(host.readRecords([ref])).catch(() => []);
            if (move.due || sender.replaced) {
                // The person moved a card meanwhile: the queue starts again, perhaps on another page.
                return;
            }
            if (!record) {
                return miss(move);
            }
            const now = valueOf(record, field);
            const value = wanted(move);
            if (value === undefined || value === now || ![...move.known, ...move.given].includes(now)) {
                // Odoo has it, or somebody chose another since: that one stays,
                // and the card shows both.
                if (value === now) {
                    field === "milestone_id" && giveBelow(ref.id, value);
                    count(move);
                }
                end(move);
                return keep([record], turn);
            }
            move.known = [...move.known, value];
            move.missed = false;
        }
        const { known, back } = move;
        const value = known.at(-1);
        move.back = undefined;
        // Before the answer: the page may be closed until then.
        save(move);
        field === "milestone_id" && giveBelow(ref.id, value);
        const turn = nextTurn();
        const number = count(move);
        const late = () => senders.get(host.key).forEach((one) => one.overtaken(ref.id, field, value, number));
        const [record, error] = await answered(host.setField({ ...ref, field, value }), late).then((one) => [one], (reason) => [null, reason]);
        if (sender.replaced) {
            return error?.refused || late();
        }
        keep(record ? [record] : [], turn);
        if (move.known !== known) {
            // The person chose again meanwhile, perhaps after a parent.
            move.back = record ? move.back : back;
            record || error.refused || miss(move);
        } else if (record) {
            end(move);
            wanted(move);
            // The card may still follow its parent a moment later.
            const then = choices;
            move.given.length && setTimeout(() => sender.left || choices !== then || wanted(move), 2000);
            host.notify(t("Moved to “%s”", nameOf(record, field, t)), "success");
        } else if (error.refused) {
            end(move);
            sender.sent.delete(moveOf(id, field));
            back && refused.set(id, back);
            fail(error);
        } else {
            miss(move);
        }
        // The other half of the move may still be on its way.
        refused.has(id) && !Object.keys(LINKS).some((one) => isMoving(id, one)) && (await goBack(id));
    };
    /** Sends what waits: one at a time, or Odoo could receive them in another order. */
    const run = async () => {
        for (const move of waiting.values()) {
            move.due = true;
        }
        if (running || !read) {
            return;
        }
        running = true;
        // All the cards of one drop first.
        await null;
        // A task before its subtasks: what was chosen for them comes after what they inherit.
        // Then the one that waits for longest, or a request without an answer would come first each time.
        const next = () => {
            const due = [...waiting.values()].filter((move) => move.due).sort((a, b) => a.tried - b.tried);
            return due.find((move) => !parentsOf(move).some((one) => one.due)) || due[0];
        };
        for (let move = next(); move && !sender.replaced; move = next()) {
            move.due = false;
            move.tried = ++tries;
            parentsOf(move).some(({ due }) => !due) ? miss(move) : await send(move);
        }
        running = false;
    };
    /**
     * `record` is the task as this person saw it, `back` where the card was. The
     * page may not know yet what Odoo has: `before` is what the zone said then.
     */
    const apply = (id, zone, record, back, before) => {
        const { field, value } = zone[ZONE];
        const key = moveOf(id, field);
        const above = record.above || [];
        const now = valueOf(record, field);
        const move = waiting.get(key) || { id, field, known: [], chosen: [], above, given: parentsOf({ field, above }).flatMap(({ chosen }) => chosen), tried: 0 };
        // Odoo seems to have it already: ask before writing it.
        const missed = now === value && !waiting.has(key);
        Object.assign(move, { known: [...move.known, now, before ?? now, value], chosen: [...move.chosen, value], back: move.back || back, missed });
        waiting.set(key, move);
        choices++;
        save(move);
        return run();
    };
    /**
     * A change that moves cards without a drop, such as an undo: for a move that waits, it is a
     * choice. One that takes the card out of these zones ends the move, unless it is on its way.
     */
    const choosing = (change) => {
        const before = [...waiting.values()].map((move) => [move, placeOf(move)]);
        change();
        choices++;
        for (const [move, was] of before) {
            const value = placeOf(move);
            if (value === undefined && was !== undefined && move.due && !move.missed) {
                end(move);
            } else if (value !== undefined && value !== was) {
                Object.assign(move, { known: [...move.known, was ?? value, value], chosen: [...move.chosen, value] });
                save(move);
            }
        }
        run();
    };
    return {
        apply,
        choosing,
        putAway: (id, home) => choosing(() => putAway(id, home)),
        isMoving,
        /** Sends what waits, now and then every ten seconds, until the returned function is called. */
        start() {
            let timer = 0;
            sender.left = sender.replaced = false;
            const pages = senders.get(host.key) || new Set();
            // One that is still open, such as a second pane in Obsidian, sends its own moves.
            for (const other of [...pages].filter(({ left }) => left)) {
                other.replaced = true;
                sender.sent = new Map([...other.sent, ...sender.sent]);
                pages.delete(other);
            }
            senders.set(host.key, pages.add(sender));
            const again = async () => {
                await run();
                timer = sender.left ? 0 : setTimeout(again, 10000);
            };
            const kept = Object.keys(LINKS).map(async (field) => {
                for (const [id, { known = [], chosen = known.slice(1), above = [], given = [] }] of await store.all(`${host.key}/${moveOf("", field)}`)) {
                    const key = moveOf(id, field);
                    const before = known.map((one) => one ?? false);
                    const move = waiting.get(key);
                    if (move) {
                        // Dropped again since the page is open.
                        Object.assign(move, { known: [...before, ...move.known], chosen: [...chosen, ...move.chosen], given: [...given, ...move.given] });
                    } else {
                        waiting.set(key, { id, field, known: before, chosen, above, given, missed: true, tried: 0 });
                        told.add(id);
                    }
                }
            });
            Promise.all(kept).then(() => {
                read = true;
                again();
            });
            return () => {
                sender.left = true;
                clearTimeout(timer);
            };
        },
        /** Cards moved from `start` to `places`, by hand or lined up: { id: [x, y] }. */
        settle(places, start, records) {
            const moved = Object.fromEntries(Object.entries(places).filter(([id, [x, y]]) => x !== start[id][0] || y !== start[id][1]));
            if (!Object.keys(moved).length) {
                return;
            }
            live.move(moved);
            const nodes = all();
            const cards = nodes.filter(({ id }) => moved[id]);
            // Moving a zone with its cards changes nothing in Odoo.
            for (const card of cards.some(({ type }) => type === "group") ? [] : cards) {
                const record = isRecord(card) && records[recordKey(card[RECORD])];
                if (!record || record.hidden) {
                    continue;
                }
                const back = start[card.id];
                const before = linkedZones(nodes, { ...card, x: back[0], y: back[1] });
                for (const zone of linkedZones(nodes, card)) {
                    const { field, value } = zone[ZONE];
                    // Nobody chooses a value that the card already had.
                    const was = before.find((one) => one[ZONE].field === field)?.[ZONE].value;
                    was === value || apply(card.id, zone, record, back, was);
                }
            }
        },
    };
}
