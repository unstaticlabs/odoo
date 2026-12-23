// Cards moved between zones, on their way to Odoo: also when it answers late or not at all.
import { draft } from "./keep.js";
import { LINKS, RECORD, ZONE, freeSlot, homeOf, isRecord, linkedTo, recordKey, valueOf, zonesUnder } from "./model.js";

export const linkedZones = (nodes, card) => zonesUnder(nodes, card).filter((zone) => LINKS[zone[ZONE].field]);
/** The name of a move: one at a time for each field of a card. */
const moveOf = (id, field) => `${LINKS[field]}s/${id}`;
/** What Odoo has, as people read it. */
export const nameOf = (record, field, t) => record[LINKS[field]]?.name ?? t("No milestone");

/** `store` is where this device keeps the moves that Odoo has not received. */
export function zoneMoves({ live, host, t, fail, keep, nextTurn, store = draft }) {
    // On their way to Odoo, with the one to send after each.
    const moving = new Map();
    // The last call for each card.
    const calls = new Map();
    // Not received yet. They also follow after the page was closed, the next time
    // the canvas is open here. `known` is what this person saw, then chose: any other
    // value that Odoo has is the choice of somebody else. `above` are the parents of
    // the task, `given` the milestones chosen for them.
    const late = new Map();
    // The cards whose person knows that Odoo will follow.
    const told = new Set();
    // The milestones chosen on this page: [task, milestone].
    const chosen = [];
    // Where a card was before a move that Odoo refused.
    const refused = new Map();
    const all = () => live.getState().nodes;
    const find = (id) => all().find((node) => node.id === id && node[RECORD]);
    const some = (moves, id) => Object.keys(LINKS).some((field) => moves.has(moveOf(id, field)));

    const setLate = (id, field, move) => {
        const key = moveOf(id, field);
        move ? late.set(key, { id, field, ...move }) : late.delete(key);
        some(late, id) || told.delete(id);
        // One by one: another tab keeps its own moves of this canvas.
        store.set(`${host.key}/${key}`, move);
    };
    /** Odoo may give a subtask the milestone chosen for its parent: that is not the choice of somebody else. */
    const inherit = () => {
        for (const { id, field, ...move } of [...late.values()].filter((one) => one.field === "milestone_id")) {
            const given = chosen.filter(([task, value]) => move.above.includes(task) && !move.given.includes(value)).map(([, value]) => value);
            given.length && setLate(id, field, { ...move, given: [...move.given, ...given] });
        }
    };
    const putAway = (id, home) => live.move({ [id]: freeSlot(all(), home, find(id)) });
    /** A refused card goes back, or where Odoo has it when it took the other half of the move. */
    const goBack = async (id) => {
        const [x, y] = refused.get(id);
        refused.delete(id);
        const card = find(id);
        const turn = nextTurn();
        const [record] = card ? await host.readRecords([card[RECORD]]).catch(() => []) : [];
        const now = find(id);
        if (!record || now?.x !== card.x || now.y !== card.y || some(moving, id)) {
            return;
        }
        keep([record], turn);
        const wanted = (field) => late.get(moveOf(id, field))?.known.at(-1) ?? valueOf(record, field);
        const wrong = (at) => linkedZones(all(), at).map((zone) => zone[ZONE]).filter(({ field, value }) => value !== wanted(field));
        if (record.hidden || !wrong({ ...now, x, y }).length) {
            return live.move({ [id]: [x, y] });
        }
        for (const { field } of wrong(now)) {
            const home = homeOf(all(), find(id), { field, value: wanted(field) });
            home && putAway(id, home);
        }
    };
    const send = async (id, { field, value }, { known, above }, back) => {
        const ref = find(id)?.[RECORD];
        if (!ref) {
            return;
        }
        const key = moveOf(id, field);
        if (moving.has(key)) {
            // One at a time, or Odoo could receive them in another order.
            moving.set(key, { value, back: moving.get(key)?.back || back });
            return;
        }
        for (let move = { value, back }, next; move; move = next) {
            moving.set(key, null);
            // Before the answer: the page may be closed until then.
            known = [...known, move.value];
            setLate(id, field, { known, above, given: late.get(key)?.given || [] });
            field === "milestone_id" && chosen.push([ref.id, move.value]);
            inherit();
            let [turn, record, error] = [];
            try {
                // A drop may change the stage and the milestone: Odoo takes one change of a task at a time.
                const call = Promise.resolve(calls.get(id)).catch(() => {}).then(() => {
                    turn = nextTurn();
                    return host.setField({ ...ref, field, value: move.value });
                });
                calls.set(id, call);
                record = await call;
            } catch (reason) {
                error = reason;
            }
            keep(record ? [record] : [], turn);
            next = moving.get(key);
            if (next) {
                next.back = record ? next.back : move.back;
                continue;
            }
            moving.delete(key);
            if (record) {
                setLate(id, field);
                host.notify(t("Moved to “%s”", nameOf(record, field, t)), "success");
            } else if (error.refused) {
                setLate(id, field);
                move.back && refused.set(id, move.back);
                fail(error);
            } else if (!told.has(id)) {
                // Odoo is away: the card stays where the person put it.
                told.add(id);
                host.notify(t("Odoo does not answer. The card stays here, Odoo will follow."));
            }
        }
        // The other half of the move may still be on its way.
        refused.has(id) && !some(moving, id) && (await goBack(id));
    };
    /** `record` is the task as this person saw it, `back` where the card was. */
    const apply = (id, zone, record, back) => send(id, zone[ZONE], { known: [valueOf(record, zone[ZONE].field)], above: record.above || [] }, back);

    const follow = async () => {
        // A task before its subtasks: what was chosen for them comes after what they inherit.
        for (const [key, { id, field }] of [...late].sort(([, a], [, b]) => a.above.length - b.above.length)) {
            const ref = find(id)?.[RECORD];
            const turn = nextTurn();
            const [record] = ref && !moving.has(key) ? await host.readRecords([ref]).catch(() => []) : [];
            // Only now: the person may have moved the card meanwhile.
            if ((ref && !record) || moving.has(key) || !late.has(key)) {
                continue;
            }
            const card = find(id);
            const zone = card && zonesUnder(all(), card).find((one) => one[ZONE].field === field)?.[ZONE];
            const { known, above, given } = late.get(key);
            const now = valueOf(record, field);
            let value = zone?.value;
            if (value === now && given.includes(now) && known.at(-1) !== now) {
                // The card went along with its parent, away from where this person put it.
                value = known.at(-1);
                const home = homeOf(all(), card, { field, value });
                home && putAway(id, home);
            }
            if (zone && record && now !== value && [...known, ...given].includes(now)) {
                await send(id, { field, value }, { known, above });
            } else {
                // Odoo has it, or somebody chose another since: that one stays,
                // and the card shows both.
                setLate(id, field);
                keep(record ? [record] : [], turn);
            }
        }
    };
    return {
        apply,
        putAway,
        isMoving: (id, field) => moving.has(moveOf(id, field)),
        /** Sends what waits, now and then every ten seconds, until the returned function is called. */
        start() {
            let [timer, gone] = [0, false];
            const again = async () => {
                await follow();
                timer = gone ? 0 : setTimeout(again, 10000);
            };
            const kept = Object.keys(LINKS).map(async (field) => {
                for (const [id, { known = [], above = [], given = [] }] of await store.all(`${host.key}/${moveOf("", field)}`)) {
                    const key = moveOf(id, field);
                    if (!late.has(key)) {
                        late.set(key, { id, field, known: known.map((one) => one ?? false), above, given });
                        told.add(id);
                    }
                }
            });
            Promise.all(kept).then(again);
            return () => {
                gone = true;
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
                    // Nobody chooses a zone that the card was already in.
                    const stays = before.some((one) => linkedTo(one[ZONE], zone[ZONE]));
                    if (!stays && (moving.has(moveOf(card.id, field)) || valueOf(record, field) !== value)) {
                        apply(card.id, zone, record, back);
                    }
                }
            }
        },
    };
}
