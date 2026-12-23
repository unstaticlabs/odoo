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
    // The moves that Odoo has not received, one for each field of a card. They also
    // follow after the page was closed, the next time the canvas is open here.
    //   known   what this person saw, then chose: any other value that Odoo has is
    //           the choice of somebody else
    //   above   the parents of the task
    //   given   the milestones chosen for them since: Odoo may give them to the task too
    //   back    where the card was
    //   missed  Odoo did not answer
    //   due     to send now
    const waiting = new Map();
    // The cards whose person knows that Odoo will follow.
    const told = new Set();
    // Where a card was before a move that Odoo refused.
    const refused = new Map();
    let running = false;
    // Whether the moves kept by this device were read: nothing goes before them.
    let read = false;
    const all = () => live.getState().nodes;
    const find = (id) => all().find((node) => node.id === id && node[RECORD]);
    const isMoving = (id, field) => waiting.get(moveOf(id, field))?.missed === false;

    // One by one: another tab keeps its own moves of this canvas.
    const save = ({ id, field, known, above, given }) => store.set(`${host.key}/${moveOf(id, field)}`, { known, above, given });
    const end = ({ id, field }) => {
        waiting.delete(moveOf(id, field));
        store.set(`${host.key}/${moveOf(id, field)}`);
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
    /** The zone this person wants: the one the card is in, unless it went there along with its parent. */
    const wanted = ({ id, field, known, given }) => {
        const card = find(id);
        const zone = card && zonesUnder(all(), card).find((one) => one[ZONE].field === field)?.[ZONE];
        const value = known.at(-1);
        if (!zone || zone.value === value || !given.includes(zone.value)) {
            return zone?.value;
        }
        const home = homeOf(all(), card, { field, value });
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
        const [record] = card ? await host.readRecords([card[RECORD]]).catch(() => []) : [];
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
    const send = async (move) => {
        const { id, field } = move;
        const ref = find(id)?.[RECORD];
        if (!ref) {
            return end(move);
        }
        if (move.missed) {
            const turn = nextTurn();
            const [record] = await host.readRecords([ref]).catch(() => []);
            if (!record || move.due) {
                // The person moved a card meanwhile: the queue starts again.
                return;
            }
            const now = valueOf(record, field);
            const value = wanted(move);
            if (value === undefined || value === now || ![...move.known, ...move.given].includes(now)) {
                // Odoo has it, or somebody chose another since: that one stays,
                // and the card shows both.
                field === "milestone_id" && value === now && giveBelow(ref.id, value);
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
        const [record, error] = await host.setField({ ...ref, field, value }).then((one) => [one], (reason) => [null, reason]);
        keep(record ? [record] : [], turn);
        if (move.known !== known) {
            // The person chose again meanwhile, perhaps after a parent.
            move.back = record ? move.back : back;
        } else if (record) {
            end(move);
            wanted(move);
            host.notify(t("Moved to “%s”", nameOf(record, field, t)), "success");
        } else if (error.refused) {
            end(move);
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
        // A task before its subtasks: what was chosen for them comes after what they inherit.
        const next = () => [...waiting.values()].filter(({ due }) => due).sort((a, b) => a.above.length - b.above.length)[0];
        for (let move = next(); move; move = next()) {
            move.due = false;
            parentsOf(move).some(({ due }) => !due) ? miss(move) : await send(move);
        }
        running = false;
    };
    /** `record` is the task as this person saw it, `back` where the card was. */
    const apply = (id, zone, record, back) => {
        const { field, value } = zone[ZONE];
        const key = moveOf(id, field);
        const above = record.above || [];
        const move = waiting.get(key) || { id, field, known: [], above, given: parentsOf({ field, above }).flatMap(({ known }) => known.slice(1)) };
        Object.assign(move, { known: [...move.known, valueOf(record, field), value], back: move.back || back, missed: false });
        waiting.set(key, move);
        save(move);
        return run();
    };
    return {
        apply,
        putAway,
        isMoving,
        /** Sends what waits, now and then every ten seconds, until the returned function is called. */
        start() {
            let [timer, gone] = [0, false];
            const again = async () => {
                await run();
                timer = gone ? 0 : setTimeout(again, 10000);
            };
            const kept = Object.keys(LINKS).map(async (field) => {
                for (const [id, { known = [], above = [], given = [] }] of await store.all(`${host.key}/${moveOf("", field)}`)) {
                    const key = moveOf(id, field);
                    const before = known.map((one) => one ?? false);
                    const move = waiting.get(key);
                    if (move) {
                        // Dropped again since the page is open.
                        Object.assign(move, { known: [...before, ...move.known], given: [...given, ...move.given] });
                    } else {
                        waiting.set(key, { id, field, known: before, above, given, missed: true });
                        told.add(id);
                    }
                }
            });
            Promise.all(kept).then(() => {
                read = true;
                again();
            });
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
                    if (!stays && (!read || waiting.has(moveOf(card.id, field)) || valueOf(record, field) !== value)) {
                        apply(card.id, zone, record, back);
                    }
                }
            }
        },
    };
}
