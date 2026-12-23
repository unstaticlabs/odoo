// Zones linked to a stage: a card dropped in one changes its stage in Odoo, also
// when Odoo answers late or not at all.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { draft } from "./keep.js";
import { RECORD, ZONE, freeSlot, isRecord, recordKey, zonesOf, zonesUnder } from "./model.js";

/** `held` is what a person is dragging now, `known` what useRecords() gives. */
export function useStages(live, host, t, fail, { nodes, ready }, { records, keep, nextTurn }, held) {
    const [stages, setStages] = useState([]);
    useEffect(() => {
        host.readStages().then(setStages, fail);
    }, [host]);
    // The cards whose move is on its way to Odoo, with the move to send after it.
    const moving = useRef(new Map());
    const [mismatches, zoneCounts] = useMemo(() => {
        const wrong = {};
        const counts = {};
        for (const card of nodes.filter(isRecord)) {
            const record = records[recordKey(card[RECORD])];
            const zone = zonesUnder(nodes, card).find((z) => z[ZONE].field === "stage_id");
            const known = zone && stages.some((stage) => stage.id === zone[ZONE].value);
            if (zone) {
                counts[zone.id] = (counts[zone.id] || 0) + 1;
            }
            if (known && record?.stage && record.stage.id !== zone[ZONE].value && !held.current && !moving.current.has(card.id)) {
                const home = zonesOf(nodes, card[RECORD].model).find((z) => z[ZONE].value === record.stage.id);
                wrong[card.id] = { zone, home };
            }
        }
        return [wrong, counts];
    }, [nodes, records, stages]);

    // Moves Odoo has not received. This device keeps them: they also follow after
    // the page was closed, the next time the canvas is open here.
    const late = useRef(new Map());
    const setLate = useCallback(
        (id, known) => {
            known ? late.current.set(id, known) : late.current.delete(id);
            // One by one: another tab keeps its own moves of this canvas.
            draft.set(`${host.key}/stages/${id}`, known && { known });
        },
        [host]
    );
    /**
     * `known` is the stage this person saw when they moved the card. Those sent since
     * join it: any other one that Odoo has is the choice of somebody else.
     */
    const applyZone = useCallback(
        async (id, zone, known, back) => {
            const ref = live.getState().nodes.find((node) => node.id === id)?.[RECORD];
            if (!ref) {
                return;
            }
            if (moving.current.has(id)) {
                // One at a time, or Odoo could receive them in another order.
                moving.current.set(id, { zone, back: moving.current.get(id)?.back || back });
                return;
            }
            const told = late.current.has(id);
            for (let move = { zone, back }, next; move; move = next) {
                moving.current.set(id, null);
                // Before the answer: the page may be closed until then.
                known = [known, move.zone[ZONE].value].flat();
                setLate(id, known);
                const turn = nextTurn();
                let record;
                let error;
                try {
                    record = await host.setField({ ...ref, field: move.zone[ZONE].field, value: move.zone[ZONE].value });
                } catch (reason) {
                    error = reason;
                }
                keep(record ? [record] : [], turn);
                next = moving.current.get(id);
                if (next) {
                    // Refused, the card goes back to where Odoo has it.
                    next.back = record ? next.back : move.back;
                    continue;
                }
                moving.current.delete(id);
                if (record) {
                    setLate(id);
                    host.notify(t("Moved to “%s”", record.stage?.name), "success");
                } else if (error.refused) {
                    setLate(id);
                    move.back && live.move({ [id]: move.back });
                    fail(error);
                } else if (!told) {
                    // Odoo is away: the card stays where the person put it.
                    host.notify(t("Odoo does not answer. The card stays here, its stage will follow."));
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
            for (const id of [...late.current.keys()]) {
                const cards = () => live.getState().nodes;
                const ref = cards().find((node) => node.id === id)?.[RECORD];
                const turn = nextTurn();
                const [record] = ref && !moving.current.has(id) ? await host.readRecords([ref]).catch(() => []) : [];
                // Only now: the person may have moved the card meanwhile.
                if ((ref && !record) || moving.current.has(id) || !late.current.has(id)) {
                    continue;
                }
                const card = cards().find((node) => node.id === id);
                const zone = card?.[RECORD] && zonesUnder(cards(), card).find((z) => z[ZONE].field === "stage_id");
                const known = late.current.get(id);
                const now = record?.stage?.id ?? null;
                if (zone && record && now !== zone[ZONE].value && known.includes(now)) {
                    await applyZone(id, zone, known);
                } else {
                    // Odoo has it, or somebody chose a stage since: that one stays,
                    // and the card shows both.
                    setLate(id);
                    keep(record ? [record] : [], turn);
                }
            }
            timer = gone ? 0 : setTimeout(follow, 10000);
        };
        draft.all(`${host.key}/stages/`).then((moves) => {
            moves.forEach(([id, { known = [] }]) => late.current.has(id) || late.current.set(id, known));
            follow();
        });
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
            const zone = record && !record.hidden && zonesUnder(all, card).find((z) => z[ZONE].field === "stage_id");
            if (zone && (moving.current.has(card.id) || record.stage?.id !== zone[ZONE].value)) {
                applyZone(card.id, zone, record.stage?.id ?? null, start[card.id]);
            }
        }
    };
    return { stages, mismatches, zoneCounts, applyZone, putAway, settle };
}
