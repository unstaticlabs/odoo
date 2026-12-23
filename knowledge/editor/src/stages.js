// Zones linked to a stage or a milestone: a card dropped in one changes its task
// in Odoo, also when Odoo answers late or not at all.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { draft } from "./keep.js";
import { LINKS, RECORD, ZONE, freeSlot, homeOf, isRecord, linkedTo, recordKey, valueOf, zonesUnder } from "./model.js";

const linkedZones = (nodes, card) => zonesUnder(nodes, card).filter((zone) => LINKS[zone[ZONE].field]);
/** The name of a move: one at a time for each field of a card. */
const moveOf = (id, field) => `${LINKS[field]}s/${id}`;
/** What Odoo has, as people read it. */
export const nameOf = (record, field, t) => record[LINKS[field]]?.name ?? t("No milestone");

/** `held` is what a person is dragging now, `known` what useRecords() gives. */
export function useStages(live, host, t, fail, { nodes, ready }, { records, keep, nextTurn }, held) {
    // What a zone can be linked to in this project: { field, value, name }.
    const [links, setLinks] = useState([]);
    useEffect(() => {
        const read = async () => {
            const [stages, milestones] = await Promise.all([host.readStages(), host.readMilestones()]);
            const link = (field) => ({ id, name, is_reached }) => ({ field, value: id, name, ...(is_reached && { reached: true }) });
            setLinks([
                ...stages.map(link("stage_id")),
                ...milestones.map(link("milestone_id")),
                ...(milestones.length ? [{ field: "milestone_id", value: false, name: t("No milestone") }] : []),
            ]);
        };
        read().catch(fail);
    }, [host]);
    // The moves on their way to Odoo, with the one to send after each.
    const moving = useRef(new Map());
    // The last call for each card.
    const calls = useRef(new Map());
    const [mismatches, zoneCounts] = useMemo(() => {
        const wrong = {};
        const counts = {};
        for (const card of nodes.filter(isRecord)) {
            const record = records[recordKey(card[RECORD])];
            for (const zone of linkedZones(nodes, card)) {
                const { field, value } = zone[ZONE];
                counts[zone.id] = (counts[zone.id] || 0) + 1;
                // A task always has a stage in its project; it may have no milestone.
                const says = record && !record.hidden && (record[LINKS[field]] || (field === "milestone_id" && record.milestone === false));
                const known = links.some((link) => linkedTo(zone[ZONE], link));
                if (says && known && valueOf(record, field) !== value && !held.current && !moving.current.has(moveOf(card.id, field))) {
                    wrong[card.id] ??= { zone, home: homeOf(nodes, card, { field, value: valueOf(record, field) }) };
                }
            }
        }
        return [wrong, counts];
    }, [nodes, records, links]);

    // Moves Odoo has not received. This device keeps them: they also follow after
    // the page was closed, the next time the canvas is open here.
    const late = useRef(new Map());
    const setLate = useCallback(
        (id, field, known) => {
            const key = moveOf(id, field);
            const move = known && { id, field, known };
            move ? late.current.set(key, move) : late.current.delete(key);
            // One by one: another tab keeps its own moves of this canvas.
            draft.set(`${host.key}/${key}`, move && { known });
        },
        [host]
    );
    /**
     * `known` is the stage or the milestone this person saw when they moved the card.
     * Those sent since join it: any other one that Odoo has is the choice of somebody else.
     */
    const applyZone = useCallback(
        async (id, zone, known, back) => {
            const ref = live.getState().nodes.find((node) => node.id === id)?.[RECORD];
            if (!ref) {
                return;
            }
            const { field } = zone[ZONE];
            const key = moveOf(id, field);
            if (moving.current.has(key)) {
                // One at a time, or Odoo could receive them in another order.
                moving.current.set(key, { zone, back: moving.current.get(key)?.back || back });
                return;
            }
            const told = late.current.has(key);
            for (let move = { zone, back }, next; move; move = next) {
                moving.current.set(key, null);
                // Before the answer: the page may be closed until then.
                known = [known, move.zone[ZONE].value].flat();
                setLate(id, field, known);
                const turn = nextTurn();
                let record;
                let error;
                try {
                    // A drop may change the stage and the milestone: Odoo takes one change of a task at a time.
                    const call = Promise.resolve(calls.current.get(id)).catch(() => {}).then(() => host.setField({ ...ref, field, value: move.zone[ZONE].value }));
                    calls.current.set(id, call);
                    record = await call;
                } catch (reason) {
                    error = reason;
                }
                keep(record ? [record] : [], turn);
                next = moving.current.get(key);
                if (next) {
                    // Refused, the card goes back to where Odoo has it.
                    next.back = record ? next.back : move.back;
                    continue;
                }
                moving.current.delete(key);
                if (record) {
                    setLate(id, field);
                    host.notify(t("Moved to “%s”", nameOf(record, field, t)), "success");
                } else if (error.refused) {
                    setLate(id, field);
                    move.back && live.move({ [id]: move.back });
                    fail(error);
                } else if (!told) {
                    // Odoo is away: the card stays where the person put it.
                    host.notify(t("Odoo does not answer. The card stays here, Odoo will follow."));
                }
            }
        },
        [live, host, setLate, keep, nextTurn]
    );
    useEffect(() => {
        if (!ready) {
            return;
        }
        let [timer, gone] = [0, false];
        const follow = async () => {
            for (const [key, { id, field }] of [...late.current]) {
                const cards = () => live.getState().nodes;
                const ref = cards().find((node) => node.id === id)?.[RECORD];
                const turn = nextTurn();
                const [record] = ref && !moving.current.has(key) ? await host.readRecords([ref]).catch(() => []) : [];
                // Only now: the person may have moved the card meanwhile.
                if ((ref && !record) || moving.current.has(key) || !late.current.has(key)) {
                    continue;
                }
                const card = cards().find((node) => node.id === id);
                const zone = card?.[RECORD] && zonesUnder(cards(), card).find((z) => z[ZONE].field === field);
                const { known } = late.current.get(key);
                const now = valueOf(record, field);
                if (zone && record && now !== zone[ZONE].value && known.includes(now)) {
                    await applyZone(id, zone, known);
                } else {
                    // Odoo has it, or somebody chose another since: that one stays,
                    // and the card shows both.
                    setLate(id, field);
                    keep(record ? [record] : [], turn);
                }
            }
            timer = gone ? 0 : setTimeout(follow, 10000);
        };
        const kept = Object.keys(LINKS).map(async (field) => {
            for (const [id, { known = [] }] of await draft.all(`${host.key}/${moveOf("", field)}`)) {
                const key = moveOf(id, field);
                late.current.has(key) || late.current.set(key, { id, field, known: known.map((one) => one ?? false) });
            }
        });
        Promise.all(kept).then(follow);
        return () => {
            gone = true;
            clearTimeout(timer);
        };
    }, [live, host, applyZone, setLate, keep, nextTurn, ready]);
    const putAway = useCallback(
        (id, home) => {
            const all = live.getState().nodes;
            live.move({ [id]: freeSlot(all, home, all.find((node) => node.id === id)) });
        },
        [live]
    );
    /** Cards moved from `start` to `places`, by hand or lined up: { id: [x, y] }. */
    const settle = (places, start) => {
        const moved = Object.fromEntries(Object.entries(places).filter(([id, [x, y]]) => x !== start[id][0] || y !== start[id][1]));
        if (!Object.keys(moved).length) {
            return;
        }
        live.move(moved);
        const all = live.getState().nodes;
        const cards = all.filter(({ id }) => moved[id]);
        // Moving a zone with its cards changes nothing in Odoo.
        for (const card of cards.some(({ type }) => type === "group") ? [] : cards) {
            const record = isRecord(card) && records[recordKey(card[RECORD])];
            for (const zone of record && !record.hidden ? linkedZones(all, card) : []) {
                const { field, value } = zone[ZONE];
                if (moving.current.has(moveOf(card.id, field)) || valueOf(record, field) !== value) {
                    applyZone(card.id, zone, valueOf(record, field), start[card.id]);
                }
            }
        }
    };
    return { links, mismatches, zoneCounts, applyZone, putAway, settle };
}
